"""文字 -> LED 指令。

LLM 只負責「理解語意」，輸出固定欄位的 JSON；
顏色轉 RGB、亮度加減、範圍檢查、封包編碼都由這裡的 Python 計算。
"""
import json
import os
import struct
from dataclasses import dataclass, replace

import requests

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
LLM_MODEL = os.environ.get("LLM_MODEL", "qwen2.5:3b")
LLM_TIMEOUT_SEC = 12            # 要比韌體的 REPLY_TIMEOUT_MS (15 秒) 短
WARMUP_TIMEOUT_SEC = 300        # 第一次呼叫要載入模型，電腦忙碌時可能超過 1 分鐘

# 回傳給 ESP32 的狀態碼
STATUS_OK = 0                   # 成功，套用新的燈光狀態
STATUS_NOT_COMMAND = 1          # 沒聽到聲音，或不是燈光指令
STATUS_ERROR = 2                # 伺服器錯誤

COLORS = {
    "red": (255, 0, 0),
    "orange": (255, 80, 0),
    "yellow": (255, 180, 0),
    "green": (0, 255, 0),
    "cyan": (0, 255, 255),
    "blue": (0, 0, 255),
    "purple": (140, 0, 255),
    "pink": (255, 50, 120),
    "white": (255, 255, 255),
    "warm_white": (255, 150, 60),
}
EFFECTS = {"solid": 0, "blink": 1, "breathe": 2, "rainbow": 3}   # 編號要和韌體一致
PERIOD_MS = {"slow": 3000, "normal": 1500, "fast": 500}          # 一個效果週期的長度
BRIGHTNESS_STEP = 20
BRIGHTNESS_MIN_ON = 5           # 「再暗一點」最低只到這裡，要全暗請說關燈

FRAME_FORMAT = "<6BH"           # status, effect, R, G, B, brightness, period_ms
FRAME_SIZE = struct.calcsize(FRAME_FORMAT)


@dataclass(frozen=True)
class LedState:
    on: bool = False
    color: str = "white"
    brightness: int = 50        # 0-100
    effect: str = "solid"
    speed: str = "normal"


def _nullable_enum(values):
    return {"anyOf": [{"type": "string", "enum": list(values)}, {"type": "null"}]}


COMMAND_SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": ["on", "off", "adjust", "none"]},
        "color": _nullable_enum(COLORS),
        "brightness": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "brightness_change": _nullable_enum(["up", "down"]),
        "effect": _nullable_enum(EFFECTS),
        "speed": _nullable_enum(PERIOD_MS),
    },
    "required": ["intent", "color", "brightness", "brightness_change", "effect", "speed"],
}

SYSTEM_PROMPT = """你是 LED 燈的語意解析器。使用者說一句中文，你判斷他想怎麼控制燈，只輸出 JSON。
文字來自語音辨識，可能有同音錯字，請依發音推測原意。

欄位：
- intent: on=開燈, off=關燈, adjust=改變燈的顏色/亮度/效果, none=和燈光無關
- color: red orange yellow green cyan blue purple pink white warm_white
- brightness: 0-100，只有說出明確程度才填（最亮=100、一半=50、很暗=10）
- brightness_change: up=亮一點, down=暗一點
- effect: solid=恆亮, blink=閃爍, breathe=呼吸/慢慢漸變, rainbow=彩虹/七彩
- speed: slow normal fast，效果的速度
沒有提到的欄位一律填 null。

間接的說法也要理解：要睡覺或要出門是關燈；看書、太暗、看不清楚是調亮；太刺眼是調暗；
浪漫、放鬆、開派對等情境，選適合的顏色與效果。
閒聊、問天氣、問時間、播音樂等和燈無關的句子，intent 一定是 none，其他欄位全部 null。"""


def _cmd(intent, color=None, brightness=None, brightness_change=None, effect=None, speed=None):
    return {"intent": intent, "color": color, "brightness": brightness,
            "brightness_change": brightness_change, "effect": effect, "speed": speed}


