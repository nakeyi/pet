import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from screen_agent import service
from screen_agent import orchestrator
from screen_agent import server
from screen_agent.spark_client import SparkClient


class ScreenAgentServiceTests(unittest.TestCase):
    def test_topic_catalog_loads_from_json(self):
        catalog = service._build_topic_catalog()

        self.assertEqual(len(catalog), 6)
        self.assertEqual(catalog[0]["id"], "topic_101")
        self.assertEqual(catalog[0]["title"], "for 循环基础")
        self.assertIn("for", catalog[0]["anchors"])

    def test_topic_catalog_falls_back_when_json_missing(self):
        missing_path = Path(tempfile.gettempdir()) / "missing_topic_catalog.json"

        with patch.object(service, "TOPIC_CATALOG_PATH", missing_path):
            catalog = service._build_topic_catalog()

        self.assertEqual(len(catalog), 6)
        self.assertEqual(catalog[0]["title"], service.DEFAULT_TOPIC_CATALOG[0]["title"])

    def test_micro_practice_state_path_lives_under_history_dir(self):
        self.assertIn("01-项目计划", str(service.MICRO_PRACTICE_STATE_PATH))
        self.assertIn("_history", str(service.MICRO_PRACTICE_STATE_PATH))
        self.assertTrue(str(service.MICRO_PRACTICE_STATE_PATH).endswith("micro_practice_state.json"))

    def test_micro_practice_templates_path_lives_next_to_service_module(self):
        self.assertEqual(service.MICRO_PRACTICE_TEMPLATES_PATH.parent, Path(service.__file__).resolve().parent)
        self.assertTrue(str(service.MICRO_PRACTICE_TEMPLATES_PATH).endswith("micro_practice_templates.json"))

    def test_learning_path_event_roundtrip_and_overview(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            state_path = Path(tmp_dir) / "learning_path_state.json"
            log_path = Path(tmp_dir) / "learning_path_log.jsonl"
            user_path = Path(tmp_dir) / "learning_path_user.json"

            with patch.object(service, "LEARNING_PATH_STATE_PATH", state_path):
                with patch.object(service, "LEARNING_PATH_LOG_PATH", log_path):
                    with patch.object(service, "LEARNING_PATH_USER_PATH", user_path):
                        with patch.object(service, "LEARNING_PATH_STATE_LOCK", service.threading.Lock()):
                            with patch.object(service, "LEARNING_PATH_USER_LOCK", service.threading.Lock()):
                                first = service.build_learning_path_event_payload(
                                    {
                                        "session_id": "lp_session_001",
                                        "event_type": "page_enter",
                                        "timestamp": "2026-06-14T10:00:00+08:00",
                                        "title": "学习页",
                                        "url": "/answer",
                                        "page_type": "answer_entry",
                                    }
                                )
                                second = service.build_learning_path_event_payload(
                                    {
                                        "session_id": "lp_session_001",
                                        "event_type": "knowledge_point",
                                        "timestamp": "2026-06-14T10:00:05+08:00",
                                        "knowledge_point": {"id": "topic_101", "title": "for 循环基础"},
                                    }
                                )
                                overview = service.build_learning_path_overview()
                                timeline = service.build_learning_path_timeline("lp_session_001")

        self.assertTrue(first["ok"])
        self.assertTrue(second["ok"])
        self.assertTrue(overview["ok"])
        self.assertEqual(overview["days"][0]["day"], "2026-06-14")
        self.assertEqual(overview["days"][0]["sessions"][0]["session_id"], "lp_session_001")
        self.assertEqual(overview["days"][0]["sessions"][0]["event_count"], 2)
        self.assertTrue(timeline["ok"])
        self.assertEqual(len(timeline["session"]["events"]), 2)
        self.assertEqual(timeline["session"]["events"][1]["knowledge_point"]["title"], "for 循环基础")

    def test_learning_path_timeline_keeps_stay_seconds(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            state_path = Path(tmp_dir) / "learning_path_state.json"
            log_path = Path(tmp_dir) / "learning_path_log.jsonl"
            user_path = Path(tmp_dir) / "learning_path_user.json"

            with patch.object(service, "LEARNING_PATH_STATE_PATH", state_path):
                with patch.object(service, "LEARNING_PATH_LOG_PATH", log_path):
                    with patch.object(service, "LEARNING_PATH_USER_PATH", user_path):
                        with patch.object(service, "LEARNING_PATH_STATE_LOCK", service.threading.Lock()):
                            with patch.object(service, "LEARNING_PATH_USER_LOCK", service.threading.Lock()):
                                service.build_learning_path_event_payload(
                                    {
                                        "session_id": "lp_session_002",
                                        "event_type": "session_end",
                                        "timestamp": "2026-06-14T10:01:00+08:00",
                                        "title": "学习页",
                                        "url": "/answer",
                                        "stay_seconds": 42,
                                    }
                                )
                                timeline = service.build_learning_path_timeline("lp_session_002")

        self.assertTrue(timeline["ok"])
        self.assertEqual(timeline["session"]["events"][0]["stay_seconds"], 42)

    def test_learning_path_jump_event_keeps_stay_seconds(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            state_path = Path(tmp_dir) / "learning_path_state.json"
            log_path = Path(tmp_dir) / "learning_path_log.jsonl"
            user_path = Path(tmp_dir) / "learning_path_user.json"

            with patch.object(service, "LEARNING_PATH_STATE_PATH", state_path):
                with patch.object(service, "LEARNING_PATH_LOG_PATH", log_path):
                    with patch.object(service, "LEARNING_PATH_USER_PATH", user_path):
                        with patch.object(service, "LEARNING_PATH_STATE_LOCK", service.threading.Lock()):
                            with patch.object(service, "LEARNING_PATH_USER_LOCK", service.threading.Lock()):
                                service.build_learning_path_event_payload(
                                    {
                                        "session_id": "lp_session_003",
                                        "event_type": "page_jump",
                                        "timestamp": "2026-06-14T10:02:00+08:00",
                                        "title": "学习页",
                                        "url": "/answer",
                                        "from_page": "/answer",
                                        "to_page": "/learning-path/replay",
                                        "stay_seconds": 3,
                                    }
                                )
                                timeline = service.build_learning_path_timeline("lp_session_003")

        self.assertTrue(timeline["ok"])
        self.assertEqual(timeline["session"]["events"][0]["stay_seconds"], 3)

    def test_build_micro_practice_payload_uses_topic_catalog_and_limits_count(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            state_path = Path(tmp_dir) / "micro_practice_state.json"
            log_path = Path(tmp_dir) / "micro_practice_log.jsonl"
            topic_path = Path(tmp_dir) / "topic_catalog.json"
            template_path = Path(tmp_dir) / "micro_practice_templates.json"
            topic_path.write_text(
                json.dumps(
                    [
                        {
                            "id": "topic_101",
                            "title": "for 循环基础",
                            "anchors": ["for", "循环"],
                            "prerequisites": ["变量", "条件判断"],
                            "related_topics": ["while 循环"],
                            "resource_targets": [{"type": "topic", "target": "topic_101"}],
                            "template_refs": [
                                "tpl_choice_custom",
                                "tpl_fill_custom",
                                "tpl_short_custom",
                            ],
                        }
                    ],
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            template_path.write_text(
                json.dumps(
                    [
                        {
                            "id": "tpl_choice_custom",
                            "type": "choice",
                            "title": "自定义选择题",
                            "difficulty": 1,
                            "priority": 10,
                            "stem_template": "选择题：{{topic_title}}",
                            "options_template": [
                                {"key": "A", "text": "先理解{{topic_title}}的核心规则"},
                                {"key": "B", "text": "直接跳过"},
                                {"key": "C", "text": "忽略前置知识"},
                            ],
                            "answer_mode": "choice_key",
                            "answer_value": "A",
                            "answer_keywords": ["核心规则"],
                            "analysis_template": "选择题解析：{{topic_title}}",
                        },
                        {
                            "id": "tpl_fill_custom",
                            "type": "fill",
                            "title": "自定义填空题",
                            "difficulty": 2,
                            "priority": 8,
                            "stem_template": "填空题：{{topic_title}}",
                            "answer_mode": "text",
                            "answer_template": "{{topic_title}}",
                            "answer_keywords": ["{{topic_title}}", "前置知识"],
                            "analysis_template": "填空题解析：{{topic_title}}",
                        },
                        {
                            "id": "tpl_short_custom",
                            "type": "short",
                            "title": "自定义简答题",
                            "difficulty": 3,
                            "priority": 6,
                            "stem_template": "简答题：{{topic_title}}",
                            "answer_mode": "text",
                            "answer_template": "先理解{{topic_title}}的核心规则，并结合前置知识来判断。",
                            "answer_keywords": ["{{topic_title}}", "核心规则", "前置知识"],
                            "analysis_template": "简答题解析：{{topic_title}}",
                        },
                    ],
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            state_path.write_text(json.dumps({"mastery": 0.4, "last_topic_id": "topic_999"}, ensure_ascii=False), encoding="utf-8")

            with patch.object(service, "TOPIC_CATALOG_PATH", topic_path):
                with patch.object(service, "MICRO_PRACTICE_TEMPLATES_PATH", template_path):
                    with patch.object(service, "MICRO_PRACTICE_STATE_PATH", state_path):
                        with patch.object(service, "MICRO_PRACTICE_LOG_PATH", log_path):
                            payload = service.build_micro_practice_payload(
                                {
                                    "capture_id": "cap_micro_001",
                                    "title": "for 循环基础",
                                    "question_count": 9,
                                }
                            )

        self.assertTrue(payload["ok"])
        self.assertEqual(payload["mode"], "micro_practice")
        self.assertEqual(payload["knowledge_point"]["id"], "topic_101")
        self.assertEqual(payload["question_count"], 3)
        self.assertEqual(len(payload["questions"]), 3)
        self.assertEqual(payload["knowledge_point"]["template_refs"], ["tpl_choice_custom", "tpl_fill_custom", "tpl_short_custom"])
        self.assertEqual(payload["questions"][0]["template_id"], "tpl_fill_custom")
        self.assertEqual(payload["questions"][1]["template_id"], "tpl_choice_custom")
        self.assertEqual(payload["questions"][2]["template_id"], "tpl_short_custom")
        self.assertEqual(payload["questions"][0]["stem"], "填空题：for 循环基础")
        self.assertEqual(payload["questions"][1]["stem"], "选择题：for 循环基础")
        self.assertEqual(payload["questions"][2]["stem"], "简答题：for 循环基础")
        self.assertEqual(payload["questions"][0]["type"], "fill")
        self.assertEqual(payload["questions"][1]["type"], "choice")
        self.assertEqual(payload["questions"][2]["type"], "short")
        self.assertEqual(payload["questions"][0]["difficulty"], 2)
        self.assertEqual(payload["questions"][1]["difficulty"], 1)
        self.assertEqual(payload["questions"][2]["difficulty"], 3)
        self.assertEqual(payload["state"]["mastery"], 0.4)
        self.assertEqual(payload["next_action"], "answer_questions")

    def test_build_micro_practice_payload_prefers_easier_templates_after_retry(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            state_path = Path(tmp_dir) / "micro_practice_state.json"
            log_path = Path(tmp_dir) / "micro_practice_log.jsonl"
            topic_path = Path(tmp_dir) / "topic_catalog.json"
            template_path = Path(tmp_dir) / "micro_practice_templates.json"
            topic_path.write_text(
                json.dumps(
                    [
                        {
                            "id": "topic_101",
                            "title": "for 循环基础",
                            "anchors": ["for", "循环"],
                            "prerequisites": ["变量", "条件判断"],
                            "related_topics": ["while 循环"],
                            "resource_targets": [{"type": "topic", "target": "topic_101"}],
                            "template_refs": [
                                "tpl_choice_custom",
                                "tpl_fill_custom",
                                "tpl_short_custom",
                            ],
                        }
                    ],
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            template_path.write_text(
                json.dumps(
                    [
                        {
                            "id": "tpl_choice_custom",
                            "type": "choice",
                            "title": "自定义选择题",
                            "difficulty": 1,
                            "priority": 10,
                            "stem_template": "选择题：{{topic_title}}",
                            "options_template": [
                                {"key": "A", "text": "先理解{{topic_title}}的核心规则"},
                                {"key": "B", "text": "直接跳过"},
                                {"key": "C", "text": "忽略前置知识"},
                            ],
                            "answer_mode": "choice_key",
                            "answer_value": "A",
                            "answer_keywords": ["核心规则"],
                            "analysis_template": "选择题解析：{{topic_title}}",
                        },
                        {
                            "id": "tpl_fill_custom",
                            "type": "fill",
                            "title": "自定义填空题",
                            "difficulty": 2,
                            "priority": 8,
                            "stem_template": "填空题：{{topic_title}}",
                            "answer_mode": "text",
                            "answer_template": "{{topic_title}}",
                            "answer_keywords": ["{{topic_title}}", "前置知识"],
                            "analysis_template": "填空题解析：{{topic_title}}",
                        },
                        {
                            "id": "tpl_short_custom",
                            "type": "short",
                            "title": "自定义简答题",
                            "difficulty": 3,
                            "priority": 6,
                            "stem_template": "简答题：{{topic_title}}",
                            "answer_mode": "text",
                            "answer_template": "先理解{{topic_title}}的核心规则，并结合前置知识来判断。",
                            "answer_keywords": ["{{topic_title}}", "核心规则", "前置知识"],
                            "analysis_template": "简答题解析：{{topic_title}}",
                        },
                    ],
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            state_path.write_text(
                json.dumps(
                    {
                        "mastery": 0.4,
                        "last_topic_id": "topic_101",
                        "last_result_level": "retry",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            with patch.object(service, "TOPIC_CATALOG_PATH", topic_path):
                with patch.object(service, "MICRO_PRACTICE_TEMPLATES_PATH", template_path):
                    with patch.object(service, "MICRO_PRACTICE_STATE_PATH", state_path):
                        with patch.object(service, "MICRO_PRACTICE_LOG_PATH", log_path):
                            payload = service.build_micro_practice_payload(
                                {
                                    "capture_id": "cap_micro_retry",
                                    "title": "for 循环基础",
                                    "question_count": 3,
                                }
                            )

        self.assertTrue(payload["ok"])
        self.assertEqual(payload["questions"][0]["template_id"], "tpl_choice_custom")
        self.assertEqual(payload["questions"][0]["difficulty"], 1)
        self.assertEqual(payload["questions"][0]["type"], "choice")
        self.assertEqual(payload["questions"][1]["template_id"], "tpl_fill_custom")
        self.assertEqual(payload["questions"][2]["template_id"], "tpl_short_custom")

    def test_submit_micro_practice_result_updates_state_and_logs(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            state_path = Path(tmp_dir) / "micro_practice_state.json"
            log_path = Path(tmp_dir) / "micro_practice_log.jsonl"
            topic_path = Path(tmp_dir) / "topic_catalog.json"
            topic_path.write_text(
                json.dumps(
                    [
                        {
                            "id": "topic_101",
                            "title": "for 循环基础",
                            "anchors": ["for", "循环"],
                            "prerequisites": ["变量", "条件判断"],
                            "related_topics": ["while 循环"],
                            "resource_targets": [{"type": "topic", "target": "topic_101"}],
                        }
                    ],
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

            with patch.object(service, "TOPIC_CATALOG_PATH", topic_path):
                with patch.object(service, "MICRO_PRACTICE_STATE_PATH", state_path):
                    with patch.object(service, "MICRO_PRACTICE_LOG_PATH", log_path):
                        result = service.submit_micro_practice_result(
                            {
                                "session_id": "mp_session_001",
                                "knowledge_point_id": "topic_101",
                                "questions": [
                                    {
                                        "id": "q1",
                                        "type": "choice",
                                        "answer": "A",
                                    },
                                    {
                                        "id": "q2",
                                        "type": "fill",
                                        "answer": "for 循环基础",
                                    },
                                ],
                                "answers": [
                                    {"submitted_answer": "A"},
                                    {"submitted_answer": "for 循环基础"},
                                ],
                            }
                        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["summary"]["correct_count"], 2)
        self.assertEqual(result["summary"]["result_level"], "passed")
        self.assertEqual(result["summary"]["next_action"], "next_topic")
        self.assertEqual(result["state"]["last_topic_id"], "topic_101")
        self.assertGreaterEqual(result["state"]["mastery"], 0.0)

    def test_micro_practice_scoring_handles_choice_text_and_short_answers(self):
        choice_score = service._score_micro_practice_answer(
            {
                "type": "choice",
                "answer": "A",
                "options": [
                    {"key": "A", "text": "先理解当前知识点的核心规则"},
                    {"key": "B", "text": "直接跳到最后答案"},
                ],
            },
            "先理解当前知识点的核心规则",
        )
        short_score = service._score_micro_practice_answer(
            {
                "type": "short",
                "answer": "先理解 for 循环基础 的核心规则，并结合前置知识和边界条件。",
                "accepted_keywords": ["for 循环基础", "核心规则", "前置知识", "边界条件"],
            },
            "我会先理解 for 循环基础 的核心规则，再看前置知识和边界条件。",
        )

        self.assertEqual(choice_score["status"], "correct")
        self.assertEqual(choice_score["score"], 1)
        self.assertEqual(short_score["status"], "correct")
        self.assertEqual(short_score["score"], 1)

    def test_answer_feedback_state_path_lives_under_history_dir(self):
        self.assertIn("01-项目计划", str(service.ANSWER_FEEDBACK_STATE_PATH))
        self.assertIn("_history", str(service.ANSWER_FEEDBACK_STATE_PATH))
        self.assertTrue(str(service.ANSWER_FEEDBACK_STATE_PATH).endswith("answer_feedback_state.json"))

    def test_matched_candidate_and_unmatched_states(self):
        synthetic_catalog = service._build_topic_catalog() + [
            {
                "id": "topic_999",
                "title": "候选样例",
                "anchors": ["锚测"],
                "prerequisites": [],
                "related_topics": [],
                "resource_targets": [{"type": "topic", "target": "topic_999"}],
            }
        ]

        with tempfile.TemporaryDirectory() as tmp_dir:
            catalog_path = Path(tmp_dir) / "topic_catalog.json"
            catalog_path.write_text(json.dumps(synthetic_catalog, ensure_ascii=False, indent=2), encoding="utf-8")
            with patch.object(service, "TOPIC_CATALOG_PATH", catalog_path):
                matched = service._build_topic_match_item("for 循环基础", "ocr")
                candidate = service._build_topic_match_item("这个锚测文本只算候选", "ocr")
                unmatched = service._build_topic_match_item("完全无关的文本", "ocr")

                self.assertEqual(matched["match_status"], "matched")
                self.assertIsNotNone(matched["matched_topic"])
                self.assertEqual(matched["matched_topic"]["id"], "topic_101")
                self.assertGreaterEqual(matched["rule_score"], 0.75)
                self.assertGreaterEqual(matched["ai_score"], 0.75)
                self.assertTrue(matched["resource_targets"])

                self.assertEqual(candidate["match_status"], "candidate")
                self.assertIsNone(candidate["matched_topic"])
                self.assertGreaterEqual(candidate["ai_score"], 0.35)
                self.assertLess(candidate["ai_score"], 0.75)
                self.assertTrue(candidate["candidates"])

                self.assertEqual(unmatched["match_status"], "unmatched")
                self.assertIsNone(unmatched["matched_topic"])
                self.assertLess(unmatched["ai_score"], 0.35)

    def test_build_knowledge_mapping_payload_applies_mapping_edits(self):
        synthetic_catalog = [
            {
                "id": "topic_101",
                "title": "for loop basics",
                "anchors": ["for", "loop"],
                "prerequisites": [],
                "related_topics": [],
                "resource_targets": [{"type": "topic", "target": "topic_101"}],
            }
        ]

        capture_payload = {
            "title": "demo",
            "url": "http://example.com",
            "timestamp": "2026-06-11T10:00:00+08:00",
            "blocks": [
                {
                    "id": "b1",
                    "text": "plain text",
                    "bbox": [0, 0, 20, 20],
                    "source": "ocr",
                }
            ],
            "mapping_edits": [
                {
                    "item_index": 0,
                    "match_status": "matched",
                    "matched_topic": {"id": "topic_101"},
                    "rule_score": 0.88,
                    "ai_score": 0.91,
                    "match_reason": "manual override",
                    "resource_targets": [{"type": "topic", "target": "topic_101"}],
                }
            ],
        }

        with tempfile.TemporaryDirectory() as tmp_dir:
            catalog_path = Path(tmp_dir) / "topic_catalog.json"
            catalog_path.write_text(json.dumps(synthetic_catalog, ensure_ascii=False, indent=2), encoding="utf-8")
            with patch.object(service, "TOPIC_CATALOG_PATH", catalog_path):
                payload = service.build_knowledge_mapping_payload(capture_payload)

        self.assertTrue(str(payload["capture_id"]).startswith("cap_20260611_1000000800_"))
        self.assertEqual(len(payload["items"]), 1)
        item = payload["items"][0]
        self.assertEqual(item["match_status"], "matched")
        self.assertEqual(item["matched_topic"]["id"], "topic_101")
        self.assertEqual(item["matched_topic"]["title"], "for loop basics")
        self.assertEqual(item["matched_topic"]["source"], "manual")
        self.assertEqual(item["rule_score"], 0.88)
        self.assertEqual(item["ai_score"], 0.91)
        self.assertEqual(item["match_reason"], "manual override")
        self.assertEqual(item["resource_targets"][0]["target"], "topic_101")

    def test_build_learning_entities_extracts_knowledge_term_and_formula(self):
        capture_payload = {
            "capture_id": "cap_entities_001",
            "title": "代数练习",
            "summary": "代数练习",
            "blocks": [
                {"id": "b1", "text": "for 寰幆鍩虹", "bbox": [0, 0, 80, 30], "source": "ocr"},
                {"id": "b2", "text": "E = mc^2", "bbox": [0, 40, 80, 30], "source": "ocr"},
                {"id": "b3", "text": "CPU", "bbox": [0, 80, 80, 30], "source": "ocr"},
            ],
            "knowledge_mapping": {
                "capture_id": "cap_entities_001",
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
                    },
                    {
                        "block_id": "b2",
                        "mapping_item_id": "m2",
                        "match_status": "unmatched",
                        "text": "E = mc^2",
                        "source_type": "ocr",
                        "ai_score": 0.12,
                    },
                    {
                        "block_id": "b3",
                        "mapping_item_id": "m3",
                        "match_status": "unmatched",
                        "text": "CPU",
                        "source_type": "ocr",
                        "ai_score": 0.10,
                    },
                ],
            },
        }

        entities = service.build_learning_entities(capture_payload)
        entity_kinds = {entity["kind"] for entity in entities}

        self.assertIn("knowledge_point", entity_kinds)
        self.assertIn("formula", entity_kinds)
        self.assertIn("term", entity_kinds)
        knowledge_entity = next(entity for entity in entities if entity["kind"] == "knowledge_point")
        self.assertEqual(knowledge_entity["topic_id"], "topic_101")
        self.assertEqual(knowledge_entity["mapping_item_id"], "m1")

    def test_build_ui_action_plan_includes_multi_agent_assistant_panel(self):
        capture_payload = {
            "capture_id": "cap_ui_plan_001",
            "title": "for 寰幆鍩虹",
            "summary": "for 寰幆鍩虹",
            "timestamp": "2026-06-15T10:00:00+08:00",
            "blocks": [
                {"id": "b1", "text": "for 寰幆鍩虹", "bbox": [0, 0, 80, 30], "source": "ocr"},
                {"id": "b2", "text": "E = mc^2", "bbox": [0, 40, 80, 30], "source": "ocr"},
            ],
            "knowledge_mapping": {
                "capture_id": "cap_ui_plan_001",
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
                    },
                    {
                        "block_id": "b2",
                        "mapping_item_id": "m2",
                        "match_status": "unmatched",
                        "text": "E = mc^2",
                        "source_type": "ocr",
                        "ai_score": 0.12,
                    },
                ],
            },
        }

        ui_plan = service._build_ui_action_plan(capture_payload)
        assistant_panel = ui_plan["assistant_panel"]

        self.assertEqual(assistant_panel["entry_mode"], "hybrid")
        self.assertEqual(assistant_panel["default_agent"], "planner_agent")
        self.assertEqual(len(assistant_panel["visible_agents"]), 6)
        self.assertGreaterEqual(len(assistant_panel["learning_entities"]), 2)
        self.assertIn("qa_agent", assistant_panel["agent_payloads"])
        self.assertIn("practice_agent", assistant_panel["agent_payloads"])
        self.assertTrue(ui_plan["recommended_sequence"])

    def test_formula_and_term_detection_handle_edge_cases(self):
        self.assertTrue(service._looks_like_formula_text("E = mc^2"))
        self.assertTrue(service._looks_like_formula_text(r"\frac{a}{b} = c"))
        self.assertFalse(service._looks_like_formula_text("public static void main"))
        self.assertFalse(service._looks_like_term_text("public static void main"))
        self.assertTrue(service._looks_like_term_text("CPU"))
        self.assertTrue(service._looks_like_term_text("牛顿定理"))
        self.assertFalse(service._looks_like_term_text("E = mc^2"))

    def test_spark_client_fills_local_candidates_when_api_returns_empty(self):
        catalog = service._build_topic_catalog()

        with patch.object(
            SparkClient,
            "_post_json",
            return_value={"code": 0, "choices": [{"message": {"content": "{\"candidates\": []}"}}]},
        ):
            client = SparkClient(api_password="dummy")
            result = client.suggest_topics(
                text="完全无关的文本",
                source_type="screen",
                topic_catalog=catalog,
                rule_candidates=[],
            )

        self.assertGreaterEqual(len(result), 1)
        self.assertLessEqual(len(result), 3)
        self.assertTrue(all(item["source"] == "ai" for item in result))
        self.assertTrue(all(item["id"] for item in result))

    def test_spark_client_keeps_real_model_candidates(self):
        catalog = service._build_topic_catalog()

        with patch.object(
            SparkClient,
            "_post_json",
            return_value={
                "code": 0,
                "choices": [
                    {
                        "message": {
                            "content": "{\"candidates\": [{\"id\": \"topic_101\", \"title\": \"for 循环基础\", \"score\": 0.95, \"match_reason\": \"模型命中\", \"source\": \"ai\", \"rank\": 1}]}"
                        }
                    }
                ],
            },
        ):
            client = SparkClient(api_password="dummy")
            result = client.suggest_topics(
                text="for 循环基础",
                source_type="screen",
                topic_catalog=catalog,
                rule_candidates=[],
            )

        self.assertGreaterEqual(len(result), 1)
        self.assertEqual(result[0]["id"], "topic_101")
        self.assertEqual(result[0]["score"], 0.95)
        self.assertEqual(result[0]["match_reason"], "模型命中")

    def test_spark_client_generate_answer_contract_builds_prompt_and_normalizes_response(self):
        catalog = service._build_topic_catalog()
        captured = {}

        def fake_post_json(payload):
            captured["payload"] = payload
            return {
                "code": 0,
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "status": "matched",
                                    "topic_id": "topic_101",
                                    "topic_title": "for 循环基础",
                                    "card_point": "你卡在循环条件",
                                    "explanation": "先解释原因",
                                    "answer": "正确答案是先看边界条件。",
                                    "resources": [
                                        {"title": "循环基础", "target": "topic_101", "type": "topic", "url": ""},
                                        {"title": "循环文章", "target": "for-loop-basics", "type": "article"},
                                    ],
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ],
            }

        client = SparkClient(api_password="dummy")
        with patch.object(SparkClient, "_post_json", side_effect=fake_post_json):
            result = client.generate_answer_contract(
                context={
                    "title": "for 循环基础",
                    "summary": "for 循环基础",
                    "selected_text": "for 循环基础",
                },
                topic_catalog=catalog,
                draft_contract={
                    "status": "matched",
                    "topic_id": "topic_101",
                    "topic_title": "for 循环基础",
                    "card_point": "draft card point",
                    "explanation": "draft explanation",
                    "answer": "draft answer",
                    "resources": [{"title": "循环基础", "target": "topic_101", "type": "topic", "url": "/resource/topic/topic_101"}],
                },
            )

        self.assertIn("messages", captured["payload"])
        self.assertIn("先解释再给答案", captured["payload"]["messages"][0]["content"])
        self.assertIn("output_order", captured["payload"]["messages"][1]["content"])
        self.assertEqual(captured["payload"]["response_format"]["type"], "json_object")
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["output_order"], ["card_point", "explanation", "answer", "resources"])
        self.assertIn("你卡在循环条件", result["card_point"])
        self.assertEqual(result["resources"][0]["url"], "/resource/topic/topic_101")
        self.assertEqual(result["resources"][1]["url"], "/resource/article/for-loop-basics")

    def test_spark_client_generate_answer_contract_includes_correction_context(self):
        catalog = service._build_topic_catalog()
        captured = {}

        def fake_post_json(payload):
            captured["payload"] = payload
            return {"code": 0, "choices": [{"message": {"content": "{}"}}]}

        client = SparkClient(api_password="dummy")
        with patch.object(SparkClient, "_post_json", side_effect=fake_post_json):
            client.generate_answer_contract(
                context={
                    "title": "for 循环基础",
                    "summary": "我不懂前置知识是什么",
                    "error_type": "prerequisite_missing",
                    "correction_mode": "prerequisite_first",
                    "next_step": "先看一遍前置知识点",
                },
                topic_catalog=catalog,
                draft_contract={"status": "matched", "topic_title": "for 循环基础"},
            )

        payload_text = json.dumps(captured["payload"], ensure_ascii=False)
        self.assertIn("error_type", payload_text)
        self.assertIn("correction_mode", payload_text)
        self.assertIn("next_step", payload_text)
        self.assertIn("前置知识", payload_text)

    def test_spark_client_generate_answer_contract_includes_feedback_context(self):
        catalog = service._build_topic_catalog()
        captured = {}

        def fake_post_json(payload):
            captured["payload"] = payload
            return {"code": 0, "choices": [{"message": {"content": "{}"}}]}

        client = SparkClient(api_password="dummy")
        with patch.object(SparkClient, "_post_json", side_effect=fake_post_json):
            client.generate_answer_contract(
                context={
                    "title": "for 循环基础",
                    "summary": "我不懂前置知识是什么",
                    "feedback_count": 2,
                    "feedback_level": "reduced",
                },
                topic_catalog=catalog,
                draft_contract={"status": "matched", "topic_title": "for 循环基础"},
            )

        payload_text = json.dumps(captured["payload"], ensure_ascii=False)
        self.assertIn("feedback_count", payload_text)
        self.assertIn("feedback_level", payload_text)
        self.assertIn("reduced", payload_text)

    def test_build_answer_contract_payload_prefers_spark_contract_when_available(self):
        capture_payload = {
            "title": "for 循环基础",
            "url": "http://example.com",
            "summary": "for 循环基础",
            "timestamp": "2026-06-11T12:00:00+08:00",
            "blocks": [
                {
                    "id": "b1",
                    "type": "ocr_text",
                    "text": "for 循环基础",
                    "bbox": [0, 0, 120, 40],
                    "confidence": 0.95,
                }
            ],
        }

        spark_contract = {
            "status": "candidate",
            "topic_id": "topic_101",
            "topic_title": "for 循环基础",
            "card_point": "模型卡点",
            "explanation": "模型解释",
            "answer": "模型答案",
            "resources": [
                {"title": "循环基础", "target": "topic_101", "type": "topic", "url": "/resource/topic/topic_101"}
            ],
        }

        dummy_client = SparkClient(api_password="dummy")
        with patch.object(service.SparkClient, "from_env", return_value=dummy_client):
            with patch.object(SparkClient, "generate_answer_contract", return_value=spark_contract) as mocked_generate:
                answer_contract = service.build_answer_contract_payload(capture_payload)

        self.assertTrue(mocked_generate.called)
        self.assertEqual(answer_contract["status"], "candidate")
        self.assertEqual(answer_contract["card_point"], "模型卡点")
        self.assertEqual(answer_contract["explanation"], "模型解释")
        self.assertEqual(answer_contract["answer"], "模型答案")
        self.assertEqual(answer_contract["resources"][0]["url"], "/resource/topic/topic_101")

    def test_build_answer_contract_payload_keeps_base_contract_when_spark_contract_is_empty(self):
        capture_payload = {
            "title": "for 循环基础",
            "url": "http://example.com",
            "summary": "for 循环基础",
            "timestamp": "2026-06-11T12:00:00+08:00",
            "blocks": [
                {
                    "id": "b1",
                    "type": "ocr_text",
                    "text": "for 循环基础",
                    "bbox": [0, 0, 120, 40],
                    "confidence": 0.95,
                }
            ],
        }

        spark_contract = {
            "status": "unmatched",
            "topic_id": None,
            "topic_title": None,
            "card_point": "",
            "explanation": "",
            "answer": "",
            "resources": [],
        }

        dummy_client = SparkClient(api_password="dummy")
        with patch.object(service.SparkClient, "from_env", return_value=dummy_client):
            with patch.object(SparkClient, "generate_answer_contract", return_value=spark_contract):
                answer_contract = service.build_answer_contract_payload(capture_payload)

        self.assertEqual(answer_contract["status"], "matched")
        self.assertIn("for 循环基础", answer_contract["card_point"])
        self.assertIn("核心规则", answer_contract["answer"])

    def test_build_answer_contract_payload_keeps_base_sections_when_model_returns_only_answer(self):
        capture_payload = {
            "title": "for 寰幆鍩虹",
            "url": "http://example.com",
            "summary": "for 寰幆鍩虹",
            "timestamp": "2026-06-11T12:05:00+08:00",
            "blocks": [
                {
                    "id": "b1",
                    "type": "ocr_text",
                    "text": "for 寰幆鍩虹",
                    "bbox": [0, 0, 120, 40],
                    "confidence": 0.95,
                }
            ],
        }

        spark_contract = {
            "answer": "模型只给结论",
        }

        dummy_client = SparkClient(api_password="dummy")
        with patch.object(service.SparkClient, "from_env", return_value=dummy_client):
            with patch.object(SparkClient, "generate_answer_contract", return_value=spark_contract):
                answer_contract = service.build_answer_contract_payload(capture_payload)

        self.assertEqual(answer_contract["status"], "matched")
        self.assertIn("卡在", answer_contract["card_point"])
        self.assertIn("前置知识", answer_contract["explanation"])
        self.assertEqual(answer_contract["answer"], "模型只给结论")
        self.assertGreaterEqual(len(answer_contract["resources"]), 1)
        self.assertEqual(answer_contract["output_order"], ["card_point", "explanation", "answer", "resources"])

    def test_build_answer_contract_payload_keeps_fixed_output_order_when_model_shuffles_sections(self):
        capture_payload = {
            "title": "for 寰幆鍩虹",
            "url": "http://example.com",
            "summary": "for 寰幆鍩虹",
            "timestamp": "2026-06-11T12:06:00+08:00",
            "blocks": [
                {
                    "id": "b1",
                    "type": "ocr_text",
                    "text": "for 寰幆鍩虹",
                    "bbox": [0, 0, 120, 40],
                    "confidence": 0.95,
                }
            ],
        }

        spark_contract = {
            "status": "matched",
            "topic_id": "topic_101",
            "topic_title": "for 寰幆鍩虹",
            "output_order": ["answer", "card_point", "resources", "explanation"],
            "card_point": "模型卡点",
            "explanation": "模型解释",
            "answer": "模型答案",
            "resources": [
                {"title": "寰幆鍩虹", "target": "topic_101", "type": "topic", "url": "/resource/topic/topic_101"}
            ],
        }

        dummy_client = SparkClient(api_password="dummy")
        with patch.object(service.SparkClient, "from_env", return_value=dummy_client):
            with patch.object(SparkClient, "generate_answer_contract", return_value=spark_contract):
                answer_contract = service.build_answer_contract_payload(capture_payload)

        self.assertEqual(answer_contract["output_order"], ["card_point", "explanation", "answer", "resources"])
        self.assertEqual(answer_contract["card_point"], "模型卡点")
        self.assertEqual(answer_contract["explanation"], "模型解释")
        self.assertEqual(answer_contract["answer"], "模型答案")
        self.assertEqual(answer_contract["resources"][0]["url"], "/resource/topic/topic_101")

    def test_build_answer_contract_payload_keeps_topic_resources_when_model_resources_are_empty(self):
        capture_payload = {
            "title": "for 寰幆鍩虹",
            "url": "http://example.com",
            "summary": "for 寰幆鍩虹",
            "timestamp": "2026-06-11T12:07:00+08:00",
            "blocks": [
                {
                    "id": "b1",
                    "type": "ocr_text",
                    "text": "for 寰幆鍩虹",
                    "bbox": [0, 0, 120, 40],
                    "confidence": 0.95,
                }
            ],
        }

        spark_contract = {
            "status": "matched",
            "topic_id": "topic_101",
            "topic_title": "for 寰幆鍩虹",
            "card_point": "模型卡点",
            "explanation": "模型解释",
            "answer": "模型答案",
            "resources": [],
        }

        dummy_client = SparkClient(api_password="dummy")
        with patch.object(service.SparkClient, "from_env", return_value=dummy_client):
            with patch.object(SparkClient, "generate_answer_contract", return_value=spark_contract):
                answer_contract = service.build_answer_contract_payload(capture_payload)

        self.assertEqual(answer_contract["status"], "matched")
        self.assertGreaterEqual(len(answer_contract["resources"]), 1)
        self.assertEqual(answer_contract["resources"][0]["url"], "/resource/topic/topic_101")

    def test_build_answer_contract_payload_includes_error_type_and_next_step(self):
        capture_payload = {
            "title": "for 循环基础",
            "url": "http://example.com",
            "summary": "我不懂前置知识是什么",
            "question": "我不懂前置知识是什么",
            "timestamp": "2026-06-11T12:08:00+08:00",
            "blocks": [
                {
                    "id": "b1",
                    "type": "ocr_text",
                    "text": "我不懂前置知识是什么",
                    "bbox": [0, 0, 120, 40],
                    "confidence": 0.95,
                }
            ],
        }

        state_path = service.ANSWER_FEEDBACK_STATE_PATH
        original_state = state_path.read_text(encoding="utf-8") if state_path.exists() else None
        try:
            if state_path.exists():
                state_path.unlink()
            dummy_client = SparkClient(api_password="dummy")
            with patch.object(service.SparkClient, "from_env", return_value=dummy_client):
                with patch.object(SparkClient, "generate_answer_contract", return_value={}):
                    answer_contract = service.build_answer_contract_payload(capture_payload)

            self.assertEqual(answer_contract["error_type"], "prerequisite_missing")
            self.assertEqual(answer_contract["correction_mode"], "prerequisite_first")
            self.assertIn("前置知识", answer_contract["explanation"])
            self.assertIn("下一步", answer_contract["next_step"])
            self.assertIn("前置知识", answer_contract["answer"])
        finally:
            if original_state is None:
                if state_path.exists():
                    state_path.unlink()
            else:
                state_path.write_text(original_state, encoding="utf-8")

    def test_build_answer_contract_payload_tracks_feedback_count_for_repeated_question(self):
        capture_payload = {
            "title": "for 循环基础",
            "url": "http://example.com",
            "summary": "我不懂前置知识是什么",
            "question": "我不懂前置知识是什么",
            "timestamp": "2026-06-11T12:09:00+08:00",
            "blocks": [
                {
                    "id": "b1",
                    "type": "ocr_text",
                    "text": "我不懂前置知识是什么",
                    "bbox": [0, 0, 120, 40],
                    "confidence": 0.95,
                }
            ],
        }

        state_path = service.ANSWER_FEEDBACK_STATE_PATH
        original_state = state_path.read_text(encoding="utf-8") if state_path.exists() else None
        try:
            if state_path.exists():
                state_path.unlink()
            dummy_client = SparkClient(api_password="dummy")
            with patch.object(service.SparkClient, "from_env", return_value=dummy_client):
                with patch.object(SparkClient, "generate_answer_contract", return_value={}):
                    first = service.build_answer_contract_payload(capture_payload)
                    second = service.build_answer_contract_payload(capture_payload)

            self.assertEqual(first["feedback_count"], 1)
            self.assertEqual(first["feedback_level"], "normal")
            self.assertEqual(second["feedback_count"], 2)
            self.assertEqual(second["feedback_level"], "reduced")
            self.assertTrue(state_path.exists())
        finally:
            if original_state is None:
                if state_path.exists():
                    state_path.unlink()
            else:
                state_path.write_text(original_state, encoding="utf-8")

    def test_build_answer_contract_payload_appends_feedback_record(self):
        capture_payload = {
            "title": "for 循环基础",
            "url": "http://example.com",
            "summary": "我不懂前置知识是什么",
            "question": "我不懂前置知识是什么",
            "timestamp": "2026-06-11T12:14:00+08:00",
            "blocks": [
                {
                    "id": "b1",
                    "type": "ocr_text",
                    "text": "我不懂前置知识是什么",
                    "bbox": [0, 0, 120, 40],
                    "confidence": 0.95,
                }
            ],
        }

        state_path = service.ANSWER_FEEDBACK_STATE_PATH
        log_path = service.ANSWER_FEEDBACK_LOG_PATH
        original_state = state_path.read_text(encoding="utf-8") if state_path.exists() else None
        original_log = log_path.read_text(encoding="utf-8") if log_path.exists() else None
        try:
            if state_path.exists():
                state_path.unlink()
            if log_path.exists():
                log_path.unlink()
            dummy_client = SparkClient(api_password="dummy")
            with patch.object(service.SparkClient, "from_env", return_value=dummy_client):
                with patch.object(SparkClient, "generate_answer_contract", return_value={}):
                    answer_contract = service.build_answer_contract_payload(capture_payload)

            self.assertTrue(log_path.exists())
            lines = [line for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(lines), 1)
            record = json.loads(lines[0])
            self.assertEqual(record["error_type"], answer_contract["error_type"])
            self.assertEqual(record["correction_mode"], answer_contract["correction_mode"])
            self.assertEqual(record["feedback_count"], answer_contract["feedback_count"])
            self.assertEqual(record["feedback_level"], answer_contract["feedback_level"])
            self.assertEqual(record["boundary_case"], answer_contract["boundary_case"])
            self.assertEqual(record["priority_error_type"], answer_contract["priority_error_type"])
        finally:
            if original_state is None:
                if state_path.exists():
                    state_path.unlink()
            else:
                state_path.write_text(original_state, encoding="utf-8")
            if original_log is None:
                if log_path.exists():
                    log_path.unlink()
            else:
                log_path.write_text(original_log, encoding="utf-8")

    def test_build_answer_contract_payload_marks_partial_correct_answers(self):
        capture_payload = {
            "title": "for 循环基础",
            "url": "http://example.com",
            "summary": "for 循环基础",
            "question": "请判断我这个答案是否部分正确",
            "submitted_answer": "我已经写对了循环头部，但是还差最后一步",
            "timestamp": "2026-06-11T12:11:00+08:00",
            "blocks": [
                {
                    "id": "b1",
                    "type": "ocr_text",
                    "text": "for 循环基础",
                    "bbox": [0, 0, 120, 40],
                    "confidence": 0.95,
                }
            ],
        }

        dummy_client = SparkClient(api_password="dummy")
        with patch.object(service.SparkClient, "from_env", return_value=dummy_client):
            with patch.object(SparkClient, "generate_answer_contract", return_value={}):
                answer_contract = service.build_answer_contract_payload(capture_payload)

        self.assertEqual(answer_contract["boundary_case"], "partial_correct")
        self.assertEqual(answer_contract["priority_error_type"], "concept_confusion")
        self.assertEqual(answer_contract["correction_mode"], "partial_correct")
        self.assertIn("答对了一部分", answer_contract["card_point"])
        self.assertIn("只补缺的那一小块", answer_contract["explanation"])

    def test_build_answer_contract_payload_prioritizes_multiple_errors(self):
        capture_payload = {
            "title": "for 循环基础",
            "url": "http://example.com",
            "summary": "for 循环基础",
            "question": "我既不懂前置知识，也不知道怎么操作",
            "submitted_answer": "我不知道怎么做，还看不懂概念",
            "timestamp": "2026-06-11T12:12:00+08:00",
            "blocks": [
                {
                    "id": "b1",
                    "type": "ocr_text",
                    "text": "for 循环基础",
                    "bbox": [0, 0, 120, 40],
                    "confidence": 0.95,
                }
            ],
        }

        dummy_client = SparkClient(api_password="dummy")
        with patch.object(service.SparkClient, "from_env", return_value=dummy_client):
            with patch.object(SparkClient, "generate_answer_contract", return_value={}):
                answer_contract = service.build_answer_contract_payload(capture_payload)

        self.assertEqual(answer_contract["boundary_case"], "multi_error")
        self.assertEqual(answer_contract["priority_error_type"], "step_error")
        self.assertEqual(answer_contract["correction_mode"], "multi_error_priority")
        self.assertIn("优先级", answer_contract["card_point"])
        self.assertIn("最优先的那个错误", answer_contract["next_step"])

    def test_build_answer_contract_payload_falls_back_when_boundary_is_unknown(self):
        capture_payload = {
            "title": "完全无关",
            "url": "http://example.com",
            "summary": "完全无关",
            "question": "请帮我判断",
            "submitted_answer": "",
            "timestamp": "2026-06-11T12:13:00+08:00",
            "blocks": [
                {
                    "id": "b1",
                    "type": "ocr_text",
                    "text": "完全无关文本",
                    "bbox": [0, 0, 120, 40],
                    "confidence": 0.95,
                }
            ],
        }

        dummy_client = SparkClient(api_password="dummy")
        with patch.object(service.SparkClient, "from_env", return_value=dummy_client):
            with patch.object(SparkClient, "generate_answer_contract", return_value={}):
                answer_contract = service.build_answer_contract_payload(capture_payload)

        self.assertEqual(answer_contract["boundary_case"], "fallback_unknown")
        self.assertEqual(answer_contract["priority_error_type"], "unknown")
        self.assertEqual(answer_contract["correction_mode"], "fallback_unknown")
        self.assertIn("不能稳定判断", answer_contract["card_point"])
        self.assertIn("最通用的讲法", answer_contract["explanation"])

    def test_build_answer_contract_payload_ignores_placeholder_topic_title(self):
        capture_payload = {
            "title": "完全无关",
            "url": "http://example.com/unmatched",
            "summary": "完全无关文本",
            "timestamp": "2026-06-11T12:10:00+08:00",
            "blocks": [
                {
                    "id": "b1",
                    "type": "ocr_text",
                    "text": "完全无关文本",
                    "bbox": [0, 0, 120, 40],
                    "confidence": 0.95,
                }
            ],
        }

        spark_contract = {
            "status": "candidate",
            "topic_id": None,
            "topic_title": "????",
            "card_point": "????",
            "explanation": "",
            "answer": "",
            "resources": [],
        }

        dummy_client = SparkClient(api_password="dummy")
        with patch.object(service.SparkClient, "from_env", return_value=dummy_client):
            with patch.object(SparkClient, "generate_answer_contract", return_value=spark_contract):
                answer_contract = service.build_answer_contract_payload(capture_payload)

        self.assertNotEqual(answer_contract["topic_title"], "????")
        self.assertNotIn("????", answer_contract["card_point"])

    def test_spark_is_not_called_for_candidate_states(self):
        synthetic_catalog = service._build_topic_catalog() + [
            {
                "id": "topic_999",
                "title": "候选样例",
                "anchors": ["锚测"],
                "prerequisites": [],
                "related_topics": [],
                "resource_targets": [{"type": "topic", "target": "topic_999"}],
            }
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            catalog_path = Path(tmp_dir) / "topic_catalog.json"
            catalog_path.write_text(json.dumps(synthetic_catalog, ensure_ascii=False, indent=2), encoding="utf-8")
            with patch.object(service, "TOPIC_CATALOG_PATH", catalog_path):
                with patch.object(SparkClient, "from_env", return_value=SparkClient(api_password="dummy")):
                    with patch.object(SparkClient, "suggest_topics") as mocked_suggest:
                        result = service._build_topic_match_item("这个锚测文本只算候选", "ocr")

        self.assertEqual(result["match_status"], "candidate")
        self.assertFalse(mocked_suggest.called)

    def test_capture_response_exposes_ui_contract(self):
        payload = {
            "capture_id": "cap_test_001",
            "blocks": [{"id": "b1", "type": "paragraph", "text": "hello", "bbox": [0, 0, 10, 10], "confidence": 1.0}],
            "knowledge_mapping": {
                "capture_id": "cap_test_001",
                "items": [
                    {"match_status": "matched"},
                    {"match_status": "candidate"},
                    {"match_status": "unmatched"},
                ],
            },
        }

        response = server._build_capture_response_payload(payload)

        self.assertIn("ui_contract", response)
        self.assertEqual(response["ui_contract"]["version"], "1.0")
        self.assertEqual(response["ui_contract"]["capture_id"], "cap_test_001")
        self.assertEqual(response["ui_contract"]["counts"]["blocks"], 1)
        self.assertEqual(response["ui_contract"]["counts"]["mapping_items"], 3)
        self.assertEqual(response["ui_contract"]["counts"]["matched"], 1)
        self.assertEqual(response["ui_contract"]["counts"]["candidate"], 1)
        self.assertEqual(response["ui_contract"]["counts"]["unmatched"], 1)

    def test_capture_response_includes_selected_overlay_item(self):
        payload = {
            "capture_id": "cap_selected_001",
            "blocks": [{"id": "b1", "type": "paragraph", "text": "hello", "bbox": [0, 0, 10, 10], "confidence": 1.0}],
            "knowledge_mapping": {
                "capture_id": "cap_selected_001",
                "items": [
                    {
                        "block_id": "b1",
                        "mapping_item_id": "m1",
                        "match_status": "matched",
                    }
                ],
            },
        }

        previous_selected = server._get_selected_item()
        try:
            server._set_selected_item(block_id="b1", mapping_item_id="m1")
            response = server._build_capture_response_payload(payload)
        finally:
            server._set_selected_item(
                block_id=previous_selected.get("block_id"),
                mapping_item_id=previous_selected.get("mapping_item_id"),
            )

        self.assertEqual(response["ui_contract"]["selected_block_id"], "b1")
        self.assertEqual(response["ui_contract"]["selected_mapping_item_id"], "m1")

    def test_capture_response_removes_screenshot_but_keeps_contract(self):
        payload = {
            "capture_id": "cap_test_002",
            "screenshot_base64": "abc123",
            "blocks": [],
            "knowledge_mapping": {"capture_id": "cap_test_002", "items": []},
        }

        response = server._build_capture_response_payload(payload)

        self.assertNotIn("screenshot_base64", response)
        self.assertIn("ui_contract", response)
        self.assertEqual(response["ui_contract"]["capture_id"], "cap_test_002")

    def test_build_answer_contract_payload_uses_matched_topic_resources(self):
        synthetic_catalog = [
            {
                "id": "topic_101",
                "title": "for 循环基础",
                "anchors": ["for", "循环"],
                "prerequisites": ["变量", "条件判断"],
                "related_topics": ["while 循环"],
                "resource_targets": [
                    {"type": "topic", "target": "topic_101"},
                    {"type": "article", "target": "for-loop-basics"},
                ],
            }
        ]
        capture_payload = {
            "title": "for 循环基础",
            "url": "http://example.com",
            "summary": "for 循环基础",
            "timestamp": "2026-06-11T12:00:00+08:00",
            "blocks": [
                {
                    "id": "b1",
                    "type": "ocr_text",
                    "text": "for 循环基础",
                    "bbox": [0, 0, 120, 40],
                    "confidence": 0.95,
                }
            ],
        }

        with tempfile.TemporaryDirectory() as tmp_dir:
            catalog_path = Path(tmp_dir) / "topic_catalog.json"
            catalog_path.write_text(json.dumps(synthetic_catalog, ensure_ascii=False, indent=2), encoding="utf-8")
            with patch.object(service, "TOPIC_CATALOG_PATH", catalog_path):
                answer_contract = service.build_answer_contract_payload(capture_payload)

        self.assertEqual(answer_contract["version"], "1.0")
        self.assertEqual(answer_contract["output_order"], ["card_point", "explanation", "answer", "resources"])
        self.assertEqual(answer_contract["status"], "matched")
        self.assertIn("for 循环基础", answer_contract["card_point"])
        self.assertIn("前置知识", answer_contract["explanation"])
        self.assertIn("核心规则", answer_contract["answer"])
        self.assertGreaterEqual(len(answer_contract["resources"]), 1)
        self.assertEqual(answer_contract["resources"][0]["target"], "topic_101")
        self.assertEqual(answer_contract["resources"][0]["url"], "/resource/topic/topic_101")

    def test_build_answer_contract_payload_falls_back_for_unmatched_content(self):
        capture_payload = {
            "title": "完全无关",
            "url": "http://example.com/unmatched",
            "summary": "完全无关",
            "timestamp": "2026-06-11T12:10:00+08:00",
            "blocks": [
                {
                    "id": "b1",
                    "type": "ocr_text",
                    "text": "完全无关文本",
                    "bbox": [0, 0, 120, 40],
                    "confidence": 0.95,
                }
            ],
        }

        answer_contract = service.build_answer_contract_payload(capture_payload)

        self.assertEqual(answer_contract["status"], "unmatched")
        self.assertIn("当前内容还没有稳定命中明确错误类型", answer_contract["card_point"])
        self.assertIn("提炼题目中的关键词", answer_contract["answer"])
        self.assertEqual(answer_contract["resources"], [])

    def test_preview_html_includes_ui_contract_script(self):
        payload = {
            "capture_id": "cap_test_003",
            "title": "示例标题",
            "url": "http://example.com",
            "summary": "示例摘要",
            "page_type": "article",
            "window_type": "browser",
            "viewport": {"width": 100, "height": 80},
            "blocks": [{"id": "b1", "type": "paragraph", "text": "hello", "bbox": [0, 0, 10, 10], "confidence": 1.0}],
            "knowledge_mapping": {
                "capture_id": "cap_test_003",
                "items": [{"match_status": "unmatched", "text": "hello"}],
            },
            "ui_contract": {
                "version": "1.0",
                "capture_id": "cap_test_003",
                "editable_fields": ["match_status"],
                "actions": ["confirm_mapping"],
                "counts": {"blocks": 1, "mapping_items": 1, "matched": 0, "candidate": 0, "unmatched": 1},
            },
        }

        html = server._build_preview_html(payload)

        self.assertIn('id="uiContractData"', html)
        self.assertIn('id="answerContractData"', html)
        self.assertIn("window.__SCREEN_AGENT_UI__", html)
        self.assertIn("screen-agent-ui-change", html)
        self.assertIn('id="editPanel"', html)
        self.assertIn('id="editMatchStatus"', html)
        self.assertIn('id="editResourceTargets"', html)
        self.assertIn('data-mapping-topic=', html)
        self.assertIn('data-mapping-rule-score=', html)
        self.assertIn('data-mapping-resource-targets=', html)

    def test_capture_response_exposes_answer_contract(self):
        payload = {
            "capture_id": "cap_test_004",
            "blocks": [{"id": "b1", "type": "paragraph", "text": "hello", "bbox": [0, 0, 10, 10], "confidence": 1.0}],
            "knowledge_mapping": {
                "capture_id": "cap_test_004",
                "items": [
                    {
                        "match_status": "matched",
                        "matched_topic": {
                            "id": "topic_101",
                            "title": "for 循环基础",
                            "resource_targets": [{"type": "topic", "target": "topic_101"}],
                        },
                        "resource_targets": [{"type": "topic", "target": "topic_101"}],
                    }
                ],
            },
        }

        response = server._build_capture_response_payload(payload)

        self.assertIn("answer_contract", response)
        self.assertEqual(response["answer_contract"]["output_order"][0], "card_point")
        self.assertTrue(response["answer_contract"]["resources"])

    def test_micro_practice_route_returns_practice_payload(self):
        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {}

        def fake_send_json(status, payload):
            captured["status"] = status
            captured["payload"] = payload

        handler.path = "/micro-practice?topic_id=topic_101&question_count=2"
        handler.command = "GET"
        handler.headers = {}
        handler._send_json = fake_send_json
        handler._send_html = lambda status, html: captured.update({"html_status": status, "html": html})
        handler.send_response = lambda status: captured.update({"response_status": status})
        handler.send_header = lambda *args, **kwargs: None
        handler.end_headers = lambda: None
        handler.wfile = io.BytesIO()

        with patch.object(
            service,
            "build_micro_practice_payload",
            return_value={
                "ok": True,
                "mode": "micro_practice",
                "session_id": "mp_test",
                "knowledge_point": {"id": "topic_101", "title": "for 循环基础"},
                "question_count": 2,
                "questions": [],
                "state": {"last_topic_id": "topic_101", "mastery": 0.2},
                "next_action": "answer_questions",
            },
        ):
            handler.do_GET()

        self.assertEqual(captured["status"], 200)
        self.assertEqual(captured["payload"]["mode"], "micro_practice")
        self.assertEqual(captured["payload"]["knowledge_point"]["id"], "topic_101")

    def test_micro_practice_submit_route_returns_submission_result(self):
        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {}

        def fake_send_json(status, payload):
            captured["status"] = status
            captured["payload"] = payload

        handler.path = "/micro-practice/submit"
        handler.command = "POST"
        handler.headers = {"Content-Length": "2", "Content-Type": "application/json"}
        handler._send_json = fake_send_json
        handler._send_html = lambda status, html: captured.update({"html_status": status, "html": html})
        handler.send_response = lambda status: captured.update({"response_status": status})
        handler.send_header = lambda *args, **kwargs: None
        handler.end_headers = lambda: None
        handler.rfile = io.BytesIO(b"{}")
        handler.wfile = io.BytesIO()

        with patch.object(
            service,
            "submit_micro_practice_result",
            return_value={
                "ok": True,
                "session_id": "mp_test",
                "knowledge_point": {"id": "topic_101", "title": "for 循环基础"},
                "summary": {
                    "correct_count": 1,
                    "partial_count": 0,
                    "total_count": 1,
                    "accuracy": 1.0,
                    "result_level": "passed",
                    "next_action": "next_topic",
                },
                "results": [],
                "state": {"mastery": 0.6, "last_topic_id": "topic_101"},
            },
        ):
            handler.do_POST()

        self.assertEqual(captured["status"], 200)
        self.assertEqual(captured["payload"]["summary"]["result_level"], "passed")
        self.assertEqual(captured["payload"]["summary"]["next_action"], "next_topic")

    def test_answer_entry_html_renders_ordered_sections(self):
        answer_contract = {
            "status": "matched",
            "card_point": "你卡在循环条件",
            "explanation": "先解释原因",
            "answer": "再给答案",
            "resources": [
                {"title": "循环基础", "target": "topic_101", "type": "topic", "url": "/resource/topic/topic_101"}
            ],
        }

        html = server._build_answer_entry_html(question="为什么 for 循环会这样", answer_contract=answer_contract)

        self.assertIn('action="/answer"', html)
        self.assertIn('id="answerContractData"', html)
        self.assertIn('href="/capture/preview"', html)
        self.assertIn('href="/resource/topic/topic_101"', html)
        result_section_start = html.find('<section class="result-card">')
        result_section_html = html[result_section_start:]
        self.assertLess(result_section_html.find('<p class="field-label">卡点</p>'), result_section_html.find('<p class="field-label">解释</p>'))
        self.assertLess(result_section_html.find('<p class="field-label">解释</p>'), result_section_html.find('<p class="field-label">答案</p>'))
        self.assertLess(result_section_html.find('<p class="field-label">答案</p>'), result_section_html.find('<p class="field-label">资源</p>'))

    def test_answer_route_get_renders_html_result(self):
        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {}

        def fake_send_html(status, html):
            captured["status"] = status
            captured["html"] = html

        handler.path = "/answer?question=%E4%B8%BA%E4%BB%80%E4%B9%88for%E5%BE%AA%E7%8E%AF"
        handler.command = "GET"
        handler.headers = {}
        handler._send_html = fake_send_html
        handler._send_json = lambda status, payload: captured.update({"json_status": status, "json_payload": payload})
        handler.send_response = lambda status: captured.update({"response_status": status})
        handler.send_header = lambda *args, **kwargs: None
        handler.end_headers = lambda: None
        handler.wfile = io.BytesIO()

        with patch.object(
            server,
            "build_answer_contract_payload",
            return_value={
                "status": "matched",
                "card_point": "你卡在循环条件",
                "explanation": "先解释原因",
                "answer": "再给答案",
                "resources": [{"title": "循环基础", "target": "topic_101", "type": "topic", "url": "/resource/topic/topic_101"}],
            },
        ):
            handler.do_GET()

        self.assertEqual(captured["status"], 200)
        self.assertIn("先解释再给答案", captured["html"])
        self.assertIn("你卡在循环条件", captured["html"])
        self.assertIn('id="answerContractData"', captured["html"])

    def test_answer_route_get_json_returns_answer_contract(self):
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
                "card_point": "候选卡点",
                "explanation": "候选解释",
                "answer": "候选答案",
                "resources": [],
            },
        ):
            handler.do_GET()

        self.assertEqual(captured["status"], 200)
        self.assertTrue(captured["payload"]["ok"])
        self.assertEqual(captured["payload"]["question"], "为什么for循环")
        self.assertEqual(captured["payload"]["answer_contract"]["status"], "candidate")
        self.assertEqual(captured["payload"]["answer_contract"]["card_point"], "候选卡点")

    def test_answer_route_post_form_requires_question(self):
        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {}

        def fake_send_html(status, html):
            captured["status"] = status
            captured["html"] = html

        raw = "question=".encode("utf-8")
        handler.rfile = io.BytesIO(raw)
        handler.path = "/answer"
        handler.command = "POST"
        handler.headers = {"Content-Length": str(len(raw)), "Content-Type": "application/x-www-form-urlencoded"}
        handler._send_html = fake_send_html
        handler._send_json = lambda status, payload: captured.update({"json_status": status, "json_payload": payload})
        handler.send_response = lambda status: captured.update({"response_status": status})
        handler.send_header = lambda *args, **kwargs: None
        handler.end_headers = lambda: None
        handler.wfile = io.BytesIO()

        handler.do_POST()

        self.assertEqual(captured["status"], 400)
        self.assertIn("请输入问题后再生成回答", captured["html"])
        self.assertIn('action="/answer"', captured["html"])

    def test_preview_html_reads_selected_item_from_ui_contract(self):
        payload = {
            "capture_id": "cap_test_selected_contract",
            "title": "selected",
            "url": "http://example.com",
            "summary": "selected",
            "page_type": "article",
            "window_type": "browser",
            "viewport": {"width": 100, "height": 80},
            "blocks": [{"id": "b1", "type": "paragraph", "text": "hello", "bbox": [0, 0, 10, 10], "confidence": 1.0}],
            "knowledge_mapping": {
                "capture_id": "cap_test_selected_contract",
                "items": [{"block_id": "b1", "mapping_item_id": "m1", "match_status": "unmatched", "text": "hello"}],
            },
            "ui_contract": {
                "version": "1.0",
                "capture_id": "cap_test_selected_contract",
                "selected_block_id": "b1",
                "selected_mapping_item_id": "m1",
                "editable_fields": ["match_status"],
                "actions": ["select_block"],
                "counts": {"blocks": 1, "mapping_items": 1, "matched": 0, "candidate": 0, "unmatched": 1},
            },
        }

        html = server._build_preview_html(payload)

        self.assertIn("uiContract.selected_mapping_item_id", html)
        self.assertIn("selected_mapping_item_id: uiContract.selected_mapping_item_id || null", html)
        self.assertIn("startSelectionSync()", html)
        self.assertIn("pullSelectionState()", html)
        self.assertIn("pushSelectionState()", html)

    def test_preview_html_renders_practice_panel_when_practice_payload_exists(self):
        payload = {
            "capture_id": "cap_practice_preview_001",
            "title": "practice",
            "url": "http://example.com",
            "summary": "practice",
            "page_type": "article",
            "window_type": "browser",
            "viewport": {"width": 100, "height": 80},
            "blocks": [{"id": "b1", "type": "paragraph", "text": "hello", "bbox": [0, 0, 10, 10], "confidence": 1.0}],
            "knowledge_mapping": {
                "capture_id": "cap_practice_preview_001",
                "items": [{"block_id": "b1", "mapping_item_id": "m1", "match_status": "matched", "text": "hello"}],
            },
            "ui_contract": {
                "version": "1.0",
                "capture_id": "cap_practice_preview_001",
                "session_id": "ag_preview_001",
                "selected_block_id": "b1",
                "selected_mapping_item_id": "m1",
                "editable_fields": ["match_status"],
                "actions": ["select_block", "confirm_mapping"],
                "counts": {"blocks": 1, "mapping_items": 1, "matched": 1, "candidate": 0, "unmatched": 0},
            },
            "practice_payload": {
                "session_id": "mp_preview_001",
                "questions": [
                    {
                        "id": "q1",
                        "type": "choice",
                        "stem": "选择正确答案",
                        "options": [
                            {"key": "A", "text": "选项 A"},
                            {"key": "B", "text": "选项 B"},
                        ],
                    }
                ],
            },
        }

        html = server._build_preview_html(payload)

        self.assertIn("practicePayloadData", html)
        self.assertIn("微型练习", html)
        self.assertIn("提交练习", html)
        self.assertIn("submitPractice()", html)
        self.assertIn("practiceResultPanel", html)
        self.assertIn("practiceNextActions", html)
        self.assertIn("triggerPracticeAction(actionName)", html)
        self.assertIn("chip.dataset.practiceAction = actionName", html)
        self.assertIn("practicePanelSubtitle", html)
        self.assertIn("practiceQuestions", html)
        self.assertIn("renderPracticeState(data, '练习已提交，可以继续执行下一步。');", html)
        self.assertIn("correctionPanel", html)
        self.assertIn("renderCorrectionState(data, '已进入纠偏阶段。');", html)
        self.assertIn("correctionNextActions", html)
        self.assertIn("completionPanel", html)
        self.assertIn("renderCompletionState('本轮学习流程已完成。');", html)

    def test_selection_response_payload_reads_current_selected_item(self):
        previous_selected = server._get_selected_item()
        try:
            server._set_selected_item(block_id="b1", mapping_item_id="m1")
            payload = server._build_selection_response_payload()
        finally:
            server._set_selected_item(
                block_id=previous_selected.get("block_id"),
                mapping_item_id=previous_selected.get("mapping_item_id"),
            )

        self.assertTrue(payload["ok"])
        self.assertEqual(payload["selected_block_id"], "b1")
        self.assertEqual(payload["selected_mapping_item_id"], "m1")

    def test_get_capture_scope_defaults_to_window(self):
        self.assertEqual(server._get_capture_scope({}), "window")
        self.assertEqual(server._get_capture_scope({"scope": ["window"]}), "window")
        self.assertEqual(server._get_capture_scope({"scope": ["anything-else"]}), "window")

    def test_get_capture_scope_accepts_fullscreen(self):
        self.assertEqual(server._get_capture_scope({"scope": ["fullscreen"]}), "fullscreen")

    def test_confirm_save_accepts_mapping_edits(self):
        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {}

        def fake_send_json(status, payload):
            captured["status"] = status
            captured["payload"] = payload

        handler._send_json = fake_send_json
        handler.path = "/capture/confirm"
        handler.headers = {}
        server.CAPTURE_CACHE["payload"] = {
            "capture_id": "cap_edit_001",
            "blocks": [{"id": "b1", "type": "paragraph", "text": "hello", "bbox": [0, 0, 10, 10], "confidence": 1.0}],
            "knowledge_mapping": {"capture_id": "cap_edit_001", "items": [{"match_status": "unmatched", "text": "hello"}]},
        }

        body = {
            "blocks": [{"id": "b1", "type": "paragraph", "text": "hello", "bbox": [0, 0, 10, 10], "confidence": 1.0}],
            "mapping_edits": [
                {
                    "item_index": "0",
                    "match_status": "candidate",
                    "matched_topic": {"id": "topic_101"},
                    "rule_score": "0.25",
                    "ai_score": "0.67",
                    "match_reason": "前端回写",
                    "resource_targets": [{"type": "topic", "target": "topic_101"}],
                }
            ],
        }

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

        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        handler.rfile = DummyRfile(raw)
        handler.command = "POST"
        handler.headers = {"Content-Length": str(len(raw))}

        def fake_send_response(status):
            captured["response_status"] = status

        def fake_send_header(*args, **kwargs):
            return None

        def fake_end_headers():
            return None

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
        self.assertEqual(server.CAPTURE_CACHE["payload"]["mapping_edits"][0]["match_reason"], "前端回写")

    def test_normalize_mapping_edit(self):
        edit = {
            "item_index": "2",
            "match_status": "candidate",
            "matched_topic": {"id": "topic_101"},
            "rule_score": "0.2",
            "ai_score": "0.5",
            "match_reason": "前端回写",
            "resource_targets": [{"type": "topic", "target": "topic_101"}],
        }

        normalized = server._normalize_mapping_edit(edit)

        self.assertIsNotNone(normalized)
        self.assertEqual(normalized["item_index"], 2)
        self.assertEqual(normalized["match_status"], "candidate")
        self.assertEqual(normalized["matched_topic"]["id"], "topic_101")
        self.assertEqual(normalized["rule_score"], 0.2)
        self.assertEqual(normalized["ai_score"], 0.5)
        self.assertEqual(normalized["match_reason"], "前端回写")
 
    def test_preview_html_refresh_capture_releases_lock_in_finally(self):
        payload = {
            "capture_id": "cap_test_refresh_finally",
            "viewport": {"width": 100, "height": 80},
            "blocks": [],
            "knowledge_mapping": {"capture_id": "cap_test_refresh_finally", "items": []},
            "ui_contract": {
                "version": "1.0",
                "capture_id": "cap_test_refresh_finally",
                "counts": {"blocks": 0, "mapping_items": 0, "matched": 0, "candidate": 0, "unmatched": 0},
            },
        }

        html = server._build_preview_html(payload, overlay_mode=True)

        self.assertIn("async function refreshCaptureOnce()", html)
        self.assertIn("} finally {", html)
        self.assertIn("refreshInFlight = false;", html)
        self.assertNotIn(
            "sessionStorage.removeItem(selectedMappingStorageKey);\n          refreshInFlight = false;",
            html,
        )

    def test_capture_trigger_route_refreshes_and_redirects(self):
        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {"headers": []}

        def fake_send_response(status):
            captured["status"] = status

        def fake_send_header(name, value):
            captured["headers"].append((name, value))

        def fake_end_headers():
            captured["ended"] = True

        handler.path = "/capture/trigger"
        handler.send_response = fake_send_response
        handler.send_header = fake_send_header
        handler.end_headers = fake_end_headers
        handler.wfile = io.BytesIO()

        with patch.object(server, "_refresh_capture_cache", return_value={"capture_id": "cap_trigger_001"}) as mocked_refresh:
            handler.do_GET()

        self.assertEqual(captured["status"], 302)
        self.assertIn(("Location", "/capture/preview"), captured["headers"])
        self.assertTrue(captured["ended"])
        self.assertTrue(mocked_refresh.called)
        self.assertEqual(mocked_refresh.call_args.kwargs.get("scope"), "window")

    def test_capture_trigger_route_passes_fullscreen_scope(self):
        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {"headers": []}

        def fake_send_response(status):
            captured["status"] = status

        def fake_send_header(name, value):
            captured["headers"].append((name, value))

        def fake_end_headers():
            captured["ended"] = True

        handler.path = "/capture/trigger?scope=fullscreen"
        handler.send_response = fake_send_response
        handler.send_header = fake_send_header
        handler.end_headers = fake_end_headers
        handler.wfile = io.BytesIO()

        with patch.object(server, "_refresh_capture_cache", return_value={"capture_id": "cap_trigger_fullscreen"}) as mocked_refresh:
            handler.do_GET()

        self.assertEqual(captured["status"], 302)
        self.assertIn(("Location", "/capture/preview"), captured["headers"])
        self.assertTrue(captured["ended"])
        self.assertEqual(mocked_refresh.call_args.kwargs.get("scope"), "fullscreen")

    def test_agent_start_route_creates_session(self):
        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {}

        def fake_send_json(status, payload):
            captured["status"] = status
            captured["payload"] = payload

        handler.path = "/agent/start"
        handler.command = "GET"
        handler.headers = {}
        handler._send_json = fake_send_json
        handler._send_html = lambda status, html: captured.update({"html_status": status, "html": html})
        handler.send_response = lambda status: captured.update({"response_status": status})
        handler.send_header = lambda *args, **kwargs: None
        handler.end_headers = lambda: None
        handler.wfile = io.BytesIO()

        payload = {
            "capture_id": "cap_agent_001",
            "title": "for 循环基础",
            "summary": "for 循环基础",
            "timestamp": "2026-06-15T10:00:00+08:00",
            "blocks": [],
            "knowledge_mapping": {"capture_id": "cap_agent_001", "items": []},
        }

        with patch.object(server, "_refresh_capture_cache", return_value=payload):
            with patch.object(orchestrator, "ORCHESTRATOR_STATE_PATH", Path(tempfile.gettempdir()) / "agent_orchestrator_state.json"):
                with patch.object(orchestrator, "ORCHESTRATOR_LOG_PATH", Path(tempfile.gettempdir()) / "agent_orchestrator_log.jsonl"):
                    with patch.object(orchestrator, "ORCHESTRATOR_LOCK", service.threading.Lock()):
                        handler.do_GET()

        self.assertEqual(captured["status"], 200)
        self.assertTrue(captured["payload"]["ok"])
        self.assertEqual(captured["payload"]["current_stage"], "await_mapping_confirmation")
        self.assertIn("confirm_mapping", captured["payload"]["available_actions"])

    def test_agent_action_flow_advances_stage(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            state_path = Path(tmp_dir) / "agent_orchestrator_state.json"
            log_path = Path(tmp_dir) / "agent_orchestrator_log.jsonl"
            capture = {
                "capture_id": "cap_agent_flow_001",
                "title": "for 循环基础",
                "summary": "for 循环基础",
                "timestamp": "2026-06-15T10:00:00+08:00",
                "blocks": [],
                "knowledge_mapping": {"capture_id": "cap_agent_flow_001", "items": []},
            }

            with patch.object(orchestrator, "ORCHESTRATOR_STATE_PATH", state_path):
                with patch.object(orchestrator, "ORCHESTRATOR_LOG_PATH", log_path):
                    with patch.object(orchestrator, "ORCHESTRATOR_LOCK", service.threading.Lock()):
                        started = orchestrator.start_session(capture)
                        self.assertEqual(started["current_stage"], "await_mapping_confirmation")
                        confirmed = orchestrator.confirm_mapping(started["session_id"], capture_payload=capture)
                        self.assertEqual(confirmed["current_stage"], "await_user_choice")
                        self.assertTrue(confirmed["learning_entities"])
                        self.assertEqual(confirmed["selected_agent_id"], "planner_agent")
                        selected_entity_id = confirmed["learning_entities"][0]["entity_id"]
                        selected_entity_response = orchestrator.select_entity(started["session_id"], entity_id=selected_entity_id)
                        self.assertTrue(selected_entity_response["ok"])
                        self.assertEqual(selected_entity_response["selected_agent_id"], "planner_agent")
                        selected_agent_response = orchestrator.select_agent(started["session_id"], agent_id="qa_agent")
                        self.assertTrue(selected_agent_response["ok"])
                        self.assertEqual(selected_agent_response["selected_agent_id"], "qa_agent")
                        current_answer_response = orchestrator.open_current_answer(started["session_id"])
                        self.assertTrue(current_answer_response["ok"])
                        self.assertEqual(current_answer_response["selected_agent_id"], "qa_agent")
                        corrected = orchestrator.start_correction(started["session_id"])
                        self.assertEqual(corrected["current_stage"], "correction_review")
                        self.assertEqual(corrected["selected_agent_id"], "qa_agent")
                        self.assertEqual(corrected["selected_entity_id"], selected_entity_id)
                        self.assertGreaterEqual(len(corrected.get("capture", {}).get("learning_entities", []) or []), 1)

    def test_agent_state_route_returns_sessions(self):
        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {}

        def fake_send_json(status, payload):
            captured["status"] = status
            captured["payload"] = payload

        handler.path = "/agent/state"
        handler.command = "GET"
        handler.headers = {}
        handler._send_json = fake_send_json
        handler._send_html = lambda status, html: captured.update({"html_status": status, "html": html})
        handler.send_response = lambda status: captured.update({"response_status": status})
        handler.send_header = lambda *args, **kwargs: None
        handler.end_headers = lambda: None
        handler.wfile = io.BytesIO()

        handler.do_GET()

        self.assertEqual(captured["status"], 200)
        self.assertTrue(captured["payload"]["ok"])
        self.assertIn("sessions", captured["payload"])

    def test_capture_preview_restores_latest_capture_when_cache_empty(self):
        previous_payload = server.CAPTURE_CACHE.get("payload")
        try:
            server.CAPTURE_CACHE["payload"] = None
            with tempfile.TemporaryDirectory() as tmp_dir:
                history_dir = Path(tmp_dir)
                latest_payload = {
                    "capture_id": "cap_resume_latest_001",
                    "title": "resume latest",
                    "viewport": {"width": 120, "height": 80},
                    "blocks": [],
                    "knowledge_mapping": {"capture_id": "cap_resume_latest_001", "items": []},
                    "orchestrator_session_id": "ag_resume_latest_001",
                }
                (history_dir / "latest_capture.json").write_text(
                    json.dumps(latest_payload, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                with patch.object(server, "HISTORY_DIR", history_dir):
                    with patch.object(server, "_refresh_capture_cache", side_effect=RuntimeError("capture unavailable")):
                        restored = server._get_cached_capture_payload()

                self.assertEqual(restored["capture_id"], "cap_resume_latest_001")
                self.assertEqual(restored["orchestrator_session_id"], "ag_resume_latest_001")
                self.assertEqual(server.CAPTURE_CACHE["payload"]["capture_id"], "cap_resume_latest_001")
        finally:
            server.CAPTURE_CACHE["payload"] = previous_payload

    def test_capture_confirm_auto_advances_orchestrator_session(self):
        handler = server.ScreenAgentHandler.__new__(server.ScreenAgentHandler)
        captured = {}

        def fake_send_json(status, payload):
            captured["status"] = status
            captured["payload"] = payload

        handler._send_json = fake_send_json
        handler.path = "/capture/confirm"
        handler.headers = {}
        payload = {
            "capture_id": "cap_confirm_agent_001",
            "title": "for 循环基础",
            "summary": "for 循环基础",
            "timestamp": "2026-06-15T10:00:00+08:00",
            "blocks": [{"id": "b1", "type": "paragraph", "text": "hello", "bbox": [0, 0, 10, 10], "confidence": 1.0}],
            "knowledge_mapping": {"capture_id": "cap_confirm_agent_001", "items": [{"match_status": "unmatched", "text": "hello"}]},
            "orchestrator_session_id": "ag_test_001",
        }
        server.CAPTURE_CACHE["payload"] = json.loads(json.dumps(payload, ensure_ascii=False))

        body = {
            "blocks": payload["blocks"],
            "mapping_edits": [
                {
                    "item_index": 0,
                    "match_status": "candidate",
                    "matched_topic": {"id": "topic_101", "title": "for 循环基础"},
                    "rule_score": 0.8,
                    "ai_score": 0.9,
                    "match_reason": "人工确认",
                    "resource_targets": [{"type": "topic", "target": "topic_101"}],
                }
            ],
            "session_id": "ag_test_001",
        }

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

        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        handler.rfile = DummyRfile(raw)
        handler.command = "POST"
        handler.headers = {"Content-Length": str(len(raw))}
        handler.send_response = lambda status: captured.update({"response_status": status})
        handler.send_header = lambda *args, **kwargs: None
        handler.end_headers = lambda: None
        handler.wfile = io.BytesIO()

        with tempfile.TemporaryDirectory() as tmp_dir:
            state_path = Path(tmp_dir) / "agent_orchestrator_state.json"
            log_path = Path(tmp_dir) / "agent_orchestrator_log.jsonl"
            started = {
                "session_id": "ag_test_001",
                "capture_id": "cap_confirm_agent_001",
                "status": "active",
                "current_stage": "await_mapping_confirmation",
                "next_action": "confirm_mapping",
                "available_actions": ["confirm_mapping"],
                "capture": payload,
                "answer_contract": None,
                "practice_payload": None,
                "practice_result": None,
                "created_at": "2026-06-15T10:00:00+08:00",
                "updated_at": "2026-06-15T10:00:00+08:00",
                "last_action": "start_capture",
                "history": [],
            }
            state_path.write_text(json.dumps({"sessions": {"ag_test_001": started}, "last_session_id": "ag_test_001"}, ensure_ascii=False, indent=2), encoding="utf-8")

            with patch.object(orchestrator, "ORCHESTRATOR_STATE_PATH", state_path):
                with patch.object(orchestrator, "ORCHESTRATOR_LOG_PATH", log_path):
                    with patch.object(orchestrator, "ORCHESTRATOR_LOCK", service.threading.Lock()):
                        handler.do_POST()

        self.assertEqual(captured["status"], 200)
        self.assertTrue(captured["payload"]["ok"])
        self.assertIn("orchestrator", captured["payload"])
        self.assertEqual(captured["payload"]["orchestrator"]["current_stage"], "practice")
        self.assertEqual(captured["payload"]["orchestrator"]["next_action"], "submit_practice")

    def test_panel_entry_script_opens_in_current_tab(self):
        script = server.CHROME._panel_entry_script()

        self.assertIn("const triggerWindowUrl = ", script)
        self.assertIn("const triggerFullscreenUrl = ", script)
        self.assertIn("previewUrl", script)
        self.assertIn("triggerWindowUrl", script)
        self.assertIn("triggerFullscreenUrl", script)
        self.assertIn("windowScanEntryId", script)
        self.assertIn("fullscreenScanEntryId", script)
        self.assertIn("panelButton", script)
        self.assertIn("fullscreenScanButton", script)
        self.assertIn("buildButton(", script)
        self.assertNotIn("button.target = '_blank';", script)
        self.assertNotIn("button.rel = 'noopener noreferrer';", script)


if __name__ == "__main__":
    unittest.main()
