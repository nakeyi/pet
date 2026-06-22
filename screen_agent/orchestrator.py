import hashlib
import json
import threading
from datetime import datetime, timezone
from pathlib import Path

from . import service as service_module


ROOT_DIR = Path(__file__).resolve().parent.parent
HISTORY_DIR = ROOT_DIR / "01-项目计划" / "_history"
ORCHESTRATOR_STATE_PATH = HISTORY_DIR / "agent_orchestrator_state.json"
ORCHESTRATOR_LOG_PATH = HISTORY_DIR / "agent_orchestrator_log.jsonl"
ORCHESTRATOR_LOCK = threading.Lock()
VERSION = "1.0"

STAGE_AWAIT_MAPPING = "await_mapping_confirmation"
STAGE_AWAIT_CHOICE = "await_user_choice"
STAGE_CORRECTION = "correction_review"
STAGE_PRACTICE = "practice"
STAGE_COMPLETED = "completed"

AVAILABLE_ACTIONS = {
    STAGE_AWAIT_MAPPING: ["confirm_mapping"],
    STAGE_AWAIT_CHOICE: ["start_correction", "start_practice", "finish"],
    STAGE_CORRECTION: ["start_practice", "finish"],
    STAGE_PRACTICE: ["submit_practice", "finish"],
    STAGE_COMPLETED: [],
}
DEFAULT_AGENT_ID = "planner_agent"
DEFAULT_ENTITY_AGENT_ID = "planner_agent"


def _now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _load_state():
    if not ORCHESTRATOR_STATE_PATH.exists():
        return {"sessions": {}, "last_session_id": None}
    try:
        data = json.loads(ORCHESTRATOR_STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"sessions": {}, "last_session_id": None}
    if not isinstance(data, dict):
        return {"sessions": {}, "last_session_id": None}
    sessions = data.get("sessions")
    if not isinstance(sessions, dict):
        sessions = {}
    return {
        "sessions": sessions,
        "last_session_id": str(data.get("last_session_id") or "").strip() or None,
    }


def _save_state(state):
    try:
        ORCHESTRATOR_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        ORCHESTRATOR_STATE_PATH.write_text(
            json.dumps(state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        return


def _append_record(record):
    try:
        ORCHESTRATOR_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with ORCHESTRATOR_LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True))
            handle.write("\n")
    except Exception:
        return


def _compact_capture_payload(payload):
    if not isinstance(payload, dict):
        return {}
    compact = dict(payload)
    for key in ("screenshot_base64", "dom_html", "frame_tree"):
        compact.pop(key, None)
    return compact


def _build_session_id(capture_payload, action_name):
    seed = "|".join(
        [
            str((capture_payload or {}).get("capture_id") or "capture"),
            str((capture_payload or {}).get("timestamp") or _now_iso()),
            str(action_name or "start"),
        ]
    )
    return "ag_%s" % hashlib.sha1(seed.encode("utf-8")).hexdigest()[:16]


def _session_summary(session):
    return {
        "session_id": session.get("session_id"),
        "capture_id": session.get("capture_id"),
        "status": session.get("status"),
        "current_stage": session.get("current_stage"),
        "next_action": session.get("next_action"),
        "available_actions": list(session.get("available_actions") or []),
        "updated_at": session.get("updated_at"),
        "last_action": session.get("last_action"),
        "selected_entity_id": session.get("selected_entity_id"),
        "selected_agent_id": session.get("selected_agent_id"),
    }


def _build_response(session, artifact=None):
    artifact = artifact if isinstance(artifact, dict) else {}
    response = {
        "ok": True,
        "version": VERSION,
        "session_id": session.get("session_id"),
        "capture_id": session.get("capture_id"),
        "status": session.get("status"),
        "current_stage": session.get("current_stage"),
        "next_action": session.get("next_action"),
        "available_actions": list(session.get("available_actions") or []),
        "artifact": artifact,
        "session": _session_summary(session),
    }
    if session.get("answer_contract") is not None:
        response["answer_contract"] = session.get("answer_contract")
    if session.get("practice_payload") is not None:
        response["practice_payload"] = session.get("practice_payload")
    if session.get("practice_result") is not None:
        response["practice_result"] = session.get("practice_result")
    if session.get("capture") is not None:
        response["capture"] = session.get("capture")
    if session.get("learning_entities") is not None:
        response["learning_entities"] = session.get("learning_entities")
    if session.get("recommended_sequence") is not None:
        response["recommended_sequence"] = session.get("recommended_sequence")
    if session.get("agent_states") is not None:
        response["agent_states"] = session.get("agent_states")
    if session.get("selected_entity_id") is not None:
        response["selected_entity_id"] = session.get("selected_entity_id")
    if session.get("selected_agent_id") is not None:
        response["selected_agent_id"] = session.get("selected_agent_id")
    return response


