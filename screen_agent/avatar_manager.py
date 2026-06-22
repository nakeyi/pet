from __future__ import annotations

import base64
import hashlib
import json
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from PIL import Image, ImageColor, ImageDraw, ImageOps

from .storage import save_json


ROOT_DIR = Path(__file__).resolve().parent.parent
AVATAR_HISTORY_DIR = ROOT_DIR / "01-项目计划" / "_history" / "avatar"
AVATAR_STATE_PATH = AVATAR_HISTORY_DIR / "avatar_state.json"
AVATAR_SPRITE_DIR = AVATAR_HISTORY_DIR / "sprites"
AVATAR_REFERENCE_DIR = AVATAR_HISTORY_DIR / "references"
AVATAR_PROMPT_DIR = AVATAR_HISTORY_DIR / "prompts"

DEFAULT_AVATAR_PROMPT_TEMPLATE = """你是将动画、游戏、漫画角色转化为MapleStory坑家头像精灵的专业像素艺术总监。

[输入]
角色名称为{role_name}
图像附件：{reference_hint}

[任务]
1. 分析角色的代表性外形特征。
* 发型
* 头发颜色
* 眼睛颜色
* 代表性服装
* 代表性配饰
* 代表性武器
* 代表性象征元素
* 代表性颜色
2. 在保留上述特征的同时，将其重新诠释为MapleStory玩家角色头像结构。
3. 结果必须看起来像真正的MapleStory玩家角色精灵，而不是一般的像素艺术。

[MAPLE PLAYER FRAME SPEC]
韩国MMORPG玩家头像结构
应用实际MapleStory玩家角色比例
* 头部＋头发：整体高度的60~65%
* 躯干：15~18%
* 腿部：20~25%
* 2.0~2.3头身
视角
* 35~45度四分之一视角
* 两只眼睛都必须可见
* 几乎平面的2D精灵
脸部
* 眼睛位于脸部下端
* 眼睛间距宽
* 横向宽阔的扁平眼睛

[输出要求]
* 透明背景
* 单张静态头像精灵
* 保留角色辨识度
* 像真正的MapleStory玩家角色，而不是通用像素画
"""

STATE_LOCK = threading.Lock()


@dataclass
class AvatarPalette:
    skin: str
    hair: str
    outfit: str
    accent: str
    line: str
    eye: str
    shadow: str


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _ensure_dirs() -> None:
    AVATAR_HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    AVATAR_SPRITE_DIR.mkdir(parents=True, exist_ok=True)
    AVATAR_REFERENCE_DIR.mkdir(parents=True, exist_ok=True)
    AVATAR_PROMPT_DIR.mkdir(parents=True, exist_ok=True)


def _load_json(path: Path, default: Dict[str, Any]) -> Dict[str, Any]:
    if not path.exists():
        return dict(default)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return dict(default)
    if not isinstance(data, dict):
        return dict(default)
    return data


def _write_json(path: Path, payload: Dict[str, Any]) -> None:
    save_json(path, payload)


def _to_hex(color: Tuple[int, int, int]) -> str:
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(value))) for value in color[:3])


def _hex_to_rgb(color: str) -> Tuple[int, int, int]:
    try:
        rgb = ImageColor.getrgb(str(color or "#000000"))
        return int(rgb[0]), int(rgb[1]), int(rgb[2])
    except Exception:
        return 0, 0, 0


def _hex_to_rgba(color: str, alpha: int = 255) -> Tuple[int, int, int, int]:
    red, green, blue = _hex_to_rgb(color)
    return red, green, blue, max(0, min(255, int(alpha)))


def _normalize_text(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).lower()


def _is_skin_like(color: Tuple[int, int, int]) -> bool:
    red, green, blue = color
    return red > 90 and green > 55 and blue > 40 and red > green > blue - 5


