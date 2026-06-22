from __future__ import annotations

import io
import mimetypes
import os
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .config import SUPPORTED_EXTENSIONS
from .schema import AssetRecord, BlockRecord
from .utils import flatten_text, normalize_whitespace, safe_name, safe_stem


try:
    from docx import Document as DocxDocument
    from docx.document import Document as DocxDocumentType
    from docx.oxml.text.paragraph import CT_P
    from docx.oxml.table import CT_Tbl
    from docx.table import Table as DocxTable
    from docx.text.paragraph import Paragraph as DocxParagraph
except Exception:  # pragma: no cover
    DocxDocument = None  # type: ignore[assignment]
    DocxDocumentType = Any  # type: ignore[assignment]
    CT_P = CT_Tbl = None  # type: ignore[assignment]
    DocxTable = DocxParagraph = None  # type: ignore[assignment]


try:
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
except Exception:  # pragma: no cover
    Presentation = None  # type: ignore[assignment]
    MSO_SHAPE_TYPE = None  # type: ignore[assignment]


try:
    import fitz  # type: ignore
except Exception:  # pragma: no cover
    fitz = None  # type: ignore[assignment]


def _guess_mime_and_ext(file_name: str, fallback_ext: str = "") -> Tuple[str, str]:
    mime, ext = mimetypes.guess_type(file_name)
    if not ext and fallback_ext:
        ext = fallback_ext if fallback_ext.startswith(".") else "." + fallback_ext
    return mime or "application/octet-stream", ext or ""


def _block_type_from_heading_level(level: int) -> str:
    return "heading" if level and level > 0 else "paragraph"


def _heading_level_from_style(style_name: str) -> int:
    match = re.search(r"Heading\s*(\d+)", str(style_name or ""), re.IGNORECASE)
    if match:
        return max(1, min(6, int(match.group(1))))
    return 0


def _iter_docx_blocks(document: DocxDocumentType) -> Iterable[Any]:
    body = document.element.body
    for child in body.iterchildren():
        if CT_P is not None and isinstance(child, CT_P):
            yield DocxParagraph(child, document)
        elif CT_Tbl is not None and isinstance(child, CT_Tbl):
            yield DocxTable(child, document)


def _extract_docx_table_rows(table: Any) -> List[List[str]]:
    rows: List[List[str]] = []
    for row in table.rows:
        rows.append([normalize_whitespace(cell.text) for cell in row.cells])
    return rows


def _extract_docx_images(paragraph: Any, document: Any, source_stem: str, order_index: int, page_index: Optional[int]) -> List[AssetRecord]:
    assets: List[AssetRecord] = []
    run_index = 0
    for run in paragraph.runs:
        embed_ids = run._element.xpath(".//a:blip/@r:embed")
        if not embed_ids:
            run_index += 1
            continue
        for embed_id in embed_ids:
            rel_part = document.part.related_parts.get(embed_id)
            if rel_part is None:
                continue
            blob = getattr(rel_part, "blob", None)
            content_type = getattr(rel_part, "content_type", "")
            mime_type, ext = _guess_mime_and_ext(source_stem, "")
            if content_type:
                mime_type = content_type
            if mime_type == "application/octet-stream":
                mime_type, ext = _guess_mime_and_ext("image.png")
            if not ext and content_type:
                ext = mimetypes.guess_extension(content_type) or ".png"
            file_name = "%s_docx_%s%s" % (safe_stem(Path(source_stem)), order_index, ext or ".png")
            asset_id = "asset_%s" % safe_name("%s_%s" % (source_stem, embed_id), fallback="asset", max_length=50)
            assets.append(
                AssetRecord(
                    asset_id=asset_id,
                    asset_type="image",
                    file_name=file_name,
                    mime_type=mime_type,
                    page_index=page_index,
                    caption=normalize_whitespace(paragraph.text),
                    source_ref={
                        "kind": "docx_inline_image",
                        "run_index": run_index,
                        "embed_id": embed_id,
                    },
                    binary=blob,
                )
            )
        run_index += 1
    return assets