def _build_multi_agent_context(capture):
    ui_plan = service_module._build_ui_action_plan(capture or {})
    assistant_panel = ui_plan.get("assistant_panel") or {}
    learning_entities = list(assistant_panel.get("learning_entities") or ui_plan.get("learning_entities") or [])
    recommended_sequence = list(assistant_panel.get("recommended_sequence") or ui_plan.get("recommended_sequence") or [])
    selected_entity = assistant_panel.get("selected_entity") or (learning_entities[0] if learning_entities else {})
    selected_entity_id = str((selected_entity or {}).get("entity_id") or "").strip() or None
    selected_agent_id = str(assistant_panel.get("default_agent") or DEFAULT_AGENT_ID).strip() or DEFAULT_AGENT_ID
    agent_payloads = dict(assistant_panel.get("agent_payloads") or {})
    agent_states = {}
    for agent in assistant_panel.get("visible_agents") or []:
        if not isinstance(agent, dict):
            continue
        agent_id = str(agent.get("id") or "").strip()
        if not agent_id:
            continue
        agent_states[agent_id] = {
            "title": agent.get("title"),
            "description": agent.get("description"),
            "active": agent_id == selected_agent_id,
            "payload": agent_payloads.get(agent_id) or {},
        }
    return {
        "ui_plan": ui_plan,
        "learning_entities": learning_entities,
        "recommended_sequence": recommended_sequence,
        "selected_entity_id": selected_entity_id,
        "selected_agent_id": selected_agent_id,
        "agent_states": agent_states,
    }


def _apply_multi_agent_context(session, capture):
    context = _build_multi_agent_context(capture)
    session["capture"] = capture
    session["learning_entities"] = context["learning_entities"]
    session["recommended_sequence"] = context["recommended_sequence"]
    session["selected_entity_id"] = context["selected_entity_id"]
    session["selected_agent_id"] = context["selected_agent_id"]
    session["agent_states"] = context["agent_states"]
    session.setdefault("handoff_history", []).append(
        {
            "timestamp": _now_iso(),
            "selected_entity_id": context["selected_entity_id"],
            "selected_agent_id": context["selected_agent_id"],
            "reason": "sync_capture_context",
        }
    )
    return context


def _sync_selected_agent_state(session, selected_agent_id):
    normalized_agent_id = str(selected_agent_id or "").strip() or DEFAULT_AGENT_ID
    session["selected_agent_id"] = normalized_agent_id
    agent_states = session.get("agent_states") or {}
    for agent_id, state in list(agent_states.items()):
        if not isinstance(state, dict):
            continue
        state["active"] = str(agent_id) == normalized_agent_id
    session["agent_states"] = agent_states


def _record_handoff(session, reason):
    session.setdefault("handoff_history", []).append(
        {
            "timestamp": _now_iso(),
            "selected_entity_id": session.get("selected_entity_id"),
            "selected_agent_id": session.get("selected_agent_id"),
            "reason": str(reason or "ui_switch"),
        }
    )


def _resolve_post_practice_actions(result):
    summary = (result or {}).get("summary") if isinstance(result, dict) else {}
    result_level = str((summary or {}).get("result_level") or "").strip()
    if result_level == "passed":
        return "finish", ["finish", "start_practice"]
    if result_level == "partial":
        return "start_correction", ["start_correction", "start_practice", "finish"]
    return "start_correction", ["start_correction", "start_practice", "finish"]


def attach_session_to_capture(capture_payload, session_id):
    if not isinstance(capture_payload, dict):
        return capture_payload
    capture_payload["orchestrator_session_id"] = str(session_id or "").strip() or None
    return capture_payload


def _record_stage_event(session, event_type, note=None, extra=None):
    event = {
        "session_id": session.get("session_id"),
        "event_type": event_type,
        "timestamp": _now_iso(),
        "title": str(session.get("capture", {}).get("title") or session.get("capture", {}).get("summary") or "agent_flow"),
        "url": str(session.get("capture", {}).get("url") or "/agent/flow"),
        "page_type": "agent_flow",
        "note": note or "",
    }
    if isinstance(extra, dict):
        event.update(extra)
    try:
        service_module._record_learning_path_event(event)
    except Exception:
        return