def _luminance(color: Tuple[int, int, int]) -> float:
    red, green, blue = [value / 255.0 for value in color[:3]]
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _saturation(color: Tuple[int, int, int]) -> float:
    red, green, blue = [value / 255.0 for value in color[:3]]
    maximum = max(red, green, blue)
    minimum = min(red, green, blue)
    if maximum == 0:
        return 0.0
    return (maximum - minimum) / maximum


def _palette_from_image(image: Image.Image) -> List[Tuple[int, Tuple[int, int, int]]]:
    sample = ImageOps.exif_transpose(image).convert("RGB")
    sample = ImageOps.contain(sample, (32, 32))
    colors = sample.getcolors(maxcolors=32 * 32) or []
    colors = [(int(count), tuple(int(value) for value in color[:3])) for count, color in colors if isinstance(color, tuple)]
    colors.sort(key=lambda item: item[0], reverse=True)
    return colors


def _pick_palette(palette: List[Tuple[int, Tuple[int, int, int]]]) -> AvatarPalette:
    default = AvatarPalette(
        skin="#f0c7a1",
        hair="#5b3b2e",
        outfit="#4f6fbf",
        accent="#f4c95d",
        line="#2c1c16",
        eye="#2a4a8b",
        shadow="#000000",
    )
    if not palette:
        return default

    colors = [color for _count, color in palette]
    dark_candidates = sorted(colors, key=lambda color: (_luminance(color), -_saturation(color)))
    light_candidates = sorted(colors, key=lambda color: (_luminance(color), _saturation(color)), reverse=True)
    saturated_candidates = sorted(colors, key=lambda color: _saturation(color), reverse=True)
    skin_candidates = [color for color in colors if _is_skin_like(color)]

    skin = skin_candidates[0] if skin_candidates else light_candidates[0]
    hair = next((color for color in dark_candidates if _luminance(color) < 0.45), dark_candidates[0])
    outfit = next((color for color in saturated_candidates if color != hair), saturated_candidates[0])
    accent = next((color for color in saturated_candidates if color not in {hair, outfit}), outfit)
    line = next((color for color in dark_candidates if color != hair), hair)
    eye = next((color for color in saturated_candidates if _luminance(color) < 0.65), outfit)
    shadow = (0, 0, 0)

    return AvatarPalette(
        skin=_to_hex(skin),
        hair=_to_hex(hair),
        outfit=_to_hex(outfit),
        accent=_to_hex(accent),
        line=_to_hex(line),
        eye=_to_hex(eye),
        shadow=_to_hex(shadow),
    )


def _name_color(color: str) -> str:
    red, green, blue = _hex_to_rgb(color)
    if red > 220 and green > 205 and blue > 180:
        return "浅肤色"
    if red < 70 and green < 70 and blue < 70:
        return "黑色"
    if red > 170 and green > 120 and blue < 90:
        return "棕色"
    if red > 200 and green > 180 and blue < 120:
        return "金色"
    if blue > 160 and red < 120 and green > 120:
        return "蓝色"
    if red > 170 and blue > 150:
        return "粉色"
    if green > 130 and red < 130:
        return "绿色"
    if red > 150 and green < 100 and blue < 100:
        return "红色"
    if abs(red - green) < 20 and abs(green - blue) < 20:
        if red > 170:
            return "浅灰色"
        return "灰色"
    return "综合色"


def _keyword_choice(text: str, choices: Dict[str, str], default: str) -> str:
    normalized = _normalize_text(text)
    for keyword, value in choices.items():
        if keyword and keyword in normalized:
            return value
    return default