def extract_docx(path: Path) -> Dict[str, Any]:
    if path.suffix.lower() == ".doc":
        return {
            "source_type": "doc",
            "source_ext": path.suffix.lower(),
            "title": safe_stem(path),
            "extract_method": "legacy_doc_unsupported",
            "blocks": [],
            "assets": [],
            "errors": ["Legacy .doc is not supported by python-docx; convert to .docx first"],
        }
    if DocxDocument is None:
        return {
            "source_type": "docx",
            "source_ext": path.suffix.lower(),
            "title": safe_stem(path),
            "extract_method": "unsupported_missing_dependency",
            "blocks": [],
            "assets": [],
            "errors": ["python-docx is not available"],
        }

    try:
        document = DocxDocument(str(path))
    except Exception as exc:
        return {
            "source_type": "docx",
            "source_ext": path.suffix.lower(),
            "title": safe_stem(path),
            "extract_method": "docx_open_failed",
            "blocks": [],
            "assets": [],
            "errors": [str(exc)],
        }
    blocks: List[BlockRecord] = []
    assets: List[AssetRecord] = []
    errors: List[str] = []
    order = 0
    title = ""

    for item in _iter_docx_blocks(document):
        if DocxParagraph is not None and isinstance(item, DocxParagraph):
            text = normalize_whitespace(item.text)
            if not text:
                continue
            order += 1
            heading_level = _heading_level_from_style(getattr(getattr(item, "style", None), "name", ""))
            block_type = _block_type_from_heading_level(heading_level)
            if not title and block_type == "heading":
                title = text
            elif not title and len(text) < 120:
                title = text
            block_id = "docx_%04d" % order
            block_assets = []
            image_assets = _extract_docx_images(item, document, path.stem, order, None)
            for asset in image_assets:
                block_assets.append(
                    {
                        "asset_id": asset.asset_id,
                        "asset_type": asset.asset_type,
                        "relative_path": asset.relative_path,
                        "file_name": asset.file_name,
                    }
                )
            assets.extend(image_assets)
            blocks.append(
                BlockRecord(
                    block_id=block_id,
                    order=order,
                    block_type=block_type,
                    heading_level=heading_level,
                    title=text if block_type == "heading" else "",
                    text=text,
                    assets=block_assets,
                    source_ref={
                        "kind": "docx_paragraph",
                        "paragraph_index": order,
                        "style_name": getattr(getattr(item, "style", None), "name", ""),
                    },
                )
            )
        elif DocxTable is not None and isinstance(item, DocxTable):
            rows = _extract_docx_table_rows(item)
            if not rows:
                continue
            order += 1
            block_id = "docx_%04d" % order
            blocks.append(
                BlockRecord(
                    block_id=block_id,
                    order=order,
                    block_type="table",
                    title="",
                    text=flatten_text(rows),
                    source_ref={
                        "kind": "docx_table",
                        "table_rows": rows,
                    },
                )
            )
    if not title:
        title = safe_stem(path)
    return {
        "source_type": "docx",
        "source_ext": path.suffix.lower(),
        "title": title,
        "extract_method": "docx_native",
        "blocks": blocks,
        "assets": assets,
        "errors": [],
    }


def _pptx_text_to_lines(text_frame: Any) -> List[str]:
    lines: List[str] = []
    for paragraph in text_frame.paragraphs:
        text = normalize_whitespace("".join(run.text for run in paragraph.runs))
        if text:
            lines.append(text)
    return lines


