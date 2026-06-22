from __future__ import annotations

from typing import Any, Dict, Iterable, List

from .schema import BlockRecord
from .utils import normalize_whitespace


def _heading_prefix(level: int) -> str:
    level = max(1, min(int(level or 1), 6))
    return "#" * level


def _render_table(rows: List[List[str]]) -> str:
    if not rows:
        return ""
    max_cols = max(len(row) for row in rows)
    normalized = []
    for row in rows:
        padded = list(row) + [""] * (max_cols - len(row))
        normalized.append([normalize_whitespace(cell).replace("|", "\\|") for cell in padded])
    header = normalized[0]
    body = normalized[1:] or [["" for _ in range(max_cols)]]
    separator = ["---" for _ in range(max_cols)]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(separator) + " |",
    ]
    for row in body:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _format_block_marker(block: BlockRecord) -> str:
    return "<!-- block_id:%s order:%s type:%s -->" % (block.block_id, block.order, block.block_type)


def _render_asset_placeholders(block: BlockRecord) -> List[str]:
    placeholders: List[str] = []
    for asset in block.assets or []:
        asset_id = asset.get("asset_id") or asset.get("id") or ""
        asset_type = asset.get("asset_type") or asset.get("type") or "asset"
        relative_path = asset.get("relative_path") or asset.get("path") or ""
        pieces = ["[", asset_type, "] "]
        if asset_id:
            pieces.append("id=%s" % asset_id)
        if relative_path:
            pieces.append(" path=%s" % relative_path)
        placeholders.append("<!-- %s -->" % "".join(pieces))
    return placeholders


def render_markdown(blocks: Iterable[BlockRecord]) -> str:
    lines: List[str] = []
    for block in blocks:
        lines.append(_format_block_marker(block))
        lines.extend(_render_asset_placeholders(block))

        if block.block_type == "heading":
            heading_text = normalize_whitespace(block.title or block.text)
            lines.append("%s %s" % (_heading_prefix(block.heading_level or 1), heading_text))
        elif block.block_type == "table":
            rows = block.source_ref.get("table_rows") if isinstance(block.source_ref, dict) else None
            table_text = _render_table(rows) if isinstance(rows, list) else ""
            if table_text:
                lines.append(table_text)
            else:
                lines.append("> [表格占位] block_id=%s" % block.block_id)
        elif block.block_type == "image":
            text = normalize_whitespace(block.title or block.text or "图片占位")
            lines.append("> [图片占位] block_id=%s %s" % (block.block_id, text))
            if block.text:
                lines.append(block.text)
        elif block.block_type == "code":
            lines.append("```")
            lines.append(block.text or "")
            lines.append("```")
        else:
            text = normalize_whitespace(block.text)
            if text:
                lines.append(text)

        lines.append("")
    return "\n".join(lines).strip() + "\n"
