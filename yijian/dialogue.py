"""Short, local Chinese conversation with verified wardrobe context."""

import http.client
import json
import os
import re
import time


STYLE_WORDS = (
    "搭", "穿", "衣服", "衣橱", "外套", "裤", "衬衫", "裙", "鞋", "颜色", "西装", "正式",
    "见客户", "通勤", "配饰", "这件", "短袖", "领带", "版型",
)

SYSTEM_PROMPT = (
    "你叫衣见，是说普通话、懂穿衣的朋友。听清对方的意思，先直接回答。可以闲聊。"
    "接着上一个话题说，称呼用你，语气放松。有具体名字就自然叫出它。通常一句，最多两句和70个汉字。"
    "只有资料里列出的单品才是用户已经拥有的。如果没有记录，按场合给通用建议，不用汇报衣橱为空。"
    "如果对某件看不清，就问一个具体问题。不要编造天气、材质、品牌或用户衣物。"
    "不要声称已经做了设备操作。不要前缀、标题、演出动作、表情符号、列表或思考过程。"
)
PET_NAME = re.compile(r"(?:猫|狗|小猫|小狗)(?:的名字)?(?:叫|是)([\u4e00-\u9fffA-Za-z0-9]{1,8})(?=[，。！？、,!?\s]|$)")
PERSON_NAME = re.compile(r"(?:^|[，。！、,\s])(?:我叫|我的名字(?:是|叫))([\u4e00-\u9fffA-Za-z0-9]{1,8})(?=[，。！？、,!?\s]|$)")


def is_style_question(text: str) -> bool:
    compact = re.sub(r"[^\w\u4e00-\u9fff]", "", text.replace("衣见", ""))
    if re.fullmatch(r"(你好|嗨|hi|hello|你在吗|在吗|谢谢|多谢|谢谢你|早上好|晚上好|你好吗|你是谁|你叫什么|怎么用)", compact, re.I):
        return False
    return any(word in text for word in STYLE_WORDS)


def introduced_identity(text: str) -> str | None:
    if re.search(r"自我介绍|介绍.{0,6}(?:你自己|您自己|一下自己)|(?:你|您)(?:是[谁誰]|叫什[么麼]|的名字)", text):
        return "我叫衣见。想随便聊聊，或者拿件衣服让我帮你搭，都行。"
    if re.search(r"(?:你|您).{0,4}(?:会|能|可以)(?:帮我)?(?:做|干|聊)什么|你能帮我什么", text):
        return "你说说打算去哪儿，我就能给你想一套搭配。你拍了自己的衣服，我也能从里面帮你选。"
    if not is_style_question(text) and re.search(r"天气(?:如何|怎样|怎么样)|(?:会不会|会|要)下雨[吗嗎么麼？?]|(?:现在|明天|今天)(?:几|多少)度", text):
        return "我没有当地的实时天气。你告诉我大概多少度，我就能按温度帮你搭。"
    return None


def recall_reply(text: str, history: list[dict]) -> str | None:
    is_pet = re.search(r"(?:猫|狗).{0,6}(?:叫什么|什么名字|的名字)", text)
    is_person = re.search(r"我(?:刚才说的)?叫什么|记得我的名字", text)
    if not (is_pet or is_person):
        return None
    for message in reversed(history):
        if message["role"] != "user":
            continue
        name = (PET_NAME if is_pet else PERSON_NAME).search(message["content"])
        if name:
            return f"你刚才说，它叫{name.group(1)}。" if is_pet else f"你刚才说，你叫{name.group(1)}。"
    return None


def brief_chat(text: str) -> str:
    if re.search(r"谢|多谢", text):
        return "不客气，想聊什么就叫我。"
    if re.search(r"谁|叫什[么麼]|名字|称呼", text):
        return "我叫衣见。你可以和我聊聊，也可以让我帮你想想今天穿什么。"
    if re.search(r"怎么用|(?:会|能|可以)(?:帮我)?(?:做|干)什么|怎么开始", text):
        return "你可以说说要去哪儿，我帮你想搭配。拍照加进衣橱后，我还能从你的衣服里挑。"
    if re.search(r"在吗|你好|哈喽|嗨|早上好|晚上好|hello|\bhi\b", text, re.I):
        return "我在。今天想聊点什么？"
    if re.fullmatch(r"[\s，好嗯行可以呀啊。！!、]+", text.strip()):
        return "好呀，想聊下一件事也行。"
    if re.search(r"好累|很累|有点累|今天好烦", text):
        return "今天辛苦了。先歇一会儿，想说说发生了什么的话，我听着。"
    if re.search(r"淋雨|淋了雨|淋了一身雨", text):
        return "先换身干爽的吧。今天唯一的坏天气，留在门外就好。"
    pet = PET_NAME.search(text)
    if pet and "名字" in text:
        return f"{pet.group(1)}挺顺口的，喊一声就很有画面感。"
    if re.search(r"为什么|还是|哪一个|哪个", text):
        return "你想比较哪两个？说具体一点，我就能给你一条建议。"
    return "我在听。你是想随便聊聊，还是想让我帮你拿个主意？"