def _detect_feature_brief(role_name: str, prompt_template: str, palette: AvatarPalette) -> Dict[str, Any]:
    source_text = f"{role_name}\n{prompt_template}"
    hair_style = _keyword_choice(
        source_text,
        {
            "长发": "长发",
            "短发": "短发",
            "双马尾": "双马尾",
            "卷发": "卷发",
            "刘海": "刘海明显的发型",
            "马尾": "马尾",
            "披发": "披发",
        },
        "MapleStory风格短发",
    )
    hair_color = _keyword_choice(
        source_text,
        {
            "黑发": "黑色",
            "白发": "白色",
            "金发": "金色",
            "棕发": "棕色",
            "红发": "红色",
            "蓝发": "蓝色",
            "粉发": "粉色",
            "绿发": "绿色",
            "紫发": "紫色",
        },
        _name_color(palette.hair),
    )
    eye_color = _keyword_choice(
        source_text,
        {
            "蓝瞳": "蓝色",
            "绿瞳": "绿色",
            "红瞳": "红色",
            "金瞳": "金色",
            "紫瞳": "紫色",
            "黑瞳": "黑色",
        },
        _name_color(palette.eye),
    )
    outfit = _keyword_choice(
        source_text,
        {
            "校服": "简洁学院风服装",
            "战甲": "轻型战斗服",
            "长袍": "法师长袍",
            "礼服": "正式礼服",
            "运动服": "轻便运动服",
            "盔甲": "小型盔甲",
        },
        "MapleStory冒险者服装",
    )
    accessory = _keyword_choice(
        source_text,
        {
            "眼镜": "眼镜",
            "耳机": "耳机",
            "发夹": "发夹",
            "围巾": "围巾",
            "帽子": "帽子",
            "披风": "短披风",
            "项链": "项链",
        },
        "角色象征徽记",
    )
    weapon = _keyword_choice(
        source_text,
        {
            "法杖": "法杖",
            "魔杖": "魔杖",
            "长剑": "长剑",
            "短剑": "短剑",
            "双刀": "双刀",
            "弓": "弓",
            "枪": "长枪",
            "炮": "火炮",
            "锤": "战锤",
            "镰刀": "镰刀",
        },
        "无显式武器",
    )
    symbol = _keyword_choice(
        source_text,
        {
            "猪": "猪鼻与小耳朵",
            "猫": "猫耳与尾巴",
            "龙": "龙角与鳞片纹样",
            "虎": "虎纹徽记",
            "兔": "兔耳或毛绒装饰",
            "星": "星形徽记",
            "月": "月牙徽记",
        },
        "角色识别徽记",
    )
    representative_colors = [palette.skin, palette.hair, palette.outfit, palette.accent, palette.eye]
    return {
        "role_name": role_name,
        "hair_style": hair_style,
        "hair_color": hair_color,
        "eye_color": eye_color,
        "outfit": outfit,
        "accessory": accessory,
        "weapon": weapon,
        "symbol": symbol,
        "representative_colors": representative_colors,
        "palette": {
            "skin": palette.skin,
            "hair": palette.hair,
            "outfit": palette.outfit,
            "accent": palette.accent,
            "line": palette.line,
            "eye": palette.eye,
            "shadow": palette.shadow,
        },
    }


def _build_prompt_text(role_name: str, brief: Dict[str, Any], prompt_template: str, reference_hint: str) -> str:
    return (
        str(prompt_template or DEFAULT_AVATAR_PROMPT_TEMPLATE)
        .replace("{role_name}", str(role_name or "未命名角色"))
        .replace("{reference_hint}", reference_hint)
        + "\n\n[分析结果]\n"
        + "\n".join(
            [
                f"发型：{brief.get('hair_style')}",
                f"头发颜色：{brief.get('hair_color')}",
                f"眼睛颜色：{brief.get('eye_color')}",
                f"代表性服装：{brief.get('outfit')}",
                f"代表性配饰：{brief.get('accessory')}",
                f"代表性武器：{brief.get('weapon')}",
                f"代表性象征元素：{brief.get('symbol')}",
                f"代表性颜色：{', '.join(str(item) for item in brief.get('representative_colors') or [])}",
            ]
        )
        + "\n\n[生成约束]\n"
        + "头部与头发占整体高度60~65%，躯干15~18%，腿部20~25%，35~45度四分之一视角，两只眼睛都可见，整体必须像真正的MapleStory玩家角色精灵。"
    )


