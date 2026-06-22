import hashlib
import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

from .models import AssistantPanel, Block, CaptureResult, LearningEntity
from .spark_client import SparkClient
from . import avatar_manager


MATCH_MATCHED_THRESHOLD = 0.75
MATCH_CANDIDATE_THRESHOLD = 0.35
MAX_CANDIDATES_PER_ITEM = 5
SPARK_AI_MIN_SCORE = 0.35
DEFAULT_VISIBLE_AGENTS = [
    {
        "id": "scan_agent",
        "title": "扫描识别 Agent",
        "description": "查看当前屏幕块、来源片段和命中状态。",
    },
    {
        "id": "term_formula_agent",
        "title": "术语公式抽取 Agent",
        "description": "查看本次扫描出的知识点、术语和公式。",
    },
    {
        "id": "planner_agent",
        "title": "学习规划 Agent",
        "description": "查看推荐学习顺序、前置知识和下一步建议。",
    },
    {
        "id": "qa_agent",
        "title": "讲解答疑 Agent",
        "description": "围绕当前实体输出卡点、解释、答案和资源。",
    },
    {
        "id": "practice_agent",
        "title": "练习测验 Agent",
        "description": "基于当前实体生成即时练习。",
    },
    {
        "id": "replay_agent",
        "title": "复盘回放 Agent",
        "description": "查看当前学习过程的回放与轨迹。",
    },
]

ROLE_PRESENTATIONS = {
    "planner_agent": {
        "role_id": "planner_agent",
        "title": "学习规划师",
        "subtitle": "帮你拆出最省力的学习顺序",
        "opening": "我先帮你把这块内容拆成一个最省力的学习顺序。",
    },
    "qa_agent": {
        "role_id": "qa_agent",
        "title": "讲解老师",
        "subtitle": "先把当前最可能卡住的点讲清楚",
        "opening": "我先把你当前最可能卡住的点讲清楚。",
    },
    "practice_agent": {
        "role_id": "practice_agent",
        "title": "练习教练",
        "subtitle": "先做一小步练习确认理解",
        "opening": "先别急着看答案，我给你出一小步练习确认理解。",
    },
    "term_formula_agent": {
        "role_id": "term_formula_agent",
        "title": "术语解析员",
        "subtitle": "先对齐术语、公式和概念含义",
        "opening": "这块更适合先把术语和公式意思对齐。",
    },
    "replay_agent": {
        "role_id": "replay_agent",
        "title": "复盘教练",
        "subtitle": "快速回看刚才的学习路径",
        "opening": "我帮你把刚才的学习路径快速回看一遍。",
    },
    "scan_agent": {
        "role_id": "scan_agent",
        "title": "屏幕观察员",
        "subtitle": "描述当前屏幕里真正识别到的内容",
        "opening": "我先描述一下当前屏幕里我实际识别到了什么。",
    },
}

ROOT_DIR = Path(__file__).resolve().parent.parent
HISTORY_DIR = ROOT_DIR / "01-项目计划" / "_history"
TOPIC_CATALOG_PATH = Path(__file__).resolve().with_name("topic_catalog.json")
MICRO_PRACTICE_TEMPLATES_PATH = Path(__file__).resolve().with_name("micro_practice_templates.json")
ANSWER_FEEDBACK_STATE_PATH = HISTORY_DIR / "answer_feedback_state.json"
ANSWER_FEEDBACK_LOG_PATH = HISTORY_DIR / "answer_feedback_log.jsonl"
ANSWER_DOWNSHIFT_REDUCED_COUNT = 2
ANSWER_DOWNSHIFT_MINIMAL_COUNT = 3
MICRO_PRACTICE_STATE_PATH = HISTORY_DIR / "micro_practice_state.json"
MICRO_PRACTICE_LOG_PATH = HISTORY_DIR / "micro_practice_log.jsonl"
MICRO_PRACTICE_STATE_LOCK = threading.Lock()
MICRO_PRACTICE_DEFAULT_COUNT = 3
MICRO_PRACTICE_MIN_COUNT = 1
MICRO_PRACTICE_MAX_COUNT = 3
LEARNING_PATH_STATE_PATH = HISTORY_DIR / "learning_path_state.json"
LEARNING_PATH_LOG_PATH = HISTORY_DIR / "learning_path_log.jsonl"
LEARNING_PATH_USER_PATH = HISTORY_DIR / "learning_path_user.json"
LEARNING_PATH_STATE_LOCK = threading.Lock()
LEARNING_PATH_USER_LOCK = threading.Lock()
UI_ACTIONS_PATH = HISTORY_DIR / "ui_actions.json"
DEFAULT_TOPIC_CATALOG = [
    {
        "id": "topic_101",
        "title": "for 循环基础",
        "anchors": ["for", "for循环", "for 循环", "循环基础"],
        "prerequisites": ["变量", "条件判断"],
        "related_topics": ["while 循环", "嵌套循环"],
        "resource_targets": [
            {"type": "topic", "target": "topic_101"},
            {"type": "article", "target": "for-loop-basics"},
        ],
    },
    {
        "id": "topic_102",
        "title": "while 循环",
        "anchors": ["while", "while循环", "while 循环"],
        "prerequisites": ["变量", "条件判断"],
        "related_topics": ["for 循环基础", "循环控制"],
        "resource_targets": [
            {"type": "topic", "target": "topic_102"},
            {"type": "article", "target": "while-loop-basics"},
        ],
    },
    {
        "id": "topic_103",
        "title": "条件判断",
        "anchors": ["if", "条件判断", "分支", "判断"],
        "prerequisites": ["变量"],
        "related_topics": ["for 循环基础", "while 循环"],
        "resource_targets": [
            {"type": "topic", "target": "topic_103"},
            {"type": "article", "target": "conditional-branching"},
        ],
    },
    {
        "id": "topic_104",
        "title": "变量",
        "anchors": ["变量", "var", "let", "const"],
        "prerequisites": [],
        "related_topics": ["条件判断", "函数"],
        "resource_targets": [
            {"type": "topic", "target": "topic_104"},
            {"type": "article", "target": "variables"},
        ],
    },
    {
        "id": "topic_105",
        "title": "函数",
        "anchors": ["函数", "function", "方法"],
        "prerequisites": ["变量"],
        "related_topics": ["参数", "返回值"],
        "resource_targets": [
            {"type": "topic", "target": "topic_105"},
            {"type": "article", "target": "functions"},
        ],
    },
    {
        "id": "topic_106",
        "title": "数组",
        "anchors": ["数组", "array", "list"],
        "prerequisites": ["变量"],
        "related_topics": ["循环", "遍历"],
        "resource_targets": [
            {"type": "topic", "target": "topic_106"},
            {"type": "article", "target": "arrays"},
        ],
    },
]
DEFAULT_MICRO_PRACTICE_TEMPLATE_REFS = [
    "tpl_micro_choice_core",
    "tpl_micro_fill_title",
    "tpl_micro_short_apply",
]


def _extract_ocr_blocks(screenshot_base64, clip_bbox=None):
    # Import OCR lazily so the service can still start when PaddleOCR's
    # transitive scientific stack is noisy or temporarily unavailable.
    from .ocr import extract_ocr_blocks

    return extract_ocr_blocks(screenshot_base64, clip_bbox=clip_bbox)
DEFAULT_MICRO_PRACTICE_TEMPLATES = [
    {
        "id": "tpl_micro_choice_core",
        "type": "choice",
        "title": "核心规则确认",
        "difficulty": 1,
        "priority": 10,
        "stem_template": "关于「{{topic_title}}」，下面哪个做法更适合先完成这道微型练习？",
        "options_template": [
            {"key": "A", "text": "先理解{{topic_title}}的核心规则"},
            {"key": "B", "text": "直接跳到最后答案"},
            {"key": "C", "text": "忽略前置知识"},
            {"key": "D", "text": "随机选择一个选项"},
        ],
        "answer_mode": "choice_key",
        "answer_value": "A",
        "answer_keywords": ["核心规则", "前置知识", "边界条件"],
        "analysis_template": "先抓核心概念，再看前置知识和边界条件。",
        "tags": ["基础", "概念确认"],
    },
    {
        "id": "tpl_micro_fill_title",
        "type": "fill",
        "title": "知识点填空",
        "difficulty": 1,
        "priority": 8,
        "stem_template": "请填写当前知识点名称：{{topic_title}}",
        "answer_mode": "text",
        "answer_template": "{{topic_title}}",
        "answer_keywords": ["{{topic_title}}", "核心规则", "前置知识"],
        "analysis_template": "先把知识点名称对齐，再回忆它的关键规则。",
        "tags": ["基础", "回忆"],
    },
    {
        "id": "tpl_micro_short_apply",
        "type": "short",
        "title": "核心判断简答",
        "difficulty": 2,
        "priority": 6,
        "stem_template": "请用一句话说明「{{topic_title}}」的核心判断点，并至少提到一个前置知识。",
        "answer_mode": "text",
        "answer_template": "先理解{{topic_title}}的核心规则，并结合前置知识与边界条件来判断。",
        "answer_keywords": ["{{topic_title}}", "核心规则", "前置知识", "边界条件"],
        "analysis_template": "简答题只要求抓住核心判断点，不需要展开太多细节。",
        "tags": ["理解", "应用"],
    },
]


def _load_topic_catalog_raw():
    if not TOPIC_CATALOG_PATH.exists():
        return []
    try:
        with TOPIC_CATALOG_PATH.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception:
        return []
    return data if isinstance(data, list) else []


def _build_summary(title, screen_text):
    lines = [line.strip() for line in (screen_text or "").splitlines() if line.strip()]
    first_line = lines[0][:120] if lines else ""
    if title and first_line and first_line != title:
        return "%s | %s" % (title, first_line)
    if title:
        return title
    if first_line:
        return first_line
    return "page captured"


def _normalize_match_text(text):
    value = re.sub(r"\s+", "", str(text or "")).lower()
    value = value.replace("，", "(").replace("）", ")")
    value = value.replace("、", ",").replace("。", ".")
    return value


def _stable_hash_value(text):
    digest = hashlib.sha1(str(text or "").encode("utf-8")).hexdigest()
    return int(digest[:8], 16) / float(0xFFFFFFFF)


def _build_topic_catalog():
    raw_catalog = _load_topic_catalog_raw() or DEFAULT_TOPIC_CATALOG
    catalog = []
    for topic in raw_catalog:
        if not isinstance(topic, dict):
            continue
        normalized_anchors = [_normalize_match_text(anchor) for anchor in topic.get("anchors") or [] if anchor]
        normalized_title = _normalize_match_text(topic.get("title"))
        catalog.append(
            {
                "id": topic.get("id"),
                "title": topic.get("title"),
                "anchors": normalized_anchors,
                "title_norm": normalized_title,
                "prerequisites": list(topic.get("prerequisites") or []),
                "related_topics": list(topic.get("related_topics") or []),
                "resource_targets": list(topic.get("resource_targets") or []),
                "template_refs": list(topic.get("template_refs") or []),
            }
        )
    return catalog


def _score_topic(text, topic):
    normalized_text = _normalize_match_text(text)
    if not normalized_text:
        return 0.0, None

    score = 0.0
    matched_reason = None
    title_norm = topic.get("title_norm") or _normalize_match_text(topic.get("title"))
    anchors = topic.get("anchors") or []

    if title_norm and title_norm in normalized_text:
        score = 0.98
        matched_reason = "鏍囬鍛戒腑"
    else:
        for anchor in sorted(anchors, key=len, reverse=True):
            if anchor and anchor in normalized_text:
                anchor_score = min(0.92, 0.60 + min(0.32, len(anchor) / 20.0))
                if anchor_score > score:
                    score = anchor_score
                    matched_reason = "鍏抽敭璇嶅懡涓?"

    if not score:
        anchor_tokens = [anchor for anchor in anchors if anchor]
        overlap = 0
        for token in anchor_tokens:
            if token and token in normalized_text:
                overlap += 1
        if anchor_tokens:
            score = min(0.55, overlap / float(len(anchor_tokens)) * 0.55)
            if score > 0:
                matched_reason = "璇箟鍊欓€?"

    if not score:
        similarity_seed = _stable_hash_value("%s|%s" % (normalized_text, topic.get("id")))
        score = 0.12 + similarity_seed * 0.22
        matched_reason = "AI 鍏滃簳"

    return round(score, 4), matched_reason


def _build_topic_candidates(text, topic_catalog):
    candidates = []
    for topic in topic_catalog:
        score, reason = _score_topic(text, topic)
        if score < MATCH_CANDIDATE_THRESHOLD:
            continue
        source = "rule" if reason in ("鏍囬鍛戒腑", "鍏抽敭璇嶅懡涓?") else "ai"
        candidates.append(
            {
                "id": topic.get("id"),
                "title": topic.get("title"),
                "score": score,
                "match_reason": reason or "鍊欓€夊懡涓?",
                "source": source,
            }
        )
    candidates.sort(key=lambda item: item.get("score", 0), reverse=True)
    for index, candidate in enumerate(candidates, start=1):
        candidate["rank"] = index
    return candidates[:MAX_CANDIDATES_PER_ITEM]


def _merge_candidate_lists(rule_candidates, ai_candidates):
    merged = []
    seen = set()
    for item in list(rule_candidates or []) + list(ai_candidates or []):
        if not isinstance(item, dict):
            continue
        topic_id = str(item.get("id") or "").strip()
        if not topic_id or topic_id in seen:
            continue
        seen.add(topic_id)
        merged.append(item)
    merged.sort(key=lambda item: item.get("score", 0), reverse=True)
    for index, item in enumerate(merged, start=1):
        item["rank"] = index
    return merged[:MAX_CANDIDATES_PER_ITEM]


def _build_topic_match_item(text, source_type, bbox=None, topic_catalog=None, block_id=None):
    catalog = topic_catalog or _build_topic_catalog()
    candidates = _build_topic_candidates(text, catalog)
    best_candidate = candidates[0] if candidates else None
    rule_score = 0.0
    ai_score = 0.0
    match_reason = 'not matched'
    matched_topic = None
    match_status = 'unmatched'
    resource_targets = []

    if best_candidate:
        ai_score = round(float(best_candidate.get('score') or 0), 4)
        match_reason = best_candidate.get('match_reason') or 'candidate'
        if best_candidate.get('source') == 'rule' and ai_score >= MATCH_MATCHED_THRESHOLD:
            rule_score = ai_score
            match_status = 'matched'
            matched_topic_source = next((topic for topic in catalog if topic.get('id') == best_candidate.get('id')), {})
            resource_targets = list(matched_topic_source.get('resource_targets') or [])
            matched_topic = {
                'id': best_candidate.get('id'),
                'title': best_candidate.get('title'),
                'confidence': ai_score,
                'match_reason': match_reason,
                'source': 'rule',
                'resource_targets': resource_targets,
            }
        elif ai_score >= MATCH_MATCHED_THRESHOLD:
            match_status = 'matched'
            matched_topic_source = next((topic for topic in catalog if topic.get('id') == best_candidate.get('id')), {})
            resource_targets = list(matched_topic_source.get('resource_targets') or [])
            matched_topic = {
                'id': best_candidate.get('id'),
                'title': best_candidate.get('title'),
                'confidence': ai_score,
                'match_reason': match_reason,
                'source': best_candidate.get('source') or 'ai',
                'resource_targets': resource_targets,
            }
        elif ai_score >= MATCH_CANDIDATE_THRESHOLD:
            match_status = 'candidate'

        for candidate in candidates:
            if candidate.get('source') == 'rule' and candidate.get('score', 0) > rule_score:
                rule_score = round(float(candidate.get('score') or 0), 4)

    spark_client = SparkClient.from_env()
    if spark_client is not None and match_status == 'unmatched':
        try:
            spark_candidates = spark_client.suggest_topics(
                text=text,
                source_type=source_type,
                topic_catalog=catalog,
                rule_candidates=candidates,
            )
        except Exception:
            spark_candidates = []
        if spark_candidates:
            candidates = _merge_candidate_lists(candidates, spark_candidates)
            best_spark_candidate = spark_candidates[0]
            spark_score = round(float(best_spark_candidate.get('score') or 0), 4)
            if spark_score > ai_score:
                ai_score = spark_score
                match_reason = best_spark_candidate.get('match_reason') or match_reason
            if match_status == 'unmatched' and spark_score >= SPARK_AI_MIN_SCORE:
                match_status = 'candidate'
                best_spark_topic = next((topic for topic in catalog if topic.get('id') == best_spark_candidate.get('id')), {})
                resource_targets = list(best_spark_topic.get('resource_targets') or [])
                if spark_score >= MATCH_MATCHED_THRESHOLD:
                    match_status = 'matched'
                    matched_topic = {
                        'id': best_spark_candidate.get('id'),
                        'title': best_spark_candidate.get('title'),
                        'confidence': spark_score,
                        'match_reason': match_reason,
                        'source': 'ai',
                        'resource_targets': resource_targets,
                    }
                    rule_score = max(rule_score, spark_score)

    if match_status == 'unmatched' and candidates:
        ai_score = round(float(candidates[0].get('score') or 0), 4)

    return {
        'text': str(text or ''),
        'source_type': source_type,
        'bbox': list(bbox or []) if isinstance(bbox, list) else bbox,
        'block_id': str(block_id or ''),
        'mapping_item_id': '',
        'match_status': match_status,
        'matched_topic': matched_topic,
        'candidates': candidates,
        'rule_score': round(rule_score, 4),
        'ai_score': round(ai_score, 4),
        'match_reason': match_reason,
        'resource_targets': resource_targets,
    }
