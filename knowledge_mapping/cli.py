from __future__ import annotations

import argparse
from pathlib import Path
from typing import Iterable, Optional

from .converter import convert_knowledge_base


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="knowledge-mapping",
        description="将知识库中的 PPT/PPTX、Word/DOC/DOCX、PDF 转换为 JSON + Markdown。",
    )
    parser.add_argument(
        "--input-root",
        type=Path,
        default=Path("知识库"),
        help="源知识库根目录，默认是当前工作目录下的“知识库”。",
    )
    parser.add_argument(
        "--output-root",
        type=Path,
        default=None,
        help="输出根目录。默认写入输入目录下的“_converted”。",
    )
    return parser


def _print_summary(results: Iterable[dict]) -> None:
    items = list(results)
    print("转换完成。")
    print("输出文件数：%s" % len(items))
    for item in items[:5]:
        record = item.get("record") or {}
        print(
            " - %s | %s | %s"
            % (
                record.get("source_ext") or "?",
                record.get("course_name") or "未识别课程",
                record.get("source_file") or "",
            )
        )
    if len(items) > 5:
        print(" ... 其余 %s 个文件已写入输出目录。" % (len(items) - 5))


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    results = convert_knowledge_base(
        input_root=args.input_root,
        output_root=args.output_root,
    )
    _print_summary(results)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
