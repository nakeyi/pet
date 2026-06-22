"""UTF-8 safe Spark integration check for the answer contract.

Run from PowerShell after setting SPARK_API_PASSWORD in the current session:

    $env:SPARK_API_PASSWORD = "<your spark password>"
    .\.venv311\Scripts\python.exe run_answer_contract_spark_check.py

The Chinese samples are built from Unicode escapes so PowerShell input encoding
cannot turn them into question marks before Python receives them.
"""

from __future__ import annotations

import json
import os
from typing import Any

from screen_agent import service


EXPECTED_ORDER = ["card_point", "explanation", "answer", "resources"]


def _u(value: str) -> str:
    return value.encode("ascii").decode("unicode_escape")


def _payload(title: str, url: str, text: str) -> dict[str, Any]:
    return {
        "title": title,
        "url": url,
        "summary": text,
        "screen_text": text,
        "timestamp": "2026-06-11T20:01:00+08:00",
        "blocks": [
            {
                "id": "b1",
                "type": "ocr_text",
                "text": text,
                "bbox": [0, 0, 120, 40],
                "confidence": 0.95,
            }
        ],
    }


def _has_placeholder_question_marks(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    stripped = value.strip()
    return bool(stripped) and all(char in {"?", "？"} for char in stripped)


def _check_contract(name: str, expected_status: str, contract: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if contract.get("status") != expected_status:
        errors.append("%s: status is %r, expected %r" % (name, contract.get("status"), expected_status))
    if contract.get("output_order") != EXPECTED_ORDER:
        errors.append("%s: output_order is %r" % (name, contract.get("output_order")))
    for field in ("card_point", "explanation", "answer"):
        if not str(contract.get(field) or "").strip():
            errors.append("%s: %s is empty" % (name, field))
        if _has_placeholder_question_marks(contract.get(field)):
            errors.append("%s: %s is placeholder question marks" % (name, field))
    if _has_placeholder_question_marks(contract.get("topic_title")):
        errors.append("%s: topic_title is placeholder question marks" % name)
    for index, resource in enumerate(contract.get("resources") or []):
        url = str(resource.get("url") or "")
        if not url.startswith("/resource/"):
            errors.append("%s: resources[%s].url is not clickable: %r" % (name, index, url))
    return errors


def main() -> int:
    if not os.environ.get("SPARK_API_PASSWORD"):
        import sys

        print("缺少环境变量 SPARK_API_PASSWORD，未执行真实 Spark 联调。", file=sys.stderr)
        return 2

    cases = [
        (
            "matched",
            "matched",
            _payload(
                _u(r"\u5339\u914d\u95ee\u9898"),
                "http://example.com/matched",
                _u(r"\u8bf7\u89e3\u91ca for \u5faa\u73af\u7684\u6838\u5fc3\u89c4\u5219"),
            ),
        ),
        (
            "candidate",
            "candidate",
            _payload(
                _u(r"\u5019\u9009\u95ee\u9898"),
                "http://example.com/candidate",
                "if",
            ),
        ),
        (
            "unmatched",
            "unmatched",
            _payload(
                _u(r"\u672a\u5339\u914d\u95ee\u9898"),
                "http://example.com/unmatched",
                _u(r"\u5b8c\u5168\u65e0\u5173\u6587\u672c"),
            ),
        ),
    ]

    results: dict[str, Any] = {}
    errors: list[str] = []
    for name, expected_status, payload in cases:
        contract = service.build_answer_contract_payload(payload)
        results[name] = contract
        errors.extend(_check_contract(name, expected_status, contract))

    print(json.dumps(results, ensure_ascii=False, indent=2))
    if errors:
        import sys

        print("\n校验失败：", file=sys.stderr)
        for error in errors:
            print("- " + error, file=sys.stderr)
        return 1
    print("\n校验通过：matched/candidate/unmatched 均按先解释再给答案协议输出。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