def _save_reference_asset(avatar_id: str, image: Optional[Image.Image], source_path: Optional[str] = None) -> Optional[str]:
    if image is None:
        return None
    target_path = AVATAR_REFERENCE_DIR / f"{avatar_id}.png"
    try:
        image.convert("RGBA").save(target_path, format="PNG")
        return str(target_path)
    except Exception:
        return None


def _image_summary(image: Image.Image) -> Dict[str, Any]:
    width, height = image.size
    palette = _palette_from_image(image)
    return {
        "width": int(width),
        "height": int(height),
        "aspect_ratio": round(float(width) / float(height), 4) if height else 0.0,
        "palette": [
            {
                "count": int(count),
                "hex": _to_hex(color),
                "name": _name_color(_to_hex(color)),
            }
            for count, color in palette[:8]
        ],
    }


def _draw_maplestory_avatar(master: Image.Image, brief: Dict[str, Any]) -> None:
    draw = ImageDraw.Draw(master)
    palette = brief.get("palette") or {}
    skin = str(palette.get("skin") or "#f0c7a1")
    hair = str(palette.get("hair") or "#5b3b2e")
    outfit = str(palette.get("outfit") or "#4f6fbf")
    accent = str(palette.get("accent") or "#f4c95d")
    line = str(palette.get("line") or "#2c1c16")
    eye = str(palette.get("eye") or "#2a4a8b")
    shadow = str(palette.get("shadow") or "#000000")
    skin_rgba = _hex_to_rgba(skin)
    hair_rgba = _hex_to_rgba(hair)
    outfit_rgba = _hex_to_rgba(outfit)
    accent_rgba = _hex_to_rgba(accent)
    line_rgba = _hex_to_rgba(line)
    eye_rgba = _hex_to_rgba(eye)
    shadow_rgba = _hex_to_rgba(shadow, 70)
    white_rgba = (255, 255, 255, 255)

    # soft shadow
    draw.ellipse((16, 52, 48, 60), fill=shadow_rgba)

    # legs and shoes
    draw.rounded_rectangle((23, 41, 30, 56), radius=2, fill=outfit_rgba, outline=line_rgba, width=2)
    draw.rounded_rectangle((31, 42, 39, 56), radius=2, fill=outfit_rgba, outline=line_rgba, width=2)
    draw.rounded_rectangle((21, 53, 30, 60), radius=2, fill=accent_rgba, outline=line_rgba, width=2)
    draw.rounded_rectangle((32, 53, 41, 60), radius=2, fill=accent_rgba, outline=line_rgba, width=2)

    # torso
    draw.rounded_rectangle((21, 28, 41, 43), radius=4, fill=outfit_rgba, outline=line_rgba, width=2)
    draw.line((21, 32, 13, 37), fill=line_rgba, width=2)
    draw.line((41, 32, 48, 39), fill=line_rgba, width=2)
    draw.line((13, 37, 15, 41), fill=outfit_rgba, width=3)
    draw.line((48, 39, 49, 43), fill=outfit_rgba, width=3)

    # head
    draw.ellipse((14, 6, 43, 34), fill=skin_rgba, outline=line_rgba, width=2)

    # hair and bangs
    draw.ellipse((12, 3, 45, 34), fill=hair_rgba, outline=line_rgba, width=2)
    draw.rectangle((16, 4, 41, 16), fill=hair_rgba)
    draw.pieslice((10, 2, 46, 34), 180, 360, fill=hair_rgba, outline=line_rgba)
    draw.rounded_rectangle((10, 14, 18, 28), radius=2, fill=hair_rgba, outline=line_rgba, width=2)
    draw.rounded_rectangle((39, 15, 48, 29), radius=2, fill=hair_rgba, outline=line_rgba, width=2)

    symbol = _normalize_text(brief.get("symbol"))
    if "猪" in symbol:
        draw.ellipse((19, 12, 25, 18), fill=(247, 181, 185, 255), outline=line_rgba, width=1)
        draw.ellipse((29, 12, 35, 18), fill=(247, 181, 185, 255), outline=line_rgba, width=1)
        draw.ellipse((22, 17, 31, 22), fill=(245, 155, 160, 255), outline=line_rgba, width=1)
    elif "猫" in symbol:
        draw.polygon([(18, 12), (22, 6), (25, 13)], fill=hair_rgba, outline=line_rgba)
        draw.polygon([(30, 13), (33, 6), (37, 12)], fill=hair_rgba, outline=line_rgba)
    elif "龙" in symbol:
        draw.polygon([(20, 8), (23, 3), (26, 9)], fill=accent_rgba, outline=line_rgba)
        draw.polygon([(28, 9), (31, 3), (34, 8)], fill=accent_rgba, outline=line_rgba)
    else:
        draw.ellipse((21, 10, 24, 13), fill=accent_rgba)
        draw.ellipse((31, 10, 34, 13), fill=accent_rgba)

    # face
    draw.rounded_rectangle((20, 18, 37, 26), radius=2, fill=skin_rgba)
    draw.rounded_rectangle((21, 21, 25, 24), radius=1, fill=white_rgba, outline=line_rgba, width=1)
    draw.rounded_rectangle((28, 22, 33, 25), radius=1, fill=white_rgba, outline=line_rgba, width=1)
    draw.ellipse((23, 22, 25, 24), fill=eye_rgba)
    draw.ellipse((30, 23, 32, 25), fill=eye_rgba)
    draw.rectangle((24, 23, 24, 23), fill=white_rgba)
    draw.rectangle((31, 24, 31, 24), fill=white_rgba)
    draw.line((25, 28, 29, 28), fill=line_rgba, width=1)
    draw.line((26, 27, 27, 27), fill=line_rgba, width=1)

    # accessory / weapon accents
    accessory = _normalize_text(brief.get("accessory"))
    if "眼镜" in accessory:
        draw.rounded_rectangle((18, 20, 23, 24), radius=1, outline=line_rgba, width=1)
        draw.rounded_rectangle((28, 20, 33, 24), radius=1, outline=line_rgba, width=1)
        draw.line((23, 22, 28, 22), fill=line_rgba, width=1)
    elif "围巾" in accessory:
        draw.rounded_rectangle((19, 32, 38, 37), radius=2, fill=accent_rgba, outline=line_rgba, width=2)

    weapon = _normalize_text(brief.get("weapon"))
    if "剑" in weapon or "刀" in weapon:
        draw.line((44, 28, 52, 20), fill=line_rgba, width=2)
        draw.line((49, 16, 54, 21), fill=accent_rgba, width=2)
        draw.line((43, 30, 45, 32), fill=accent_rgba, width=2)
    elif "法杖" in weapon or "魔杖" in weapon:
        draw.line((45, 18, 53, 8), fill=line_rgba, width=2)
        draw.ellipse((50, 4, 55, 9), fill=accent_rgba, outline=line_rgba, width=1)
    elif "弓" in weapon:
        draw.arc((43, 12, 56, 30), 60, 300, fill=line_rgba, width=2)
        draw.line((47, 16, 53, 26), fill=accent_rgba, width=1)
    elif "枪" in weapon or "炮" in weapon:
        draw.line((43, 22, 55, 22), fill=line_rgba, width=3)
        draw.line((50, 18, 55, 22), fill=accent_rgba, width=2)