def _record_ui_event(session, action_name, note=None, extra=None):
    event = {
        "session_id": session.get("session_id"),
        "event_type": "ui_action",
        "timestamp": _now_iso(),
        "title": str(session.get("capture", {}).get("title") or session.get("capture", {}).get("summary") or "ui_action"),
        "url": str(session.get("capture", {}).get("url") or "/ui/action"),
        "page_type": "ui_action",
        "note": note or action_name,
        "action_name": action_name,
    }
    if isinstance(extra, dict):
        event.update(extra)
    try:
        service_module._record_learning_path_event(event)
    except Exception:
        return


def _store_session(session):
    with ORCHESTRATOR_LOCK:
        state = _load_state()
        state.setdefault("sessions", {})
        state["sessions"][session["session_id"]] = session
        state["last_session_id"] = session["session_id"]
        _save_state(state)


def _get_session(session_id):
    session_id = str(session_id or "").strip()
    if not session_id:
        return None
    state = _load_state()
    session = (state.get("sessions") or {}).get(session_id)
    return session if isinstance(session, dict) else None


def list_sessions():
    state = _load_state()
    sessions = []
    for session in (state.get("sessions") or {}).values():
        if isinstance(session, dict):
            sessions.append(_session_summary(session))
    sessions.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    return {
        "ok": True,
        "version": VERSION,
        "last_session_id": state.get("last_session_id"),
        "sessions": sessions,
    }


def get_session(session_id):
    session = _get_session(session_id)
    if not session:
        return {"ok": False, "error": "not_found", "message": "未找到会话"}
    return _build_response(session)


def start_session(capture_payload, action_name="start_capture"):
    capture = _compact_capture_payload(capture_payload)
    if not capture.get("capture_id"):
        return {"ok": False, "error": "bad_request", "message": "缺少 capture_id"}

    timestamp = str(capture.get("timestamp") or _now_iso())
    session_id = _build_session_id(capture, action_name)
    mapping_payload = capture.get("knowledge_mapping")
    if not isinstance(mapping_payload, dict):
        mapping_payload = service_module._build_knowledge_mapping_payload(capture)
    capture["knowledge_mapping"] = mapping_payload
    capture["learning_entities"] = service_module.build_learning_entities(capture)
    attach_session_to_capture(capture, session_id)
    multi_agent_context = _build_multi_agent_context(capture)

    session = {
        "session_id": session_id,
        "version": VERSION,
        "status": "active",
        "current_stage": STAGE_AWAIT_MAPPING,
        "next_action": "confirm_mapping",
        "available_actions": list(AVAILABLE_ACTIONS[STAGE_AWAIT_MAPPING]),
        "capture_id": capture.get("capture_id"),
        "capture": capture,
        "learning_entities": multi_agent_context["learning_entities"],
        "recommended_sequence": multi_agent_context["recommended_sequence"],
        "selected_entity_id": multi_agent_context["selected_entity_id"],
        "selected_agent_id": multi_agent_context["selected_agent_id"],
        "agent_states": multi_agent_context["agent_states"],
        "handoff_history": [
            {
                "timestamp": timestamp,
                "selected_entity_id": multi_agent_context["selected_entity_id"],
                "selected_agent_id": multi_agent_context["selected_agent_id"],
                "reason": "start_capture",
            }
        ],
        "answer_contract": None,
        "practice_payload": None,
        "practice_result": None,
        "created_at": timestamp,
        "updated_at": timestamp,
        "last_action": action_name,
        "history": [
            {
                "timestamp": timestamp,
                "action": action_name,
                "stage": STAGE_AWAIT_MAPPING,
            }
        ],
    }
    _store_session(session)
    _append_record({"session_id": session_id, "action": action_name, "stage": STAGE_AWAIT_MAPPING, "timestamp": timestamp})
    _record_stage_event(session, "agent_stage", note="start_capture")
    return _build_response(session, artifact={"capture": capture})


def _ensure_capture_for_session(session, capture_payload=None):
    capture = _compact_capture_payload(capture_payload or session.get("capture") or {})
    if not capture.get("capture_id"):
        return {}
    mapping_payload = capture.get("knowledge_mapping")
    if not isinstance(mapping_payload, dict):
        mapping_payload = service_module._build_knowledge_mapping_payload(capture)
    capture["knowledge_mapping"] = mapping_payload
    if not isinstance(capture.get("learning_entities"), list):
        capture["learning_entities"] = service_module.build_learning_entities(capture)
    attach_session_to_capture(capture, session.get("session_id"))
    return capture


