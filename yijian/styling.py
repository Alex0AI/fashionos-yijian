import json
import re

from .wardrobe import WardrobeError


CATEGORIES = {
    "outerwear": "外套", "top": "上装", "bottom": "下装", "dress": "连衣裙",
    "shoes": "鞋", "accessory": "配饰", "other": "衣物",
}
CATEGORY_WORDS = {
    "outerwear": ("外套", "西装", "大衣", "风衣", "夹克"),
    "top": ("上装", "内搭", "衬衫", "针织衫", "上衣", "t恤", "卫衣"),
    "bottom": ("下装", "裤", "半身裙", "短裙"),
    "dress": ("连衣裙",),
    "shoes": ("鞋",),
    "accessory": ("配饰", "围巾", "领带", "皮带", "包"),
}
# Visually observable attributes only. Compact values fit the board service's token budget.
VISION_PROMPT = (
    '观察画面中占主体的一件衣物，只输出一行JSON：'
    '{"category":"top","color":"白色","pattern":"纯色","traits":[],"needs_retake":false}。'
    'category只选outerwear/top/bottom/dress/shoes/accessory/other；'
    'color最多8个字，pattern最多6个字，traits为最多2个肉眼可见的短词（例如有领、西装款、连帽），'
    '看不清或有多件且无主体时needs_retake为true，无法判断用未知。不要猜材质、品牌、库存身份。'
)
FORMAL = ("见客户", "见客", "商务", "面试", "正装", "开会", "通勤", "上班", "正式")
CASUAL = ("休闲", "周末", "出游", "逛街", "散步", "出去玩")
DRESSY = ("约会", "聚会", "晚餐", "婚礼", "小聚")
FORMAL_TRAITS = ("西装", "西裤", "衬衫", "皮鞋", "西服", "有领", "乐福鞋", "直筒", "利落")
CASUAL_TRAITS = ("帽衫", "连帽", "卫衣", "运动", "拖鞋", "破洞", "短裤", "大印花", "图案鲜艳")
NEUTRALS = ("白", "黑", "灰", "米", "卡其", "海军蓝", "藏青", "深蓝", "棕")
OCCASION_ADVICE = {
    "商务见面": "见客户可以用白衬衫配深色西裤，再加一双简洁的皮鞋。",
    "通勤": "想穿得利落一点，可以用浅色上衣配直筒裤，鞋选舒服的。",
    "日常休闲": "周末可以用同色系上衣和直筒裤，搭一双干净的运动鞋。",
    "聚会约会": "可以先定一个干净的主色，再加一件有细节的外套或配饰。",
    "日常搭配": "可以先选一件你最想穿的衣服，我来帮你配颜色和场合。",
}


def parse_attributes(text: str) -> dict:
    # Gemma occasionally wraps the object in a Markdown code fence.
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            obj, _ = json.JSONDecoder().raw_decode(text[index:])
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        category = obj.get("category")
        color = obj.get("color")
        pattern = obj.get("pattern")
        traits = obj.get("traits")
        retake = obj.get("needs_retake")
        if (isinstance(category, str) and category in CATEGORIES and isinstance(color, str) and isinstance(pattern, str)
                and type(retake) is bool):
            clean_traits = [value.strip()[:12] for value in traits[:2] if isinstance(value, str)] if isinstance(traits, list) else []
            return {
                "category": category, "color": color.strip()[:16] or "未知",
                "pattern": pattern.strip()[:12] or "未知", "traits": clean_traits,
                "needs_retake": retake,
            }
    raise WardrobeError("unusable_vision", "这次没能读出可靠的衣物属性，请移动衣服后再试一次。")


def _has(text: str, words: tuple[str, ...]) -> bool:
    return any(word in text for word in words)


def _occasion(text: str, previous: str | None) -> str:
    if _has(text, FORMAL):
        return "商务见面" if _has(text, ("见客户", "见客", "商务", "面试", "正式", "开会")) else "通勤"
    if _has(text, CASUAL):
        return "日常休闲"
    if _has(text, DRESSY):
        return "聚会约会"
    return previous or "日常搭配"


def _color_family(color: str) -> str:
    if _has(color, ("藏青", "海军蓝", "深蓝", "墨蓝")):
        return "深蓝"
    for name in ("藏青", "海军蓝", "深蓝", "米", "黑", "白", "灰", "棕", "蓝", "绿", "红", "黄", "紫", "粉", "橙"):
        if name in color:
            return name
    return color


def _description(item: dict) -> str:
    return " ".join([item.get("name", ""), item.get("pattern", ""), *item.get("tags", []), *item.get("traits", [])])


def _score(item: dict, occasion: str, anchor: dict | None, chosen: list[dict], text: str) -> int:
    details = _description(item)
    formality = 3 * sum(word in details for word in FORMAL_TRAITS) - 5 * sum(word in details for word in CASUAL_TRAITS)
    score = formality if occasion in {"商务见面", "通勤"} else -abs(formality - 2)
    family = _color_family(item["color"])
    if family in NEUTRALS:
        score += 2
    if anchor and family == _color_family(anchor["color"]):
        score += 1 if family in NEUTRALS else -2
    if item["pattern"] == "纯色":
        score += 2
    elif any(piece["pattern"] not in {"纯色", "未知", ""} for piece in chosen):
        score -= 3
    if _has(text, ("天冷", "降温", "保暖", "冬天", "冬季")) and _has(item["season"], ("秋", "冬")):
        score += 5
    if _has(text, ("天热", "炎热", "夏天", "凉快", "夏季")):
        score += 4 if "夏" in item["season"] else -5 if "冬" in item["season"] else 0
    return score


