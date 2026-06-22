from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


def _deep_to_dict(value: Any) -> Any:
    if hasattr(value, "to_dict") and callable(getattr(value, "to_dict")):
        return value.to_dict()
    if isinstance(value, list):
        return [_deep_to_dict(item) for item in value]
    if isinstance(value, tuple):
        return [_deep_to_dict(item) for item in value]
    if isinstance(value, dict):
        return {key: _deep_to_dict(item) for key, item in value.items()}
    return value


@dataclass
class AssetRecord:
    asset_id: str
    asset_type: str
    file_name: str
    relative_path: str = ""
    mime_type: str = ""
    page_index: Optional[int] = None
    slide_index: Optional[int] = None
    block_id: Optional[str] = None
    caption: Optional[str] = None
    source_ref: Dict[str, Any] = field(default_factory=dict)
    binary: Optional[bytes] = field(default=None, repr=False, compare=False)

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data.pop("binary", None)
        return _deep_to_dict(data)


@dataclass
class BlockRecord:
    block_id: str
    order: int
    block_type: str
    heading_level: int = 0
    title: str = ""
    text: str = ""
    page_index: Optional[int] = None
    slide_index: Optional[int] = None
    parent_block_id: Optional[str] = None
    assets: List[Dict[str, Any]] = field(default_factory=list)
    source_ref: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return _deep_to_dict(asdict(self))


@dataclass
class KnowledgeNode:
    node_id: str
    title: str
    aliases: List[str] = field(default_factory=list)
    source_block_ids: List[str] = field(default_factory=list)
    summary: str = ""
    tags: List[str] = field(default_factory=list)
    related_assets: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return _deep_to_dict(asdict(self))


@dataclass
class DocumentRecord:
    doc_id: str
    source_file: str
    source_type: str
    source_ext: str
    title: str
    course_name: str
    relative_path: str
    extracted_at: str
    content_hash: str
    extract_method: str
    blocks: List[BlockRecord] = field(default_factory=list)
    knowledge_nodes: List[KnowledgeNode] = field(default_factory=list)
    markdown_path: str = ""
    json_path: str = ""
    resource_index_path: str = ""
    assets: List[AssetRecord] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["blocks"] = [block.to_dict() for block in self.blocks]
        data["knowledge_nodes"] = [node.to_dict() for node in self.knowledge_nodes]
        data["assets"] = [asset.to_dict() for asset in self.assets]
        return _deep_to_dict(data)
