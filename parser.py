#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
parser.py — 문서 파일(PDF / TXT / CSV / MD)에서 영단어·숙어를 뽑아내는 모듈.

지원 입력
  · .pdf : 표(테이블) 구조를 우선 인식하고, 없으면 텍스트 규칙으로 추출
  · .csv : 헤더(단어/품사/뜻/예문/해석) 자동 인식, 헤더가 없으면 위치 기반
  · .md  : 마크다운 표 / 목록
  · .txt : "단어 (형) 뜻", "단어 - 뜻", "단어: 뜻", "단어  뜻" 등 일반적인 단어장 표기

출력 형식
{
  "words":  [{"word","pos","meaning","example","translation"}, ...],
  "idioms": [{"phrase","meaning","example","point"}, ...],
  "meta":   {"title","badge","day_label","word_count","idiom_count","source","engine"},
  "notes":  ["..."]        # 추출 과정 안내/경고
}
"""
from __future__ import annotations

import csv
import io
import os
import re
from typing import Dict, Iterable, List, Optional, Tuple

# --------------------------------------------------------------------------- 공통 상수

POS_KO = ["형", "동", "명", "부", "전", "대", "접", "감", "관", "조", "수"]
POS_MAP = {
    "adj": "형", "adjective": "형", "형용사": "형",
    "v": "동", "verb": "동", "vt": "동", "vi": "동", "동사": "동",
    "n": "명", "noun": "명", "명사": "명",
    "adv": "부", "adverb": "부", "부사": "부",
    "prep": "전", "preposition": "전", "전치사": "전",
    "pron": "대", "pronoun": "대", "대명사": "대",
    "conj": "접", "conjunction": "접", "접속사": "접",
    "int": "감", "interjection": "감", "감탄사": "감",
}

HANGUL = re.compile(r"[가-힣]")
LATIN = re.compile(r"[A-Za-z]")

HEADER_WORD = ("단어", "표제어", "영단어", "word", "vocab", "english", "어휘")
HEADER_POS = ("품사", "pos", "part of speech", "part")
HEADER_EXAMPLE = ("예문", "example", "sentence", "문장", "용례")
HEADER_TRANSLATION = ("해석", "번역", "translation", "뜻풀이")
HEADER_MEANING = ("뜻", "의미", "meaning", "definition", "뜻풀이")
HEADER_IDIOM = ("숙어", "구문", "idiom", "phrase", "표현", "collocation")
HEADER_POINT = ("포인트", "point", "구문 포인트", "tip")


# --------------------------------------------------------------------------- 문자열 유틸

def _norm_ws(s: str) -> str:
    if s is None:
        return ""
    s = str(s).replace("\u00a0", " ").replace("\ufeff", "")
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r" *\n *", "\n", s)
    return s.strip()


def clean_cell(s: str) -> str:
    """표 셀 텍스트 정리: 줄바꿈 → 공백, 구두점 앞 공백 제거."""
    s = _norm_ws(s).replace("\n", " ")
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"\s+([,.;:!?)\]])", r"\1", s)
    s = re.sub(r"([(\[])\s+", r"\1", s)
    s = s.strip(" \t·•-–—|")
    return s.strip()


def clean_meaning(s: str) -> str:
    s = clean_cell(s)
    s = re.sub(r"^[,;:]+\s*", "", s)
    s = re.sub(r"\s*[,;]+$", "", s)
    s = re.sub(r"\s*,\s*", ", ", s)
    return s.strip()


def norm_pos(s: str) -> str:
    s = clean_cell(s).strip("[](){}<>.").strip()
    if not s or len(s) > 12:
        return ""
    key = s.lower().rstrip(".")
    if key in POS_MAP:
        return POS_MAP[key]
    for ko in POS_KO:  # "형용사" 처럼 들어오는 경우
        if s.startswith(ko):
            return ko
    return s[:4]


def looks_english(text: str) -> bool:
    return bool(LATIN.search(text or "")) and not HANGUL.search(text or "")


def split_example_translation(raw: str) -> Tuple[str, str, str]:
    """예문 셀 → (영어 예문, 한국어 해석, 구문 포인트)."""
    raw = _norm_ws(raw)
    if not raw:
        return "", "", ""
    raw = re.sub(r"\n+", " ", raw)
    raw = re.sub(r"\s+", " ", raw).strip()

    point = ""
    # 괄호 안 한국어 = 해석. 괄호가 여러 개면 가장 긴 것을 해석으로 본다.
    parens = [(m.start(), m.end(), m.group(1)) for m in re.finditer(r"[(（]([^()（）]*)[)）]", raw)]
    ko_parens = [p for p in parens if HANGUL.search(p[2])]
    if ko_parens:
        start, end, inner = max(ko_parens, key=lambda p: len(p[2]))
        english = raw[:start].strip()
        translation = inner.strip()
        if "*" in translation:
            translation, _, tail = translation.partition("*")
            point = tail.strip(" .)")
        translation = clean_meaning(translation)
        # "(... = However complex...)" 처럼 끝에 붙은 문법 설명은 해석에서 뺀다
        if HANGUL.search(translation) and re.search(r"\s=\s*[A-Za-z]", translation):
            translation = clean_meaning(re.split(r"\s=\s*[A-Za-z]", translation)[0])
        english = clean_cell(english)
        return english, translation, point

    # 괄호가 없으면 첫 한글 등장 지점에서 자른다.
    m = HANGUL.search(raw)
    if m:
        idx = m.start()
        english = clean_cell(raw[:idx].strip(" .-–—:,"))
        translation = clean_meaning(raw[idx:])
        if "*" in translation:
            translation, _, tail = translation.partition("*")
            translation = clean_meaning(translation)
            point = tail.strip(" .)")
        return english, translation, point
    return clean_cell(raw), "", point


def strip_numbering(s: str) -> str:
    s = re.sub(r"^\s*[(（\[]?\d{1,3}[)）.．:：\]]\s*", "", s)
    return s.strip()


def looks_like_header(row: Iterable[str]) -> bool:
    joined = " ".join((c or "").lower() for c in row)
    return any(k in joined for k in ("단어", "word", "품사", "pos", "뜻", "meaning")) and len(joined) < 90


# --------------------------------------------------------------------------- 표 컬럼 매핑

def map_columns(header: List[str]) -> Dict[str, int]:
    """헤더 셀 목록 → {역할: 열 인덱스}"""
    cols: Dict[str, int] = {}
    for i, cell in enumerate(header):
        h = (cell or "").lower().replace(" ", "")
        if not h:
            continue
        if "idiom" not in cols and any(k.replace(" ", "") in h for k in HEADER_IDIOM):
            cols["idiom"] = i
            continue
        if "word" not in cols and any(k.replace(" ", "") in h for k in HEADER_WORD):
            cols["word"] = i
            continue
        if "example" not in cols and any(k.replace(" ", "") in h for k in HEADER_EXAMPLE):
            cols["example"] = i
            continue
        if "translation" not in cols and any(k.replace(" ", "") in h for k in HEADER_TRANSLATION):
            cols["translation"] = i
            continue
        if "meaning" not in cols and any(k.replace(" ", "") in h for k in HEADER_MEANING):
            cols["meaning"] = i
            continue
        if "pos" not in cols and any(k.replace(" ", "") in h for k in HEADER_POS):
            cols["pos"] = i
            continue
        if "point" not in cols and any(k.replace(" ", "") in h for k in HEADER_POINT):
            cols["point"] = i
    return cols


# --------------------------------------------------------------------------- PDF

def _pdf_table_rows(page) -> List[List[str]]:
    """페이지의 표들을 셀 단위로 다시 읽어 행 목록으로 반환."""
    rows_out: List[List[str]] = []
    try:
        finder = page.find_tables()
    except Exception:
        return rows_out
    for table in getattr(finder, "tables", []):
        try:
            ncol = table.col_count
            for row in table.rows:
                cells = []
                for cell in row.cells:
                    if not cell:
                        cells.append("")
                        continue
                    try:
                        txt = page.get_text("text", clip=_rect(cell))
                    except Exception:
                        txt = ""
                    cells.append(clean_cell(txt))
                if len(cells) < ncol:  # 병합 셀 보정
                    cells += [""] * (ncol - len(cells))
                if any(c.strip() for c in cells):
                    rows_out.append(cells[:ncol])
        except Exception:
            continue
    return rows_out


def _rect(cell):
    import pymupdf
    return pymupdf.Rect(cell)


def parse_pdf(data: bytes) -> Dict:
    import pymupdf  # pip install pymupdf

    doc = pymupdf.open(stream=data, filetype="pdf")
    notes: List[str] = []
    words: List[Dict] = []
    idioms: List[Dict] = []

    all_text_parts = []
    try:
        for page in doc:
            try:
                all_text_parts.append(page.get_text("text"))
            except Exception:
                pass
            rows = _pdf_table_rows(page)
            if rows:
                w, i = _rows_to_entries(rows)
                words.extend(w)
                idioms.extend(i)
    finally:
        doc.close()

    full_text = "\n".join(all_text_parts)
    if not words and not idioms:
        notes.append("PDF에서 표 구조를 찾지 못해 텍스트 규칙으로 추출했습니다.")
        w, i = parse_text_blocks(full_text)
        words.extend(w)
        idioms.extend(i)

    return {"words": words, "idioms": idioms, "notes": notes, "text": full_text}


def _rows_to_entries(rows: List[List[str]]) -> Tuple[List[Dict], List[Dict]]:
    """표 행들 → 단어/숙어 목록. 헤더가 바뀔 때마다 컬럼 매핑을 갱신."""
    words: List[Dict] = []
    idioms: List[Dict] = []
    cols: Dict[str, int] = {}
    mode: Optional[str] = None

    for row in rows:
        joined = " ".join(row).lower()
        if not joined.strip():
            continue
        # 헤더 행 판정: 셀이 짧고 키워드가 여러 개
        short_cells = [c for c in row if len(c) <= 24]
        if len(short_cells) >= 2 and len(joined) < 120 and (
                any(k in joined for k in ("단어", "숙어", "구문", "표제어", "word", "phrase", "idiom"))):
            new_cols = map_columns(row)
            if "word" in new_cols or "idiom" in new_cols:
                cols = new_cols
                mode = "idiom" if ("idiom" in new_cols and "word" not in new_cols) else "word"
                continue

        if not cols or mode is None:
            continue

        def get(*keys: str) -> str:
            for k in keys:
                idx = cols.get(k)
                if idx is not None and idx < len(row):
                    v = row[idx].strip()
                    if v:
                        return v
            return ""

        num = row[0] if row and re.fullmatch(r"\d{1,3}[.)]?", row[0].strip()) else ""

        if mode == "word":
            word = clean_cell(get("word"))
            meaning = clean_meaning(get("meaning"))
            pos = norm_pos(get("pos"))
            raw_ex = get("example")
            translation = clean_meaning(get("translation"))
            example, ex_tr, _point = split_example_translation(raw_ex)
            if translation and ex_tr and translation != ex_tr:
                example, ex_tr = example or ex_tr, ex_tr
            if translation and not example:
                example = clean_cell(raw_ex)
            if not word or not LATIN.search(word):
                # 숫자만 있는 행, 각주 등은 버린다
                continue
            if word.lower() in [w["word"].lower() for w in words]:
                continue
            if not meaning and not example:
                continue
            words.append({
                "word": word,
                "pos": pos or guess_pos(meaning),
                "meaning": meaning,
                "example": example,
                "translation": translation or ex_tr,
            })
        else:
            phrase = clean_cell(get("idiom") or get("word"))
            meaning = clean_meaning(get("meaning"))
            raw_ex = get("example")
            example, ex_tr, point = split_example_translation(raw_ex)
            point = clean_cell(get("point")) or point
            if not phrase:
                continue
            if HANGUL.search(phrase) and not LATIN.search(phrase):
                continue
            if not meaning and not example:
                continue
            idioms.append({
                "phrase": phrase,
                "meaning": meaning,
                "example": example,
                "translation": ex_tr,
                "point": point,
            })
    return words, idioms


# --------------------------------------------------------------------------- 텍스트 규칙 기반

RE_POS_PAREN = re.compile(
    r"^(?P<word>[A-Za-z][A-Za-z'’\-\s/]{0,44}?)\s*[\(\[（]\s*(?P<pos>%s|adj|adv|n|v|vt|vi|noun|verb)[.．]?\s*[\)\]）]\s*(?P<rest>.+)$"
    % "|".join(POS_KO), re.IGNORECASE)

RE_SIMPLE = re.compile(
    r"^(?P<word>[A-Za-z][A-Za-z'’\-]{1,30}(?:[ ][A-Za-z'’\-]+){0,5})\s*(?P<sep>[-–—:=]|,|\t)\s*(?P<rest>.+)$")

RE_IDIOM = re.compile(
    r"^(?P<phrase>[A-Za-z~][A-Za-z'’\-\s~\./]{1,60}?)\s*(?P<sep>[-–—:=]|\t)\s*(?P<rest>.+)$")

SECTION_IDIOM = re.compile(r"(숙어|구문|idiom|phrases?)", re.IGNORECASE)
SECTION_WORD = re.compile(r"(단어|어휘|vocabulary|vocab|word\s*list|wordlist)", re.IGNORECASE)
PAGE_NOISE = re.compile(r"^\s*(?:-\s*\d+\s*/\s*\d+\s*-|page\s*\d+|\d+\s*/\s*\d+)\s*$", re.IGNORECASE)


def _is_pos_token(s: str) -> bool:
    return norm_pos(s) in POS_KO and len(s.strip()) <= 6


def _is_bare_english(line: str) -> bool:
    """'ubiquitous' 처럼 문장이 아닌 짧은 영단어·표제어 줄."""
    s = line.strip()
    if not s or len(s) > 60 or HANGUL.search(s):
        return False
    if not re.fullmatch(r"[A-Za-z][A-Za-z'’\-\.\s~+/]{0,59}", s):
        return False
    return not _looks_like_sentence(s)


def _is_phrase_line(line: str) -> bool:
    """숙어·구문 표제어 줄 ('Had it not been', 'so ~ that ...' 처럼 문장부호로 끝나지 않는 짧은 표현)."""
    s = line.strip()
    if not s or len(s) > 60:
        return False
    if HANGUL.search(s) and not re.search(r"[가-힣]\s*/\s*[가-힣]|\+", s):
        return False
    if not LATIN.search(s):
        return False
    if re.search(r"(?<![.])[.!?]\s*$", s):
        return False
    return True


def _is_phrase_continuation(acc: str, nxt: str, idiom: bool) -> bool:
    """구문/숙어가 두 줄로 쪼개졌을 때 이어 붙일지 판단."""
    n = nxt.strip()
    if not n or len(n) > 42:
        return False
    if HANGUL.search(n) and not re.search(r"[가-힣]\s*/\s*[가-힣]|\+", n):
        return False
    if re.search(r"(?<![.])[.!?]\s*$", n.rstrip(".") + ("." if n.rstrip().endswith(".") else "")) and len(n.split()) >= 5:
        return False
    if acc.rstrip().endswith(("+", "~", "/", "...", "…")):
        return True
    if n.startswith(("+", "~", "/", "to ", "for ", "of ", "with ", "and ", "that ", "how ")):
        return True
    if re.match(r"^[가-힣]+/[가-힣]+", n):
        return True
    return idiom and len(n.split()) <= 3


def _is_header_block(phrase: str, meaning: str) -> bool:
    head = (phrase or "").strip().lower()
    if head in ("no", "no.", "번호", "word", "words", "term", "phrase", "idiom", "숙어", "단어", "구문"):
        return True
    m = (meaning or "").strip()
    if m in ("단어", "품사", "뜻", "핵심 뜻", "의미", "핵심 의미", "예문", "해석", "품사 뜻", "word", "meaning"):
        return True
    return False


def _parse_vertical_blocks(lines: List[str]) -> Tuple[List[Dict], List[Dict]]:
    """표를 텍스트로만 뽑았을 때처럼 '번호 / 단어 / 품사 / 뜻 / 예문 / 해석'이
    한 줄씩 세로로 늘어선 형태를 묶어서 항목으로 만든다."""
    words: List[Dict] = []
    idioms: List[Dict] = []
    mode = "word"
    i = 0

    while i < len(lines):
        line = lines[i]
        # 섹션 제목으로 모드 전환
        if len(line) <= 60 and HANGUL.search(line) and not LATIN.search(line):
            if SECTION_IDIOM.search(line):
                mode = "idiom"
                i += 1
                continue
            if SECTION_WORD.search(line) and not SECTION_IDIOM.search(line):
                mode = "word"
                i += 1
                continue

        numbered = bool(re.fullmatch(r"\d{1,3}[.)]?", line.strip()))
        head_ok = _is_phrase_line if mode == "idiom" else _is_bare_english
        if not numbered and not head_ok(strip_numbering(line)):
            i += 1
            continue

        start = i + 1 if numbered else i
        if start >= len(lines):
            break
        first = strip_numbering(lines[start].strip())
        if not head_ok(first):
            i += 1
            continue

        # 블록 수집: 다음 번호 줄 전까지
        block = [first]
        k = start + 1
        while k < len(lines) and len(block) < 9:
            nxt = lines[k]
            if re.fullmatch(r"\d{1,3}[.)]?", nxt.strip()):
                break
            block.append(nxt)
            k += 1

        # 구문이 여러 줄로 쪼개진 경우("Had it not been" + "for ~" 등) 이어 붙이기
        phrase = block[0]
        bi = 1
        while bi < len(block) and _is_phrase_continuation(phrase, block[bi], mode == "idiom"):
            phrase = f"{phrase.rstrip()} {block[bi].strip()}"
            bi += 1

        rest = block[bi:]
        pos = meaning = example = translation = point = ""
        j = 0
        while j < len(rest):
            cell = clean_cell(rest[j])
            # 괄호 해석이 줄바꿈으로 끊긴 경우("(... *If it had not been" + "for의 도치)") 이어 붙이기
            if cell.startswith(("(", "（")) and ")" not in cell and "）" not in cell:
                while j + 1 < len(rest):
                    tail = clean_cell(rest[j + 1])
                    cell = f"{cell} {tail}".strip()
                    j += 1
                    if ")" in tail or "）" in tail:
                        break
            if not cell:
                j += 1
                continue
            if not pos and _is_pos_token(cell):
                pos = norm_pos(cell)
                j += 1
                continue
            has_ko = bool(HANGUL.search(cell))
            eng = re.sub(r"[(（][^()（）]*[)）]", " ", cell)
            eng = re.sub(r"\s+", " ", eng).strip()
            if not has_ko and len(eng.split()) >= 3:
                sentence = eng
                # 예문이 두 줄로 나뉜 경우 이어 붙이기
                while (not re.search(r"[.!?]\s*$", sentence) and j + 1 < len(rest)):
                    tail = clean_cell(rest[j + 1])
                    if not tail or HANGUL.search(tail):
                        break
                    sentence = f"{sentence} {tail}"
                    j += 1
                if not example:
                    example = sentence
                j += 1
                continue
            if has_ko:
                if cell.startswith(("(", "（")):
                    _e, tr, pt = split_example_translation(cell)
                    if tr and not translation:
                        translation = tr
                        point = point or pt
                    elif not meaning:
                        meaning = clean_meaning(re.sub(r"[()（）]", "", cell))
                elif not meaning:
                    meaning = clean_meaning(cell)
                elif not translation:
                    translation = clean_meaning(re.sub(r"[()（）]", "", cell))
            j += 1

        if _is_header_block(phrase, meaning or translation):
            i = k
            continue

        if mode == "idiom":
            if HANGUL.search(phrase) and not LATIN.search(phrase):
                i = k
                continue
            if meaning or example:
                idioms.append({"phrase": phrase, "meaning": meaning, "example": example,
                               "translation": translation, "point": point})
        else:
            if meaning or example:
                words.append({"word": phrase, "pos": pos or guess_pos(meaning),
                              "meaning": meaning, "example": example, "translation": translation})
        i = k
    return words, idioms


def parse_text_blocks(text: str) -> Tuple[List[Dict], List[Dict]]:
    """일반 텍스트에서 단어·숙어를 추출 (PDF 폴백, TXT 에서도 사용)."""
    lines = [_norm_ws(l) for l in text.split("\n")]
    lines = [l for l in lines if l and not PAGE_NOISE.match(l)]

    v_words, v_idioms = _parse_vertical_blocks(lines)
    _line_words, _line_idioms = _parse_line_entries(lines)

    words: List[Dict] = list(v_words)
    idioms: List[Dict] = list(v_idioms)
    seen_w = {(w["word"] or "").lower() for w in words}
    seen_i = {(i["phrase"] or "").lower() for i in idioms}
    for w in _line_words:
        key = (w.get("word") or "").lower()
        if key and key not in seen_w:
            seen_w.add(key)
            words.append(w)
    for it in _line_idioms:
        key = (it.get("phrase") or "").lower()
        if key and key not in seen_i:
            seen_i.add(key)
            idioms.append(it)
    return words, idioms


def _parse_line_entries(lines: List[str]) -> Tuple[List[Dict], List[Dict]]:
    """한 줄 = 한 항목("단어 (형) 뜻", "단어 - 뜻") 형태를 읽는다."""
    words: List[Dict] = []
    idioms: List[Dict] = []
    mode = "word"
    i = 0
    seen = set()

    while i < len(lines):
        line = strip_numbering(lines[i])
        if not line:
            i += 1
            continue

        # 섹션 제목
        if len(line) <= 60 and HANGUL.search(line) and not LATIN.search(line):
            if SECTION_IDIOM.search(line):
                mode = "idiom"
                i += 1
                continue
            if SECTION_WORD.search(line) and not SECTION_IDIOM.search(line):
                mode = "word"
                i += 1
                continue

        parsed = _parse_entry_line(line, mode)
        if parsed:
            entry, kind = parsed
            # 이어지는 줄에서 예문/해석 보충
            j = i + 1
            extra_lines = []
            while j < len(lines) and j < i + 6:
                nxt = strip_numbering(lines[j])
                if not nxt:
                    j += 1
                    continue
                if _parse_entry_line(nxt, mode):
                    break
                if len(nxt) <= 60 and HANGUL.search(nxt) and SECTION_IDIOM.search(nxt):
                    break
                extra_lines.append(nxt)
                j += 1
            example, translation, point = _pick_example(entry, extra_lines)
            if not entry.get("example") and example:
                entry["example"] = example
            if not entry.get("translation") and translation:
                entry["translation"] = translation
            if kind == "idiom" and point and not entry.get("point"):
                entry["point"] = point

            key = (kind, (entry.get("word") or entry.get("phrase") or "").lower())
            if key[1] and key not in seen:
                seen.add(key)
                (words if kind == "word" else idioms).append(entry)
            i = j
            continue
        i += 1
    return words, idioms


def _parse_entry_line(line: str, mode: str) -> Optional[Tuple[Dict, str]]:
    """한 줄이 "단어 + 뜻" 항목인지 판정해 dict 로 변환."""
    if len(line) > 300:
        return None

    # 1) 단어 (형) 뜻
    m = RE_POS_PAREN.match(line)
    if m and mode == "word":
        word = clean_cell(m.group("word"))
        rest = m.group("rest")
        meaning, example, translation = _split_meaning_example(rest)
        if word and (meaning or example):
            return ({"word": word, "pos": norm_pos(m.group("pos")),
                     "meaning": meaning, "example": example, "translation": translation}, "word")

    # 2) 구분자 형태 : 단어 - 뜻 / 단어: 뜻 / 숙어 = 뜻
    m2 = (RE_IDIOM if mode == "idiom" else RE_SIMPLE).match(line)
    if m2:
        head = clean_cell(m2.group("phrase") if mode == "idiom" else m2.group("word"))
        rest = m2.group("rest")
        if LATIN.search(head) and not _looks_like_sentence(head) and HANGUL.search(rest):
            meaning, example, translation = _split_meaning_example(rest)
            if mode == "idiom":
                return ({"phrase": head, "meaning": meaning or clean_meaning(rest),
                         "example": example, "translation": translation, "point": ""}, "idiom")
            return ({"word": head, "pos": guess_pos(meaning), "meaning": meaning or clean_meaning(rest),
                     "example": example, "translation": translation}, "word")

    # 3) 탭/다중 공백으로 나뉜 열 : 단어  형  뜻
    parts = [p for p in re.split(r"\t+| {2,}|\s\|\s", line) if p.strip()]
    if len(parts) >= 2:
        head = clean_cell(parts[0])
        if LATIN.search(head) and len(head) <= 50 and not _looks_like_sentence(head):
            pos = norm_pos(parts[1]) if len(parts) > 1 and norm_pos(parts[1]) in POS_KO else ""
            rest_idx = 2 if pos else 1
            rest = " ".join(parts[rest_idx:])
            if HANGUL.search(rest):
                meaning, example, translation = _split_meaning_example(rest)
                kind = "idiom" if mode == "idiom" else "word"
                if kind == "idiom":
                    return ({"phrase": head, "meaning": meaning, "example": example,
                             "translation": translation, "point": ""}, "idiom")
                return ({"word": head, "pos": pos or guess_pos(meaning), "meaning": meaning,
                         "example": example, "translation": translation}, "word")

    # 4) 한글 뜻이 바로 이어지는 형태 : "ubiquitous 어디에나 있는"
    m4 = re.match(r"^(?P<word>[A-Za-z][A-Za-z'’\-]{1,29}(?:[ ][A-Za-z'’\-]+){0,3})\s+(?P<rest>[가-힣].*)$", line)
    if m4 and mode == "word" and not _looks_like_sentence(m4.group("word")):
        meaning = clean_meaning(m4.group("rest"))
        return ({"word": clean_cell(m4.group("word")), "pos": guess_pos(meaning),
                 "meaning": meaning, "example": "", "translation": ""}, "word")
    return None


def _split_meaning_example(rest: str) -> Tuple[str, str, str]:
    """'뜻 (+ 예문/해석)' 덩어리에서 뜻·예문·해석을 분리."""
    rest = _norm_ws(rest)
    if not rest:
        return "", "", ""
    # 예문이 같은 줄에 붙은 경우: 영어 문장이 나오는 지점에서 자른다
    m = re.search(r"(?<=[가-힣\)\]])[ ,;]*\s+([A-Z][A-Za-z'’\-]*(?:\s+[A-Za-z'’,\-]+){2,}[.!?])", rest)
    if m:
        meaning = clean_meaning(rest[:m.start()])
        example, translation, _ = split_example_translation(rest[m.start():])
        return meaning, example, translation
    if "(" in rest and ")" in rest and HANGUL.search(rest):
        head, _, _ = rest.partition("(")
        if HANGUL.search(head):
            example, translation, _ = split_example_translation(rest)
            return clean_meaning(head), example, translation
    if looks_english(rest) and _looks_like_sentence(rest):
        return "", clean_cell(rest), ""
    return clean_meaning(rest), "", ""


def _looks_like_sentence(s: str) -> bool:
    """문장(예문)인지 판별. 구문 표제어('in charge of ~')를 문장으로 오인하지 않도록 보수적으로."""
    s = (s or "").strip()
    if not LATIN.search(s):
        return False
    words = s.split()
    if len(words) >= 8:
        return True
    if re.search(r"[.!?]\s*$", s) and len(words) >= 3:
        return True
    # 대문자로 시작하고 4단어 이상이면 문장으로 본다 (예: "The plan is feasible")
    if len(words) >= 4 and s[:1].isupper() and re.search(r"\b(is|are|was|were|has|have|can|will|would|may|should|did|does|do)\b", s):
        return True
    return False


def _pick_example(entry: Dict, extra: List[str]) -> Tuple[str, str, str]:
    """항목 뒤에 따라오는 줄들에서 예문/해석을 고른다."""
    example, translation, point = "", "", ""
    word = (entry.get("word") or entry.get("phrase") or "").lower()
    word_head = re.split(r"[\s~]", word)[0] if word else ""
    for raw in extra:
        line = clean_cell(raw)
        if not line:
            continue
        parts = re.findall(r"[(（]([^()（）]*)[)）]", line)
        ko_parts = [p for p in parts if HANGUL.search(p)]
        eng = re.sub(r"[(（][^()（）]*[)）]", " ", line)
        eng = re.sub(r"\s+", " ", eng).strip(" -–—:,.")
        if not example and eng and LATIN.search(eng) and len(eng.split()) >= 3:
            example = clean_cell(eng + ("." if not eng.endswith((".", "!", "?")) else ""))
            if ko_parts:
                translation = clean_meaning(ko_parts[0])
                if "*" in translation:
                    translation, _, tail = translation.partition("*")
                    point = tail.strip(" .)")
                    translation = clean_meaning(translation)
            continue
        if example and not translation and HANGUL.search(line):
            translation = clean_meaning(re.sub(r"[()（）]", "", line))
            continue
        if not example and HANGUL.search(line):
            # 예문 없이 해석만 있는 경우는 뜻 보강으로 쓰지 않는다
            continue
    return example, translation, point


def guess_pos(meaning: str) -> str:
    m = (meaning or "").strip()
    if not m:
        return ""
    if re.search(r"(하다|된다|시키다|이다)$", m.split(",")[0].strip()):
        return "동"
    if m.endswith(("한", "는", "운", "인", "적인", "스러운", "로운")):
        return "형"
    return ""


# --------------------------------------------------------------------------- CSV / MD / TXT

CSV_ROLES = {
    "word": ("단어", "영단어", "표제어", "word", "vocab", "english", "어휘", "term"),
    "pos": ("품사", "pos", "part"),
    "meaning": ("뜻", "의미", "meaning", "definition", "해석", "번역"),
    "example": ("예문", "example", "sentence", "문장", "용례"),
    "translation": ("해석", "번역", "translation"),
    "phrase": ("숙어", "구문", "idiom", "phrase", "표현"),
    "point": ("포인트", "point", "tip"),
}


def _role_of(header: str) -> Optional[str]:
    h = (header or "").strip().lower().replace(" ", "")
    if not h:
        return None
    for role in ("example", "translation", "phrase", "point", "pos", "meaning", "word"):
        for k in CSV_ROLES[role]:
            if k.replace(" ", "") in h:
                return role
    return None


def parse_delimited(text: str, delimiter: Optional[str] = None) -> Dict:
    text = text.replace("\ufeff", "")
    if delimiter is None:
        try:
            delimiter = csv.Sniffer().sniff(text[:4000], delimiters=",\t;|").delimiter
        except Exception:
            delimiter = ","
    rows = [r for r in csv.reader(io.StringIO(text), delimiter=delimiter) if any(c.strip() for c in r)]
    if not rows:
        return {"words": [], "idioms": [], "notes": ["CSV에서 내용을 찾지 못했습니다."], "text": text}

    header = rows[0]
    roles = {}
    for i, cell in enumerate(header):
        role = _role_of(cell)
        if role and role not in roles:
            roles[role] = i
    has_header = ("word" in roles or "phrase" in roles) and len(roles) >= 2
    data = rows[1:] if has_header else rows
    if not has_header:
        ncol = max(len(r) for r in data)
        roles = {k: v for k, v in zip(
            ["word", "pos", "meaning", "example", "translation"][:ncol], range(ncol))}

    words, idioms = [], []
    for row in data:
        def g(role):
            idx = roles.get(role)
            if idx is None or idx >= len(row):
                return ""
            return row[idx].strip()

        word = clean_cell(g("word"))
        phrase = clean_cell(g("phrase"))
        pos_raw = clean_cell(g("pos"))
        meaning = clean_meaning(g("meaning"))
        example_raw = g("example")
        example, ex_tr, point = split_example_translation(example_raw)
        translation = clean_meaning(g("translation")) or ex_tr
        # 품사 칸에 '숙어/구문'이라고 적힌 단어장도 숙어로 분류
        if not phrase and pos_raw in ("숙어", "구문", "숙어/구문", "숙어·구문", "idiom", "phrase"):
            phrase, word = word, ""
        if phrase and not word:
            idioms.append({"phrase": phrase, "meaning": meaning, "example": example,
                           "translation": translation, "point": clean_cell(g("point")) or point})
        elif word and LATIN.search(word):
            words.append({"word": word, "pos": norm_pos(g("pos")) or guess_pos(meaning),
                          "meaning": meaning, "example": example, "translation": translation})
    notes = [] if has_header else ["CSV 헤더를 찾지 못해 열 순서(단어·품사·뜻·예문·해석)로 읽었습니다."]
    return {"words": words, "idioms": idioms, "notes": notes, "text": text}


def parse_markdown(text: str) -> Dict:
    lines = text.split("\n")
    table_lines = []
    for ln in lines:
        if ln.strip().startswith("|"):
            table_lines.append(ln)
    if table_lines:
        rows = []
        for ln in table_lines:
            cells = [c.strip() for c in ln.strip().strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                continue
            rows.append(cells)
        if rows:
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerows(rows)
            res = parse_delimited(buf.getvalue(), delimiter=",")
            if res["words"] or res["idioms"]:
                res["text"] = text
                return res
    # 표가 없으면 일반 텍스트 규칙
    words, idioms = parse_text_blocks(text)
    return {"words": words, "idioms": idioms, "notes": [], "text": text}


def parse_txt(text: str) -> Dict:
    # 탭/쉼표로 정리된 단어장이면 표로 먼저 시도
    lines = [l for l in text.split("\n") if l.strip()]
    tabbed = sum(1 for l in lines[:40] if l.count("\t") >= 2)
    if tabbed >= max(3, len(lines[:40]) // 3):
        return parse_delimited(text, delimiter="\t")
    words, idioms = parse_text_blocks(text)
    return {"words": words, "idioms": idioms, "notes": [], "text": text}


# --------------------------------------------------------------------------- meta

def detect_meta(text: str, filename: str) -> Dict:
    """문서 앞부분에서 제목·배지·Day 표기를 추정한다. (영상에 그대로 쓰이므로 보수적으로)"""
    text = (text or "").replace("\u00a0", " ")
    lines = [l.strip().strip("#").strip() for l in text.split("\n") if l.strip()][:3]

    day_label = ""
    m = re.search(r"\b(Day|DAY|day)\s*[-–]?\s*(\d{1,3})\b", text)
    if m:
        day_label = f"Day {m.group(2)}"
    else:
        m2 = re.search(r"(제\s*\d{1,3}\s*일|\d{1,3}\s*일차)", text)
        if m2:
            day_label = m2.group(1).replace(" ", "")

    def usable(line: str) -> bool:
        if not line or len(line) > 40:
            return False
        if line.count(",") >= 2 or "|" in line:
            return False
        if re.search(r"(품사|예문|해석|표제어|뜻풀이)", line):
            return False
        if re.search(r"(예상문제|정답표|상세\s*해설|PART\s*\d|문항)", line, re.IGNORECASE):
            return False
        if re.match(r"^[\d①-⑳]+\s*[번.번]", line):
            return False
        # 날짜·Day 카운트가 들어간 머리말은 제목으로 쓰지 않는다
        if re.search(r"(\d{4}\s*년|\d{1,2}\s*월\s*\d{1,2}\s*일|Day\s*\d|\d{1,2}\s*/\s*\d{1,2})", line):
            return False
        return bool(HANGUL.search(line) or LATIN.search(line))

    title = ""
    for line in lines:
        if usable(line):
            title = line
            break

    badge = "2028·2030 수능 대비" if "수능" in text[:4000] else ""
    return {"title": title, "badge": badge, "day_label": day_label,
            "source": filename}


def summarize(result: Dict) -> str:
    return (f"단어 {len(result['words'])}개, 숙어·구문 {len(result['idioms'])}개를 찾았습니다.")


# --------------------------------------------------------------------------- 공개 API

def parse_document(data: bytes, filename: str) -> Dict:
    """파일 바이트 + 파일명 → 파싱 결과 dict"""
    name = (filename or "").strip()
    ext = os.path.splitext(name)[1].lower()
    engine = "rule"

    if ext == ".pdf" or data[:4] == b"%PDF":
        try:
            res = parse_pdf(data)
        except Exception as e:  # PyMuPDF 미설치/손상 파일
            res = {"words": [], "idioms": [],
                   "notes": [f"PDF를 읽지 못했습니다: {e}. 'pip install pymupdf' 후 다시 시도해 주세요."],
                   "text": ""}
    else:
        for enc in ("utf-8-sig", "utf-8", "cp949", "euc-kr", "latin-1"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            text = data.decode("utf-8", "ignore")

        if ext in (".csv", ".tsv"):
            res = parse_delimited(text, delimiter="\t" if ext == ".tsv" else None)
        elif ext in (".md", ".markdown"):
            res = parse_markdown(text)
        else:
            res = parse_txt(text)
        if ext in (".csv", ".tsv", ".md", ".markdown"):
            engine = "table"

    text = res.get("text", "") or ""
    meta = detect_meta(text, name)
    words = _dedupe(res.get("words", []))
    idioms = _dedupe(res.get("idioms", []), key="phrase")

    # 품사·뜻이 비어 있으면 최소한의 보정
    for w in words:
        if not w.get("pos"):
            w["pos"] = guess_pos(w.get("meaning", ""))

    notes = list(res.get("notes", []))
    if not words and not idioms:
        notes.append("단어를 찾지 못했습니다. 파일에 '단어 / 뜻' 형태의 목록이 있는지 확인하거나, "
                     "AI 추출 옵션을 사용해 보세요.")

    meta.update({"word_count": len(words), "idiom_count": len(idioms),
                 "engine": engine, "chars": len(text)})
    return {"words": words[:200], "idioms": idioms[:50], "meta": meta, "notes": notes}


def _dedupe(items: List[Dict], key: str = "word") -> List[Dict]:
    out, seen = [], set()
    for it in items:
        k = (it.get(key) or "").strip().lower()
        if not k or k in seen:
            continue
        seen.add(k)
        out.append(it)
    return out


if __name__ == "__main__":  # 간단 CLI: python parser.py 파일 경로
    import json
    import sys

    path = sys.argv[1]
    with open(path, "rb") as f:
        out = parse_document(f.read(), os.path.basename(path))
    print(json.dumps(out, ensure_ascii=False, indent=2))
