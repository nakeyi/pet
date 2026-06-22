from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import re
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

from .config import (
    ASSETS_DIR_NAME,
    COURSE_FALLBACK_NAME,
    JSON_DIR_NAME,
    MARKDOWN_DIR_NAME,
    OUTPUT_ROOT_NAME,
    RESOURCE_INDEX_NAME,
    RESOURCES_DIR_NAME,
    default_output_root,
)
from .extractors import extract_source
from .markdown import render_markdown
from .schema import AssetRecord, BlockRecord, DocumentRecord, KnowledgeNode
from .utils import (
    derive_course_candidate,
    ensure_parent,
    normalize_whitespace,
    read_json,
    safe_name,
    safe_stem,
    sha1_hex,
    slugify_relative_path,
    stable_short_id,
    to_posix,
    write_json,
)


CourseLookup = Callable[[Dict[str, Any]], Optional[str]]


@dataclass
class ConversionResult:
    record: DocumentRecord
    json_path: Path
    markdown_path: Path
    resource_index_path: Path

    def to_dict(self) -> Dict[str, Any]:
        return {
            "record": self.record.to_dict(),
            "json_path": to_posix(self.json_path),
            "markdown_path": to_posix(self.markdown_path),
            "resource_index_path": to_posix(self.resource_index_path),
        }