def confirm_mapping(session_id, mapping_edits=None, capture_payload=None):
    session = _get_session(session_id)
    if not session:
        return {"ok": False, "error": "not_found", "message": "未找到会话"}

    capture = _ensure_capture_for_session(session, capture_payload=capture_payload)
    if not capture:
        return {"ok": False, "error": "bad_request", "message": "缺少 capture 上下文"}

    edits = [edit for edit in (mapping_edits or []) if isinstance(edit, dict)]
    mapping_payload = capture.get("knowledge_mapping") or {}
    if edits:
        service_module._apply_mapping_edits(
            mapping_payload.get("items") or [],
            edits,
            service_module._build_topic_catalog(),
        )
        capture["knowledge_mapping"] = mapping_payload
    capture["learning_entities"] = service_module.build_learning_entities(capture)

    answer_contract = service_module.build_answer_contract_payload(capture)
    timestamp = _now_iso()
    _apply_multi_agent_context(session, capture)
    session["capture_id"] = capture.get("capture_id")
    session["answer_contract"] = answer_contract
    session["practice_payload"] = None
    session["practice_result"] = None
    session["current_stage"] = STAGE_AWAIT_CHOICE
    session["next_action"] = "choose_followup"
    session["available_actions"] = list(AVAILABLE_ACTIONS[STAGE_AWAIT_CHOICE])
    session["status"] = "active"
    session["updated_at"] = timestamp
    session.setdefault("history", []).append(
        {
            "timestamp": timestamp,
            "action": "confirm_mapping",
            "stage": STAGE_AWAIT_CHOICE,
            "mapping_edit_count": len(edits),
        }
    )
    _store_session(session)
    _append_record(
        {
            "session_id": session["session_id"],
            "action": "confirm_mapping",
            "stage": STAGE_AWAIT_CHOICE,
            "timestamp": timestamp,
            "mapping_edit_count": len(edits),
        }
    )
    _record_stage_event(session, "agent_stage", note="confirm_mapping")
    return _build_response(session, artifact={"answer_contract": answer_contract})


def confirm_mapping_and_start_practice(session_id, mapping_edits=None, capture_payload=None, question_count=None):
    confirmation = confirm_mapping(
        session_id,
        mapping_edits=mapping_edits,
        capture_payload=capture_payload,
    )
    if not confirmation.get("ok"):
        return confirmation
    practice = start_practice(session_id, question_count=question_count)
    if not practice.get("ok"):
        return practice
    practice["confirmation"] = confirmation
    practice["auto_advanced_from"] = "confirm_mapping"
    return practice


def start_correction(session_id):
    session = _get_session(session_id)
    if not session:
        return {"ok": False, "error": "not_found", "message": "未找到会话"}

    answer_contract = session.get("answer_contract") or service_module.build_answer_contract_payload(session.get("capture") or {})
    correction = {
        "mode": answer_contract.get("correction_mode") or "",
        "card_point": answer_contract.get("card_point") or "",
        "explanation": answer_contract.get("explanation") or "",
        "answer": answer_contract.get("answer") or "",
        "next_step": answer_contract.get("next_step") or "",
    }
    timestamp = _now_iso()
    session["answer_contract"] = answer_contract
    session["current_stage"] = STAGE_CORRECTION
    session["next_action"] = "start_practice"
    session["available_actions"] = list(AVAILABLE_ACTIONS[STAGE_CORRECTION])
    session["status"] = "active"
    session["updated_at"] = timestamp
    session["selected_agent_id"] = "qa_agent"
    session.setdefault("handoff_history", []).append(
        {
            "timestamp": timestamp,
            "selected_entity_id": session.get("selected_entity_id"),
            "selected_agent_id": "qa_agent",
            "reason": "start_correction",
        }
    )
    session.setdefault("history", []).append(
        {
            "timestamp": timestamp,
            "action": "start_correction",
            "stage": STAGE_CORRECTION,
        }
    )
    _store_session(session)
    _append_record({"session_id": session["session_id"], "action": "start_correction", "stage": STAGE_CORRECTION, "timestamp": timestamp})
    _record_stage_event(session, "agent_stage", note="start_correction")
    return _build_response(session, artifact={"correction": correction})