# 提示詞裡的範例。測試集 (test_commands.py) 不可以和這裡重複，否則準確率會失真。
EXAMPLES = [
    ("打開電燈", _cmd("on")),
    ("燈關掉", _cmd("off")),
    ("我想要綠色的光", _cmd("adjust", color="green")),
    ("調亮一些", _cmd("adjust", brightness_change="up")),
    ("亮度設成三十", _cmd("adjust", brightness=30)),
    ("黃燈快速閃爍", _cmd("adjust", color="yellow", effect="blink", speed="fast")),
    ("不要再閃了", _cmd("adjust", effect="solid")),
    ("我準備上床休息了", _cmd("off")),
    ("眼睛好不舒服太亮了", _cmd("adjust", brightness_change="down")),
    ("來點浪漫的氣氛", _cmd("adjust", color="pink", brightness=30, effect="breathe", speed="slow")),
    ("現在幾點了", _cmd("none")),
    ("幫我訂一個便當", _cmd("none")),
]


def build_messages(text, state):
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    for sentence, command in EXAMPLES:
        messages.append({"role": "user", "content": sentence})
        messages.append({"role": "assistant", "content": json.dumps(command)})
    now = (f"開啟，顏色 {state.color}，亮度 {state.brightness}，效果 {state.effect}"
           if state.on else "關閉")
    messages.append({"role": "user", "content": f"（目前燈的狀態：{now}）\n{text}"})
    return messages


def clean_command(raw):
    """檢查 LLM 的輸出，不合法的欄位改成 None。"""
    if not isinstance(raw, dict):
        return _cmd("none")
    intent = raw.get("intent")
    if intent not in ("on", "off", "adjust"):
        return _cmd("none")

    def pick(key, allowed):
        value = raw.get(key)
        return value if isinstance(value, str) and value in allowed else None

    brightness = raw.get("brightness")
    if isinstance(brightness, bool) or not isinstance(brightness, (int, float)):
        brightness = None
    else:
        brightness = max(0, min(100, int(brightness)))

    return _cmd(intent, pick("color", COLORS), brightness,
                pick("brightness_change", ("up", "down")),
                pick("effect", EFFECTS), pick("speed", PERIOD_MS))


def parse_command(text, state, timeout=LLM_TIMEOUT_SEC):
    """呼叫本機 LLM，把一句話變成指令 dict。連不上 Ollama 時會丟出例外。"""
    if not text or not text.strip():
        return _cmd("none")
    response = requests.post(
        f"{OLLAMA_URL}/api/chat",
        json={
            "model": LLM_MODEL,
            "messages": build_messages(text.strip(), state),
            "format": COMMAND_SCHEMA,
            "stream": False,
            "keep_alive": -1,       # 一直留在顯示記憶體，避免閒置後第一句變慢
            "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 150},
        },
        timeout=timeout,
    )
    response.raise_for_status()
    try:
        return clean_command(json.loads(response.json()["message"]["content"]))
    except json.JSONDecodeError:
        return _cmd("none")


def apply_command(command, state):
    """回傳 (新狀態, 狀態碼)。原本的 state 不會被修改。"""
    intent = command["intent"]
    if intent == "none":
        return state, STATUS_NOT_COMMAND
    # 關燈會保留顏色和亮度，但效果重設為恆亮，下次說「開藍燈」才不會繼續閃
    turned_off = replace(state, on=False, effect="solid", speed="normal")
    if intent == "off":
        return turned_off, STATUS_OK

    brightness = state.brightness
    # LLM 有時會把目前亮度照抄進 brightness，數值沒變時要改看 brightness_change
    if command["brightness"] not in (None, state.brightness):
        brightness = command["brightness"]
    elif command["brightness_change"] == "up":
        brightness = min(100, brightness + BRIGHTNESS_STEP)
    elif command["brightness_change"] == "down":
        brightness = max(BRIGHTNESS_MIN_ON, brightness - BRIGHTNESS_STEP)

    if brightness == 0:         # 「亮度調到零」等於關燈
        return turned_off, STATUS_OK

    effect = command["effect"] or state.effect
    if command["color"] and not command["effect"] and state.effect == "rainbow":
        effect = "solid"        # 彩虹模式下指定單一顏色，代表要離開彩虹

    return replace(state, on=True, brightness=brightness, effect=effect,
                   color=command["color"] or state.color,
                   speed=command["speed"] or state.speed), STATUS_OK


def encode_frame(state, status):
    """把燈光狀態編成固定 8 bytes 給 ESP32。"""
    r, g, b = COLORS[state.color]
    brightness = round(state.brightness * 255 / 100) if state.on else 0
    return struct.pack(FRAME_FORMAT, status, EFFECTS[state.effect],
                       r, g, b, brightness, PERIOD_MS[state.speed])
