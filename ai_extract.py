#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ai_extract.py — (선택) OpenAI / Gemini API 로 비정형 문서에서 핵심 단어·예문을 뽑는다.

API 키가 없어도 앱은 기본 규칙 파서로 완전히 동작하며, 이 모듈은 키를 넣었을 때만 쓰인다.
표준 라이브러리(urllib)만 사용한다.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Dict, List, Optional, Tuple

MAX_CHARS = 14000

SYSTEM_PROMPT = """너는 한국 수능·TOEIC 학습 콘텐츠 편집자다.
주어진 문서에서 학습 가치가 높은 영어 단어와 숙어/구문을 뽑아 JSON으로만 답한다.

규칙:
- 단어는 문서에 실제로 등장하는 것만, 중복 없이, 난이도 있는 것 위주로 고른다.
- 각 단어에 품사(형/명/동/부 등 한 글자), 한국어 핵심 뜻(쉼표로 구분), 그 단어가 들어간 실제 예문(문서 문장 또는 자연스러운 새 문장), 한국어 해석을 붙인다.
- 숙어/구문은 'be attributed to', 'in light of' 처럼 재사용 가능한 표현만 고른다. 각 항목에 핵심 의미, 예문, 해석, (있으면) 구문 포인트를 붙인다.
- 예문은 12단어 이내로 짧게, 반드시 해당 단어/표현을 포함한다.
- 출력은 아래 JSON 스키마만. 설명 문장은 쓰지 않는다.

{"words":[{"word":"","pos":"","meaning":"","example":"","translation":""}],
 "idioms":[{"phrase":"","meaning":"","example":"","translation":"","point":""}]}"""

USER_TEMPLATE = """다음 문서에서 단어 {n_words}개와 숙어·구문 {n_idioms}개를 뽑아 JSON으로만 답해줘.

--- 문서 시작 ---
{text}
--- 문서 끝 ---"""


def _post_json(url: str, payload: dict, headers: Dict[str, str], timeout: int = 90) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **headers},
                                 method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "ignore"))


def _extract_json_block(text: str) -> Optional[dict]:
    if not text:
        return None
    text = text.strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.MULTILINE).strip()
    try:
        return json.loads(text)
    except Exception:
        pass
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(0))
        except Exception:
            return None
    return None


def _normalize(obj: dict) -> Tuple[List[Dict], List[Dict]]:
    words, idioms = [], []
    for w in (obj.get("words") or [])[:60]:
        if not isinstance(w, dict):
            continue
        word = str(w.get("word") or "").strip()
        if not word:
            continue
        words.append({
            "word": word,
            "pos": str(w.get("pos") or "").strip()[:6],
            "meaning": str(w.get("meaning") or "").strip(),
            "example": str(w.get("example") or "").strip(),
            "translation": str(w.get("translation") or w.get("meaning_ko") or "").strip(),
        })
    for i in (obj.get("idioms") or [])[:20]:
        if not isinstance(i, dict):
            continue
        phrase = str(i.get("phrase") or i.get("idiom") or "").strip()
        if not phrase:
            continue
        idioms.append({
            "phrase": phrase,
            "meaning": str(i.get("meaning") or "").strip(),
            "example": str(i.get("example") or "").strip(),
            "translation": str(i.get("translation") or "").strip(),
            "point": str(i.get("point") or "").strip(),
        })
    return words, idioms


def _openai(text: str, api_key: str, model: str, n_words: int, n_idioms: int) -> dict:
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": USER_TEMPLATE.format(text=text, n_words=n_words, n_idioms=n_idioms)},
        ],
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
    }
    res = _post_json("https://api.openai.com/v1/chat/completions", payload,
                     {"Authorization": f"Bearer {api_key}"})
    content = res["choices"][0]["message"]["content"]
    obj = _extract_json_block(content)
    if not obj:
        raise RuntimeError("OpenAI 응답을 JSON으로 해석하지 못했습니다.")
    return obj


def _gemini(text: str, api_key: str, model: str, n_words: int, n_idioms: int) -> dict:
    model = model or "gemini-2.0-flash"
    # Keep the key out of the URL: a query string can end up in server
    # logs and proxies, while a header does not. The model name goes in
    # the path, so strip anything that could break out of that segment.
    model = re.sub(r"[^A-Za-z0-9_.-]+", "", model)
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [
            {"text": USER_TEMPLATE.format(text=text, n_words=n_words, n_idioms=n_idioms)}]}],
        "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
    }
    res = _post_json(url, payload, {"x-goog-api-key": api_key})
    content = res["candidates"][0]["content"]["parts"][0]["text"]
    obj = _extract_json_block(content)
    if not obj:
        raise RuntimeError("Gemini 응답을 JSON으로 해석하지 못했습니다.")
    return obj


def extract(text: str, provider: str = "auto", api_key: str = "", model: Optional[str] = None,
            max_words: int = 20) -> Tuple[List[Dict], List[Dict], str]:
    """문서 텍스트 → (words, idioms, 안내문). 실패 시 예외를 던진다."""
    text = (text or "").strip()
    if not text:
        return [], [], "문서에서 텍스트를 읽지 못해 AI 추출을 건너뛰었습니다."
    text = text[:MAX_CHARS]
    n_words = max(3, min(40, int(max_words or 20)))
    n_idioms = max(0, min(8, round(n_words / 4)))

    provider = (provider or "auto").lower().strip()
    if provider == "auto":
        provider = "gemini" if api_key.startswith("AIza") else "openai"
    if provider == "openai":
        obj = _openai(text, api_key, model or "gpt-4o-mini", n_words, n_idioms)
    elif provider == "gemini":
        obj = _gemini(text, api_key, model or "", n_words, n_idioms)
    else:
        raise RuntimeError(f"지원하지 않는 AI 제공자입니다: {provider}")

    words, idioms = _normalize(obj)
    note = f"AI({provider})로 단어 {len(words)}개, 숙어 {len(idioms)}개를 추출했습니다."
    return words, idioms, note