def _render_avatar_sprite(avatar_id: str, brief: Dict[str, Any]) -> str:
    master_size = 64
    target_size = 128
    master = Image.new("RGBA", (master_size, master_size), (0, 0, 0, 0))
    _draw_maplestory_avatar(master, brief)
    sprite = master.resize((target_size, target_size), getattr(getattr(Image, "Resampling", Image), "NEAREST", Image.NEAREST))
    target_path = AVATAR_SPRITE_DIR / f"{avatar_id}.png"
    sprite.save(target_path, format="PNG")
    return str(target_path)


def _build_avatar_id(role_name: str, prompt_text: str, image_bytes: bytes) -> str:
    seed = "|".join(
        [
            str(role_name or ""),
            str(prompt_text or ""),
            hashlib.sha1(image_bytes or b"").hexdigest(),
        ]
    )
    return "av_%s" % hashlib.sha1(seed.encode("utf-8")).hexdigest()[:12]


def _read_image_bytes(image_path: Optional[str] = None, image_base64: Optional[str] = None) -> Tuple[Optional[bytes], Optional[Image.Image]]:
    if image_base64:
        raw = str(image_base64 or "").strip()
        if raw.startswith("data:") and "," in raw:
            raw = raw.split(",", 1)[1]
        try:
            image_bytes = base64.b64decode(raw)
        except Exception:
            image_bytes = b""
        if image_bytes:
            try:
                from io import BytesIO

                image = ImageOps.exif_transpose(Image.open(BytesIO(image_bytes)))
                return image_bytes, image.convert("RGBA")
            except Exception:
                return image_bytes, None
    if image_path:
        candidate = Path(image_path)
        if candidate.exists():
            try:
                image_bytes = candidate.read_bytes()
                image = ImageOps.exif_transpose(Image.open(candidate))
                return image_bytes, image.convert("RGBA")
            except Exception:
                return None, None
    return None, None