def extract_pptx(path: Path) -> Dict[str, Any]:
    if path.suffix.lower() == ".ppt":
        return {
            "source_type": "ppt",
            "source_ext": path.suffix.lower(),
            "title": safe_stem(path),
            "extract_method": "legacy_ppt_unsupported",
            "blocks": [],
            "assets": [],
            "errors": ["Legacy .ppt is not supported by python-pptx; convert to .pptx first"],
        }
    if Presentation is None:
        return {
            "source_type": "pptx",
            "source_ext": path.suffix.lower(),
            "title": safe_stem(path),
            "extract_method": "unsupported_missing_dependency",
            "blocks": [],
            "assets": [],
            "errors": ["python-pptx is not available"],
        }

    try:
        presentation = Presentation(str(path))
    except Exception as exc:
        return {
            "source_type": "pptx",
            "source_ext": path.suffix.lower(),
            "title": safe_stem(path),
            "extract_method": "pptx_open_failed",
            "blocks": [],
            "assets": [],
            "errors": [str(exc)],
        }
    blocks: List[BlockRecord] = []
    assets: List[AssetRecord] = []
    errors: List[str] = []
    order = 0
    title = ""
    for slide_index, slide in enumerate(presentation.slides, start=1):
        slide_title = ""
        for shape_index, shape in enumerate(slide.shapes, start=1):
            if getattr(shape, "has_text_frame", False):
                lines = _pptx_text_to_lines(shape.text_frame)
                if not lines:
                    continue
                text = "\n".join(lines)
                order += 1
                heading_level = 0
                if getattr(shape, "is_placeholder", False):
                    placeholder_type = str(getattr(shape.placeholder_format, "type", "")).lower()
                    if "title" in placeholder_type:
                        heading_level = 1
                if not heading_level and (shape.name or "").lower().find("title") >= 0:
                    heading_level = 1
                block_type = _block_type_from_heading_level(heading_level)
                if block_type == "heading":
                    slide_title = slide_title or text
                if not title and block_type == "heading":
                    title = text
                block_id = "pptx_%04d" % order
                blocks.append(
                    BlockRecord(
                        block_id=block_id,
                        order=order,
                        block_type=block_type,
                        heading_level=heading_level,
                        title=text if block_type == "heading" else "",
                        text=text,
                        slide_index=slide_index,
                        source_ref={
                            "kind": "pptx_shape_text",
                            "slide_index": slide_index,
                            "shape_index": shape_index,
                            "shape_name": shape.name,
                        },
                    )
                )
            elif MSO_SHAPE_TYPE is not None and getattr(shape, "shape_type", None) == MSO_SHAPE_TYPE.PICTURE:
                order += 1
                try:
                    image = getattr(shape, "image", None)
                    blob = getattr(image, "blob", None) if image is not None else None
                    ext = getattr(image, "ext", "png") or "png"
                except Exception as exc:
                    errors.append("pptx image skipped on slide %s shape %s: %s" % (slide_index, shape_index, exc))
                    continue
                mime_type, guessed_ext = _guess_mime_and_ext("image." + ext)
                file_name = "%s_pptx_%s.%s" % (safe_stem(path), order, (guessed_ext or "." + ext).lstrip("."))
                asset_id = "asset_%s" % safe_name("%s_%s" % (path.stem, order), fallback="asset", max_length=50)
                asset = AssetRecord(
                    asset_id=asset_id,
                    asset_type="image",
                    file_name=file_name,
                    mime_type=mime_type,
                    slide_index=slide_index,
                    caption=slide_title or title or safe_stem(path),
                    source_ref={
                        "kind": "pptx_picture",
                        "slide_index": slide_index,
                        "shape_index": shape_index,
                    },
                    binary=blob,
                )
                assets.append(asset)
                blocks.append(
                    BlockRecord(
                        block_id="pptx_%04d" % order,
                        order=order,
                        block_type="image",
                        slide_index=slide_index,
                        title=asset.caption or "",
                        text=asset.caption or "",
                        assets=[
                            {
                                "asset_id": asset.asset_id,
                                "asset_type": asset.asset_type,
                                "relative_path": asset.relative_path,
                                "file_name": asset.file_name,
                            }
                        ],
                        source_ref={
                            "kind": "pptx_picture",
                            "slide_index": slide_index,
                            "shape_index": shape_index,
                        },
                    )
                )
            elif getattr(shape, "has_table", False):
                order += 1
                rows: List[List[str]] = []
                table = shape.table
                for row in table.rows:
                    rows.append([normalize_whitespace(cell.text) for cell in row.cells])
                blocks.append(
                    BlockRecord(
                        block_id="pptx_%04d" % order,
                        order=order,
                        block_type="table",
                        slide_index=slide_index,
                        text=flatten_text(rows),
                        source_ref={
                            "kind": "pptx_table",
                            "slide_index": slide_index,
                            "shape_index": shape_index,
                            "table_rows": rows,
                        },
                    )
                )
        if slide_title and not title:
            title = slide_title
    if not title:
        title = safe_stem(path)
    return {
        "source_type": "pptx",
        "source_ext": path.suffix.lower(),
        "title": title,
        "extract_method": "pptx_native",
        "blocks": blocks,
        "assets": assets,
        "errors": [],
    }


