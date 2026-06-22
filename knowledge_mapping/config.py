from pathlib import Path


SUPPORTED_EXTENSIONS = {".doc", ".docx", ".pdf", ".ppt", ".pptx"}
OUTPUT_ROOT_NAME = "_converted"
COURSE_FALLBACK_NAME = "未识别课程"
RESOURCE_INDEX_NAME = "index.json"
JSON_DIR_NAME = "json"
MARKDOWN_DIR_NAME = "markdown"
RESOURCES_DIR_NAME = "resources"
ASSETS_DIR_NAME = "assets"


def default_output_root(input_root: Path) -> Path:
    return Path(input_root) / OUTPUT_ROOT_NAME