def _normalize_avatar_item(item: Dict[str, Any]) -> Dict[str, Any]:
    normalized = dict(item or {})
    normalized["avatar_id"] = str(normalized.get("avatar_id") or "").strip()
    normalized["role_name"] = str(normalized.get("role_name") or "").strip()
    normalized["prompt_template"] = str(normalized.get("prompt_template") or DEFAULT_AVATAR_PROMPT_TEMPLATE).strip()
    normalized["prompt_text"] = str(normalized.get("prompt_text") or "").strip()
    normalized["reference_path"] = str(normalized.get("reference_path") or "").strip() or None
    normalized["sprite_path"] = str(normalized.get("sprite_path") or "").strip() or None
    normalized["created_at"] = str(normalized.get("created_at") or "").strip()
    normalized["updated_at"] = str(normalized.get("updated_at") or "").strip()
    normalized["active"] = bool(normalized.get("active"))
    if not isinstance(normalized.get("analysis"), dict):
        normalized["analysis"] = {}
    avatar_id = normalized["avatar_id"]
    if avatar_id:
        sprite_fallback = AVATAR_SPRITE_DIR / f"{avatar_id}.png"
        if not normalized["sprite_path"] or not Path(normalized["sprite_path"]).exists():
            normalized["sprite_path"] = str(sprite_fallback) if sprite_fallback.exists() else normalized["sprite_path"]
        reference_fallback = AVATAR_REFERENCE_DIR / f"{avatar_id}.png"
        if not normalized["reference_path"] or not Path(str(normalized["reference_path"])).exists():
            normalized["reference_path"] = str(reference_fallback) if reference_fallback.exists() else normalized["reference_path"]
    return normalized


def _load_state() -> Dict[str, Any]:
    _ensure_dirs()
    default_state = {"version": "1.0", "active_avatar_id": None, "avatars": []}
    state = _load_json(AVATAR_STATE_PATH, default_state)
    avatars = state.get("avatars")
    if not isinstance(avatars, list):
        avatars = []
    state["avatars"] = [_normalize_avatar_item(item) for item in avatars if isinstance(item, dict)]
    active_avatar_id = str(state.get("active_avatar_id") or "").strip() or None
    state["active_avatar_id"] = active_avatar_id
    return state


