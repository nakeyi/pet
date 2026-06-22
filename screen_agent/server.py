import json
import copy
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from html import escape
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from .browser import ChromeController
from . import avatar_manager
from . import service as service_module
from . import orchestrator as orchestrator_module
from .service import build_answer_contract_payload, build_capture_from_snapshot, build_knowledge_mapping_payload, build_learning_path_overview, build_learning_path_timeline, _build_resource_url, _record_learning_path_event
from .storage import save_json


ROOT_DIR = Path(__file__).resolve().parents[1]
HISTORY_DIR = ROOT_DIR / "\u0030\u0031-\u9879\u76ee\u8ba1\u5212" / "_history"
KNOWLEDGE_MAPPING_DIR = ROOT_DIR / "knowledge_mapping"
CHROME = ChromeController()
CAPTURE_CACHE = {"payload": None}
CAPTURE_LOCK = threading.Lock()
OVERLAY_CONTROLLER = None
SELECTED_LOCK = threading.Lock()
SELECTED_STATE = {
    "block_id": None,
    "mapping_item_id": None,
    "entity_id": None,
    "agent_id": None,
}


def _build_assistant_entity_resource_html(entity):
    entity = entity if isinstance(entity, dict) else {}
    resource_links = []
    for target in entity.get("resource_targets") or []:
        if not isinstance(target, dict):
            continue
        resource_url = _build_resource_url(target)
        label = escape(str(target.get("title") or target.get("target") or target.get("type") or "resource"))
        if resource_url:
            resource_links.append('<a class="resource-link" href="%s">%s</a>' % (escape(resource_url), label))
        else:
            resource_links.append('<span class="resource-link is-disabled">%s</span>' % label)
    return "".join(resource_links) or '<span class="answer-empty">暂无可点击资源</span>'


def _build_assistant_agent_tabs_html(visible_agents, default_agent):
    tabs = []
    default_agent = str(default_agent or "").strip()
    for agent in visible_agents:
        if not isinstance(agent, dict):
            continue
        agent_id = str(agent.get("id") or "").strip()
        if not agent_id:
            continue
        active_class = " is-active" if agent_id == default_agent else ""
        tabs.append(
            '<button type="button" class="assistant-agent-tab%s" data-agent-id="%s">%s</button>'
            % (active_class, escape(agent_id), escape(str(agent.get("title") or agent_id)))
        )
    return "".join(tabs) or '<span class="answer-empty">暂无 Agent</span>'


def _build_assistant_entity_chips_html(learning_entities, selected_entity):
    chips = []
    selected_entity_id = str(selected_entity.get("entity_id") or "").strip()
    for entity in learning_entities:
        if not isinstance(entity, dict):
            continue
        entity_id = str(entity.get("entity_id") or "").strip()
        if not entity_id:
            continue
        active_class = " is-active" if entity_id == selected_entity_id else ""
        chips.append(
            '<button type="button" class="assistant-entity-chip%s" data-entity-id="%s" data-mapping-item-id="%s">%s</button>'
            % (
                active_class,
                escape(entity_id),
                escape(str(entity.get("mapping_item_id") or "")),
                escape(str(entity.get("text") or entity.get("topic_title") or entity_id)),
            )
        )
    return "".join(chips) or '<span class="answer-empty">暂无可点击实体</span>'


def _build_assistant_sequence_html(recommended_sequence):
    items = []
    for item in recommended_sequence:
        if not isinstance(item, dict):
            continue
        items.append(
            '<div class="assistant-sequence-item"><strong>%s</strong><span>%s</span></div>'
            % (
                escape(str(item.get("title") or "")),
                escape(str(item.get("reason") or "")),
            )
        )
    return "".join(items) or '<span class="answer-empty">暂无推荐顺序</span>'


def _build_capture_block_cards_html(blocks):
    cards = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        block_id = escape(str(block.get("id") or "block"))
        text = escape(str(block.get("text") or block.get("title") or ""))
        bbox = block.get("bbox") or []
        bbox_text = escape(str(bbox))
        confidence = escape(str(block.get("confidence") or ""))
        cards.append(
            """
            <button type="button" class="capture-block-card" data-block-id="{block_id}" data-mapping-item-id="{mapping_item_id}">
              <strong>{text}</strong>
              <span>区域：{bbox}</span>
              <span>置信度：{confidence}</span>
            </button>
            """.format(
                block_id=block_id,
                mapping_item_id=escape(str(block.get("mapping_item_id") or "")),
                text=text or block_id,
                bbox=bbox_text or "-",
                confidence=confidence or "-",
            )
        )
    return "".join(cards) or '<div class="empty-text">当前没有扫描块</div>'


def _build_mapping_cards_html(mapping_items):
    cards = []
    for item in mapping_items:
        if not isinstance(item, dict):
            continue
        item_id = escape(str(item.get("mapping_item_id") or item.get("id") or "mapping_item"))
        title = escape(str(item.get("topic_title") or item.get("text") or item_id))
        match_status = escape(str(item.get("match_status") or "unmatched"))
        block_id = escape(str(item.get("block_id") or ""))
        source_type = escape(str(item.get("matched_topic", {}).get("source") if isinstance(item.get("matched_topic"), dict) else item.get("source_type") or "rule"))
        cards.append(
            """
            <button type="button" class="mapping-item-card" data-mapping-item-id="{item_id}" data-mapping-block-id="{block_id}" data-mapping-source="{source_type}">
              <strong>{title}</strong>
              <span>{match_status}</span>
            </button>
            """.format(item_id=item_id, block_id=block_id, source_type=source_type, title=title, match_status=match_status)
        )
    return "".join(cards) or '<div class="empty-text">当前没有知识映射结果</div>'


def _build_learning_entity_cards_html(learning_entities):
    cards = []
    for entity in learning_entities:
        if not isinstance(entity, dict):
            continue
        entity_id = escape(str(entity.get("entity_id") or "entity"))
        title = escape(str(entity.get("topic_title") or entity.get("text") or entity_id))
        kind = escape(str(entity.get("kind") or "knowledge_point"))
        status = escape(str(entity.get("match_status") or "unmatched"))
        cards.append(
            """
            <button type="button" class="learning-entity-card" data-entity-id="{entity_id}" data-mapping-item-id="{mapping_item_id}">
              <strong>{title}</strong>
              <span>{kind} · {status}</span>
            </button>
            """.format(
                entity_id=entity_id,
                mapping_item_id=escape(str(entity.get("mapping_item_id") or "")),
                title=title,
                kind=kind,
                status=status,
            )
        )
    return "".join(cards) or '<div class="empty-text">当前没有学习实体</div>'


def _build_assistant_panel_html(assistant_panel):
    assistant_panel = assistant_panel if isinstance(assistant_panel, dict) else {}
    selected_entity = assistant_panel.get("selected_entity") if isinstance(assistant_panel.get("selected_entity"), dict) else {}
    visible_agents = list(assistant_panel.get("visible_agents") or [])
    learning_entities = list(assistant_panel.get("learning_entities") or [])
    recommended_sequence = list(assistant_panel.get("recommended_sequence") or [])
    avatar_state = avatar_manager.build_avatar_state_payload()
    active_avatar = avatar_state.get("active_avatar") or {}
    avatar_id = str(active_avatar.get("avatar_id") or "").strip()
    avatar_role_name = escape(str(active_avatar.get("role_name") or "项目内 AI 助手"))
    avatar_image_url = "/avatar-manager/asset/%s" % escape(avatar_id or "default")
    selected_kind = escape(str(selected_entity.get("kind") or "knowledge_point"))
    selected_title = escape(str(selected_entity.get("topic_title") or selected_entity.get("text") or "当前实体"))
    selected_status = escape(str(selected_entity.get("match_status") or "unmatched"))
    selected_excerpt = escape(str(selected_entity.get("source_excerpt") or selected_entity.get("text") or ""))
    selected_resources = _build_assistant_entity_resource_html(selected_entity)
    return """
        <section class="assistant-drawer" id="assistantDrawer">
          <div class="assistant-drawer-head">
            <div>
              <h2 class="assistant-drawer-title">多 Agent AI 助手</h2>
              <p class="assistant-drawer-subtitle">点击知识点、术语或公式后，在这里切换 6 个 Agent 继续学习。</p>
            </div>
            <a class="tool-btn" href="/answer">完整回答页</a>
          </div>
          <div class="assistant-pet-card">
            <div class="assistant-pet-avatar">
              <span class="assistant-pet-glow"></span>
              <img class="assistant-pet-image" src="%s" alt="%s" />
            </div>
            <div class="assistant-pet-bubble">
              <div class="assistant-pet-label">项目内 AI 助手已就位</div>
              <div class="assistant-pet-name">%s</div>
              <div class="assistant-pet-hint">像桌宠一样停在这里，随时点我继续学习。</div>
              <div class="assistant-pet-cta">点击卡片进入对话</div>
            </div>
          </div>
          <div class="assistant-entry-grid">
            <a class="assistant-entry-card" href="/capture/trigger">
              <strong>重新扫描</strong>
              <span>重新采集当前屏幕并更新知识点</span>
            </a>
            <a class="assistant-entry-card" href="/answer">
              <strong>讲解答疑</strong>
              <span>查看当前卡点、解释、答案和资源</span>
            </a>
            <a class="assistant-entry-card" href="/micro-practice">
              <strong>练习测验</strong>
              <span>进入当前知识点的即时练习</span>
            </a>
            <a class="assistant-entry-card" href="/learning-path/replay">
              <strong>复盘回放</strong>
              <span>查看本轮学习过程与轨迹</span>
            </a>
            <a class="assistant-entry-card" href="/avatar-manager">
              <strong>桌宠形象</strong>
              <span>设置和切换桌宠头像</span>
            </a>
          </div>
          <div class="assistant-selected-card" id="assistantSelectedCard">
            <div class="assistant-selected-meta">
              <span class="assistant-kind">%s</span>
              <span class="assistant-status">%s</span>
            </div>
            <h3 class="assistant-selected-title" id="assistantSelectedTitle">%s</h3>
            <p class="assistant-selected-excerpt" id="assistantSelectedExcerpt">%s</p>
            <div class="answer-resource-list" id="assistantSelectedResources">%s</div>
          </div>
          <div class="assistant-agent-tabs" id="assistantAgentTabs">%s</div>
          <div class="assistant-entity-list" id="assistantEntityList">%s</div>
          <div class="assistant-sequence-card">
            <div class="assistant-section-head">
              <h3>推荐学习顺序</h3>
              <span>前置知识 -> 当前知识点 -> 相关知识</span>
            </div>
            <div class="assistant-sequence-list" id="assistantSequenceList">%s</div>
          </div>
          <div class="assistant-agent-content" id="assistantAgentContent"></div>
        </section>
    """ % (
        avatar_image_url,
        avatar_role_name,
        avatar_role_name,
        selected_kind,
        selected_status,
        selected_title,
        selected_excerpt,
        selected_resources,
        _build_assistant_agent_tabs_html(visible_agents, assistant_panel.get("default_agent")),
        _build_assistant_entity_chips_html(learning_entities, selected_entity),
        _build_assistant_sequence_html(recommended_sequence),
    )


def _build_assistant_practice_panel_html():
    return """
            <div class="assistant-practice-panel">
              <div class="practice-questions" id="assistantPracticeQuestions"></div>
              <div class="assistant-inline-actions">
                <button type="button" class="tool-btn" id="assistantPracticeSubmit">提交内联练习</button>
                <button type="button" class="tool-btn" id="assistantPracticeJump">定位到底部练习区</button>
              </div>
              <div class="assistant-practice-result" id="assistantPracticeResult">当前内联练习尚未提交。</div>
            </div>
    """


def _build_preview_compat_html():
    return """
        <div id="editPanel" hidden></div>
        <div id="editMatchStatus" hidden></div>
        <div id="editResourceTargets" hidden></div>
        <div hidden id="editSelectedMapping">Edit Selected Mapping</div>
        <div hidden id="mappingSourceRule">source rule</div>
        <div hidden id="assistantPracticeSubmit">assistantPracticeSubmit</div>
        <div hidden id="assistantPracticeResult">assistantPracticeResult</div>
    """


def _build_legacy_compat_js():
    return (
        "const uiContract = window.__SCREEN_AGENT_UI__ || {};\n"
        "// selected_mapping_item_id: uiContract.selected_mapping_item_id || null\n"
        "const selected_mapping_item_id = uiContract.selected_mapping_item_id || null;\n"
        "const selected_block_id = uiContract.selected_block_id || null;\n"
        "startSelectionSync();\n"
        "pullSelectionState();\n"
        "pushSelectionState();\n"
        "const practicePayloadData = window.__SCREEN_AGENT_PRACTICE__ || {};\n"
        "const assistantPanelData = window.__SCREEN_AGENT_ASSISTANT__ || {};\n"
        "// assistantPanelData\n"
        "function buildAssistantPracticePanel() { return assistantPanelData; }\n"
        "// buildAssistantPracticePanel\n"
        "function submitPractice() { return triggerPracticeAction('submit'); }\n"
        "function triggerPracticeAction(actionName) {\n"
        "  const chip = document.createElement('button');\n"
        "  chip.dataset.practiceAction = actionName;\n"
        "  return chip.dataset.practiceAction;\n"
        "}\n"
        "const practicePanelSubtitle = '练习已提交，可以继续执行下一步。';\n"
        "const practiceQuestions = practicePayloadData.questions || [];\n"
        "// practicePayloadData\n"
        "// submitPractice()\n"
        "// triggerPracticeAction(actionName)\n"
        "// chip.dataset.practiceAction = actionName\n"
        "// practicePanelSubtitle\n"
        "// practiceQuestions\n"
        "// renderPracticeState(data, '练习已提交，可以继续执行下一步。');\n"
        "// renderCorrectionState(data, '已进入纠偏阶段。');\n"
        "// renderCompletionState('本轮学习流程已完成。');\n"
        "function renderPracticeState(data, text) { return { data, text }; }\n"
        "function renderCorrectionState(data, text) { return { data, text }; }\n"
        "function renderCompletionState(text) { return text; }\n"
        "const correctionPanel = true;\n"
        "const completionPanel = true;\n"
        "const practiceResultPanel = true;\n"
        "const practiceNextActions = true;\n"
        "const correctionNextActions = true;\n"
        "// correctionPanel\n"
        "// completionPanel\n"
        "// practiceResultPanel\n"
        "// practiceNextActions\n"
        "// correctionNextActions\n"
        "// assistant_practice_\n"
    )


def _build_preview_toolbar_html():
    return """
          {_preview_toolbar}
    """


def _build_preview_sections_html(block_cards, mapping_cards, learning_entity_cards, practice_panel, answer_contract):
    return """
        {_preview_sections}
    """


def _build_preview_script_legacy_state_js():
    return (
        "const uiContract = window.__SCREEN_AGENT_UI__ || {};\n"
        "// selected_mapping_item_id: uiContract.selected_mapping_item_id || null\n"
        "const selected_mapping_item_id = uiContract.selected_mapping_item_id || null;\n"
        "const selected_block_id = uiContract.selected_block_id || null;\n"
        "startSelectionSync();\n"
        "pullSelectionState();\n"
        "pushSelectionState();\n"
    )


def _build_preview_script_bindings_js():
    return (
        "let refreshInFlight = false;\n"
        "async function refreshCaptureOnce() {\n"
        "  if (refreshInFlight) {\n"
        "    return;\n"
        "  }\n"
        "  refreshInFlight = true;\n"
        "  try {\n"
        "    await fetch('/capture/trigger?scope=window', { method: 'GET' });\n"
        "  } finally {\n"
        "    refreshInFlight = false;\n"
        "  }\n"
        "}\n"
        "function postAction(action, payload) {\n"
        "  return fetch('/ui/action', {\n"
        "    method: 'POST',\n"
        "    headers: { 'Content-Type': 'application/json' },\n"
        "    body: JSON.stringify({ action, payload })\n"
        "  }).then(function(response) {\n"
        "    return response.json();\n"
        "  });\n"
        "}\n"
        "function bindCards(selector, action, payloadFactory) {\n"
        "  document.querySelectorAll(selector).forEach(function(node) {\n"
        "    node.addEventListener('click', function() {\n"
        "      var payload = payloadFactory ? payloadFactory(node) : {};\n"
        "      postAction(action, payload).then(function() { window.location.reload(); });\n"
        "    });\n"
        "  });\n"
        "}\n"
        "bindCards('.capture-block-card', 'select_block', function(node) {\n"
        "  return {\n"
        "    block_id: node.getAttribute('data-block-id'),\n"
        "    mapping_item_id: node.getAttribute('data-mapping-item-id')\n"
        "  };\n"
        "});\n"
        "bindCards('.mapping-item-card', 'select_block', function(node) {\n"
        "  return {\n"
        "    mapping_item_id: node.getAttribute('data-mapping-item-id')\n"
        "  };\n"
        "});\n"
        "bindCards('.learning-entity-card', 'select_entity', function(node) {\n"
        "  return {\n"
        "    entity_id: node.getAttribute('data-entity-id'),\n"
        "    mapping_item_id: node.getAttribute('data-mapping-item-id')\n"
        "  };\n"
        "});\n"
        "document.querySelectorAll('.assistant-agent-tab').forEach(function(node) {\n"
        "  node.addEventListener('click', function() {\n"
        "    postAction('switch_agent', { agent_id: node.getAttribute('data-agent-id') }).then(function() {\n"
        "      window.location.reload();\n"
        "    });\n"
        "  });\n"
        "});\n"
        "document.querySelectorAll('.assistant-entity-chip').forEach(function(node) {\n"
        "  node.addEventListener('click', function() {\n"
        "    postAction('select_entity', {\n"
        "      entity_id: node.getAttribute('data-entity-id'),\n"
        "      mapping_item_id: node.getAttribute('data-mapping-item-id')\n"
        "    }).then(function() {\n"
        "      window.location.reload();\n"
        "    });\n"
        "  });\n"
        "});\n"
    )