def start_practice(session_id, question_count=None):
    session = _get_session(session_id)
    if not session:
        return {"ok": False, "error": "not_found", "message": "未找到会话"}

    capture = _ensure_capture_for_session(session)
    if not capture:
        return {"ok": False, "error": "bad_request", "message": "缺少 capture 上下文"}

    answer_contract = session.get("answer_contract") or service_module.build_answer_contract_payload(capture)
    topic = answer_contract.get("matched_topic") if isinstance(answer_contract.get("matched_topic"), dict) else {}
    practice_payload = service_module.build_micro_practice_payload(
        {
            "capture_id": capture.get("capture_id"),
            "topic_id": topic.get("id") or answer_contract.get("topic_id"),
            "topic_title": topic.get("title") or answer_contract.get("topic_title"),
            "question_count": question_count,
        }
    )
    timestamp = _now_iso()
    _apply_multi_agent_context(session, capture)
    session["capture_id"] = capture.get("capture_id")
    session["answer_contract"] = answer_contract
    session["practice_payload"] = practice_payload
    session["practice_result"] = None
    session["current_stage"] = STAGE_PRACTICE
    session["next_action"] = "submit_practice"
    session["available_actions"] = list(AVAILABLE_ACTIONS[STAGE_PRACTICE])
    session["status"] = "active"
    session["updated_at"] = timestamp
    session["selected_agent_id"] = "practice_agent"
    session.setdefault("handoff_history", []).append(
        {
            "timestamp": timestamp,
            "selected_entity_id": session.get("selected_entity_id"),
            "selected_agent_id": "practice_agent",
            "reason": "start_practice",
        }
    )
    session.setdefault("history", []).append(
        {
            "timestamp": timestamp,
            "action": "start_practice",
            "stage": STAGE_PRACTICE,
        }
    )
    _store_session(session)
    _append_record({"session_id": session["session_id"], "action": "start_practice", "stage": STAGE_PRACTICE, "timestamp": timestamp})
    _record_stage_event(session, "agent_stage", note="start_practice")
    return _build_response(session, artifact={"practice_payload": practice_payload})


def submit_practice(session_id, answers=None, practice_payload=None):
    session = _get_session(session_id)
    if not session:
        return {"ok": False, "error": "not_found", "message": "未找到会话"}

    practice = practice_payload or session.get("practice_payload")
    if not isinstance(practice, dict):
        return {"ok": False, "error": "bad_request", "message": "缺少练习内容"}

    submission = dict(practice)
    submission["session_id"] = session_id
    if isinstance(answers, list):
        submission["answers"] = answers
    result = service_module.submit_micro_practice_result(submission)
    timestamp = _now_iso()
    recommended_action, available_actions = _resolve_post_practice_actions(result)
    session["practice_result"] = result
    session["current_stage"] = STAGE_AWAIT_CHOICE
    session["next_action"] = recommended_action
    session["available_actions"] = list(available_actions)
    session["status"] = "active"
    session["updated_at"] = timestamp
    session["selected_agent_id"] = "planner_agent" if recommended_action == "finish" else "qa_agent"
    session.setdefault("handoff_history", []).append(
        {
            "timestamp": timestamp,
            "selected_entity_id": session.get("selected_entity_id"),
            "selected_agent_id": session.get("selected_agent_id"),
            "reason": "submit_practice",
        }
    )
    session.setdefault("history", []).append(
        {
            "timestamp": timestamp,
            "action": "submit_practice",
            "stage": STAGE_AWAIT_CHOICE,
            "result_level": ((result.get("summary") or {}).get("result_level") if isinstance(result, dict) else None),
        }
    )
    _store_session(session)
    _append_record({"session_id": session["session_id"], "action": "submit_practice", "stage": STAGE_AWAIT_CHOICE, "timestamp": timestamp})
    _record_stage_event(session, "practice_result", note="submit_practice", extra={"practice_result": result.get("summary") or {}})
    return _build_response(session, artifact={"practice_result": result})


def select_entity(session_id, entity_id=None):
    session = _get_session(session_id)
    if not session:
        return {"ok": False, "error": "not_found", "message": "鏈壘鍒颁細璇?"}
    entities = list(session.get("learning_entities") or [])
    normalized_entity_id = str(entity_id or "").strip()
    if not normalized_entity_id:
        return {"ok": False, "error": "bad_request", "message": "缂哄皯 entity_id"}
    selected_entity = next((entity for entity in entities if str((entity or {}).get("entity_id") or "").strip() == normalized_entity_id), None)
    if not isinstance(selected_entity, dict):
        return {"ok": False, "error": "not_found", "message": "鏈壘鍒板搴旂殑 entity"}
    session["selected_entity_id"] = normalized_entity_id
    _sync_selected_agent_state(session, DEFAULT_ENTITY_AGENT_ID)
    session["updated_at"] = _now_iso()
    _record_handoff(session, "select_entity")
    _store_session(session)
    _append_record({"session_id": session["session_id"], "action": "select_entity", "entity_id": normalized_entity_id, "timestamp": session["updated_at"]})
    _record_ui_event(session, "select_entity", extra={"selected_entity_id": normalized_entity_id})
    return _build_response(session, artifact={"selected_entity": selected_entity})


