"""The wardrobe operations exposed to the isolated PicoClaw fixture."""

from yijian.styling import recommend


ITEMS = tuple(
    {"id": item_id, "name": name, "category": category, "color": color,
     "status": status, "pattern": "纯色", "season": "四季", "tags": tags}
    for item_id, name, category, color, status, tags in (
        ("jkt-17", "炭灰西装外套", "top", "灰", "available", ["正式", "利落"]),
        ("pnt-58", "藏青西裤", "bottom", "深蓝", "available", ["正式"]),
        ("sho-31", "黑色乐福鞋", "shoes", "黑", "available", ["通勤"]),
        ("jkt-04", "粉色连帽卫衣", "top", "粉", "laundry", ["休闲"]),
    )
)

OCCASIONS = {"商务见面": "见客户，适合怎么穿？", "日常休闲": "平时休闲怎么穿？"}
CATEGORIES = ("top", "bottom", "shoes", "dress", "other")


def tool(name, description, properties, required=()):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": properties,
                            "required": list(required), "additionalProperties": False}}


TOOLS = (
    tool("list_items", "按类别列出衣橱里目前可以穿的衣物。",
         {"category": {"type": "string", "enum": list(CATEGORIES)}}, ("category",)),
    tool("get_item", "查询指定编号的衣物，包括颜色和是否可用。",
         {"item_id": {"type": "string", "maxLength": 12}}, ("item_id",)),
    tool("suggest_look", "按场合为指定主件搭配衣橱中可用的衣物。",
         {"occasion": {"type": "string", "enum": list(OCCASIONS)},
          "anchor_id": {"type": "string", "maxLength": 12}}, ("occasion", "anchor_id")),
)


def public_item(item):
    return {key: item[key] for key in ("id", "name", "category", "color", "status")}


class WardrobeTools:
    def __init__(self, items=ITEMS):
        self._items = tuple(items)
        self._by_id = {item["id"]: item for item in self._items}

    def call(self, name, arguments):
        definition = next((entry for entry in TOOLS if entry["name"] == name), None)
        if definition is None:
            raise ValueError("工具不在允许列表中。")
        schema = definition["inputSchema"]
        if not isinstance(arguments, dict) or set(arguments) != set(schema["required"]):
            raise ValueError("查询参数不匹配。")
        for key, value in arguments.items():
            field = schema["properties"][key]
            if not isinstance(value, str) or not value or len(value) > field.get("maxLength", 16):
                raise ValueError("查询参数格式不匹配。")
            if "enum" in field and value not in field["enum"]:
                raise ValueError("查询选项无效。")

        if name == "list_items":
            return {"items": [public_item(item) for item in self._items
                              if item["category"] == arguments["category"] and item["status"] == "available"]}
        if name == "get_item":
            item = self._by_id.get(arguments["item_id"])
            return {"found": item is not None, "item": public_item(item) if item else None}

        anchor = self._by_id.get(arguments["anchor_id"])
        if not anchor or anchor["status"] != "available":
            return {"found": False, "items": []}
        outfit = recommend(OCCASIONS[arguments["occasion"]], list(self._items), anchor, None)
        return {"found": True, "occasion": outfit["occasion"],
                "items": [public_item(item) for item in outfit["items"]]}
