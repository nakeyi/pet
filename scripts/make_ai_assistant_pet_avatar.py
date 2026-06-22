from pathlib import Path

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
SPRITES_DIR = ROOT / "01-项目计划" / "_history" / "avatar" / "sprites"
SOURCE = SPRITES_DIR / "ai_assistant_d6_260621_10419.png"
OUTPUT = SPRITES_DIR / "ai_assistant_d6_260621_10419_avatar.png"
STATE_PATH = ROOT / "01-项目计划" / "_history" / "avatar" / "avatar_state.json"


def _make_pet_avatar() -> Path:
    image = Image.open(SOURCE).convert("RGBA")
    image.save(OUTPUT)
    return OUTPUT


def _update_state(sprite_path: Path) -> None:
    import json

    data = json.loads(STATE_PATH.read_text(encoding="utf-8-sig"))
    active_id = str(data.get("active_avatar_id") or "").strip()
    for item in data.get("avatars") or []:
        if isinstance(item, dict) and str(item.get("avatar_id") or "").strip() == active_id:
            item["role_name"] = "AI助手"
            item["sprite_path"] = str(sprite_path)
            item["updated_at"] = "2026-06-21T14:00:00+08:00"
            break
    STATE_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    sprite = _make_pet_avatar()
    _update_state(sprite)
    print(sprite)