def _save_state(state: Dict[str, Any]) -> None:
    _ensure_dirs()
    safe_state = {
        "version": "1.0",
        "active_avatar_id": state.get("active_avatar_id"),
        "avatars": [dict(item) for item in state.get("avatars") or [] if isinstance(item, dict)],
    }
    _write_json(AVATAR_STATE_PATH, safe_state)


def _upsert_avatar(state: Dict[str, Any], avatar_profile: Dict[str, Any]) -> Dict[str, Any]:
    avatars = [dict(item) for item in state.get("avatars") or [] if isinstance(item, dict)]
    avatar_id = str(avatar_profile.get("avatar_id") or "").strip()
    merged = False
    for index, item in enumerate(avatars):
        if str(item.get("avatar_id") or "").strip() == avatar_id:
            avatars[index] = dict(avatar_profile)
            merged = True
            break
    if not merged:
        avatars.append(dict(avatar_profile))
    avatars.sort(key=lambda item: str(item.get("updated_at") or item.get("created_at") or ""), reverse=True)
    state["avatars"] = avatars
    return state


def list_avatar_profiles() -> List[Dict[str, Any]]:
    with STATE_LOCK:
        state = _load_state()
    active_avatar_id = str(state.get("active_avatar_id") or "").strip() or None
    avatars = []
    for item in state.get("avatars") or []:
        if not isinstance(item, dict):
            continue
        avatar = _normalize_avatar_item(item)
        avatar["is_active"] = bool(active_avatar_id and avatar.get("avatar_id") == active_avatar_id)
        avatars.append(avatar)
    avatars.sort(key=lambda item: str(item.get("updated_at") or item.get("created_at") or ""), reverse=True)
    return avatars


def get_avatar_profile(avatar_id: str) -> Optional[Dict[str, Any]]:
    normalized_avatar_id = str(avatar_id or "").strip()
    if not normalized_avatar_id:
        return None
    with STATE_LOCK:
        state = _load_state()
    for item in state.get("avatars") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("avatar_id") or "").strip() == normalized_avatar_id:
            profile = _normalize_avatar_item(item)
            profile["is_active"] = bool(state.get("active_avatar_id") == normalized_avatar_id)
            return profile
    return None


def get_active_avatar_profile() -> Optional[Dict[str, Any]]:
    with STATE_LOCK:
        state = _load_state()
    active_avatar_id = str(state.get("active_avatar_id") or "").strip()
    if not active_avatar_id and state.get("avatars"):
        first_avatar = next((item for item in state.get("avatars") or [] if isinstance(item, dict)), None)
        if isinstance(first_avatar, dict):
            active_avatar_id = str(first_avatar.get("avatar_id") or "").strip()
    return get_avatar_profile(active_avatar_id) if active_avatar_id else None


def set_active_avatar(avatar_id: str) -> Dict[str, Any]:
    normalized_avatar_id = str(avatar_id or "").strip()
    if not normalized_avatar_id:
        return {"ok": False, "error": "bad_request", "message": "缺少 avatar_id"}
    with STATE_LOCK:
        state = _load_state()
        found = False
        for item in state.get("avatars") or []:
            if not isinstance(item, dict):
                continue
            item["active"] = str(item.get("avatar_id") or "").strip() == normalized_avatar_id
            if item["active"]:
                found = True
        if not found:
            return {"ok": False, "error": "not_found", "message": "未找到该桌宠形象"}
        state["active_avatar_id"] = normalized_avatar_id
        _save_state(state)
    return {"ok": True, "active_avatar_id": normalized_avatar_id, "state": build_avatar_state_payload()}


def get_avatar_image_path(avatar_id: str) -> Optional[Path]:
    profile = get_avatar_profile(avatar_id)
    if not profile:
        return None
    sprite_path = profile.get("sprite_path")
    if sprite_path:
        path = Path(str(sprite_path))
        if path.exists():
            return path
    normalized_avatar_id = str(avatar_id or "").strip()
    if normalized_avatar_id:
        fallback = AVATAR_SPRITE_DIR / f"{normalized_avatar_id}.png"
        if fallback.exists():
            return fallback
    return None