def _ocr_image_bytes(image_bytes: bytes) -> Tuple[str, List[Dict[str, Any]]]:
    try:
        from paddleocr import PaddleOCR  # type: ignore
    except Exception as exc:  # pragma: no cover
        return "", [{"error": "paddleocr_missing", "detail": str(exc)}]

    try:
        from PIL import Image
    except Exception as exc:  # pragma: no cover
        return "", [{"error": "pillow_missing", "detail": str(exc)}]

    try:
        ocr = PaddleOCR(use_angle_cls=True, lang="ch")
        image = Image.open(io.BytesIO(image_bytes))
        result = ocr.ocr(image, cls=True)
    except Exception as exc:  # pragma: no cover
        return "", [{"error": "ocr_failed", "detail": str(exc)}]

    lines: List[str] = []
    errors: List[Dict[str, Any]] = []
    for page in result or []:
        for item in page or []:
            try:
                text = item[1][0]
                confidence = float(item[1][1])
                if text:
                    lines.append(text)
                    errors.append({"confidence": confidence})
            except Exception:
                continue
    return "\n".join(lines), errors


def extract_pdf(path: Path) -> Dict[str, Any]:
    if fitz is None:
        return {
            "source_type": "pdf",
            "source_ext": path.suffix.lower(),
            "title": safe_stem(path),
            "extract_method": "unsupported_missing_dependency",
            "blocks": [],
            "assets": [],
            "errors": ["pymupdf is not available"],
        }

    try:
        document = fitz.open(str(path))
    except Exception as exc:
        return {
            "source_type": "pdf",
            "source_ext": path.suffix.lower(),
            "title": safe_stem(path),
            "extract_method": "pdf_open_failed",
            "blocks": [],
            "assets": [],
            "errors": [str(exc)],
        }
    blocks: List[BlockRecord] = []
    assets: List[AssetRecord] = []
    errors: List[str] = []
    order = 0
    title = ""
    used_ocr = False

    for page_index, page in enumerate(document, start=1):
        page_text = normalize_whitespace(page.get_text("text") or "")
        page_blocks: List[BlockRecord] = []
        if page_text:
            # Each PDF text block is converted into a paragraph block to preserve reading order.
            for raw_block in page.get_text("blocks") or []:
                if len(raw_block) < 5:
                    continue
                text = normalize_whitespace(raw_block[4])
                if not text:
                    continue
                order += 1
                if not title and len(text) <= 120:
                    title = text
                page_blocks.append(
                    BlockRecord(
                        block_id="pdf_%04d" % order,
                        order=order,
                        block_type="paragraph",
                        page_index=page_index,
                        text=text,
                        source_ref={
                            "kind": "pdf_text_block",
                            "page_index": page_index,
                            "bbox": [raw_block[0], raw_block[1], raw_block[2], raw_block[3]],
                        },
                    )
                )
        else:
            used_ocr = True
            try:
                pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
                image_bytes = pix.tobytes("png")
                ocr_text, ocr_errors = _ocr_image_bytes(image_bytes)
                if ocr_errors:
                    errors.extend(["OCR: %s" % item.get("error", "unknown") for item in ocr_errors if isinstance(item, dict)])
                if ocr_text:
                    order += 1
                    if not title and len(ocr_text) <= 120:
                        title = ocr_text.splitlines()[0][:120]
                    page_blocks.append(
                        BlockRecord(
                            block_id="pdf_%04d" % order,
                            order=order,
                            block_type="paragraph",
                            page_index=page_index,
                            text=ocr_text,
                            source_ref={
                                "kind": "pdf_ocr_text",
                                "page_index": page_index,
                            },
                        )
                    )
                asset_id = "asset_%s" % safe_name("%s_%s" % (path.stem, page_index), fallback="asset", max_length=50)
                assets.append(
                    AssetRecord(
                        asset_id=asset_id,
                        asset_type="image",
                        file_name="%s_page_%s.png" % (safe_stem(path), page_index),
                        mime_type="image/png",
                        page_index=page_index,
                        caption="PDF page %s" % page_index,
                        source_ref={"kind": "pdf_page_render", "page_index": page_index},
                        binary=image_bytes,
                    )
                )
            except Exception as exc:  # pragma: no cover
                errors.append("OCR failed on page %s: %s" % (page_index, exc))

        # Images are exported as separate assets so the markdown can keep a traceable placeholder.
        try:
            for image_index, image_info in enumerate(page.get_images(full=True), start=1):
                xref = image_info[0]
                extracted = document.extract_image(xref)
                image_bytes = extracted.get("image")
                if not image_bytes:
                    continue
                ext = extracted.get("ext") or "png"
                asset_id = "asset_%s" % safe_name("%s_%s_%s" % (path.stem, page_index, image_index), fallback="asset", max_length=60)
                assets.append(
                    AssetRecord(
                        asset_id=asset_id,
                        asset_type="image",
                        file_name="%s_page_%s_img_%s.%s" % (safe_stem(path), page_index, image_index, ext),
                        mime_type="image/%s" % ext,
                        page_index=page_index,
                        caption="PDF image %s on page %s" % (image_index, page_index),
                        source_ref={
                            "kind": "pdf_image",
                            "page_index": page_index,
                            "image_index": image_index,
                            "xref": xref,
                        },
                        binary=image_bytes,
                    )
                )
                order += 1
                page_blocks.append(
                    BlockRecord(
                        block_id="pdf_%04d" % order,
                        order=order,
                        block_type="image",
                        page_index=page_index,
                        title="PDF image %s" % image_index,
                        text="PDF image %s on page %s" % (image_index, page_index),
                        assets=[
                            {
                                "asset_id": asset_id,
                                "asset_type": "image",
                                "relative_path": "",
                                "file_name": "%s_page_%s_img_%s.%s" % (safe_stem(path), page_index, image_index, ext),
                            }
                        ],
                        source_ref={
                            "kind": "pdf_image",
                            "page_index": page_index,
                            "image_index": image_index,
                            "xref": xref,
                        },
                    )
                )
        except Exception as exc:  # pragma: no cover
            errors.append("image extraction failed on page %s: %s" % (page_index, exc))

        blocks.extend(page_blocks)

    if not title:
        title = safe_stem(path)
    return {
        "source_type": "pdf",
        "source_ext": path.suffix.lower(),
        "title": title,
        "extract_method": "pdf_text_ocr" if used_ocr else "pdf_text",
        "blocks": blocks,
        "assets": assets,
        "errors": errors,
    }


def extract_source(path: Path) -> Dict[str, Any]:
    ext = path.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        return {
            "source_type": "unknown",
            "source_ext": ext,
            "title": safe_stem(path),
            "extract_method": "unsupported_extension",
            "blocks": [],
            "assets": [],
            "errors": ["Unsupported extension: %s" % ext],
        }
    if ext in {".doc", ".docx"}:
        return extract_docx(path)
    if ext in {".ppt", ".pptx"}:
        return extract_pptx(path)
    if ext == ".pdf":
        return extract_pdf(path)
    return {
        "source_type": "unknown",
        "source_ext": ext,
        "title": safe_stem(path),
        "extract_method": "unsupported_extension",
        "blocks": [],
        "assets": [],
        "errors": ["Unsupported extension: %s" % ext],
    }
