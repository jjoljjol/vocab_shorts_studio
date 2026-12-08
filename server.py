#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
server.py — Vocab Shorts Studio 로컬 서버 (Python 표준 라이브러리만 사용)

실행
    python3 server.py            # http://127.0.0.1:8765
    python3 server.py --port 9000 --open

API
    GET  /                      웹 UI
    GET  /static/<파일>          정적 파일
    GET  /api/health            서버/폰트/ffmpeg 상태
    GET  /api/samples           내장 샘플 목록
    POST /api/sample            {name} → 샘플 파싱 결과
    POST /api/parse             파일 업로드(multipart) 또는 {filename,data_b64} → 단어·숙어 JSON
    POST /api/render            {words,idioms,settings} → {job_id, duration, frames}
    GET  /api/status?job_id=..  진행률/상태
    GET  /api/download?job_id=..[&inline=1]  MP4 (Range 스트리밍 지원)
"""
from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import re
import signal
import socket
import sys
import threading
import time
import traceback
import urllib.parse
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, APP_DIR)

import parser as doc_parser  # noqa: E402

try:
    import renderer as video_renderer  # noqa: E402
except Exception as _e:  # pillow/numpy 미설치 시에도 서버는 뜨도록
    video_renderer = None
    RENDER_IMPORT_ERROR = str(_e)
else:
    RENDER_IMPORT_ERROR = None

try:
    import ai_extract  # noqa: E402
except Exception:
    ai_extract = None

OUTPUT_DIR = os.path.join(APP_DIR, "outputs")
STATIC_DIR = os.path.join(APP_DIR, "static")
SAMPLE_DIR = os.path.join(APP_DIR, "samples")
MAX_UPLOAD = 40 * 1024 * 1024  # 40MB
JOB_TTL = 6 * 3600

ALLOWED_EXT = {".pdf", ".txt", ".csv", ".tsv", ".md", ".markdown", ".text"}

JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()
# Running renderers, keyed by job_id. _cancel uses this to stop the render
# loop (ShortsRenderer.cancelled). Kept out of JOBS because _status sends
# the job dict as JSON, and a renderer object is not JSON-serialisable.
ACTIVE_RENDERERS: dict[str, object] = {}


# --------------------------------------------------------------------------- 유틸
def _json_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


def _set_headers(handler, status=200, content_type="application/json; charset=utf-8", extra=None):
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Cache-Control", "no-store")
    for k, v in (extra or {}).items():
        handler.send_header(k, v)
    handler.end_headers()


def _send_json(handler, obj, status=200):
    data = _json_bytes(obj)
    _set_headers(handler, status, extra={"Content-Length": str(len(data))})
    if handler.command != "HEAD":
        handler.wfile.write(data)


def _fail(handler, message, status=400):
    _send_json(handler, {"ok": False, "error": message}, status)


def _safe_name(name: str) -> str:
    name = os.path.basename(name or "upload")
    return re.sub(r"[^\w가-힣.\-() ]+", "_", name)[:120] or "upload"


def _parse_multipart(body: bytes, content_type: str):
    """multipart/form-data → (fields dict, files list[(filename, bytes)])"""
    m = re.search(r'boundary="?([^";]+)"?', content_type or "")
    if not m:
        raise ValueError("multipart boundary를 찾지 못했습니다.")
    boundary = b"--" + m.group(1).encode("utf-8", "ignore")
    fields, files = {}, []
    for part in body.split(boundary):
        if not part or part in (b"--\r\n", b"--", b"\r\n"):
            continue
        if part.startswith(b"\r\n"):
            part = part[2:]
        if b"\r\n\r\n" not in part:
            continue
        head, _, data = part.partition(b"\r\n\r\n")
        if data.endswith(b"\r\n"):
            data = data[:-2]
        head_txt = head.decode("utf-8", "ignore")
        fn = re.search(r'filename="([^"]*)"', head_txt)
        name = re.search(r'name="([^"]*)"', head_txt)
        key = name.group(1) if name else ""
        if fn:
            files.append((fn.group(1) or "upload", data))
        elif key:
            fields[key] = data.decode("utf-8", "ignore")
    return fields, files


def _cleanup_outputs():
    try:
        os.makedirs(OUTPUT_DIR, exist_ok=True)
        now = time.time()
        for fn in os.listdir(OUTPUT_DIR):
            p = os.path.join(OUTPUT_DIR, fn)
            try:
                if os.path.isfile(p) and now - os.path.getmtime(p) > JOB_TTL:
                    os.remove(p)
            except OSError:
                pass
    except OSError:
        pass


# --------------------------------------------------------------------------- 렌더 작업
def _discard_output(path: str):
    """Remove a partial/interrupted render output, if one exists."""
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def _run_job(job_id: str, words, idioms, settings):
    job = JOBS[job_id]
    out_path = os.path.join(OUTPUT_DIR, f"{job_id}.mp4")
    renderer = None
    with JOBS_LOCK:
        # Cancelled while queued (before this thread started): never render.
        # The check and the transition to "rendering" are atomic, so a
        # cancel landing here cannot be overwritten by this update.
        if job.get("state") == "cancelled":
            job.update(message="취소했습니다.", finished=time.time())
            return
        job.update(state="rendering", message="준비 중", progress=0.01, started=time.time())
    try:
        renderer = video_renderer.ShortsRenderer(words, idioms, settings)
        with JOBS_LOCK:
            ACTIVE_RENDERERS[job_id] = renderer
        # A cancel that landed before registration is caught here.
        if job.get("state") == "cancelled":
            renderer.cancelled = True
        job["duration"] = round(renderer.duration(), 2)
        job["frames"] = renderer.total_frames

        def progress(r, msg):
            job["progress"] = round(float(r), 4)
            job["message"] = msg

        info = renderer.render(out_path, progress=progress)
        if job.get("state") == "cancelled":
            # Cancel arrived just as the render finished: never report done.
            _discard_output(out_path)
            job.update(message="취소했습니다.", finished=time.time())
        else:
            job.update(state="done", progress=1.0, message="완료", file=out_path,
                       size=info.get("size", 0), duration=info.get("duration", job.get("duration")),
                       finished=time.time())
    except Exception as e:
        if job.get("state") == "cancelled" or (renderer is not None and renderer.cancelled):
            # User cancel: ShortsRenderer raises once its loop sees the flag.
            _discard_output(out_path)
            job.update(state="cancelled", message="취소했습니다.", finished=time.time())
        else:
            job.update(state="error", message=str(e), error=str(e), finished=time.time())
            traceback.print_exc()
    finally:
        with JOBS_LOCK:
            ACTIVE_RENDERERS.pop(job_id, None)


# --------------------------------------------------------------------------- 핸들러
class Handler(BaseHTTPRequestHandler):
    server_version = "VocabShortsStudio/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 조용한 로그
        if os.environ.get("VSS_DEBUG"):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # -------------------------------------------------- GET
    def do_GET(self):
        try:
            u = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(u.path)
            qs = urllib.parse.parse_qs(u.query)

            if path in ("/", "/index.html"):
                return self._serve_file(os.path.join(STATIC_DIR, "index.html"), "text/html; charset=utf-8")
            if path.startswith("/static/"):
                rel = path[len("/static/"):]
                full = os.path.normpath(os.path.join(STATIC_DIR, rel))
                if not full.startswith(STATIC_DIR):
                    return _fail(self, "잘못된 경로입니다.", 403)
                return self._serve_file(full)
            if path == "/favicon.ico":
                return self._serve_file(os.path.join(STATIC_DIR, "favicon.svg"))
            if path == "/api/health":
                return self._health()
            if path == "/api/samples":
                return self._samples()
            if path == "/api/status":
                return self._status(qs.get("job_id", [""])[0])
            if path == "/api/download":
                return self._download(qs.get("job_id", [""])[0], bool(qs.get("inline", ["0"])[0] in ("1", "true")))
            if path == "/api/sample-file":
                return self._sample_file(qs.get("name", [""])[0])
            return _fail(self, "없는 경로입니다: " + path, 404)
        except BrokenPipeError:
            pass
        except Exception as e:
            traceback.print_exc()
            try:
                _fail(self, f"서버 오류: {e}", 500)
            except Exception:
                pass

    # -------------------------------------------------- POST
    def do_POST(self):
        try:
            u = urllib.parse.urlparse(self.path)
            path = u.path
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_UPLOAD:
                return _fail(self, "파일이 너무 큽니다. 40MB 이하 파일을 올려 주세요.", 413)
            body = self.rfile.read(length) if length else b""
            ctype = self.headers.get("Content-Type", "")

            if path == "/api/parse":
                return self._parse(body, ctype)
            if path == "/api/render":
                return self._render(body)
            if path == "/api/sample":
                return self._sample(body)
            if path == "/api/cancel":
                try:
                    data = json.loads(body or b"{}")
                except Exception:
                    return _fail(self, "요청 JSON을 읽지 못했습니다.")
                if not isinstance(data, dict):
                    return _fail(self, "요청 JSON을 읽지 못했습니다.")
                return self._cancel(data.get("job_id", ""))
            return _fail(self, "없는 경로입니다: " + path, 404)
        except BrokenPipeError:
            pass
        except Exception as e:
            traceback.print_exc()
            try:
                _fail(self, f"서버 오류: {e}", 500)
            except Exception:
                pass

    def do_HEAD(self):
        self.do_GET()

    # -------------------------------------------------- 정적 파일
    def _serve_file(self, full: str, content_type: str = None):
        if not os.path.isfile(full):
            return _fail(self, "파일을 찾을 수 없습니다.", 404)
        ctype = content_type or mimetypes.guess_type(full)[0] or "application/octet-stream"
        size = os.path.getsize(full)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if self.command == "HEAD":
            return
        with open(full, "rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)

    # -------------------------------------------------- 상태
    def _health(self):
        fonts = video_renderer.font_status() if video_renderer else {}
        ffmpeg = None
        try:
            import imageio_ffmpeg
            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            ffmpeg = None
        _send_json(self, {
            "ok": True,
            "renderer": video_renderer is not None,
            "render_error": RENDER_IMPORT_ERROR,
            "fonts": fonts,
            "ffmpeg": ffmpeg,
            "ai": ai_extract is not None,
            "outputs": OUTPUT_DIR,
        })

    def _samples(self):
        items = []
        if os.path.isdir(SAMPLE_DIR):
            for fn in sorted(os.listdir(SAMPLE_DIR)):
                if os.path.splitext(fn)[1].lower() in ALLOWED_EXT:
                    items.append({"name": fn, "size": os.path.getsize(os.path.join(SAMPLE_DIR, fn))})
        _send_json(self, {"ok": True, "samples": items})

    def _sample_file(self, name: str):
        fn = _safe_name(name)
        full = os.path.join(SAMPLE_DIR, fn)
        if not full.startswith(SAMPLE_DIR) or not os.path.isfile(full):
            return _fail(self, "샘플을 찾을 수 없습니다.", 404)
        return self._serve_file(full)

    def _sample(self, body: bytes):
        try:
            data = json.loads(body or b"{}")
        except Exception:
            data = {}
        name = _safe_name(data.get("name", "sample_vocab.csv"))
        full = os.path.join(SAMPLE_DIR, name)
        if not os.path.isfile(full):
            for alt in ("sample_vocab.csv", "sample_reading.txt"):
                cand = os.path.join(SAMPLE_DIR, alt)
                if os.path.isfile(cand):
                    full = cand
                    break
        if not os.path.isfile(full):
            return _fail(self, "샘플 파일이 없습니다.", 404)
        with open(full, "rb") as f:
            raw = f.read()
        result = doc_parser.parse_document(raw, os.path.basename(full))
        result["ok"] = True
        _send_json(self, result)

    # -------------------------------------------------- 파싱
    def _parse(self, body: bytes, ctype: str):
        filename, raw = "", b""
        opts = {}
        if "multipart/form-data" in ctype:
            fields, files = _parse_multipart(body, ctype)
            opts = fields
            if not files:
                return _fail(self, "업로드된 파일이 없습니다.")
            filename, raw = files[0]
        elif "application/json" in ctype:
            try:
                data = json.loads(body or b"{}")
            except Exception:
                return _fail(self, "요청 JSON을 읽지 못했습니다.")
            filename = data.get("filename", "")
            b64 = data.get("data_b64") or ""
            if "," in b64[:100]:
                b64 = b64.split(",", 1)[1]
            try:
                raw = base64.b64decode(b64)
            except Exception:
                return _fail(self, "파일 데이터(base64)를 읽지 못했습니다.")
            opts = data
        else:
            return _fail(self, "지원하지 않는 요청 형식입니다.")

        filename = _safe_name(filename or "upload.txt")
        ext = os.path.splitext(filename)[1].lower()
        if ext and ext not in ALLOWED_EXT:
            return _fail(self, f"지원하지 않는 형식입니다: {ext} (PDF·TXT·CSV·MD 지원)")
        if not raw:
            return _fail(self, "빈 파일입니다.")

        result = doc_parser.parse_document(raw, filename)

        # 선택: AI 추출 (키가 있을 때만) — UI 입력이 없으면 환경변수를 사용한다
        provider = str(opts.get("ai_provider") or os.environ.get("VSS_AI_PROVIDER") or "").strip().lower()
        api_key = str(opts.get("ai_key") or os.environ.get("VSS_AI_KEY") or "").strip()
        if not api_key:
            env_keys = {"openai": ("OPENAI_API_KEY",),
                        "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY")}.get(provider, ())
            for name in env_keys:
                api_key = str(os.environ.get(name) or "").strip()
                if api_key:
                    break
        want_ai = provider not in ("", "none", "off") and api_key
        if want_ai and ai_extract is not None:
            try:
                text = result.get("meta", {}).get("text") or ""
                if not text:
                    text = _extract_text(raw, ext)
                ai_words, ai_idioms, note = ai_extract.extract(
                    text, provider=provider, api_key=api_key,
                    model=str(opts.get("ai_model") or "").strip() or None,
                    max_words=int(opts.get("ai_max_words") or 20))
                if ai_words or ai_idioms:
                    result["words"] = ai_words
                    result["idioms"] = ai_idioms
                    result["meta"]["engine"] = f"ai:{provider}"
                    result["meta"]["word_count"] = len(ai_words)
                    result["meta"]["idiom_count"] = len(ai_idioms)
                    result["notes"] = [note] if note else []
                else:
                    result["notes"].append(note or "AI가 단어를 찾지 못해 기본 파서 결과를 사용했습니다.")
            except Exception as e:
                result["notes"].append(f"AI 추출 실패({e}) — 기본 파서 결과를 사용했습니다.")

        result.pop("text", None)
        result["ok"] = True
        _send_json(self, result)

    # -------------------------------------------------- 렌더
    def _render(self, body: bytes):
        if video_renderer is None:
            return _fail(self, f"렌더러를 불러오지 못했습니다: {RENDER_IMPORT_ERROR}\n"
                               f"'pip install -r requirements.txt'를 실행해 주세요.", 500)
        try:
            data = json.loads(body or b"{}")
        except Exception:
            return _fail(self, "요청 JSON을 읽지 못했습니다.")

        words = [w for w in (data.get("words") or []) if str(w.get("word", "")).strip()]
        idioms = [i for i in (data.get("idioms") or []) if str(i.get("phrase", "")).strip()]
        if not words and not idioms:
            return _fail(self, "단어나 숙어를 1개 이상 넣어 주세요.")
        if len(words) > 80:
            return _fail(self, "단어는 한 번에 80개까지 만들 수 있습니다.")
        if len(idioms) > 30:
            return _fail(self, "숙어는 한 번에 30개까지 만들 수 있습니다.")

        settings = data.get("settings") or {}
        cleaned = {}
        for key in ("badge", "title", "subtitle", "day_label", "outro_title", "outro_note", "outro_sub"):
            if key in settings:
                cleaned[key] = str(settings[key])[:120]
        cleaned["include_day"] = bool(settings.get("include_day"))
        for key, lo, hi in (("seconds_per_word", 1.2, 6.0), ("seconds_per_idiom", 1.0, 6.0),
                            ("intro_seconds", 0.5, 6.0), ("outro_seconds", 0.5, 6.0)):
            if settings.get(key) not in (None, ""):
                try:
                    cleaned[key] = max(lo, min(hi, float(settings[key])))
                except (TypeError, ValueError):
                    pass

        # 예상 길이 (렌더 전 빠른 검증)
        try:
            preview = video_renderer.ShortsRenderer(words, idioms, cleaned)
        except Exception as e:
            return _fail(self, f"설정을 적용하지 못했습니다: {e}")

        os.makedirs(OUTPUT_DIR, exist_ok=True)
        job_id = uuid.uuid4().hex[:12]
        with JOBS_LOCK:
            # 오래된 작업 기록 정리 (메모리 누수 방지)
            now = time.time()
            for jid in [k for k, v in JOBS.items()
                        if now - (v.get("finished") or v.get("created") or now) > JOB_TTL]:
                JOBS.pop(jid, None)
            JOBS[job_id] = {
                "job_id": job_id, "state": "queued", "progress": 0.0, "message": "대기 중",
                "created": time.time(), "duration": round(preview.duration(), 2),
                "frames": preview.total_frames, "words": len(words), "idioms": len(idioms),
            }
        t = threading.Thread(target=_run_job, args=(job_id, words, idioms, cleaned), daemon=True)
        t.start()
        _send_json(self, {"ok": True, "job_id": job_id, "duration": round(preview.duration(), 2),
                          "frames": preview.total_frames, "words": len(words), "idioms": len(idioms)})

    def _cancel(self, job_id: str):
        job = JOBS.get(job_id)
        if not job:
            return _fail(self, "작업을 찾을 수 없습니다.", 404)
        renderer = None
        with JOBS_LOCK:
            # Flip the state and grab the renderer atomically, so the flip
            # cannot slip in between _run_job's queued check and its
            # transition to "rendering".
            if job.get("state") in ("done", "error", "cancelled"):
                final = job.get("state")
            else:
                job["state"] = "cancelled"
                job["message"] = "취소했습니다."
                renderer = ACTIVE_RENDERERS.get(job_id)
                final = "cancelled"
        if final != "cancelled":
            # Already finished: nothing to stop. Report the final state.
            return _send_json(self, {"ok": True, "state": final})
        if renderer is not None:
            # This is what actually stops the render loop / ffmpeg feed.
            renderer.cancelled = True
        _send_json(self, {"ok": True, "state": "cancelled"})

    def _status(self, job_id: str):
        job = JOBS.get(job_id)
        if not job:
            return _fail(self, "작업을 찾을 수 없습니다.", 404)
        out = dict(job)
        out.pop("file", None)
        started = job.get("started") or job.get("created")
        elapsed = time.time() - (started or time.time())
        out["elapsed"] = round(elapsed, 1)
        p = job.get("progress") or 0
        if job.get("state") == "rendering" and 0.02 < p < 0.99 and elapsed > 2:
            out["eta"] = round(max(0.0, elapsed / p * (1 - p)), 1)
        if job.get("state") == "done" and job.get("file"):
            out["download_url"] = f"/api/download?job_id={job_id}"
            out["inline_url"] = f"/api/download?job_id={job_id}&inline=1"
            out["size"] = job.get("size") or (os.path.getsize(job["file"]) if os.path.exists(job["file"]) else 0)
        _send_json(self, {"ok": True, **out})

    def _download(self, job_id: str, inline: bool):
        job = JOBS.get(job_id)
        if not job:
            return _fail(self, "작업을 찾을 수 없습니다.", 404)
        path = job.get("file")
        if job.get("state") != "done" or not path or not os.path.exists(path):
            return _fail(self, "아직 영상이 준비되지 않았습니다.", 409)

        size = os.path.getsize(path)
        stamp = time.strftime("%Y%m%d-%H%M")
        fname = f"vocab-shorts-{stamp}.mp4"
        disp = "inline" if inline else "attachment"
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        status = 200
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng.strip())
            if m:
                if m.group(1):
                    start = int(m.group(1))
                if m.group(2):
                    end = min(int(m.group(2)), size - 1)
                if start > end:
                    start = 0
                status = 206
        length = end - start + 1

        self.send_response(status)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}" if status == 206 else f"bytes */{size}")
        self.send_header("Content-Disposition", f'{disp}; filename="{fname}"')
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command == "HEAD":
            return
        with open(path, "rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                chunk = f.read(min(262144, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)


def _extract_text(raw: bytes, ext: str) -> str:
    if ext == ".pdf":
        try:
            import pymupdf
            doc = pymupdf.open(stream=raw, filetype="pdf")
            t = "\n".join(p.get_text("text") for p in doc)
            doc.close()
            return t
        except Exception:
            return ""
    for enc in ("utf-8-sig", "utf-8", "cp949", "euc-kr"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "ignore")


# --------------------------------------------------------------------------- 실행
def _free_port(host: str, port: int) -> int:
    for cand in range(port, port + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((host, cand))
                return cand
            except OSError:
                continue
    return port


def main():
    ap = argparse.ArgumentParser(description="Vocab Shorts Studio 로컬 서버")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=int(os.environ.get("VSS_PORT", "8765")))
    ap.add_argument("--open", action="store_true", help="브라우저를 자동으로 연다")
    args = ap.parse_args()

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    os.makedirs(STATIC_DIR, exist_ok=True)
    _cleanup_outputs()

    if video_renderer is None:
        print(f"[경고] 렌더러를 불러오지 못했습니다: {RENDER_IMPORT_ERROR}")
        print("       'pip install -r requirements.txt' 를 먼저 실행해 주세요.\n")

    port = _free_port(args.host, args.port)
    httpd = ThreadingHTTPServer((args.host, port), Handler)
    httpd.daemon_threads = True
    url = f"http://{args.host}:{port}"

    fonts = video_renderer.font_status() if video_renderer else {}
    print("=" * 58)
    print("  🎬 Vocab Shorts Studio — PDF/문서 → 영단어 암기 쇼츠")
    print(f"  주소: {url}")
    if fonts.get("korean"):
        print(f"  한글 폰트: {os.path.basename(fonts['korean'])}")
    else:
        print("  [경고] 한글 폰트를 찾지 못했습니다.")
    print("  종료: Ctrl+C")
    print("=" * 58, flush=True)

    if args.open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    def _stop(*_a):
        print("\n서버를 종료합니다...", flush=True)
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    try:
        httpd.serve_forever(poll_interval=0.3)
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
