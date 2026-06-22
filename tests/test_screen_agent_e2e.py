import io
import json
import tempfile
import unittest
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from screen_agent import orchestrator, server, service
from screen_agent.overlay import OverlayController, build_overlay_items


class DummyOverlayController(object):
    def __init__(self):
        self.actions = []

    def set_on_select(self, on_select):
        self.on_select = on_select

    def set_selected(self, block_id=None, mapping_item_id=None):
        self.actions.append(("set_selected", {"block_id": block_id, "mapping_item_id": mapping_item_id}))

    def clear(self):
        self.actions.append(("clear", None))

    def show_payload(self, payload):
        self.actions.append(("show_payload", payload))


class ScreenAgentEndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._server = ThreadingHTTPServer(("127.0.0.1", 0), server.ScreenAgentHandler)
        cls._server_thread = threading.Thread(target=cls._server.serve_forever, daemon=True)
        cls._server_thread.start()
        cls._server_port = cls._server.server_address[1]
        time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "_server"):
            cls._server.shutdown()
            cls._server.server_close()
        if hasattr(cls, "_server_thread"):
            cls._server_thread.join(timeout=5)

    def _server_url(self, path):
        return "http://127.0.0.1:%s%s" % (self._server_port, path)

    def test_capture_to_mapping_to_preview_end_to_end(self):
        capture_payload = {
            "capture_id": "cap_e2e_001",
            "title": "模块2验收样例",
            "url": "http://example.com",
            "summary": "端到端验收",
            "page_type": "article",
            "window_type": "browser",
            "viewport": {"width": 1280, "height": 720, "desktop_offset_x": 100, "desktop_offset_y": 80},
            "blocks": [
                {
                    "id": "b1",
                    "type": "ocr_text",
                    "text": "for 循环基础",
                    "bbox": [10, 20, 140, 44],
                    "confidence": 0.96,
                },
                {
                    "id": "b2",
                    "type": "ocr_text",
                    "text": "完全无关文本",
                    "bbox": [200, 20, 160, 44],
                    "confidence": 0.93,
                },
            ],
        }

        with tempfile.TemporaryDirectory() as tmp_dir:
            catalog_path = Path(tmp_dir) / "topic_catalog.json"
            catalog = [
                {
                    "id": "topic_101",
                    "title": "for 循环基础",
                    "anchors": ["for", "循环"],
                    "prerequisites": [],
                    "related_topics": [],
                    "resource_targets": [{"type": "topic", "target": "topic_101"}],
                },
                {
                    "id": "topic_999",
                    "title": "候选样例",
                    "anchors": ["无关"],
                    "prerequisites": [],
                    "related_topics": [],
                    "resource_targets": [{"type": "topic", "target": "topic_999"}],
                },
            ]
            catalog_path.write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")

            with patch.object(service, "TOPIC_CATALOG_PATH", catalog_path):
                mapping_payload = service.build_knowledge_mapping_payload(capture_payload)

        self.assertTrue(str(mapping_payload["capture_id"]).startswith("cap_"))
        self.assertEqual(len(mapping_payload["items"]), 2)
        self.assertEqual(mapping_payload["items"][0]["match_status"], "matched")
        self.assertIsNotNone(mapping_payload["items"][0]["matched_topic"])
        self.assertEqual(mapping_payload["items"][0]["matched_topic"]["id"], "topic_101")
        self.assertTrue(mapping_payload["items"][0]["mapping_item_id"])

        overlay_items = build_overlay_items(
            {
                "viewport": capture_payload["viewport"],
                "blocks": capture_payload["blocks"],
                "knowledge_mapping": mapping_payload,
            }
        )
        self.assertEqual(len(overlay_items), 2)
        self.assertEqual(overlay_items[0]["block_id"], "b1")
        self.assertEqual(overlay_items[0]["match_status"], "matched")
        self.assertEqual(overlay_items[0]["bbox"], [110, 100, 140, 44])

        response_payload = server._build_capture_response_payload(
            {
                **capture_payload,
                "knowledge_mapping": mapping_payload,
            }
        )
        self.assertIn("ui_contract", response_payload)
        self.assertIn("answer_contract", response_payload)
        self.assertIn("assistant_panel", response_payload)
        self.assertIn("learning_entities", response_payload)
        self.assertEqual(response_payload["ui_contract"]["counts"]["blocks"], 2)
        self.assertGreaterEqual(response_payload["ui_contract"]["counts"]["learning_entities"], 1)
        self.assertGreaterEqual(response_payload["ui_contract"]["counts"]["matched"], 1)
        self.assertEqual(
            response_payload["ui_contract"]["counts"]["matched"]
            + response_payload["ui_contract"]["counts"]["candidate"]
            + response_payload["ui_contract"]["counts"]["unmatched"],
            2,
        )
        self.assertEqual(response_payload["ui_contract"]["capture_id"], capture_payload["capture_id"])

        html = server._build_preview_html(
            {
                **capture_payload,
                "knowledge_mapping": mapping_payload,
                "ui_contract": response_payload["ui_contract"],
            }
        )
        self.assertIn("Knowledge Mapping", html)
        self.assertIn("先解释再给答案", html)
        self.assertIn('id="answerContractData"', html)
        self.assertIn("卡点", html)
        self.assertIn("Edit Selected Mapping", html)
        self.assertIn("screen-agent-ui-change", html)
        self.assertIn("download-mapping", html)
        self.assertIn('href="/answer"', html)
        self.assertIn("resource-link", html)
        self.assertIn('/resource/topic/topic_101', html)
        self.assertIn("多 Agent AI 助手", html)
        self.assertIn("assistantAgentContent", html)
        self.assertIn("assistantPanelData", html)
        self.assertIn("assistantPracticeSubmit", html)
        self.assertIn("assistantPracticeResult", html)
        self.assertIn("assistant_practice_", html)
        self.assertIn("buildAssistantPracticePanel", html)

    def test_capture_selection_syncs_entity_and_agent_to_orchestrator(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            state_path = Path(tmp_dir) / "agent_orchestrator_state.json"
            log_path = Path(tmp_dir) / "agent_orchestrator_log.jsonl"
            capture = {
                "capture_id": "cap_selection_sync_001",
                "title": "for 寰幆鍩虹",
                "summary": "for 寰幆鍩虹",
                "timestamp": "2026-06-15T10:00:00+08:00",
                "blocks": [{"id": "b1", "text": "for 寰幆鍩虹", "bbox": [0, 0, 20, 20], "source": "ocr"}],
                "knowledge_mapping": {
                    "capture_id": "cap_selection_sync_001",
                    "items": [
                        {
                            "block_id": "b1",
                            "mapping_item_id": "m1",
                            "match_status": "matched",
                            "text": "for 寰幆鍩虹",
                            "source_type": "ocr",
                            "ai_score": 0.91,
                            "matched_topic": {"id": "topic_101", "title": "for 寰幆鍩虹"},
                            "resource_targets": [{"type": "topic", "target": "topic_101"}],
                        }
                    ],
                },
            }

            with patch.object(orchestrator, "ORCHESTRATOR_STATE_PATH", state_path):
                with patch.object(orchestrator, "ORCHESTRATOR_LOG_PATH", log_path):
                    with patch.object(orchestrator, "ORCHESTRATOR_LOCK", service.threading.Lock()):
                        started = orchestrator.start_session(capture)
                        server.CAPTURE_CACHE["payload"] = {
                            **capture,
                            "orchestrator_session_id": started["session_id"],
                            "learning_entities": started["learning_entities"],
                        }
                        entity_id = started["learning_entities"][0]["entity_id"]

                        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
                        captured = {}
                        body = json.dumps(
                            {
                                "selected_block_id": "b1",
                                "selected_mapping_item_id": "m1",
                                "selected_entity_id": entity_id,
                                "selected_agent_id": "qa_agent",
                            },
                            ensure_ascii=False,
                        ).encode("utf-8")
                        handler.path = "/capture/selection"
                        handler.command = "POST"
                        handler.headers = {"Content-Length": str(len(body))}
                        handler.rfile = io.BytesIO(body)
                        handler._send_json = lambda status, payload: captured.update({"status": status, "payload": payload})
                        handler.send_response = lambda status: captured.update({"response_status": status})
                        handler.send_header = lambda *args, **kwargs: None
                        handler.end_headers = lambda: None
                        handler.wfile = io.BytesIO()

                        handler.do_POST()
                        state = orchestrator.get_session(started["session_id"])

        self.assertEqual(captured["status"], 200)
        self.assertTrue(captured["payload"]["ok"])
        self.assertEqual(captured["payload"]["selected_entity_id"], entity_id)
        self.assertEqual(captured["payload"]["selected_agent_id"], "qa_agent")
        self.assertTrue(state["ok"])
        self.assertEqual(state["selected_entity_id"], entity_id)
        self.assertEqual(state["selected_agent_id"], "qa_agent")

    def test_mapping_edit_roundtrip_persists_normalized_values(self):
        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {}

        def fake_send_response(status):
            captured["status"] = status

        def fake_send_header(*args, **kwargs):
            return None

        def fake_end_headers():
            return None

        class DummyRfile:
            def __init__(self, data):
                self._data = data
                self._offset = 0

            def read(self, size=-1):
                if size < 0:
                    size = len(self._data) - self._offset
                chunk = self._data[self._offset:self._offset + size]
                self._offset += len(chunk)
                return chunk

        server.CAPTURE_CACHE["payload"] = {
            "capture_id": "cap_edit_e2e_001",
            "blocks": [{"id": "b1", "type": "paragraph", "text": "hello", "bbox": [0, 0, 10, 10], "confidence": 1.0}],
            "knowledge_mapping": {
                "capture_id": "cap_edit_e2e_001",
                "items": [
                    {
                        "block_id": "b1",
                        "mapping_item_id": "m1",
                        "match_status": "unmatched",
                        "text": "hello",
                    }
                ],
            },
        }

        body = {
            "blocks": [{"id": "b1", "type": "paragraph", "text": "hello", "bbox": [0, 0, 10, 10], "confidence": 1.0}],
            "mapping_edits": [
                {
                    "item_index": "0",
                    "match_status": "candidate",
                    "matched_topic": {"id": "topic_101", "title": "for 循环基础"},
                    "rule_score": "0.25",
                    "ai_score": "0.67",
                    "match_reason": "人工确认候选",
                    "resource_targets": [{"type": "topic", "target": "topic_101"}],
                }
            ],
        }

        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        handler.rfile = DummyRfile(raw)
        handler.headers = {"Content-Length": str(len(raw))}
        handler.path = "/capture/confirm"
        handler.command = "POST"
        handler._send_json = lambda status, payload: captured.update({"status": status, "payload": payload})
        handler.send_response = fake_send_response
        handler.send_header = fake_send_header
        handler.end_headers = fake_end_headers
        handler.wfile = io.BytesIO()

        handler.do_POST()

        self.assertEqual(captured["status"], 200)
        self.assertTrue(captured["payload"]["ok"])
        self.assertEqual(captured["payload"]["saved"], 1)
        self.assertEqual(server.CAPTURE_CACHE["payload"]["mapping_edits"][0]["match_status"], "candidate")
        self.assertEqual(server.CAPTURE_CACHE["payload"]["mapping_edits"][0]["matched_topic"]["id"], "topic_101")
        self.assertEqual(server.CAPTURE_CACHE["payload"]["mapping_edits"][0]["rule_score"], 0.25)
        self.assertEqual(server.CAPTURE_CACHE["payload"]["mapping_edits"][0]["ai_score"], 0.67)
        self.assertEqual(server.CAPTURE_CACHE["payload"]["mapping_edits"][0]["match_reason"], "人工确认候选")

    def test_confirm_save_persists_mapping_edits_to_json_and_refresh_view(self):
        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {}
        saved_records = []

        def fake_send_response(status):
            captured["status"] = status

        def fake_send_header(*args, **kwargs):
            return None

        def fake_end_headers():
            return None

        class DummyRfile:
            def __init__(self, data):
                self._data = data
                self._offset = 0

            def read(self, size=-1):
                if size < 0:
                    size = len(self._data) - self._offset
                chunk = self._data[self._offset:self._offset + size]
                self._offset += len(chunk)
                return chunk

        def clone_payload(payload):
            return json.loads(json.dumps(payload, ensure_ascii=False))

        server.CAPTURE_CACHE["payload"] = {
            "capture_id": "cap_edit_refresh_001",
            "title": "Edit Sample",
            "url": "http://example.com/edit",
            "summary": "edit sample",
            "timestamp": "2026-06-11T11:00:00+08:00",
            "page_type": "article",
            "window_type": "browser",
            "viewport": {"width": 120, "height": 80},
            "blocks": [{"id": "b1", "type": "paragraph", "text": "hello", "bbox": [0, 0, 10, 10], "confidence": 1.0}],
            "knowledge_mapping": {
                "capture_id": "cap_edit_refresh_001",
                "items": [
                    {
                        "block_id": "b1",
                        "mapping_item_id": "m1",
                        "match_status": "unmatched",
                        "text": "hello",
                        "source_type": "ocr",
                    }
                ],
            },
        }

        body = {
            "blocks": [{"id": "b1", "type": "paragraph", "text": "hello", "bbox": [0, 0, 10, 10], "confidence": 1.0}],
            "mapping_edits": [
                {
                    "item_index": "0",
                    "match_status": "matched",
                    "matched_topic": {"id": "topic_101"},
                    "rule_score": "0.88",
                    "ai_score": "0.91",
                    "match_reason": "manual override",
                    "resource_targets": [{"type": "topic", "target": "topic_101"}],
                }
            ],
        }

        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        handler.rfile = DummyRfile(raw)
        handler.headers = {"Content-Length": str(len(raw))}
        handler.path = "/capture/confirm"
        handler.command = "POST"
        handler._send_json = lambda status, payload: captured.update({"status": status, "payload": payload})
        handler.send_response = fake_send_response
        handler.send_header = fake_send_header
        handler.end_headers = fake_end_headers
        handler.wfile = io.BytesIO()

        def fake_save_json(path, payload):
            saved_records.append((str(path), clone_payload(payload)))

        with tempfile.TemporaryDirectory() as tmp_dir:
            catalog_path = Path(tmp_dir) / "topic_catalog.json"
            catalog_path.write_text(
                json.dumps(
                    [
                        {
                            "id": "topic_101",
                            "title": "for loop basics",
                            "anchors": ["for", "loop"],
                            "prerequisites": [],
                            "related_topics": [],
                            "resource_targets": [{"type": "topic", "target": "topic_101"}],
                        }
                    ],
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            with patch.object(service, "TOPIC_CATALOG_PATH", catalog_path):
                with patch.object(server, "save_json", side_effect=fake_save_json):
                    handler.do_POST()

        self.assertEqual(captured["status"], 200)
        self.assertTrue(captured["payload"]["ok"])
        self.assertEqual(len(saved_records), 2)
        self.assertTrue(saved_records[0][0].endswith("latest_capture.json"))
        self.assertTrue(saved_records[1][0].endswith(".json"))

        cached_payload = server.CAPTURE_CACHE["payload"]
        cached_item = cached_payload["knowledge_mapping"]["items"][0]
        self.assertEqual(cached_item["match_status"], "matched")
        self.assertEqual(cached_item["matched_topic"]["id"], "topic_101")
        self.assertEqual(cached_item["matched_topic"]["title"], "for loop basics")
        self.assertEqual(cached_item["rule_score"], 0.88)
        self.assertEqual(cached_item["ai_score"], 0.91)
        self.assertEqual(cached_item["match_reason"], "manual override")
        self.assertEqual(cached_item["resource_targets"][0]["target"], "topic_101")

        latest_capture_payload = saved_records[0][1]
        latest_item = latest_capture_payload["knowledge_mapping"]["items"][0]
        self.assertEqual(latest_item["matched_topic"]["title"], "for loop basics")
        self.assertEqual(latest_item["match_reason"], "manual override")

        mapping_json_payload = saved_records[1][1]
        mapping_item = mapping_json_payload["items"][0]
        self.assertEqual(mapping_item["match_status"], "matched")
        self.assertEqual(mapping_item["matched_topic"]["id"], "topic_101")
        self.assertEqual(mapping_item["matched_topic"]["title"], "for loop basics")

        refreshed_payload = server._get_cached_capture_payload()
        refreshed_response = server._build_capture_response_payload(refreshed_payload)
        refreshed_html = server._build_preview_html(
            {
                **refreshed_payload,
                "ui_contract": refreshed_response["ui_contract"],
            }
        )
        self.assertIn("for loop basics", refreshed_html)
        self.assertIn("manual override", refreshed_html)
        self.assertIn("topic_101", refreshed_html)

    def test_resource_detail_route_renders_resource_page(self):
        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {}

        def fake_send_response(status):
            captured["status"] = status

        def fake_send_header(*args, **kwargs):
            return None

        def fake_end_headers():
            return None

        def fake_send_html(status, html):
            captured["status"] = status
            captured["html"] = html

        handler.path = "/resource/topic/topic_101"
        handler.command = "GET"
        handler.send_response = fake_send_response
        handler.send_header = fake_send_header
        handler.end_headers = fake_end_headers
        handler._send_html = fake_send_html
        handler.wfile = io.BytesIO()

        handler.do_GET()

        self.assertEqual(captured["status"], 200)
        self.assertIn("Resource Detail", captured["html"])
        self.assertIn("topic", captured["html"])
        self.assertIn("topic_101", captured["html"])
        self.assertIn('/capture/preview', captured["html"])

    def test_resource_detail_route_renders_generic_resource_page(self):
        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {}

        def fake_send_response(status):
            captured["status"] = status

        def fake_send_header(*args, **kwargs):
            return None

        def fake_end_headers():
            return None

        def fake_send_html(status, html):
            captured["status"] = status
            captured["html"] = html

        handler.path = "/resource/note/note_123"
        handler.command = "GET"
        handler.send_response = fake_send_response
        handler.send_header = fake_send_header
        handler.end_headers = fake_end_headers
        handler._send_html = fake_send_html
        handler.wfile = io.BytesIO()

        handler.do_GET()

        self.assertEqual(captured["status"], 200)
        self.assertIn("Resource Detail", captured["html"])
        self.assertIn("note", captured["html"])
        self.assertIn("note_123", captured["html"])
        self.assertIn('/capture/preview', captured["html"])
        self.assertGreaterEqual(captured["html"].count('href="/capture/preview"'), 2)
        self.assertIn('href="/capture/download"', captured["html"])
        self.assertIn("下载当前映射 JSON", captured["html"])

    def test_capture_download_route_returns_json_attachment(self):
        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {}

        def fake_send_response(status):
            captured["status"] = status

        def fake_send_header(name, value):
            headers = captured.setdefault("headers", {})
            headers[name] = value

        def fake_end_headers():
            return None

        handler.path = "/capture/download"
        handler.command = "GET"
        handler.send_response = fake_send_response
        handler.send_header = fake_send_header
        handler.end_headers = fake_end_headers
        handler.wfile = io.BytesIO()

        server.CAPTURE_CACHE["payload"] = {
            "capture_id": "cap_download_001",
            "title": "Download Sample",
            "url": "http://example.com/download",
            "summary": "download sample",
            "timestamp": "2026-06-11T12:00:00+08:00",
            "blocks": [
                {"id": "b1", "type": "paragraph", "text": "hello", "bbox": [0, 0, 10, 10], "confidence": 1.0}
            ],
            "knowledge_mapping": {
                "capture_id": "cap_download_001",
                "items": [
                    {"match_status": "matched", "text": "hello"}
                ],
            },
        }

        handler.do_GET()

        body = json.loads(handler.wfile.getvalue().decode("utf-8"))
        self.assertEqual(captured["status"], 200)
        self.assertIn("Content-Disposition", captured["headers"])
        self.assertIn("cap_download_001.json", captured["headers"]["Content-Disposition"])
        self.assertEqual(body["capture_id"], "cap_download_001")
        self.assertIn("items", body)
        self.assertEqual(body["items"][0]["match_status"], "matched")

    def test_capture_download_route_keeps_item_order_from_mapping_payload(self):
        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {}

        def fake_send_response(status):
            captured["status"] = status

        def fake_send_header(name, value):
            headers = captured.setdefault("headers", {})
            headers[name] = value

        def fake_end_headers():
            return None

        handler.path = "/capture/download"
        handler.command = "GET"
        handler.send_response = fake_send_response
        handler.send_header = fake_send_header
        handler.end_headers = fake_end_headers
        handler.wfile = io.BytesIO()

        server.CAPTURE_CACHE["payload"] = {
            "capture_id": "cap_download_order_001",
            "title": "Download Order Sample",
            "url": "http://example.com/download-order",
            "summary": "download order sample",
            "timestamp": "2026-06-11T12:05:00+08:00",
            "blocks": [
                {"id": "b1", "type": "paragraph", "text": "first", "bbox": [0, 0, 10, 10], "confidence": 1.0},
                {"id": "b2", "type": "paragraph", "text": "second", "bbox": [0, 20, 10, 10], "confidence": 1.0},
            ],
            "knowledge_mapping": {
                "capture_id": "cap_download_order_001",
                "items": [
                    {"match_status": "matched", "text": "first"},
                    {"match_status": "candidate", "text": "second"},
                ],
            },
        }

        handler.do_GET()

        body = json.loads(handler.wfile.getvalue().decode("utf-8"))
        self.assertEqual(captured["status"], 200)
        self.assertEqual(body["capture_id"], "cap_download_order_001")
        self.assertEqual([item["text"] for item in body["items"]], ["first", "second"])
        self.assertEqual([item["match_status"] for item in body["items"]], ["matched", "candidate"])

    def test_capture_download_route_keeps_capture_id_and_resource_markers_consistent(self):
        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {}

        def fake_send_response(status):
            captured["status"] = status

        def fake_send_header(name, value):
            headers = captured.setdefault("headers", {})
            headers[name] = value

        def fake_end_headers():
            return None

        handler.path = "/capture/download"
        handler.command = "GET"
        handler.send_response = fake_send_response
        handler.send_header = fake_send_header
        handler.end_headers = fake_end_headers
        handler.wfile = io.BytesIO()

        server.CAPTURE_CACHE["payload"] = {
            "capture_id": "cap_resource_consistency_001",
            "title": "Consistency Sample",
            "url": "http://example.com/consistency",
            "summary": "consistency sample",
            "timestamp": "2026-06-11T12:10:00+08:00",
            "blocks": [
                {"id": "b1", "type": "paragraph", "text": "resource", "bbox": [0, 0, 10, 10], "confidence": 1.0}
            ],
            "knowledge_mapping": {
                "capture_id": "cap_resource_consistency_001",
                "items": [
                    {"match_status": "matched", "text": "resource", "resource_targets": [{"type": "note", "target": "note_123"}]}
                ],
            },
        }

        handler.do_GET()

        body = json.loads(handler.wfile.getvalue().decode("utf-8"))
        self.assertEqual(captured["status"], 200)
        self.assertEqual(body["capture_id"], "cap_resource_consistency_001")
        self.assertEqual(body["items"][0]["resource_targets"][0]["type"], "note")
        self.assertEqual(body["items"][0]["resource_targets"][0]["target"], "note_123")

    def test_resource_detail_page_links_to_matching_download_file(self):
        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {}

        def fake_send_response(status):
            captured["status"] = status

        def fake_send_header(*args, **kwargs):
            return None

        def fake_end_headers():
            return None

        def fake_send_html(status, html):
            captured["status"] = status
            captured["html"] = html

        handler.path = "/resource/note/note_123"
        handler.command = "GET"
        handler.send_response = fake_send_response
        handler.send_header = fake_send_header
        handler.end_headers = fake_end_headers
        handler._send_html = fake_send_html
        handler.wfile = io.BytesIO()

        handler.do_GET()

        self.assertEqual(captured["status"], 200)
        self.assertIn('href="/capture/download"', captured["html"])
        self.assertIn("下载当前映射 JSON", captured["html"])
        self.assertIn('href="/capture/preview"', captured["html"])

    def test_resource_detail_page_download_button_works_in_browser(self):
        try:
            from playwright.sync_api import sync_playwright
        except ModuleNotFoundError:
            self.skipTest("playwright 未安装，跳过浏览器下载测试")

        server.CAPTURE_CACHE["payload"] = {
            "capture_id": "cap_browser_download_001",
            "title": "Browser Download Sample",
            "url": "http://example.com/browser-download",
            "summary": "browser download sample",
            "timestamp": "2026-06-11T12:20:00+08:00",
            "blocks": [
                {"id": "b1", "type": "paragraph", "text": "hello", "bbox": [0, 0, 10, 10], "confidence": 1.0}
            ],
            "knowledge_mapping": {
                "capture_id": "cap_browser_download_001",
                "items": [
                    {"match_status": "matched", "text": "hello"}
                ],
            },
        }

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(self._server_url("/resource/note/note_123"), wait_until="domcontentloaded")
            with page.expect_download() as download_info:
                page.get_by_role("link", name="下载当前映射 JSON").click()
            download = download_info.value
            download_path = Path(download.path())
            download_text = download_path.read_text(encoding="utf-8")
            browser.close()

        self.assertTrue(download.suggested_filename.endswith(".json"))
        self.assertIn("cap_browser_download_001", download.suggested_filename)
        downloaded_payload = json.loads(download_text)
        self.assertEqual(downloaded_payload["capture_id"], "cap_browser_download_001")
        self.assertIn("items", downloaded_payload)
        self.assertEqual(downloaded_payload["items"][0]["match_status"], "matched")

    def test_answer_entry_html_renders_ordered_sections_and_clickable_resources(self):
        answer_contract = {
            "status": "matched",
            "card_point": "你卡在循环条件",
            "explanation": "先解释原因",
            "answer": "再给答案",
            "resources": [
                {"title": "循环基础", "target": "topic_101", "type": "topic", "url": "/resource/topic/topic_101"},
                {"title": "循环文章", "target": "for-loop-basics", "type": "article", "url": "/resource/article/for-loop-basics"},
            ],
        }

        html = server._build_answer_entry_html(
            question="为什么 for 循环会这样",
            answer_contract=answer_contract,
        )

        self.assertIn('href="/resource/topic/topic_101"', html)
        self.assertIn('href="/resource/article/for-loop-basics"', html)
        self.assertIn("循环基础", html)
        self.assertIn("循环文章", html)
        result_section_start = html.find('<section class="result-card">')
        result_section_html = html[result_section_start:]
        self.assertLess(result_section_html.find('<p class="field-label">卡点</p>'), result_section_html.find('<p class="field-label">解释</p>'))
        self.assertLess(result_section_html.find('<p class="field-label">解释</p>'), result_section_html.find('<p class="field-label">答案</p>'))
        self.assertLess(result_section_html.find('<p class="field-label">答案</p>'), result_section_html.find('<p class="field-label">资源</p>'))

    def test_answer_entry_html_shows_fallback_when_resources_are_missing(self):
        answer_contract = {
            "status": "candidate",
            "card_point": "候选卡点",
            "explanation": "候选解释",
            "answer": "候选答案",
            "resources": [],
        }

        html = server._build_answer_entry_html(
            question="为什么 for 循环会这样",
            answer_contract=answer_contract,
        )

        self.assertIn("暂无可点击资源", html)
        self.assertNotIn('href="/resource/topic/', html)
        self.assertNotIn('href="/resource/article/', html)
        result_section_start = html.find('<section class="result-card">')
        result_section_html = html[result_section_start:]
        self.assertLess(result_section_html.find('<p class="field-label">卡点</p>'), result_section_html.find('<p class="field-label">解释</p>'))
        self.assertLess(result_section_html.find('<p class="field-label">解释</p>'), result_section_html.find('<p class="field-label">答案</p>'))
        self.assertLess(result_section_html.find('<p class="field-label">答案</p>'), result_section_html.find('<p class="field-label">资源</p>'))

    def test_answer_route_get_json_preserves_answer_contract_resources(self):
        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {}

        def fake_send_json(status, payload):
            captured["status"] = status
            captured["payload"] = payload

        handler.path = "/answer?format=json&question=%E4%B8%BA%E4%BB%80%E4%B9%88for%E5%BE%AA%E7%8E%AF"
        handler.command = "GET"
        handler.headers = {"Accept": "application/json"}
        handler._send_json = fake_send_json
        handler._send_html = lambda status, html: captured.update({"html_status": status, "html": html})
        handler.send_response = lambda status: captured.update({"response_status": status})
        handler.send_header = lambda *args, **kwargs: None
        handler.end_headers = lambda: None
        handler.wfile = io.BytesIO()

        with patch.object(
            server,
            "build_answer_contract_payload",
            return_value={
                "status": "matched",
                "output_order": ["card_point", "explanation", "answer", "resources"],
                "card_point": "你卡在循环条件",
                "explanation": "先解释原因",
                "answer": "再给答案",
                "resources": [{"title": "循环基础", "target": "topic_101", "type": "topic", "url": "/resource/topic/topic_101"}],
            },
        ):
            handler.do_GET()

        self.assertEqual(captured["status"], 200)
        self.assertTrue(captured["payload"]["ok"])
        self.assertEqual(captured["payload"]["answer_contract"]["status"], "matched")
        self.assertEqual(captured["payload"]["answer_contract"]["output_order"], ["card_point", "explanation", "answer", "resources"])
        self.assertEqual(captured["payload"]["answer_contract"]["resources"][0]["url"], "/resource/topic/topic_101")

    def test_answer_route_get_json_keeps_empty_resources_untouched(self):
        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {}

        def fake_send_json(status, payload):
            captured["status"] = status
            captured["payload"] = payload

        handler.path = "/answer?format=json&question=%E4%B8%BA%E4%BB%80%E4%B9%88for%E5%BE%AA%E7%8E%AF"
        handler.command = "GET"
        handler.headers = {"Accept": "application/json"}
        handler._send_json = fake_send_json
        handler._send_html = lambda status, html: captured.update({"html_status": status, "html": html})
        handler.send_response = lambda status: captured.update({"response_status": status})
        handler.send_header = lambda *args, **kwargs: None
        handler.end_headers = lambda: None
        handler.wfile = io.BytesIO()

        with patch.object(
            server,
            "build_answer_contract_payload",
            return_value={
                "status": "candidate",
                "output_order": ["card_point", "explanation", "answer", "resources"],
                "card_point": "候选卡点",
                "explanation": "候选解释",
                "answer": "候选答案",
                "resources": [],
            },
        ):
            handler.do_GET()

        self.assertEqual(captured["status"], 200)
        self.assertTrue(captured["payload"]["ok"])
        self.assertEqual(captured["payload"]["answer_contract"]["status"], "candidate")
        self.assertEqual(captured["payload"]["answer_contract"]["resources"], [])
        self.assertEqual(captured["payload"]["answer_contract"]["output_order"], ["card_point", "explanation", "answer", "resources"])

    def test_answer_empty_resources_html_and_json_remain_consistent(self):
        answer_contract = {
            "status": "candidate",
            "output_order": ["card_point", "explanation", "answer", "resources"],
            "card_point": "候选卡点",
            "explanation": "候选解释",
            "answer": "候选答案",
            "resources": [],
        }

        html = server._build_answer_entry_html(
            question="为什么 for 循环会这样",
            answer_contract=answer_contract,
        )
        self.assertIn("暂无可点击资源", html)
        self.assertNotIn('href="/resource/topic/', html)
        self.assertNotIn('href="/resource/article/', html)

        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {}

        def fake_send_json(status, payload):
            captured["status"] = status
            captured["payload"] = payload

        handler.path = "/answer?format=json&question=%E4%B8%BA%E4%BB%80%E4%B9%88for%E5%BE%AA%E7%8E%AF"
        handler.command = "GET"
        handler.headers = {"Accept": "application/json"}
        handler._send_json = fake_send_json
        handler._send_html = lambda status, html: captured.update({"html_status": status, "html": html})
        handler.send_response = lambda status: captured.update({"response_status": status})
        handler.send_header = lambda *args, **kwargs: None
        handler.end_headers = lambda: None
        handler.wfile = io.BytesIO()

        with patch.object(server, "build_answer_contract_payload", return_value=answer_contract):
            handler.do_GET()

        self.assertEqual(captured["status"], 200)
        self.assertTrue(captured["payload"]["ok"])
        self.assertEqual(captured["payload"]["answer_contract"]["resources"], [])
        self.assertEqual(captured["payload"]["answer_contract"]["output_order"], ["card_point", "explanation", "answer", "resources"])

    def test_answer_entry_html_disables_resource_items_without_target(self):
        answer_contract = {
            "status": "matched",
            "output_order": ["card_point", "explanation", "answer", "resources"],
            "card_point": "卡点",
            "explanation": "解释",
            "answer": "答案",
            "resources": [
                {"title": "无效资源", "target": "", "type": "topic", "url": ""},
            ],
        }

        html = server._build_answer_entry_html(
            question="为什么 for 循环会这样",
            answer_contract=answer_contract,
        )

        self.assertIn("无效资源", html)
        self.assertIn("chip-link is-disabled", html)
        self.assertNotIn('href="/resource/topic/', html)
        self.assertNotIn('href="/resource/article/', html)

    def test_answer_entry_html_renders_generic_resource_types_as_clickable_links(self):
        answer_contract = {
            "status": "matched",
            "output_order": ["card_point", "explanation", "answer", "resources"],
            "card_point": "卡点",
            "explanation": "解释",
            "answer": "答案",
            "resources": [
                {"title": "课堂笔记", "target": "note_123", "type": "note", "url": ""},
            ],
        }

        html = server._build_answer_entry_html(
            question="为什么 for 循环会这样",
            answer_contract=answer_contract,
        )

        self.assertIn("课堂笔记", html)
        self.assertIn('href="/resource/note_123"', html)
        self.assertIn("chip-link", html)
        self.assertIn("resource-list", html)

    def test_preview_html_shows_ocr_failure_notice(self):
        payload = {
            "capture_id": "cap_notice_ocr_001",
            "title": "OCR Sample",
            "url": "http://example.com/ocr",
            "summary": "ocr sample",
            "page_type": "article",
            "window_type": "browser",
            "viewport": {"width": 120, "height": 80},
            "ocr_error": "paddleocr timeout",
            "blocks": [
                {"id": "b1", "type": "paragraph", "text": "hello", "bbox": [0, 0, 10, 10], "confidence": 1.0}
            ],
            "knowledge_mapping": {
                "capture_id": "cap_notice_ocr_001",
                "items": [],
            },
        }

        html = server._build_preview_html(payload)

        self.assertIn("OCR 识别失败", html)
        self.assertIn("paddleocr timeout", html)
        self.assertIn("已尽量保留当前结构化结果", html)

    def test_preview_html_shows_candidate_and_unmatched_notice(self):
        candidate_payload = {
            "capture_id": "cap_notice_candidate_001",
            "title": "Candidate Sample",
            "url": "http://example.com/candidate",
            "summary": "candidate sample",
            "page_type": "article",
            "window_type": "browser",
            "viewport": {"width": 120, "height": 80},
            "blocks": [
                {"id": "b1", "type": "paragraph", "text": "candidate", "bbox": [0, 0, 10, 10], "confidence": 1.0}
            ],
            "knowledge_mapping": {
                "capture_id": "cap_notice_candidate_001",
                "items": [
                    {"block_id": "b1", "mapping_item_id": "m1", "match_status": "candidate", "text": "candidate"}
                ],
            },
        }
        unmatched_payload = {
            "capture_id": "cap_notice_unmatched_001",
            "title": "Unmatched Sample",
            "url": "http://example.com/unmatched",
            "summary": "unmatched sample",
            "page_type": "article",
            "window_type": "browser",
            "viewport": {"width": 120, "height": 80},
            "blocks": [
                {"id": "b1", "type": "paragraph", "text": "unmatched", "bbox": [0, 0, 10, 10], "confidence": 1.0}
            ],
            "knowledge_mapping": {
                "capture_id": "cap_notice_unmatched_001",
                "items": [
                    {"block_id": "b1", "mapping_item_id": "m1", "match_status": "unmatched", "text": "unmatched"}
                ],
            },
        }

        candidate_html = server._build_preview_html(candidate_payload)
        unmatched_html = server._build_preview_html(unmatched_payload)

        self.assertIn("当前没有直接命中知识点", candidate_html)
        self.assertIn("已为你展示候选项", candidate_html)
        self.assertIn("当前没有命中知识点", unmatched_html)
        self.assertIn("本次扫描未匹配到知识点", unmatched_html)

    def test_capture_failure_routes_render_friendly_error_page(self):
        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {}

        def fake_send_html(status, html):
            captured["status"] = status
            captured["html"] = html

        handler.send_response = lambda status: captured.update({"response_status": status})
        handler.send_header = lambda *args, **kwargs: None
        handler.end_headers = lambda: None
        handler.wfile = io.BytesIO()
        handler._send_html = fake_send_html

        with patch.object(server, "_refresh_capture_cache", side_effect=RuntimeError("browser disconnected")):
            handler.path = "/capture/trigger"
            handler.do_GET()

        self.assertEqual(captured["status"], 500)
        self.assertIn("扫描失败", captured["html"])
        self.assertIn("browser disconnected", captured["html"])
        self.assertIn("/capture/trigger", captured["html"])
        self.assertIn("/capture/preview", captured["html"])

    def test_learning_path_replay_routes_render(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            state_path = Path(tmp_dir) / "learning_path_state.json"
            user_path = Path(tmp_dir) / "learning_path_user.json"
            log_path = Path(tmp_dir) / "learning_path_log.jsonl"
            state_path.write_text(
                json.dumps(
                    {
                        "sessions": {
                            "lp_session_001": {
                                "session_id": "lp_session_001",
                                "user_id": "user_test",
                                "day": "2026-06-14",
                                "started_at": "2026-06-14T10:00:00+08:00",
                                "ended_at": "2026-06-14T10:10:00+08:00",
                                "title": "学习页",
                                "url": "/answer",
                                "events": [
                                    {
                                        "event_id": "lp_event_001",
                                        "event_type": "page_enter",
                                        "session_id": "lp_session_001",
                                        "timestamp": "2026-06-14T10:00:00+08:00",
                                        "title": "学习页",
                                        "url": "/answer",
                                        "page_type": "answer_entry",
                                    }
                                ],
                            }
                        }
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            user_path.write_text(json.dumps({"user_id": "user_test"}, ensure_ascii=False, indent=2), encoding="utf-8")

            with patch.object(server.service_module, "LEARNING_PATH_STATE_PATH", state_path):
                with patch.object(server.service_module, "LEARNING_PATH_LOG_PATH", log_path):
                    with patch.object(server.service_module, "LEARNING_PATH_USER_PATH", user_path):
                        with patch.object(server.service_module, "LEARNING_PATH_STATE_LOCK", threading.Lock()):
                            with patch.object(server.service_module, "LEARNING_PATH_USER_LOCK", threading.Lock()):
                                handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
                                captured = {}
                                handler._send_html = lambda status, html: captured.update({"status": status, "html": html})
                                handler._send_json = lambda status, payload: captured.update({"json_status": status, "payload": payload})
                                handler.send_response = lambda status: captured.update({"response_status": status})
                                handler.send_header = lambda *args, **kwargs: None
                                handler.end_headers = lambda: None
                                handler.wfile = io.BytesIO()
                                handler.command = "GET"
                                handler.headers = {}

                                handler.path = "/learning-path/replay"
                                handler.do_GET()
                                self.assertEqual(captured["status"], 200)
                                self.assertIn("学习路径回放", captured["html"])
                                self.assertIn("lp_session_001", captured["html"])

                                captured.clear()
                                handler.path = "/learning-path/replay/lp_session_001"
                                handler.do_GET()
                                self.assertEqual(captured["status"], 200)
                                self.assertIn("学习路径回放详情", captured["html"])
                                self.assertIn("page_enter", captured["html"])
                                self.assertIn("学习页", captured["html"])

    def test_overlay_click_can_trace_back_to_mapping_record(self):
        overlay = OverlayController(ui_enabled=False)
        previous_overlay = server.OVERLAY_CONTROLLER
        previous_selected = server._get_selected_item()

        payload = {
            "capture_id": "cap_trace_001",
            "title": "Trace Sample",
            "url": "http://example.com/trace",
            "summary": "trace sample",
            "page_type": "article",
            "window_type": "browser",
            "viewport": {"width": 160, "height": 100, "desktop_offset_x": 8, "desktop_offset_y": 12},
            "blocks": [
                {"id": "trace-block-1", "bbox": [12, 20, 60, 24], "text": "trace target"},
            ],
            "knowledge_mapping": {
                "capture_id": "cap_trace_001",
                "items": [
                    {
                        "block_id": "trace-block-1",
                        "mapping_item_id": "m_trace_001",
                        "text": "trace target",
                        "source_type": "ocr",
                        "match_status": "matched",
                        "matched_topic": {
                            "id": "topic_101",
                            "title": "for loop basics",
                            "source": "rule",
                            "resource_targets": [{"type": "topic", "target": "topic_101"}],
                        },
                        "rule_score": 0.98,
                        "ai_score": 0.98,
                        "match_reason": "title matched",
                        "resource_targets": [{"type": "topic", "target": "topic_101"}],
                    }
                ],
            },
        }

        try:
            server._set_selected_item(block_id=None, mapping_item_id=None, entity_id=None, agent_id=None)
            server._set_overlay_controller(overlay)
            overlay.show_payload(payload)

            clicked = overlay._handle_item_click(overlay.get_items()[0])
            self.assertEqual(clicked["block_id"], "trace-block-1")
            self.assertEqual(clicked["mapping_item_id"], "m_trace_001")

            selection_payload = server._build_selection_response_payload()
            self.assertTrue(selection_payload["ok"])
            self.assertEqual(selection_payload["selected_block_id"], "trace-block-1")
            self.assertEqual(selection_payload["selected_mapping_item_id"], "m_trace_001")

            selected_mapping = next(
                item
                for item in payload["knowledge_mapping"]["items"]
                if item["mapping_item_id"] == selection_payload["selected_mapping_item_id"]
            )
            self.assertEqual(selected_mapping["block_id"], "trace-block-1")
            self.assertEqual(selected_mapping["matched_topic"]["title"], "for loop basics")
            self.assertEqual(selected_mapping["match_status"], "matched")
            self.assertEqual(selected_mapping["matched_topic"]["source"], "rule")
            self.assertEqual(selected_mapping["resource_targets"][0]["target"], "topic_101")

            response_payload = server._build_capture_response_payload(payload)
            html = server._build_preview_html(
                {
                    **payload,
                    "ui_contract": response_payload["ui_contract"],
                },
                overlay_mode=True,
            )
            self.assertIn('data-mapping-item-id="m_trace_001"', html)
            self.assertIn('data-mapping-block-id="trace-block-1"', html)
            self.assertIn('data-mapping-source="rule"', html)
            self.assertIn("for loop basics", html)
            self.assertIn("matched", html)
            self.assertIn("source rule", html)
            self.assertIn('/resource/topic/topic_101', html)
        finally:
            server._set_overlay_controller(previous_overlay)
            server._set_selected_item(
                block_id=previous_selected.get("block_id"),
                mapping_item_id=previous_selected.get("mapping_item_id"),
            )

    def test_overlay_click_syncs_selection_state(self):
        overlay = OverlayController(ui_enabled=False)
        previous_overlay = server.OVERLAY_CONTROLLER
        previous_selected = server._get_selected_item()
        previous_payload = server.CAPTURE_CACHE.get("payload")

        payload = {
            "viewport": {"desktop_offset_x": 10, "desktop_offset_y": 20},
            "blocks": [
                {"id": "b1", "bbox": [5, 6, 70, 30], "text": "highlight target"},
            ],
            "knowledge_mapping": {
                "capture_id": "cap_overlay_e2e_001",
                "items": [
                    {
                        "block_id": "b1",
                        "mapping_item_id": "m1",
                        "match_status": "matched",
                        "matched_topic": {"title": "highlight target"},
                    }
                ],
            },
        }

        try:
            with tempfile.TemporaryDirectory() as tmp_dir:
                state_path = Path(tmp_dir) / "agent_orchestrator_state.json"
                log_path = Path(tmp_dir) / "agent_orchestrator_log.jsonl"
                capture = {
                    "capture_id": "cap_overlay_e2e_001",
                    "title": "highlight target",
                    "summary": "highlight target",
                    "timestamp": "2026-06-17T10:00:00+08:00",
                    "blocks": payload["blocks"],
                    "knowledge_mapping": payload["knowledge_mapping"],
                }
                with patch.object(orchestrator, "ORCHESTRATOR_STATE_PATH", state_path):
                    with patch.object(orchestrator, "ORCHESTRATOR_LOG_PATH", log_path):
                        with patch.object(orchestrator, "ORCHESTRATOR_LOCK", service.threading.Lock()):
                            started = orchestrator.start_session(capture)
                            server.CAPTURE_CACHE["payload"] = {
                                **capture,
                                "orchestrator_session_id": started["session_id"],
                            }
                            server._set_overlay_controller(overlay)
                            overlay.show_payload(payload)

                            items = overlay.get_items()
                            self.assertEqual(len(items), 1)

                            clicked = overlay._handle_item_click(items[0])

                            self.assertEqual(clicked["block_id"], "b1")
                            self.assertEqual(clicked["mapping_item_id"], "m1")
                            self.assertTrue(overlay._is_selected_item(overlay.get_items()[0]))

                            selected = server._get_selected_item()
                            self.assertEqual(selected["block_id"], "b1")
                            self.assertEqual(selected["mapping_item_id"], "m1")
                            state = orchestrator.get_session(started["session_id"])
                            self.assertTrue(state["ok"])
                            self.assertEqual(state["selected_agent_id"], "planner_agent")
                            self.assertEqual(state["selected_entity_id"], started["learning_entities"][0]["entity_id"])

                            response_payload = server._build_capture_response_payload(
                                {
                                    "capture_id": "cap_overlay_e2e_001",
                                    "blocks": payload["blocks"],
                                    "knowledge_mapping": payload["knowledge_mapping"],
                                }
                            )
                            self.assertEqual(response_payload["ui_contract"]["selected_block_id"], "b1")
                            self.assertEqual(response_payload["ui_contract"]["selected_mapping_item_id"], "m1")
                            self.assertIn("mode-overlay", server._build_preview_html(
                                {
                                    "capture_id": "cap_overlay_e2e_001",
                                    "title": "Overlay Sample",
                                    "url": "http://example.com",
                                    "summary": "overlay sample",
                                    "page_type": "article",
                                    "window_type": "browser",
                                    "viewport": {"width": 120, "height": 80},
                                    "blocks": payload["blocks"],
                                    "knowledge_mapping": payload["knowledge_mapping"],
                                    "ui_contract": response_payload["ui_contract"],
                                },
                                overlay_mode=True,
                            ))
        finally:
            server._set_overlay_controller(previous_overlay)
            server._set_selected_item(
                block_id=previous_selected.get("block_id"),
                mapping_item_id=previous_selected.get("mapping_item_id"),
                entity_id=previous_selected.get("entity_id"),
                agent_id=previous_selected.get("agent_id"),
            )
            server.CAPTURE_CACHE["payload"] = previous_payload

    def test_preview_and_overlay_selection_sync_bidirectionally(self):
        overlay = OverlayController(ui_enabled=False)
        previous_overlay = server.OVERLAY_CONTROLLER
        previous_selected = server._get_selected_item()

        payload = {
            "capture_id": "cap_sync_e2e_001",
            "title": "Sync Sample",
            "url": "http://example.com",
            "summary": "sync sample",
            "page_type": "article",
            "window_type": "browser",
            "viewport": {"width": 120, "height": 80, "desktop_offset_x": 20, "desktop_offset_y": 30},
            "blocks": [
                {"id": "b1", "bbox": [10, 12, 50, 20], "text": "row one"},
                {"id": "b2", "bbox": [10, 42, 50, 20], "text": "row two"},
            ],
            "knowledge_mapping": {
                "capture_id": "cap_sync_e2e_001",
                "items": [
                    {
                        "block_id": "b1",
                        "mapping_item_id": "m1",
                        "match_status": "matched",
                        "matched_topic": {"title": "row one"},
                    },
                    {
                        "block_id": "b2",
                        "mapping_item_id": "m2",
                        "match_status": "candidate",
                        "matched_topic": {"title": "row two"},
                    },
                ],
            },
        }

        try:
            server._set_selected_item(block_id="b1", mapping_item_id="m1")
            server._set_overlay_controller(overlay)
            overlay.show_payload(payload)

            items = overlay.get_items()
            self.assertEqual(len(items), 2)
            self.assertTrue(overlay._is_selected_item(items[0]))
            self.assertFalse(overlay._is_selected_item(items[1]))

            server._set_selected_item(block_id="b2", mapping_item_id="m2", sync_overlay=True)
            items = overlay.get_items()
            self.assertFalse(overlay._is_selected_item(items[0]))
            self.assertTrue(overlay._is_selected_item(items[1]))

            clicked = overlay._handle_item_click(items[0])
            self.assertEqual(clicked["block_id"], "b1")
            self.assertEqual(clicked["mapping_item_id"], "m1")
            self.assertTrue(overlay._is_selected_item(overlay.get_items()[0]))

            selected = server._get_selected_item()
            self.assertEqual(selected["block_id"], "b1")
            self.assertEqual(selected["mapping_item_id"], "m1")

            response_payload = server._build_capture_response_payload(
                {
                    "capture_id": payload["capture_id"],
                    "blocks": payload["blocks"],
                    "knowledge_mapping": payload["knowledge_mapping"],
                }
            )
            self.assertEqual(response_payload["ui_contract"]["selected_block_id"], "b1")
            self.assertEqual(response_payload["ui_contract"]["selected_mapping_item_id"], "m1")

            html = server._build_preview_html(
                {
                    **payload,
                    "ui_contract": response_payload["ui_contract"],
                },
                overlay_mode=True,
            )
            self.assertIn("startSelectionSync()", html)
            self.assertIn("pushSelectionState()", html)
            self.assertIn("pullSelectionState()", html)
            self.assertIn("screen-agent-ui-change", html)
        finally:
            server._set_overlay_controller(previous_overlay)
            server._set_selected_item(
                block_id=previous_selected.get("block_id"),
                mapping_item_id=previous_selected.get("mapping_item_id"),
            )

    def test_refresh_capture_cache_replaces_old_results(self):
        overlay = OverlayController(ui_enabled=False)
        previous_overlay = server.OVERLAY_CONTROLLER
        previous_selected = server._get_selected_item()

        snapshot_queue = [
            {"capture_id": "snap_1"},
            {"capture_id": "snap_2"},
        ]

        first_payload = {
            "capture_id": "cap_refresh_001",
            "title": "Refresh One",
            "url": "http://example.com/one",
            "summary": "refresh one",
            "page_type": "article",
            "window_type": "browser",
            "viewport": {"width": 120, "height": 80, "desktop_offset_x": 5, "desktop_offset_y": 6},
            "blocks": [
                {"id": "b1", "bbox": [0, 0, 30, 20], "text": "first"},
            ],
            "knowledge_mapping": {
                "capture_id": "cap_refresh_001",
                "items": [
                    {
                        "block_id": "b1",
                        "mapping_item_id": "m1",
                        "match_status": "matched",
                        "matched_topic": {"title": "first"},
                    }
                ],
            },
        }
        second_payload = {
            "capture_id": "cap_refresh_002",
            "title": "Refresh Two",
            "url": "http://example.com/two",
            "summary": "refresh two",
            "page_type": "article",
            "window_type": "browser",
            "viewport": {"width": 120, "height": 80, "desktop_offset_x": 5, "desktop_offset_y": 6},
            "blocks": [
                {"id": "b2", "bbox": [40, 40, 30, 20], "text": "second"},
            ],
            "knowledge_mapping": {
                "capture_id": "cap_refresh_002",
                "items": [
                    {
                        "block_id": "b2",
                        "mapping_item_id": "m2",
                        "match_status": "candidate",
                        "matched_topic": {"title": "second"},
                    }
                ],
            },
        }

        def clone_payload(payload):
            return json.loads(json.dumps(payload, ensure_ascii=False))

        def fake_build_capture_payload(snapshot):
            if snapshot.get("capture_id") == "snap_1":
                return clone_payload(first_payload)
            return clone_payload(second_payload)

        def fake_build_knowledge_mapping_payload(payload):
            if payload.get("capture_id") == "cap_refresh_001":
                return clone_payload(first_payload["knowledge_mapping"])
            return clone_payload(second_payload["knowledge_mapping"])

        class FakeCaptureController(object):
            def status(self):
                return {"endpoint": "http://127.0.0.1:9222"}

            def capture_page_snapshot(self, scope="window"):
                if not snapshot_queue:
                    return {"capture_id": "snap_2"}
                return snapshot_queue.pop(0)

        try:
            server._set_overlay_controller(overlay)
            server._set_selected_item(block_id="b1", mapping_item_id="m1")

            with patch.object(server, "_make_capture_controller", return_value=FakeCaptureController()):
                with patch.object(server, "_build_capture_payload", side_effect=fake_build_capture_payload):
                    with patch.object(server, "_build_knowledge_mapping_payload", side_effect=fake_build_knowledge_mapping_payload):
                        with patch.object(server, "save_json", return_value=None):
                            first_result = server._refresh_capture_cache()
                            self.assertEqual(first_result["capture_id"], "cap_refresh_001")
                            self.assertEqual([item["block_id"] for item in overlay.get_items()], ["b1"])
                            self.assertFalse(overlay._is_selected_item(overlay.get_items()[0]))

                            server._set_selected_item(block_id="b1", mapping_item_id="m1")
                            second_result = server._refresh_capture_cache()
                            self.assertEqual(second_result["capture_id"], "cap_refresh_002")
                            self.assertEqual([item["block_id"] for item in overlay.get_items()], ["b2"])
                            self.assertFalse(overlay._is_selected_item(overlay.get_items()[0]))

                            response_payload = server._build_capture_response_payload(second_result)
                            self.assertEqual(response_payload["ui_contract"]["selected_block_id"], None)
                            self.assertEqual(response_payload["ui_contract"]["selected_mapping_item_id"], None)
                            self.assertEqual(response_payload["ui_contract"]["counts"]["blocks"], 1)
                            self.assertEqual(response_payload["ui_contract"]["counts"]["candidate"], 1)
                            self.assertEqual(response_payload["ui_contract"]["counts"]["unmatched"], 0)
        finally:
            server._set_overlay_controller(previous_overlay)
            server._set_selected_item(
                block_id=previous_selected.get("block_id"),
                mapping_item_id=previous_selected.get("mapping_item_id"),
            )

    def test_capture_scope_switches_between_window_and_fullscreen(self):
        overlay = OverlayController(ui_enabled=False)
        previous_overlay = server.OVERLAY_CONTROLLER
        previous_selected = server._get_selected_item()

        snapshots = [
            {"capture_id": "snap_window", "capture_scope": "window"},
            {"capture_id": "snap_fullscreen", "capture_scope": "fullscreen"},
        ]

        window_payload = {
            "capture_id": "cap_scope_window_001",
            "title": "Window Scope",
            "url": "http://example.com/window",
            "summary": "window scope",
            "page_type": "article",
            "window_type": "browser",
            "capture_scope": "window",
            "viewport": {"width": 120, "height": 80, "desktop_offset_x": 3, "desktop_offset_y": 4},
            "blocks": [{"id": "w1", "bbox": [0, 0, 30, 20], "text": "window block"}],
            "knowledge_mapping": {
                "capture_id": "cap_scope_window_001",
                "items": [{"block_id": "w1", "mapping_item_id": "mw1", "match_status": "matched", "matched_topic": {"title": "window"}}],
            },
        }
        fullscreen_payload = {
            "capture_id": "cap_scope_fullscreen_001",
            "title": "Fullscreen Scope",
            "url": "http://example.com/fullscreen",
            "summary": "fullscreen scope",
            "page_type": "article",
            "window_type": "browser",
            "capture_scope": "fullscreen",
            "viewport": {"width": 1920, "height": 1080, "desktop_offset_x": 0, "desktop_offset_y": 0},
            "blocks": [{"id": "f1", "bbox": [40, 50, 60, 30], "text": "fullscreen block"}],
            "knowledge_mapping": {
                "capture_id": "cap_scope_fullscreen_001",
                "items": [{"block_id": "f1", "mapping_item_id": "mf1", "match_status": "candidate", "matched_topic": {"title": "fullscreen"}}],
            },
        }

        def clone_payload(payload):
            return json.loads(json.dumps(payload, ensure_ascii=False))

        def fake_build_capture_payload(snapshot):
            if snapshot.get("capture_scope") == "fullscreen":
                return clone_payload(fullscreen_payload)
            return clone_payload(window_payload)

        def fake_build_knowledge_mapping_payload(payload):
            if payload.get("capture_scope") == "fullscreen":
                return clone_payload(fullscreen_payload["knowledge_mapping"])
            return clone_payload(window_payload["knowledge_mapping"])

        class FakeCaptureController(object):
            def status(self):
                return {"endpoint": "http://127.0.0.1:9222"}

            def capture_page_snapshot(self, scope="window"):
                snapshot = snapshots.pop(0)
                snapshot["capture_scope"] = scope
                return snapshot

        try:
            server._set_overlay_controller(overlay)
            with patch.object(server, "_make_capture_controller", return_value=FakeCaptureController()):
                with patch.object(server, "_build_capture_payload", side_effect=fake_build_capture_payload):
                    with patch.object(server, "_build_knowledge_mapping_payload", side_effect=fake_build_knowledge_mapping_payload):
                        with patch.object(server, "save_json", return_value=None):
                            window_result = server._refresh_capture_cache(scope="window")
                            fullscreen_result = server._refresh_capture_cache(scope="fullscreen")

            self.assertEqual(window_result["capture_scope"], "window")
            self.assertEqual(fullscreen_result["capture_scope"], "fullscreen")
            self.assertNotEqual(window_result["capture_id"], fullscreen_result["capture_id"])
            self.assertEqual([item["block_id"] for item in overlay.get_items()], ["f1"])

            window_html = server._build_preview_html(window_result)
            fullscreen_html = server._build_preview_html(fullscreen_result)
            self.assertIn("window", window_html)
            self.assertIn("fullscreen", fullscreen_html)
            self.assertIn("Window Scope", window_html)
            self.assertIn("Fullscreen Scope", fullscreen_html)
        finally:
            server._set_overlay_controller(previous_overlay)
            server._set_selected_item(
                block_id=previous_selected.get("block_id"),
                mapping_item_id=previous_selected.get("mapping_item_id"),
            )

    def test_panel_entry_window_scan_flows_to_preview_and_overlay(self):
        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {"headers": []}
        dummy_overlay = DummyOverlayController()
        previous_overlay = server.OVERLAY_CONTROLLER
        previous_selected = server._get_selected_item()

        payload = {
            "capture_id": "cap_entry_001",
            "title": "Entry Flow",
            "url": "http://example.com/entry",
            "summary": "entry flow",
            "page_type": "article",
            "window_type": "browser",
            "capture_scope": "window",
            "viewport": {"width": 120, "height": 80, "desktop_offset_x": 5, "desktop_offset_y": 6},
            "blocks": [{"id": "b1", "bbox": [0, 0, 30, 20], "text": "entry block"}],
            "knowledge_mapping": {
                "capture_id": "cap_entry_001",
                "items": [
                    {
                        "block_id": "b1",
                        "mapping_item_id": "m_entry_001",
                        "match_status": "matched",
                        "matched_topic": {"title": "entry topic"},
                    }
                ],
            },
        }

        def fake_send_response(status):
            captured["status"] = status

        def fake_send_header(name, value):
            captured["headers"].append((name, value))

        def fake_end_headers():
            captured["ended"] = True

        class FakeCaptureController(object):
            def capture_page_snapshot(self, scope="window"):
                return {"capture_scope": scope, "capture_id": "snap_entry_window"}

            def status(self):
                return {"endpoint": "http://127.0.0.1:9222"}

        try:
            server._set_overlay_controller(dummy_overlay)
            handler.path = "/capture/trigger?scope=window"
            handler.send_response = fake_send_response
            handler.send_header = fake_send_header
            handler.end_headers = fake_end_headers
            handler.wfile = io.BytesIO()

            with patch.object(server, "_make_capture_controller", return_value=FakeCaptureController()):
                with patch.object(server, "_build_capture_payload", return_value=json.loads(json.dumps(payload, ensure_ascii=False))):
                    with patch.object(server, "_build_knowledge_mapping_payload", return_value=json.loads(json.dumps(payload["knowledge_mapping"], ensure_ascii=False))):
                        with patch.object(server, "save_json", return_value=None):
                            handler.do_GET()

            script = server.CHROME._panel_entry_script()
            self.assertIn("windowScanEntryId", script)
            self.assertIn("fullscreenScanEntryId", script)
            self.assertIn("/capture/trigger?scope=window", script)
            self.assertIn("/capture/trigger?scope=fullscreen", script)
            self.assertIn("扫描当前窗口", script)
            self.assertIn("扫描全屏", script)

            self.assertEqual(captured["status"], 302)
            self.assertIn(("Location", "/capture/preview"), captured["headers"])
            self.assertTrue(captured["ended"])

            cached_payload = server.CAPTURE_CACHE["payload"]
            self.assertEqual(cached_payload["capture_id"], "cap_entry_001")
            self.assertEqual(cached_payload["capture_scope"], "window")
            self.assertEqual(cached_payload["knowledge_mapping"]["items"][0]["mapping_item_id"], "m_entry_001")

            action_names = [name for name, _ in dummy_overlay.actions]
            self.assertIn("clear", action_names)
            self.assertIn("show_payload", action_names)
            self.assertLess(action_names.index("clear"), action_names.index("show_payload"))
            last_show_payload = [payload for name, payload in dummy_overlay.actions if name == "show_payload"][-1]
            self.assertEqual(last_show_payload["capture_id"], "cap_entry_001")

            html = server._build_preview_html(cached_payload)
            self.assertIn("Entry Flow", html)
            self.assertIn("entry topic", html)
            self.assertIn("window", html)
        finally:
            server._set_overlay_controller(previous_overlay)
            server._set_selected_item(
                block_id=previous_selected.get("block_id"),
                mapping_item_id=previous_selected.get("mapping_item_id"),
            )

    def test_micro_practice_route_roundtrip(self):
        question_payload = {
            "ok": True,
            "version": "1.0",
            "session_id": "mp_roundtrip",
            "capture_id": "cap_micro_roundtrip",
            "mode": "micro_practice",
            "knowledge_point": {
                "id": "topic_101",
                "title": "for 循环基础",
                "prerequisites": ["变量"],
                "related_topics": ["while 循环"],
                "resource_targets": [{"type": "topic", "target": "topic_101"}],
            },
            "question_count": 3,
            "questions": [
                {
                    "id": "mp_topic_101_1",
                    "type": "choice",
                    "stem": "测试题一",
                    "options": [{"key": "A", "text": "正确"}],
                    "answer": "A",
                    "analysis": "analysis",
                    "knowledge_point_id": "topic_101",
                    "knowledge_point_title": "for 循环基础",
                    "difficulty": 1,
                    "sequence": 1,
                    "total": 3,
                    "prerequisites": ["变量"],
                    "related_topics": ["while 循环"],
                },
                {
                    "id": "mp_topic_101_2",
                    "type": "fill",
                    "stem": "测试题二",
                    "options": [],
                    "answer": "for 循环基础",
                    "analysis": "analysis",
                    "knowledge_point_id": "topic_101",
                    "knowledge_point_title": "for 循环基础",
                    "difficulty": 2,
                    "sequence": 2,
                    "total": 3,
                    "prerequisites": ["变量"],
                    "related_topics": ["while 循环"],
                },
                {
                    "id": "mp_topic_101_3",
                    "type": "short",
                    "stem": "测试题三",
                    "options": [],
                    "answer": "for 循环基础 的核心规则",
                    "analysis": "analysis",
                    "knowledge_point_id": "topic_101",
                    "knowledge_point_title": "for 循环基础",
                    "difficulty": 3,
                    "sequence": 3,
                    "total": 3,
                    "prerequisites": ["变量"],
                    "related_topics": ["while 循环"],
                },
            ],
            "state": {"last_topic_id": "topic_101", "mastery": 0.1},
            "next_action": "answer_questions",
        }

        submit_payload = {
            "ok": True,
            "session_id": "mp_roundtrip",
            "knowledge_point": {"id": "topic_101", "title": "for 循环基础"},
            "summary": {
                "correct_count": 3,
                "partial_count": 0,
                "total_count": 3,
                "accuracy": 1.0,
                "result_level": "passed",
                "next_action": "next_topic",
            },
            "results": [
                {
                    "question_id": "mp_topic_101_1",
                    "type": "choice",
                    "submitted_answer": "A",
                    "correct_answer": "A",
                    "is_correct": True,
                    "score": 1,
                    "status": "correct",
                },
                {
                    "question_id": "mp_topic_101_2",
                    "type": "fill",
                    "submitted_answer": "for 循环基础",
                    "correct_answer": "for 循环基础",
                    "is_correct": True,
                    "score": 1,
                    "status": "correct",
                },
                {
                    "question_id": "mp_topic_101_3",
                    "type": "short",
                    "submitted_answer": "for 循环基础 的核心规则",
                    "correct_answer": "for 循环基础 的核心规则",
                    "is_correct": True,
                    "score": 1,
                    "status": "correct",
                },
            ],
            "state": {"mastery": 0.46, "last_topic_id": "topic_101"},
        }

        with patch.object(service, "build_micro_practice_payload", return_value=json.loads(json.dumps(question_payload, ensure_ascii=False))):
            response = self._server_url("/micro-practice?topic_id=topic_101&question_count=3")
            import urllib.request

            with urllib.request.urlopen(response) as handle:
                payload = json.loads(handle.read().decode("utf-8"))

        self.assertTrue(payload["ok"])
        self.assertEqual(payload["mode"], "micro_practice")
        self.assertEqual(payload["knowledge_point"]["id"], "topic_101")
        self.assertEqual(len(payload["questions"]), 3)

        with patch.object(service, "submit_micro_practice_result", return_value=json.loads(json.dumps(submit_payload, ensure_ascii=False))):
            handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
            captured = {}

            def fake_send_json(status, response_payload):
                captured["status"] = status
                captured["payload"] = response_payload

            body = json.dumps(
                {
                    "session_id": "mp_roundtrip",
                    "knowledge_point_id": "topic_101",
                    "questions": question_payload["questions"],
                    "answers": [
                        {"submitted_answer": "A"},
                        {"submitted_answer": "for 循环基础"},
                        {"submitted_answer": "for 循环基础 的核心规则"},
                    ],
                },
                ensure_ascii=False,
            ).encode("utf-8")

            handler.path = "/micro-practice/submit"
            handler.command = "POST"
            handler.headers = {"Content-Length": str(len(body)), "Content-Type": "application/json"}
            handler.rfile = io.BytesIO(body)
            handler._send_json = fake_send_json
            handler._send_html = lambda status, html: captured.update({"html_status": status, "html": html})
            handler.send_response = lambda status: captured.update({"response_status": status})
            handler.send_header = lambda *args, **kwargs: None
            handler.end_headers = lambda: None
            handler.wfile = io.BytesIO()

            handler.do_POST()

        self.assertEqual(captured["status"], 200)
        self.assertEqual(captured["payload"]["summary"]["result_level"], "passed")
        self.assertEqual(captured["payload"]["summary"]["next_action"], "next_topic")

if __name__ == "__main__":
    unittest.main()