def _build_resource_url(target):
    if not isinstance(target, dict):
        return ""
    target_type = str(target.get("type") or "").strip()
    target_value = str(target.get("target") or "").strip()
    if not target_value:
        return ""
    if target_type == "topic":
        return "/resource/topic/%s" % target_value
    if target_type == "article":
        return "/resource/article/%s" % target_value
    return "/resource/%s" % target_value


def _apply_mapping_edits(items, mapping_edits, topic_catalog):
    if not isinstance(items, list) or not mapping_edits:
        return

    topic_by_id = {}
    for topic in topic_catalog or []:
        if not isinstance(topic, dict):
            continue
        topic_id = str(topic.get("id") or "").strip()
        if topic_id:
            topic_by_id[topic_id] = topic

    for edit in mapping_edits:
        if not isinstance(edit, dict):
            continue
        try:
            item_index = int(edit.get("item_index") or 0)
        except Exception:
            continue
        if item_index < 0 or item_index >= len(items):
            continue

        item = items[item_index]
        if not isinstance(item, dict):
            continue

        match_status = str(edit.get("match_status") or "").strip()
        if match_status:
            item["match_status"] = match_status

        try:
            item["rule_score"] = round(float(edit.get("rule_score") or 0), 4)
        except Exception:
            pass
        try:
            item["ai_score"] = round(float(edit.get("ai_score") or 0), 4)
        except Exception:
            pass

        if "match_reason" in edit:
            item["match_reason"] = str(edit.get("match_reason") or "")

        resource_targets = edit.get("resource_targets")
        if isinstance(resource_targets, list):
            item["resource_targets"] = list(resource_targets)

        if "matched_topic" in edit:
            raw_topic = edit.get("matched_topic")
            if isinstance(raw_topic, dict):
                next_topic = dict(item.get("matched_topic") or {})
                for key, value in raw_topic.items():
                    if value is None:
                        continue
                    if isinstance(value, str) and not value.strip():
                        continue
                    next_topic[key] = value

                topic_id = str(next_topic.get("id") or "").strip()
                catalog_topic = topic_by_id.get(topic_id) or {}
                if topic_id and not next_topic.get("title"):
                    next_topic["title"] = catalog_topic.get("title") or topic_id
                if not next_topic.get("source"):
                    next_topic["source"] = "manual"
                if "confidence" not in next_topic and item.get("ai_score") is not None:
                    next_topic["confidence"] = item.get("ai_score")
                if not next_topic.get("match_reason") and item.get("match_reason"):
                    next_topic["match_reason"] = item.get("match_reason")
                if not next_topic.get("resource_targets"):
                    next_topic["resource_targets"] = list(
                        item.get("resource_targets")
                        or catalog_topic.get("resource_targets")
                        or []
                    )

                item["matched_topic"] = next_topic
                if not item.get("resource_targets"):
                    item["resource_targets"] = list(next_topic.get("resource_targets") or [])
            else:
                item["matched_topic"] = None