def select_agent(session_id, agent_id=None):
    session = _get_session(session_id)
    if not session:
        return {"ok": False, "error": "not_found", "message": "鏈壘鍒颁細璇?"}
    normalized_agent_id = str(agent_id or "").strip()
    if not normalized_agent_id:
        return {"ok": False, "error": "bad_request", "message": "缂哄皯 agent_id"}
    if normalized_agent_id not in (session.get("agent_states") or {}):
        return {"ok": False, "error": "bad_request", "message": "agent_id 涓嶅湪褰撳墠浼氳瘽鍙敤鑼冨洿鍐?"}
    _sync_selected_agent_state(session, normalized_agent_id)
    session["updated_at"] = _now_iso()
    _record_handoff(session, "select_agent")
    _store_session(session)
    _append_record({"session_id": session["session_id"], "action": "select_agent", "agent_id": normalized_agent_id, "timestamp": session["updated_at"]})
    _record_ui_event(session, "select_agent", extra={"selected_agent_id": normalized_agent_id})
    return _build_response(session, artifact={"selected_agent_id": normalized_agent_id})


def open_current_answer(session_id):
    session = _get_session(session_id)
    if not session:
        return {"ok": False, "error": "not_found", "message": "鏈壘鍒颁細璇?"}
    _sync_selected_agent_state(session, "qa_agent")
    session["updated_at"] = _now_iso()
    _record_handoff(session, "open_current_answer")
    _store_session(session)
    _append_record({"session_id": session["session_id"], "action": "open_current_answer", "agent_id": "qa_agent", "timestamp": session["updated_at"]})
    _record_ui_event(session, "open_current_answer", extra={"selected_agent_id": "qa_agent"})
    return _build_response(session, artifact={"selected_agent_id": "qa_agent"})


def finish(session_id):
    session = _get_session(session_id)
    if not session:
        return {"ok": False, "error": "not_found", "message": "未找到会话"}

    timestamp = _now_iso()
    session["status"] = "completed"
    session["current_stage"] = STAGE_COMPLETED
    session["next_action"] = ""
    session["available_actions"] = []
    session["updated_at"] = timestamp
    session.setdefault("history", []).append(
        {
            "timestamp": timestamp,
            "action": "finish",
            "stage": STAGE_COMPLETED,
        }
    )
    _store_session(session)
    _append_record({"session_id": session["session_id"], "action": "finish", "stage": STAGE_COMPLETED, "timestamp": timestamp})
    _record_stage_event(session, "agent_stage", note="finish")
    return _build_response(session)


def handle_action(action, payload=None):
    payload = payload if isinstance(payload, dict) else {}
    action = str(action or "").strip()
    if action in {"start_capture", "start"}:
        return start_session(payload.get("capture") or payload.get("capture_payload") or payload, action_name=action)
    if action == "confirm_mapping":
        return confirm_mapping_and_start_practice(
            payload.get("session_id"),
            mapping_edits=payload.get("mapping_edits") or [],
            capture_payload=payload.get("capture") or payload.get("capture_payload"),
        )
    if action == "start_correction":
        return start_correction(payload.get("session_id"))
    if action == "start_practice":
        return start_practice(payload.get("session_id"), question_count=payload.get("question_count"))
    if action == "submit_practice":
        return submit_practice(
            payload.get("session_id"),
            answers=payload.get("answers"),
            practice_payload=payload.get("practice") or payload.get("practice_payload"),
        )
    if action == "select_entity":
        return select_entity(payload.get("session_id"), entity_id=payload.get("entity_id"))
    if action == "select_agent":
        return select_agent(payload.get("session_id"), agent_id=payload.get("agent_id"))
    if action == "open_current_answer":
        return open_current_answer(payload.get("session_id"))
    if action == "finish":
        return finish(payload.get("session_id"))
    if action == "get_state":
        session_id = payload.get("session_id")
        if session_id:
            return get_session(session_id)
        return list_sessions()
    return {"ok": False, "error": "unsupported_action", "message": "不支持的编排动作"}