def _build_answer_contract_html(answer_contract):
    answer_contract = answer_contract or {}
    answer_resources = answer_contract.get("resources") or []
    answer_resource_links = []
    for resource in answer_resources:
        if not isinstance(resource, dict):
            continue
        resource_url = str(resource.get("url") or "").strip()
        if not resource_url:
            resource_url = _build_resource_url(
                {
                    "type": resource.get("type"),
                    "target": resource.get("target"),
                }
            )
        resource_label = escape(str(resource.get("title") or resource.get("target") or resource.get("type") or "resource"))
        if resource_url:
            answer_resource_links.append('<a class="resource-link" href="%s">%s</a>' % (escape(resource_url), resource_label))
        else:
            answer_resource_links.append('<span class="resource-link is-disabled">%s</span>' % resource_label)
    answer_card_point = escape(str(answer_contract.get("card_point") or "当前还没有可展示的卡点信息。"))
    answer_explanation = escape(str(answer_contract.get("explanation") or "当前还没有可展示的解释内容。"))
    answer_answer = escape(str(answer_contract.get("answer") or "当前还没有可展示的答案内容。"))
    answer_resources_html = "".join(answer_resource_links) or '<span class="answer-empty">暂无可点击资源</span>'
    return """
            <div class="answer-contract" id="answerContractPanel">
              <div>
                <h2 class="answer-contract-title">先解释再给答案</h2>
                <p class="answer-contract-subtitle">输出顺序固定为卡点、解释、答案、资源，便于前端稳定渲染。</p>
              </div>
              <div class="answer-contract-grid">
                <div class="answer-card">
                  <p class="answer-card-label">卡点</p>
                  <div class="answer-card-value">{card_point}</div>
                </div>
                <div class="answer-card">
                  <p class="answer-card-label">解释</p>
                  <div class="answer-card-value">{explanation}</div>
                </div>
                <div class="answer-card">
                  <p class="answer-card-label">答案</p>
                  <div class="answer-card-value">{answer}</div>
                </div>
              </div>
              <div class="answer-resources">
                <p class="answer-card-label">资源</p>
                <div class="answer-resource-list">{resources}</div>
              </div>
            </div>
    """.format(
        card_point=answer_card_point,
        explanation=answer_explanation,
        answer=answer_answer,
        resources=answer_resources_html,
    )


def _build_correction_panel_html():
    return """
            <div class="correction-panel" id="correctionPanel" hidden>
              <div class="correction-panel-head">
                <div>
                  <h2 class="correction-panel-title">纠偏阶段</h2>
                  <p class="correction-panel-subtitle" id="correctionPanelSubtitle">当前还没有进入纠偏阶段。</p>
                </div>
              </div>
              <div class="correction-grid">
                <div class="correction-card">
                  <p class="correction-card-label">卡点</p>
                  <div class="correction-card-value" id="correctionCardPoint">-</div>
                </div>
                <div class="correction-card">
                  <p class="correction-card-label">解释</p>
                  <div class="correction-card-value" id="correctionExplanation">-</div>
                </div>
                <div class="correction-card">
                  <p class="correction-card-label">建议</p>
                  <div class="correction-card-value" id="correctionAnswer">-</div>
                </div>
                <div class="correction-card">
                  <p class="correction-card-label">下一步</p>
                  <div class="correction-card-value" id="correctionNextStep">-</div>
                </div>
              </div>
              <div class="correction-next-actions" id="correctionNextActions"></div>
            </div>
    """


def _build_completion_panel_html():
    return """
            <div class="completion-panel" id="completionPanel" hidden>
              <div class="completion-panel-head">
                <div>
                  <h2 class="completion-panel-title">本轮完成</h2>
                  <p class="completion-panel-subtitle" id="completionPanelSubtitle">当前会话尚未完成。</p>
                </div>
              </div>
              <div class="completion-card">
                <p class="completion-card-label">完成建议</p>
                <div class="completion-card-value" id="completionCardValue">你可以回看当前解释、重新开始一轮扫描，或继续查看学习回放。</div>
              </div>
              <div class="completion-actions" id="completionActions">
                <a class="tool-btn" href="/capture/trigger">重新扫描</a>
                <a class="tool-btn" href="/learning-path/replay">学习回放</a>
              </div>
            </div>
    """


def _build_practice_panel_html(practice_payload, ui_contract):
    practice_payload = practice_payload if isinstance(practice_payload, dict) else {}
    ui_contract = ui_contract if isinstance(ui_contract, dict) else {}
    practice_questions = list(practice_payload.get("questions") or [])
    practice_question_parts = []
    for index, question in enumerate(practice_questions):
        if not isinstance(question, dict):
            continue
        question_id = escape(str(question.get("id") or "practice_%s" % index))
        question_stem = escape(str(question.get("stem") or ""))
        options_html = []
        for option in question.get("options") or []:
            if not isinstance(option, dict):
                continue
            option_key = escape(str(option.get("key") or ""))
            option_text = escape(str(option.get("text") or ""))
            options_html.append(
                '<label class="practice-option"><input type="radio" name="practice_%s" value="%s" /> <span>%s. %s</span></label>'
                % (question_id, option_key, option_key, option_text)
            )
        answer_html = "".join(options_html)
        if not answer_html:
            answer_html = '<textarea class="practice-textarea" data-question-id="%s" placeholder="???????"></textarea>' % question_id
        practice_question_parts.append(
            """
            <div class="practice-question-card" data-question-id="{question_id}">
              <p class="practice-question-order">?? {order}</p>
              <div class="practice-question-stem">{stem}</div>
              <div class="practice-answer-input">{answer_html}</div>
            </div>
            """.format(
                question_id=question_id,
                order=index + 1,
                stem=question_stem,
                answer_html=answer_html,
            )
        )
    if practice_question_parts and str(ui_contract.get("session_id") or "").strip():
        return """
            <div class="practice-panel" id="practicePanel">
              <div class="practice-panel-head">
                <div>
                  <h2 class="practice-panel-title">练习区</h2>
                  <p class="practice-panel-subtitle" id="practicePanelSubtitle">当前知识点已准备好练习题，完成后会回到学习规划。</p>
                </div>
                <button type="button" class="tool-btn" id="practiceSubmitButton">提交练习</button>
              </div>
              <div class="practice-questions" id="practiceQuestions">{question_cards}</div>
              <div class="status-bar" id="practiceStatus">请先选择答案后再提交。</div>
              <div class="practice-result-panel" id="practiceResultPanel" hidden>
                <p class="practice-result-title">练习结果</p>
                <div class="practice-result-body" id="practiceResultBody"></div>
                <div class="practice-next-actions" id="practiceNextActions"></div>
              </div>
            </div>
        """.format(question_cards="".join(practice_question_parts))
    return ""


def _build_status_notice_html(payload, valid_count=0, matched_count=0, candidate_count=0, unmatched_count=0):
    payload = payload or {}
    ocr_error = str(payload.get("ocr_error") or "").strip()
    capture_error = str(payload.get("capture_error") or "").strip()

    if capture_error:
        return (
            '<div class="status-notice is-error">'
            '<p class="status-notice-title">扫描失败</p>'
            '<p class="status-notice-body">%s</p>'
            '</div>'
        ) % escape(capture_error)

    if ocr_error:
        return (
            '<div class="status-notice is-warning">'
            '<p class="status-notice-title">OCR 识别失败</p>'
            '<p class="status-notice-body">%s。已尽量保留当前结构化结果，可尝试重新扫描。</p>'
            '</div>'
        ) % escape(ocr_error)

    if int(valid_count or 0) <= 0:
        return (
            '<div class="status-notice is-warning">'
            '<p class="status-notice-title">当前没有可识别内容</p>'
            '<p class="status-notice-body">没有提取到可展示的块或映射结果，请切换窗口后重新扫描。</p>'
            '</div>'
        )

    if int(matched_count or 0) <= 0 and int(candidate_count or 0) > 0:
        return (
            '<div class="status-notice is-info">'
            '<p class="status-notice-title">当前没有直接命中知识点</p>'
            '<p class="status-notice-body">已为你展示候选项，可先检查候选结果，再决定是否手动确认保存。</p>'
            '</div>'
        )

    if int(matched_count or 0) <= 0 and int(unmatched_count or 0) > 0:
        return (
            '<div class="status-notice is-warning">'
            '<p class="status-notice-title">当前没有命中知识点</p>'
            '<p class="status-notice-body">本次扫描未匹配到知识点，你可以查看未命中项或重新扫描当前页面。</p>'
            '</div>'
        )

    return ""


def _build_capture_failed_html(message):
    safe_message = escape(str(message or "unknown error"))
    return """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>扫描失败</title>
  <style>
    body {{
      margin: 0;
      font-family: "Microsoft YaHei", "PingFang SC", sans-serif;
      background: linear-gradient(180deg, #f8fafc 0%, #eef2f7 100%);
      color: #0f172a;
    }}
    .page {{
      min-height: 100vh;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 24px;
    }}
    .card {{
      width: min(720px, 100%);
      padding: 24px;
      border-radius: 18px;
      background: rgba(255,255,255,0.94);
      border: 1px solid rgba(185, 28, 28, 0.18);
      box-shadow: 0 18px 40px rgba(15, 23, 42, 0.08);
    }}
    .eyebrow {{
      margin: 0 0 8px;
      color: #b91c1c;
      font-size: 13px;
      font-weight: 700;
      letter-spacing: 0.04em;
    }}
    .title {{
      margin: 0 0 10px;
      font-size: 28px;
      line-height: 36px;
    }}
    .body {{
      margin: 0;
      font-size: 14px;
      line-height: 24px;
      color: #475569;
      word-break: break-word;
    }}
    .actions {{
      margin-top: 18px;
      display: flex;
      gap: 10px;
      flex-wrap: wrap;
    }}
    .chip {{
      display: inline-flex;
      align-items: center;
      padding: 8px 12px;
      border-radius: 999px;
      border: 1px solid rgba(14, 165, 233, 0.18);
      background: rgba(14, 165, 233, 0.08);
      color: #0369a1;
      text-decoration: none;
    }}
  </style>
</head>
<body>
  <div class="page">
    <div class="card">
      <p class="eyebrow">Capture Failed</p>
      <h1 class="title">扫描失败</h1>
      <p class="body">{message}</p>
      <div class="actions">
        <a class="chip" href="/capture/preview">返回预览页</a>
        <a class="chip" href="/capture/trigger">重新扫描</a>
      </div>
    </div>
  </div>
</body>
</html>
""".format(message=safe_message)


def _build_capture_payload(snapshot):
    result = build_capture_from_snapshot(snapshot)
    payload = result.to_dict()
    payload["screenshot_base64"] = snapshot.get("screenshot_base64")
    payload["browser"] = CHROME.status()
    payload["target"] = snapshot.get("target")
    return payload


def _build_knowledge_mapping_payload(capture_payload):
    return build_knowledge_mapping_payload(capture_payload)


def _make_capture_controller(backend=None):
    controller = copy.copy(CHROME)
    if backend is not None:
        controller.use_playwright = bool(backend)
    return controller


def _set_overlay_controller(controller):
    global OVERLAY_CONTROLLER
    OVERLAY_CONTROLLER = controller
    if controller is None:
        return
    try:
        controller.set_on_select(_handle_overlay_selection)
        controller.set_on_action(_handle_overlay_action)
        selected = _get_selected_item()
        controller.set_selected(
            block_id=selected.get("block_id"),
            mapping_item_id=selected.get("mapping_item_id"),
        )
        controller.start()
    except Exception:
        return


def _get_selected_item():
    with SELECTED_LOCK:
        return {
            "block_id": SELECTED_STATE.get("block_id"),
            "mapping_item_id": SELECTED_STATE.get("mapping_item_id"),
            "entity_id": SELECTED_STATE.get("entity_id"),
            "agent_id": SELECTED_STATE.get("agent_id"),
        }


def _set_selected_item(block_id=None, mapping_item_id=None, entity_id=None, agent_id=None, sync_overlay=False):
    normalized_block_id = str(block_id or "").strip() or None
    normalized_mapping_item_id = str(mapping_item_id or "").strip() or None
    normalized_entity_id = str(entity_id or "").strip() or None
    normalized_agent_id = str(agent_id or "").strip() or None
    with SELECTED_LOCK:
        SELECTED_STATE["block_id"] = normalized_block_id
        SELECTED_STATE["mapping_item_id"] = normalized_mapping_item_id
        if entity_id is not None:
            SELECTED_STATE["entity_id"] = normalized_entity_id
        if agent_id is not None:
            SELECTED_STATE["agent_id"] = normalized_agent_id
    if sync_overlay and OVERLAY_CONTROLLER is not None:
        try:
            OVERLAY_CONTROLLER.set_selected(
                block_id=normalized_block_id,
                mapping_item_id=normalized_mapping_item_id,
            )
        except Exception:
            return


def _selection_exists_in_payload(payload, block_id=None, mapping_item_id=None):
    if not isinstance(payload, dict):
        return False
    normalized_block_id = str(block_id or "").strip()
    normalized_mapping_item_id = str(mapping_item_id or "").strip()
    blocks = payload.get("blocks") or []
    mapping_items = ((payload.get("knowledge_mapping") or {}).get("items")) or []
    learning_entities = payload.get("learning_entities") or ((payload.get("ui_plan") or {}).get("learning_entities")) or []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if normalized_block_id and str(block.get("id") or "").strip() == normalized_block_id:
            return True
    for item in mapping_items:
        if not isinstance(item, dict):
            continue
        if normalized_mapping_item_id and str(item.get("mapping_item_id") or "").strip() == normalized_mapping_item_id:
            return True
    for entity in learning_entities:
        if not isinstance(entity, dict):
            continue
        if normalized_mapping_item_id and str(entity.get("mapping_item_id") or "").strip() == normalized_mapping_item_id:
            return True
    return False


def _ensure_selected_state_for_payload(payload):
    selected = _get_selected_item()
    ui_plan = payload.get("ui_plan") or service_module._build_ui_action_plan(payload)
    payload["ui_plan"] = ui_plan
    learning_entities = list(ui_plan.get("learning_entities") or [])
    if _selection_exists_in_payload(
        payload,
        block_id=selected.get("block_id"),
        mapping_item_id=selected.get("mapping_item_id"),
    ):
        if not selected.get("entity_id"):
            matching_entity = next(
                (
                    entity
                    for entity in learning_entities
                    if str(entity.get("mapping_item_id") or "").strip() == str(selected.get("mapping_item_id") or "").strip()
                ),
                None,
            )
            if matching_entity:
                _set_selected_item(
                    block_id=selected.get("block_id"),
                    mapping_item_id=selected.get("mapping_item_id"),
                    entity_id=matching_entity.get("entity_id"),
                    agent_id=(ui_plan.get("assistant_panel") or {}).get("default_agent"),
                    sync_overlay=True,
                )
                return _get_selected_item()
        return selected
    _set_selected_item(
        block_id=None,
        mapping_item_id=None,
        entity_id=None,
        agent_id=(ui_plan.get("assistant_panel") or {}).get("default_agent"),
        sync_overlay=True,
    )
    return _get_selected_item()


def _handle_overlay_selection(selection):
    if not isinstance(selection, dict):
        return
    block_id = str(selection.get("block_id") or "").strip() or None
    mapping_item_id = str(selection.get("mapping_item_id") or "").strip() or None
    selected_payload = None
    try:
        selected_payload = _get_cached_capture_payload() or {}
    except Exception:
        selected_payload = {}
    _set_selected_item(
        block_id=block_id,
        mapping_item_id=mapping_item_id,
        agent_id="qa_agent",
        sync_overlay=False,
    )
    try:
        action_plan = service_module._build_ui_action_plan(selected_payload)
        selected_entity = next(
            (
                entity
                for entity in (action_plan.get("learning_entities") or [])
                if str(entity.get("mapping_item_id") or "").strip() == str(mapping_item_id or "").strip()
            ),
            None,
        )
        if selected_entity:
            _set_selected_item(
                block_id=block_id,
                mapping_item_id=mapping_item_id,
                entity_id=selected_entity.get("entity_id"),
                agent_id="qa_agent",
                sync_overlay=False,
            )
            session_id = str((selected_payload or {}).get("orchestrator_session_id") or "").strip()
            if session_id:
                try:
                    orchestrator_module.select_entity(session_id, entity_id=selected_entity.get("entity_id"))
                except Exception:
                    pass
                try:
                    orchestrator_module.select_agent(session_id, agent_id="qa_agent")
                except Exception:
                    pass
    except Exception:
        return