def build_avatar_state_payload() -> Dict[str, Any]:
    with STATE_LOCK:
        state = _load_state()
    active_profile = None
    active_avatar_id = str(state.get("active_avatar_id") or "").strip()
    if active_avatar_id:
        active_profile = get_avatar_profile(active_avatar_id)
    avatars = list_avatar_profiles()
    return {
        "ok": True,
        "version": "1.0",
        "active_avatar_id": active_avatar_id or None,
        "active_avatar": active_profile,
        "avatars": avatars,
        "default_prompt_template": DEFAULT_AVATAR_PROMPT_TEMPLATE,
    }


def generate_avatar_profile(
    role_name: str,
    *,
    image_path: Optional[str] = None,
    image_base64: Optional[str] = None,
    prompt_template: Optional[str] = None,
    auto_apply: bool = True,
) -> Dict[str, Any]:
    _ensure_dirs()
    normalized_role_name = str(role_name or "未命名角色").strip() or "未命名角色"
    normalized_prompt_template = str(prompt_template or DEFAULT_AVATAR_PROMPT_TEMPLATE).strip() or DEFAULT_AVATAR_PROMPT_TEMPLATE
    image_bytes, image = _read_image_bytes(image_path=image_path, image_base64=image_base64)
    if image is None:
        image_bytes = image_bytes or b""
    else:
        image_bytes = image_bytes or b""
    avatar_id = _build_avatar_id(normalized_role_name, normalized_prompt_template, image_bytes)
    reference_hint = "已提供参考图" if image is not None else "未提供参考图"
    brief = _detect_feature_brief(normalized_role_name, normalized_prompt_template, _pick_palette(_palette_from_image(image) if image else []))
    prompt_text = _build_prompt_text(normalized_role_name, brief, normalized_prompt_template, reference_hint)
    sprite_path = _render_avatar_sprite(avatar_id, brief)
    reference_path = _save_reference_asset(avatar_id, image, source_path=image_path)
    if image is not None:
        try:
            prompt_record = AVATAR_PROMPT_DIR / f"{avatar_id}.json"
            _write_json(
                prompt_record,
                {
                    "avatar_id": avatar_id,
                    "role_name": normalized_role_name,
                    "prompt_template": normalized_prompt_template,
                    "prompt_text": prompt_text,
                    "reference_hint": reference_hint,
                    "brief": brief,
                    "source_image_path": str(image_path or ""),
                    "reference_path": reference_path,
                    "created_at": _now_iso(),
                },
            )
        except Exception:
            pass
    profile = {
        "avatar_id": avatar_id,
        "role_name": normalized_role_name,
        "prompt_template": normalized_prompt_template,
        "prompt_text": prompt_text,
        "brief": brief,
        "analysis": _image_summary(image) if image is not None else {"width": 0, "height": 0, "aspect_ratio": 0.0, "palette": []},
        "source_image_path": str(image_path or ""),
        "reference_path": reference_path,
        "sprite_path": sprite_path,
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
        "active": bool(auto_apply),
        "reference_hint": reference_hint,
    }

    with STATE_LOCK:
        state = _load_state()
        profile["created_at"] = next(
            (str(item.get("created_at") or "") for item in state.get("avatars") or [] if isinstance(item, dict) and str(item.get("avatar_id") or "") == avatar_id),
            profile["created_at"],
        )
        profile["updated_at"] = _now_iso()
        state = _upsert_avatar(state, profile)
        if auto_apply:
            state["active_avatar_id"] = avatar_id
            for item in state.get("avatars") or []:
                if isinstance(item, dict):
                    item["active"] = str(item.get("avatar_id") or "").strip() == avatar_id
        _save_state(state)

    profile["is_active"] = bool(auto_apply)
    return {
        "ok": True,
        "avatar": profile,
        "state": build_avatar_state_payload(),
    }
