# -*- coding: utf-8 -*-

import argparse
import multiprocessing
import queue
import threading
import time
import webbrowser
from types import ModuleType
from typing import Optional

from PIL import Image, ImageOps, ImageTk

from . import avatar_manager

tk: Optional[ModuleType] = None
try:
    import tkinter as tk
except Exception:  # pragma: no cover
    tk = None


STATUS_COLORS = {
    "matched": "#22c55e",
    "candidate": "#f59e0b",
    "unmatched": "#ef4444",
}

DEFAULT_SERVER_BASE_URL = "http://127.0.0.1:8765"


def _overlay_process_main(command_queue, event_queue, status_queue):
    def emit_select(payload):
        try:
            event_queue.put(("select", dict(payload or {})))
        except Exception:
            return

    def emit_action(payload):
        try:
            event_queue.put(("action", dict(payload or {})))
        except Exception:
            return

    controller = OverlayController(
        ui_enabled=True,
        on_select=emit_select,
        on_action=emit_action,
        runtime_mode=True,
        command_queue=command_queue,
        event_queue=event_queue,
        status_queue=status_queue,
    )
    controller._run_ui_loop()


def _normalize_bbox(raw_bbox):
    if not isinstance(raw_bbox, list) or len(raw_bbox) != 4:
        return None
    try:
        left, top, width, height = [int(value) for value in raw_bbox[:4]]
    except Exception:
        return None
    if width <= 0 or height <= 0:
        return None
    return [left, top, width, height]


def _viewport_desktop_offset(payload):
    viewport = (payload or {}).get("viewport") or {}
    try:
        offset_x = int(round(float(viewport.get("desktop_offset_x") or 0)))
    except Exception:
        offset_x = 0
    try:
        offset_y = int(round(float(viewport.get("desktop_offset_y") or 0)))
    except Exception:
        offset_y = 0
    return offset_x, offset_y


def _resolve_overlay_bbox(block, desktop_offset_x=0, desktop_offset_y=0):
    if not isinstance(block, dict):
        return None
    explicit_bbox = _normalize_bbox(block.get("desktop_bbox"))
    if explicit_bbox:
        return explicit_bbox
    base_bbox = _normalize_bbox(block.get("bbox"))
    if not base_bbox:
        return None
    return [
        max(0, base_bbox[0] + int(desktop_offset_x)),
        max(0, base_bbox[1] + int(desktop_offset_y)),
        base_bbox[2],
        base_bbox[3],
    ]


def build_overlay_items(payload):
    payload = payload or {}
    blocks = payload.get("blocks") or []
    mapping_items = ((payload.get("knowledge_mapping") or {}).get("items")) or []
    desktop_offset_x, desktop_offset_y = _viewport_desktop_offset(payload)

    mapping_by_block_id = {}
    for index, item in enumerate(mapping_items):
        if not isinstance(item, dict):
            continue
        block_id = str(item.get("block_id") or "").strip()
        if block_id:
            mapping_by_block_id[block_id] = {
                "mapping_item_id": str(item.get("mapping_item_id") or ("mapping-%s" % index)),
                "match_status": str(item.get("match_status") or "unmatched"),
                "matched_topic": item.get("matched_topic") or {},
            }

    overlay_items = []
    for index, block in enumerate(blocks):
        if not isinstance(block, dict):
            continue
        bbox = _resolve_overlay_bbox(block, desktop_offset_x=desktop_offset_x, desktop_offset_y=desktop_offset_y)
        if not bbox:
            continue
        block_id = str(block.get("id") or ("block-%s" % index))
        mapping_info = mapping_by_block_id.get(block_id, {})
        match_status = str(mapping_info.get("match_status") or "unmatched")
        matched_topic = mapping_info.get("matched_topic") or {}
        label = str(matched_topic.get("title") or match_status or "unmatched")
        overlay_items.append(
            {
                "block_id": block_id,
                "mapping_item_id": mapping_info.get("mapping_item_id"),
                "bbox": bbox,
                "match_status": match_status,
                "label": label,
                "color": STATUS_COLORS.get(match_status, STATUS_COLORS["unmatched"]),
            }
        )
    return overlay_items