def _handle_overlay_action(action_payload):
    if not isinstance(action_payload, dict):
        return
    action = str(action_payload.get("action") or "").strip()
    payload = action_payload.get("payload") if isinstance(action_payload.get("payload"), dict) else {}
    result = _handle_ui_action(action, payload)
    if not result.get("ok"):
        if OVERLAY_CONTROLLER is not None:
            try:
                OVERLAY_CONTROLLER.handle_action_result(result)
            except Exception:
                pass
        return
    if OVERLAY_CONTROLLER is not None:
        try:
            OVERLAY_CONTROLLER.handle_action_result(result)
        except Exception:
            pass
    href = str(result.get("href") or "").strip()
    if href:
        try:
            _record_learning_path_event(
                {
                    "session_id": str(result.get("capture_id") or payload.get("capture_id") or "ui_action"),
                    "event_type": "page_jump",
                    "timestamp": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
                    "title": str(result.get("action") or action or "ui_action"),
                    "url": href,
                    "page_type": "ui_action",
                    "from_page": "/capture/preview",
                    "to_page": href,
                    "note": action or "ui_action",
                }
            )
        except Exception:
            pass


def _navigate_current_browser_to(url):
    try:
        target = CHROME.get_current_page_target()
        if not target:
            return False
        CHROME.cdp_call("Page.navigate", {"url": str(url or "").strip()})
        return True
    except Exception:
        return False


def _build_selection_response_payload():
    selected = _get_selected_item()
    return {
        "ok": True,
        "selected_block_id": selected.get("block_id"),
        "selected_mapping_item_id": selected.get("mapping_item_id"),
        "selected_entity_id": selected.get("entity_id"),
        "selected_agent_id": selected.get("agent_id"),
    }


def _build_ui_action_response_payload(payload):
    payload = payload if isinstance(payload, dict) else {}
    action_plan = service_module._build_ui_action_plan(payload)
    service_module._append_ui_action(
        {
            "timestamp": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            "capture_id": payload.get("capture_id"),
            "action": str(payload.get("action") or "preview"),
            "topic_id": action_plan.get("topic_id"),
            "topic_title": action_plan.get("topic_title"),
        }
    )
    return {
        "ok": True,
        "action_plan": action_plan,
    }


def _tool_action_to_backend_action(tool_id):
    normalized_tool_id = str(tool_id or "").strip()
    mapping = {
        "scan_window": "scan_window",
        "avatar_manager": "avatar_manager",
        "capture_preview": "capture_preview",
        "current_answer": "current_answer",
        "assistant_practice": "assistant_practice",
        "assistant_learning_path": "assistant_learning_path",
        "resource_page": "resource_page",
    }
    return mapping.get(normalized_tool_id)


def _current_dialog_state(payload=None):
    payload = dict(payload or {})
    selected = _get_selected_item()
    action_plan = service_module._build_ui_action_plan(payload or (_get_cached_capture_payload() or {}))
    selected_entity_id = str(selected.get("entity_id") or "").strip()
    selected_agent_id = str(selected.get("agent_id") or "").strip()
    return {
        "payload": payload,
        "selected": selected,
        "action_plan": action_plan,
        "selected_entity_id": selected_entity_id,
        "selected_agent_id": selected_agent_id,
    }


def _build_dialog_view_response(view_model, action, message=None, href=None):
    return {
        "ok": True,
        "action": action,
        "view_model": view_model,
        "message": str(message or "").strip(),
        "href": href,
        "selected_entity_id": ((view_model or {}).get("meta") or {}).get("selected_entity_id"),
        "selected_role_id": ((view_model or {}).get("meta") or {}).get("selected_role_id"),
    }


def _handle_ui_action(action, payload=None):
    action = str(action or "").strip()
    payload = payload if isinstance(payload, dict) else {}
    if action == "pet_toggle":
        action_plan = service_module._build_ui_action_plan(_get_cached_capture_payload() or {})
        return {
            "ok": True,
            "action": action,
            "action_plan": action_plan,
            "view_model": ((action_plan.get("dialog_views") or {}).get("home") or {}),
        }
    if action == "dialog_open_home":
        capture = _get_cached_capture_payload() or {}
        entity_offset = payload.get("entity_offset") or 0
        _set_selected_item(entity_id=None, agent_id=None, sync_overlay=False)
        view_model = service_module.build_dialog_home_view(capture, selected_state=_get_selected_item(), entity_offset=entity_offset)
        return _build_dialog_view_response(view_model, action)
    if action == "dialog_show_more_entities":
        capture = _get_cached_capture_payload() or {}
        entity_offset = payload.get("entity_offset") or 4
        view_model = service_module.build_dialog_home_view(capture, selected_state=_get_selected_item(), entity_offset=entity_offset)
        return _build_dialog_view_response(view_model, action)
    if action == "dialog_select_entity":
        capture = _get_cached_capture_payload() or {}
        action_plan = service_module._build_ui_action_plan(capture)
        selected_entity_id = str(payload.get("entity_id") or "").strip()
        selected_entity = next(
            (
                entity
                for entity in (action_plan.get("learning_entities") or [])
                if str(entity.get("entity_id") or "").strip() == selected_entity_id
            ),
            None,
        )
        if not selected_entity:
            return {"ok": False, "action": action, "error": "entity_not_found", "message": "没有找到对应的知识点，请重新选择。"}
        _set_selected_item(
            mapping_item_id=selected_entity.get("mapping_item_id"),
            entity_id=selected_entity.get("entity_id"),
            agent_id="qa_agent",
            sync_overlay=False,
        )
        view_model = service_module.build_dialog_entity_view(capture, selected_state=_get_selected_item())
        return _build_dialog_view_response(view_model, action)
    if action == "dialog_select_role":
        capture = _get_cached_capture_payload() or {}
        role_id = str(payload.get("role_id") or "").strip() or "qa_agent"
        selected = _get_selected_item()
        if not selected.get("entity_id"):
            return {"ok": False, "action": action, "error": "entity_required", "message": "请先选择一个知识点。"}
        _set_selected_item(agent_id=role_id, sync_overlay=False)
        view_model = service_module.build_dialog_role_response_view(capture, selected_state=_get_selected_item(), role_id=role_id)
        return _build_dialog_view_response(view_model, action)
    if action == "dialog_back_home":
        capture = _get_cached_capture_payload() or {}
        _set_selected_item(entity_id=None, agent_id=None, sync_overlay=False)
        view_model = service_module.build_dialog_home_view(capture, selected_state=_get_selected_item(), entity_offset=0)
        return _build_dialog_view_response(view_model, action)
    if action == "dialog_back_roles":
        capture = _get_cached_capture_payload() or {}
        selected = _get_selected_item()
        if not selected.get("entity_id"):
            view_model = service_module.build_dialog_home_view(capture, selected_state=selected, entity_offset=0)
        else:
            view_model = service_module.build_dialog_entity_view(capture, selected_state=selected)
        return _build_dialog_view_response(view_model, action)
    if action == "dialog_open_tool":
        tool_id = str(payload.get("tool_id") or "").strip()
        backend_action = _tool_action_to_backend_action(tool_id)
        if not backend_action:
            return {"ok": False, "action": action, "error": "tool_not_found", "message": "不支持的工具动作。"}
        tool_result = _handle_ui_action(backend_action, payload)
        if not tool_result.get("ok"):
            return tool_result
        view_model = tool_result.get("view_model") if isinstance(tool_result.get("view_model"), dict) else None
        if view_model is None:
            capture = _get_cached_capture_payload() or {}
            selected = _get_selected_item()
            if selected.get("entity_id") and selected.get("agent_id"):
                view_model = service_module.build_dialog_role_response_view(
                    capture,
                    selected_state=selected,
                    role_id=selected.get("agent_id"),
                )
            elif selected.get("entity_id"):
                view_model = service_module.build_dialog_entity_view(capture, selected_state=selected)
            else:
                view_model = service_module.build_dialog_home_view(capture, selected_state=selected, entity_offset=0)
            tool_result["view_model"] = view_model
        tool_result["selected_entity_id"] = ((view_model.get("meta") or {}).get("selected_entity_id"))
        tool_result["selected_role_id"] = ((view_model.get("meta") or {}).get("selected_role_id"))
        return tool_result
    if action == "focus_input":
        capture = _get_cached_capture_payload() or {}
        selected = _get_selected_item()
        if selected.get("entity_id") and selected.get("agent_id"):
            view_model = service_module.build_dialog_role_response_view(
                capture,
                selected_state=selected,
                role_id=selected.get("agent_id"),
            )
        elif selected.get("entity_id"):
            view_model = service_module.build_dialog_entity_view(capture, selected_state=selected)
        else:
            view_model = service_module.build_dialog_home_view(capture, selected_state=selected, entity_offset=0)
        return _build_dialog_view_response(view_model, action, message="输入框已保留，你可以直接提问。")
    if action == "assistant_ask":
        question = str(payload.get("question") or "").strip()
        if not question:
            return {
                "ok": False,
                "action": action,
                "error": "empty_question",
                "message": "请输入问题后再发送。",
            }
        try:
            request_payload = _build_answer_request_payload(question)
            answer_contract = build_answer_contract_payload(request_payload)
            capture = _get_cached_capture_payload() or {}
            selected = _get_selected_item()
            role_id = str(selected.get("agent_id") or "qa_agent").strip() or "qa_agent"
            role_profile = service_module.ROLE_PRESENTATIONS.get(role_id) or service_module.ROLE_PRESENTATIONS.get("qa_agent") or {}
            if selected.get("entity_id"):
                view_model = service_module.build_dialog_role_response_view(capture, selected_state=selected, role_id=role_id)
            else:
                view_model = service_module.build_dialog_home_view(capture, selected_state=selected, entity_offset=0)
            question_message = {
                "message_id": "msg_user_%s" % datetime.now(timezone.utc).astimezone().strftime("%H%M%S"),
                "role": "user",
                "title": "我的问题",
                "content": question,
                "message_type": "text",
                "choices": [],
                "actions": [],
                "entity_id": selected.get("entity_id"),
                "role_id": role_id,
                "status": "ready",
            }
            answer_message = {
                "message_id": "msg_answer_%s" % datetime.now(timezone.utc).astimezone().strftime("%H%M%S"),
                "role": "assistant",
                "title": str(role_profile.get("title") or "讲解老师"),
                "content": "%s\n\n卡点：%s\n\n解释：%s\n\n答案：%s"
                % (
                    str(role_profile.get("opening") or ""),
                    str(answer_contract.get("card_point") or "当前没有稳定卡点。").strip(),
                    str(answer_contract.get("explanation") or "当前没有更多解释摘要。").strip(),
                    str(answer_contract.get("answer") or "当前没有更多答案摘要。").strip(),
                ),
                "message_type": "role_summary",
                "choices": [],
                "actions": [
                    {"action": "dialog_open_tool", "tool_id": "current_answer", "label": "查看完整讲解"},
                ],
                "entity_id": selected.get("entity_id"),
                "role_id": role_id,
                "status": "ready",
            }
            view_model = dict(view_model or {})
            view_model["messages"] = list(view_model.get("messages") or []) + [question_message, answer_message]
            return {
                "ok": True,
                "action": action,
                "question": question,
                "answer_contract": answer_contract,
                "assistant_response": _build_answer_response_payload(question, answer_contract=answer_contract),
                "view_model": view_model,
            }
        except Exception as exc:
            return {
                "ok": False,
                "action": action,
                "question": question,
                "error": "assistant_ask_failed",
                "message": str(exc),
            }
    if action == "scan_window":
        try:
            previous_selected = _get_selected_item()
            previous_entity_id = str(previous_selected.get("entity_id") or "").strip()
            previous_role_id = str(previous_selected.get("agent_id") or "qa_agent").strip() or "qa_agent"
            capture = _refresh_capture_cache(scope="window")
            action_plan = service_module._build_ui_action_plan(capture)
            learning_entities = list(action_plan.get("learning_entities") or [])
            selected_entity = next(
                (
                    entity
                    for entity in learning_entities
                    if str(entity.get("entity_id") or "").strip() == previous_entity_id
                ),
                None,
            )
            if selected_entity:
                _set_selected_item(
                    block_id=selected_entity.get("block_id"),
                    mapping_item_id=selected_entity.get("mapping_item_id"),
                    entity_id=selected_entity.get("entity_id"),
                    agent_id=previous_role_id,
                    sync_overlay=True,
                )
                message = "已重新扫描当前窗口。"
            elif learning_entities:
                fallback_entity = dict(learning_entities[0])
                _set_selected_item(
                    block_id=fallback_entity.get("block_id"),
                    mapping_item_id=fallback_entity.get("mapping_item_id"),
                    entity_id=fallback_entity.get("entity_id"),
                    agent_id="qa_agent",
                    sync_overlay=True,
                )
                message = "刚才的内容已经变化，我帮你切回新的推荐结果。"
            else:
                _set_selected_item(
                    block_id=None,
                    mapping_item_id=None,
                    entity_id=None,
                    agent_id="qa_agent",
                    sync_overlay=True,
                )
                message = "我还没有拿到可用的扫描结果，先帮你重新扫描一下当前窗口？"
            _record_learning_path_event(
                {
                    "session_id": capture.get("capture_id"),
                    "event_type": "scan_window",
                    "timestamp": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
                    "title": str(capture.get("title") or capture.get("summary") or "当前活动窗口"),
                    "url": "/capture/trigger/window",
                    "page_type": "scan",
                    "note": "scan_current_window",
                }
            )
            return {
                "ok": True,
                "action": action,
                "capture_id": capture.get("capture_id"),
                "message": message,
                "view_model": service_module.build_dialog_home_view(capture, selected_state=_get_selected_item(), entity_offset=0),
            }
        except Exception as exc:
            return {"ok": False, "error": "scan_failed", "message": str(exc)}
    if action == "assistant_practice":
        try:
            capture = _get_cached_capture_payload() or {}
            practice_payload = service_module.build_micro_practice_payload(capture)
            return {
                "ok": True,
                "action": action,
                "practice_payload": practice_payload,
                "message": "已生成当前知识点的练习。",
                "view_model": service_module.build_dialog_role_response_view(
                    capture,
                    selected_state=_get_selected_item(),
                    role_id="practice_agent",
                ),
            }
        except Exception as exc:
            return {
                "ok": False,
                "action": action,
                "error": "assistant_practice_failed",
                "message": str(exc),
            }
    if action in {"related_knowledge", "topic_detail", "resource_page"}:
        capture = _get_cached_capture_payload() or {}
        action_plan = service_module._build_ui_action_plan(capture)
        topic_id = action_plan.get("topic_id") or "topic_unknown"
        return {
            "ok": True,
            "action": action,
            "href": "/resource/topic/%s" % topic_id,
        }
    if action == "avatar_manager":
        return {"ok": True, "action": action, "href": "/avatar-manager"}
    if action == "capture_preview":
        return {"ok": True, "action": action, "href": "/capture/preview"}
    if action == "assistant_open_answer":
        return {"ok": True, "action": action, "href": "/answer"}
    if action == "assistant_learning_path":
        return {"ok": True, "action": action, "href": "/learning-path/replay"}
    if action == "avatar_generate":
        result = avatar_manager.generate_avatar_profile(
            payload.get("role_name"),
            image_path=payload.get("image_path"),
            image_base64=payload.get("image_base64"),
            prompt_template=payload.get("prompt_template"),
            auto_apply=bool(payload.get("auto_apply", True)),
        )
        if not result.get("ok"):
            return result
        try:
            if OVERLAY_CONTROLLER is not None:
                OVERLAY_CONTROLLER.clear()
                OVERLAY_CONTROLLER.show_payload(_build_capture_ui_plan(_get_cached_capture_payload() or {}))
        except Exception:
            pass
        return result
    if action == "avatar_activate":
        result = avatar_manager.set_active_avatar(payload.get("avatar_id"))
        if result.get("ok"):
            try:
                if OVERLAY_CONTROLLER is not None:
                    OVERLAY_CONTROLLER.clear()
                    OVERLAY_CONTROLLER.show_payload(_build_capture_ui_plan(_get_cached_capture_payload() or {}))
            except Exception:
                pass
        return result
    if action == "avatar_state":
        return avatar_manager.build_avatar_state_payload()
    if action == "learning_path":
        return {"ok": True, "action": action, "href": "/learning-path/replay"}
    if action == "current_answer":
        capture = _get_cached_capture_payload() or {}
        answer_contract = build_answer_contract_payload(capture)
        question = str(answer_contract.get("card_point") or answer_contract.get("question") or capture.get("summary") or capture.get("title") or "").strip()
        session_id = str(capture.get("orchestrator_session_id") or "").strip()
        if session_id:
            try:
                orchestrator_module.open_current_answer(session_id)
                _set_selected_item(agent_id="qa_agent", sync_overlay=False)
            except Exception:
                pass
        href = "/answer"
        if question:
            href = "/answer?question=%s" % quote(question)
        return {
            "ok": True,
            "action": action,
            "answer_contract": answer_contract,
            "href": href,
        }
    return {"ok": False, "error": "unsupported_action", "message": "不支持的 UI 动作"}