def _clean_answer(answer: str, sentence_limit: int) -> str:
    answer = re.sub(r"<think>.*?</think>", "", answer, flags=re.S)
    answer = re.sub(r"<\|[^>]*\|>", "", answer)
    if "<think>" in answer:
        return ""
    answer = re.sub(r"^(衣见|回复|答复|回答)[:：]\s*", "", answer.strip())
    answer = re.sub(r"^(?:好的|可以|当然可以|没问题)[。！？!?，,]\s*", "", answer)
    pieces = [part for part in re.split(r"(?<=[。！？!?])|\n+", answer) if part.strip()]
    cleaned = "".join(part.strip() for part in pieces[:sentence_limit])
    if len(cleaned) > 72:
        # Avoid sending a cut-off utterance to the speaker.
        return ""
    return cleaned.strip('"“”')


class LocalDialogue:
    def __init__(self, port: int | None = None):
        self.port = port if port is not None else int(os.getenv("YIJIAN_DIALOGUE_PORT", "18096"))
        if not 1 <= self.port <= 65535:
            raise ValueError("YIJIAN_DIALOGUE_PORT is not a valid TCP port")
        self.model = os.getenv("YIJIAN_DIALOGUE_MODEL", "qwen-local")
        self._status_at = 0.0
        self._ready = False

    def _request(self, method: str, target: str, *, payload=None, timeout: float) -> dict:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload else None
            connection.request(method, target, body=data, headers={"Content-Type": "application/json"})
            with connection.getresponse() as response:
                if response.status != 200:
                    return {}
                raw = response.read(65537)
                if len(raw) > 65536:
                    return {}
                result = json.loads(raw)
                return result if isinstance(result, dict) else {}
        except (OSError, http.client.HTTPException, ValueError):
            return {}
        finally:
            connection.close()

    def status(self) -> dict:
        now = time.monotonic()
        if now - self._status_at >= 3:
            self._ready = self._request("GET", "/health", timeout=0.4).get("status") == "ok"
            self._status_at = now
        return {"ready": self._ready, "message": "本地中文对话已就绪" if self._ready else "本地中文对话模型未就绪"}

    def reply(self, text: str, history: list[dict], context: dict | None = None) -> str | None:
        if not self.status()["ready"]:
            return None
        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        if context:
            messages[0]["content"] += "\n本轮已核实资料：" + json.dumps(context, ensure_ascii=False)
        messages.extend(history)
        messages.append({"role": "user", "content": text[:350]})
        sentence_limit = 1 if re.search(r"一句|短句|简短|短一点", text) else 2
        output = self._request("POST", "/v1/chat/completions", timeout=16, payload={
            "model": self.model,
            "messages": messages,
            "max_tokens": 64 if sentence_limit == 1 else 88,
            "temperature": 0.55,
            "top_p": 0.85,
            "repeat_penalty": 1.1,
            "chat_template_kwargs": {"enable_thinking": False},
            "stream": False,
        })
        try:
            content = output["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            return None
        if not isinstance(content, str):
            return None
        answer = _clean_answer(content, sentence_limit)
        if re.search(r"天气预报|我(?:帮你)?查(?:到|了)(?:天气|预报)|(?:明天|今晚|后天)(?:将|会|有|要)(?:下雨|雨|降温|升温)", answer):
            return None
        if re.search(r"好听不好听|名字不能和", answer):
            return None
        if context and (len(answer) < 10 or len(answer) > 48 or not context.get("衣橱中确有的单品") and re.search(
                r"衣[橱柜](?:里|中)?(?:暂无|还?缺|没有|有(?:一|这|那|几|深|浅|白|黑|灰|件|条))"
                r"|你(?:已经|还有|既然)?有(?:一|这|那|几|深|浅|白|黑|灰|件|条)", answer)):
            return None
        return answer or None
