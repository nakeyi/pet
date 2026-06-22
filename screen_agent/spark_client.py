from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional
from urllib import error, request


DEFAULT_SPARK_BASE_URL = "https://spark-api-open.xf-yun.com/v1"
DEFAULT_SPARK_MODEL = "4.0Ultra"
DEFAULT_SPARK_TIMEOUT = 20.0


@dataclass
class SparkClient:
    api_password: str
    base_url: str = DEFAULT_SPARK_BASE_URL
    model: str = DEFAULT_SPARK_MODEL
    timeout: float = DEFAULT_SPARK_TIMEOUT

    @classmethod
    def from_env(cls) -> Optional["SparkClient"]:
        api_password = (
            os.environ.get("SPARK_API_PASSWORD")
            or os.environ.get("XFYUN_SPARK_API_PASSWORD")
            or os.environ.get("SPARK_APIPASSWORD")
            or ""
        ).strip()
        if not api_password:
            return None

        base_url = (os.environ.get("SPARK_API_BASE_URL") or DEFAULT_SPARK_BASE_URL).rstrip("/")
        model = (os.environ.get("SPARK_API_MODEL") or DEFAULT_SPARK_MODEL).strip() or DEFAULT_SPARK_MODEL
        timeout_raw = os.environ.get("SPARK_API_TIMEOUT") or ""
        try:
            timeout = float(timeout_raw) if timeout_raw else DEFAULT_SPARK_TIMEOUT
        except Exception:
            timeout = DEFAULT_SPARK_TIMEOUT
        return cls(api_password=api_password, base_url=base_url, model=model, timeout=timeout)

    def suggest_topics(
        self,
        text: str,
        source_type: str,
        topic_catalog: Iterable[Dict[str, Any]],
        rule_candidates: Optional[Iterable[Dict[str, Any]]] = None,
    ) -> List[Dict[str, Any]]:
        catalog_items = [
            {
                "id": str(topic.get("id") or ""),
                "title": str(topic.get("title") or ""),
                "anchors": list(topic.get("anchors") or []),
                "resource_targets": list(topic.get("resource_targets") or []),
            }
            for topic in topic_catalog
            if isinstance(topic, dict) and topic.get("id") and topic.get("title")
        ]
        if not catalog_items:
            return []

        payload = {
            "model": self.model,
            "user": "screen_agent",
            "stream": False,
            "temperature": 0.2,
            "top_k": 4,
            "max_tokens": 1024,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "你是知识点映射助手，只能输出 JSON 对象，不要输出解释、代码块或多余文本。"
                        "输出格式必须是 {\"candidates\": [...]}。"
                        "你必须从给定题库中选择 1 到 3 个最相近候选。"
                        "即使文本相关性很弱，也必须返回最接近的 1 到 3 个候选，不要返回空数组。"
                        "每个候选只能来自给定题库，按相关性从高到低排序。"
                    ),
                },
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "text": str(text or ""),
                            "source_type": str(source_type or ""),
                            "rule_candidates": list(rule_candidates or []),
                            "topic_catalog": catalog_items,
                            "output_requirements": {
                                "candidates": [
                                    {
                                        "id": "topic_101",
                                        "title": "示例标题",
                                        "score": 0.85,
                                        "match_reason": "简短原因",
                                        "source": "ai",
                                        "rank": 1,
                                    }
                                ],
                                "constraints": [
                                    "只返回候选，不要返回解释",
                                    "score 取值 0 到 1",
                                    "优先补充 rule_candidates 没覆盖到的题目",
                                    "即使没有明显锚点，也要返回 1 到 3 个最相近候选",
                                ],
                            },
                        },
                        ensure_ascii=False,
                    ),
                },
            ],
        }

        normalized: List[Dict[str, Any]] = []
        try:
            response = self._post_json(payload)
        except Exception:
            response = {}

        if isinstance(response, dict) and int(response.get("code") or 0) == 0:
            content = self._extract_choice_content(response)
            parsed = self._parse_json_content(content)
            normalized = self._normalize_candidates(parsed, catalog_items)

        return self._complete_candidates_with_local_fallback(
            normalized,
            text=text,
            source_type=source_type,
            topic_catalog=catalog_items,
            rule_candidates=rule_candidates,
        )

    def generate_answer_contract(
        self,
        *,
        context: Dict[str, Any],
        topic_catalog: Iterable[Dict[str, Any]],
        draft_contract: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        catalog_items = [
            {
                "id": str(topic.get("id") or ""),
                "title": str(topic.get("title") or ""),
                "anchors": list(topic.get("anchors") or []),
                "prerequisites": list(topic.get("prerequisites") or []),
                "related_topics": list(topic.get("related_topics") or []),
                "resource_targets": list(topic.get("resource_targets") or []),
            }
            for topic in topic_catalog
            if isinstance(topic, dict) and topic.get("id") and topic.get("title")
        ]
        if not catalog_items and not draft_contract:
            return {}

        payload = {
            "model": self.model,
            "user": "screen_agent",
            "stream": False,
            "temperature": 0.2,
            "top_k": 4,
            "max_tokens": 1536,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": self._build_answer_contract_system_prompt(context=context),
                },
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "context": dict(context or {}),
                            "draft_contract": dict(draft_contract or {}),
                            "topic_catalog": catalog_items,
                            "output_requirements": {
                                "schema": {
                                    "version": "1.0",
                                    "output_order": ["card_point", "explanation", "answer", "resources"],
                                    "status": "matched|candidate|unmatched",
                                    "topic_id": "string|null",
                                    "topic_title": "string|null",
                                    "error_type": "concept_confusion|prerequisite_missing|step_error|syntax_error|topic_confusion|unknown",
                                    "correction_mode": "principle_first|prerequisite_first|step_by_step|direct_fix|topic_realign",
                                    "next_step": "string",
                                    "card_point": "string",
                                    "explanation": "string",
                                    "answer": "string",
                                    "resources": [
                                        {
                                            "title": "string",
                                            "target": "string",
                                            "type": "topic|article|resource",
                                            "url": "string",
                                        }
                                    ],
                                },
                                "constraints": [
                                    "只输出 JSON 对象，不要输出 markdown、代码块或额外解释",
                                    "output_order 必须固定为 [\"card_point\", \"explanation\", \"answer\", \"resources\"]",
                                    "当 context 中提供了 error_type 时，card_point、explanation 和 answer 必须围绕该错误类型展开",
                                    "当 context 中提供了 next_step 时，answer 结尾优先保留可执行的下一步",
                                    "card_point 先说明用户卡在哪里",
                                    "explanation 再解释为什么会这样",
                                    "answer 最后给出答案或操作建议",
                                    "resources 只保留 1 到 3 项可点击资源",
                                    "不要输出思维过程，不要泄露推理链",
                                ],
                            },
                        },
                        ensure_ascii=False,
                    ),
                },
            ],
        }

        normalized: Dict[str, Any] = {}
        try:
            response = self._post_json(payload)
        except Exception:
            response = {}

        if isinstance(response, dict) and int(response.get("code") or 0) == 0:
            content = self._extract_choice_content(response)
            parsed = self._parse_json_content(content)
            normalized = self._normalize_answer_contract(parsed, catalog_items)

        return normalized

    def _post_json(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        url = "%s/chat/completions" % self.base_url
        req = request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer %s" % self.api_password,
            },
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=self.timeout) as response:
                body = response.read().decode("utf-8", errors="replace")
        except error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            raise RuntimeError("Spark API HTTP %s: %s" % (exc.code, body or exc.reason)) from exc
        except Exception as exc:
            raise RuntimeError("Spark API request failed: %s" % exc) from exc

        try:
            return json.loads(body)
        except Exception as exc:
            raise RuntimeError("Spark API response is not valid JSON: %s" % body[:500]) from exc

    @staticmethod
    def _build_resource_url(target_type: str, target_value: str) -> str:
        target_type = str(target_type or "").strip()
        target_value = str(target_value or "").strip()
        if not target_value:
            return ""
        if target_type == "topic":
            return "/resource/topic/%s" % target_value
        if target_type == "article":
            return "/resource/article/%s" % target_value
        return "/resource/%s" % target_value

    @staticmethod
    def _extract_choice_content(response_data: Dict[str, Any]) -> str:
        choices = response_data.get("choices") or []
        if not isinstance(choices, list) or not choices:
            return ""
        first_choice = choices[0] if isinstance(choices[0], dict) else {}
        message = first_choice.get("message") if isinstance(first_choice, dict) else {}
        if not isinstance(message, dict):
            return ""
        return str(message.get("content") or "")

    @staticmethod
    def _parse_json_content(content: str) -> Dict[str, Any]:
        raw = str(content or "").strip()
        if not raw:
            return {}
        if raw.startswith("```"):
            raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
            raw = re.sub(r"\s*```$", "", raw)
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            pass
        start = raw.find("{")
        end = raw.rfind("}")
        if start >= 0 and end > start:
            try:
                parsed = json.loads(raw[start : end + 1])
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                return {}
        return {}

    @classmethod
    def _build_answer_contract_system_prompt(cls, context: Optional[Dict[str, Any]] = None) -> str:
        context = dict(context or {})
        error_type = str(context.get("error_type") or "").strip()
        correction_mode = str(context.get("correction_mode") or "").strip()
        next_step = str(context.get("next_step") or "").strip()
        feedback_level = str(context.get("feedback_level") or "").strip()
        feedback_count = str(context.get("feedback_count") or "").strip()
        parts = [
            "你是“先解释再给答案”的教育回答生成器。",
            "你只能输出 JSON 对象，不要输出 markdown、代码块或额外文本。",
            "必须严格输出字段：version、output_order、status、topic_id、topic_title、error_type、correction_mode、next_step、feedback_count、feedback_level、card_point、explanation、answer、resources。",
            "output_order 必须固定为 [\"card_point\", \"explanation\", \"answer\", \"resources\"]。",
            "card_point 先说明用户卡在哪里；explanation 再解释为什么会这样；answer 最后给出答案或操作建议。",
        ]
        if error_type:
            parts.append("当前错误类型是 %s。" % error_type)
        if correction_mode:
            parts.append("当前纠偏模式是 %s。" % correction_mode)
        if next_step:
            parts.append("当前可执行下一步是 %s。" % next_step)
        if feedback_level:
            parts.append("当前连续失败等级是 %s。" % feedback_level)
        if feedback_count:
            parts.append("当前连续失败次数是 %s。" % feedback_count)
        parts.extend(
            [
                "如果输入 context 提供了 error_type、correction_mode 或 next_step，请优先沿用这些纠偏信息组织回答。",
                "如果输入 context 提供了 feedback_level 或 feedback_count，请根据等级自动降低讲解粒度；minimal 时只保留最关键一步，reduced 时减少旁支解释。",
                "当错误类型是 concept_confusion 时，优先讲原理；prerequisite_missing 时，优先补前置知识；step_error 时，优先一步一问；syntax_error 时，优先直接定位错误点。",
                "当知识点不确定时，除了保持 unmatched，也要把原因讲清楚，并给出最小可执行下一步。",
                "如果知识点不确定，status 用 unmatched，并在 explanation 中说明不确定原因，不要编造。",
                "resources 只保留 1 到 3 项可点击资源，优先使用输入中的 draft_contract.resources 和 topic_catalog。",
                "不要输出思维过程，不要泄露推理链。",
            ]
        )
        return "".join(parts)

    @classmethod
    def _normalize_answer_resources(
        cls,
        resources: Iterable[Dict[str, Any]],
        topic_catalog: Iterable[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        allowed = {str(topic.get("id") or ""): topic for topic in topic_catalog if isinstance(topic, dict)}
        normalized: List[Dict[str, Any]] = []
        seen = set()
        for item in resources or []:
            if not isinstance(item, dict):
                continue
            target_type = str(item.get("type") or "resource").strip() or "resource"
            target_value = str(item.get("target") or "").strip()
            url = str(item.get("url") or "").strip()
            if not url:
                url = cls._build_resource_url(target_type, target_value)
            if not url:
                continue
            dedupe_key = (target_type, target_value or url)
            if dedupe_key in seen:
                continue
            title = str(item.get("title") or "").strip()
            if not title and target_type == "topic" and target_value in allowed:
                title = str(allowed[target_value].get("title") or "").strip()
            if not title:
                title = target_value or target_type
            normalized.append(
                {
                    "title": title,
                    "target": target_value,
                    "type": target_type,
                    "url": url,
                }
            )
            seen.add(dedupe_key)
            if len(normalized) >= 3:
                break
        return normalized

    @classmethod
    def _normalize_answer_contract(
        cls,
        parsed: Dict[str, Any],
        topic_catalog: Iterable[Dict[str, Any]],
    ) -> Dict[str, Any]:
        if not isinstance(parsed, dict):
            return {}

        allowed = {str(topic.get("id") or ""): topic for topic in topic_catalog if isinstance(topic, dict)}
        normalized: Dict[str, Any] = {
            "version": "1.0",
            "output_order": ["card_point", "explanation", "answer", "resources"],
            "status": "unmatched",
            "topic_id": None,
            "topic_title": None,
            "error_type": "",
            "correction_mode": "",
            "next_step": "",
            "card_point": "",
            "explanation": "",
            "answer": "",
            "resources": [],
        }

        status = str(parsed.get("status") or "").strip()
        if status in {"matched", "candidate", "unmatched"}:
            normalized["status"] = status

        topic_id = str(parsed.get("topic_id") or "").strip()
        if topic_id:
            normalized["topic_id"] = topic_id

        topic_title = str(parsed.get("topic_title") or "").strip()
        if topic_title and set("".join(topic_title.split())) <= {"?", "？"}:
            topic_title = ""
        if not topic_title and topic_id and topic_id in allowed:
            topic_title = str(allowed[topic_id].get("title") or "").strip()
        if topic_title:
            normalized["topic_title"] = topic_title

        for key in ("error_type", "correction_mode", "next_step"):
            value = str(parsed.get(key) or "").strip()
            if value and set("".join(value.split())) <= {"?", "？"}:
                value = ""
            normalized[key] = value

        for key in ("feedback_count", "feedback_level"):
            value = str(parsed.get(key) or "").strip()
            if value and set("".join(value.split())) <= {"?", "？"}:
                value = ""
            normalized[key] = value

        for key in ("card_point", "explanation", "answer"):
            value = str(parsed.get(key) or "").strip()
            if value and set("".join(value.split())) <= {"?", "？"}:
                value = ""
            if value:
                normalized[key] = value

        normalized["resources"] = cls._normalize_answer_resources(parsed.get("resources") or [], topic_catalog)
        return normalized

    @staticmethod
    def _normalize_candidates(parsed: Dict[str, Any], topic_catalog: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
        allowed = {str(topic.get("id") or ""): topic for topic in topic_catalog if isinstance(topic, dict)}
        normalized: List[Dict[str, Any]] = []
        seen = set()
        for index, item in enumerate(parsed.get("candidates") or []):
            if not isinstance(item, dict):
                continue
            topic_id = str(item.get("id") or "").strip()
            if not topic_id or topic_id not in allowed or topic_id in seen:
                continue
            seen.add(topic_id)
            topic = allowed.get(topic_id) or {}
            try:
                score = float(item.get("score") or 0)
            except Exception:
                score = 0.0
            score = max(0.0, min(1.0, score))
            normalized.append(
                {
                    "id": topic_id,
                    "title": str(item.get("title") or topic.get("title") or ""),
                    "score": round(score, 4),
                    "match_reason": str(item.get("match_reason") or "AI兜底"),
                    "source": str(item.get("source") or "ai"),
                    "rank": int(item.get("rank") or (index + 1)),
                }
            )
        normalized.sort(key=lambda entry: entry.get("score", 0), reverse=True)
        for rank, item in enumerate(normalized, start=1):
            item["rank"] = rank
        return normalized

    @staticmethod
    def _normalize_text(value: Any) -> str:
        return re.sub(r"\s+", "", str(value or "")).lower()

    @classmethod
    def _stable_hash_value(cls, text: str) -> float:
        digest = hashlib.sha1(str(text or "").encode("utf-8")).hexdigest()
        return int(digest[:8], 16) / float(0xFFFFFFFF)

    @classmethod
    def _score_local_topic(cls, normalized_text: str, topic: Dict[str, Any]) -> Dict[str, Any]:
        topic_id = str(topic.get("id") or "")
        title = str(topic.get("title") or "")
        anchors = [cls._normalize_text(anchor) for anchor in topic.get("anchors") or [] if anchor]
        title_norm = cls._normalize_text(title)
        score = 0.0
        match_reason = "本地兜底候选"

        if title_norm and title_norm in normalized_text:
            score = 0.92
            match_reason = "标题相关"
        else:
            for anchor in sorted(anchors, key=len, reverse=True):
                if anchor and anchor in normalized_text:
                    score = max(score, min(0.88, 0.60 + min(0.24, len(anchor) / 25.0)))
                    match_reason = "锚点相关"

        if not score:
            topic_tokens = [token for token in re.findall(r"[a-z0-9]+", title_norm) if token]
            topic_tokens.extend(token for token in re.findall(r"[a-z0-9]+", " ".join(anchors)) if token)
            text_tokens = set(re.findall(r"[a-z0-9]+", normalized_text))
            overlap = len(set(topic_tokens) & text_tokens)
            if overlap:
                score = min(0.55, 0.18 + overlap * 0.10)
                match_reason = "关键词重叠"

        if not score:
            score = 0.05 + cls._stable_hash_value("%s|%s" % (normalized_text, topic_id)) * 0.12
            match_reason = "本地兜底排序"

        return {
            "id": topic_id,
            "title": title,
            "score": round(min(1.0, score), 4),
            "match_reason": match_reason,
            "source": "ai",
        }

    @classmethod
    def _complete_candidates_with_local_fallback(
        cls,
        normalized: List[Dict[str, Any]],
        *,
        text: str,
        source_type: str,
        topic_catalog: Iterable[Dict[str, Any]],
        rule_candidates: Optional[Iterable[Dict[str, Any]]] = None,
        limit: int = 3,
    ) -> List[Dict[str, Any]]:
        allowed = {str(topic.get("id") or ""): topic for topic in topic_catalog if isinstance(topic, dict)}
        if not allowed:
            return normalized[:limit]

        merged: List[Dict[str, Any]] = []
        seen = set()
        for item in normalized or []:
            if not isinstance(item, dict):
                continue
            topic_id = str(item.get("id") or "").strip()
            if not topic_id or topic_id not in allowed or topic_id in seen:
                continue
            seen.add(topic_id)
            merged.append(dict(item))

        excluded = set(seen)
        for item in rule_candidates or []:
            if not isinstance(item, dict):
                continue
            topic_id = str(item.get("id") or "").strip()
            if topic_id:
                excluded.add(topic_id)

        normalized_text = cls._normalize_text("%s\n%s" % (text or "", source_type or ""))
        fallback_items = []
        for topic in allowed.values():
            topic_id = str(topic.get("id") or "").strip()
            if not topic_id or topic_id in excluded:
                continue
            fallback_items.append(cls._score_local_topic(normalized_text, topic))

        fallback_items.sort(
            key=lambda item: (
                float(item.get("score") or 0),
                cls._stable_hash_value("%s|%s" % (normalized_text, item.get("id") or "")),
            ),
            reverse=True,
        )

        for item in fallback_items:
            if len(merged) >= limit:
                break
            if not item.get("id") or item["id"] in seen:
                continue
            seen.add(item["id"])
            merged.append(item)

        if not merged:
            return []

        merged.sort(
            key=lambda entry: (
                float(entry.get("score") or 0),
                cls._stable_hash_value("%s|%s" % (normalized_text, entry.get("id") or "")),
            ),
            reverse=True,
        )
        for rank, item in enumerate(merged, start=1):
            item["rank"] = rank
            item.setdefault("source", "ai")
            item.setdefault("match_reason", "本地兜底候选")
        return merged[:limit]
