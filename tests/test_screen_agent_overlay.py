import unittest
from unittest.mock import patch

from screen_agent import server
from screen_agent.overlay import OverlayController, build_overlay_items


class DummyOverlayController(object):
    def __init__(self):
        self.actions = []

    def clear(self):
        self.actions.append(("clear", None))

    def show_payload(self, payload):
        self.actions.append(("show_payload", payload))


class ScreenAgentOverlayTests(unittest.TestCase):
    def test_build_overlay_items_maps_block_and_mapping_data(self):
        payload = {
            "viewport": {"desktop_offset_x": 12, "desktop_offset_y": 34},
            "blocks": [
                {"id": "b1", "bbox": [10, 20, 100, 50], "text": "for"},
                {"id": "b2", "bbox": [30, 40, 80, 20], "text": "while"},
            ],
            "knowledge_mapping": {
                "items": [
                    {
                        "block_id": "b1",
                        "mapping_item_id": "m1",
                        "match_status": "matched",
                        "matched_topic": {"title": "for 循环基础"},
                    }
                ]
            },
        }

        items = build_overlay_items(payload)

        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["block_id"], "b1")
        self.assertEqual(items[0]["mapping_item_id"], "m1")
        self.assertEqual(items[0]["match_status"], "matched")
        self.assertEqual(items[0]["label"], "for 循环基础")
        self.assertEqual(items[0]["bbox"], [22, 54, 100, 50])
        self.assertEqual(items[1]["block_id"], "b2")
        self.assertEqual(items[1]["match_status"], "unmatched")
        self.assertEqual(items[1]["bbox"], [42, 74, 80, 20])

    def test_overlay_controller_show_payload_replaces_last_items(self):
        controller = OverlayController(ui_enabled=False)
        first_payload = {
            "blocks": [{"id": "b1", "bbox": [0, 0, 20, 20]}],
            "knowledge_mapping": {"items": []},
        }
        second_payload = {
            "blocks": [{"id": "b2", "bbox": [10, 10, 30, 30]}],
            "knowledge_mapping": {"items": []},
        }

        controller.show_payload(first_payload)
        self.assertEqual([item["block_id"] for item in controller.get_items()], ["b1"])

        controller.show_payload(second_payload)
        self.assertEqual([item["block_id"] for item in controller.get_items()], ["b2"])

    def test_build_overlay_items_prefers_explicit_desktop_bbox(self):
        payload = {
            "viewport": {"desktop_offset_x": 200, "desktop_offset_y": 300},
            "blocks": [{"id": "b1", "bbox": [10, 20, 30, 40], "desktop_bbox": [400, 500, 30, 40]}],
            "knowledge_mapping": {"items": []},
        }

        items = build_overlay_items(payload)

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["bbox"], [400, 500, 30, 40])

    def test_browser_window_metrics_feed_overlay_offset(self):
        payload = {
            "viewport": {"desktop_offset_x": 120, "desktop_offset_y": 80},
            "blocks": [{"id": "b1", "bbox": [15, 25, 35, 45]}],
            "knowledge_mapping": {"items": []},
        }

        items = build_overlay_items(payload)

        self.assertEqual(items[0]["bbox"], [135, 105, 35, 45])

    def test_find_item_at_returns_topmost_hit_item(self):
        controller = OverlayController(ui_enabled=False)
        controller.show_payload(
            {
                "blocks": [
                    {"id": "b1", "bbox": [10, 10, 40, 40]},
                    {"id": "b2", "bbox": [20, 20, 40, 40]},
                ],
                "knowledge_mapping": {
                    "items": [
                        {"block_id": "b1", "mapping_item_id": "m1", "match_status": "matched"},
                        {"block_id": "b2", "mapping_item_id": "m2", "match_status": "candidate"},
                    ]
                },
            }
        )

        item = controller._find_item_at(25, 25)

        self.assertIsNotNone(item)
        self.assertEqual(item["block_id"], "b2")
        self.assertEqual(item["mapping_item_id"], "m2")

    def test_handle_item_click_updates_selection_and_invokes_callback(self):
        selected = {}

        def on_select(payload):
            selected.update(payload)

        controller = OverlayController(ui_enabled=False, on_select=on_select)
        item = {
            "block_id": "b1",
            "mapping_item_id": "m1",
            "bbox": [10, 10, 30, 30],
            "match_status": "matched",
            "label": "topic",
            "color": "#22c55e",
        }

        result = controller._handle_item_click(item)

        self.assertEqual(result["block_id"], "b1")
        self.assertEqual(result["mapping_item_id"], "m1")
        self.assertEqual(selected["block_id"], "b1")
        self.assertEqual(selected["mapping_item_id"], "m1")

    def test_set_selected_updates_selected_state(self):
        controller = OverlayController(ui_enabled=False)
        controller.show_payload(
            {
                "blocks": [{"id": "b1", "bbox": [10, 10, 30, 30]}],
                "knowledge_mapping": {"items": [{"block_id": "b1", "mapping_item_id": "m1", "match_status": "matched"}]},
            }
        )

        controller.set_selected(block_id="b1", mapping_item_id="m1")

        item = controller.get_items()[0]
        self.assertTrue(controller._is_selected_item(item))

    def test_refresh_capture_cache_clears_overlay_before_show(self):
        dummy_overlay = DummyOverlayController()
        payload = {
            "capture_id": "cap_overlay_001",
            "viewport": {"width": 100, "height": 80},
            "blocks": [{"id": "b1", "bbox": [0, 0, 10, 10]}],
            "knowledge_mapping": {"capture_id": "cap_overlay_001", "items": []},
        }

        with patch.object(server, "_make_capture_controller") as mocked_make_controller:
            with patch.object(server, "_build_capture_payload", return_value=dict(payload)):
                with patch.object(server, "_build_knowledge_mapping_payload", return_value=payload["knowledge_mapping"]):
                    with patch.object(server, "save_json", return_value=None):
                        fake_controller = mocked_make_controller.return_value
                        fake_controller.capture_page_snapshot.return_value = {"snapshot": "ok"}
                        fake_controller.status.return_value = {"endpoint": "http://127.0.0.1:9222"}
                        previous_overlay = server.OVERLAY_CONTROLLER
                        try:
                            server._set_overlay_controller(dummy_overlay)
                            result = server._refresh_capture_cache()
                        finally:
                            server._set_overlay_controller(previous_overlay)

        self.assertEqual(result["capture_id"], "cap_overlay_001")
        self.assertEqual(dummy_overlay.actions[0][0], "clear")
        self.assertEqual(dummy_overlay.actions[1][0], "show_payload")
        self.assertEqual(dummy_overlay.actions[1][1]["capture_id"], "cap_overlay_001")


if __name__ == "__main__":
    unittest.main()
