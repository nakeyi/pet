from dataclasses import dataclass, field, asdict
from typing import Any, Dict


@dataclass
class Block:
    id: Any
    type: Any
    text: Any
    bbox: Any
    confidence: Any


@dataclass
class CaptureResult:
    source_type: Any
    url: Any
    title: Any
    timestamp: Any
    window_type: Any
    viewport: Any
    screen_text: Any
    summary: Any
    page_type: Any
    capture_mode: Any
    ocr_error: Any = None
    dom_html: Any = None
    dom_blocks: Any = field(default_factory=list)
    iframe_refs: Any = field(default_factory=list)
    ocr_blocks: Any = field(default_factory=list)
    blocks: Any = field(default_factory=list)
    iframe_count: Any = 0
    source_app: Any = "chrome"
    screenshot_base64: Any = None
    frame_tree: Any = None
    learning_entities: Any = field(default_factory=list)
    assistant_panel: Any = None

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data.pop("dom_blocks", None)
        data["iframe_refs"] = list(self.iframe_refs or [])
        data["ocr_blocks"] = [asdict(block) for block in self.ocr_blocks]
        data["blocks"] = [asdict(block) for block in self.blocks]
        return data


@dataclass
class LearningEntity:
    entity_id: Any
    block_id: Any
    kind: Any
    text: Any
    normalized_text: Any
    topic_id: Any = None
    topic_title: Any = None
    match_status: Any = "unmatched"
    confidence: Any = 0.0
    resource_targets: Any = field(default_factory=list)
    agent_targets: Any = field(default_factory=list)
    source_type: Any = None
    mapping_item_id: Any = None
    bbox: Any = None
    source_excerpt: Any = None
    metadata: Any = field(default_factory=dict)


@dataclass
class AssistantPanel:
    entry_mode: Any
    selected_entity: Any
    visible_agents: Any = field(default_factory=list)
    default_agent: Any = None
    learning_entities: Any = field(default_factory=list)
    recommended_sequence: Any = field(default_factory=list)
    agent_payloads: Any = field(default_factory=dict)