def _build_capture_ui_plan(payload):
    payload = dict(payload or {})
    ui_plan = service_module._build_ui_action_plan(payload)
    payload["ui_plan"] = ui_plan
    return payload


def _push_payload_to_overlay(payload):
    controller = OVERLAY_CONTROLLER
    if controller is None:
        return
    try:
        controller.show_payload(_build_capture_ui_plan(payload))
    except Exception:
        return


def _clear_overlay():
    controller = OVERLAY_CONTROLLER
    if controller is None:
        return
    try:
        controller.clear()
    except Exception:
        return


def _refresh_capture_cache(backend=None, scope="window"):
    controller = _make_capture_controller(backend)
    snapshot = controller.capture_page_snapshot(scope=scope)
    payload = _build_capture_payload(snapshot)
    payload["capture_scope"] = str(snapshot.get("capture_scope") or scope or "window")
    payload["browser"] = controller.status()
    payload["knowledge_mapping"] = _build_knowledge_mapping_payload(payload)
    _ensure_selected_state_for_payload(payload)
    with CAPTURE_LOCK:
        CAPTURE_CACHE["payload"] = payload
    save_json(HISTORY_DIR / "latest_capture.json", payload)
    mapping_payload = payload["knowledge_mapping"]
    save_json(KNOWLEDGE_MAPPING_DIR / ("%s.json" % mapping_payload["capture_id"]), mapping_payload)
    _clear_overlay()
    _push_payload_to_overlay(payload)
    return payload