class CourseNameResolver:
    def __init__(self, publisher_lookup: Optional[CourseLookup] = None) -> None:
        self.publisher_lookup = publisher_lookup

    def resolve(self, source_path: Path, extracted: Dict[str, Any], relative_path: Path) -> str:
        title = normalize_whitespace(extracted.get("title") or "")
        content_preview = self._build_content_preview(extracted.get("blocks") or [])
        source_type = str(extracted.get("source_type") or "").lower()
        source_ext = str(extracted.get("source_ext") or source_path.suffix.lower()).lower()
        paper_like_pdf = source_type == "pdf" and source_ext == ".pdf" and self._looks_like_academic_pdf(
            title,
            extracted.get("blocks") or [],
        )
        if self.publisher_lookup is not None:
            try:
                looked_up = self.publisher_lookup(
                    {
                        "source_file": str(source_path),
                        "relative_path": str(relative_path),
                        "title": title,
                        "content_preview": content_preview,
                        "extract_method": extracted.get("extract_method"),
                    }
                )
                if looked_up:
                    return safe_name(looked_up, fallback=COURSE_FALLBACK_NAME, max_length=80)
            except Exception:
                pass
        candidates = []
        if not paper_like_pdf:
            candidates.extend(self._build_content_candidates(title, source="title"))
            candidates.extend(self._build_content_candidates(content_preview, source="preview"))
        candidates.extend(self._build_path_candidates(relative_path))
        if not paper_like_pdf:
            candidates.extend(self._build_content_candidates(source_path.stem, source="stem"))
        best_candidate = self._pick_best_candidate(candidates)
        if best_candidate:
            return safe_name(best_candidate, fallback=COURSE_FALLBACK_NAME, max_length=80)
        if paper_like_pdf:
            return safe_name(COURSE_FALLBACK_NAME, fallback=COURSE_FALLBACK_NAME, max_length=80)
        candidate = derive_course_candidate(title, safe_stem(source_path))
        if candidate and candidate != safe_stem(source_path):
            return safe_name(candidate, fallback=COURSE_FALLBACK_NAME, max_length=80)
        if content_preview:
            return safe_name(derive_course_candidate(content_preview, safe_stem(source_path)), fallback=COURSE_FALLBACK_NAME, max_length=80)
        return safe_name(safe_stem(source_path), fallback=COURSE_FALLBACK_NAME, max_length=80)

    def _build_content_preview(self, blocks: Iterable[Any]) -> str:
        titles: List[str] = []
        for block in blocks:
            if isinstance(block, BlockRecord):
                text = normalize_whitespace(block.title or block.text)
            elif isinstance(block, dict):
                text = normalize_whitespace(block.get("title") or block.get("text"))
            else:
                text = normalize_whitespace(getattr(block, "text", ""))
            if text and not self._looks_like_noise_line(text):
                titles.append(text)
            if len(titles) >= 5:
                break
        return "\n".join(titles)

    def _build_content_candidates(self, value: str, source: str) -> List[Dict[str, str]]:
        text = normalize_whitespace(value)
        if not text:
            return []
        candidates: List[Dict[str, str]] = []
        for line in [item.strip() for item in re.split(r"[\r\n]+", text) if item.strip()]:
            cleaned = self._normalize_course_label(line)
            if cleaned:
                candidates.append({"value": cleaned, "source": source})
        cleaned = self._normalize_course_label(text)
        if cleaned:
            candidates.append({"value": cleaned, "source": source})
        return candidates

    def _build_path_candidates(self, relative_path: Path) -> List[Dict[str, str]]:
        candidates: List[Dict[str, str]] = []
        parts = list(Path(relative_path).parts[:-1])
        for index, part in enumerate(reversed(parts)):
            cleaned = self._normalize_course_label(part)
            if cleaned:
                candidates.append({"value": cleaned, "source": "path"})
            if index >= 2:
                break
        return candidates

    def _pick_best_candidate(self, candidates: List[Dict[str, str]]) -> str:
        best_value = ""
        best_score = float("-inf")
        for item in candidates:
            value = normalize_whitespace(item.get("value") or "")
            if not value:
                continue
            score = self._score_course_candidate(value, item.get("source") or "")
            if score > best_score:
                best_value = value
                best_score = score
        return best_value

    def _score_course_candidate(self, value: str, source: str) -> float:
        chinese_count = len(re.findall(r"[\u4e00-\u9fff]", value))
        latin_count = len(re.findall(r"[A-Za-z]", value))
        digit_count = len(re.findall(r"\d", value))
        noise_hits = sum(1 for token in [
            "课件",
            "教案",
            "题库",
            "答案",
            "教材",
            "资料",
            "程序",
            "视频",
            "配套",
            "大纲",
            "实验",
            "PPT",
            "PDF",
            "doc",
            "docx",
        ] if token.lower() in value.lower())
        score = 0.0
        score += min(chinese_count, 20) * 1.8
        score += min(latin_count, 8) * 0.3
        score -= min(digit_count, 6) * 1.1
        score -= noise_hits * 4.0
        if source == "path":
            score += 4.5
        elif source == "title":
            score += 3.0
        elif source == "preview":
            score += 1.5
        elif source == "stem":
            score += 1.0
        if len(value) > 40:
            score -= min(len(value) - 40, 40) * 0.35
        if len(value) < 4:
            score -= 6.0
        if self._looks_like_noise_line(value):
            score -= 8.0
        return score

    def _normalize_course_label(self, value: str) -> str:
        text = normalize_whitespace(value)
        if not text:
            return ""
        parts = [item.strip() for item in re.split(r"[\r\n]+", text) if item.strip()]
        if parts:
            first_meaningful = ""
            for part in parts:
                if not self._looks_like_noise_line(part):
                    first_meaningful = part
                    break
            text = first_meaningful or parts[0]
        text = text.replace("【", " ").replace("】", " ").replace("《", " ").replace("》", " ")
        text = text.replace("（", " ").replace("）", " ").replace("(", " ").replace(")", " ")
        text = text.replace("/", " ").replace("\\", " ").replace("|", " ")
        text = re.sub(r"^\s*(?:第[\d一二三四五六七八九十百千]+[章节课篇]|chapter\s*\d+|chap\s*\d+|part\s*\d+|模块\s*\d+|单元\s*\d+|lesson\s*\d+)\s*[:：.\-、\s]*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"^\s*[\d一二三四五六七八九十百千]+[\.\-、\s]+", "", text)
        text = re.sub(r"\s+", " ", text).strip()
        text = re.sub(r"(\S+)(\s+\1\b)+", r"\1", text)
        for token in [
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
        ]:
            text = text.replace(token, "")
        text = text.strip(" .,_-【】[]()（）《》")
        if self._looks_like_noise_line(text):
            return ""
        return normalize_whitespace(text)

    def _looks_like_noise_line(self, value: str) -> bool:
        text = normalize_whitespace(value)
        if not text:
            return True
        lowered = text.lower()
        noise_keywords = [
            "仅供教学使用",
            "本中所用部分图片",
            "图片、视频等",
            "均来自于网络",
            "作者",
            "编著",
            "编者",
            "主编",
            "责任编辑",
            "学院",
            "大学",
            "邮箱",
            "e-mail",
            "联系方式",
            "出版",
            "出版社",
            "目录",
            "前言",
            "摘要",
            "关键词",
            "声明",
            "copyright",
        ]
        if any(keyword.lower() in lowered for keyword in noise_keywords):
            return True
        if re.match(r"^(?:第[\d一二三四五六七八九十百千]+[章节课篇]|chapter\s*\d+|chap\s*\d+|part\s*\d+|module\s*\d+|模块\s*\d+)\b", text, flags=re.IGNORECASE):
            return True
        if len(re.findall(r"[\u4e00-\u9fff]", text)) < 2:
            return True
        if len(text) > 120 and any(marker in text for marker in ["课程", "教案", "课件", "仅供", "教学使用"]):
            return True
        return False

    def _looks_like_academic_pdf(self, title: str, blocks: Iterable[Any]) -> bool:
        title_text = normalize_whitespace(title)
        title_lower = title_text.lower()
        signals = 0
        academic_markers = [
            "摘要",
            "关键词",
            "参考文献",
            "作者简介",
            "基金项目",
            "收稿日期",
            "doi",
            "中图分类号",
            "文献标识码",
            "abstract",
            "keywords",
            "references",
        ]
        if any(marker in title_lower for marker in academic_markers):
            signals += 2
        author_line_pattern = re.compile(r"^[\u4e00-\u9fff]{2,4}(?:[，,、]\s*[\u4e00-\u9fff]{2,4}){1,}")
        affiliation_pattern = re.compile(r"(大学|学院|研究院|实验室|出版社|期刊|journal|university|institute)", re.IGNORECASE)
        for index, block in enumerate(blocks):
            if index >= 6:
                break
            if isinstance(block, BlockRecord):
                text = normalize_whitespace(block.title or block.text)
            elif isinstance(block, dict):
                text = normalize_whitespace(block.get("title") or block.get("text"))
            else:
                text = normalize_whitespace(getattr(block, "text", ""))
            if not text:
                continue
            lowered = text.lower()
            if any(marker in lowered for marker in academic_markers):
                signals += 2
            if author_line_pattern.search(text):
                signals += 2
            if affiliation_pattern.search(text):
                signals += 1
            if re.match(r"^\s*第?\s*[一二三四五六七八九十\d]+\s*[章节篇部分]\b", text):
                signals -= 1
        if len(title_text) >= 12 and sum(1 for char in title_text if char.isdigit()) >= 1:
            signals += 1
        return signals >= 3


class KnowledgeBaseConverter:
    def __init__(
        self,
        input_root: Path,
        output_root: Optional[Path] = None,
        publisher_lookup: Optional[CourseLookup] = None,
    ) -> None:
        self.input_root = Path(input_root).resolve()
        self.output_root = Path(output_root).resolve() if output_root else default_output_root(self.input_root).resolve()
        self.resolver = CourseNameResolver(publisher_lookup=publisher_lookup)

    def iter_source_files(self) -> Iterable[Path]:
        for path in self.input_root.rglob("*"):
            if not path.is_file():
                continue
            if self.output_root in path.parents:
                continue
            if path.suffix.lower() in {".doc", ".docx", ".pdf", ".ppt", ".pptx"}:
                yield path

    def convert_tree(self) -> List[ConversionResult]:
        results: List[ConversionResult] = []
        for source_path in self.iter_source_files():
            results.append(self.convert_file(source_path))
        return results

    def convert_file(self, source_path: Path) -> ConversionResult:
        source_path = Path(source_path)
        extracted = extract_source(source_path)
        relative_path = source_path.relative_to(self.input_root)
        content_hash = sha1_hex(source_path.read_bytes())
        extracted_at = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        title = normalize_whitespace(extracted.get("title") or safe_stem(source_path))
        course_name = self.resolver.resolve(source_path, extracted, relative_path)
        source_type = str(extracted.get("source_type") or "unknown")
        source_ext = str(extracted.get("source_ext") or source_path.suffix.lower())
        extract_method = str(extracted.get("extract_method") or "unknown")
        errors = list(extracted.get("errors") or [])
        doc_id = "doc_%s" % stable_short_id("%s|%s|%s" % (relative_path.as_posix(), content_hash, title))

        course_root = self.output_root / safe_name(course_name, fallback=COURSE_FALLBACK_NAME)
        json_dir = course_root / JSON_DIR_NAME
        markdown_dir = course_root / MARKDOWN_DIR_NAME
        resources_dir = course_root / RESOURCES_DIR_NAME
        assets_dir = course_root / ASSETS_DIR_NAME / doc_id
        json_path = json_dir / ("%s.json" % slugify_relative_path(relative_path))
        markdown_path = markdown_dir / ("%s.md" % slugify_relative_path(relative_path))
        resource_index_path = resources_dir / RESOURCE_INDEX_NAME

        block_records = self._normalize_blocks(extracted.get("blocks") or [])
        asset_records = self._write_assets(source_path, assets_dir, extracted.get("assets") or [], doc_id, relative_path)
        self._attach_asset_paths(block_records, asset_records)
        knowledge_nodes = self._build_knowledge_nodes(doc_id, title, course_name, block_records, asset_records)
        markdown_text = render_markdown(block_records)

        record = DocumentRecord(
            doc_id=doc_id,
            source_file=to_posix(source_path),
            source_type=source_type,
            source_ext=source_ext,
            title=title,
            course_name=course_name,
            relative_path=to_posix(relative_path),
            extracted_at=extracted_at,
            content_hash=content_hash,
            extract_method=extract_method,
            blocks=block_records,
            knowledge_nodes=knowledge_nodes,
            markdown_path=to_posix(markdown_path.relative_to(self.output_root)),
            json_path=to_posix(json_path.relative_to(self.output_root)),
            resource_index_path=to_posix(resource_index_path.relative_to(self.output_root)),
            assets=asset_records,
            errors=errors,
        )

        self._write_outputs(record, markdown_text, json_path, markdown_path, asset_records, source_path, resource_index_path)
        return ConversionResult(
            record=record,
            json_path=json_path,
            markdown_path=markdown_path,
            resource_index_path=resource_index_path,
        )

    def _normalize_blocks(self, blocks: Iterable[Any]) -> List[BlockRecord]:
        normalized: List[BlockRecord] = []
        for index, block in enumerate(blocks, start=1):
            if isinstance(block, BlockRecord):
                normalized.append(block)
                continue
            if not isinstance(block, dict):
                continue
            normalized.append(
                BlockRecord(
                    block_id=str(block.get("block_id") or "block_%04d" % index),
                    order=int(block.get("order") or index),
                    block_type=str(block.get("block_type") or block.get("type") or "paragraph"),
                    heading_level=int(block.get("heading_level") or 0),
                    title=str(block.get("title") or ""),
                    text=str(block.get("text") or ""),
                    page_index=block.get("page_index"),
                    slide_index=block.get("slide_index"),
                    parent_block_id=block.get("parent_block_id"),
                    assets=list(block.get("assets") or []),
                    source_ref=dict(block.get("source_ref") or {}),
                )
            )
        normalized.sort(key=lambda item: (item.page_index or item.slide_index or 0, item.order))
        return normalized

    def _write_assets(
        self,
        source_path: Path,
        assets_dir: Path,
        assets: Iterable[Any],
        doc_id: str,
        relative_path: Path,
    ) -> List[AssetRecord]:
        normalized: List[AssetRecord] = []
        for index, asset in enumerate(assets, start=1):
            if isinstance(asset, AssetRecord):
                record = asset
            elif isinstance(asset, dict):
                record = AssetRecord(
                    asset_id=str(asset.get("asset_id") or "asset_%04d" % index),
                    asset_type=str(asset.get("asset_type") or asset.get("type") or "asset"),
                    file_name=str(asset.get("file_name") or "asset_%04d.bin" % index),
                    relative_path=str(asset.get("relative_path") or ""),
                    mime_type=str(asset.get("mime_type") or ""),
                    page_index=asset.get("page_index"),
                    slide_index=asset.get("slide_index"),
                    block_id=asset.get("block_id"),
                    caption=asset.get("caption"),
                    source_ref=dict(asset.get("source_ref") or {}),
                    binary=asset.get("binary"),
                )
            else:
                continue

            if record.binary is not None:
                target_path = assets_dir / record.file_name
                ensure_parent(target_path)
                target_path.write_bytes(record.binary)
                record.relative_path = to_posix(target_path.relative_to(self.output_root))
            elif not record.relative_path:
                record.relative_path = ""
            normalized.append(record)
        return normalized

    def _attach_asset_paths(self, blocks: List[BlockRecord], assets: List[AssetRecord]) -> None:
        lookup = {asset.asset_id: asset for asset in assets}
        for block in blocks:
            resolved: List[Dict[str, Any]] = []
            for asset_ref in block.assets or []:
                asset_id = asset_ref.get("asset_id") if isinstance(asset_ref, dict) else None
                if not asset_id or asset_id not in lookup:
                    continue
                asset = lookup[asset_id]
                resolved.append(
                    {
                        "asset_id": asset.asset_id,
                        "asset_type": asset.asset_type,
                        "file_name": asset.file_name,
                        "relative_path": asset.relative_path,
                        "mime_type": asset.mime_type,
                    }
                )
            block.assets = resolved

    def _build_knowledge_nodes(
        self,
        doc_id: str,
        title: str,
        course_name: str,
        blocks: List[BlockRecord],
        assets: List[AssetRecord],
    ) -> List[KnowledgeNode]:
        nodes: List[KnowledgeNode] = []
        doc_summary = ""
        for block in blocks:
            if block.block_type in {"heading", "paragraph"} and normalize_whitespace(block.text):
                doc_summary = normalize_whitespace(block.text)[:120]
                break
        nodes.append(
            KnowledgeNode(
                node_id="%s_root" % doc_id,
                title=title,
                aliases=[course_name, title],
                source_block_ids=[block.block_id for block in blocks[:3]],
                summary=doc_summary or title,
                tags=["document", "course"],
                related_assets=[asset.to_dict() for asset in assets[:3]],
            )
        )

        current_heading: Optional[BlockRecord] = None
        collected: List[str] = []
        collected_assets: List[AssetRecord] = []
        for block in blocks:
            if block.block_type == "heading":
                if current_heading is not None:
                    nodes.append(
                        KnowledgeNode(
                            node_id="%s_%s" % (doc_id, current_heading.block_id),
                            title=current_heading.title or current_heading.text,
                            aliases=[current_heading.text],
                            source_block_ids=[current_heading.block_id] + collected[:5],
                            summary=" ".join(collected[:2])[:160],
                            tags=["heading", "level_%s" % (current_heading.heading_level or 1)],
                            related_assets=[asset.to_dict() for asset in collected_assets[:5]],
                        )
                    )
                current_heading = block
                collected = []
                collected_assets = []
                continue
            if current_heading is not None and normalize_whitespace(block.text):
                collected.append(block.block_id)
                for asset_ref in block.assets or []:
                    asset_id = asset_ref.get("asset_id")
                    asset = next((item for item in assets if item.asset_id == asset_id), None)
                    if asset:
                        collected_assets.append(asset)
        if current_heading is not None:
            nodes.append(
                KnowledgeNode(
                    node_id="%s_%s" % (doc_id, current_heading.block_id),
                    title=current_heading.title or current_heading.text,
                    aliases=[current_heading.text],
                    source_block_ids=[current_heading.block_id] + collected[:5],
                    summary=" ".join(collected[:2])[:160],
                    tags=["heading", "level_%s" % (current_heading.heading_level or 1)],
                    related_assets=[asset.to_dict() for asset in collected_assets[:5]],
                )
            )
        return nodes

    def _write_outputs(
        self,
        record: DocumentRecord,
        markdown_text: str,
        json_path: Path,
        markdown_path: Path,
        assets: List[AssetRecord],
        source_path: Path,
        resource_index_path: Path,
    ) -> None:
        ensure_parent(json_path)
        ensure_parent(markdown_path)
        ensure_parent(resource_index_path)
        write_json(json_path, record.to_dict())
        markdown_path.write_text(markdown_text, encoding="utf-8")
        self._update_resource_index(record, assets, source_path, resource_index_path)

    def _update_resource_index(
        self,
        record: DocumentRecord,
        assets: List[AssetRecord],
        source_path: Path,
        resource_index_path: Path,
    ) -> None:
        payload = read_json(resource_index_path, default={"docs": []})
        docs = [item for item in payload.get("docs", []) if item.get("doc_id") != record.doc_id]
        docs.append(
            {
                "doc_id": record.doc_id,
                "title": record.title,
                "course_name": record.course_name,
                "source_file": record.source_file,
                "relative_path": record.relative_path,
                "json_path": record.json_path,
                "markdown_path": record.markdown_path,
                "resource_index_path": record.resource_index_path,
                "content_hash": record.content_hash,
                "extract_method": record.extract_method,
                "assets": [asset.to_dict() for asset in assets],
                "errors": record.errors,
            }
        )
        docs.sort(key=lambda item: (item.get("course_name", ""), item.get("relative_path", "")))
        write_json(resource_index_path, {"docs": docs})


def convert_knowledge_base(
    input_root: str | Path,
    output_root: Optional[str | Path] = None,
    publisher_lookup: Optional[CourseLookup] = None,
) -> List[Dict[str, Any]]:
    converter = KnowledgeBaseConverter(
        Path(input_root),
        Path(output_root) if output_root else None,
        publisher_lookup=publisher_lookup,
    )
    return [result.to_dict() for result in converter.convert_tree()]