class OverlayController(object):
    def __init__(
        self,
        ui_enabled=True,
        on_select=None,
        on_action=None,
        runtime_mode=False,
        command_queue=None,
        event_queue=None,
        status_queue=None,
    ):
        self.ui_enabled = bool(ui_enabled and tk is not None)
        self._runtime_mode = bool(runtime_mode)
        self._command_queue = command_queue or queue.Queue()
        self._event_queue = event_queue
        self._status_queue = status_queue
        self._thread = None
        self._process = None
        self._event_thread = None
        self._started_event = threading.Event()
        self._stopped_event = threading.Event()
        self._stop_event = threading.Event()
        self._state_lock = threading.Lock()
        self._last_items = []
        self._start_error = None
        self._on_select = on_select
        self._on_action = on_action
        self._pet_image_cache = None
        self._pet_image_cache_path = None
        self._pet_window = None
        self._pet_canvas = None
        self._pet_events_bound = False
        self._pet_window_margin = 12
        self._dialog_open = False
        self._dialog_messages = []
        self._dialog_status = "点击桌宠打开 AI 助手。"
        self._dialog_view_model = {}
        self._dialog_screen = "home"
        self._selected_entity_id = None
        self._selected_role_id = None
        self._entity_offset = 0
        self._latest_action_plan = {}
        self._dialog_dirty = True
        self._dialog_scroll_target = None
        self._dialog_widgets = {}
        self._dialog_left = None
        self._dialog_top = None
        self._server_base_url = DEFAULT_SERVER_BASE_URL
        self._ui_thread_id = None
        self._root = None
        self._dialog = None
        self._ui_shutting_down = False
        self._poll_job = None
    def start(self):
        if not self.ui_enabled:
            return False
        if not self._runtime_mode:
            return self._start_subprocess_mode()
        return self._start_thread_mode()

    def _start_thread_mode(self):
        if self._thread and self._thread.is_alive():
            return True
        self._stop_event.clear()
        self._started_event.clear()
        self._stopped_event.clear()
        self._start_error = None
        self._thread = threading.Thread(target=self._run_ui_loop, daemon=True)
        self._thread.start()
        self._started_event.wait(timeout=2)
        return self._start_error is None

    def stop(self):
        if not self.ui_enabled:
            return
        if not self._runtime_mode:
            self._stop_subprocess_mode()
            return
        if self._ui_shutting_down:
            return
        self._stop_event.set()
        self._command_queue.put(("stop", None))
        if self._thread and self._thread.is_alive():
            self._stopped_event.wait(timeout=3)
            self._thread.join(timeout=3)
        if self._thread and not self._thread.is_alive():
            self._thread = None

    def _start_subprocess_mode(self):
        if self._process and self._process.is_alive():
            return True
        self._stop_event.clear()
        self._started_event.clear()
        self._stopped_event.clear()
        self._start_error = None
        command_queue = multiprocessing.Queue()
        event_queue = multiprocessing.Queue()
        status_queue = multiprocessing.Queue()
        process = multiprocessing.Process(
            target=_overlay_process_main,
            args=(command_queue, event_queue, status_queue),
            daemon=True,
        )
        try:
            process.start()
        except RuntimeError:
            self._runtime_mode = True
            self._process = None
            self._event_thread = None
            self._command_queue = queue.Queue()
            self._event_queue = None
            self._status_queue = None
            return self._start_thread_mode()
        self._command_queue = command_queue
        self._event_queue = event_queue
        self._status_queue = status_queue
        self._process = process
        self._event_thread = threading.Thread(target=self._run_event_bridge_loop, daemon=True)
        self._event_thread.start()
        started = False
        deadline = time.time() + 4.0
        while time.time() < deadline:
            if not process.is_alive():
                self._start_error = RuntimeError("overlay_process_stopped")
                break
            try:
                status_name, payload = status_queue.get(timeout=0.2)
            except Exception:
                continue
            if status_name == "started":
                started = True
                break
            if status_name == "start_error":
                self._start_error = RuntimeError(str((payload or {}).get("message") or "overlay_start_failed"))
                break
        if not started and self._start_error is None:
            self._start_error = RuntimeError("overlay_start_timeout")
        return self._start_error is None

    def _stop_subprocess_mode(self):
        if self._process is None:
            return
        self._stop_event.set()
        try:
            self._command_queue.put(("stop", None))
        except Exception:
            pass
        if self._process.is_alive():
            self._process.join(timeout=5)
        if self._process.is_alive():
            self._process.terminate()
            self._process.join(timeout=2)
        self._process = None
        self._event_thread = None
        self._stopped_event.set()

    def _run_event_bridge_loop(self):
        while not self._stop_event.is_set():
            if self._event_queue is None:
                return
            try:
                event_name, payload = self._event_queue.get(timeout=0.2)
            except Exception:
                if self._process is not None and not self._process.is_alive():
                    return
                continue
            if event_name == "select" and callable(self._on_select):
                try:
                    self._on_select(dict(payload or {}))
                except Exception:
                    pass
            elif event_name == "action" and callable(self._on_action):
                try:
                    self._on_action(dict(payload or {}))
                except Exception:
                    pass

    def clear(self):
        if not self._runtime_mode and self.ui_enabled:
            try:
                self._command_queue.put(("clear", None))
            except Exception:
                pass
            return
        with self._state_lock:
            self._last_items = []
            self._dialog_messages = []
            self._dialog_status = "已清空当前屏幕上下文，可重新扫描或直接提问。"
            self._dialog_view_model = {}
            self._dialog_screen = "home"
            self._selected_entity_id = None
            self._selected_role_id = None
            self._entity_offset = 0
            self._latest_action_plan = {}
            self._dialog_dirty = True
            self._dialog_scroll_target = 0.0
        if self._runtime_mode:
            self._command_queue.put(("clear", None))

    def show_payload(self, payload):
        if not self._runtime_mode and self.ui_enabled:
            try:
                self._command_queue.put(("show_payload", dict(payload or {})))
            except Exception:
                pass
            return
        items = build_overlay_items(payload)
        with self._state_lock:
            self._last_items = list(items)
        self._apply_payload_dialog_state(payload)
        if self._runtime_mode:
            self._command_queue.put(("show", items))

    def _default_dialog_view_model(self):
        return {
            "screen": "home",
            "header": {
                "title": "学习助手",
                "subtitle": "当前窗口还没有可用学习项",
            },
            "status_text": "点击桌宠后，从推荐知识点开始。",
            "selected_entity": None,
            "entity_choices": [],
            "role_choices": [],
            "tool_actions": [],
            "messages": [],
            "input_enabled": True,
            "next_actions": [],
            "meta": {
                "entity_offset": 0,
                "selected_entity_id": None,
                "selected_role_id": None,
            },
        }

    def _normalize_dialog_message(self, message):
        if isinstance(message, dict):
            normalized = dict(message)
        else:
            normalized = {
                "role": "assistant",
                "title": "学习助手",
                "content": str(message or "").strip(),
            }
        normalized.setdefault("message_id", "msg_%s" % int(time.time() * 1000))
        normalized.setdefault("role", "assistant")
        normalized.setdefault("title", "学习助手")
        normalized.setdefault("content", "")
        normalized.setdefault("message_type", "text")
        normalized.setdefault("choices", [])
        normalized.setdefault("actions", [])
        normalized.setdefault("entity_id", None)
        normalized.setdefault("role_id", None)
        normalized.setdefault("status", "ready")
        return normalized

    def _normalize_dialog_view_model(self, view_model):
        normalized = self._default_dialog_view_model()
        if isinstance(view_model, dict):
            for key, value in view_model.items():
                normalized[key] = value
        header = normalized.get("header") if isinstance(normalized.get("header"), dict) else {}
        normalized["header"] = {
            "title": str(header.get("title") or "学习助手"),
            "subtitle": str(header.get("subtitle") or "桌宠入口"),
        }
        normalized["entity_choices"] = [dict(item) for item in (normalized.get("entity_choices") or []) if isinstance(item, dict)]
        normalized["role_choices"] = [dict(item) for item in (normalized.get("role_choices") or []) if isinstance(item, dict)]
        normalized["tool_actions"] = [dict(item) for item in (normalized.get("tool_actions") or []) if isinstance(item, dict)]
        normalized["next_actions"] = [dict(item) for item in (normalized.get("next_actions") or []) if isinstance(item, dict)]
        normalized["messages"] = [self._normalize_dialog_message(item) for item in (normalized.get("messages") or [])]
        normalized["meta"] = dict(normalized.get("meta") or {})
        normalized["input_enabled"] = bool(normalized.get("input_enabled", True))
        return normalized

    def _apply_dialog_view_model(self, view_model, status_override=None, scroll_to=None):
        normalized = self._normalize_dialog_view_model(view_model)
        with self._state_lock:
            self._dialog_view_model = normalized
            self._dialog_screen = str(normalized.get("screen") or "home")
            self._dialog_messages = list(normalized.get("messages") or [])
            meta = normalized.get("meta") or {}
            self._selected_entity_id = meta.get("selected_entity_id")
            self._selected_role_id = meta.get("selected_role_id")
            try:
                self._entity_offset = int(meta.get("entity_offset") or 0)
            except Exception:
                self._entity_offset = 0
            if status_override is not None:
                self._dialog_status = str(status_override or "").strip() or str(normalized.get("status_text") or "学习助手已更新。")
            else:
                self._dialog_status = str(normalized.get("status_text") or self._dialog_status or "学习助手已更新。")
            self._dialog_dirty = True
            if scroll_to is not None:
                self._dialog_scroll_target = scroll_to

    def _append_dialog_message(self, message_or_role, title=None, content=None, message_type="text", actions=None):
        if isinstance(message_or_role, dict):
            message = self._normalize_dialog_message(message_or_role)
        else:
            if not str(content or "").strip():
                return
            message = self._normalize_dialog_message(
                {
                    "role": str(message_or_role or "assistant"),
                    "title": str(title or "学习助手"),
                    "content": str(content or "").strip(),
                    "message_type": str(message_type or "text"),
                    "actions": list(actions or []),
                }
            )
        with self._state_lock:
            self._dialog_messages.append(message)
            if len(self._dialog_messages) > 20:
                self._dialog_messages = self._dialog_messages[-20:]
            base_view_model = self._normalize_dialog_view_model(self._dialog_view_model)
            base_view_model["messages"] = list(self._dialog_messages)
            self._dialog_view_model = base_view_model
            self._dialog_dirty = True
            self._dialog_scroll_target = 1.0

    def _apply_payload_dialog_state(self, payload, allow_seed_home=True):
        payload = dict(payload or {})
        ui_plan = payload.get("ui_plan") if isinstance(payload.get("ui_plan"), dict) else {}
        bubble = ui_plan.get("bubble") if isinstance(ui_plan.get("bubble"), dict) else {}
        bubble_text = str(bubble.get("text") or "").strip()
        with self._state_lock:
            self._latest_action_plan = dict(ui_plan or {})
            if bubble_text:
                self._dialog_status = bubble_text
            current_screen = str(self._dialog_screen or "home")
            has_current_view = bool(self._dialog_view_model)
            should_seed = allow_seed_home and (not has_current_view or current_screen in {"home", "entity_list_more"})
        if should_seed:
            home_view = ((ui_plan.get("dialog_views") or {}).get("home") or {})
            if home_view:
                self._apply_dialog_view_model(home_view, status_override=bubble_text or None, scroll_to=0.0)

    def _ensure_dialog_home_view(self):
        with self._state_lock:
            latest_action_plan = dict(self._latest_action_plan or {})
            has_view_model = bool(self._dialog_view_model)
        if has_view_model:
            return
        home_view = ((latest_action_plan.get("dialog_views") or {}).get("home") or {})
        if home_view:
            self._apply_dialog_view_model(home_view, scroll_to=0.0)

    def get_items(self):
        with self._state_lock:
            return list(self._last_items)

    def set_on_select(self, on_select):
        self._on_select = on_select

    def set_on_action(self, on_action):
        self._on_action = on_action

    def set_selected(self, block_id=None, mapping_item_id=None, entity_id=None, agent_id=None):
        with self._state_lock:
            if block_id is not None:
                self._selected_block_id = str(block_id or "").strip() or None
            if mapping_item_id is not None:
                self._selected_mapping_item_id = str(mapping_item_id or "").strip() or None
            if entity_id is not None:
                self._selected_entity_id = str(entity_id or "").strip() or None
            if agent_id is not None:
                self._selected_role_id = str(agent_id or "").strip() or None
            self._dialog_dirty = True
        self._command_queue.put(("refresh", None))

    def set_bubble(self, text, auto_hide_ms=1800):
        normalized = str(text or "").strip()
        if not self._runtime_mode:
            try:
                self._command_queue.put(("set_bubble", {"text": normalized, "auto_hide_ms": auto_hide_ms}))
            except Exception:
                pass
            return
        with self._state_lock:
            if normalized:
                self._dialog_status = normalized
        self._command_queue.put(("refresh", None))

    def handle_action_result(self, result):
        if not self._runtime_mode:
            try:
                self._command_queue.put(("action_result", dict(result or {})))
            except Exception:
                pass
            return
        self._command_queue.put(("action_result", dict(result or {})))

    def _resolve_pet_geometry(self, root):
        screen_width = max(1, int(root.winfo_screenwidth() or 1))
        screen_height = max(1, int(root.winfo_screenheight() or 1))
        pet_size = 128
        pet_left = max(24, screen_width - pet_size - 24)
        pet_top = 24
        return pet_left, pet_top, pet_size

    def _resolve_pet_window_geometry(self, root):
        pet_left, pet_top, pet_size = self._resolve_pet_geometry(root)
        margin = int(self._pet_window_margin or 18)
        size = pet_size + margin * 2
        left = max(0, pet_left - margin)
        top = max(0, pet_top - margin)
        return left, top, size, size, pet_left, pet_top, pet_size

    def _resolve_dialog_geometry(self, root):
        width = 420
        height = 560
        screen_width = max(1, int(root.winfo_screenwidth() or 1))
        screen_height = max(1, int(root.winfo_screenheight() or 1))
        pet_left, pet_top, pet_size = self._resolve_pet_geometry(root)
        with self._state_lock:
            dialog_left = self._dialog_left
            dialog_top = self._dialog_top
        if dialog_left is None:
            preferred_left = pet_left - width - 18
            if preferred_left < 24:
                preferred_left = pet_left + pet_size + 18
            dialog_left = max(24, min(preferred_left, screen_width - width - 24))
        if dialog_top is None:
            preferred_top = pet_top - height + pet_size
            dialog_top = max(24, min(preferred_top, screen_height - height - 24))
        return int(dialog_left), int(dialog_top), width, height

    def _handle_action_click(self, action_name, payload=None):
        payload = payload or {}
        if callable(self._on_action):
            def run_action():
                try:
                    self._on_action({"action": action_name, "payload": payload})
                except Exception:
                    self.handle_action_result(
                        {
                            "ok": False,
                            "action": action_name,
                            "error": "overlay_action_failed",
                            "message": "桌宠动作执行失败。",
                        }
                    )

            threading.Thread(target=run_action, daemon=True).start()
        return {"action": action_name, "payload": payload}

    def _run_ui_loop(self):  # pragma: no cover
        root = None
        dialog = None
        try:
            self._ui_thread_id = threading.get_ident()
            root = tk.Tk()
            self._root = root
            root.title("桌宠")
            root.withdraw()
            dialog = self._build_dialog(root)
            self._dialog = dialog
            self._dialog_widgets["dialog"] = dialog

            if self._status_queue is not None:
                try:
                    self._status_queue.put(("started", {"ok": True}))
                except Exception:
                    pass
            self._started_event.set()

            def poll():
                if self._stop_event.is_set():
                    self._poll_job = None
                    try:
                        root.quit()
                    except Exception:
                        pass
                    return
                self._sync_pet_window(root)
                self._drain_queue(dialog)
                try:
                    self._poll_job = root.after(33, poll)
                except Exception:
                    self._poll_job = None

            self._poll_job = root.after(0, poll)
            try:
                self._sync_pet_window(root)
            except Exception:
                pass
            self._sync_dialog_widgets(root, dialog)
            root.mainloop()
        except Exception as exc:
            if self._status_queue is not None:
                try:
                    self._status_queue.put(("start_error", {"message": str(exc)}))
                except Exception:
                    pass
            self._start_error = exc
            self._started_event.set()
        finally:
            self._ui_shutting_down = True
            if self._ui_thread_id == threading.get_ident():
                try:
                    self._destroy_ui(root, dialog)
                except Exception:
                    pass
            self._root = None
            self._dialog = None
            self._ui_thread_id = None
            self._stopped_event.set()
            self._ui_shutting_down = False
            self._pet_window = None
            self._pet_canvas = None

    def _drain_queue(self, dialog):  # pragma: no cover
        while True:
            try:
                action, payload = self._command_queue.get_nowait()
            except queue.Empty:
                break
            if action == "stop":
                continue
            if action == "clear":
                if self._runtime_mode:
                    with self._state_lock:
                        self._last_items = []
                        self._dialog_status = "已清空当前屏幕上下文，可重新扫描或直接提问。"
            elif action == "show_payload":
                if self._runtime_mode:
                    payload = dict(payload or {})
                    items = build_overlay_items(payload)
                    with self._state_lock:
                        self._last_items = list(items)
                    self._apply_payload_dialog_state(payload)
            elif action == "select":
                pass
            elif action == "set_selected":
                pass
            elif action == "toggle_dialog":
                if self._runtime_mode:
                    payload = payload or {}
                    with self._state_lock:
                        self._dialog_open = not self._dialog_open
            elif action == "close_dialog":
                if self._runtime_mode:
                    with self._state_lock:
                        self._dialog_open = False
            elif action == "open_dialog":
                if self._runtime_mode:
                    with self._state_lock:
                        self._dialog_open = True
            elif action == "show":
                pass
            elif action == "refresh":
                pass
            elif action == "set_bubble":
                if self._runtime_mode:
                    payload = payload or {}
                    with self._state_lock:
                        text = str(payload.get("text") or "").strip()
                        if text:
                            self._dialog_status = text
            elif action == "action_result":
                if self._runtime_mode:
                    self._consume_action_result(payload)
                else:
                    self._consume_action_result(payload)
            if not self._ui_shutting_down:
                self._sync_dialog_widgets(self._root, dialog)

    def _destroy_ui(self, root, dialog):  # pragma: no cover
        if root is None and dialog is None:
            return
        poll_job = None
        with self._state_lock:
            poll_job = self._poll_job
            self._poll_job = None
            dialog_widgets = dict(self._dialog_widgets)
            self._dialog_widgets = {}
            self._pet_image_cache = None
            self._pet_image_cache_path = None
            self._dialog = None
            self._root = None
            self._dialog_open = False
        try:
            if root is not None and poll_job is not None:
                try:
                    root.after_cancel(poll_job)
                except Exception:
                    pass
        except Exception:
            pass
        try:
            question_entry = dialog_widgets.get("question_entry")
            if question_entry is not None:
                question_entry.unbind("<Return>")
        except Exception:
            pass
        try:
            if dialog is not None:
                dialog.withdraw()
        except Exception:
            pass
        try:
            if root is not None:
                root.withdraw()
        except Exception:
            pass
        try:
            if dialog is not None:
                dialog.destroy()
        except Exception:
            pass
        try:
            pet_window = getattr(self, "_pet_window", None)
            if pet_window is not None:
                pet_window.destroy()
        except Exception:
            pass
        try:
            if root is not None:
                root.quit()
        except Exception:
            pass
        try:
            if root is not None:
                root.destroy()
        except Exception:
            pass
        self._pet_events_bound = False

    def _ensure_pet_window(self, root):  # pragma: no cover
        pet_window = getattr(self, "_pet_window", None)
        if pet_window is not None:
            try:
                if pet_window.winfo_exists():
                    return pet_window
            except Exception:
                pass
        pet_window = tk.Toplevel(root)
        pet_window.withdraw()
        pet_window.overrideredirect(True)
        pet_window.configure(bg="#010203")
        try:
            pet_window.wm_attributes("-transparentcolor", "#010203")
        except Exception:
            pass
        self._configure_window(pet_window)
        try:
            pet_window.wm_attributes("-topmost", True)
        except Exception:
            pass
        self._pet_window = pet_window
        return pet_window

    def _sync_pet_window(self, root):  # pragma: no cover
        try:
            pet_window = self._ensure_pet_window(root)
            left, top, width, height, _, _, _ = self._resolve_pet_window_geometry(root)
            pet_window.geometry("%sx%s+%s+%s" % (width, height, left, top))
            pet_window.deiconify()
            pet_window.lift()
            try:
                pet_window.tkraise()
            except Exception:
                pass
            try:
                pet_window.update_idletasks()
            except Exception:
                pass
            pet_canvas = getattr(self, "_pet_canvas", None)
            if pet_canvas is None or not pet_canvas.winfo_exists():
                pet_canvas = tk.Canvas(pet_window, bg="#010203", highlightthickness=0, bd=0)
                pet_canvas.pack(fill="both", expand=True)
                self._pet_canvas = pet_canvas
                self._pet_events_bound = False
            if not self._pet_events_bound:
                try:
                    pet_window.bind("<Button-1>", self._handle_pet_click, add="+")
                    pet_canvas.bind("<Button-1>", self._handle_pet_click, add="+")
                    self._pet_events_bound = True
                except Exception:
                    pass
            pet_canvas.delete("all")
            self._render_pet(pet_canvas)
        except Exception:
            return

    def _render_default_pet(self, canvas, left, top, pet_size):  # pragma: no cover
        canvas.create_oval(left, top, left + pet_size, top + pet_size, outline="#c2410c", width=3, fill="#fff7ed")
        canvas.create_text(left + pet_size / 2, top + pet_size / 2 - 4, text="宠", fill="#9a3412", font=("Microsoft YaHei UI", 20, "bold"))

    def _render_pet_hit_layer(self, canvas, left, top, pet_size):  # pragma: no cover
        hit_padding = max(8, int(pet_size * 0.14))
        shadow_padding = hit_padding + 6
        shadow_left = left - shadow_padding
        shadow_top = top - shadow_padding
        shadow_right = left + pet_size + shadow_padding
        shadow_bottom = top + pet_size + shadow_padding
        hit_left = left - hit_padding
        hit_top = top - hit_padding
        hit_right = left + pet_size + hit_padding
        hit_bottom = top + pet_size + hit_padding

        canvas.create_oval(
            shadow_left,
            shadow_top + 8,
            shadow_right,
            shadow_bottom + 8,
            fill="#111827",
            outline="",
            stipple="gray50",
        )
        canvas.create_oval(
            hit_left,
            hit_top,
            hit_right,
            hit_bottom,
            fill="#ffedd5",
            outline="#fb923c",
            width=2,
        )
        return [hit_left, hit_top, pet_size + hit_padding * 2, pet_size + hit_padding * 2]

    def _load_pet_image(self, root, sprite_path, pet_size):  # pragma: no cover
        try:
            candidate = Path(sprite_path)
            if not candidate.exists():
                return None
            cache_key = str(candidate.resolve())
            if getattr(self, "_pet_image_cache", None) is not None and getattr(self, "_pet_image_cache_path", None) == cache_key:
                return self._pet_image_cache
            image = ImageOps.exif_transpose(Image.open(candidate)).convert("RGBA")
            alpha_bbox = image.getbbox()
            if alpha_bbox:
                image = image.crop(alpha_bbox)
            resampling = getattr(getattr(Image, "Resampling", Image), "NEAREST", Image.NEAREST)
            inner_size = max(1, int(pet_size * 0.92))
            image.thumbnail((inner_size, inner_size), resampling)
            final_image = Image.new("RGBA", (pet_size, pet_size), (0, 0, 0, 0))
            offset_x = max(0, (pet_size - image.width) // 2)
            offset_y = max(0, (pet_size - image.height) // 2)
            final_image.alpha_composite(image, (offset_x, offset_y))
            tk_image = ImageTk.PhotoImage(final_image, master=root)
            self._pet_image_cache = tk_image
            self._pet_image_cache_path = cache_key
            return tk_image
        except Exception:
            return None

    def _resolve_pet_sprite_path(self):  # pragma: no cover
        avatar_profile = avatar_manager.get_active_avatar_profile()
        if not isinstance(avatar_profile, dict):
            return None
        sprite_path = str(avatar_profile.get("sprite_path") or "").strip()
        if sprite_path:
            candidate = Path(sprite_path)
            if candidate.exists():
                return candidate
        avatar_id = str(avatar_profile.get("avatar_id") or "").strip()
        if avatar_id:
            fallback = avatar_manager.AVATAR_SPRITE_DIR / ("%s.png" % avatar_id)
            if fallback.exists():
                return fallback
        return None

    def _render_pet(self, canvas):  # pragma: no cover
        root = canvas.winfo_toplevel()
        _, _, _, _, pet_left, pet_top, pet_size = self._resolve_pet_window_geometry(root)
        local_left = int(self._pet_window_margin or 18)
        local_top = int(self._pet_window_margin or 18)
        self._render_pet_hit_layer(canvas, local_left, local_top, pet_size)
        sprite_path = self._resolve_pet_sprite_path()
        if sprite_path:
            rendered = self._load_pet_image(root, str(sprite_path), pet_size)
            if rendered is not None:
                canvas.create_image(local_left, local_top, image=rendered, anchor="nw")
            else:
                self._render_default_pet(canvas, local_left, local_top, pet_size)
        else:
            self._render_default_pet(canvas, local_left, local_top, pet_size)
    def _configure_window(self, root):  # pragma: no cover
        try:
            root.wm_attributes("-topmost", False)
        except Exception:
            return

    def _handle_pet_click(self, event=None):  # pragma: no cover
        self._toggle_dialog(source="pet_click")
        return "break"

    def _configure_dialog_window(self, dialog):  # pragma: no cover
        try:
            import ctypes

            hwnd = dialog.winfo_id()
            user32 = ctypes.windll.user32
            current_style = user32.GetWindowLongW(hwnd, -20)
            toolwindow = 0x00000080
            appwindow = 0x00040000
            user32.SetWindowLongW(hwnd, -20, (current_style | toolwindow) & ~appwindow)
            user32.SetWindowTextW(hwnd, "AI 助手")
        except Exception:
            return

    def _create_dialog_button(
        self,
        parent,
        text,
        command,
        bg="#e5e7eb",
        fg="#111827",
        activebackground="#d1d5db",
        activeforeground="#111827",
        font=("Microsoft YaHei UI", 9),
        padx=10,
        pady=6,
        anchor="center",
    ):  # pragma: no cover
        return tk.Button(
            parent,
            text=text,
            command=command,
            relief="flat",
            bg=bg,
            fg=fg,
            activebackground=activebackground,
            activeforeground=activeforeground,
            padx=padx,
            pady=pady,
            cursor="hand2",
            font=font,
            anchor=anchor,
            justify="left",
            wraplength=320,
        )

    def _entity_kind_style(self, kind):  # pragma: no cover
        normalized_kind = str(kind or "").strip()
        if normalized_kind == "formula":
            return {"bg": "#ecfeff", "fg": "#0f766e"}
        if normalized_kind == "term":
            return {"bg": "#eff6ff", "fg": "#1d4ed8"}
        return {"bg": "#eef2ff", "fg": "#4338ca"}

    def _entity_status_style(self, status):  # pragma: no cover
        normalized_status = str(status or "").strip()
        if normalized_status == "matched":
            return {"bg": "#ecfdf5", "fg": "#047857", "label": "已命中", "border": "#a7f3d0"}
        if normalized_status == "candidate":
            return {"bg": "#fffbeb", "fg": "#b45309", "label": "候选", "border": "#fde68a"}
        return {"bg": "#f3f4f6", "fg": "#4b5563", "label": "待确认", "border": "#e5e7eb"}

    def _role_style(self, role_id, selected=False):  # pragma: no cover
        normalized_role_id = str(role_id or "").strip()
        palette = {
            "qa_agent": {
                "bg": "#fff7ed",
                "fg": "#9a3412",
                "border": "#fdba74",
                "badge": "默认推荐",
            },
            "planner_agent": {
                "bg": "#eff6ff",
                "fg": "#1d4ed8",
                "border": "#93c5fd",
                "badge": "学习顺序",
            },
            "practice_agent": {
                "bg": "#eef2ff",
                "fg": "#4338ca",
                "border": "#a5b4fc",
                "badge": "做题确认",
            },
            "term_formula_agent": {
                "bg": "#ecfeff",
                "fg": "#0f766e",
                "border": "#99f6e4",
                "badge": "术语对齐",
            },
            "replay_agent": {
                "bg": "#f5f3ff",
                "fg": "#6d28d9",
                "border": "#c4b5fd",
                "badge": "学习复盘",
            },
            "scan_agent": {
                "bg": "#f9fafb",
                "fg": "#374151",
                "border": "#d1d5db",
                "badge": "识别结果",
            },
        }.get(normalized_role_id, {
            "bg": "#f9fafb",
            "fg": "#374151",
            "border": "#d1d5db",
            "badge": "角色",
        })
        if selected:
            return {
                "bg": palette["bg"],
                "fg": palette["fg"],
                "border": palette["border"],
                "badge": "当前角色",
                "button_bg": "#111827",
                "button_fg": "#ffffff",
            }
        return {
            "bg": "#ffffff",
            "fg": palette["fg"],
            "border": "#e5e7eb",
            "badge": palette["badge"],
            "button_bg": "#f9fafb",
            "button_fg": "#111827",
        }

    def _bind_dialog_scroll(self, canvas, content_inner):  # pragma: no cover
        if canvas is None or content_inner is None:
            return

        def _on_mousewheel(event):
            try:
                delta = int(getattr(event, "delta", 0) or 0)
            except Exception:
                delta = 0
            if delta == 0:
                mouse_num = getattr(event, "num", None)
                if mouse_num == 4:
                    delta = 120
                elif mouse_num == 5:
                    delta = -120
            if delta == 0:
                return None
            try:
                canvas.yview_scroll(int(-1 * (delta / 120)), "units")
            except Exception:
                return None
            return "break"

        for widget in (canvas, content_inner):
            try:
                widget.bind("<MouseWheel>", _on_mousewheel, add="+")
                widget.bind("<Button-4>", _on_mousewheel, add="+")
                widget.bind("<Button-5>", _on_mousewheel, add="+")
            except Exception:
                continue

    def _build_dialog(self, root):  # pragma: no cover
        dialog = tk.Toplevel(root)
        dialog.withdraw()
        dialog.title("学习助手")
        dialog.geometry("420x560+0+0")
        dialog.attributes("-topmost", True)
        dialog.configure(bg="#f3f4f6")
        dialog.protocol("WM_DELETE_WINDOW", self._close_dialog)
        dialog.resizable(False, False)
        dialog.minsize(420, 560)

        shell = tk.Frame(dialog, bg="#f3f4f6", bd=1, relief="solid", highlightthickness=0)
        shell.pack(fill="both", expand=True)

        header = tk.Frame(shell, bg="#111827", padx=16, pady=12)
        header.pack(fill="x")
        header_title = tk.Label(
            header,
            text="学习助手",
            fg="#ffffff",
            bg="#111827",
            font=("Microsoft YaHei UI", 12, "bold"),
        )
        header_title.pack(side="left")
        header_subtitle = tk.Label(
            header,
            text="桌宠入口",
            fg="#cbd5e1",
            bg="#111827",
            font=("Microsoft YaHei UI", 8),
            padx=8,
        )
        header_subtitle.pack(side="left")
        close_button = tk.Button(
            header,
            text="关闭",
            command=self._close_dialog,
            relief="flat",
            bg="#1f2937",
            fg="#ffffff",
            activebackground="#374151",
            activeforeground="#ffffff",
            padx=10,
            pady=2,
            cursor="hand2",
        )
        close_button.pack(side="right")

        status_label = tk.Label(
            shell,
            text="点击桌宠打开 AI 助手。",
            anchor="w",
            justify="left",
            bg="#fffbeb",
            fg="#92400e",
            padx=14,
            pady=10,
            wraplength=382,
            font=("Microsoft YaHei UI", 9),
        )
        status_label.pack(fill="x", padx=12, pady=(12, 8))

        content_wrap = tk.Frame(shell, bg="#f3f4f6")
        content_wrap.pack(fill="both", expand=True, padx=12)
        content_canvas = tk.Canvas(
            content_wrap,
            bg="#f3f4f6",
            highlightthickness=0,
            bd=0,
            relief="flat",
        )
        content_scrollbar = tk.Scrollbar(content_wrap, orient="vertical", command=content_canvas.yview)
        content_scrollbar.pack(side="right", fill="y")
        content_canvas.pack(side="left", fill="both", expand=True)
        content_canvas.configure(yscrollcommand=content_scrollbar.set)

        content_inner = tk.Frame(content_canvas, bg="#f3f4f6")
        content_window = content_canvas.create_window((0, 0), window=content_inner, anchor="nw")

        def _on_content_inner_configure(event):
            try:
                content_canvas.configure(scrollregion=content_canvas.bbox("all"))
            except Exception:
                return

        def _on_content_canvas_configure(event):
            try:
                content_canvas.itemconfigure(content_window, width=event.width)
            except Exception:
                return

        content_inner.bind("<Configure>", _on_content_inner_configure)
        content_canvas.bind("<Configure>", _on_content_canvas_configure)
        self._bind_dialog_scroll(content_canvas, content_inner)

        selected_entity_frame = tk.Frame(content_inner, bg="#f3f4f6")
        selected_entity_frame.pack(fill="x")

        home_choices_frame = tk.Frame(content_inner, bg="#f3f4f6")
        home_choices_frame.pack(fill="x", pady=(0, 10))

        role_cards_frame = tk.Frame(content_inner, bg="#f3f4f6")
        role_cards_frame.pack(fill="x", pady=(0, 10))

        tool_actions_frame = tk.Frame(content_inner, bg="#f3f4f6")
        tool_actions_frame.pack(fill="x", pady=(0, 10))

        message_thread_frame = tk.Frame(content_inner, bg="#f3f4f6")
        message_thread_frame.pack(fill="both", expand=True)

        input_hint = tk.Label(
            shell,
            text="也可以直接输入问题，不需要先理解 Agent 概念。",
            anchor="w",
            justify="left",
            bg="#f3f4f6",
            fg="#6b7280",
            padx=12,
            pady=0,
            wraplength=382,
            font=("Microsoft YaHei UI", 8),
        )
        input_hint.pack(fill="x", padx=12, pady=(4, 6))

        input_wrap = tk.Frame(shell, bg="#f3f4f6")
        input_wrap.pack(fill="x", padx=12, pady=(0, 12))
        entry_shell = tk.Frame(input_wrap, bg="#ffffff", bd=1, relief="solid")
        entry_shell.pack(side="left", fill="x", expand=True)
        question_entry = tk.Entry(
            entry_shell,
            font=("Microsoft YaHei UI", 10),
            relief="flat",
            bd=0,
            bg="#ffffff",
            fg="#111827",
            insertbackground="#111827",
        )
        question_entry.pack(side="left", fill="x", expand=True, ipady=8, padx=10, pady=4)
        question_entry.bind("<Return>", self._handle_send_action)
        send_button = tk.Button(
            input_wrap,
            text="发送",
            command=self._handle_send_action,
            relief="flat",
            bg="#ea580c",
            fg="#ffffff",
            activebackground="#c2410c",
            activeforeground="#ffffff",
            padx=16,
            pady=8,
            cursor="hand2",
        )
        send_button.pack(side="left", padx=(8, 0))
        self._configure_dialog_window(dialog)

        self._dialog_widgets.update(
            {
                "header_title": header_title,
                "header_subtitle": header_subtitle,
                "status_label": status_label,
                "content_canvas": content_canvas,
                "content_inner": content_inner,
                "selected_entity_frame": selected_entity_frame,
                "home_choices_frame": home_choices_frame,
                "role_cards_frame": role_cards_frame,
                "tool_actions_frame": tool_actions_frame,
                "message_thread_frame": message_thread_frame,
                "input_hint": input_hint,
                "question_entry": question_entry,
                "send_button": send_button,
            }
        )
        self._apply_dialog_view_model(self._default_dialog_view_model())
        return dialog

    def _toggle_dialog(self, source="programmatic"):
        if not self._runtime_mode:
            try:
                self._command_queue.put(("toggle_dialog", {"source": source}))
            except Exception:
                pass
            return
        self._ensure_dialog_home_view()
        with self._state_lock:
            self._dialog_open = True
        self._command_queue.put(("refresh", None))

    def _close_dialog(self):
        if not self._runtime_mode:
            try:
                self._command_queue.put(("close_dialog", None))
            except Exception:
                pass
            return
        with self._state_lock:
            self._dialog_open = False
        self._command_queue.put(("refresh", None))

    def open_dialog_for_test(self):
        if not self.ui_enabled:
            return False
        if not self._runtime_mode:
            try:
                self._command_queue.put(("open_dialog", None))
                return True
            except Exception:
                return False
        self._ensure_dialog_home_view()
        with self._state_lock:
            self._dialog_open = True
        self._command_queue.put(("refresh", None))
        return True

    def _sync_dialog_widgets(self, root, dialog):  # pragma: no cover
        status_label = self._dialog_widgets.get("status_label")
        content_canvas = self._dialog_widgets.get("content_canvas")
        header_title = self._dialog_widgets.get("header_title")
        header_subtitle = self._dialog_widgets.get("header_subtitle")
        if status_label is None or content_canvas is None:
            return
        with self._state_lock:
            dialog_open = self._dialog_open
            status_text = self._dialog_status or "点击桌宠打开 AI 助手。"
            view_model = self._normalize_dialog_view_model(self._dialog_view_model)
            dialog_dirty = bool(self._dialog_dirty)
        if dialog_open:
            left, top, width, height = self._resolve_dialog_geometry(root)
            dialog.geometry("%sx%s+%s+%s" % (width, height, left, top))
            dialog.update_idletasks()
            try:
                dialog.update()
            except Exception:
                pass
            dialog.deiconify()
            try:
                dialog.state("normal")
            except Exception:
                pass
            dialog.lift()
            try:
                dialog.tkraise()
            except Exception:
                pass
            try:
                dialog.update()
            except Exception:
                pass
            with self._state_lock:
                self._dialog_left = left
                self._dialog_top = top
        else:
            dialog.withdraw()
        status_label.configure(text=status_text)
        if header_title is not None:
            header_title.configure(text=str((view_model.get("header") or {}).get("title") or "学习助手"))
        if header_subtitle is not None:
            header_subtitle.configure(text=str((view_model.get("header") or {}).get("subtitle") or "桌宠入口"))
        if dialog_dirty:
            self._render_dialog_view(view_model)

    def _clear_frame(self, frame):  # pragma: no cover
        if frame is None:
            return
        for child in frame.winfo_children():
            try:
                child.destroy()
            except Exception:
                pass

    def _scroll_dialog_to(self, value):  # pragma: no cover
        content_canvas = self._dialog_widgets.get("content_canvas")
        if content_canvas is None:
            return
        try:
            content_canvas.update_idletasks()
            content_canvas.yview_moveto(max(0.0, min(float(value), 1.0)))
        except Exception:
            return

    def _render_dialog_view(self, view_model):  # pragma: no cover
        selected_entity_frame = self._dialog_widgets.get("selected_entity_frame")
        home_choices_frame = self._dialog_widgets.get("home_choices_frame")
        role_cards_frame = self._dialog_widgets.get("role_cards_frame")
        tool_actions_frame = self._dialog_widgets.get("tool_actions_frame")
        message_thread_frame = self._dialog_widgets.get("message_thread_frame")
        input_hint = self._dialog_widgets.get("input_hint")
        question_entry = self._dialog_widgets.get("question_entry")
        send_button = self._dialog_widgets.get("send_button")
        if any(frame is None for frame in [selected_entity_frame, home_choices_frame, role_cards_frame, tool_actions_frame, message_thread_frame]):
            return

        self._clear_frame(selected_entity_frame)
        self._clear_frame(home_choices_frame)
        self._clear_frame(role_cards_frame)
        self._clear_frame(tool_actions_frame)
        self._clear_frame(message_thread_frame)

        selected_entity = view_model.get("selected_entity") if isinstance(view_model.get("selected_entity"), dict) else None
        if selected_entity:
            self._render_selected_entity_card(selected_entity_frame, selected_entity)

        if str(view_model.get("screen") or "home") in {"home", "entity_list_more"}:
            self._render_home_intro(home_choices_frame, view_model)
            self._render_entity_choices(home_choices_frame, view_model)
        else:
            self._render_detail_intro(role_cards_frame, view_model)
            self._render_role_choices(role_cards_frame, view_model)

        self._render_tool_actions(tool_actions_frame, view_model)
        self._render_message_thread(message_thread_frame, view_model.get("messages") or [])

        input_enabled = bool(view_model.get("input_enabled", True))
        if input_hint is not None:
            hint_text = "也可以直接输入问题，不需要先理解 Agent 概念。"
            if str(view_model.get("screen") or "home") == "entity_detail":
                selected_role_id = str((view_model.get("meta") or {}).get("selected_role_id") or "").strip()
                if selected_role_id:
                    hint_text = "当前知识点和角色会保留，你可以继续追问。"
                else:
                    hint_text = "你可以先选角色，也可以直接输入问题。"
            input_hint.configure(text=hint_text)
        if question_entry is not None:
            question_entry.configure(state="normal" if input_enabled else "disabled")
            try:
                question_entry.configure(disabledbackground="#f3f4f6", disabledforeground="#9ca3af")
            except Exception:
                pass
        if send_button is not None:
            send_button.configure(state="normal" if input_enabled else "disabled")

        scroll_target = 0.0
        with self._state_lock:
            if self._dialog_scroll_target is not None:
                scroll_target = self._dialog_scroll_target
            self._dialog_dirty = False
            self._dialog_scroll_target = None
        self._scroll_dialog_to(scroll_target)

    def _render_section_title(self, parent, title, subtitle=None):  # pragma: no cover
        shell = tk.Frame(parent, bg="#f3f4f6")
        shell.pack(fill="x", pady=(0, 8))
        tk.Label(
            shell,
            text=title,
            bg="#f3f4f6",
            fg="#111827",
            font=("Microsoft YaHei UI", 10, "bold"),
            anchor="w",
        ).pack(fill="x")
        if str(subtitle or "").strip():
            tk.Label(
                shell,
                text=str(subtitle or "").strip(),
                bg="#f3f4f6",
                fg="#6b7280",
                font=("Microsoft YaHei UI", 8),
                anchor="w",
                justify="left",
                wraplength=350,
            ).pack(fill="x", pady=(2, 0))

    def _render_home_intro(self, parent, view_model):  # pragma: no cover
        entity_count = int(((view_model.get("meta") or {}).get("entity_total") or 0))
        plan_mode = dict(view_model.get("plan_mode") or {})
        plan_title = str(plan_mode.get("title") or "PLAN MODE").strip()
        plan_objective = str(plan_mode.get("objective") or "先锁定知识点，再进入角色分工").strip()
        plan_steps = [item for item in (plan_mode.get("steps") or []) if isinstance(item, dict)]
        plan_constraints = [str(item).strip() for item in (plan_mode.get("constraints") or []) if str(item).strip()]

        intro = tk.Frame(
            parent,
            bg="#0f172a",
            padx=14,
            pady=14,
            highlightthickness=0,
        )
        intro.pack(fill="x", pady=(0, 12))

        top_row = tk.Frame(intro, bg="#0f172a")
        top_row.pack(fill="x")
        tk.Label(
            top_row,
            text=plan_title,
            bg="#0f172a",
            fg="#fbbf24",
            font=("Microsoft YaHei UI", 8, "bold"),
            anchor="w",
        ).pack(side="left")
        tk.Label(
            top_row,
            text="桌宠入口",
            bg="#1f2937",
            fg="#e5e7eb",
            font=("Microsoft YaHei UI", 8),
            padx=8,
            pady=2,
        ).pack(side="right")

        tk.Label(
            intro,
            text=plan_objective,
            bg="#0f172a",
            fg="#ffffff",
            font=("Microsoft YaHei UI", 13, "bold"),
            anchor="w",
            justify="left",
        ).pack(fill="x", pady=(6, 0))

        intro_text = "首屏已经整理成一份轻量计划：先定知识点，再把角色分工接上，必要时再跳到完整页面。"
        if entity_count <= 0:
            intro_text = "当前还没有稳定的识别结果。你可以先重新扫描，也可以直接提问，计划入口仍然保持可用。"
        tk.Label(
            intro,
            text=intro_text,
            bg="#0f172a",
            fg="#cbd5e1",
            font=("Microsoft YaHei UI", 8),
            anchor="w",
            justify="left",
            wraplength=350,
        ).pack(fill="x", pady=(8, 0))

        step_area = tk.Frame(intro, bg="#0f172a")
        step_area.pack(fill="x", pady=(12, 0))
        for step in plan_steps[:3]:
            step_row = tk.Frame(step_area, bg="#111827", bd=1, relief="solid", padx=10, pady=8)
            step_row.pack(fill="x", pady=(0, 8))
            step_head = tk.Frame(step_row, bg="#111827")
            step_head.pack(fill="x")
            step_index = str(step.get("index") or "").strip() or "0"
            tk.Label(
                step_head,
                text="Step %s" % step_index,
                bg="#1f2937",
                fg="#93c5fd",
                font=("Microsoft YaHei UI", 8, "bold"),
                padx=7,
                pady=2,
            ).pack(side="left")
            tk.Label(
                step_head,
                text=str(step.get("title") or "未命名步骤"),
                bg="#111827",
                fg="#ffffff",
                font=("Microsoft YaHei UI", 9, "bold"),
                anchor="w",
            ).pack(side="left", padx=(8, 0))
            detail = str(step.get("detail") or "").strip()
            if detail:
                tk.Label(
                    step_row,
                    text=detail,
                    bg="#111827",
                    fg="#d1d5db",
                    font=("Microsoft YaHei UI", 8),
                    anchor="w",
                    justify="left",
                    wraplength=350,
                ).pack(fill="x", pady=(6, 0))

        badge_row = tk.Frame(intro, bg="#0f172a")
        badge_row.pack(fill="x", pady=(10, 0))
        badge_texts = [
            "已识别 %s 项" % entity_count if entity_count > 0 else "等待扫描结果",
            "先选知识点",
            "再选角色",
        ]
        for badge_text in badge_texts:
            tk.Label(
                badge_row,
                text=badge_text,
                bg="#1f2937",
                fg="#e5e7eb",
                font=("Microsoft YaHei UI", 8),
                padx=8,
                pady=3,
            ).pack(side="left", padx=(0, 6))

        if plan_constraints:
            constraint_row = tk.Frame(intro, bg="#0f172a")
            constraint_row.pack(fill="x", pady=(10, 0))
            for constraint in plan_constraints[:3]:
                tk.Label(
                    constraint_row,
                    text=constraint,
                    bg="#172554",
                    fg="#bfdbfe",
                    font=("Microsoft YaHei UI", 8),
                    padx=8,
                    pady=2,
                ).pack(side="left", padx=(0, 6))

    def _render_detail_intro(self, parent, view_model):  # pragma: no cover
        selected_role_id = str((view_model.get("meta") or {}).get("selected_role_id") or "").strip()
        title = "继续处理这个知识点"
        subtitle = "先选角色，再决定要不要跳去完整页面。"
        if selected_role_id:
            title = "当前推荐从这个角色开始"
            subtitle = "你也可以切换到其他角色，用不同视角继续理解。"
        intro = tk.Frame(parent, bg="#ffffff", bd=1, relief="solid", padx=12, pady=12)
        intro.pack(fill="x", pady=(0, 12))
        tk.Label(
            intro,
            text=title,
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 11, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            intro,
            text=subtitle,
            bg="#ffffff",
            fg="#6b7280",
            font=("Microsoft YaHei UI", 8),
            anchor="w",
            justify="left",
            wraplength=350,
        ).pack(fill="x", pady=(6, 0))

    def _render_selected_entity_card(self, parent, entity):  # pragma: no cover
        self._render_section_title(parent, "当前知识点")
        status_style = self._entity_status_style(entity.get("status"))
        kind_style = self._entity_kind_style(entity.get("kind"))
        card = tk.Frame(
            parent,
            bg="#ffffff",
            bd=1,
            relief="solid",
            padx=12,
            pady=10,
            highlightthickness=1,
            highlightbackground=str(status_style.get("border") or "#e5e7eb"),
            highlightcolor=str(status_style.get("border") or "#e5e7eb"),
        )
        card.pack(fill="x", pady=(0, 10))
        title_wrap = tk.Frame(card, bg="#ffffff")
        title_wrap.pack(fill="x")
        tk.Label(
            title_wrap,
            text=str(entity.get("title") or "当前知识点"),
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 10, "bold"),
            anchor="w",
        ).pack(side="left", fill="x", expand=True)
        chip_wrap = tk.Frame(title_wrap, bg="#ffffff")
        chip_wrap.pack(side="right")
        tk.Label(
            chip_wrap,
            text=str(status_style.get("label") or "待确认"),
            bg=str(status_style.get("bg") or "#f3f4f6"),
            fg=str(status_style.get("fg") or "#4b5563"),
            font=("Microsoft YaHei UI", 8),
            padx=8,
            pady=2,
        ).pack(side="left", padx=(0, 6))
        tag = tk.Label(
            chip_wrap,
            text=str(entity.get("kind_label") or "知识点"),
            bg=str(kind_style.get("bg") or "#eef2ff"),
            fg=str(kind_style.get("fg") or "#4338ca"),
            font=("Microsoft YaHei UI", 8),
            padx=8,
            pady=2,
        )
        tag.pack(side="left")
        summary = str(entity.get("summary") or "").strip()
        if summary:
            tk.Label(
                card,
                text=summary,
                bg="#ffffff",
                fg="#4b5563",
                font=("Microsoft YaHei UI", 9),
                anchor="w",
                justify="left",
                wraplength=350,
            ).pack(fill="x", pady=(8, 0))
        action_wrap = tk.Frame(card, bg="#ffffff")
        action_wrap.pack(fill="x", pady=(10, 0))
        self._create_dialog_button(
            action_wrap,
            text="返回首页",
            command=lambda: self._handle_action_click("dialog_back_home", {}),
            bg="#f3f4f6",
            fg="#111827",
            activebackground="#e5e7eb",
        ).pack(side="left")

    def _render_entity_choices(self, parent, view_model):  # pragma: no cover
        screen = str(view_model.get("screen") or "home")
        title = "计划任务" if screen == "home" else "更多结果"
        subtitle = "先锁定任务，再选角色分工。" if screen == "home" else "继续从识别结果里挑一个继续。"
        self._render_section_title(parent, title, subtitle)
        entity_choices = [item for item in (view_model.get("entity_choices") or []) if isinstance(item, dict)]
        if not entity_choices:
            return
        for index, entity in enumerate(entity_choices, start=1):
            kind_style = self._entity_kind_style(entity.get("kind"))
            status_style = self._entity_status_style(entity.get("status"))
            card = tk.Frame(
                parent,
                bg="#ffffff",
                bd=1,
                relief="solid",
                padx=12,
                pady=10,
                highlightthickness=1,
                highlightbackground=str(status_style.get("border") or "#e5e7eb"),
                highlightcolor=str(status_style.get("border") or "#e5e7eb"),
            )
            card.pack(fill="x", pady=(0, 8))
            top = tk.Frame(card, bg="#ffffff")
            top.pack(fill="x")
            title_wrap = tk.Frame(top, bg="#ffffff")
            title_wrap.pack(side="left", fill="x", expand=True)
            if index == 1 and screen == "home":
                tk.Label(
                    title_wrap,
                    text="计划优先",
                    bg="#111827",
                    fg="#ffffff",
                    font=("Microsoft YaHei UI", 8, "bold"),
                    padx=8,
                    pady=2,
                ).pack(anchor="w", pady=(0, 6))
            tk.Label(
                title_wrap,
                text=str(entity.get("title") or "当前内容"),
                bg="#ffffff",
                fg="#111827",
                font=("Microsoft YaHei UI", 10, "bold"),
                anchor="w",
            ).pack(anchor="w")
            chip_wrap = tk.Frame(top, bg="#ffffff")
            chip_wrap.pack(side="right")
            tk.Label(
                chip_wrap,
                text=str(status_style.get("label") or "待确认"),
                bg=str(status_style.get("bg") or "#f3f4f6"),
                fg=str(status_style.get("fg") or "#4b5563"),
                font=("Microsoft YaHei UI", 8),
                padx=8,
                pady=2,
            ).pack(side="left", padx=(0, 6))
            tk.Label(
                chip_wrap,
                text=str(entity.get("kind_label") or "知识项"),
                bg=str(kind_style.get("bg") or "#eef2ff"),
                fg=str(kind_style.get("fg") or "#4338ca"),
                font=("Microsoft YaHei UI", 8),
                padx=8,
                pady=2,
            ).pack(side="left")
            tk.Label(
                card,
                text=str(entity.get("summary") or "先把这一项放进计划里，再进入下一步。"),
                bg="#ffffff",
                fg="#4b5563",
                font=("Microsoft YaHei UI", 9),
                anchor="w",
                justify="left",
                wraplength=350,
            ).pack(fill="x", pady=(8, 0))
            self._create_dialog_button(
                card,
                text="选择这个知识点",
                command=lambda entity_id=entity.get("entity_id"): self._handle_action_click("dialog_select_entity", {"entity_id": entity_id}),
                bg="#111827",
                fg="#ffffff",
                activebackground="#1f2937",
                activeforeground="#ffffff",
                anchor="center",
            ).pack(fill="x", pady=(10, 0))
        next_actions = [item for item in (view_model.get("next_actions") or []) if isinstance(item, dict)]
        if next_actions:
            action_wrap = tk.Frame(parent, bg="#f3f4f6")
            action_wrap.pack(fill="x", pady=(2, 0))
            for action in next_actions:
                label = str(action.get("label") or "继续").strip()
                if not label:
                    continue
                action_name = str(action.get("action") or "").strip()
                payload = dict(action)
                payload.pop("label", None)
                payload.pop("action", None)
                self._create_dialog_button(
                    action_wrap,
                    text=label,
                    command=lambda action_name=action_name, payload=payload: self._handle_action_click(action_name, payload),
                    bg="#ffffff" if action_name == "dialog_show_more_entities" else "#f9fafb",
                    fg="#111827",
                    activebackground="#f3f4f6",
                    anchor="center",
                ).pack(fill="x", pady=(0, 8))

    def _render_role_choices(self, parent, view_model):  # pragma: no cover
        role_choices = [item for item in (view_model.get("role_choices") or []) if isinstance(item, dict)]
        if not role_choices:
            return
        self._render_section_title(parent, "Agent 选择面板", "先定任务，再选一个执行角色继续。")
        panel = tk.Frame(
            parent,
            bg="#0f172a",
            bd=1,
            relief="solid",
            padx=12,
            pady=12,
            highlightthickness=1,
            highlightbackground="#1d4ed8",
            highlightcolor="#1d4ed8",
        )
        panel.pack(fill="x", pady=(0, 8))
        panel_top = tk.Frame(panel, bg="#0f172a")
        panel_top.pack(fill="x")
        tk.Label(
            panel_top,
            text="AGENT GRID",
            bg="#0f172a",
            fg="#93c5fd",
            font=("Microsoft YaHei UI", 8, "bold"),
            anchor="w",
        ).pack(side="left")
        tk.Label(
            panel_top,
            text="已连接 %s 个角色" % len(role_choices),
            bg="#1f2937",
            fg="#e5e7eb",
            font=("Microsoft YaHei UI", 8),
            padx=8,
            pady=2,
        ).pack(side="right")
        tk.Label(
            panel,
            text="选择一个 Agent 作为当前执行器。不同角色会给出不同摘要、下一步和跳转目标。",
            bg="#0f172a",
            fg="#cbd5e1",
            font=("Microsoft YaHei UI", 8),
            anchor="w",
            justify="left",
            wraplength=350,
        ).pack(fill="x", pady=(8, 0))

        grid = tk.Frame(panel, bg="#0f172a")
        grid.pack(fill="x", pady=(12, 0))
        for role in role_choices:
            selected = bool(role.get("selected"))
            role_style = self._role_style(role.get("role_id"), selected=selected)
            card = tk.Frame(
                grid,
                bg="#111827" if not selected else "#0b1220",
                bd=1,
                relief="solid",
                padx=12,
                pady=10,
                highlightthickness=1,
                highlightbackground=str(role_style.get("border") or ("#60a5fa" if selected else "#334155")),
                highlightcolor=str(role_style.get("border") or ("#60a5fa" if selected else "#334155")),
            )
            card.pack(fill="x", pady=(0, 8))
            heading = tk.Frame(card, bg="#111827" if not selected else "#0b1220")
            heading.pack(fill="x")
            tk.Label(
                heading,
                text="AGENT" if not selected else "ACTIVE AGENT",
                bg="#1f2937" if not selected else "#1d4ed8",
                fg="#e5e7eb",
                font=("Microsoft YaHei UI", 8, "bold"),
                padx=7,
                pady=2,
                anchor="w",
            ).pack(side="left")
            tk.Label(
                heading,
                text=str(role.get("title") or "当前角色"),
                bg="#111827" if not selected else "#0b1220",
                fg="#ffffff",
                font=("Microsoft YaHei UI", 10, "bold"),
                anchor="w",
            ).pack(side="left", fill="x", expand=True, padx=(8, 0))
            tk.Label(
                heading,
                text=str(role_style.get("badge") or ("当前角色" if selected else "可选择")),
                bg="#1d4ed8" if selected else "#0f172a",
                fg="#ffffff" if selected else "#cbd5e1",
                font=("Microsoft YaHei UI", 8),
                padx=8,
                pady=2,
            ).pack(side="right")
            subtitle = str(role.get("subtitle") or "").strip()
            if subtitle:
                tk.Label(
                    card,
                    text=subtitle,
                    bg="#111827" if not selected else "#0b1220",
                    fg="#cbd5e1",
                    font=("Microsoft YaHei UI", 8),
                    anchor="w",
                    justify="left",
                    wraplength=350,
                ).pack(fill="x", pady=(6, 0))
            tag_row = tk.Frame(card, bg="#111827" if not selected else "#0b1220")
            tag_row.pack(fill="x", pady=(8, 0))
            tk.Label(
                tag_row,
                text="执行器",
                bg="#172554",
                fg="#bfdbfe",
                font=("Microsoft YaHei UI", 8),
                padx=8,
                pady=2,
            ).pack(side="left", padx=(0, 6))
            tk.Label(
                tag_row,
                text="可切换",
                bg="#1f2937" if not selected else "#334155",
                fg="#e5e7eb",
                font=("Microsoft YaHei UI", 8),
                padx=8,
                pady=2,
            ).pack(side="left")
            action_row = tk.Frame(card, bg="#111827" if not selected else "#0b1220")
            action_row.pack(fill="x", pady=(10, 0))
            tk.Label(
                action_row,
                text="当前激活" if selected else "切换到这个 Agent",
                bg="#1d4ed8" if selected else "#f3f4f6",
                fg="#ffffff" if selected else "#111827",
                font=("Microsoft YaHei UI", 8, "bold"),
                padx=8,
                pady=2,
            ).pack(side="left")
            self._create_dialog_button(
                action_row,
                text="选择 %s" % str(role.get("title") or "这个角色"),
                command=lambda role_id=role.get("role_id"): self._handle_action_click("dialog_select_role", {"role_id": role_id}),
                bg=str(role_style.get("button_bg") or ("#1d4ed8" if selected else "#f8fafc")),
                fg=str(role_style.get("button_fg") or ("#ffffff" if selected else "#111827")),
                activebackground="#1e40af" if selected else "#e5e7eb",
                activeforeground=str(role_style.get("button_fg") or ("#ffffff" if selected else "#111827")),
                anchor="center",
            ).pack(side="right")

    def _render_tool_actions(self, parent, view_model):  # pragma: no cover
        tool_actions = [item for item in (view_model.get("tool_actions") or []) if isinstance(item, dict)]
        if not tool_actions:
            return
        self._render_section_title(parent, "工具区", "其他功能都收在这里，优先级低于计划主线。")
        for tool in tool_actions:
            row = tk.Frame(parent, bg="#f9fafb", bd=1, relief="solid", padx=12, pady=10, highlightthickness=1, highlightbackground="#e5e7eb", highlightcolor="#e5e7eb")
            row.pack(fill="x", pady=(0, 8))
            text_wrap = tk.Frame(row, bg="#f9fafb")
            text_wrap.pack(side="left", fill="both", expand=True)
            tk.Label(
                text_wrap,
                text=str(tool.get("label") or "工具"),
                bg="#f9fafb",
                fg="#374151",
                font=("Microsoft YaHei UI", 9, "bold"),
                anchor="w",
            ).pack(fill="x")
            description = str(tool.get("description") or "").strip()
            if description:
                tk.Label(
                    text_wrap,
                    text=description,
                    bg="#f9fafb",
                    fg="#6b7280",
                    font=("Microsoft YaHei UI", 8),
                    anchor="w",
                    justify="left",
                    wraplength=240,
                ).pack(fill="x", pady=(4, 0))
            self._create_dialog_button(
                row,
                text="打开",
                command=lambda tool_id=tool.get("tool_id"): self._handle_action_click("dialog_open_tool", {"tool_id": tool_id}),
                bg="#ffffff",
                fg="#374151",
                activebackground="#f3f4f6",
                anchor="center",
            ).pack(side="right", padx=(10, 0))

    def _render_message_thread(self, parent, messages):  # pragma: no cover
        self._render_section_title(parent, "消息区", "计划摘要会先出现，深度内容再跳到完整页面。")
        if not messages:
            card = tk.Frame(parent, bg="#ffffff", bd=1, relief="solid", padx=12, pady=10)
            card.pack(fill="x")
            tk.Label(
                card,
                text="选择一个知识点或直接提问后，这里会显示摘要和下一步动作。",
                bg="#ffffff",
                fg="#6b7280",
                font=("Microsoft YaHei UI", 9),
                anchor="w",
                justify="left",
                wraplength=350,
            ).pack(fill="x")
            return
        for message in messages:
            self._render_dialog_message(parent, message)

    def _render_dialog_message(self, parent, message):  # pragma: no cover
        role = str(message.get("role") or "assistant")
        message_type = str(message.get("message_type") or "text")
        bg = "#ffffff"
        title_fg = "#111827"
        accent = "#f3f4f6"
        border = "#e5e7eb"
        if role == "user":
            bg = "#eff6ff"
            accent = "#dbeafe"
            title_fg = "#1d4ed8"
            border = "#bfdbfe"
        elif role == "system":
            bg = "#fffbeb"
            accent = "#fde68a"
            title_fg = "#92400e"
            border = "#fde68a"
        elif message_type == "role_summary":
            bg = "#f8fafc"
            accent = "#dbeafe"
            title_fg = "#1e3a8a"
            border = "#bfdbfe"
        card = tk.Frame(parent, bg=bg, bd=1, relief="solid", padx=12, pady=10, highlightthickness=1, highlightbackground=border, highlightcolor=border)
        card.pack(fill="x", pady=(0, 8))
        top = tk.Frame(card, bg=bg)
        top.pack(fill="x")
        tk.Label(
            top,
            text=str(message.get("title") or "学习助手"),
            bg=bg,
            fg=title_fg,
            font=("Microsoft YaHei UI", 10, "bold"),
            anchor="w",
        ).pack(side="left", fill="x", expand=True)
        tk.Label(
            top,
            text={"user": "你", "assistant": "助手", "system": "系统"}.get(role, "消息"),
            bg=accent,
            fg=title_fg,
            font=("Microsoft YaHei UI", 8),
            padx=8,
            pady=2,
        ).pack(side="right")
        if message_type == "role_summary":
            tk.Label(
                card,
                text="摘要结果",
                bg=bg,
                fg="#2563eb",
                font=("Microsoft YaHei UI", 8, "bold"),
                anchor="w",
            ).pack(fill="x", pady=(6, 0))
        content = str(message.get("content") or "").strip()
        if content:
            tk.Label(
                card,
                text=content,
                bg=bg,
                fg="#374151",
                font=("Microsoft YaHei UI", 9),
                anchor="w",
                justify="left",
                wraplength=350,
            ).pack(fill="x", pady=(8, 0))
        choices = [item for item in (message.get("choices") or []) if isinstance(item, dict)]
        if choices and message_type == "choice_list":
            choices_wrap = tk.Frame(card, bg=bg)
            choices_wrap.pack(fill="x", pady=(10, 0))
            for choice in choices:
                kind_label = str(choice.get("kind_label") or "").strip()
                status_style = self._entity_status_style(choice.get("status"))
                label = str(choice.get("title") or choice.get("label") or kind_label or "选项")
                if kind_label:
                    label = "%s  [%s | %s]" % (
                        str(choice.get("title") or "当前内容"),
                        kind_label,
                        str(status_style.get("label") or "待确认"),
                    )
                self._create_dialog_button(
                    choices_wrap,
                    text=label,
                    command=lambda entity_id=choice.get("entity_id"): self._handle_action_click("dialog_select_entity", {"entity_id": entity_id}),
                    bg="#ffffff",
                    fg="#111827",
                    activebackground="#eff6ff",
                    anchor="w",
                ).pack(fill="x", pady=(0, 6))
        actions = [item for item in (message.get("actions") or []) if isinstance(item, dict)]
        if actions:
            action_wrap = tk.Frame(card, bg=bg)
            action_wrap.pack(fill="x", pady=(10, 0))
            for action in actions:
                action_name = str(action.get("action") or "").strip()
                label = str(action.get("label") or "继续").strip()
                payload = dict(action)
                payload.pop("label", None)
                payload.pop("action", None)
                button_bg = "#111827" if role != "system" else "#f59e0b"
                button_active_bg = "#1f2937" if role != "system" else "#d97706"
                if action_name == "dialog_back_home":
                    button_bg = "#f3f4f6"
                    button_active_bg = "#e5e7eb"
                self._create_dialog_button(
                    action_wrap,
                    text=label,
                    command=lambda action_name=action_name, payload=payload: self._handle_action_click(action_name, payload),
                    bg=button_bg,
                    fg="#ffffff" if button_bg != "#f3f4f6" else "#111827",
                    activebackground=button_active_bg,
                    activeforeground="#ffffff" if button_bg != "#f3f4f6" else "#111827",
                    anchor="center",
                ).pack(side="left", padx=(0, 8))

    def _handle_send_action(self, event=None):  # pragma: no cover
        question_entry = self._dialog_widgets.get("question_entry")
        if question_entry is None:
            return "break"
        question = str(question_entry.get() or "").strip()
        if not question:
            with self._state_lock:
                self._dialog_status = "请输入问题后再发送。"
            self._command_queue.put(("refresh", None))
            return "break"
        with self._state_lock:
            self._dialog_status = "正在生成回答，请稍候。"
            self._dialog_scroll_target = 1.0
        question_entry.delete(0, "end")
        self._command_queue.put(("refresh", None))
        self._handle_action_click("assistant_ask", {"question": question})
        return "break"

    def _consume_action_result(self, result):
        if not isinstance(result, dict):
            return
        action = str(result.get("action") or "").strip()
        ok = bool(result.get("ok"))
        if not ok:
            message = str(result.get("message") or "操作失败。").strip()
            with self._state_lock:
                self._dialog_status = message
            title = "发送失败" if action == "assistant_ask" else "操作失败"
            self._append_dialog_message("system", title, message, message_type="system_notice")
            return

        message = str(result.get("message") or "").strip()
        view_model = result.get("view_model") if isinstance(result.get("view_model"), dict) else None
        if view_model is not None:
            status_override = None
            if action == "assistant_ask":
                status_override = "回答已更新。"
            elif message:
                status_override = message
            self._apply_dialog_view_model(view_model, status_override=status_override, scroll_to=1.0 if action == "assistant_ask" else 0.0)
        elif action == "assistant_practice":
            practice_payload = result.get("practice_payload") or {}
            with self._state_lock:
                self._dialog_status = message or "已生成练习。"
            self._append_dialog_message("assistant", "练习测验", self._format_practice_payload(practice_payload), message_type="role_summary")
        elif action == "assistant_ask":
            answer_contract = result.get("answer_contract") or {}
            with self._state_lock:
                self._dialog_status = "回答已更新。"
            self._append_dialog_message("assistant", "AI 回答", self._format_answer_contract(answer_contract), message_type="role_summary")
        elif message:
            with self._state_lock:
                self._dialog_status = message
            self._append_dialog_message("system", "提示", message, message_type="system_notice")

        href = str(result.get("href") or "").strip()
        if href:
            self._open_href(href)

    def _format_answer_contract(self, answer_contract):
        answer_contract = answer_contract if isinstance(answer_contract, dict) else {}
        card_point = str(answer_contract.get("card_point") or "暂无卡点").strip()
        explanation = str(answer_contract.get("explanation") or "暂无解释").strip()
        answer = str(answer_contract.get("answer") or "暂无答案").strip()
        resources = []
        for resource in answer_contract.get("resources") or []:
            if not isinstance(resource, dict):
                continue
            resources.append(str(resource.get("title") or resource.get("target") or resource.get("type") or "资源"))
        resource_text = "、".join(resources[:4]) if resources else "暂无可点击资源"
        return "卡点：%s\n\n解释：%s\n\n答案：%s\n\n资源：%s" % (card_point, explanation, answer, resource_text)

    def _format_practice_payload(self, practice_payload):
        practice_payload = practice_payload if isinstance(practice_payload, dict) else {}
        knowledge_point = practice_payload.get("knowledge_point") if isinstance(practice_payload.get("knowledge_point"), dict) else {}
        title = str(knowledge_point.get("title") or "当前知识点").strip()
        questions = [item for item in (practice_payload.get("questions") or []) if isinstance(item, dict)]
        lines = ["知识点：%s" % title, "已生成 %s 道题。" % len(questions)]
        for index, question in enumerate(questions[:3], start=1):
            stem = str(question.get("stem") or "未命名题目").strip()
            lines.append("")
            lines.append("%s. %s" % (index, stem))
            options = [option for option in (question.get("options") or []) if isinstance(option, dict)]
            for option in options[:4]:
                lines.append("  %s. %s" % (str(option.get("key") or "").strip(), str(option.get("text") or "").strip()))
        if len(questions) > 3:
            lines.append("")
            lines.append("其余题目可继续在后续页面或下一轮交互中查看。")
        return "\n".join(lines)

    def _open_href(self, href):
        target = str(href or "").strip()
        if not target:
            return
        if target.startswith("/"):
            target = "%s%s" % (self._server_base_url.rstrip("/"), target)

        def run_open():
            try:
                webbrowser.open(target)
            except Exception:
                with self._state_lock:
                    self._dialog_status = "页面打开失败：%s" % target
                self._command_queue.put(("refresh", None))

        threading.Thread(target=run_open, daemon=True).start()


def _run_overlay_selfcheck():
    controller = OverlayController(ui_enabled=True)
    print("selfcheck_start", controller.start(), repr(controller._start_error))
    time.sleep(1.0)
    controller._toggle_dialog()
    print("selfcheck_toggled")
    time.sleep(3.0)
    controller.stop()
    time.sleep(1.0)
    print("selfcheck_stopped")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="overlay selfcheck")
    parser.add_argument("--selfcheck", action="store_true", help="run non-interactive overlay selfcheck")
    args = parser.parse_args()
    if args.selfcheck:
        _run_overlay_selfcheck()