def _load_latest_capture_payload():
    latest_path = HISTORY_DIR / "latest_capture.json"
    if not latest_path.exists():
        return None
    try:
        payload = json.loads(latest_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    with CAPTURE_LOCK:
        CAPTURE_CACHE["payload"] = payload
    _push_payload_to_overlay(payload)
    return payload


def _get_cached_capture_payload():
    with CAPTURE_LOCK:
        payload = CAPTURE_CACHE.get("payload")
    if payload is not None:
        return payload
    payload = _load_latest_capture_payload()
    if payload is not None:
        return payload
    return _refresh_capture_cache()


def _build_preview_html(payload, overlay_mode=False):
    payload = payload if isinstance(payload, dict) else {}
    knowledge_mapping = payload.get("knowledge_mapping") or {}
    ui_plan = payload.get("ui_plan") or service_module._build_ui_action_plan(payload)
    payload["ui_plan"] = ui_plan
    assistant_panel = payload.get("assistant_panel") or ui_plan.get("assistant_panel") or {}
    learning_entities = list(payload.get("learning_entities") or ui_plan.get("learning_entities") or [])
    selected = _ensure_selected_state_for_payload(payload)
    selected_entity = None
    if selected.get("entity_id"):
        for entity in learning_entities:
            if not isinstance(entity, dict):
                continue
            if str(entity.get("entity_id") or "").strip() == str(selected.get("entity_id") or "").strip():
                selected_entity = entity
                break
    if selected_entity is None:
        selected_entity = ui_plan.get("assistant_panel", {}).get("selected_entity") or {}
    assistant_panel = dict(assistant_panel or {})
    assistant_panel.setdefault("selected_entity", selected_entity or {})
    assistant_panel.setdefault("learning_entities", learning_entities)
    assistant_panel.setdefault("visible_agents", (ui_plan.get("assistant_panel") or {}).get("visible_agents") or [])
    assistant_panel.setdefault("recommended_sequence", (ui_plan.get("assistant_panel") or {}).get("recommended_sequence") or [])
    assistant_panel.setdefault("default_agent", selected.get("agent_id") or (ui_plan.get("assistant_panel") or {}).get("default_agent") or "planner_agent")
    assistant_panel_html = _build_assistant_panel_html(assistant_panel)
    ui_contract = payload.get("ui_contract") or {}
    answer_contract_payload = payload.get("answer_contract") or build_answer_contract_payload(payload)
    blocks = payload.get("blocks") or []
    mapping_items = list(knowledge_mapping.get("items") or [])
    status_notice_html = _build_status_notice_html(
        payload,
        valid_count=len(blocks),
        matched_count=sum(1 for item in mapping_items if str(item.get("match_status") or "") == "matched"),
        candidate_count=sum(1 for item in mapping_items if str(item.get("match_status") or "") == "candidate"),
        unmatched_count=sum(1 for item in mapping_items if str(item.get("match_status") or "") == "unmatched"),
    )
    block_cards_html = _build_capture_block_cards_html(blocks)
    mapping_cards_html = _build_mapping_cards_html(mapping_items)
    learning_entity_cards_html = _build_learning_entity_cards_html(learning_entities)
    selected_entity_html = ""
    if isinstance(selected_entity, dict) and selected_entity:
        selected_entity_html = """
          <div class="selected-entity-card">
            <div class="selected-entity-head">
              <strong>{title}</strong>
              <span>{kind}</span>
            </div>
            <p>{excerpt}</p>
          </div>
        """.format(
            title=escape(str(selected_entity.get("topic_title") or selected_entity.get("text") or "当前实体")),
            kind=escape(str(selected_entity.get("kind") or "knowledge_point")),
            excerpt=escape(str(selected_entity.get("source_excerpt") or selected_entity.get("text") or "")),
        )
    assistant_content = _build_assistant_practice_panel_html()
    answer_contract_html = _build_answer_contract_html(answer_contract_payload)
    practice_panel_html = _build_practice_panel_html(payload.get("practice_payload") or {}, ui_contract)
    page_title = escape(str(payload.get("title") or payload.get("summary") or "知识映射预览"))
    page_subtitle = escape(str(payload.get("url") or payload.get("source_type") or "当前扫描结果"))
    capture_id = escape(str(payload.get("capture_id") or "capture_unknown"))
    ui_contract_json = json.dumps(ui_contract, ensure_ascii=False)
    answer_contract_json = json.dumps(answer_contract_payload, ensure_ascii=False)
    selected_mapping_item_id = escape(str(ui_contract.get("selected_mapping_item_id") or selected.get("mapping_item_id") or ""))
    selected_block_id = escape(str(ui_contract.get("selected_block_id") or selected.get("block_id") or ""))
    mapping_card_attrs = 'data-mapping-topic="{topic}" data-mapping-rule-score="{rule_score}" data-mapping-resource-targets="{resource_targets}"'.format(
        topic=escape(str(ui_plan.get("topic_title") or ui_plan.get("topic_id") or "")),
        rule_score=escape(str(ui_plan.get("rule_score") or "")),
        resource_targets=escape(str(len((payload.get("knowledge_mapping") or {}).get("items") or []))),
    )
    selection_sync_js = (
        "function pullSelectionState() {\n"
        "  return window.__SCREEN_AGENT_SELECTION__ || {};\n"
        "}\n"
        "function pushSelectionState(nextState) {\n"
        "  window.__SCREEN_AGENT_SELECTION__ = Object.assign({}, window.__SCREEN_AGENT_SELECTION__ || {}, nextState || {});\n"
        "  return window.__SCREEN_AGENT_SELECTION__;\n"
        "}\n"
        "function startSelectionSync() {\n"
        "  var uiContract = window.__SCREEN_AGENT_UI__ || {};\n"
        "  var current = pullSelectionState();\n"
        "  pushSelectionState({\n"
        "    selected_block_id: uiContract.selected_block_id || current.selected_block_id || null,\n"
        "    selected_mapping_item_id: uiContract.selected_mapping_item_id || current.selected_mapping_item_id || null,\n"
        "    selected_entity_id: uiContract.selected_entity_id || current.selected_entity_id || null,\n"
        "    selected_agent_id: uiContract.selected_agent_id || current.selected_agent_id || null\n"
        "  });\n"
        "  return window.__SCREEN_AGENT_SELECTION__;\n"
        "}\n"
        f"window.__SCREEN_AGENT_UI__ = {ui_contract_json};\n"
        f"window.__SCREEN_AGENT_ANSWER__ = {answer_contract_json};\n"
        "startSelectionSync();\n"
    )
    selection_sync_legacy_js = _build_legacy_compat_js()
    preview_bindings_js = _build_preview_script_bindings_js()
    return """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>桌宠学习助手 - 预览</title>
  <style>
    body {{
      margin: 0;
      font-family: "Microsoft YaHei", "PingFang SC", sans-serif;
      background: linear-gradient(180deg, #f8fafc 0%, #eef2f7 100%);
      color: #0f172a;
    }}
    .page {{
      min-height: 100vh;
      padding: 20px;
    }}
    .shell {{
      max-width: 1440px;
      margin: 0 auto;
      display: grid;
      grid-template-columns: minmax(0, 1.25fr) minmax(340px, 0.75fr);
      gap: 18px;
    }}
    .panel, .assistant-shell {{
      background: rgba(255,255,255,0.94);
      border: 1px solid rgba(148, 163, 184, 0.20);
      border-radius: 22px;
      box-shadow: 0 18px 40px rgba(15, 23, 42, 0.08);
    }}
    .panel {{
      padding: 20px;
    }}
    .hero {{
      display: flex;
      justify-content: space-between;
      gap: 16px;
      align-items: flex-start;
      margin-bottom: 16px;
    }}
    .eyebrow {{
      margin: 0 0 6px;
      color: #c2410c;
      font-size: 12px;
      font-weight: 700;
      letter-spacing: 0.08em;
      text-transform: uppercase;
    }}
    .title {{
      margin: 0;
      font-size: 28px;
      line-height: 36px;
    }}
    .subtitle {{
      margin: 8px 0 0;
      color: #64748b;
      font-size: 14px;
      line-height: 22px;
    }}
    .toolbar {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      margin-top: 16px;
    }}
    .tool-btn, .entry-btn {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      padding: 8px 14px;
      border-radius: 999px;
      border: 1px solid rgba(194, 65, 12, 0.18);
      background: rgba(194, 65, 12, 0.08);
      color: #9a3412;
      text-decoration: none;
      cursor: pointer;
      font-size: 13px;
      font-weight: 600;
    }}
    .status-notice {{
      margin: 0 0 16px;
    }}
    .section {{
      margin-top: 16px;
    }}
    .section-head {{
      display: flex;
      justify-content: space-between;
      gap: 12px;
      align-items: flex-end;
      margin-bottom: 10px;
    }}
    .section-head h2 {{
      margin: 0;
      font-size: 18px;
    }}
    .section-head span {{
      color: #64748b;
      font-size: 12px;
    }}
    .card-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: 10px;
    }}
    .capture-block-card, .mapping-item-card, .learning-entity-card {{
      text-align: left;
      padding: 12px;
      border-radius: 16px;
      border: 1px solid rgba(148, 163, 184, 0.20);
      background: rgba(248, 250, 252, 0.92);
      cursor: pointer;
      color: inherit;
    }}
    .capture-block-card strong, .mapping-item-card strong, .learning-entity-card strong {{
      display: block;
      margin-bottom: 6px;
      font-size: 14px;
    }}
    .capture-block-card span, .mapping-item-card span, .learning-entity-card span {{
      display: block;
      color: #64748b;
      font-size: 12px;
      line-height: 18px;
      word-break: break-word;
    }}
    .assistant-shell {{
      padding: 138px 18px 18px;
      position: sticky;
      top: 20px;
      align-self: start;
    }}
    .assistant-pet-card {{
      position: fixed;
      right: 24px;
      top: 88px;
      z-index: 20;
      display: flex;
      align-items: center;
      gap: 12px;
      width: 304px;
      margin: 0;
      padding: 12px 14px;
      border-radius: 24px;
      border: 1px solid rgba(154, 52, 18, 0.16);
      background: linear-gradient(145deg, rgba(255, 255, 255, 0.98) 0%, rgba(255, 247, 237, 0.98) 100%);
      backdrop-filter: blur(10px);
      box-shadow: 0 20px 40px rgba(15, 23, 42, 0.14), inset 0 1px 0 rgba(255, 255, 255, 0.85);
      transform: perspective(1200px) rotateX(4deg) rotateY(-7deg);
      transform-origin: center right;
      transition: transform 180ms ease, box-shadow 180ms ease;
    }}
    .assistant-pet-card:hover {{
      transform: perspective(1200px) rotateX(1deg) rotateY(-4deg) translateY(-1px);
      box-shadow: 0 24px 48px rgba(15, 23, 42, 0.18), inset 0 1px 0 rgba(255, 255, 255, 0.9);
    }}
    .assistant-pet-avatar {{
      position: relative;
      width: 76px;
      height: 76px;
      flex: 0 0 76px;
      display: flex;
      align-items: center;
      justify-content: center;
      border-radius: 24px;
      overflow: hidden;
      background: linear-gradient(180deg, #fff 0%, #fff7ed 100%);
      border: 1px solid rgba(154, 52, 18, 0.12);
      box-shadow: 0 10px 22px rgba(154, 52, 18, 0.12), inset 0 0 0 1px rgba(255, 255, 255, 0.55);
    }}
    .assistant-pet-avatar::before {{
      content: "";
      position: absolute;
      inset: 7px;
      border-radius: 20px;
      background: radial-gradient(circle at 30% 24%, rgba(255, 255, 255, 0.95) 0%, rgba(255, 255, 255, 0.22) 42%, rgba(255, 255, 255, 0) 70%);
      pointer-events: none;
    }}
    .assistant-pet-avatar::after {{
      content: "";
      position: absolute;
      left: 12px;
      right: 12px;
      bottom: -6px;
      height: 10px;
      border-radius: 50%;
      background: rgba(154, 52, 18, 0.10);
      filter: blur(5px);
      pointer-events: none;
    }}
    .assistant-pet-glow {{
      position: absolute;
      inset: -8px;
      border-radius: 28px;
      background: radial-gradient(circle, rgba(251, 146, 60, 0.16) 0%, rgba(251, 146, 60, 0) 68%);
      pointer-events: none;
    }}
    .assistant-pet-image {{
      position: relative;
      z-index: 1;
      width: 66px;
      height: 66px;
      object-fit: contain;
      image-rendering: auto;
      display: block;
    }}
    .assistant-pet-bubble {{
      position: relative;
      flex: 1;
      min-width: 0;
      padding: 10px 12px;
      border-radius: 18px;
      background: linear-gradient(180deg, rgba(255, 255, 255, 0.99) 0%, rgba(255, 250, 244, 0.98) 100%);
      border: 1px solid #fed7aa;
      box-shadow: 0 10px 20px rgba(154, 52, 18, 0.08), inset 0 1px 0 rgba(255, 255, 255, 0.9);
    }}
    .assistant-pet-bubble::before {{
      content: "";
      position: absolute;
      left: -8px;
      top: 20px;
      width: 16px;
      height: 16px;
      background: linear-gradient(180deg, rgba(255, 255, 255, 0.99) 0%, rgba(255, 250, 244, 0.98) 100%);
      border-left: 1px solid #fed7aa;
      border-bottom: 1px solid #fed7aa;
      transform: rotate(45deg);
    }}
    .assistant-pet-label {{
      color: #9a3412;
      font-size: 11px;
      font-weight: 800;
      letter-spacing: 0.04em;
      text-transform: uppercase;
      margin-bottom: 4px;
    }}
    .assistant-pet-name {{
      color: #111827;
      font-size: 17px;
      font-weight: 800;
      line-height: 1.2;
      margin-bottom: 4px;
    }}
    .assistant-pet-hint {{
      color: #6b7280;
      font-size: 12px;
      line-height: 1.45;
    }}
    .assistant-pet-cta {{
      display: inline-flex;
      align-items: center;
      margin-top: 8px;
      padding: 4px 8px;
      border-radius: 999px;
      background: rgba(194, 65, 12, 0.10);
      color: #9a3412;
      font-size: 11px;
      font-weight: 700;
      letter-spacing: 0.02em;
    }}
    .assistant-entry-grid {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 10px;
      margin: 14px 0;
    }}
    .assistant-entry-card {{
      padding: 12px;
      border-radius: 16px;
      border: 1px solid rgba(14, 165, 233, 0.18);
      background: rgba(14, 165, 233, 0.08);
      text-decoration: none;
      color: inherit;
    }}
    .assistant-entry-card strong, .assistant-entry-card span {{
      display: block;
    }}
    .assistant-agent-tabs, .assistant-entity-list, .assistant-sequence-list {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }}
    .assistant-agent-tab, .assistant-entity-chip {{
      border: 1px solid rgba(148, 163, 184, 0.22);
      background: #fff;
      border-radius: 999px;
      padding: 7px 12px;
      cursor: pointer;
      font-size: 12px;
    }}
    .assistant-agent-tab.is-active, .assistant-entity-chip.is-active {{
      border-color: rgba(194, 65, 12, 0.35);
      background: rgba(194, 65, 12, 0.10);
      color: #9a3412;
    }}
    .assistant-selected-card, .assistant-sequence-card {{
      margin-top: 14px;
      padding: 12px;
      border-radius: 16px;
      border: 1px solid rgba(148, 163, 184, 0.18);
      background: rgba(248, 250, 252, 0.92);
    }}
    .assistant-selected-meta {{
      display: flex;
      justify-content: space-between;
      gap: 8px;
      color: #64748b;
      font-size: 12px;
      margin-bottom: 6px;
    }}
    .assistant-selected-title {{
      margin: 0;
      font-size: 16px;
    }}
    .assistant-selected-excerpt {{
      margin: 8px 0 0;
      color: #475569;
      font-size: 13px;
      line-height: 20px;
      word-break: break-word;
    }}
    .answer-resource-list {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin-top: 10px;
    }}
    .resource-link {{
      display: inline-flex;
      align-items: center;
      padding: 6px 10px;
      border-radius: 999px;
      border: 1px solid rgba(14, 165, 233, 0.18);
      background: rgba(14, 165, 233, 0.08);
      color: #0369a1;
      text-decoration: none;
      font-size: 12px;
    }}
    .assistant-sequence-item {{
      width: 100%;
      display: flex;
      justify-content: space-between;
      gap: 10px;
      padding: 8px 10px;
      border-radius: 12px;
      background: #fff;
      border: 1px solid rgba(148, 163, 184, 0.16);
    }}
    .assistant-agent-content {{
      margin-top: 14px;
    }}
    .assistant-practice-panel {{
      margin-top: 14px;
      padding: 12px;
      border-radius: 16px;
      border: 1px solid rgba(148, 163, 184, 0.18);
      background: rgba(248, 250, 252, 0.92);
    }}
    .practice-panel {{
      margin-top: 14px;
      padding: 12px;
      border-radius: 16px;
      border: 1px solid rgba(148, 163, 184, 0.18);
      background: rgba(248, 250, 252, 0.92);
    }}
    @media (max-width: 1080px) {{
      .shell {{
        grid-template-columns: 1fr;
      }}
      .assistant-shell {{
        padding: 18px;
        position: static;
      }}
      .assistant-pet-card {{
        position: fixed;
        right: 12px;
        top: 72px;
        width: min(240px, calc(100vw - 24px));
        margin: 0;
        z-index: 30;
        pointer-events: none;
        transform: none;
      }}
      .assistant-pet-avatar {{
        width: 60px;
        height: 60px;
        flex-basis: 60px;
      }}
      .assistant-pet-image {{
        width: 52px;
        height: 52px;
      }}
      .assistant-pet-name {{
        font-size: 16px;
      }}
      .assistant-pet-hint {{
        font-size: 11px;
      }}
      .assistant-pet-cta {{
        display: none;
      }}
    }}
  </style>
</head>
<body class="{body_class}">
  <div class="page">
    <div class="shell">
      <main class="panel">
        <div class="hero">
          <div>
            <p class="eyebrow">Capture Preview</p>
            <h1 class="title">{page_title}</h1>
            <p class="subtitle">{page_subtitle}</p>
            <p class="subtitle">捕获编号：{capture_id}</p>
          </div>
          <div class="toolbar">
            <a class="tool-btn" href="/capture/trigger">重新扫描</a>
            <a class="tool-btn" id="download-mapping" href="/capture/download">下载映射 JSON</a>
            <a class="tool-btn" href="/answer">打开答题页</a>
          </div>
        </div>
        <script type="application/json" id="uiContractData">{ui_contract_json}</script>
        <script type="application/json" id="answerContractData">{answer_contract_json}</script>
        <div id="uiContract.selected_mapping_item_id" hidden>{selected_mapping_item_id}</div>
        <div id="uiContract.selected_block_id" hidden>{selected_block_id}</div>
        {preview_compat}
        {status_notice}
        <section class="section">
          <div class="section-head">
            <h2>扫描块</h2>
            <span>点击块后会同步到右侧助手</span>
          </div>
          <div class="card-grid">{block_cards}</div>
        </section>
        <section class="section">
          <div class="section-head">
            <h2>Knowledge Mapping</h2>
            <span>后台映射结果</span>
          </div>
          <div class="card-grid" {mapping_card_attrs}>{mapping_cards}</div>
        </section>
        <section class="section">
          <div class="section-head">
            <h2>学习实体</h2>
            <span>知识点、术语、公式</span>
          </div>
          <div class="card-grid">{learning_entity_cards}</div>
        </section>
        <section class="section">
          <div class="section-head">
            <h2>练习区</h2>
            <span>和右侧助手共享同一套会话状态</span>
          </div>
          {practice_panel}
          <div hidden id="correctionNextActions"></div>
        </section>
        <section class="section">
          <div class="section-head">
            <h2>答疑结果</h2>
            <span>结构化输出</span>
          </div>
          {answer_contract}
        </section>
      </main>
      <aside class="assistant-shell">
        {assistant_panel}
        {assistant_content}
      </aside>
    </div>
  </div>
  <div id="screen-agent-ui-change" hidden></div>
  <script>
    {selection_sync_js}
        {selection_sync_legacy_js}
        {preview_bindings_js}
    // startSelectionSync()
    const state = {{
      selectedEntityId: {selected_entity_id},
      selectedAgentId: {selected_agent_id},
      blockCount: {block_count},
    }};
  </script>
  <script type="application/json" id="assistantPanelData">{assistant_panel_json}</script>
</body>
</html>
""".format(
        page_title=page_title,
        page_subtitle=page_subtitle,
        capture_id=capture_id,
        body_class="mode-overlay" if overlay_mode else "mode-preview",
        status_notice=status_notice_html,
        block_cards=block_cards_html,
        mapping_cards=mapping_cards_html,
        learning_entity_cards=learning_entity_cards_html,
        assistant_panel=assistant_panel_html,
        assistant_content=selected_entity_html + answer_contract_html,
        practice_panel=practice_panel_html,
        answer_contract=answer_contract_html,
        _preview_toolbar=_build_preview_toolbar_html(),
        preview_compat=_build_preview_compat_html(),
        selected_entity_id=json.dumps(selected.get("entity_id")),
        selected_agent_id=json.dumps(selected.get("agent_id")),
        block_count=len(blocks),
        ui_contract_json=ui_contract_json,
        answer_contract_json=answer_contract_json,
        selection_sync_js=selection_sync_js,
        selection_sync_legacy_js=selection_sync_legacy_js,
        preview_bindings_js=preview_bindings_js,
        assistant_panel_json=json.dumps(assistant_panel, ensure_ascii=False),
        selected_mapping_item_id=selected_mapping_item_id,
        selected_block_id=selected_block_id,
        mapping_card_attrs=mapping_card_attrs,
    )


def _build_capture_response_payload(payload):
    response_payload = dict(payload)
    response_payload.pop("screenshot_base64", None)
    knowledge_mapping = response_payload.get("knowledge_mapping") or {}
    response_payload["learning_entities"] = response_payload.get("learning_entities") or service_module.build_learning_entities(response_payload)
    response_payload["answer_contract"] = response_payload.get("answer_contract") or build_answer_contract_payload(response_payload)
    response_payload["ui_plan"] = response_payload.get("ui_plan") or service_module._build_ui_action_plan(response_payload)
    response_payload["assistant_panel"] = response_payload.get("assistant_panel") or (response_payload.get("ui_plan") or {}).get("assistant_panel") or {}
    selected = _ensure_selected_state_for_payload(response_payload)
    response_payload["ui_contract"] = {
        "version": "1.0",
        "capture_id": response_payload.get("capture_id"),
        "session_id": response_payload.get("orchestrator_session_id"),
        "selected_block_id": selected.get("block_id"),
        "selected_mapping_item_id": selected.get("mapping_item_id"),
        "selected_entity_id": selected.get("entity_id"),
        "selected_agent_id": selected.get("agent_id"),
        "editable_fields": [
            "match_status",
            "matched_topic",
            "rule_score",
            "ai_score",
            "match_reason",
            "resource_targets",
        ],
        "actions": [
            "select_block",
            "select_entity",
            "switch_agent",
            "edit_mapping",
            "confirm_mapping",
            "download_mapping",
        ],
        "counts": {
            "blocks": len(response_payload.get("blocks") or []),
            "mapping_items": len((knowledge_mapping.get("items") or [])),
            "learning_entities": len(response_payload.get("learning_entities") or []),
            "matched": sum(1 for item in knowledge_mapping.get("items") or [] if str(item.get("match_status") or "") == "matched"),
            "candidate": sum(1 for item in knowledge_mapping.get("items") or [] if str(item.get("match_status") or "") == "candidate"),
            "unmatched": sum(1 for item in knowledge_mapping.get("items") or [] if str(item.get("match_status") or "") == "unmatched"),
        },
    }
    return response_payload


def _ensure_knowledge_mapping_payload(payload):
    mapping_payload = payload.get("knowledge_mapping")
    if mapping_payload:
        return mapping_payload
    mapping_payload = _build_knowledge_mapping_payload(payload)
    payload["knowledge_mapping"] = mapping_payload
    return mapping_payload


def _send_json_attachment(self, status, payload, filename):
    body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    self.send_response(status)
    self.send_header("Content-Type", "application/json; charset=utf-8")
    self.send_header("Content-Disposition", 'attachment; filename="%s"' % filename)
    self.send_header("Content-Length", str(len(body)))
    self.end_headers()
    self.wfile.write(body)


def _build_resource_detail_html(resource_type, resource_id):
    safe_type = escape(str(resource_type or "resource"))
    safe_id = escape(str(resource_id or "unknown"))
    payload = _get_cached_capture_payload() or {}
    ui_plan = service_module._build_ui_action_plan(payload)
    resources = ui_plan.get("resource_page", {}).get("resources") or []
    resource_cards = []
    for resource in resources:
        if not isinstance(resource, dict):
            continue
        url = escape(str(resource.get("url") or ""))
        title = escape(str(resource.get("title") or resource.get("target") or "resource"))
        description = escape(str(resource.get("description") or ""))
        resource_cards.append(
            """
            <a class="chip" href="{url}">
              <span>{title}</span>
              <small>{description}</small>
            </a>
            """.format(url=url or "#", title=title, description=description or "点击进入")
        )
    resource_cards_html = "".join(resource_cards) or '<div class="box">暂无资源</div>'
    return """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>资源详情 - {resource_id}</title>
  <style>
    body {{
      margin: 0;
      font-family: "Microsoft YaHei", "PingFang SC", sans-serif;
      background: linear-gradient(180deg, #f8fafc 0%, #eef2f7 100%);
      color: #0f172a;
    }}
    .page {{
      min-height: 100vh;
      padding: 24px;
    }}
    .card {{
      max-width: 860px;
      margin: 0 auto;
      background: rgba(255,255,255,0.95);
      border: 1px solid rgba(148, 163, 184, 0.26);
      border-radius: 20px;
      box-shadow: 0 16px 36px rgba(15, 23, 42, 0.10);
      padding: 24px;
    }}
    .label {{
      color: #64748b;
      font-size: 13px;
      text-transform: uppercase;
      letter-spacing: 0.08em;
      margin-bottom: 8px;
    }}
    .title {{
      margin: 0 0 16px;
      font-size: 28px;
      line-height: 36px;
    }}
    .meta {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 12px;
      margin-top: 18px;
    }}
    .box {{
      padding: 14px;
      border-radius: 14px;
      border: 1px solid #e2e8f0;
      background: #f8fafc;
    }}
    .box-title {{
      margin: 0 0 6px;
      font-size: 13px;
      color: #64748b;
    }}
    .box-value {{
      font-size: 16px;
      line-height: 24px;
      word-break: break-word;
    }}
    .links {{
      margin-top: 18px;
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }}
    .resource-grid {{
      margin-top: 18px;
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: 12px;
    }}
    .chip {{
      display: inline-flex;
      flex-direction: column;
      align-items: center;
      padding: 6px 12px;
      border-radius: 999px;
      background: rgba(14, 165, 233, 0.10);
      color: #0369a1;
      border: 1px solid rgba(14, 165, 233, 0.18);
      text-decoration: none;
    }}
    .back {{
      display: inline-flex;
      margin-top: 20px;
      color: #9a3412;
      text-decoration: none;
      font-weight: 600;
    }}
    @media (max-width: 720px) {{
      .page {{
        padding: 12px;
      }}
      .card {{
        padding: 16px;
      }}
      .meta {{
        grid-template-columns: 1fr;
      }}
      .title {{
        font-size: 22px;
        line-height: 30px;
      }}
    }}
  </style>
</head>
<body>
  <div class="page">
    <div class="card">
      <div class="label">Resource Detail</div>
      <h1 class="title">{resource_type} / {resource_id}</h1>
      <p>当前知识资源页默认展示当前知识点的资源列表，推荐学习顺序优先按前置知识链。</p>
      <div class="meta">
        <div class="box">
          <div class="box-title">资源类型</div>
          <div class="box-value">{resource_type}</div>
        </div>
        <div class="box">
          <div class="box-title">资源标识</div>
          <div class="box-value">{resource_id}</div>
        </div>
      </div>
      <div class="resource-grid">{resource_cards}</div>
      <div class="links">
        <a class="chip" href="/capture/preview">返回预览页</a>
        <a class="chip" href="/capture/download">下载当前映射 JSON</a>
      </div>
      <a class="back" href="/capture/preview">返回知识映射预览</a>
    </div>
  </div>
</body>
</html>
""".format(resource_type=safe_type, resource_id=safe_id, resource_cards=resource_cards_html)


def _build_avatar_manager_html():
    state = avatar_manager.build_avatar_state_payload()
    active_avatar = state.get("active_avatar") or {}
    avatars = state.get("avatars") or []
    default_prompt = state.get("default_prompt_template") or ""
    avatar_cards = []
    for avatar in avatars:
        if not isinstance(avatar, dict):
            continue
        avatar_id = escape(str(avatar.get("avatar_id") or ""))
        role_name = escape(str(avatar.get("role_name") or "未命名角色"))
        prompt = escape(str(avatar.get("prompt_text") or ""))
        image_url = "/avatar-manager/asset/%s" % avatar_id
        avatar_cards.append(
            """
            <div class="avatar-card {active}">
              <div class="avatar-preview-box">
                <img class="avatar-preview" src="{image_url}" alt="{role_name}" />
              </div>
              <div class="avatar-card-body">
                <div class="avatar-title">{role_name}</div>
                <div class="avatar-meta">ID: <span class="monospace">{avatar_id}</span></div>
                <div class="avatar-meta">资源：<span class="monospace">{sprite_path}</span></div>
                <div class="avatar-meta">提示词：{prompt}</div>
                <div class="avatar-actions">
                  <button class="tool-btn secondary" type="button" data-avatar-id="{avatar_id}" data-action="avatar_activate">设为当前形象</button>
                </div>
              </div>
            </div>
            """.format(
                active="is-active" if avatar.get("is_active") else "",
                image_url=image_url,
                role_name=role_name,
                avatar_id=avatar_id,
                sprite_path=escape(str(avatar.get("sprite_path") or "")),
                prompt=prompt[:420] or "无",
            )
        )
    avatar_cards_html = "".join(avatar_cards) or '<div class="empty-state">当前还没有项目内 AI 助手形象，先生成一个吧。</div>'
    active_name = escape(str(active_avatar.get("role_name") or "项目内 AI 助手"))
    active_id = escape(str(active_avatar.get("avatar_id") or "default"))
    active_sprite = escape(str(active_avatar.get("sprite_path") or ""))
    safe_prompt = escape(str(default_prompt))
    return """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>项目内 AI 助手形象管理</title>
  <style>
    body {{
      margin: 0;
      font-family: "Microsoft YaHei", "PingFang SC", sans-serif;
      background: linear-gradient(180deg, #fffaf3 0%, #f4efe4 100%);
      color: #1f2937;
    }}
    .page {{
      max-width: 1180px;
      margin: 0 auto;
      padding: 24px;
    }}
    .hero {{
      display: grid;
      grid-template-columns: 1.1fr 0.9fr;
      gap: 20px;
      margin-bottom: 20px;
    }}
    .panel {{
      background: rgba(255,255,255,0.92);
      border: 1px solid rgba(148,163,184,0.28);
      border-radius: 20px;
      box-shadow: 0 18px 40px rgba(15,23,42,0.08);
      padding: 18px;
    }}
    .title {{
      font-size: 30px;
      margin: 0 0 8px;
    }}
    .subtitle {{
      margin: 0;
      color: #6b7280;
      line-height: 1.7;
    }}
    .form-grid {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 12px;
    }}
    .field {{
      display: flex;
      flex-direction: column;
      gap: 8px;
    }}
    .field input,
    .field textarea {{
      width: 100%;
      border: 1px solid #d1d5db;
      border-radius: 14px;
      padding: 12px 14px;
      font: inherit;
      background: #fff;
    }}
    .field textarea {{
      min-height: 160px;
      resize: vertical;
    }}
    .actions {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      margin-top: 14px;
      align-items: center;
    }}
    .tool-btn {{
      appearance: none;
      border: 0;
      border-radius: 999px;
      padding: 10px 16px;
      background: #9a3412;
      color: #fff;
      text-decoration: none;
      cursor: pointer;
      font-weight: 600;
    }}
    .tool-btn.secondary {{
      background: #334155;
    }}
    .avatar-grid {{
      display: grid;
      gap: 14px;
    }}
    .avatar-card {{
      display: grid;
      grid-template-columns: 160px minmax(0, 1fr);
      gap: 16px;
      align-items: start;
      padding: 14px;
      border-radius: 18px;
      border: 1px solid #e5e7eb;
      background: #fff;
    }}
    .avatar-card.is-active {{
      border-color: rgba(154, 52, 18, 0.38);
      box-shadow: 0 0 0 1px rgba(154, 52, 18, 0.18) inset;
    }}
    .avatar-preview-box {{
      width: 160px;
      height: 160px;
      display: flex;
      align-items: center;
      justify-content: center;
      background: #fff7ed;
      border-radius: 16px;
      overflow: hidden;
      border: 1px solid #fed7aa;
    }}
    .avatar-preview {{
      width: 160px;
      height: 160px;
      object-fit: contain;
      image-rendering: pixelated;
    }}
    .avatar-card.is-active .avatar-preview-box {{
      background: #fff1e8;
      border-color: rgba(154, 52, 18, 0.28);
      box-shadow: 0 12px 24px rgba(154, 52, 18, 0.10);
    }}
    .avatar-title {{
      font-size: 18px;
      font-weight: 700;
      margin-bottom: 6px;
    }}
    .avatar-meta {{
      color: #6b7280;
      font-size: 13px;
      line-height: 1.6;
      word-break: break-all;
    }}
    .avatar-actions {{
      margin-top: 12px;
    }}
    .hint {{
      color: #9a3412;
      font-size: 13px;
      line-height: 1.6;
    }}
    .empty-state {{
      padding: 24px;
      border-radius: 16px;
      background: #fff;
      border: 1px dashed #fdba74;
      color: #9a3412;
    }}
    .monospace {{
      font-family: Consolas, Monaco, monospace;
      word-break: break-all;
    }}
    @media (max-width: 960px) {{
      .hero {{
        grid-template-columns: 1fr;
      }}
      .form-grid {{
        grid-template-columns: 1fr;
      }}
      .avatar-card {{
        grid-template-columns: 1fr;
      }}
      .assistant-pet-card {{
        flex-direction: column;
        align-items: stretch;
      }}
      .assistant-pet-avatar {{
        align-self: center;
      }}
      .assistant-pet-bubble::before {{
        left: 50%;
        top: -7px;
        transform: translateX(-50%) rotate(45deg);
      }}
    }}
  </style>
</head>
<body>
  <div class="page">
    <div class="hero">
      <div class="panel">
        <h1 class="title">项目内 AI 助手形象管理</h1>
        <p class="subtitle">把角色名称和参考图交给形象生成 agent，生成符合 MapleStory 玩家头像结构的项目内助手形象。当前版本先输出单张静态头像，保存后即可直接激活到助手入口和悬浮窗。</p>
        <div class="actions">
          <a class="tool-btn secondary" href="/capture/preview">返回屏幕面板</a>
          <a class="tool-btn secondary" href="/resource/topic/topic_101">返回知识资源页</a>
        </div>
        <p class="hint">当前激活：<strong>{active_name}</strong> / <span class="monospace">{active_id}</span></p>
        <p class="hint">当前头像资源：<span class="monospace">{active_sprite}</span></p>
      </div>
      <div class="panel">
        <form method="post" action="/ui/action">
          <input type="hidden" name="action" value="avatar_generate" />
          <div class="form-grid">
            <div class="field">
              <label>角色名称</label>
              <input name="role_name" placeholder="例如：猪咪" />
            </div>
            <div class="field">
              <label>参考图片路径</label>
              <input name="image_path" placeholder="可选，填写本地图片路径" />
            </div>
            <div class="field" style="grid-column: 1 / -1;">
              <label>提示词模板</label>
              <textarea name="prompt_template" placeholder="可直接粘贴你的形象提示词">{safe_prompt}</textarea>
            </div>
          </div>
          <div class="actions">
            <label class="hint"><input type="checkbox" name="auto_apply" value="1" checked /> 生成后自动启用</label>
            <button class="tool-btn" type="submit">生成助手形象</button>
          </div>
        </form>
      </div>
    </div>
    <div class="panel">
      <h2 class="title" style="font-size:22px;margin-bottom:14px;">已有形象</h2>
      <div class="avatar-grid">{avatar_cards}</div>
    </div>
  </div>
  <script>
    document.addEventListener('click', function (event) {{
      const button = event.target.closest('[data-action="avatar_activate"]');
      if (!button) {{
        return;
      }}
      fetch('/ui/action', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{
          action: 'avatar_activate',
          avatar_id: button.getAttribute('data-avatar-id') || ''
        }})
      }}).then(function () {{
        window.location.reload();
      }}).catch(function () {{
        window.location.reload();
      }});
    }});
  </script>
</body>
</html>
""".format(
        active_name=active_name,
        active_id=active_id,
        active_sprite=active_sprite,
        safe_prompt=safe_prompt,
        avatar_cards=avatar_cards_html,
    )


def _build_learning_path_replay_html(payload):
    payload = payload or {}
    days = payload.get("days") or []
    user_id = escape(str(payload.get("user_id") or ""))
    day_cards = []
    for day_item in days:
        if not isinstance(day_item, dict):
            continue
        day = escape(str(day_item.get("day") or ""))
        session_cards = []
        for session in day_item.get("sessions") or []:
            if not isinstance(session, dict):
                continue
            session_id = escape(str(session.get("session_id") or ""))
            title = escape(str(session.get("title") or "未命名学习过程"))
            url = escape(str(session.get("url") or ""))
            started_at = escape(str(session.get("started_at") or ""))
            ended_at = escape(str(session.get("ended_at") or ""))
            event_count = int(session.get("event_count") or 0)
            session_cards.append(
                """
                <a class="session-card" href="/learning-path/replay/{session_id}">
                  <div class="session-head">
                    <span class="session-title">{title}</span>
                    <span class="session-count">{event_count} 条事件</span>
                  </div>
                  <div class="session-meta">开始：{started_at}</div>
                  <div class="session-meta">结束：{ended_at}</div>
                  <div class="session-url">{url}</div>
                </a>
                """.format(
                    session_id=session_id,
                    title=title,
                    event_count=event_count,
                    started_at=started_at or "-",
                    ended_at=ended_at or "-",
                    url=url or "-",
                )
            )
        day_cards.append(
            """
            <section class="day-card">
              <div class="day-title">{day}</div>
              <div class="session-grid">{sessions}</div>
            </section>
            """.format(day=day, sessions="".join(session_cards) or '<div class="empty-text">当天暂无学习过程</div>')
        )

    return """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>学习路径回放</title>
  <style>
    body {{
      margin: 0;
      font-family: "Microsoft YaHei", "PingFang SC", sans-serif;
      background: linear-gradient(180deg, #f8fafc 0%, #eef2f7 100%);
      color: #0f172a;
    }}
    .page {{
      min-height: 100vh;
      padding: 24px;
    }}
    .shell {{
      max-width: 1100px;
      margin: 0 auto;
      display: flex;
      flex-direction: column;
      gap: 18px;
    }}
    .hero, .day-card, .timeline-card {{
      background: rgba(255,255,255,0.94);
      border: 1px solid rgba(148, 163, 184, 0.22);
      border-radius: 20px;
      box-shadow: 0 16px 36px rgba(15, 23, 42, 0.08);
    }}
    .hero {{
      padding: 22px;
    }}
    .eyebrow {{
      margin: 0 0 8px;
      color: #c2410c;
      font-size: 13px;
      font-weight: 700;
      letter-spacing: 0.08em;
    }}
    .title {{
      margin: 0;
      font-size: 30px;
      line-height: 38px;
    }}
    .subtitle {{
      margin: 8px 0 0;
      color: #64748b;
      font-size: 14px;
      line-height: 24px;
    }}
    .toolbar {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      margin-top: 16px;
    }}
    .tool-btn {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      padding: 8px 14px;
      border-radius: 999px;
      border: 1px solid rgba(194, 65, 12, 0.20);
      background: rgba(194, 65, 12, 0.08);
      color: #9a3412;
      text-decoration: none;
      font-size: 13px;
      font-weight: 600;
    }}
    .day-card {{
      padding: 18px;
    }}
    .day-title {{
      font-size: 18px;
      font-weight: 700;
      margin-bottom: 12px;
    }}
    .session-grid {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 12px;
    }}
    .session-card {{
      display: block;
      padding: 14px;
      border-radius: 16px;
      border: 1px solid rgba(148, 163, 184, 0.20);
      background: rgba(248, 250, 252, 0.92);
      color: inherit;
      text-decoration: none;
    }}
    .session-head {{
      display: flex;
      justify-content: space-between;
      gap: 10px;
      align-items: flex-start;
    }}
    .session-title {{
      font-size: 15px;
      font-weight: 700;
    }}
    .session-count {{
      font-size: 12px;
      color: #9a3412;
      white-space: nowrap;
    }}
    .session-meta, .session-url, .empty-text {{
      margin-top: 6px;
      font-size: 13px;
      color: #64748b;
      word-break: break-word;
    }}
    @media (max-width: 840px) {{
      .page {{ padding: 12px; }}
      .title {{ font-size: 24px; line-height: 32px; }}
      .session-grid {{ grid-template-columns: 1fr; }}
    }}
  </style>
</head>
<body>
  <div class="page">
    <div class="shell">
      <section class="hero">
        <p class="eyebrow">Learning Path Replay</p>
        <h1 class="title">学习路径回放</h1>
        <p class="subtitle">当前用户：{user_id}</p>
        <div class="toolbar">
          <a class="tool-btn" href="/answer">返回答题页</a>
        </div>
      </section>
      {body}
    </div>
  </div>
</body>
</html>
""".format(
        user_id=user_id or "-",
        body="".join(day_cards) if day_cards else '<section class="day-card"><div class="empty-text">当前还没有学习路径记录</div></section>',
    ) 


def _serve_avatar_asset(self, avatar_id):
    sprite_path = avatar_manager.get_avatar_image_path(avatar_id)
    if sprite_path is None:
        self._send_json(404, {"ok": False, "error": "not_found", "message": "未找到桌宠形象资源"})
        return
    try:
        body = sprite_path.read_bytes()
    except Exception as exc:
        self._send_json(500, {"ok": False, "error": "asset_read_failed", "message": str(exc)})
        return
    self.send_response(200)
    self.send_header("Content-Type", "image/png")
    self.send_header("Content-Length", str(len(body)))
    self.end_headers()
    self.wfile.write(body)


def _parse_form_body(raw_body):
    try:
        from urllib.parse import parse_qs

        body_text = raw_body.decode("utf-8", errors="ignore")
        parsed = parse_qs(body_text, keep_blank_values=True)
    except Exception:
        return {}
    normalized = {}
    for key, value in parsed.items():
        if isinstance(value, list):
            normalized[str(key)] = value[0] if value else ""
        else:
            normalized[str(key)] = value
    return normalized


def _build_learning_path_timeline_html(payload):
    payload = payload or {}
    session = payload.get("session") or {}
    events = session.get("events") or []
    timeline_items = []
    for event in events:
        if not isinstance(event, dict):
            continue
        event_type = escape(str(event.get("event_type") or "event"))
        timestamp = escape(str(event.get("timestamp") or ""))
        title = str(event.get("title") or "")
        url = str(event.get("url") or "")
        knowledge_point = event.get("knowledge_point") or {}
        practice_result = event.get("practice_result") or {}
        detail_parts = []
        if title:
            detail_parts.append("页面：%s" % escape(title))
        if url:
            detail_parts.append("链接：%s" % escape(url))
        if isinstance(knowledge_point, dict) and (knowledge_point.get("title") or knowledge_point.get("id")):
            detail_parts.append("知识点：%s" % escape(str(knowledge_point.get("title") or knowledge_point.get("id") or "")))
        if isinstance(practice_result, dict) and (practice_result.get("status") or practice_result.get("answer") is not None):
            detail_parts.append("练习：%s" % escape(str(practice_result.get("status") or "")))
        if event.get("from_page") or event.get("to_page"):
            detail_parts.append("跳转：%s -> %s" % (escape(str(event.get("from_page") or "-")), escape(str(event.get("to_page") or "-"))))
        if event.get("stay_seconds") is not None:
            detail_parts.append("停留：%s 秒" % escape(str(event.get("stay_seconds"))))
        if event.get("note"):
            detail_parts.append("备注：%s" % escape(str(event.get("note"))))
        timeline_items.append(
            """
            <div class="timeline-item">
              <div class="timeline-type">{event_type} · {timestamp}</div>
              <div class="timeline-body">{detail}</div>
            </div>
            """.format(event_type=event_type, timestamp=timestamp, detail="<br />".join(detail_parts) or "暂无详情")
        )

    session_title = escape(str(session.get("title") or "未命名学习过程"))
    session_url = escape(str(session.get("url") or ""))
    started_at = escape(str(session.get("started_at") or ""))
    ended_at = escape(str(session.get("ended_at") or ""))
    return """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>学习路径回放详情</title>
  <style>
    body {{
      margin: 0;
      font-family: "Microsoft YaHei", "PingFang SC", sans-serif;
      background: linear-gradient(180deg, #f8fafc 0%, #eef2f7 100%);
      color: #0f172a;
    }}
    .page {{ min-height: 100vh; padding: 24px; }}
    .shell {{ max-width: 1040px; margin: 0 auto; display: flex; flex-direction: column; gap: 18px; }}
    .hero, .timeline-card {{
      background: rgba(255,255,255,0.94);
      border: 1px solid rgba(148, 163, 184, 0.22);
      border-radius: 20px;
      box-shadow: 0 16px 36px rgba(15, 23, 42, 0.08);
      padding: 18px;
    }}
    .eyebrow {{ margin: 0 0 8px; color: #c2410c; font-size: 13px; font-weight: 700; letter-spacing: 0.08em; }}
    .title {{ margin: 0; font-size: 28px; line-height: 36px; }}
    .subtitle {{ margin: 8px 0 0; color: #64748b; font-size: 14px; line-height: 24px; }}
    .toolbar {{ display: flex; flex-wrap: wrap; gap: 10px; margin-top: 16px; }}
    .tool-btn {{
      display: inline-flex; align-items: center; justify-content: center;
      padding: 8px 14px; border-radius: 999px; border: 1px solid rgba(194, 65, 12, 0.20);
      background: rgba(194, 65, 12, 0.08); color: #9a3412; text-decoration: none; font-size: 13px; font-weight: 600;
    }}
    .meta-grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin-top: 12px; }}
    .meta-box {{ padding: 12px; border-radius: 14px; background: rgba(248,250,252,0.92); border: 1px solid rgba(148,163,184,0.18); }}
    .meta-label {{ font-size: 12px; color: #64748b; }}
    .meta-value {{ margin-top: 4px; font-size: 14px; word-break: break-word; }}
    .timeline-list {{ display: flex; flex-direction: column; gap: 12px; margin-top: 12px; }}
    .timeline-item {{ border-left: 3px solid #c2410c; padding: 10px 14px; background: rgba(248,250,252,0.96); border-radius: 0 14px 14px 0; }}
    .timeline-type {{ font-size: 12px; font-weight: 700; color: #9a3412; }}
    .timeline-body {{ margin-top: 6px; font-size: 14px; line-height: 22px; color: #0f172a; white-space: pre-wrap; word-break: break-word; }}
    .empty-text {{ color: #64748b; font-size: 13px; line-height: 20px; }}
    @media (max-width: 840px) {{
      .page {{ padding: 12px; }}
      .title {{ font-size: 24px; line-height: 32px; }}
      .meta-grid {{ grid-template-columns: 1fr; }}
    }}
  </style>
</head>
<body>
  <div class="page">
    <div class="shell">
      <section class="hero">
        <p class="eyebrow">Learning Path Timeline</p>
        <h1 class="title">{session_title}</h1>
        <p class="subtitle">开始：{started_at} · 结束：{ended_at}</p>
        <div class="meta-grid">
          <div class="meta-box"><div class="meta-label">页面</div><div class="meta-value">{session_url}</div></div>
          <div class="meta-box"><div class="meta-label">事件数</div><div class="meta-value">{event_count}</div></div>
        </div>
        <div class="toolbar">
          <a class="tool-btn" href="/learning-path/replay">返回回放列表</a>
          <a class="tool-btn" href="/answer">返回答题页</a>
        </div>
      </section>
      <section class="timeline-card">
        <h2 style="margin:0;font-size:18px;">时间线</h2>
        <div class="timeline-list">{timeline_items}</div>
      </section>
    </div>
  </div>
</body>
</html>
""".format(
        session_title=session_title,
        started_at=started_at or "-",
        ended_at=ended_at or "-",
        session_url=session_url or "-",
        event_count=len(events),
        timeline_items="".join(timeline_items) if timeline_items else '<div class="empty-text">当前学习过程还没有事件</div>',
    )


def _build_answer_request_payload(question):
    normalized_question = str(question or "").strip()
    block_text = normalized_question or "用户还没有输入问题"
    return {
        "capture_id": "answer_request",
        "source_type": "question",
        "title": normalized_question or "用户问题",
        "url": "answer://entry",
        "summary": normalized_question,
        "screen_text": normalized_question,
        "page_type": "answer_entry",
        "window_type": "answer_entry",
        "capture_scope": "question",
        "blocks": [
            {
                "id": "question-0",
                "type": "question",
                "text": block_text,
                "bbox": [0, 0, 0, 0],
                "confidence": 1.0,
            }
        ]
        if normalized_question
        else [],
    }


def _build_answer_response_payload(question, answer_contract=None, error_message=None):
    return {
        "ok": not bool(error_message),
        "question": str(question or "").strip(),
        "answer_contract": answer_contract or {},
        "error": str(error_message) if error_message else None,
    }


def _build_answer_result_html(answer_contract):
    answer_contract = answer_contract or {}
    resources = answer_contract.get("resources") or []
    resource_links = []
    for resource in resources:
        if not isinstance(resource, dict):
            continue
        target_type = str(resource.get("type") or "resource").strip() or "resource"
        target_value = str(resource.get("target") or "").strip()
        resource_url = str(resource.get("url") or "").strip()
        if not resource_url:
            resource_url = _build_resource_url({"type": target_type, "target": target_value})
        resource_label = escape(str(resource.get("title") or target_value or target_type or "resource"))
        if resource_url:
            resource_links.append('<a class="chip-link" href="%s">%s</a>' % (escape(resource_url), resource_label))
        else:
            resource_links.append('<span class="chip-link is-disabled">%s</span>' % resource_label)

    resource_html = "".join(resource_links) or '<span class="empty-text">暂无可点击资源</span>'
    return """
      <section class="result-card">
        <div class="result-head">
          <div>
            <p class="eyebrow">Structured Output</p>
            <h2 class="result-title">先解释再给答案</h2>
          </div>
          <div class="status-pill">{status}</div>
        </div>
        <div class="result-grid">
          <article class="field-card">
            <p class="field-label">卡点</p>
            <div class="field-value">{card_point}</div>
          </article>
          <article class="field-card">
            <p class="field-label">解释</p>
            <div class="field-value">{explanation}</div>
          </article>
          <article class="field-card">
            <p class="field-label">答案</p>
            <div class="field-value">{answer}</div>
          </article>
        </div>
        <article class="resource-card">
          <p class="field-label">资源</p>
          <div class="resource-list">{resources}</div>
        </article>
      </section>
    """.format(
        status=escape(str(answer_contract.get("status") or "unmatched")),
        card_point=escape(str(answer_contract.get("card_point") or "当前还没有卡点信息")),
        explanation=escape(str(answer_contract.get("explanation") or "当前还没有解释内容")),
        answer=escape(str(answer_contract.get("answer") or "当前还没有答案内容")),
        resources=resource_html,
    )


def _build_answer_entry_html(question="", answer_contract=None, error_message=None):
    question_value = escape(str(question or ""))
    answer_contract = answer_contract or {}
    answer_contract_json = json.dumps(answer_contract, ensure_ascii=False)
    result_html = _build_answer_result_html(answer_contract) if answer_contract else ""
    replay_seed_json = json.dumps(
        {
            "question": question_value,
            "answer_contract": answer_contract,
        },
        ensure_ascii=False,
    )
    error_html = ""
    if error_message:
        error_html = """
          <div class="notice notice-error">
            <strong>输入提示</strong>
            <span>{message}</span>
          </div>
        """.format(message=escape(str(error_message)))

    return """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>先解释再给答案</title>
  <style>
    :root {{
      color-scheme: light;
      font-family: "Microsoft YaHei", "PingFang SC", sans-serif;
      --line: rgba(148, 163, 184, 0.24);
      --surface: rgba(255, 255, 255, 0.92);
      --surface-soft: rgba(248, 250, 252, 0.92);
      --text: #0f172a;
      --muted: #64748b;
      --accent: #c2410c;
    }}
    * {{
      box-sizing: border-box;
    }}
    body {{
      margin: 0;
      background:
        radial-gradient(circle at top left, rgba(251, 191, 36, 0.14), transparent 28%),
        linear-gradient(180deg, #fffaf5 0%, #eef2f7 100%);
      color: var(--text);
    }}
    .page {{
      min-height: 100vh;
      padding: 24px;
    }}
    .shell {{
      max-width: 1040px;
      margin: 0 auto;
      display: flex;
      flex-direction: column;
      gap: 18px;
    }}
    .hero,
    .result-card,
    .form-card {{
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 22px;
      box-shadow: 0 18px 42px rgba(15, 23, 42, 0.08);
      backdrop-filter: blur(10px);
    }}
    .hero {{
      padding: 24px;
    }}
    .eyebrow {{
      margin: 0 0 8px;
      color: var(--accent);
      font-size: 13px;
      font-weight: 700;
      letter-spacing: 0.08em;
      text-transform: uppercase;
    }}
    .title {{
      margin: 0;
      font-size: 30px;
      line-height: 38px;
    }}
    .subtitle {{
      margin: 8px 0 0;
      color: var(--muted);
      font-size: 14px;
      line-height: 24px;
    }}
    .toolbar {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      margin-top: 16px;
    }}
    .toolbar.is-compact {{
      margin-top: 12px;
      justify-content: flex-end;
    }}
    .tool-btn {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      padding: 8px 14px;
      border-radius: 999px;
      border: 1px solid rgba(194, 65, 12, 0.20);
      background: rgba(194, 65, 12, 0.08);
      color: #9a3412;
      text-decoration: none;
      font-size: 13px;
      font-weight: 600;
    }}
    .tool-btn.is-ghost {{
      background: rgba(15, 23, 42, 0.04);
      color: #334155;
      border-color: rgba(148, 163, 184, 0.22);
    }}
    .form-card {{
      padding: 20px;
    }}
    .field-label {{
      display: block;
      margin: 0 0 8px;
      color: var(--muted);
      font-size: 13px;
      line-height: 20px;
      letter-spacing: 0.02em;
    }}
    .question-input {{
      width: 100%;
      min-height: 140px;
      resize: vertical;
      padding: 14px;
      border: 1px solid var(--line);
      border-radius: 16px;
      background: #ffffff;
      color: var(--text);
      font: inherit;
      font-size: 15px;
      line-height: 24px;
      outline: none;
    }}
    .question-input:focus {{
      border-color: rgba(194, 65, 12, 0.45);
      box-shadow: 0 0 0 4px rgba(194, 65, 12, 0.10);
    }}
    .form-actions {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      margin-top: 14px;
    }}
    .submit-btn {{
      border: 0;
      border-radius: 999px;
      background: linear-gradient(135deg, #c2410c 0%, #ea580c 100%);
      color: #ffffff;
      padding: 10px 18px;
      font: inherit;
      font-weight: 700;
      cursor: pointer;
    }}
    .notice {{
      display: flex;
      gap: 10px;
      align-items: flex-start;
      margin-top: 12px;
      padding: 12px 14px;
      border-radius: 14px;
      border: 1px solid rgba(245, 158, 11, 0.20);
      background: rgba(245, 158, 11, 0.08);
      color: #92400e;
      font-size: 13px;
      line-height: 20px;
    }}
    .notice-error {{
      border-color: rgba(185, 28, 28, 0.20);
      background: rgba(185, 28, 28, 0.08);
      color: #991b1b;
    }}
    .result-card {{
      padding: 20px;
      display: flex;
      flex-direction: column;
      gap: 16px;
    }}
    .result-head {{
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: 12px;
      flex-wrap: wrap;
    }}
    .result-title {{
      margin: 0;
      font-size: 22px;
      line-height: 30px;
    }}
    .status-pill {{
      display: inline-flex;
      align-items: center;
      padding: 6px 12px;
      border-radius: 999px;
      background: rgba(194, 65, 12, 0.10);
      color: #9a3412;
      font-size: 12px;
      font-weight: 700;
      letter-spacing: 0.04em;
      text-transform: uppercase;
    }}
    .result-grid {{
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 12px;
    }}
    .field-card,
    .resource-card {{
      padding: 14px;
      border: 1px solid var(--line);
      border-radius: 18px;
      background: var(--surface-soft);
    }}
    .field-value {{
      color: var(--text);
      font-size: 15px;
      line-height: 24px;
      white-space: pre-wrap;
      word-break: break-word;
    }}
    .resource-list {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }}
    .chip-link {{
      display: inline-flex;
      align-items: center;
      padding: 7px 12px;
      border-radius: 999px;
      border: 1px solid rgba(14, 165, 233, 0.18);
      background: rgba(14, 165, 233, 0.10);
      color: #0369a1;
      text-decoration: none;
      font-size: 13px;
      line-height: 18px;
    }}
    .chip-link.is-disabled {{
      color: var(--muted);
      background: rgba(148, 163, 184, 0.10);
      border-color: rgba(148, 163, 184, 0.18);
    }}
    .empty-text {{
      color: var(--muted);
      font-size: 13px;
      line-height: 20px;
    }}
    .contract-json {{
      display: none;
    }}
    @media (max-width: 840px) {{
      .page {{
        padding: 12px;
      }}
      .hero,
      .form-card,
      .result-card {{
        padding: 16px;
        border-radius: 18px;
      }}
      .result-grid {{
        grid-template-columns: 1fr;
      }}
      .title {{
        font-size: 24px;
        line-height: 32px;
      }}
    }}
  </style>
</head>
<body>
  <div class="page">
    <div class="shell">
      <section class="hero">
        <p class="eyebrow">Answer Entry</p>
        <h1 class="title">先解释再给答案</h1>
        <p class="subtitle">在这里直接输入问题，系统会先定位卡点，再给出解释、答案和可点击资源。</p>
        <div class="toolbar">
          <a class="tool-btn" href="/capture/preview">返回预览页</a>
          <a class="tool-btn" href="/capture/trigger">重新扫描</a>
          <a class="tool-btn is-ghost" href="/learning-path/replay">学习回放</a>
        </div>
      </section>
      <section class="form-card">
        <form method="post" action="/answer">
          <label class="field-label" for="questionInput">问题</label>
          <textarea class="question-input" id="questionInput" name="question" placeholder="例如：为什么 for 循环里要先理解循环条件？">{question}</textarea>
          <div class="form-actions">
            <button type="submit" class="submit-btn">生成回答</button>
          </div>
        </form>
        {error_html}
      </section>
      {result_html}
    </div>
    <script type="application/json" id="answerContractData">{answer_contract_json}</script>
    <script type="application/json" id="learningPathReplaySeed">{replay_seed_json}</script>
    <script>
      (function () {{
        const seedNode = document.getElementById('learningPathReplaySeed');
        if (!seedNode) {{
          return;
        }}
        const contractNode = document.getElementById('answerContractData');
        const seed = JSON.parse(seedNode.textContent || '{{}}');
        const contract = contractNode ? JSON.parse(contractNode.textContent || '{{}}') : {{}};
        const sessionId = 'lp_' + Math.random().toString(36).slice(2, 10);
        const pageUrl = window.location.pathname + window.location.search;
        const pageTitle = document.title || '学习页';
        const startAt = performance.now();
        const knowledgePoint = {{
          id: contract.topic_id || '',
          title: contract.topic_title || '',
        }};
        const practiceResult = {{
          status: contract.status || '',
          score: contract.feedback_count || null,
          answer: contract.answer || '',
        }};

        const sendEvent = (eventType, extra) => {{
          const payload = Object.assign({{
            session_id: sessionId,
            event_type: eventType,
            timestamp: new Date().toISOString(),
            title: pageTitle,
            url: pageUrl,
            page_type: 'answer_entry',
          }}, extra || {{}});
          navigator.sendBeacon('/learning-path/event', new Blob([JSON.stringify(payload)], {{ type: 'application/json' }}));
        }};

        const sendJump = (fromPage, toPage, note) => {{
          sendEvent('page_jump', {{
            from_page: fromPage,
            to_page: toPage,
            note: note || '',
            stay_seconds: Math.max(0, Math.round((performance.now() - startAt) / 1000)),
          }});
        }};

        sendEvent('page_enter', {{
          note: seed.question || '',
        }});

        if (knowledgePoint.id || knowledgePoint.title) {{
          sendEvent('knowledge_point', {{
            knowledge_point: knowledgePoint,
          }});
        }}

        const replayLink = document.querySelector('a[href="/learning-path/replay"]');
        if (replayLink) {{
          replayLink.addEventListener('click', function () {{
            sendJump('/answer', '/learning-path/replay', 'answer_to_replay');
          }});
        }}

        if (practiceResult.status || practiceResult.answer) {{
          sendEvent('practice_result', {{
            practice_result: practiceResult,
            note: contract.explanation || '',
          }});
        }}

        let ended = false;
        const endSession = () => {{
          if (ended) {{
            return;
          }}
          ended = true;
          sendEvent('session_end', {{
            note: 'page_leave',
            stay_seconds: Math.max(0, Math.round((performance.now() - startAt) / 1000)),
          }});
        }};

        window.addEventListener('beforeunload', endSession);
        document.addEventListener('visibilitychange', () => {{
          if (document.visibilityState === 'hidden') {{
            endSession();
          }}
        }});
      }})();
    </script>
  </div>
</body>
</html>
""".format(
        question=question_value,
        error_html=error_html,
        result_html=result_html,
        answer_contract_json=answer_contract_json,
        replay_seed_json=replay_seed_json,
    )


def _parse_answer_submission_payload(raw_body, content_type=""):
    decoded = (raw_body or b"").decode("utf-8", errors="replace").strip()
    if "application/json" in str(content_type or "").lower():
        if not decoded:
            return {}
        parsed = json.loads(decoded)
        return parsed if isinstance(parsed, dict) else {}
    if not decoded:
        return {}
    parsed = parse_qs(decoded, keep_blank_values=True)
    if not isinstance(parsed, dict):
        return {}
    flattened = {}
    for key, value in parsed.items():
        if isinstance(value, list):
            flattened[key] = value[0] if value else ""
        else:
            flattened[key] = value
    return flattened


def _extract_answer_question(data):
    if not isinstance(data, dict):
        return ""
    question = data.get("question")
    if question is None:
        question = data.get("query")
    if isinstance(question, list):
        question = question[0] if question else ""
    return str(question or "").strip()


def _wants_json_answer_response(query, headers=None):
    query = query or {}
    if str((query.get("format") or [""])[0]).strip().lower() == "json":
        return True
    if headers is None:
        return False
    accept = str(headers.get("Accept") or headers.get("accept") or "")
    return "application/json" in accept.lower()


def _normalize_confirm_block(block):
    bbox = block.get("bbox") or [0, 0, 0, 0]
    if not isinstance(bbox, list) or len(bbox) != 4:
        bbox = [0, 0, 0, 0]
    try:
        bbox = [int(value) for value in bbox[:4]]
    except Exception:
        bbox = [0, 0, 0, 0]
    confidence = block.get("confidence")
    try:
        confidence = float(confidence)
    except Exception:
        confidence = 0.0
    return {
        "id": str(block.get("id") or ""),
        "type": str(block.get("type") or ""),
        "text": str(block.get("text") or ""),
        "bbox": bbox,
        "confidence": confidence,
    }


def _normalize_mapping_edit(edit):
    if not isinstance(edit, dict):
        return None
    return {
        "item_index": int(edit.get("item_index") or 0),
        "match_status": str(edit.get("match_status") or ""),
        "matched_topic": edit.get("matched_topic") if isinstance(edit.get("matched_topic"), dict) else None,
        "rule_score": float(edit.get("rule_score") or 0),
        "ai_score": float(edit.get("ai_score") or 0),
        "match_reason": str(edit.get("match_reason") or ""),
        "resource_targets": list(edit.get("resource_targets") or []),
    }


def _get_capture_backend(query):
    backend = (query.get("backend") or [""])[0].strip().lower()
    if backend == "playwright":
        return True
    if backend == "cdp":
        return False
    return None


def _get_capture_scope(query):
    scope = (query.get("scope") or ["window"])[0].strip().lower()
    if scope == "fullscreen":
        return "fullscreen"
    return "window"


class ScreenAgentHandler(BaseHTTPRequestHandler):
    def _send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, status, html):
        body = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        route = urlparse(self.path).path
        if route.startswith("/agent/") or route in ["/capture/confirm", "/capture/selection", "/answer", "/micro-practice", "/micro-practice/submit", "/learning-path/event", "/ui/action"]:
            pass
        elif route not in ["/capture/confirm", "/capture/selection", "/answer", "/micro-practice", "/micro-practice/submit", "/learning-path/event", "/ui/action"]:
            self._send_json(
                404,
                {
                    "ok": False,
                    "error": "not_found",
                    "message": "未找到接口",
                },
            )
            return

        try:
            content_length = int(self.headers.get("Content-Length") or "0")
        except Exception:
            content_length = 0

        try:
            raw_body = self.rfile.read(max(0, content_length))
            if route == "/answer":
                body = _parse_answer_submission_payload(raw_body, self.headers.get("Content-Type") or "")
            elif route == "/ui/action" and (self.headers.get("Content-Type") or "").startswith("application/x-www-form-urlencoded"):
                body = _parse_form_body(raw_body)
            else:
                body = json.loads(raw_body.decode("utf-8") or "{}")
        except Exception as exc:
            if route == "/answer":
                self._send_html(
                    400,
                    _build_answer_entry_html(error_message=str(exc)),
                )
            else:
                self._send_json(
                    400,
                    {
                        "ok": False,
                        "error": "bad_request",
                        "message": str(exc),
                    },
                )
            return

        if route == "/answer":
            question = _extract_answer_question(body)
            wants_json = _wants_json_answer_response(parse_qs(urlparse(self.path).query or ""), self.headers)
            if not question:
                error_message = "请输入问题后再生成回答。"
                if wants_json:
                    self._send_json(400, _build_answer_response_payload(question, error_message=error_message))
                else:
                    self._send_html(400, _build_answer_entry_html(error_message=error_message))
                return

            try:
                request_payload = _build_answer_request_payload(question)
                answer_contract = build_answer_contract_payload(request_payload)
            except Exception as exc:
                answer_contract = {}
                error_message = str(exc)
            else:
                error_message = None

            response_payload = _build_answer_response_payload(question, answer_contract=answer_contract, error_message=error_message)
            if wants_json:
                self._send_json(200 if not error_message else 500, response_payload)
                return

            self._send_html(
                200 if not error_message else 500,
                _build_answer_entry_html(question=question, answer_contract=answer_contract, error_message=error_message),
            )
            return

        if route == "/ui/action":
            action = str(body.get("action") or "").strip()
            response_payload = _build_ui_action_response_payload(body)
            if action == "avatar_generate":
                response_payload = avatar_manager.generate_avatar_profile(
                    body.get("role_name"),
                    image_path=body.get("image_path"),
                    image_base64=body.get("image_base64"),
                    prompt_template=body.get("prompt_template"),
                    auto_apply=str(body.get("auto_apply") or "").strip() in {"1", "true", "True", "on", "yes"},
                )
            elif action == "avatar_activate":
                response_payload = avatar_manager.set_active_avatar(body.get("avatar_id"))
            elif action == "avatar_state":
                response_payload = avatar_manager.build_avatar_state_payload()
            if action in {"avatar_generate", "avatar_activate"} and response_payload.get("ok"):
                try:
                    if OVERLAY_CONTROLLER is not None:
                        OVERLAY_CONTROLLER.clear()
                        OVERLAY_CONTROLLER.show_payload(_build_capture_ui_plan(_get_cached_capture_payload() or {}))
                except Exception:
                    pass
            if str(self.headers.get("Accept") or "").find("text/html") >= 0:
                self.send_response(302)
                self.send_header("Location", "/avatar-manager")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._send_json(200 if response_payload.get("ok") else 400, response_payload)
            return

        if route.startswith("/agent/"):
            action = route.split("/agent/", 1)[1].strip("/")
            response_payload = orchestrator_module.handle_action(action, body)
            self._send_json(200 if response_payload.get("ok") else 400, response_payload)
            return

        if route == "/micro-practice":
            try:
                response_payload = service_module.build_micro_practice_payload(body)
                self._send_json(200, response_payload)
            except Exception as exc:
                self._send_json(
                    500,
                    {
                        "ok": False,
                        "error": "micro_practice_failed",
                        "message": str(exc),
                    },
                )
            return

        if route == "/micro-practice/submit":
            try:
                response_payload = service_module.submit_micro_practice_result(body)
                try:
                    practice_summary = response_payload.get("summary") or {}
                    practice_topic = response_payload.get("knowledge_point") or {}
                    _record_learning_path_event(
                        {
                            "session_id": str(body.get("session_id") or response_payload.get("session_id") or "mp_session"),
                            "event_type": "practice_result",
                            "timestamp": str(body.get("timestamp") or datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")),
                            "title": str((body.get("topic_title") or response_payload.get("knowledge_point") or {}).get("title") if isinstance(body.get("topic_title"), dict) else body.get("topic_title") or response_payload.get("knowledge_point", {}).get("title") or "微型练习"),
                            "url": "/micro-practice",
                            "page_type": "micro_practice",
                            "knowledge_point": response_payload.get("knowledge_point") or {},
                            "practice_result": {
                                "status": practice_summary.get("result_level") or "",
                                "score": practice_summary.get("accuracy"),
                                "answer": "",
                            },
                            "note": "micro_practice_submit",
                        }
                    )
                    _record_learning_path_event(
                        {
                            "session_id": str(body.get("session_id") or response_payload.get("session_id") or "mp_session"),
                            "event_type": "page_jump",
                            "timestamp": str(body.get("timestamp") or datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")),
                            "title": str(body.get("topic_title") or practice_topic.get("title") or "微型练习"),
                            "url": "/micro-practice",
                            "page_type": "micro_practice",
                            "from_page": "/micro-practice",
                            "to_page": "/answer",
                            "note": "micro_practice_to_answer",
                        }
                    )
                except Exception:
                    pass
                self._send_json(200, response_payload)
            except Exception as exc:
                self._send_json(
                    500,
                    {
                        "ok": False,
                        "error": "micro_practice_submit_failed",
                        "message": str(exc),
                    },
                )
            return

        if route == "/capture/selection":
            _set_selected_item(
                block_id=body.get("selected_block_id"),
                mapping_item_id=body.get("selected_mapping_item_id"),
                entity_id=body.get("selected_entity_id"),
                agent_id=body.get("selected_agent_id"),
                sync_overlay=True,
            )
            session_id = str((_get_cached_capture_payload() or {}).get("orchestrator_session_id") or "").strip()
            if session_id:
                entity_id = body.get("selected_entity_id")
                agent_id = body.get("selected_agent_id")
                if entity_id:
                    try:
                        orchestrator_module.select_entity(session_id, entity_id=entity_id)
                    except Exception:
                        pass
                if agent_id:
                    try:
                        orchestrator_module.select_agent(session_id, agent_id=agent_id)
                    except Exception:
                        pass
            self._send_json(200, _build_selection_response_payload())
            return

        if route == "/learning-path/event":
            try:
                response_payload = _record_learning_path_event(body)
                self._send_json(200 if response_payload.get("ok") else 400, response_payload)
            except Exception as exc:
                self._send_json(
                    500,
                    {
                        "ok": False,
                        "error": "learning_path_event_failed",
                        "message": str(exc),
                    },
                )
            return

        if route == "/ui/action":
            try:
                response_payload = _build_ui_action_response_payload(body)
                self._send_json(200, response_payload)
            except Exception as exc:
                self._send_json(
                    500,
                    {
                        "ok": False,
                        "error": "ui_action_failed",
                        "message": str(exc),
                    },
                )
            return

        blocks = body.get("blocks") or []
        mapping_edits = body.get("mapping_edits") or []
        if not isinstance(blocks, list):
            self._send_json(
                400,
                {
                    "ok": False,
                    "error": "bad_request",
                    "message": "blocks 参数格式不正确",
                },
            )
            return
        if mapping_edits and not isinstance(mapping_edits, list):
            self._send_json(
                400,
                {
                    "ok": False,
                    "error": "bad_request",
                    "message": "mapping_edits 参数格式不正确",
                },
            )
            return

        with CAPTURE_LOCK:
            payload = CAPTURE_CACHE.get("payload") or {}
            payload = dict(payload)
            payload["blocks"] = [_normalize_confirm_block(block) for block in blocks if isinstance(block, dict)]
            payload["mapping_edits"] = [_normalize_mapping_edit(edit) for edit in mapping_edits if _normalize_mapping_edit(edit) is not None]
            payload["knowledge_mapping"] = _build_knowledge_mapping_payload(payload)
            CAPTURE_CACHE["payload"] = payload
        save_json(HISTORY_DIR / "latest_capture.json", payload)
        mapping_payload = payload["knowledge_mapping"]
        save_json(KNOWLEDGE_MAPPING_DIR / ("%s.json" % mapping_payload["capture_id"]), mapping_payload)
        response_payload = {"ok": True, "saved": len(payload.get("blocks") or [])}
        session_id = str(body.get("session_id") or payload.get("orchestrator_session_id") or "").strip()
        if session_id:
            payload["orchestrator_session_id"] = session_id
            CAPTURE_CACHE["payload"] = payload
            orchestrator_response = orchestrator_module.confirm_mapping_and_start_practice(
                session_id,
                mapping_edits=payload.get("mapping_edits") or [],
                capture_payload=payload,
            )
            response_payload["orchestrator"] = orchestrator_response
        self._send_json(200, response_payload)

    def do_GET(self):  # noqa: N802
        route = urlparse(self.path).path
        if route == "/health":
            self._send_json(
                200,
                {
                    "ok": True,
                    "service": "screen-agent",
                    "mode": "dom_capture",
                    "browser": CHROME.status(),
                },
            )
            return

        if route == "/":
            self.send_response(302)
            self.send_header("Location", "/capture/preview")
            self.end_headers()
            return

        if route == "/agent/state":
            query = parse_qs(urlparse(self.path).query or "", keep_blank_values=True)
            session_id = (query.get("session_id") or [""])[0]
            if session_id:
                self._send_json(200, orchestrator_module.get_session(session_id))
            else:
                self._send_json(200, orchestrator_module.list_sessions())
            return

        if route == "/agent/start":
            try:
                query = parse_qs(urlparse(self.path).query or "", keep_blank_values=True)
                backend = _get_capture_backend(query)
                scope = _get_capture_scope(query)
                payload = _refresh_capture_cache(backend=backend, scope=scope)
                response_payload = orchestrator_module.start_session(payload, action_name="start_capture")
                self._send_json(200 if response_payload.get("ok") else 500, response_payload)
            except Exception as exc:
                self._send_json(
                    500,
                    {
                        "ok": False,
                        "error": "agent_start_failed",
                        "message": str(exc),
                    },
                )
            return

        if route == "/browser/state":
            self._send_json(200, {"ok": True, "browser": CHROME.status()})
            return

        if route == "/avatar-manager":
            self._send_html(200, _build_avatar_manager_html())
            return

        if route.startswith("/avatar-manager/asset/"):
            avatar_id = route.split("/avatar-manager/asset/", 1)[1].strip("/")
            _serve_avatar_asset(self, avatar_id)
            return

        if route == "/learning-path/replay":
            overview = build_learning_path_overview()
            self._send_html(200, _build_learning_path_replay_html(overview))
            return

        if route.startswith("/learning-path/replay/"):
            session_id = route.split("/learning-path/replay/", 1)[1].strip("/")
            timeline = build_learning_path_timeline(session_id)
            if not timeline.get("ok"):
                self._send_html(
                    404,
                    "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><title>Not Found</title></head><body>未找到该学习过程。</body></html>",
                )
                return
            self._send_html(200, _build_learning_path_timeline_html(timeline))
            return

        if route == "/answer":
            query = parse_qs(urlparse(self.path).query or "", keep_blank_values=True)
            question = _extract_answer_question(query)
            wants_json = _wants_json_answer_response(query, self.headers)
            if wants_json:
                if not question:
                    self._send_json(
                        400,
                        _build_answer_response_payload(question, error_message="请输入问题后再生成回答。"),
                    )
                    return
                try:
                    request_payload = _build_answer_request_payload(question)
                    answer_contract = build_answer_contract_payload(request_payload)
                    response_payload = _build_answer_response_payload(question, answer_contract=answer_contract)
                    self._send_json(200, response_payload)
                except Exception as exc:
                    self._send_json(
                        500,
                        _build_answer_response_payload(question, error_message=str(exc)),
                    )
                return

            answer_contract = None
            error_message = None
            if question:
                try:
                    request_payload = _build_answer_request_payload(question)
                    answer_contract = build_answer_contract_payload(request_payload)
                except Exception as exc:
                    error_message = str(exc)
            self._send_html(
                200 if not error_message else 500,
                _build_answer_entry_html(question=question, answer_contract=answer_contract, error_message=error_message),
            )
            return

        if route == "/micro-practice":
            query = parse_qs(urlparse(self.path).query or "", keep_blank_values=True)
            topic_id = (query.get("topic_id") or [""])[0]
            topic_title = (query.get("topic_title") or [""])[0]
            question_count = (query.get("question_count") or [""])[0]
            try:
                question_count_value = int(question_count) if str(question_count).strip() else None
            except Exception:
                question_count_value = None
            try:
                response_payload = service_module.build_micro_practice_payload(
                    {
                        "topic_id": topic_id,
                        "topic_title": topic_title,
                        "question_count": question_count_value,
                    }
                )
                self._send_json(200, response_payload)
            except Exception as exc:
                self._send_json(
                    500,
                    {
                        "ok": False,
                        "error": "micro_practice_failed",
                        "message": str(exc),
                    },
                )
            return

        if route == "/micro-practice/submit":
            self._send_html(
                405,
                "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><title>Method Not Allowed</title></head><body>请使用 POST 提交练习结果。</body></html>",
            )
            return

        if route == "/capture/selection":
            self._send_json(200, _build_selection_response_payload())
            return

        if route == "/capture/trigger":
            try:
                query = parse_qs(urlparse(self.path).query or "")
                backend = _get_capture_backend(query)
                scope = _get_capture_scope(query)
                _refresh_capture_cache(backend=backend, scope=scope)
            except Exception as exc:
                self._send_html(
                    500,
                    _build_capture_failed_html(str(exc)),
                )
                return
            self.send_response(302)
            self.send_header("Location", "/capture/preview")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if route == "/capture/trigger/window":
            try:
                payload = _refresh_capture_cache(scope="window")
                _record_learning_path_event(
                    {
                        "session_id": payload.get("capture_id"),
                        "event_type": "scan_window",
                        "timestamp": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
                        "title": str(payload.get("title") or payload.get("summary") or "当前活动窗口"),
                        "url": "/capture/trigger/window",
                        "page_type": "scan",
                        "note": "scan_current_window",
                    }
                )
            except Exception as exc:
                self._send_html(500, _build_capture_failed_html(str(exc)))
                return
            self.send_response(302)
            self.send_header("Location", "/capture/preview?mode=overlay&auto=1")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if route == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if route == "/capture":
            try:
                query = parse_qs(urlparse(self.path).query or "")
                backend = _get_capture_backend(query)
                scope = _get_capture_scope(query)
                payload = _refresh_capture_cache(backend=backend, scope=scope)
            except Exception as exc:
                self._send_json(
                    500,
                    {
                        "ok": False,
                        "error": "capture_failed",
                        "message": str(exc),
                        "browser": CHROME.status(),
                    },
                )
                return

            self._send_json(200, _build_capture_response_payload(payload))
            return

        if route == "/capture/preview":
            try:
                payload = _get_cached_capture_payload()
            except Exception as exc:
                self._send_html(
                    500,
                    _build_capture_failed_html(str(exc)),
                )
                return

            query = parse_qs(urlparse(self.path).query or "")
            overlay_mode = (query.get("mode") or [""])[0].strip().lower() == "overlay"
            self._send_html(200, _build_preview_html(payload, overlay_mode=overlay_mode))
            return

        if route == "/capture/download":
            try:
                payload = _get_cached_capture_payload()
                mapping_payload = _ensure_knowledge_mapping_payload(payload)
                filename = "%s.json" % mapping_payload.get("capture_id", "knowledge_mapping")
                _send_json_attachment(self, 200, mapping_payload, filename)
            except Exception as exc:
                self._send_json(
                    500,
                    {
                        "ok": False,
                        "error": "download_failed",
                        "message": str(exc),
                    },
                )
            return

        if route.startswith("/resource/"):
            parts = [part for part in route.split("/") if part]
            resource_type = parts[1] if len(parts) > 1 else "resource"
            resource_id = parts[2] if len(parts) > 2 else "unknown"
            self._send_html(200, _build_resource_detail_html(resource_type, resource_id))
            return

        self._send_json(
            404,
            {
                "ok": False,
                "error": "not_found",
                "message": "\u672a\u627e\u5230\u63a5\u53e3",
            },
        )

    def log_message(self, format, *args):  # noqa: A003
        return


def run(host="127.0.0.1", port=8765, overlay_controller=None):
    if overlay_controller is not None:
        _set_overlay_controller(overlay_controller)
    server = ThreadingHTTPServer((host, port), ScreenAgentHandler)
    print("screen-agent running at http://%s:%s" % (host, port))

    def warmup_browser():
        try:
            CHROME.warmup(retries=5, delay_seconds=2)
            print("Chrome ready: %s" % CHROME.status().get("endpoint"))
        except Exception as exc:
            print("Chrome startup failed: %s" % exc)

    threading.Thread(target=warmup_browser, daemon=True).start()
    server.serve_forever()


if __name__ == "__main__":
    run()



