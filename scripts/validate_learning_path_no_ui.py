import json
from pathlib import Path
from urllib import request, error


ROOT_DIR = Path(__file__).resolve().parents[1]
BASE_URL = "http://127.0.0.1:8765"
LOG_PATH = ROOT_DIR / "01-项目计划" / "_history" / "learning_path_log.jsonl"


def http_get(path: str, timeout: float = 5.0) -> str:
    url = BASE_URL + path
    with request.urlopen(url, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace")


def read_recent_log_entries(limit: int = 5):
    if not LOG_PATH.exists():
        return []
    lines = [line.strip() for line in LOG_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]
    entries = []
    for line in lines[-limit:]:
        try:
            entries.append(json.loads(line))
        except Exception:
            entries.append({"_raw": line})
    return entries


def main():
    result = {
        "health": None,
        "replay_page": None,
        "answer_page": None,
        "log_exists": LOG_PATH.exists(),
        "recent_events": [],
        "checks": [],
    }

    try:
        health_text = http_get("/health")
        result["health"] = json.loads(health_text)
        result["checks"].append("health_ok")
    except Exception as exc:
        result["checks"].append(f"health_failed: {exc}")

    try:
        replay_html = http_get("/learning-path/replay")
        result["replay_page"] = {
            "ok": "学习路径回放" in replay_html,
            "title_present": "学习路径回放" in replay_html,
        }
        result["checks"].append("replay_page_ok" if result["replay_page"]["ok"] else "replay_page_missing_title")
    except Exception as exc:
        result["checks"].append(f"replay_page_failed: {exc}")

    try:
        answer_html = http_get("/answer?question=%E4%B8%BA%E4%BB%80%E4%B9%88for%E5%BE%AA%E7%8E%AF%E8%A6%81%E5%85%88%E7%90%86%E8%A7%A3%E5%BE%AA%E7%8E%AF%E5%9F%BA%E7%A1%80")
        result["answer_page"] = {
            "entry_present": "学习回放" in answer_html,
            "event_script_present": "sendBeacon('/learning-path/event'" in answer_html,
        }
        if result["answer_page"]["entry_present"] and result["answer_page"]["event_script_present"]:
            result["checks"].append("answer_page_ok")
        else:
            result["checks"].append("answer_page_missing_entry_or_script")
    except Exception as exc:
        result["checks"].append(f"answer_page_failed: {exc}")

    result["recent_events"] = read_recent_log_entries(limit=5)
    if result["recent_events"]:
        result["checks"].append("log_ok")
    else:
        result["checks"].append("log_empty")

    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
