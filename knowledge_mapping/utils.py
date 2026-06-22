from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Iterable, List, Sequence


INVALID_PATH_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
MULTI_SPACE = re.compile(r"\s+")


def sha1_hex(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def sha1_text(text: str) -> str:
    return sha1_hex(str(text or "").encode("utf-8"))


def stable_short_id(text: str, length: int = 12) -> str:
    return sha1_text(text)[:length]


def ensure_parent(path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def safe_name(value: str, fallback: str = "untitled", max_length: int = 80) -> str:
    text = MULTI_SPACE.sub(" ", str(value or "")).strip()
    text = INVALID_PATH_CHARS.sub("_", text)
    text = text.strip(" .")
    if not text:
        text = fallback
    else:
        visible_chars = [char for char in text if char not in {"_", "-", "."}]
        if not visible_chars:
            text = fallback
    if not text:
        text = fallback
    if len(text) > max_length:
        text = text[:max_length].rstrip(" ._")
    return text or fallback


def safe_stem(path: Path) -> str:
    return safe_name(Path(path).stem, fallback="document")


def normalize_whitespace(value: str) -> str:
    return MULTI_SPACE.sub(" ", str(value or "")).strip()


def flatten_text(chunks: Iterable[Any]) -> str:
    parts: List[str] = []
    for chunk in chunks:
        if isinstance(chunk, str):
            text = normalize_whitespace(chunk)
            if text:
                parts.append(text)
            continue
        if isinstance(chunk, dict):
            text = normalize_whitespace(chunk.get("text"))
            if text:
                parts.append(text)
            continue
        text = normalize_whitespace(getattr(chunk, "text", ""))
        if text:
            parts.append(text)
    return "\n".join(parts)


def strip_course_noise(value: str) -> str:
    text = normalize_whitespace(value)
    noise_tokens = [
        "课程大纲",
        "教学大纲",
        "实验大纲",
        "教学计划",
        "教案",
        "课件",
        "题库",
        "答案",
        "讲义",
        "资料",
        "程序",
        "教材",
        "配套资料",
        "配套",
        "PPT",
        "ppt",
        "PDF",
        "pdf",
        "DOC",
        "doc",
        "DOCX",
        "docx",
    ]
    for token in noise_tokens:
        text = text.replace(token, "")
    text = re.sub(r"^[\s\-\–\—\_]+", "", text)
    text = re.sub(r"[\s\-\–\—\_]+$", "", text)
    text = text.strip("《》<>【】[]()（）")
    return normalize_whitespace(text)


def derive_course_candidate(title: str, fallback_name: str) -> str:
    candidate = strip_course_noise(title)
    if candidate:
        return candidate
    return safe_name(fallback_name, fallback="未识别课程")


def slugify_relative_path(path: Path) -> str:
    parts = [safe_name(part, fallback="segment") for part in Path(path).parts]
    return "__".join(part for part in parts if part not in ("", os.sep))


def write_json(path: Path, data: Any) -> None:
    path = ensure_parent(Path(path))
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def read_json(path: Path, default: Any = None) -> Any:
    target = Path(path)
    if not target.exists():
        return default
    return json.loads(target.read_text(encoding="utf-8"))


def to_posix(path: Path) -> str:
    return Path(path).as_posix()


def dedupe_preserve_order(items: Sequence[Any]) -> List[Any]:
    seen = set()
    result: List[Any] = []
    for item in items:
        marker = json.dumps(item, ensure_ascii=False, sort_keys=True) if isinstance(item, (dict, list)) else str(item)
        if marker in seen:
            continue
        seen.add(marker)
        result.append(item)
    return result