def matching_candidates(attributes: dict, inventory: list[dict]) -> list[dict]:
    if attributes["needs_retake"] or attributes["category"] == "other" or attributes["color"] == "未知":
        return []
    solid = {"纯色", "素色", "无图案", "净色"}
    pattern = attributes["pattern"]
    return [
        item for item in inventory
        if item["category"] == attributes["category"]
        and _color_family(item["color"]) == _color_family(attributes["color"])
        and (pattern == "未知" or pattern == item["pattern"] or pattern in solid and item["pattern"] in solid)
    ][:5]


def stated_garment(text: str) -> dict | None:
    match = re.match(r"^(?:其实)?(?:这件|它|我拿的|我穿的)?(?:就是|是)([^。？?！!，,]{1,20})", text)
    if not match:
        match = re.match(r"^(?:这件|这条|这双|我有件|我有条|我有双)([^。？?！!，,]{1,16})", text)
    if not match:
        return None
    description = match.group(1)
    category = next((code for code, words in CATEGORY_WORDS.items() if _has(description, words)), None)
    if not category:
        return None
    color = next((name for name in ("深蓝", "藏青", "深灰", "浅灰", "灰", "米白", "白",
                                   "黑", "绿", "红", "蓝", "卡其") if name in description), "未知")
    item = next(word for word in CATEGORY_WORDS[category] if word in description)
    return {"category": category, "color": color, "pattern": "未知",
            "traits": [item if color == "未知" else f"{color}{item}"], "needs_retake": False}


def recommend(text: str, inventory: list[dict], anchor: dict | None,
              observed: dict | None, previous: dict | None = None) -> dict:
    previous_result = previous.get("recommendation") if previous else None
    occasion = _occasion(text, previous_result["occasion"] if previous_result else None)
    replacement = None
    if previous_result and _has(text, ("换", "别的", "另外", "另一", "改成")):
        replacement = next((code for code, words in CATEGORY_WORDS.items() if _has(text, words)), None)
    if replacement and previous_result:
        previous_ids = {item["id"] for item in previous_result["items"] if item["category"] == replacement}
    else:
        previous_ids = set()
    appearance = anchor or observed
    anchor_category = appearance["category"] if appearance else None
    slots = ["shoes"] if anchor_category == "dress" else ["top", "bottom", "shoes"]
    slots = [slot for slot in slots if slot != anchor_category or slot == replacement]
    if replacement and replacement not in slots:
        slots.append(replacement)
    if not anchor and not observed and replacement != "dress" and not any(
            item["category"] == "top" for item in inventory) and any(
            item["category"] == "dress" for item in inventory):
        slots = ["dress", "shoes"]
    picked = [anchor] if anchor and anchor["status"] == "available" and anchor_category != replacement else []
    missing = []
    available = [item for item in inventory if item["status"] == "available"]
    for slot in slots:
        choices = [item for item in available if item["category"] == slot
                   and item["id"] not in previous_ids
                   and not any(item["id"] == piece["id"] for piece in picked)]
        preserved = next((item for item in choices if replacement and slot != replacement and previous_result
                          and item["id"] in {piece["id"] for piece in previous_result["items"]}), None)
        if choices:
            picked.append(preserved or max(choices, key=lambda item: _score(item, occasion, appearance, picked, text)))
        else:
            missing.append(CATEGORIES[slot])

    lines = []
    if anchor and anchor["status"] != "available":
        lines.append(f"「{anchor['name']}」目前不可用，可以看下面在衣橱里的选择。")
    elif appearance and appearance.get("needs_retake"):
        lines.append("把这件衣服单独举到镜头前一点，我想再看清它的款式。")
    elif appearance and anchor_category != "other" and anchor_category != replacement:
        confirmed = stated_garment(text)
        label = anchor["name"] if anchor else confirmed["traits"][0] if confirmed else (
            f"{appearance['color']}{CATEGORIES[anchor_category]}" if appearance["color"] != "未知"
            else CATEGORIES[anchor_category])
        question = text + (previous.get("transcript", "") if confirmed and previous else "")
        if _has(question, ("适合", "可以穿", "能穿", "合适", "够正式", "太休闲")) and occasion in {"商务见面", "通勤"}:
            if _has(_description(appearance), CASUAL_TRAITS):
                lines.append(f"这件{label}整体偏休闲。第一次见客户，正式度可以往上提一点。")
            elif _has(_description(appearance), FORMAL_TRAITS):
                lines.append(f"这件{label}适合{occasion}，版型和细节比较利落。")
            else:
                lines.append(f"这件{label}可以作为{occasion}的主件，搭配尽量简洁。")
        elif not replacement:
            lines.append(f"可以围绕这件{label}来搭。")
    if replacement:
        if CATEGORIES[replacement] in missing:
            lines.append(f"想换个感觉的话，{CATEGORIES[replacement]}可以考虑更简单的同色系款。")
        else:
            swapped = next(item for item in picked if item["category"] == replacement)
            lines.append(f"{CATEGORIES[replacement]}可以换成{swapped['name']}。")
    accompaniments = [item["name"] for item in picked if not anchor or item["id"] != anchor["id"]]
    if accompaniments:
        selected = "、".join(accompaniments)
        reason = "整体会更利落" if occasion in {"商务见面", "通勤"} else "颜色和层次容易配在一起"
        lines.append(f"衣橱里可以选{selected}，{reason}。")
    elif not replacement and not (appearance and appearance.get("needs_retake")):
        lines.append(OCCASION_ADVICE[occasion])
    if not lines:
        lines.append(OCCASION_ADVICE[occasion])
    return {"summary": "".join(lines[:2]), "kind": "style", "occasion": occasion, "items": picked,
            "missing": missing, "can_save": len(picked) >= 2 and not missing and (
                not observed or bool(anchor)) }