def build_knowledge_mapping_payload(capture_source):
    if isinstance(capture_source, CaptureResult):
        capture_dict = capture_source.to_dict()
    else:
        capture_dict = dict(capture_source or {})
    catalog = _build_topic_catalog()
    items = []
    seen_texts = set()

    for block in capture_dict.get("blocks") or []:
        if not isinstance(block, Block):
            if isinstance(block, dict):
                text = str(block.get("text") or "").strip()
                if not text:
                    continue
                key = _normalize_match_text(text)
                if key in seen_texts:
                    continue
                seen_texts.add(key)
                items.append(
                    _build_topic_match_item(
                        text,
                        str(block.get("source_type") or block.get("source") or "screen"),
                        block.get("bbox"),
                        catalog,
                        block_id=str(block.get("id") or ""),
                    )
                )
            continue
        text = str(block.text or "").strip()
        if not text:
            continue
        key = _normalize_match_text(text)
        if key in seen_texts:
            continue
        seen_texts.add(key)
        items.append(
            _build_topic_match_item(
                text,
                "ocr" if str(block.type or "").lower().startswith("ocr") else "dom",
                list(block.bbox) if isinstance(block.bbox, list) else None,
                catalog,
                block_id=str(block.id or ""),
            )
        )

    if not items:
        fallback_texts = []
        if capture_dict.get("title"):
            fallback_texts.append(("title", capture_dict.get("title")))
        if capture_dict.get("summary"):
            fallback_texts.append(("summary", capture_dict.get("summary")))
        if capture_dict.get("screen_text"):
            fallback_texts.append(("screen", capture_dict.get("screen_text")))
        for source_type, text in fallback_texts:
            key = _normalize_match_text(text)
            if key in seen_texts:
                continue
            seen_texts.add(key)
            items.append(
                _build_topic_match_item(
                    text,
                    source_type,
                    None,
                    catalog,
                    block_id="fallback-%s" % source_type,
                )
            )

    _apply_mapping_edits(items, capture_dict.get("mapping_edits") or [], catalog)

    timestamp_value = str(capture_dict.get("timestamp") or datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"))
    timestamp_token = timestamp_value.replace("-", "").replace(":", "").replace("+", "").replace("T", "_")
    stable_suffix = "%04x" % int(_stable_hash_value("%s|%s|%s" % (capture_dict.get("title"), capture_dict.get("url"), timestamp_value)) * 0xFFFF)
    capture_id = "cap_%s_%s" % (timestamp_token, stable_suffix)
    for index, item in enumerate(items):
        item["capture_id"] = capture_id
        item["item_index"] = index
        stable_mapping_seed = "%s|%s|%s|%s|%s" % (
            capture_id,
            item.get("block_id"),
            item.get("text"),
            item.get("source_type"),
            item.get("match_status"),
        )
        item["mapping_item_id"] = "%s_map_%s" % (
            capture_id,
            "%08x" % int(_stable_hash_value(stable_mapping_seed) * 0xFFFFFFFF),
        )
    payload = {
        "capture_id": capture_id,
        "captured_at": timestamp_value,
        "source": {
            "type": capture_dict.get("source_type"),
            "title": capture_dict.get("title"),
            "summary": capture_dict.get("summary"),
            "page_type": capture_dict.get("page_type"),
        },
        "knowledge_base_ref": None,
        "items": items,
    }
    return payload


def _looks_like_formula_text(text):
    raw = str(text or "").strip()
    if not raw:
        return False
    if len(raw) > 180:
        return False
    greek_or_latex = bool(re.search(r"(\\frac|\\sum|\\int|\\sqrt|\\alpha|\\beta|\\gamma|\\theta)", raw))
    if _looks_like_code_text(raw) and not greek_or_latex:
        return False
    has_math_operator = any(token in raw for token in ["=", "+", "-", "*", "/", "∑", "√", "≤", "≥", "≠", "^", "→"])
    has_math_symbols = bool(re.search(r"[(){}\[\]]", raw))
    letter_digit_mix = bool(re.search(r"[A-Za-z].*\d|\d.*[A-Za-z]", raw))
    compact_equation = bool(re.fullmatch(r"[A-Za-z0-9_\-+\-*/=^().{}\[\]\s≤≥≠≈]+", raw))
    if greek_or_latex:
        return True
    if has_math_operator and (has_math_symbols or letter_digit_mix):
        return True
    if has_math_operator and compact_equation and len(raw) <= 32 and any(char.isdigit() for char in raw):
        return True
    return False


def _looks_like_term_text(text):
    raw = str(text or "").strip()
    if not raw:
        return False
    if len(raw) > 48:
        return False
    if _looks_like_formula_text(raw):
        return False
    if _looks_like_code_text(raw):
        return False
    if bool(re.fullmatch(r"[A-Z][A-Z0-9_\-]{1,}", raw)):
        return True
    if bool(re.search(r"\b[A-Z][a-zA-Z]{1,}\b", raw)):
        return True
    if bool(re.fullmatch(r"[\u4e00-\u9fa5]{2,12}", raw)) and any(keyword in raw for keyword in ["定理", "公式", "法则", "原理", "矩阵", "向量", "极限", "导数"]):
        return True
    if "定理" in raw or "公式" in raw or "法则" in raw or "原理" in raw:
        return True
    return False


def _build_entity_id(capture_id, block_id, kind, text):
    seed = "%s|%s|%s|%s" % (
        str(capture_id or ""),
        str(block_id or ""),
        str(kind or ""),
        str(text or ""),
    )
    return "entity_%08x" % int(_stable_hash_value(seed) * 0xFFFFFFFF)


def _normalize_entity(item):
    if isinstance(item, LearningEntity):
        normalized = {
            "entity_id": item.entity_id,
            "block_id": item.block_id,
            "kind": item.kind,
            "text": item.text,
            "normalized_text": item.normalized_text,
            "topic_id": item.topic_id,
            "topic_title": item.topic_title,
            "match_status": item.match_status,
            "confidence": item.confidence,
            "resource_targets": list(item.resource_targets or []),
            "agent_targets": list(item.agent_targets or []),
            "source_type": item.source_type,
            "mapping_item_id": item.mapping_item_id,
            "bbox": item.bbox,
            "source_excerpt": item.source_excerpt,
            "metadata": dict(item.metadata or {}),
        }
    else:
        normalized = dict(item or {})
        normalized["resource_targets"] = list(normalized.get("resource_targets") or [])
        normalized["agent_targets"] = list(normalized.get("agent_targets") or [])
        normalized["metadata"] = dict(normalized.get("metadata") or {})
    return normalized


def build_learning_entities(capture_source):
    if isinstance(capture_source, CaptureResult):
        capture_dict = capture_source.to_dict()
    else:
        capture_dict = dict(capture_source or {})

    knowledge_mapping = capture_dict.get("knowledge_mapping")
    if not isinstance(knowledge_mapping, dict):
        knowledge_mapping = build_knowledge_mapping_payload(capture_dict)
    topic_catalog = _build_topic_catalog()
    topic_index = _build_topic_index(topic_catalog)
    items = list(knowledge_mapping.get("items") or [])
    blocks = list(capture_dict.get("blocks") or [])
    block_by_id = {}
    for block in blocks:
        if isinstance(block, dict):
            block_id = str(block.get("id") or "").strip()
            if block_id:
                block_by_id[block_id] = block

    entities = []
    seen_keys = set()
    capture_id = str(capture_dict.get("capture_id") or knowledge_mapping.get("capture_id") or "").strip()
    for item in items:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        block_id = str(item.get("block_id") or "").strip()
        block = block_by_id.get(block_id) or {}
        matched_topic = item.get("matched_topic") if isinstance(item.get("matched_topic"), dict) else {}
        topic_id = str(matched_topic.get("id") or "").strip() or None
        topic_title = str(matched_topic.get("title") or "").strip() or None
        confidence = float(item.get("ai_score") or item.get("rule_score") or 0)
        mapping_item_id = str(item.get("mapping_item_id") or "").strip() or None
        bbox = block.get("bbox") if isinstance(block, dict) else None
        source_type = str(item.get("source_type") or block.get("source_type") or block.get("source") or "").strip() or None
        excerpt = str(block.get("text") or text).strip()
        status = str(item.get("match_status") or "unmatched")
        resource_targets = list(item.get("resource_targets") or matched_topic.get("resource_targets") or [])
        normalized_text = _normalize_match_text(text)

        def append_entity(kind, fallback_title=None):
            dedupe_key = (kind, normalized_text, block_id)
            if dedupe_key in seen_keys:
                return
            seen_keys.add(dedupe_key)
            entity = LearningEntity(
                entity_id=_build_entity_id(capture_id, block_id, kind, text),
                block_id=block_id,
                kind=kind,
                text=text,
                normalized_text=normalized_text,
                topic_id=topic_id,
                topic_title=topic_title or fallback_title,
                match_status=status,
                confidence=round(confidence, 4),
                resource_targets=resource_targets,
                agent_targets=[agent["id"] for agent in DEFAULT_VISIBLE_AGENTS],
                source_type=source_type,
                mapping_item_id=mapping_item_id,
                bbox=bbox,
                source_excerpt=excerpt[:160],
                metadata={
                    "capture_id": capture_id,
                    "match_reason": item.get("match_reason"),
                    "candidate_count": len(item.get("candidates") or []),
                },
            )
            entities.append(_normalize_entity(entity))

        if status in {"matched", "candidate"}:
            append_entity("knowledge_point", fallback_title=(topic_index.get(topic_id) or {}).get("title") if topic_id else None)
        if _looks_like_formula_text(text):
            append_entity("formula", fallback_title=topic_title)
        elif _looks_like_term_text(text) or status == "unmatched":
            append_entity("term", fallback_title=topic_title)

    if not entities:
        fallback_text = str(capture_dict.get("summary") or capture_dict.get("title") or "").strip()
        if fallback_text:
            entity = LearningEntity(
                entity_id=_build_entity_id(capture_id, "fallback", "term", fallback_text),
                block_id="fallback",
                kind="term",
                text=fallback_text,
                normalized_text=_normalize_match_text(fallback_text),
                topic_id=None,
                topic_title=fallback_text,
                match_status="unmatched",
                confidence=0.0,
                resource_targets=[],
                agent_targets=[agent["id"] for agent in DEFAULT_VISIBLE_AGENTS],
                source_type="summary",
                mapping_item_id=None,
                bbox=None,
                source_excerpt=fallback_text[:160],
                metadata={"capture_id": capture_id, "fallback": True},
            )
            entities.append(_normalize_entity(entity))
    return entities


def _build_topic_index(topic_catalog):
    topic_index = {}
    for topic in topic_catalog or []:
        if not isinstance(topic, dict):
            continue
        topic_id = str(topic.get("id") or "").strip()
        if topic_id:
            topic_index[topic_id] = topic
    return topic_index


def _find_topic_by_hint(topic_catalog, hint_text):
    normalized_hint = _normalize_match_text(hint_text)
    if not normalized_hint:
        return None
    for topic in topic_catalog or []:
        if not isinstance(topic, dict):
            continue
        title_norm = _normalize_match_text(topic.get("title"))
        if title_norm and (normalized_hint in title_norm or title_norm in normalized_hint):
            return topic
        for anchor in topic.get("anchors") or []:
            anchor_norm = _normalize_match_text(anchor)
            if anchor_norm and (normalized_hint in anchor_norm or anchor_norm in normalized_hint):
                return topic
    return None


def _build_structured_resource_items(resource_targets, topic_index):
    resources = []
    seen_targets = set()
    for target in resource_targets or []:
        if not isinstance(target, dict):
            continue
        target_type = str(target.get("type") or "resource").strip() or "resource"
        target_value = str(target.get("target") or "").strip()
        if not target_value:
            continue
        dedupe_key = (target_type, target_value)
        if dedupe_key in seen_targets:
            continue
        target_url = _build_resource_url(target)
        if not target_url:
            continue
        target_title = str(target.get("title") or "").strip()
        if not target_title and target_type == "topic":
            target_title = str((topic_index.get(target_value) or {}).get("title") or "").strip()
        if not target_title:
            target_title = target_value or target_type
        resources.append(
            {
                "title": target_title,
                "target": target_value,
                "type": target_type,
                "url": target_url,
            }
        )
        seen_targets.add(dedupe_key)
    return resources


def _resolve_topic_resource_context(capture_source):
    if isinstance(capture_source, CaptureResult):
        capture_dict = capture_source.to_dict()
    else:
        capture_dict = dict(capture_source or {})

    topic_catalog = _build_topic_catalog()
    topic_index = _build_topic_index(topic_catalog)
    knowledge_mapping = capture_dict.get("knowledge_mapping")
    if not isinstance(knowledge_mapping, dict):
        knowledge_mapping = build_knowledge_mapping_payload(capture_dict)
    items = list(knowledge_mapping.get("items") or [])

    matched_item = next((item for item in items if str(item.get("match_status") or "") == "matched"), None)
    candidate_item = next((item for item in items if str(item.get("match_status") or "") == "candidate"), None)
    selected_item = matched_item or candidate_item or (items[0] if items else {}) or {}
    matched_topic = selected_item.get("matched_topic") if isinstance(selected_item.get("matched_topic"), dict) else {}
    topic_id = str(matched_topic.get("id") or "").strip()
    topic_source = topic_index.get(topic_id) or _find_topic_by_hint(topic_catalog, matched_topic.get("title"))
    if not topic_source and selected_item.get("text"):
        topic_source = _find_topic_by_hint(topic_catalog, selected_item.get("text"))
    topic_source = topic_source or {}
    topic_title = str(matched_topic.get("title") or topic_source.get("title") or selected_item.get("text") or capture_dict.get("title") or "当前内容").strip()
    topic_prerequisites = list(topic_source.get("prerequisites") or [])
    topic_related = list(topic_source.get("related_topics") or [])

    resource_targets = []
    resource_targets.extend(list(selected_item.get("resource_targets") or []))
    resource_targets.extend(list(matched_topic.get("resource_targets") or []))
    resource_targets.extend(list(topic_source.get("resource_targets") or []))
    if not resource_targets and topic_related:
        for related_hint in topic_related:
            related_topic = _find_topic_by_hint(topic_catalog, related_hint)
            if not related_topic:
                continue
            resource_targets.extend(list(related_topic.get("resource_targets") or []))

    resources = _build_structured_resource_items(resource_targets, topic_index)
    if not resources and topic_source:
        resources = _build_structured_resource_items(topic_source.get("resource_targets") or [], topic_index)

    learning_entities = capture_dict.get("learning_entities")
    if not isinstance(learning_entities, list):
        learning_entities = build_learning_entities(
            {
                **capture_dict,
                "knowledge_mapping": knowledge_mapping,
            }
        )

    return {
        "capture": capture_dict,
        "topic_catalog": topic_catalog,
        "topic_index": topic_index,
        "items": items,
        "selected_item": selected_item,
        "matched_topic": matched_topic,
        "topic_source": topic_source,
        "topic_id": topic_id or None,
        "topic_title": topic_title,
        "topic_prerequisites": topic_prerequisites,
        "topic_related": topic_related,
        "resources": resources,
        "learning_entities": learning_entities,
    }


def _role_presentation(role_id):
    return dict(ROLE_PRESENTATIONS.get(str(role_id or "").strip() or "", {}))


def _role_choice(role_id, selected_role_id=None):
    role = _role_presentation(role_id)
    if not role:
        return None
    return {
        "role_id": role.get("role_id"),
        "title": role.get("title"),
        "subtitle": role.get("subtitle"),
        "selected": bool(str(role.get("role_id") or "") == str(selected_role_id or "")),
    }


def _entity_choice(entity):
    entity = dict(entity or {})
    kind = str(entity.get("kind") or "knowledge_point")
    kind_label = {
        "knowledge_point": "知识点",
        "term": "术语",
        "formula": "公式",
    }.get(kind, kind or "知识项")
    summary = str(entity.get("source_excerpt") or entity.get("text") or "").strip()
    if len(summary) > 42:
        summary = summary[:42].rstrip() + "..."
    return {
        "entity_id": entity.get("entity_id"),
        "mapping_item_id": entity.get("mapping_item_id"),
        "title": str(entity.get("topic_title") or entity.get("text") or entity.get("entity_id") or "当前内容"),
        "kind": kind,
        "kind_label": kind_label,
        "status": str(entity.get("match_status") or "unmatched"),
        "summary": summary or "当前没有更多摘要，可先进入角色视角。",
    }


def _normalize_dialog_message(message):
    message = dict(message or {})
    message.setdefault("message_id", "msg_%s" % hashlib.sha1(json.dumps(message, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:10])
    message.setdefault("role", "assistant")
    message.setdefault("title", "学习助手")
    message.setdefault("content", "")
    message.setdefault("message_type", "text")
    message.setdefault("choices", [])
    message.setdefault("actions", [])
    message.setdefault("entity_id", None)
    message.setdefault("role_id", None)
    message.setdefault("status", "ready")
    return message


def _build_dialog_header(capture, selected_entity=None):
    capture = dict(capture or {})
    selected_entity = dict(selected_entity or {})
    title = "学习助手"
    if selected_entity:
        subtitle = "当前聚焦：%s" % str(selected_entity.get("topic_title") or selected_entity.get("text") or "当前知识点")
    else:
        entity_count = len(capture.get("learning_entities") or [])
        subtitle = "当前窗口已整理 %s 个候选任务" % entity_count if entity_count else "当前窗口还没有可用学习项"
    return {
        "title": title,
        "subtitle": subtitle,
    }


def build_dialog_home_view(capture_source, selected_state=None, entity_offset=0):
    context = _resolve_topic_resource_context(capture_source)
    capture = dict(context.get("capture") or {})
    learning_entities = list(context.get("learning_entities") or [])
    selected_state = dict(selected_state or {})
    entity_offset = max(0, int(entity_offset or 0))
    page_size = 4
    entity_choices = [_entity_choice(entity) for entity in learning_entities[entity_offset: entity_offset + page_size]]
    has_more = entity_offset + page_size < len(learning_entities)

    if entity_choices:
        guide_message = _normalize_dialog_message(
            {
                "role": "assistant",
                "title": "学习助手",
                "content": "我把当前窗口整理成一份轻量计划。先选一个推荐知识点，再从 6 个 Agent 里挑一个接手。",
                "message_type": "choice_list",
                "choices": entity_choices,
            }
        )
    else:
        guide_message = _normalize_dialog_message(
            {
                "role": "system",
                "title": "计划入口",
                "content": "我还没有拿到稳定的扫描结果。先重新扫描当前窗口，再继续往下排计划。",
                "message_type": "system_notice",
                "actions": [
                    {"action": "dialog_open_tool", "tool_id": "scan_window", "label": "立即扫描"},
                    {"action": "focus_input", "label": "直接提问"},
                ],
            }
        )

    next_actions = []
    if has_more:
        next_actions.append({"action": "dialog_show_more_entities", "label": "查看更多结果", "entity_offset": entity_offset + page_size})
    next_actions.append({"action": "dialog_open_tool", "tool_id": "scan_window", "label": "重新扫描当前窗口"})

    return {
        "screen": "home" if entity_offset == 0 else "entity_list_more",
        "header": _build_dialog_header(capture),
        "status_text": "先选知识点，再选角色，像 Codex 计划模式一样推进。" if learning_entities else "当前没有可用的学习结果。",
        "selected_entity": None,
        "entity_choices": entity_choices,
        "role_choices": [],
        "tool_actions": [
            {"tool_id": "scan_window", "label": "重新扫描当前窗口", "description": "刷新当前窗口的识别结果"},
            {"tool_id": "avatar_manager", "label": "桌宠形象", "description": "打开桌宠形象设置"},
            {"tool_id": "capture_preview", "label": "查看完整页面", "description": "打开完整扫描预览页"},
        ],
        "messages": [guide_message],
        "input_enabled": True,
        "next_actions": next_actions,
        "plan_mode": {
            "title": "PLAN MODE",
            "objective": "先锁定推荐知识点，再进入 Agent 分工",
            "steps": [
                {
                    "index": 1,
                    "title": "锁定知识点",
                    "detail": "先从首屏推荐结果里选一个最值得处理的内容。",
                },
                {
                    "index": 2,
                    "title": "选择 Agent",
                    "detail": "学习规划师、讲解老师、练习教练等角色按需接手。",
                },
                {
                    "index": 3,
                    "title": "继续推进",
                    "detail": "需要时再跳到完整页、练习页或复盘页。",
                },
            ],
            "constraints": [
                "旧页面保留",
                "输入框始终可用",
                "深度内容跳转到独立页面",
            ],
        },
        "meta": {
            "entity_offset": entity_offset,
            "entity_total": len(learning_entities),
            "has_more_entities": has_more,
            "selected_entity_id": selected_state.get("entity_id"),
            "selected_role_id": selected_state.get("agent_id"),
        },
    }


def _default_dialog_role_id(selected_entity=None):
    return "planner_agent"


def build_dialog_entity_view(capture_source, selected_state=None):
    context = _resolve_topic_resource_context(capture_source)
    capture = dict(context.get("capture") or {})
    learning_entities = list(context.get("learning_entities") or [])
    selected_state = dict(selected_state or {})
    selected_entity_id = str(selected_state.get("entity_id") or "").strip()
    selected_role_id = str(selected_state.get("agent_id") or "").strip()
    selected_entity = next(
        (dict(entity) for entity in learning_entities if str(entity.get("entity_id") or "").strip() == selected_entity_id),
        None,
    )
    if selected_entity is None and learning_entities:
        selected_entity = dict(learning_entities[0])
    if not selected_role_id:
        selected_role_id = _default_dialog_role_id(selected_entity)

    role_choices = []
    for role_id in ["qa_agent", "planner_agent", "practice_agent", "term_formula_agent", "replay_agent", "scan_agent"]:
        role_choice = _role_choice(role_id, selected_role_id=selected_role_id)
        if role_choice:
            role_choices.append(role_choice)

    if selected_entity:
        guide_message = _normalize_dialog_message(
            {
                "role": "assistant",
                "title": "学习助手",
                "content": "你已经选中了「%s」，接下来想让哪位角色先帮你？"
                % str(selected_entity.get("topic_title") or selected_entity.get("text") or "当前知识点"),
                "message_type": "choice_list",
                "choices": role_choices,
                "entity_id": selected_entity.get("entity_id"),
            }
        )
    else:
        guide_message = _normalize_dialog_message(
            {
                "role": "system",
                "title": "系统提示",
                "content": "当前还没有可用的知识点，请先重新扫描。",
                "message_type": "system_notice",
            }
        )

    return {
        "screen": "entity_detail",
        "header": _build_dialog_header(capture, selected_entity=selected_entity),
        "status_text": "先选一个 Agent，我们用不同视角继续理解这个知识点。",
        "selected_entity": _entity_choice(selected_entity) if selected_entity else None,
        "entity_choices": [],
        "role_choices": role_choices,
        "tool_actions": [
            {"tool_id": "scan_window", "label": "重新扫描当前窗口", "description": "刷新当前窗口的识别结果"},
            {"tool_id": "avatar_manager", "label": "桌宠形象", "description": "打开桌宠形象设置"},
            {"tool_id": "capture_preview", "label": "查看完整页面", "description": "打开完整扫描预览页"},
        ],
        "messages": [guide_message],
        "input_enabled": True,
        "next_actions": [
            {"action": "dialog_back_home", "label": "返回知识点列表"},
        ],
        "meta": {
            "selected_entity_id": (selected_entity or {}).get("entity_id"),
            "selected_role_id": selected_role_id,
        },
    }


def build_dialog_role_response_view(capture_source, selected_state=None, role_id=None):
    context = _resolve_topic_resource_context(capture_source)
    capture = dict(context.get("capture") or {})
    learning_entities = list(context.get("learning_entities") or [])
    selected_state = dict(selected_state or {})
    selected_entity_id = str(selected_state.get("entity_id") or "").strip()
    selected_entity = next(
        (dict(entity) for entity in learning_entities if str(entity.get("entity_id") or "").strip() == selected_entity_id),
        None,
    )
    if selected_entity is None and learning_entities:
        selected_entity = dict(learning_entities[0])
    active_role_id = str(role_id or selected_state.get("agent_id") or "").strip()
    if not active_role_id:
        active_role_id = _default_dialog_role_id(selected_entity)
    active_role = _role_presentation(active_role_id)
    answer_contract = build_answer_contract_payload(capture)
    practice_payload = build_micro_practice_payload(capture)
    replay_overview = build_learning_path_overview()
    topic_prerequisites = list(context.get("topic_prerequisites") or [])
    topic_related = list(context.get("topic_related") or [])
    capture_blocks = list(capture.get("blocks") or [])
    mapping_items = list((capture.get("knowledge_mapping") or {}).get("items") or [])
    current_title = str((selected_entity or {}).get("topic_title") or (selected_entity or {}).get("text") or context.get("topic_title") or "当前知识点")

    message = None
    next_actions = [{"action": "dialog_back_roles", "label": "返回角色选择"}]
    if active_role_id == "qa_agent":
        message = _normalize_dialog_message(
            {
                "role": "assistant",
                "title": active_role.get("title") or "讲解老师",
                "content": "%s\n\n卡点：%s\n\n解释：%s\n\n下一步：%s"
                % (
                    active_role.get("opening") or "",
                    str(answer_contract.get("card_point") or "当前还没有稳定卡点，先从最像知识点的内容开始。").strip(),
                    str(answer_contract.get("explanation") or "当前没有更多解释摘要。").strip(),
                    str(answer_contract.get("next_step") or "继续追问，或者切到别的角色看同一知识点。").strip(),
                ),
                "message_type": "role_summary",
                "entity_id": (selected_entity or {}).get("entity_id"),
                "role_id": active_role_id,
                "actions": [
                    {"action": "dialog_open_tool", "tool_id": "current_answer", "label": "查看完整讲解"},
                ],
            }
        )
    elif active_role_id == "planner_agent":
        sequence_lines = []
        for index, item in enumerate(topic_prerequisites[:2] + [current_title] + topic_related[:2], start=1):
            sequence_lines.append("%s. %s" % (index, item))
        message = _normalize_dialog_message(
            {
                "role": "assistant",
                "title": active_role.get("title") or "学习规划师",
                "content": "%s\n\n推荐顺序：\n%s\n\n前置知识：%s\n相关知识：%s"
                % (
                    active_role.get("opening") or "",
                    "\n".join(sequence_lines) or "1. 当前知识点",
                    "、".join(topic_prerequisites[:3]) or "当前没有明确前置知识",
                    "、".join(topic_related[:3]) or "当前没有明确相关知识",
                ),
                "message_type": "role_summary",
                "entity_id": (selected_entity or {}).get("entity_id"),
                "role_id": active_role_id,
                "actions": [
                    {"action": "dialog_back_home", "label": "换一个知识点"},
                ],
            }
        )
    elif active_role_id == "practice_agent":
        questions = [item for item in (practice_payload.get("questions") or []) if isinstance(item, dict)]
        question_preview = []
        for index, question in enumerate(questions[:2], start=1):
            question_preview.append("%s. %s" % (index, str(question.get("stem") or "未命名题目").strip()))
        message = _normalize_dialog_message(
            {
                "role": "assistant",
                "title": active_role.get("title") or "练习教练",
                "content": "%s\n\n当前练习：%s\n\n题目预览：\n%s"
                % (
                    active_role.get("opening") or "",
                    str((practice_payload.get("knowledge_point") or {}).get("title") or current_title),
                    "\n".join(question_preview) or "当前还没有可展示的练习题。",
                ),
                "message_type": "role_summary",
                "entity_id": (selected_entity or {}).get("entity_id"),
                "role_id": active_role_id,
                "actions": [
                    {"action": "dialog_open_tool", "tool_id": "assistant_practice", "label": "开始完整练习"},
                ],
            }
        )
    elif active_role_id == "term_formula_agent":
        entity_counts = {
            "knowledge_point": sum(1 for entity in learning_entities if str(entity.get("kind") or "") == "knowledge_point"),
            "term": sum(1 for entity in learning_entities if str(entity.get("kind") or "") == "term"),
            "formula": sum(1 for entity in learning_entities if str(entity.get("kind") or "") == "formula"),
        }
        message = _normalize_dialog_message(
            {
                "role": "assistant",
                "title": active_role.get("title") or "术语解析员",
                "content": "%s\n\n当前聚焦：%s\n\n术语数：%s，公式数：%s，知识点数：%s"
                % (
                    active_role.get("opening") or "",
                    current_title,
                    entity_counts.get("term"),
                    entity_counts.get("formula"),
                    entity_counts.get("knowledge_point"),
                ),
                "message_type": "role_summary",
                "entity_id": (selected_entity or {}).get("entity_id"),
                "role_id": active_role_id,
                "actions": [
                    {"action": "dialog_open_tool", "tool_id": "resource_page", "label": "查看资源"},
                ],
            }
        )
    elif active_role_id == "replay_agent":
        day_count = len(replay_overview.get("days") or [])
        session_count = sum(len(day.get("sessions") or []) for day in replay_overview.get("days") or [])
        message = _normalize_dialog_message(
            {
                "role": "assistant",
                "title": active_role.get("title") or "复盘教练",
                "content": "%s\n\n当前可回看 %s 天记录，共 %s 次学习会话。"
                % (
                    active_role.get("opening") or "",
                    day_count,
                    session_count,
                ),
                "message_type": "role_summary",
                "entity_id": (selected_entity or {}).get("entity_id"),
                "role_id": active_role_id,
                "actions": [
                    {"action": "dialog_open_tool", "tool_id": "assistant_learning_path", "label": "打开完整复盘"},
                ],
            }
        )
    else:
        message = _normalize_dialog_message(
            {
                "role": "assistant",
                "title": active_role.get("title") or "屏幕观察员",
                "content": "%s\n\n当前屏幕块：%s 个，知识映射项：%s 个，当前知识点：%s。"
                % (
                    active_role.get("opening") or "",
                    len(capture_blocks),
                    len(mapping_items),
                    current_title,
                ),
                "message_type": "role_summary",
                "entity_id": (selected_entity or {}).get("entity_id"),
                "role_id": active_role_id,
                "actions": [
                    {"action": "dialog_open_tool", "tool_id": "scan_window", "label": "重新扫描当前窗口"},
                ],
            }
        )

    role_choices = []
    for candidate_role_id in ["qa_agent", "planner_agent", "practice_agent", "term_formula_agent", "replay_agent", "scan_agent"]:
        role_choice = _role_choice(candidate_role_id, selected_role_id=active_role_id)
        if role_choice:
            role_choices.append(role_choice)

    return {
        "screen": "entity_detail",
        "header": _build_dialog_header(capture, selected_entity=selected_entity),
        "status_text": "%s 正在从自己的角度帮你继续理解这个知识点。" % str(active_role.get("title") or "当前角色"),
        "selected_entity": _entity_choice(selected_entity) if selected_entity else None,
        "entity_choices": [],
        "role_choices": role_choices,
        "tool_actions": [
            {"tool_id": "scan_window", "label": "重新扫描当前窗口", "description": "刷新当前窗口的识别结果"},
            {"tool_id": "avatar_manager", "label": "桌宠形象", "description": "打开桌宠形象设置"},
            {"tool_id": "capture_preview", "label": "查看完整页面", "description": "打开完整扫描预览页"},
        ],
        "messages": [message] if message else [],
        "input_enabled": True,
        "next_actions": next_actions,
        "meta": {
            "selected_entity_id": (selected_entity or {}).get("entity_id"),
            "selected_role_id": active_role_id,
        },
    }


def _build_ui_action_plan(capture_source):
    context = _resolve_topic_resource_context(capture_source)
    topic_title = context.get("topic_title") or "当前内容"
    topic_prerequisites = context.get("topic_prerequisites") or []
    topic_related = context.get("topic_related") or []
    resources = context.get("resources") or []
    selected_item = context.get("selected_item") or {}
    matched_topic = context.get("matched_topic") or {}
    topic_source = context.get("topic_source") or {}
    learning_entities = list(context.get("learning_entities") or [])

    current_answer = build_answer_contract_payload(context.get("capture") or {})
    bubble_text_parts = []
    if selected_item.get("match_status") == "matched":
        bubble_text_parts.append("当前命中「%s」。" % topic_title)
    elif selected_item.get("match_status") == "candidate":
        bubble_text_parts.append("当前更像是「%s」，先别急着下结论。" % topic_title)
    else:
        bubble_text_parts.append("先从当前屏幕中最像知识点的内容开始。")
    if topic_prerequisites:
        bubble_text_parts.append("先补前置知识：%s。" % "、".join(topic_prerequisites[:2]))
    if topic_related:
        bubble_text_parts.append("再看相关知识：%s。" % "、".join(topic_related[:2]))
    if resources:
        first_resource = resources[0]
        bubble_text_parts.append("可先从「%s」开始。" % str(first_resource.get("title") or first_resource.get("target") or "资源"))

    menu_items = []
    seen_labels = set()

    def add_menu_item(action, label, description, href=None):
        key = (str(label or "").strip(), str(description or "").strip(), str(href or "").strip())
        if key in seen_labels:
            return
        seen_labels.add(key)
        menu_items.append(
            {
                "action": action,
                "label": label,
                "description": description,
                "href": href,
            }
        )

    add_menu_item("current_answer", "当前答案", str(current_answer.get("card_point") or "先看当前卡点"))
    add_menu_item("related_knowledge", "相关知识", "进入当前知识点的相关知识层", "/resource/topic/%s" % (context.get("topic_id") or "topic_unknown"))
    add_menu_item("scan_window", "扫描屏幕", "扫描当前活动窗口并高亮知识点", "/capture/trigger?scope=window")
    add_menu_item("learning_path", "学习顺序", "按前置知识链依次进入下一项", "/learning-path/replay")
    if resources:
        add_menu_item("resource_page", "知识资源页", "查看当前知识点资源列表", resources[0].get("url"))
    if topic_source.get("title"):
        add_menu_item("topic_detail", "知识详情", "进入单独知识资源页", "/resource/topic/%s" % (context.get("topic_id") or "topic_unknown"))
    add_menu_item("avatar_manager", "桌宠形象", "设置桌宠头像并生成 MapleStory 风格精灵", "/avatar-manager")

    recommended_sequence = []
    if topic_prerequisites:
        for prerequisite in topic_prerequisites:
            recommended_sequence.append(
                {
                    "title": prerequisite,
                    "reason": "前置知识链",
                }
            )
    if topic_title:
        recommended_sequence.append(
            {
                "title": topic_title,
                "reason": "当前知识点",
            }
        )
    for related in topic_related[:2]:
        recommended_sequence.append(
            {
                "title": related,
                "reason": "相关知识",
            }
        )

    selected_entity = None
    selected_mapping_item_id = str(selected_item.get("mapping_item_id") or "").strip()
    for entity in learning_entities:
        if str(entity.get("mapping_item_id") or "").strip() == selected_mapping_item_id:
            selected_entity = dict(entity)
            break
    if selected_entity is None and learning_entities:
        selected_entity = dict(learning_entities[0])

    selected_entity_kind = str((selected_entity or {}).get("kind") or "knowledge_point")
    default_agent = _default_dialog_role_id(selected_entity)

    capture_payload = context.get("capture") or {}
    practice_payload = build_micro_practice_payload(
        {
            "capture_id": capture_payload.get("capture_id"),
            "topic_id": (selected_entity or {}).get("topic_id") or context.get("topic_id"),
            "topic_title": (selected_entity or {}).get("topic_title") or topic_title,
        }
    )
    replay_overview = build_learning_path_overview()
    replay_summary = {
        "ok": replay_overview.get("ok"),
        "session_count": sum(len(day.get("sessions") or []) for day in replay_overview.get("days") or []),
        "latest_session_id": ((replay_overview.get("days") or [{}])[0].get("sessions") or [{}])[0].get("session_id") if replay_overview.get("days") else None,
        "href": "/learning-path/replay",
    }
    agent_payloads = {
        "scan_agent": {
            "title": "扫描识别",
            "selected_item": selected_item,
            "selected_entity": selected_entity,
            "blocks": list(capture_payload.get("blocks") or []),
            "counts": {
                "block_count": len(capture_payload.get("blocks") or []),
                "mapping_count": len((capture_payload.get("knowledge_mapping") or {}).get("items") or []),
            },
        },
        "term_formula_agent": {
            "title": "术语公式抽取",
            "selected_entity": selected_entity,
            "entities": learning_entities,
            "entity_counts": {
                "knowledge_point": sum(1 for entity in learning_entities if str(entity.get("kind") or "") == "knowledge_point"),
                "term": sum(1 for entity in learning_entities if str(entity.get("kind") or "") == "term"),
                "formula": sum(1 for entity in learning_entities if str(entity.get("kind") or "") == "formula"),
            },
        },
        "planner_agent": {
            "title": "学习规划",
            "selected_entity": selected_entity,
            "recommended_sequence": recommended_sequence,
            "topic_prerequisites": topic_prerequisites,
            "topic_related": topic_related,
            "next_step": current_answer.get("next_step"),
        },
        "qa_agent": {
            "title": "讲解答疑",
            "selected_entity": selected_entity,
            "answer_contract": current_answer,
        },
        "practice_agent": {
            "title": "练习测验",
            "selected_entity": selected_entity,
            "practice_payload": practice_payload,
        },
        "replay_agent": {
            "title": "复盘回放",
            "selected_entity": selected_entity,
            "replay_summary": replay_summary,
        },
    }
    assistant_panel = AssistantPanel(
        entry_mode="hybrid",
        selected_entity=selected_entity,
        visible_agents=DEFAULT_VISIBLE_AGENTS,
        default_agent=default_agent,
        learning_entities=learning_entities,
        recommended_sequence=recommended_sequence,
        agent_payloads=agent_payloads,
    )
    selected_state = {
        "entity_id": (selected_entity or {}).get("entity_id"),
        "agent_id": default_agent,
    }
    dialog_home_view = build_dialog_home_view(context.get("capture") or {}, selected_state=selected_state, entity_offset=0)
    dialog_entity_view = build_dialog_entity_view(context.get("capture") or {}, selected_state=selected_state)
    dialog_role_views = {}
    for role_id in ROLE_PRESENTATIONS:
        dialog_role_views[role_id] = build_dialog_role_response_view(
            context.get("capture") or {},
            selected_state=selected_state,
            role_id=role_id,
        )

    return {
        "version": "1.0",
        "topic_id": context.get("topic_id"),
        "topic_title": topic_title,
        "bubble": {
            "text": " ".join(part for part in bubble_text_parts if part).strip() or "先看当前知识点，再决定下一步。",
            "auto_hide_ms": 1800,
        },
        "menu_items": menu_items,
        "recommended_sequence": recommended_sequence,
        "current_answer": current_answer,
        "resource_page": {
            "title": topic_title,
            "resources": resources,
            "source_title": str((topic_source or {}).get("title") or topic_title),
        },
        "selected_item": selected_item,
        "matched_topic": matched_topic,
        "topic_prerequisites": topic_prerequisites,
        "topic_related": topic_related,
        "learning_entities": learning_entities,
        "dialog_views": {
            "home": dialog_home_view,
            "entity_detail": dialog_entity_view,
            "roles": dialog_role_views,
        },
        "assistant_panel": {
            "entry_mode": assistant_panel.entry_mode,
            "selected_entity": assistant_panel.selected_entity,
            "visible_agents": list(assistant_panel.visible_agents or []),
            "default_agent": assistant_panel.default_agent,
            "learning_entities": list(assistant_panel.learning_entities or []),
            "recommended_sequence": list(assistant_panel.recommended_sequence or []),
            "agent_payloads": dict(assistant_panel.agent_payloads or {}),
        },
    }


def _get_ui_action_history():
    if not UI_ACTIONS_PATH.exists():
        return []
    try:
        data = json.loads(UI_ACTIONS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return []
    return data if isinstance(data, list) else []


def _append_ui_action(action):
    if not isinstance(action, dict):
        return {"ok": False, "error": "bad_request"}
    history = _get_ui_action_history()
    history.append(action)
    try:
        UI_ACTIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
        UI_ACTIONS_PATH.write_text(json.dumps(history[-200:], ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        return {"ok": False, "error": "write_failed"}
    return {"ok": True, "action": action}


def _is_placeholder_answer_text(value):
    text = str(value or "").strip()
    if not text:
        return True
    normalized = "".join(text.split())
    if not normalized:
        return True
    if set(normalized) <= {"?", "？"}:
        return True
    return False


def _normalize_error_text(text):
    return re.sub(r"\s+", " ", str(text or "").strip()).lower()


def _classify_error_type(question_text, selected_text="", screen_text="", summary_text=""):
    blob_parts = [question_text, selected_text, screen_text, summary_text]
    blob = _normalize_error_text(" ".join(part for part in blob_parts if str(part or "").strip()))
    if not blob:
        return "unknown"

    syntax_keywords = [
        "syntaxerror",
        "typeerror",
        "referenceerror",
        "attributeerror",
        "nameerror",
        "illegal",
        "unexpected token",
        "missing ",
        "parse error",
        "编译错误",
        "语法错误",
        "报错",
    ]
    if any(keyword in blob for keyword in syntax_keywords):
        return "syntax_error"
    if _looks_like_error_text(blob):
        return "syntax_error"

    step_keywords = [
        "步骤",
        "怎么做",
        "如何操作",
        "下一步",
        "执行",
        "点哪里",
        "怎么点",
        "怎么配置",
        "怎么设置",
    ]
    if any(keyword in blob for keyword in step_keywords):
        return "step_error"

    prerequisite_keywords = [
        "看不懂",
        "不懂",
        "不会",
        "不会做",
        "基础",
        "前置",
        "前置知识",
        "没学过",
        "没理解",
        "不理解",
        "不知道",
        "概念",
    ]
    if any(keyword in blob for keyword in prerequisite_keywords):
        return "prerequisite_missing"

    concept_keywords = [
        "什么意思",
        "是什么",
        "为什么",
        "原理",
        "区别",
        "理解",
        "概念",
        "含义",
    ]
    if any(keyword in blob for keyword in concept_keywords):
        return "concept_confusion"

    return "topic_confusion"


def _build_correction_strategy(error_type, topic_title, topic_prerequisites, topic_related):
    topic_title = str(topic_title or "").strip() or "当前知识点"
    topic_prerequisites = [str(item).strip() for item in (topic_prerequisites or []) if str(item).strip()]
    topic_related = [str(item).strip() for item in (topic_related or []) if str(item).strip()]

    if error_type == "syntax_error":
        return {
            "mode": "direct_fix",
            "card_point": "你当前更像是卡在语法或表达细节上。",
            "explanation": "先直接定位错误点，再看它为什么会触发，而不是重新讲一遍整段内容。",
            "answer": "先把报错信息、语法位置和最小复现代码对齐，再逐行修正。",
            "next_step": "下一步：把报错原文或最小代码片段贴出来，我先帮你定位具体错误点。",
        }
    if error_type == "step_error":
        return {
            "mode": "step_by_step",
            "card_point": "你当前更像是卡在操作步骤上。",
            "explanation": "这类问题不适合一次讲太多，应该拆成可执行的步骤逐步确认。",
            "answer": "先把当前步骤拆到最小动作，再确认下一步该点哪里、改哪里、看什么结果。",
            "next_step": "下一步：先只完成当前一步，完成后把结果发我，我再带你走下一步。",
        }
    if error_type == "prerequisite_missing":
        next_prereq = "、".join(topic_prerequisites[:3]) if topic_prerequisites else "最基础的前置概念"
        return {
            "mode": "prerequisite_first",
            "card_point": "你当前更像是缺少前置知识。",
            "explanation": "先补最关键的基础，再回到当前知识点，会比重复原答案更有效。",
            "answer": "先补齐 %s，再回到「%s」继续理解和练习。" % (next_prereq, topic_title),
            "next_step": "下一步：先看一遍这个前置知识点，再把你现在最不懂的一句发给我。",
        }
    if error_type == "concept_confusion":
        related_text = "、".join(topic_related[:3]) if topic_related else "相关知识点"
        return {
            "mode": "principle_first",
            "card_point": "你当前更像是概念没有理顺。",
            "explanation": "这类问题先讲原理和边界，再补例子，效果通常比直接给答案更好。",
            "answer": "先把「%s」的核心原理、边界条件和一个例子捋清楚，再回到题目。" % topic_title,
            "next_step": "下一步：先对比一下「%s」和「%s」的区别，再告诉我你卡在哪一处。" % (topic_title, related_text),
        }
    related_text = "、".join(topic_related[:2]) if topic_related else "相关知识点"
    return {
        "mode": "topic_realign",
        "card_point": "当前内容还没有稳定命中明确错误类型。",
        "explanation": "先重新对齐题目、关键词和知识点，再决定是补前置知识、讲原理还是拆步骤。",
        "answer": "先把当前题目重新改写成一句清晰的问题，再从「%s」和「%s」两个方向继续排查。" % (topic_title, related_text),
        "next_step": "下一步：把你现在看到的题目原文发我，我先帮你重新分辨它属于哪一类问题。",
    }


def _collect_error_signals(text):
    normalized = _normalize_error_text(text)
    if not normalized:
        return []

    signal_groups = [
        ("syntax_error", ["syntaxerror", "typeerror", "referenceerror", "attributeerror", "nameerror", "语法错误", "报错", "编译错误"]),
        ("step_error", ["步骤", "怎么做", "怎么点", "怎么配置", "怎么设置", "执行", "操作"]),
        ("prerequisite_missing", ["前置知识", "前置", "基础", "没学过", "不会", "看不懂", "不理解", "没理解"]),
        ("concept_confusion", ["什么意思", "是什么", "为什么", "原理", "区别", "概念", "理解"]),
        ("topic_confusion", ["题意", "题目", "题干", "条件"]),
    ]

    signals = []
    for signal, keywords in signal_groups:
        if any(keyword in normalized for keyword in keywords):
            signals.append(signal)
    return signals


def _classify_boundary_case(capture_dict, selected_status, selected_text, topic_title, topic_prerequisites, topic_related):
    question_text = str(capture_dict.get("question") or capture_dict.get("user_question") or "").strip()
    answer_text = str(
        capture_dict.get("submitted_answer")
        or capture_dict.get("user_answer")
        or capture_dict.get("answer_text")
        or capture_dict.get("student_answer")
        or ""
    ).strip()

    if not question_text and not answer_text:
        return {
            "boundary_case": "fallback_unknown",
            "boundary_reason": "没有足够输入信息",
            "priority_error_type": "unknown",
        }

    combined_text = " ".join(part for part in [question_text, answer_text] if str(part or "").strip())
    signals = _collect_error_signals(combined_text)

    partial_markers = ["一半", "部分", "差一点", "还差", "但是", "不过", "还没", "不确定", "似乎", "可能"]
    if answer_text and selected_status in {"matched", "candidate"}:
        normalized_answer = _normalize_error_text(answer_text)
        normalized_topic = " ".join(
            _normalize_error_text(item)
            for item in [topic_title, selected_text]
            if str(item or "").strip()
        )
        has_partial_marker = any(marker in normalized_answer for marker in partial_markers)
        has_topic_marker = any(_normalize_error_text(item) in normalized_answer for item in [topic_title, selected_text] if str(item or "").strip())
        if has_partial_marker and (has_topic_marker or normalized_topic):
            priority = next((item for item in ["syntax_error", "step_error"] if item in signals), "concept_confusion")
            return {
                "boundary_case": "partial_correct",
                "boundary_reason": "用户答案包含部分正确和待补充信号",
                "priority_error_type": priority,
            }

    if len(signals) >= 2 and any(item in signals for item in ["syntax_error", "step_error"]):
        priority_order = ["syntax_error", "step_error", "prerequisite_missing", "concept_confusion", "topic_confusion"]
        priority = next((item for item in priority_order if item in signals), signals[0])
        return {
            "boundary_case": "multi_error",
            "boundary_reason": "同时出现多个错误信号",
            "priority_error_type": priority,
        }

    if selected_status == "unmatched" and not signals:
        return {
            "boundary_case": "fallback_unknown",
            "boundary_reason": "缺少稳定命中和明确错误信号",
            "priority_error_type": "unknown",
        }

    return {
        "boundary_case": "none",
        "boundary_reason": "",
        "priority_error_type": signals[0] if signals else "unknown",
    }


def _load_answer_feedback_state():
    if not ANSWER_FEEDBACK_STATE_PATH.exists():
        return {}
    try:
        data = json.loads(ANSWER_FEEDBACK_STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _save_answer_feedback_state(state):
    try:
        ANSWER_FEEDBACK_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        ANSWER_FEEDBACK_STATE_PATH.write_text(
            json.dumps(state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        return


def _append_answer_feedback_record(record):
    try:
        ANSWER_FEEDBACK_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with ANSWER_FEEDBACK_LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True))
            handle.write("\n")
    except Exception:
        return


def _build_answer_feedback_key(topic_id, topic_title, question_text, selected_text):
    seed = "|".join(
        [
            _normalize_classification_text(topic_id),
            _normalize_classification_text(topic_title),
            _normalize_classification_text(question_text),
            _normalize_classification_text(selected_text),
        ]
    )
    digest = hashlib.sha1(seed.encode("utf-8")).hexdigest()
    return "answer_feedback_%s" % digest


def _register_answer_failure(topic_id, topic_title, question_text, selected_text):
    question_text = str(question_text or "").strip()
    if not question_text:
        return {
            "key": "",
            "count": 0,
            "level": "normal",
        }

    feedback_key = _build_answer_feedback_key(topic_id, topic_title, question_text, selected_text)
    state = _load_answer_feedback_state()
    entry = state.get(feedback_key)
    if not isinstance(entry, dict):
        entry = {}

    try:
        count = int(entry.get("count") or 0) + 1
    except Exception:
        count = 1

    state[feedback_key] = {
        "count": count,
        "topic_id": str(topic_id or "").strip() or None,
        "topic_title": str(topic_title or "").strip() or None,
        "question_text": question_text,
        "selected_text": str(selected_text or "").strip() or None,
    }
    _save_answer_feedback_state(state)

    if count >= ANSWER_DOWNSHIFT_MINIMAL_COUNT:
        level = "minimal"
    elif count >= ANSWER_DOWNSHIFT_REDUCED_COUNT:
        level = "reduced"
    else:
        level = "normal"

    return {
        "key": feedback_key,
        "count": count,
        "level": level,
    }


def _record_answer_feedback(capture_dict, selected_status, selected_text, topic_id, topic_title, error_type, boundary_case, priority_error_type, correction_mode, feedback_state, correction, answer_contract):
    record = {
        "timestamp": str(capture_dict.get("timestamp") or datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")),
        "capture_id": capture_dict.get("capture_id"),
        "topic_id": topic_id or None,
        "topic_title": topic_title,
        "selected_status": selected_status,
        "selected_text": selected_text,
        "error_type": error_type,
        "boundary_case": boundary_case,
        "priority_error_type": priority_error_type,
        "correction_mode": correction_mode,
        "feedback_count": int(feedback_state.get("count") or 0),
        "feedback_level": str(feedback_state.get("level") or "normal"),
        "card_point": answer_contract.get("card_point") if isinstance(answer_contract, dict) else None,
        "answer_excerpt": str((answer_contract or {}).get("answer") or "")[:120],
        "next_step": correction.get("next_step"),
    }
    _append_answer_feedback_record(record)


def _is_meaningful_answer_contract(model_contract):
    if not isinstance(model_contract, dict):
        return False
    for key in ("card_point", "explanation", "answer", "topic_title"):
        if not _is_placeholder_answer_text(model_contract.get(key)):
            return True
    resources = model_contract.get("resources")
    return isinstance(resources, list) and len(resources) > 0


def _merge_answer_contract_payloads(base_contract, model_contract, topic_index):
    merged = dict(base_contract or {})
    if not isinstance(model_contract, dict):
        return merged
    if not _is_meaningful_answer_contract(model_contract):
        return merged

    allowed_status = {"matched", "candidate", "unmatched"}
    model_status = str(model_contract.get("status") or "").strip()
    if model_status in allowed_status and not _is_placeholder_answer_text(model_contract.get("card_point")):
        merged["status"] = model_status

    for key in ("topic_id", "topic_title", "error_type", "correction_mode", "next_step", "card_point", "explanation", "answer"):
        value = model_contract.get(key)
        if isinstance(value, str):
            value = value.strip()
        if value and not _is_placeholder_answer_text(value):
            merged[key] = value

    version = str(model_contract.get("version") or "").strip()
    if version:
        merged["version"] = version

    output_order = model_contract.get("output_order")
    if isinstance(output_order, list):
        normalized_output_order = [str(item).strip() for item in output_order if str(item).strip()]
        if normalized_output_order:
            merged["output_order"] = normalized_output_order

    model_resources = model_contract.get("resources")
    if isinstance(model_resources, list):
        normalized_resources = _build_structured_resource_items(model_resources, topic_index)
        if normalized_resources:
            merged["resources"] = normalized_resources

    merged["version"] = "1.0"
    merged["output_order"] = ["card_point", "explanation", "answer", "resources"]
    return merged


def build_answer_contract_payload(capture_source):
    if isinstance(capture_source, CaptureResult):
        capture_dict = capture_source.to_dict()
    else:
        capture_dict = dict(capture_source or {})

    topic_catalog = _build_topic_catalog()
    topic_index = _build_topic_index(topic_catalog)
    knowledge_mapping = capture_dict.get("knowledge_mapping")
    if not isinstance(knowledge_mapping, dict):
        knowledge_mapping = build_knowledge_mapping_payload(capture_dict)
    items = list(knowledge_mapping.get("items") or [])

    matched_item = next((item for item in items if str(item.get("match_status") or "") == "matched"), None)
    candidate_item = next((item for item in items if str(item.get("match_status") or "") == "candidate"), None)
    fallback_item = items[0] if items else None
    selected_item = matched_item or candidate_item or fallback_item or {}
    selected_status = str(selected_item.get("match_status") or "unmatched")
    selected_text = str(selected_item.get("text") or capture_dict.get("summary") or capture_dict.get("title") or "").strip()
    matched_topic = selected_item.get("matched_topic") if isinstance(selected_item.get("matched_topic"), dict) else {}
    topic_id = str(matched_topic.get("id") or "").strip()
    topic_source = topic_index.get(topic_id) or _find_topic_by_hint(topic_catalog, matched_topic.get("title")) or _find_topic_by_hint(topic_catalog, selected_text)
    topic_title = (
        str(matched_topic.get("title") or "").strip()
        or str((topic_source or {}).get("title") or "").strip()
        or selected_text
        or "当前内容"
    )
    topic_prerequisites = list((topic_source or {}).get("prerequisites") or [])
    topic_related = list((topic_source or {}).get("related_topics") or [])
    question_text = str(capture_dict.get("question") or capture_dict.get("user_question") or "").strip()
    has_question = bool(question_text)
    error_type = _classify_error_type(
        question_text=question_text,
        selected_text="",
        screen_text=str(capture_dict.get("screen_text") or "") if has_question else "",
        summary_text=str(capture_dict.get("summary") or "") if has_question else "",
    ) if has_question else "unknown"
    resource_targets = []
    resource_targets.extend(list(selected_item.get("resource_targets") or []))
    resource_targets.extend(list(matched_topic.get("resource_targets") or []))
    resource_targets.extend(list((topic_source or {}).get("resource_targets") or []))
    if not resource_targets and topic_related:
        for related_hint in topic_related:
            related_topic = _find_topic_by_hint(topic_catalog, related_hint)
            if not related_topic:
                continue
            resource_targets.extend(list(related_topic.get("resource_targets") or []))

    resources = _build_structured_resource_items(resource_targets, topic_index)
    if not resources and topic_source:
        resources = _build_structured_resource_items(topic_source.get("resource_targets") or [], topic_index)

    base_card_point = "当前内容还没有稳定命中明确错误类型。"
    base_explanation = "".join(
        [
            "现有文本信息不足，或者关键词和知识库的对应关系不够强，所以系统还不能直接锁定一个答案。",
            ("当前可用的线索是「%s」，建议先从这个关键词继续拆解。" % selected_text) if selected_text else "建议先提炼题目关键词，再从相关知识点逐个排查。",
        ]
    )
    base_answer = "建议先提炼题目中的关键词，再从相关知识点逐个排查，找到最接近的知识点后再继续。"

    if selected_status == "matched":
        base_card_point = "你当前卡在「%s」这个知识点的理解或应用上。" % topic_title
        base_explanation = "".join(
            [
                "系统已经把当前内容稳定映射到这个知识点，说明题目里的关键词、上下文和知识库条目是对得上的。",
                ("下一步最值得先补的是前置知识：%s。" % "、".join(topic_prerequisites)) if topic_prerequisites else "",
                ("你也可以先回看相关知识点：%s。" % "、".join(topic_related)) if topic_related else "",
                "接下来可以先把核心规则、边界条件和典型例子捋清楚。",
            ]
        )
        base_answer = "先确认「%s」的核心规则，再回到题目检查条件、边界和输入输出。" % topic_title
    elif selected_status == "candidate":
        base_card_point = "当前内容更像是「%s」，但还没有完全确认。" % topic_title
        base_explanation = "".join(
            [
                "当前只能判定为候选知识点，说明局部关键词已经命中，但上下文还不足以让系统直接下结论。",
                ("建议先补齐相关前置知识：%s。" % "、".join(topic_prerequisites)) if topic_prerequisites else "",
                ("" if topic_prerequisites else "建议先结合题目上下文继续确认知识点，再决定下一步怎么讲。"),
            ]
        )
        base_answer = "先补齐相关概念，再结合题目上下文继续确认，不要直接跳到最终结论。"

    correction = _build_correction_strategy(error_type, topic_title, topic_prerequisites, topic_related) if has_question else {
        "mode": "",
        "card_point": "",
        "explanation": "",
        "answer": "",
        "next_step": "",
    }

    feedback_state = _register_answer_failure(topic_id, topic_title, question_text, selected_text)
    feedback_count = int(feedback_state.get("count") or 0)
    feedback_level = str(feedback_state.get("level") or "normal")
    feedback_hint = "连续失败次数：%d" % feedback_count if feedback_count else ""
    boundary_state = _classify_boundary_case(
        capture_dict,
        selected_status,
        selected_text,
        topic_title,
        topic_prerequisites,
        topic_related,
    )
    boundary_case = str(boundary_state.get("boundary_case") or "none")
    boundary_reason = str(boundary_state.get("boundary_reason") or "")
    priority_error_type = str(boundary_state.get("priority_error_type") or error_type or "unknown")
    has_boundary_correction = boundary_case in {"partial_correct", "multi_error", "fallback_unknown"}
    if boundary_case == "partial_correct":
        correction = {
            "mode": "partial_correct",
            "card_point": "你已经答对了一部分，但还差最后一个关键点。",
            "explanation": "先把已经正确的部分保留，再只补缺的那一小块，不要重新从头讲。",
            "answer": "先确认你已经做对的部分，再补上剩下的关键判断。",
            "next_step": "下一步：先把你已经确定对的那一步写出来，我只帮你补剩下的部分。",
        }
    elif boundary_case == "multi_error":
        correction = {
            "mode": "multi_error_priority",
            "card_point": "你同时暴露了多个问题，我们先按优先级处理最关键的一个。",
            "explanation": "先处理更底层、更容易阻断理解的错误，再回头看次要问题。",
            "answer": "先修正最优先的那类错误，再继续处理其他问题。",
            "next_step": "下一步：先只处理最优先的那个错误，处理完再继续。",
        }
    elif boundary_case == "fallback_unknown":
        correction = {
            "mode": "fallback_unknown",
            "card_point": "当前还不能稳定判断你具体卡在哪一类问题上。",
            "explanation": "先回到最通用的讲法：重新确认题目、关键词和你当前的理解。",
            "answer": "先把题目原文和你当前的理解发出来，再继续判断。",
            "next_step": "下一步：把题目原文和你当前的理解一起发我。",
        }
    if not has_boundary_correction and feedback_level == "minimal":
        correction = {
            "mode": "minimal_guidance",
            "card_point": "你已经连续卡住多次了，我们先只保留最小一步。",
            "explanation": "现在先不要一次看太多信息，先把一个最小动作做对，再继续往下走。",
            "answer": "下一步只做一件事：先回答当前最关键的一个判断点。",
            "next_step": "下一步：先只回答当前最关键的一个判断点，答完再继续。",
        }
    elif not has_boundary_correction and feedback_level == "reduced":
        correction = {
            "mode": "reduced_guidance",
            "card_point": "你已经连续卡住几次了，我们把讲解压缩到更小颗粒。",
            "explanation": "先抓最关键的概念或步骤，不展开太多旁支信息，避免继续消耗注意力。",
            "answer": "先确认当前最关键的一步，再继续下一步。",
            "next_step": "下一步：先完成当前最关键的一步，再把结果发我。",
        }

    if not has_question:
        card_point = base_card_point
        explanation = base_explanation
        answer = base_answer
    elif has_boundary_correction:
        card_point = correction["card_point"]
        explanation = correction["explanation"] + base_explanation
        answer = correction["answer"]
    elif selected_status == "matched":
        card_point = correction["card_point"] if error_type != "topic_confusion" else base_card_point
        explanation = correction["explanation"] + base_explanation
        answer = correction["answer"] if error_type != "topic_confusion" else base_answer
    elif selected_status == "candidate":
        card_point = correction["card_point"] if error_type != "topic_confusion" else base_card_point
        explanation = correction["explanation"] + base_explanation
        answer = correction["answer"] if error_type != "topic_confusion" else base_answer
    else:
        card_point = correction["card_point"] if error_type != "topic_confusion" else base_card_point
        explanation = correction["explanation"] + base_explanation
        answer = correction["answer"] if error_type != "topic_confusion" else base_answer

    if not resources:
        fallback_targets = []
        if topic_source:
            fallback_targets.extend(list(topic_source.get("resource_targets") or []))
        fallback_targets.extend(list(matched_topic.get("resource_targets") or []))
        resources = _build_structured_resource_items(fallback_targets, topic_index)

    base_contract = {
        "version": "1.0",
        "output_order": ["card_point", "explanation", "answer", "resources"],
        "status": selected_status,
        "topic_id": topic_id or None,
        "topic_title": topic_title,
        "error_type": error_type,
        "boundary_case": boundary_case,
        "boundary_reason": boundary_reason,
        "priority_error_type": priority_error_type,
        "correction_mode": correction["mode"],
        "next_step": correction["next_step"],
        "feedback_count": feedback_count,
        "feedback_level": feedback_level,
        "feedback_hint": feedback_hint,
        "card_point": card_point,
        "explanation": explanation,
        "answer": answer,
        "resources": resources,
    }

    client = SparkClient.from_env()
    if client is None:
        return base_contract

    spark_context = {
        "capture_id": capture_dict.get("capture_id"),
        "title": capture_dict.get("title"),
        "url": capture_dict.get("url"),
        "summary": capture_dict.get("summary"),
        "screen_text": capture_dict.get("screen_text"),
        "page_type": capture_dict.get("page_type"),
        "window_type": capture_dict.get("window_type"),
        "selected_status": selected_status,
        "selected_text": selected_text,
        "question_text": question_text,
        "error_type": error_type,
        "correction_mode": correction["mode"],
        "next_step": correction["next_step"],
        "feedback_count": feedback_count,
        "feedback_level": feedback_level,
        "feedback_hint": feedback_hint,
        "boundary_case": boundary_case,
        "boundary_reason": boundary_reason,
        "priority_error_type": priority_error_type,
        "selected_item": selected_item,
        "topic_id": topic_id or None,
        "topic_title": topic_title,
    }

    try:
        spark_contract = client.generate_answer_contract(
            context=spark_context,
            topic_catalog=topic_catalog,
            draft_contract=base_contract,
        )
    except Exception:
        spark_contract = {}

    final_contract = base_contract
    if isinstance(spark_contract, dict) and spark_contract:
        final_contract = _merge_answer_contract_payloads(base_contract, spark_contract, topic_index)

    _record_answer_feedback(
        capture_dict,
        selected_status,
        selected_text,
        topic_id,
        topic_title,
        error_type,
        boundary_case,
        priority_error_type,
        str(final_contract.get("correction_mode") or correction["mode"]),
        feedback_state,
        correction,
        final_contract,
    )

    return final_contract


def _build_page_type(title, screen_text, dom_blocks, iframe_refs):
    title_text = (title or "").lower()
    screen = (screen_text or "").lower()
    text_blob = "%s\n%s" % (title_text, screen)
    dom_blocks = dom_blocks or []
    iframe_refs = iframe_refs or []

    score = {
        "search": 0,
        "list": 0,
        "article": 0,
        "detail": 0,
        "form": 0,
        "home": 0,
    }

    if "鎼滅储" in title or "鎼滅储" in screen_text:
        score["search"] += 3
    if any(keyword in text_blob for keyword in ["鎼滅储", "search", "query", "input", "submit"]):
        score["search"] += 1

    if len([block for block in dom_blocks if getattr(block, "type", "") in ("list_item", "interactive")]) >= 8:
        score["list"] += 3
    if any(keyword in text_blob for keyword in ["推荐", "热搜", "列表", "更多", "上一页", "下一页"]):
        score["list"] += 1

    if any(keyword in text_blob for keyword in ["正文", "来源", "作者", "发布时间", "阅读", "评论"]):
        score["article"] += 2
    if len([block for block in dom_blocks if getattr(block, "type", "") == "heading"]) >= 2:
        score["article"] += 1

    if any(keyword in text_blob for keyword in ["璇︽儏", "浠嬬粛", "瑙勬牸", "鍙傛暟", "浠锋牸", "璐拱", "绔嬪嵆"]):
        score["detail"] += 2

    if any(keyword in text_blob for keyword in ["登录", "注册", "提交", "验证码", "邮箱", "手机号", "密码"]):
        score["form"] += 2
    if len([block for block in dom_blocks if getattr(block, "type", "") == "interactive"]) >= 4:
        score["form"] += 1

    if any(keyword in title_text for keyword in ["百度", "首页", "portal", "home"]) or len(dom_blocks) >= 20:
        score["home"] += 2
    if len(iframe_refs) >= 2:
        score["home"] += 1

    best_type = "unknown"
    best_score = 0
    for page_type, value in score.items():
        if value > best_score:
            best_type = page_type
            best_score = value
    return best_type if best_score > 0 else "unknown"


def _normalize_classification_text(text):
    return " ".join(str(text or "").split())


def _looks_like_error_text(text):
    normalized = _normalize_classification_text(text).lower()
    if not normalized:
        return False
    error_keywords = [
        "error",
        "exception",
        "traceback",
        "stack trace",
        "failed",
        "failure",
        "cannot",
        "unable",
        "not found",
        "undefined",
        "timeout",
        "permission denied",
        "refused",
        "panic",
        "fatal",
        "鎶ラ敊",
        "閿欒",
        "寮傚父",
        "澶辫触",
    ]
    if any(keyword in normalized for keyword in error_keywords):
        return True
    if "traceback (most recent call last)" in normalized:
        return True
    if normalized.count("error") >= 1 and len(normalized) <= 800:
        return True
    return False


def _looks_like_code_text(text):
    normalized = _normalize_classification_text(text)
    if not normalized:
        return False
    lower = normalized.lower()
    code_keywords = [
        "def ",
        "class ",
        "import ",
        "from ",
        "function ",
        "const ",
        "let ",
        "var ",
        "return ",
        "if ",
        "for ",
        "while ",
        "try:",
        "except ",
        "console.",
        "print(",
        "SELECT ",
        "INSERT ",
        "UPDATE ",
        "DELETE ",
        "CREATE ",
        "public ",
        "private ",
        "static ",
        "package ",
        "namespace ",
        "#include",
    ]
    if any(keyword in lower for keyword in code_keywords):
        return True
    if normalized.count("{") + normalized.count("}") + normalized.count(";") + normalized.count("=>") >= 4:
        return True
    if normalized.count("(") + normalized.count(")") >= 8:
        return True
    line_count = len([line for line in str(text).splitlines() if line.strip()])
    if line_count >= 3 and normalized.count(" ") >= 6:
        return True
    return False


def _looks_like_image_viewer_type(title, url, screen_text, dom_blocks, iframe_refs):
    title_text = _normalize_classification_text(title).lower()
    url_text = _normalize_classification_text(url).lower()
    screen = _normalize_classification_text(screen_text).lower()
    blob = "%s\n%s\n%s" % (title_text, url_text, screen)
    dom_blocks = dom_blocks or []
    iframe_refs = iframe_refs or []

    if any(keyword in url_text for keyword in ["gallery", "photos", "images", "viewer", "photo"]):
        return True
    if any(
        keyword in blob
        for keyword in [
            "image viewer",
            "photo viewer",
            "gallery",
            "photos",
            "images",
            "鐩稿唽",
            "鐪嬪浘",
            "鍥剧墖",
            "鐓х墖",
            "棰勮",
        ]
    ):
        return True
    if len(dom_blocks) <= 12 and any(keyword in title_text for keyword in ["viewer", "gallery", "photos", "images", "鐩稿唽", "鐪嬪浘"]):
        return True
    if len(iframe_refs) == 0 and len(dom_blocks) <= 8 and "鍥剧墖" in screen:
        return True
    return False


def _refine_block_type(base_type, text, tag_name=None, source="dom"):
    base = (base_type or "").lower()
    text = text or ""
    tag = (tag_name or "").lower()
    if base in [
        "image",
        "table",
        "interactive",
        "list_item",
        "heading",
        "iframe_same_origin",
        "iframe_cross_origin",
    ]:
        return base
    if _looks_like_error_text(text):
        return "ocr_error" if source == "ocr" else "error"
    if tag in ["pre", "code", "samp", "kbd"] or _looks_like_code_text(text):
        return "ocr_code" if source == "ocr" else "code"
    if _looks_like_formula_text(text):
        return "ocr_formula" if source == "ocr" else "formula"
    if source == "ocr":
        return "ocr_text"
    if base in ["section", "text", "unknown"]:
        return "text" if text else base
    return base


def _build_window_type(title, url, screen_text, dom_blocks, iframe_refs):
    title_text = _normalize_classification_text(title).lower()
    url_text = _normalize_classification_text(url).lower()
    screen = _normalize_classification_text(screen_text).lower()
    blob = "%s\n%s\n%s" % (title_text, url_text, screen)
    dom_blocks = dom_blocks or []
    iframe_refs = iframe_refs or []

    if any(keyword in url_text for keyword in [".pdf", "pdfjs", "pdf-viewer", "viewer.html"]) or "pdf" in title_text:
        return "pdf"
    if any(
        keyword in blob
        for keyword in [
            "visual studio code",
            "vscode",
            "monaco editor",
            "codesandbox",
            "stackblitz",
            "replit",
            "github.dev",
            "gitpod",
            "code editor",
            "代码编辑器",
            "编辑器",
        ]
    ):
        return "code_editor"
    if any(keyword in blob for keyword in ["powershell", "terminal", "cmd", "bash", "shell", "console", "zsh", "终端", "命令行"]):
        return "terminal"
    if any(keyword in blob for keyword in ["word", "document", "docs", "鏂囨。", "琛ㄦ牸", "sheet", "spreadsheet", "excel", "婕旂ず", "slides", "ppt", "office", "notion", "璇泙", "椋炰功鏂囨。", "鐭冲ⅷ", "kdocs"]):
        return "document"
    if any(keyword in title_text for keyword in ["鐧惧害", "棣栭〉", "new tab", "鏂版爣绛鹃〉"]) or len(dom_blocks) >= 20 or len(iframe_refs) >= 2:
        return "browser"
    return "browser"


def _build_blocks(title, screen_text):
    blocks = []
    if title:
        blocks.append(
            Block(
                id="block-title",
                type="title",
                text=title,
                bbox=[0, 0, 0, 0],
                confidence=1.0,
            )
        )

    text = (screen_text or "").strip()
    if text:
        blocks.append(
            Block(
                id="block-text",
                type="paragraph",
                text=text[:4000],
                bbox=[0, 0, 0, 0],
                confidence=0.9,
            )
        )

    return blocks


def _dom_type_from_tag(tag_name, text):
    tag = (tag_name or "").lower()
    if tag in ["h1", "h2", "h3", "h4", "h5", "h6"]:
        return "heading"
    if tag == "img":
        return "image"
    if tag in ["button", "a", "input", "select", "textarea"]:
        return "interactive"
    if tag in ["li", "dd", "dt"]:
        return "list_item"
    if tag in ["article", "section", "main", "nav", "aside"]:
        return "section"
    if tag in ["table", "thead", "tbody", "tr", "td", "th"]:
        return "table"
    if tag in ["p", "div", "span", "label"] and text:
        return "text"
    return tag or "unknown"


def _dom_area(bbox):
    if not isinstance(bbox, list) or len(bbox) != 4:
        return 0
    try:
        return max(0, int(bbox[2])) * max(0, int(bbox[3]))
    except Exception:
        return 0


def _dom_key(item):
    text = (item.get("text") or "").strip()
    bbox = item.get("bbox") or [0, 0, 0, 0]
    try:
        x, y, w, h = [int(v) for v in bbox[:4]]
    except Exception:
        x, y, w, h = 0, 0, 0, 0
    bucket_x = int(x / 16) if w else x
    bucket_y = int(y / 16) if h else y
    return "%s|%s|%s|%s" % (item.get("tag_name") or "", text, bucket_x, bucket_y)


def _build_dom_blocks(dom_blocks):
    blocks = []
    seen = {}
    ordered_items = sorted(
        [item for item in (dom_blocks or []) if isinstance(item, dict)],
        key=lambda item: (
            int(item.get("order") or 0),
            int(item.get("depth") or 0),
            _dom_area(item.get("bbox") or [0, 0, 0, 0]),
        ),
    )
    for index, item in enumerate(ordered_items):
        if not isinstance(item, dict):
            continue
        text = (item.get("text") or "").strip()
        bbox = item.get("bbox") or [0, 0, 0, 0]
        if not text and item.get("tag_name") != "img":
            continue
        if not isinstance(bbox, list) or len(bbox) != 4:
            bbox = [0, 0, 0, 0]
        key = _dom_key(item)
        base_type = _dom_type_from_tag(item.get("tag_name"), text)
        candidate = {
            "id": "dom-%s" % index,
            "type": _refine_block_type(base_type, text, item.get("tag_name"), "dom"),
            "text": text[:4000],
            "bbox": [int(bbox[0]), int(bbox[1]), int(bbox[2]), int(bbox[3])],
            "confidence": 0.72 if text else 0.62,
        }
        previous = seen.get(key)
        if previous is None:
            seen[key] = candidate
            continue
        previous_area = _dom_area(previous["bbox"])
        candidate_area = _dom_area(candidate["bbox"])
        if candidate_area < previous_area:
            seen[key] = candidate
    blocks.extend(
        Block(
            id=item["id"],
            type=item["type"],
            text=item["text"],
            bbox=item["bbox"],
            confidence=item["confidence"],
        )
        for item in seen.values()
    )
    blocks.sort(key=lambda block: (block.bbox[1] if isinstance(block.bbox, list) and len(block.bbox) == 4 else 0, block.bbox[0] if isinstance(block.bbox, list) and len(block.bbox) == 4 else 0))
    return blocks


def _build_iframe_blocks(iframe_refs):
    blocks = []
    for index, item in enumerate([ref for ref in (iframe_refs or []) if isinstance(ref, dict)]):
        bbox = item.get("bbox") or [0, 0, 0, 0]
        if not isinstance(bbox, list) or len(bbox) != 4:
            bbox = [0, 0, 0, 0]
        try:
            bbox = [int(bbox[0]), int(bbox[1]), int(bbox[2]), int(bbox[3])]
        except Exception:
            bbox = [0, 0, 0, 0]
        source_type = "iframe_same_origin" if item.get("same_origin") else "iframe_cross_origin"
        text = item.get("title") or item.get("name") or item.get("src") or item.get("url") or ""
        if not text:
            text = "iframe"
        blocks.append(
            Block(
                id="iframe-%s" % index,
                type=_refine_block_type(source_type, text, "iframe", "dom"),
                text=str(text)[:4000],
                bbox=bbox,
                confidence=1.0 if item.get("same_origin") else 0.6,
            )
        )
    blocks.sort(key=lambda block: (block.bbox[1] if isinstance(block.bbox, list) and len(block.bbox) == 4 else 0, block.bbox[0] if isinstance(block.bbox, list) and len(block.bbox) == 4 else 0))
    return blocks


def _shift_bbox(bbox, offset_x=0, offset_y=0):
    if not isinstance(bbox, list) or len(bbox) != 4:
        return [0, 0, 0, 0]
    try:
        x, y, w, h = [int(v) for v in bbox[:4]]
    except Exception:
        return [0, 0, 0, 0]
    return [max(0, x + int(offset_x)), max(0, y + int(offset_y)), max(0, w), max(0, h)]


def _build_ocr_blocks(screenshot_base64, clip_bbox=None, prefix="ocr"):
    raw_blocks, ocr_error = _extract_ocr_blocks(screenshot_base64, clip_bbox=clip_bbox)
    blocks = []
    for index, item in enumerate(raw_blocks):
        if not isinstance(item, dict):
            continue
        bbox = item.get("bbox") or [0, 0, 0, 0]
        if not isinstance(bbox, list) or len(bbox) != 4:
            bbox = [0, 0, 0, 0]
        blocks.append(
            Block(
                id="%s-%s" % (prefix, index),
                type=_refine_block_type("ocr_text", item.get("text"), item.get("tag_name"), "ocr"),
                text=str(item.get("text") or "")[:4000],
                bbox=[int(bbox[0]), int(bbox[1]), int(bbox[2]), int(bbox[3])],
                confidence=float(item.get("confidence") or 0),
            )
        )
    return blocks, ocr_error


def _build_cross_origin_iframe_ocr_blocks(snapshot):
    screenshot_base64 = snapshot.get("screenshot_base64")
    if not screenshot_base64:
        return [], None
    iframe_refs = [ref for ref in (snapshot.get("iframe_refs") or []) if isinstance(ref, dict)]
    blocks = []
    errors = []
    for index, ref in enumerate(iframe_refs):
        if ref.get("same_origin"):
            continue
        bbox = ref.get("bbox") or [0, 0, 0, 0]
        if not isinstance(bbox, list) or len(bbox) != 4:
            continue
        try:
            bbox = [int(bbox[0]), int(bbox[1]), int(bbox[2]), int(bbox[3])]
        except Exception:
            continue
        if bbox[2] <= 0 or bbox[3] <= 0:
            continue
        raw_blocks, ocr_error = _extract_ocr_blocks(screenshot_base64, clip_bbox=bbox)
        if ocr_error:
            errors.append(ocr_error)
            continue
        for ocr_index, item in enumerate(raw_blocks):
            if not isinstance(item, dict):
                continue
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            inner_bbox = item.get("bbox") or [0, 0, 0, 0]
            if not isinstance(inner_bbox, list) or len(inner_bbox) != 4:
                inner_bbox = [0, 0, 0, 0]
            blocks.append(
                Block(
                    id="iframe-ocr-%s-%s" % (index, ocr_index),
                    type=_refine_block_type("ocr_text", text, item.get("tag_name"), "ocr"),
                    text=text[:4000],
                    bbox=_shift_bbox(inner_bbox, bbox[0], bbox[1]),
                    confidence=float(item.get("confidence") or 0),
                )
            )
    return blocks, "; ".join(errors) if errors else None


def _normalize_text_for_match(text):
    return "".join(str(text or "").split()).lower()


def _bbox_iou(left_bbox, right_bbox):
    if not isinstance(left_bbox, list) or len(left_bbox) != 4:
        return 0.0
    if not isinstance(right_bbox, list) or len(right_bbox) != 4:
        return 0.0
    lx, ly, lw, lh = [max(0, int(v)) for v in left_bbox]
    rx, ry, rw, rh = [max(0, int(v)) for v in right_bbox]
    if not lw or not lh or not rw or not rh:
        return 0.0
    inter_left = max(lx, rx)
    inter_top = max(ly, ry)
    inter_right = min(lx + lw, rx + rw)
    inter_bottom = min(ly + lh, ry + rh)
    inter_w = max(0, inter_right - inter_left)
    inter_h = max(0, inter_bottom - inter_top)
    inter_area = inter_w * inter_h
    if inter_area <= 0:
        return 0.0
    union_area = (lw * lh) + (rw * rh) - inter_area
    if union_area <= 0:
        return 0.0
    return inter_area / float(union_area)


def _text_coverage_ratio(source_text, target_text):
    source = _normalize_text_for_match(source_text)
    target = _normalize_text_for_match(target_text)
    if not source or not target:
        return 0.0
    if source in target:
        return len(source) / float(len(target))
    if target in source:
        return len(target) / float(len(source))
    common_chars = sum(1 for char in source if char in target)
    return common_chars / float(max(len(source), len(target)))


def _ocr_is_covered_by_dom(ocr_block, dom_block):
    iou = _bbox_iou(ocr_block.bbox, dom_block.bbox)
    if iou >= 0.45:
        return True
    text_ratio = _text_coverage_ratio(ocr_block.text, dom_block.text)
    if text_ratio >= 0.88 and iou >= 0.12:
        return True
    if text_ratio >= 0.96:
        return True
    return False


def _merge_dom_and_ocr_blocks(dom_blocks, ocr_blocks):
    merged_blocks = list(dom_blocks or [])
    for index, ocr_block in enumerate(ocr_blocks or []):
        if not isinstance(ocr_block, Block):
            continue
        covered = False
        for dom_block in dom_blocks or []:
            if _ocr_is_covered_by_dom(ocr_block, dom_block):
                covered = True
                break
        if covered:
            continue
        merged_blocks.append(
            Block(
                id=ocr_block.id or "ocr-merged-%s" % index,
                type="ocr_text",
                text=ocr_block.text,
                bbox=list(ocr_block.bbox),
                confidence=ocr_block.confidence,
            )
        )
    merged_blocks.sort(
        key=lambda block: (
            block.bbox[1] if isinstance(block.bbox, list) and len(block.bbox) == 4 else 0,
            block.bbox[0] if isinstance(block.bbox, list) and len(block.bbox) == 4 else 0,
        )
    )
    return merged_blocks


def build_capture_from_snapshot(snapshot):
    now = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    title = snapshot.get("title") or ""
    url = snapshot.get("url") or ""
    screen_text = snapshot.get("screen_text") or ""
    dom_blocks = _build_dom_blocks(snapshot.get("dom_blocks") or [])
    iframe_blocks = _build_iframe_blocks(snapshot.get("iframe_refs") or [])
    ocr_blocks, ocr_error = _build_ocr_blocks(snapshot.get("screenshot_base64"))
    iframe_ocr_blocks, iframe_ocr_error = _build_cross_origin_iframe_ocr_blocks(snapshot)
    dom_plus_iframe = list(dom_blocks or []) + list(iframe_blocks or [])
    blocks = _merge_dom_and_ocr_blocks(dom_plus_iframe, list(ocr_blocks or []) + list(iframe_ocr_blocks or []))
    page_type = _build_page_type(title, screen_text, dom_blocks, snapshot.get("iframe_refs") or [])
    window_type = _build_window_type(title, url, screen_text, dom_blocks, snapshot.get("iframe_refs") or [])
    if _looks_like_image_viewer_type(title, url, screen_text, dom_blocks, snapshot.get("iframe_refs") or []):
        window_type = "image_viewer"
    if not blocks:
        blocks = _build_blocks(title, screen_text)
    return CaptureResult(
        source_type="browser",
        url=url,
        title=title,
        timestamp=now,
        window_type=window_type,
        viewport=snapshot.get("viewport") or {"width": 0, "height": 0, "scroll_x": 0, "scroll_y": 0},
        screen_text=screen_text,
        summary=_build_summary(title, screen_text),
        page_type=page_type,
        capture_mode=snapshot.get("capture_mode") or "dom_first",
        ocr_error="; ".join([err for err in [ocr_error, iframe_ocr_error] if err]) or None,
        dom_html=snapshot.get("dom_html"),
        dom_blocks=dom_blocks,
        iframe_refs=snapshot.get("iframe_refs") or [],
        ocr_blocks=ocr_blocks,
        blocks=blocks,
        iframe_count=snapshot.get("iframe_count") or 0,
        source_app="chrome",
        screenshot_base64=None,
        frame_tree=snapshot.get("frame_tree"),
    )


def _load_micro_practice_state():
    if not MICRO_PRACTICE_STATE_PATH.exists():
        return {}
    try:
        data = json.loads(MICRO_PRACTICE_STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _save_micro_practice_state(state):
    try:
        MICRO_PRACTICE_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        MICRO_PRACTICE_STATE_PATH.write_text(
            json.dumps(state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        return


def _append_micro_practice_record(record):
    try:
        MICRO_PRACTICE_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with MICRO_PRACTICE_LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True))
            handle.write("\n")
    except Exception:
        return


def _get_learning_path_user_id():
    try:
        with LEARNING_PATH_USER_LOCK:
            if LEARNING_PATH_USER_PATH.exists():
                data = json.loads(LEARNING_PATH_USER_PATH.read_text(encoding="utf-8"))
                user_id = str((data or {}).get("user_id") or "").strip()
                if user_id:
                    return user_id
            user_id = "user_%s" % hashlib.sha1(str(Path.home()).encode("utf-8")).hexdigest()[:12]
            LEARNING_PATH_USER_PATH.parent.mkdir(parents=True, exist_ok=True)
            LEARNING_PATH_USER_PATH.write_text(
                json.dumps({"user_id": user_id}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            return user_id
    except Exception:
        return "user_local"


def _normalize_learning_path_event(event):
    if not isinstance(event, dict):
        return None
    event_type = str(event.get("event_type") or "").strip()
    session_id = str(event.get("session_id") or "").strip()
    if not event_type or not session_id:
        return None
    timestamp = str(event.get("timestamp") or "").strip()
    if not timestamp:
        timestamp = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    knowledge_point = event.get("knowledge_point")
    if not isinstance(knowledge_point, dict):
        knowledge_point = {}
    practice_result = event.get("practice_result")
    if not isinstance(practice_result, dict):
        practice_result = {}
    event_id_seed = "|".join([
        session_id,
        event_type,
        timestamp,
        str(event.get("title") or ""),
        str(event.get("url") or ""),
    ])
    event_id = str(event.get("event_id") or "").strip() or "lp_%s" % hashlib.sha1(event_id_seed.encode("utf-8")).hexdigest()[:16]
    return {
        "event_id": event_id,
        "event_type": event_type,
        "session_id": session_id,
        "timestamp": timestamp,
        "title": str(event.get("title") or "").strip() or None,
        "url": str(event.get("url") or "").strip() or None,
        "page_type": str(event.get("page_type") or "").strip() or None,
        "knowledge_point": {
            "id": str(knowledge_point.get("id") or "").strip() or None,
            "title": str(knowledge_point.get("title") or "").strip() or None,
        } if knowledge_point else None,
        "practice_result": {
            "status": str(practice_result.get("status") or "").strip() or None,
            "score": practice_result.get("score"),
            "answer": practice_result.get("answer"),
        } if practice_result else None,
        "from_page": str(event.get("from_page") or "").strip() or None,
        "to_page": str(event.get("to_page") or "").strip() or None,
        "stay_seconds": event.get("stay_seconds"),
        "note": str(event.get("note") or "").strip() or None,
    }


def _load_learning_path_state():
    if not LEARNING_PATH_STATE_PATH.exists():
        return {}
    try:
        data = json.loads(LEARNING_PATH_STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _save_learning_path_state(state):
    try:
        LEARNING_PATH_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        LEARNING_PATH_STATE_PATH.write_text(
            json.dumps(state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        return


def _append_learning_path_record(record):
    try:
        LEARNING_PATH_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LEARNING_PATH_LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True))
            handle.write("\n")
    except Exception:
        return


def _record_learning_path_event(event):
    normalized = _normalize_learning_path_event(event)
    if not normalized:
        return {"ok": False, "error": "invalid_event"}

    normalized["user_id"] = _get_learning_path_user_id()
    normalized["day"] = normalized["timestamp"][:10]
    with LEARNING_PATH_STATE_LOCK:
        state = _load_learning_path_state()
        sessions = state.get("sessions")
        if not isinstance(sessions, dict):
            sessions = {}
        session = sessions.get(normalized["session_id"])
        if not isinstance(session, dict):
            session = {
                "session_id": normalized["session_id"],
                "user_id": normalized["user_id"],
                "day": normalized["day"],
                "events": [],
                "started_at": normalized["timestamp"],
                "ended_at": None,
                "title": normalized.get("title"),
                "url": normalized.get("url"),
            }
        if normalized.get("title"):
            session["title"] = normalized["title"]
        if normalized.get("url"):
            session["url"] = normalized["url"]
        session["user_id"] = normalized["user_id"]
        session["day"] = normalized["day"]
        if normalized["event_type"] == "session_end":
            session["ended_at"] = normalized["timestamp"]
        events = session.get("events")
        if not isinstance(events, list):
            events = []
        events.append(normalized)
        session["events"] = events
        sessions[normalized["session_id"]] = session
        state["sessions"] = sessions
        _save_learning_path_state(state)

    _append_learning_path_record(normalized)
    return {"ok": True, "event": normalized}


def _group_learning_path_sessions_by_day(sessions):
    grouped = {}
    for session in sessions or []:
        if not isinstance(session, dict):
            continue
        day = str(session.get("day") or str(session.get("started_at") or "")[:10] or "").strip()
        if not day:
            continue
        grouped.setdefault(day, []).append(session)
    for day in grouped:
        grouped[day].sort(key=lambda item: str(item.get("started_at") or ""), reverse=True)
    return dict(sorted(grouped.items(), key=lambda item: item[0], reverse=True))


def _list_learning_path_sessions(user_id=None):
    state = _load_learning_path_state()
    sessions = []
    for session in (state.get("sessions") or {}).values():
        if not isinstance(session, dict):
            continue
        if user_id and str(session.get("user_id") or "") != str(user_id):
            continue
        sessions.append(session)
    sessions.sort(key=lambda item: str(item.get("started_at") or ""), reverse=True)
    return sessions


def _get_learning_path_session(session_id, user_id=None):
    state = _load_learning_path_state()
    session = (state.get("sessions") or {}).get(str(session_id or "").strip())
    if not isinstance(session, dict):
        return None
    if user_id and str(session.get("user_id") or "") != str(user_id):
        return None
    return session


def build_learning_path_overview(user_id=None):
    current_user_id = str(user_id or _get_learning_path_user_id()).strip()
    sessions = _list_learning_path_sessions(user_id=current_user_id)
    grouped = _group_learning_path_sessions_by_day(sessions)
    return {
        "ok": True,
        "user_id": current_user_id,
        "days": [
            {
                "day": day,
                "sessions": [
                    {
                        "session_id": session.get("session_id"),
                        "title": session.get("title"),
                        "url": session.get("url"),
                        "started_at": session.get("started_at"),
                        "ended_at": session.get("ended_at"),
                        "event_count": len(session.get("events") or []),
                    }
                    for session in day_sessions
                ],
            }
            for day, day_sessions in grouped.items()
        ],
    }


def build_learning_path_timeline(session_id, user_id=None):
    current_user_id = str(user_id or _get_learning_path_user_id()).strip()
    session = _get_learning_path_session(session_id, user_id=current_user_id)
    if not session:
        return {"ok": False, "error": "not_found"}
    events = list(session.get("events") or [])
    events.sort(key=lambda item: str(item.get("timestamp") or ""))
    return {
        "ok": True,
        "user_id": current_user_id,
        "session": {
            "session_id": session.get("session_id"),
            "title": session.get("title"),
            "url": session.get("url"),
            "started_at": session.get("started_at"),
            "ended_at": session.get("ended_at"),
            "events": events,
        },
    }


def build_learning_path_event_payload(event):
    normalized = _normalize_learning_path_event(event)
    if not normalized:
        return {"ok": False, "error": "invalid_event"}
    result = _record_learning_path_event(normalized)
    if not result.get("ok"):
        return result
    return {
        "ok": True,
        "user_id": result["event"].get("user_id"),
        "event": result["event"],
    }


def apply_mapping_edits(items, mapping_edits, topic_catalog=None):
    catalog = topic_catalog if isinstance(topic_catalog, list) else _build_topic_catalog()
    _apply_mapping_edits(items, mapping_edits, catalog)
    return items


def record_learning_path_event(event):
    return build_learning_path_event_payload(event)


def _normalize_micro_practice_topic(topic):
    if not isinstance(topic, dict):
        return {}
    resource_targets = []
    for target in topic.get("resource_targets") or []:
        if isinstance(target, dict):
            resource_targets.append(
                {
                    "type": str(target.get("type") or "resource").strip() or "resource",
                    "target": str(target.get("target") or "").strip(),
                }
            )
    template_refs = _unique_nonempty_terms(topic.get("template_refs") or [])
    return {
        "id": str(topic.get("id") or "").strip(),
        "title": str(topic.get("title") or "").strip(),
        "prerequisites": list(topic.get("prerequisites") or []),
        "related_topics": list(topic.get("related_topics") or []),
        "resource_targets": resource_targets,
        "template_refs": template_refs,
    }


def _load_micro_practice_templates_raw():
    if not MICRO_PRACTICE_TEMPLATES_PATH.exists():
        return []
    try:
        with MICRO_PRACTICE_TEMPLATES_PATH.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception:
        return []
    return data if isinstance(data, list) else []


def _normalize_micro_practice_template(template):
    if not isinstance(template, dict):
        return {}
    options_template = []
    for option in template.get("options_template") or []:
        if not isinstance(option, dict):
            continue
        options_template.append(
            {
                "key": str(option.get("key") or "").strip(),
                "text": str(option.get("text") or "").strip(),
            }
        )
    answer_keywords = _unique_nonempty_terms(template.get("answer_keywords") or [])
    tags = _unique_nonempty_terms(template.get("tags") or [])
    return {
        "id": str(template.get("id") or "").strip(),
        "type": str(template.get("type") or "").strip(),
        "title": str(template.get("title") or "").strip(),
        "difficulty": int(template.get("difficulty") or 1),
        "priority": int(template.get("priority") or 0),
        "stem_template": str(template.get("stem_template") or "").strip(),
        "options_template": options_template,
        "answer_mode": str(template.get("answer_mode") or "").strip(),
        "answer_value": str(template.get("answer_value") or "").strip(),
        "answer_template": str(template.get("answer_template") or "").strip(),
        "answer_keywords": answer_keywords,
        "analysis_template": str(template.get("analysis_template") or "").strip(),
        "tags": tags,
    }


def _build_micro_practice_templates():
    raw_templates = _load_micro_practice_templates_raw() or DEFAULT_MICRO_PRACTICE_TEMPLATES
    templates = []
    for template in raw_templates:
        normalized = _normalize_micro_practice_template(template)
        if normalized:
            templates.append(normalized)
    templates.sort(key=lambda item: (-int(item.get("priority") or 0), str(item.get("id") or "")))
    return templates


def _build_micro_practice_template_index():
    return {
        _normalize_match_text(template.get("id")): _normalize_micro_practice_template(template)
        for template in _build_micro_practice_templates()
        if isinstance(template, dict)
    }


def _build_micro_practice_template_context(topic, template=None):
    topic = _normalize_micro_practice_topic(topic)
    prerequisites = [str(item).strip() for item in (topic.get("prerequisites") or []) if str(item or "").strip()]
    related_topics = [str(item).strip() for item in (topic.get("related_topics") or []) if str(item or "").strip()]
    context = {
        "topic_id": str(topic.get("id") or "topic_unknown").strip() or "topic_unknown",
        "topic_title": str(topic.get("title") or "当前知识点").strip() or "当前知识点",
        "prerequisites": "、".join(prerequisites),
        "related_topics": "、".join(related_topics),
        "prerequisite_1": prerequisites[0] if prerequisites else "前置知识",
        "prerequisite_2": prerequisites[1] if len(prerequisites) > 1 else "相关基础",
        "related_topic_1": related_topics[0] if related_topics else "相关知识点",
        "related_topic_2": related_topics[1] if len(related_topics) > 1 else "补充知识",
        "template_id": str(template.get("id") or "").strip() if isinstance(template, dict) else "",
        "template_title": str(template.get("title") or "").strip() if isinstance(template, dict) else "",
    }
    return context


def _render_micro_practice_value(value, context):
    if isinstance(value, str):
        def replace(match):
            key = str(match.group(1) or "").strip()
            replacement = context.get(key)
            if replacement is None:
                return ""
            if isinstance(replacement, list):
                return "、".join(str(item).strip() for item in replacement if str(item or "").strip())
            return str(replacement)

        return re.sub(r"\{\{([^{}]+)\}\}", replace, value)
    if isinstance(value, list):
        rendered = []
        for item in value:
            rendered_item = _render_micro_practice_value(item, context)
            if isinstance(rendered_item, str):
                rendered.append(rendered_item)
            else:
                rendered.append(rendered_item)
        return rendered
    if isinstance(value, dict):
        return {key: _render_micro_practice_value(item, context) for key, item in value.items()}
    return value


def _resolve_micro_practice_target_difficulty(mastery=None, last_result_level=None):
    try:
        mastery_value = float(mastery or 0.0)
    except (TypeError, ValueError):
        mastery_value = 0.0
    mastery_value = max(0.0, min(1.0, mastery_value))
    if mastery_value < 0.34:
        return 1
    if mastery_value < 0.67:
        target_difficulty = 2
    else:
        target_difficulty = 3
    result_level = str(last_result_level or "").strip().lower()
    if result_level == "retry":
        return max(1, target_difficulty - 2)
    if result_level == "partial":
        return max(1, target_difficulty - 1)
    return target_difficulty


def _select_micro_practice_template(topic, topic_index=0, mastery=None, last_result_level=None):
    topic = _normalize_micro_practice_topic(topic)
    template_index = _build_micro_practice_template_index()
    template_refs = list(topic.get("template_refs") or DEFAULT_MICRO_PRACTICE_TEMPLATE_REFS)
    candidate_templates = []
    for ref_index, ref in enumerate(template_refs):
        normalized_ref = _normalize_match_text(ref)
        template = template_index.get(normalized_ref)
        if template:
            candidate_templates.append((ref_index, template))
    if not candidate_templates:
        candidate_templates = [(index, template) for index, template in enumerate(template_index.values())]
    if not candidate_templates:
        return {}
    target_difficulty = _resolve_micro_practice_target_difficulty(mastery, last_result_level)
    ranked_templates = sorted(
        candidate_templates,
        key=lambda item: (
            abs(int(item[1].get("difficulty") or 1) - target_difficulty),
            -int(item[1].get("priority") or 0),
            item[0],
            str(item[1].get("id") or ""),
        ),
    )
    position = int(topic_index or 0) % len(ranked_templates)
    return ranked_templates[position][1]


def _unique_nonempty_terms(items):
    terms = []
    seen = set()
    for item in items or []:
        normalized = _normalize_match_text(item)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        terms.append(str(item).strip())
    return terms


def _build_micro_practice_answer_terms(topic, template=None):
    topic = _normalize_micro_practice_topic(topic)
    title = str(topic.get("title") or "").strip()
    prerequisites = [str(item).strip() for item in (topic.get("prerequisites") or []) if str(item or "").strip()]
    related_topics = [str(item).strip() for item in (topic.get("related_topics") or []) if str(item or "").strip()]
    template_terms = []
    if isinstance(template, dict):
        context = _build_micro_practice_template_context(topic, template)
        template_terms = []
        for item in template.get("answer_keywords") or []:
            rendered_item = _render_micro_practice_value(item, context)
            if str(rendered_item or "").strip():
                template_terms.append(str(rendered_item).strip())
    core_terms = [
        title,
        "核心规则",
        "前置知识",
        "边界条件",
        "判断条件",
    ]
    return _unique_nonempty_terms(core_terms + template_terms + prerequisites[:2] + related_topics[:2])


def _extract_choice_key(answer_text):
    normalized = str(answer_text or "").strip().upper()
    if not normalized:
        return ""
    if len(normalized) == 1 and normalized in {"A", "B", "C", "D"}:
        return normalized
    match = re.search(r"\b([A-D])\b", normalized)
    if match:
        return match.group(1)
    return ""


def _keyword_coverage(answer_text, keywords):
    normalized_answer = _normalize_match_text(answer_text)
    matched = []
    for keyword in keywords or []:
        normalized_keyword = _normalize_match_text(keyword)
        if not normalized_keyword:
            continue
        if normalized_keyword in normalized_answer:
            matched.append(keyword)
    return matched


def _build_micro_practice_topic_index():
    catalog = _build_topic_catalog()
    return {_normalize_match_text(topic.get("id")): _normalize_micro_practice_topic(topic) for topic in catalog if isinstance(topic, dict)}


def _find_micro_practice_topic(topic_id=None, topic_title=None):
    topic_index = _build_micro_practice_topic_index()
    normalized_topic_id = _normalize_match_text(topic_id)
    if normalized_topic_id and normalized_topic_id in topic_index:
        return topic_index[normalized_topic_id]
    normalized_title = _normalize_match_text(topic_title)
    if not normalized_title:
        return {}
    for topic in topic_index.values():
        if not isinstance(topic, dict):
            continue
        title_norm = _normalize_match_text(topic.get("title"))
        if title_norm and (normalized_title in title_norm or title_norm in normalized_title):
            return topic
    return {}


def _build_micro_practice_question(topic, topic_index=0, question_count=3, mastery=None, last_result_level=None):
    topic = _normalize_micro_practice_topic(topic)
    question_index = int(topic_index or 0) + 1
    question_total = max(1, int(question_count or MICRO_PRACTICE_DEFAULT_COUNT))
    template = _select_micro_practice_template(topic, question_index - 1, mastery=mastery, last_result_level=last_result_level)
    context = _build_micro_practice_template_context(topic, template)
    topic_title = context.get("topic_title") or "当前知识点"
    topic_id = context.get("topic_id") or "topic_unknown"
    prerequisites = list(topic.get("prerequisites") or [])
    related_topics = list(topic.get("related_topics") or [])
    mode = str(template.get("type") or "").strip() or "choice"
    answer_terms = _build_micro_practice_answer_terms(topic, template)
    stem = _render_micro_practice_value(template.get("stem_template") or "", context) or "请完成这道微型练习。"
    options = []
    for option in template.get("options_template") or []:
        if not isinstance(option, dict):
            continue
        rendered_option = _render_micro_practice_value(option, context)
        if isinstance(rendered_option, dict) and rendered_option.get("key") and rendered_option.get("text"):
            options.append(rendered_option)
    if mode == "choice":
        answer = str(template.get("answer_value") or "A").strip() or "A"
        if not options:
            options = [
                {"key": "A", "text": "先理解当前知识点的核心规则"},
                {"key": "B", "text": "直接跳到最后答案"},
                {"key": "C", "text": "忽略前置知识"},
                {"key": "D", "text": "随机选择一个选项"},
            ]
    elif mode == "fill":
        answer = _render_micro_practice_value(template.get("answer_template") or template.get("answer_value") or topic_title, context)
        if not isinstance(answer, str):
            answer = topic_title
    else:
        answer = _render_micro_practice_value(template.get("answer_template") or template.get("answer_value") or "", context)
        if not isinstance(answer, str) or not answer.strip():
            answer = "先理解「%s」的核心规则，并结合前置知识与边界条件来判断。" % topic_title
        if not options:
            options = []
    return {
        "id": "mp_%s_%s" % (topic_id, question_index),
        "type": mode,
        "stem": stem,
        "options": options,
        "answer": answer,
        "analysis": _render_micro_practice_value(template.get("analysis_template") or "先抓核心概念，再看前置知识和典型例子。", context),
        "knowledge_point_id": topic_id,
        "knowledge_point_title": topic_title,
        "difficulty": int(template.get("difficulty") or 1),
        "sequence": question_index,
        "total": question_total,
        "prerequisites": prerequisites,
        "related_topics": related_topics,
        "accepted_keywords": answer_terms,
        "reference_answer": answer,
        "template_id": template.get("id"),
        "template_title": template.get("title"),
        "answer_mode": template.get("answer_mode") or ("choice_key" if mode == "choice" else "text"),
    }


def build_micro_practice_payload(capture_source):
    if isinstance(capture_source, CaptureResult):
        capture_dict = capture_source.to_dict()
    else:
        capture_dict = dict(capture_source or {})

    topic = _find_micro_practice_topic(capture_dict.get("topic_id"), capture_dict.get("topic_title"))
    if not topic:
        topic = _find_micro_practice_topic(topic_title=capture_dict.get("title") or capture_dict.get("summary"))
    if not topic:
        topic = _normalize_micro_practice_topic((_build_topic_catalog() or [{}])[0] if _build_topic_catalog() else {})

    with MICRO_PRACTICE_STATE_LOCK:
        state = _load_micro_practice_state()

    recent_topic_id = str(state.get("last_topic_id") or "").strip()
    mastery = float(state.get("mastery") or 0.0)
    last_result_level = str(state.get("last_result_level") or "").strip()
    question_count = int(capture_dict.get("question_count") or state.get("default_question_count") or MICRO_PRACTICE_DEFAULT_COUNT)
    question_count = max(MICRO_PRACTICE_MIN_COUNT, min(MICRO_PRACTICE_MAX_COUNT, question_count))
    questions = [
        _build_micro_practice_question(topic, index, question_count, mastery=mastery, last_result_level=last_result_level)
        for index in range(question_count)
    ]
    session_id = "mp_%s" % hashlib.sha1(
        "|".join(
            [
                str(capture_dict.get("capture_id") or "capture"),
                str(topic.get("id") or "topic"),
                str(capture_dict.get("timestamp") or datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")),
            ]
        ).encode("utf-8")
    ).hexdigest()[:12]

    payload = {
        "ok": True,
        "version": "1.0",
        "session_id": session_id,
        "capture_id": str(capture_dict.get("capture_id") or "").strip() or None,
        "mode": "micro_practice",
        "knowledge_point": {
            "id": topic.get("id"),
            "title": topic.get("title"),
            "prerequisites": list(topic.get("prerequisites") or []),
            "related_topics": list(topic.get("related_topics") or []),
            "resource_targets": list(topic.get("resource_targets") or []),
            "template_refs": list(topic.get("template_refs") or DEFAULT_MICRO_PRACTICE_TEMPLATE_REFS),
        },
        "question_count": question_count,
        "questions": questions,
        "state": {
            "last_topic_id": recent_topic_id or topic.get("id"),
            "mastery": float(state.get("mastery") or 0.0),
        },
        "next_action": "answer_questions",
    }
    return payload


def _score_micro_practice_answer(question, submitted_answer):
    question_type = str(question.get("type") or "").strip()
    correct_answer = str(question.get("answer") or "").strip()
    answer_text = str(submitted_answer or "").strip()
    if not answer_text:
        return {"is_correct": False, "score": 0, "status": "wrong"}

    if question_type == "choice":
        answer_key = _extract_choice_key(answer_text)
        if answer_key:
            is_correct = answer_key == correct_answer.upper()
        else:
            options = [item for item in (question.get("options") or []) if isinstance(item, dict)]
            correct_option_text = ""
            for option in options:
                if str(option.get("key") or "").strip().upper() == correct_answer.upper():
                    correct_option_text = str(option.get("text") or "").strip()
                    break
            normalized_answer = _normalize_match_text(answer_text)
            normalized_correct = _normalize_match_text(correct_option_text or correct_answer)
            is_correct = bool(
                normalized_answer
                and normalized_correct
                and (normalized_answer == normalized_correct or normalized_correct in normalized_answer)
            )
        if is_correct:
            return {"is_correct": True, "score": 1, "status": "correct"}
        if _keyword_coverage(answer_text, [correct_answer]) or answer_text:
            return {"is_correct": False, "score": 0.25, "status": "partial"}
        return {"is_correct": False, "score": 0, "status": "wrong"}
    else:
        normalized_answer = _normalize_match_text(answer_text)
        normalized_correct = _normalize_match_text(correct_answer)
        answer_terms = list(question.get("accepted_keywords") or [])
        keyword_hits = _keyword_coverage(answer_text, answer_terms)
        is_correct = bool(
            normalized_answer
            and normalized_correct
            and (
                normalized_answer == normalized_correct
                or normalized_correct in normalized_answer
                or normalized_answer in normalized_correct
            )
        )
        if question_type == "fill":
            if is_correct:
                return {"is_correct": True, "score": 1, "status": "correct"}
            if normalized_answer and (keyword_hits or normalized_correct[:4] in normalized_answer):
                return {"is_correct": False, "score": 0.5, "status": "partial"}
            return {"is_correct": False, "score": 0, "status": "wrong"}

        if question_type == "short":
            if is_correct:
                return {"is_correct": True, "score": 1, "status": "correct"}
            if len(keyword_hits) >= 3:
                return {"is_correct": True, "score": 1, "status": "correct"}
            if len(keyword_hits) >= 1:
                return {"is_correct": False, "score": 0.5, "status": "partial"}
            return {"is_correct": False, "score": 0, "status": "wrong"}

        if is_correct:
            return {"is_correct": True, "score": 1, "status": "correct"}
        if answer_text:
            return {"is_correct": False, "score": 0.25, "status": "partial"}
        return {"is_correct": False, "score": 0, "status": "wrong"}


def submit_micro_practice_result(submission):
    payload = dict(submission or {})
    topic = _find_micro_practice_topic(payload.get("knowledge_point_id"), payload.get("knowledge_point_title"))
    if not topic:
        topic = _find_micro_practice_topic(topic_title=payload.get("topic_title") or payload.get("title"))
    questions = list(payload.get("questions") or [])
    answers = list(payload.get("answers") or [])
    results = []
    for index, question in enumerate(questions):
        if not isinstance(question, dict):
            continue
        answer_record = answers[index] if index < len(answers) and isinstance(answers[index], dict) else {}
        scored = _score_micro_practice_answer(question, answer_record.get("submitted_answer") or answer_record.get("answer"))
        results.append(
            {
                "question_id": question.get("id"),
                "type": question.get("type"),
                "submitted_answer": answer_record.get("submitted_answer") or answer_record.get("answer"),
                "correct_answer": question.get("answer"),
                "is_correct": scored["is_correct"],
                "score": scored["score"],
                "status": scored["status"],
            }
        )

    total_count = len(results) or 1
    correct_count = sum(1 for item in results if item.get("status") == "correct")
    partial_count = sum(1 for item in results if item.get("status") == "partial")
    total_score = sum(float(item.get("score") or 0) for item in results)
    accuracy = round(total_score / float(total_count), 2)
    if correct_count == total_count:
        result_level = "passed"
        next_action = "next_topic"
    elif correct_count + partial_count >= total_count:
        result_level = "partial"
        next_action = "review_prerequisites"
    else:
        result_level = "retry"
        next_action = "retry_same_topic"

    session_id = str(payload.get("session_id") or "").strip() or "mp_session"
    state = _load_micro_practice_state()
    state["last_session_id"] = session_id
    state["last_topic_id"] = topic.get("id")
    state["last_result_level"] = result_level
    state["last_accuracy"] = accuracy
    state["mastery"] = round(max(0.0, min(1.0, float(state.get("mastery") or 0.0) * 0.6 + accuracy * 0.4)), 2)
    state["updated_at"] = str(payload.get("timestamp") or datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"))
    _save_micro_practice_state(state)

    record = {
        "timestamp": state["updated_at"],
        "session_id": session_id,
        "topic_id": topic.get("id"),
        "topic_title": topic.get("title"),
        "result_level": result_level,
        "accuracy": accuracy,
        "results": results,
    }
    _append_micro_practice_record(record)

    return {
        "ok": True,
        "session_id": session_id,
        "knowledge_point": {
            "id": topic.get("id"),
            "title": topic.get("title"),
        },
        "summary": {
            "correct_count": correct_count,
            "partial_count": partial_count,
            "total_count": total_count,
            "accuracy": accuracy,
            "result_level": result_level,
            "next_action": next_action,
        },
        "results": results,
        "state": {
            "mastery": state.get("mastery"),
            "last_topic_id": state.get("last_topic_id"),
        },
    }

