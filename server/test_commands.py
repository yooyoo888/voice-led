"""語意判斷與封包格式測試。

python test_commands.py          全部（需要 Ollama）
python test_commands.py --offline 只測不需要 LLM 的部分
"""
import struct
import sys
import time

from Text2Command import (
    EXAMPLES, FRAME_SIZE, STATUS_NOT_COMMAND, STATUS_OK, LedState,
    WARMUP_TIMEOUT_SEC, apply_command, clean_command, encode_frame, parse_command,
)

OFF = LedState()
ON = LedState(on=True, color="white", brightness=50)
BLINKING = LedState(on=True, color="red", brightness=50, effect="blink")
RAINBOW = LedState(on=True, effect="rainbow")

# (類別, 句子, 起始狀態, 預期的新狀態)。預期值可以是 tuple，代表其中任何一個都算對；
# None 代表不是燈光指令，狀態不應改變。
CASES = [
    ("直接", "開燈", OFF, {"on": True}),
    ("直接", "關燈", ON, {"on": False}),
    ("直接", "把燈打開", OFF, {"on": True}),
    ("直接", "開紅燈", OFF, {"on": True, "color": "red"}),
    ("直接", "開藍燈", OFF, {"on": True, "color": "blue"}),
    ("直接", "換成藍色", ON, {"on": True, "color": "blue"}),
    ("直接", "變成紫色", ON, {"on": True, "color": "purple"}),
    ("直接", "我要橘色的燈", ON, {"on": True, "color": "orange"}),
    ("直接", "變成彩虹", ON, {"on": True, "effect": "rainbow"}),
    ("直接", "開始閃爍", ON, {"on": True, "effect": "blink"}),
    ("直接", "用呼吸燈", ON, {"on": True, "effect": "breathe"}),
    ("直接", "亮度調到最大", ON, {"on": True, "brightness": 100}),
    ("直接", "亮度百分之二十", ON, {"on": True, "brightness": 20}),

    ("相對", "亮一點", ON, {"on": True, "brightness": 70, "color": "white"}),
    ("相對", "再暗一點", ON, {"on": True, "brightness": 30, "color": "white"}),
    ("相對", "把燈調暗", ON, {"on": True, "brightness": 30}),
    ("相對", "閃快一點", BLINKING, {"on": True, "effect": "blink", "speed": "fast"}),
    ("相對", "停止閃爍", BLINKING, {"on": True, "effect": "solid", "color": "red"}),
    ("相對", "改成綠色就好", RAINBOW, {"on": True, "color": "green", "effect": "solid"}),

    ("間接", "我要睡了", ON, {"on": False}),
    ("間接", "我要出門了", ON, {"on": False}),
    ("間接", "這裡好暗我看不到", OFF, {"on": True}),
    ("間接", "太刺眼了", ON, {"on": True, "brightness": 30}),
    ("間接", "我想看書", ON, {"on": True, "brightness": (70, 80, 90, 100)}),
    ("間接", "我們來開派對吧", ON, {"on": True, "effect": ("rainbow", "blink")}),

    ("組合", "藍色慢慢閃", ON, {"on": True, "color": "blue", "effect": ("blink", "breathe"), "speed": "slow"}),
    ("組合", "紅色快速閃爍", ON, {"on": True, "color": "red", "effect": "blink", "speed": "fast"}),
    ("組合", "開綠燈然後調到最亮", OFF, {"on": True, "color": "green", "brightness": 100}),
    ("組合", "粉紅色的呼吸燈", ON, {"on": True, "color": "pink", "effect": "breathe"}),

    ("無關", "今天天氣如何", ON, None),
    ("無關", "我昨天去看電影", ON, None),
    ("無關", "播放一首歌", ON, None),
    ("無關", "一加一等於多少", ON, None),
    ("無關", "你好", ON, None),
    ("無關", "晚餐要吃什麼", ON, None),
]


def test_offline():
    used = {sentence for sentence, _ in EXAMPLES}
    assert not used & {case[1] for case in CASES}, "測試句和提示詞範例重複"

    # 封包：固定 8 bytes，欄位順序正確
    frame = encode_frame(LedState(True, "red", 100, "blink", "fast"), STATUS_OK)
    assert FRAME_SIZE == 8 and len(frame) == 8
    assert struct.unpack("<6BH", frame) == (0, 1, 255, 0, 0, 255, 500)
    assert encode_frame(OFF, STATUS_NOT_COMMAND)[5] == 0, "關燈時亮度應為 0"

    # LLM 輸出異常時不能出錯
    for bad in (None, [], "x", {}, {"intent": "explode"}):
        assert clean_command(bad)["intent"] == "none"
    fixed = clean_command({"intent": "on", "color": "黑", "brightness": 999, "effect": 3})
    assert (fixed["color"], fixed["brightness"], fixed["effect"]) == (None, 100, None)

    # 亮度計算有上下限，亮度 0 等於關燈且記住原亮度
    up = clean_command({"intent": "adjust", "brightness_change": "up"})
    down = clean_command({"intent": "adjust", "brightness_change": "down"})
    zero = clean_command({"intent": "adjust", "brightness": 0})
    assert apply_command(up, LedState(True, brightness=95))[0].brightness == 100
    assert apply_command(down, LedState(True, brightness=10))[0].brightness == 5
    state, _ = apply_command(zero, ON)
    assert not state.on and state.brightness == 50

    # LLM 照抄目前亮度時，「亮一點」仍然要生效
    echoed = clean_command({"intent": "adjust", "brightness": 50, "brightness_change": "up"})
    assert apply_command(echoed, ON)[0].brightness == 70

    # 閃爍時關燈，再開藍燈應該是恆亮
    off = clean_command({"intent": "off"})
    blue = clean_command({"intent": "on", "color": "blue"})
    state, _ = apply_command(blue, apply_command(off, BLINKING)[0])
    assert (state.on, state.color, state.effect) == (True, "blue", "solid")
    print("離線測試：通過")


def matches(state, status, start, expected):
    if expected is None:
        return status == STATUS_NOT_COMMAND and state == start
    if status != STATUS_OK:
        return False
    for key, want in expected.items():
        got = getattr(state, key)
        if got not in want if isinstance(want, tuple) else got != want:
            return False
    return True


def test_llm():
    parse_command("開燈", OFF, timeout=WARMUP_TIMEOUT_SEC)  # 先載入模型，不計入延遲
    score, times = {}, []
    for group, text, start, expected in CASES:
        t0 = time.perf_counter()
        command = parse_command(text, start)
        times.append(time.perf_counter() - t0)
        state, status = apply_command(command, start)
        ok = matches(state, status, start, expected)
        good, total = score.get(group, (0, 0))
        score[group] = (good + ok, total + 1)
        if not ok:
            print(f"  錯 [{group}] {text}\n     預期 {expected}\n     得到 {command}")
    for group, (good, total) in score.items():
        print(f"{group}: {good}/{total}")
    good = sum(g for g, _ in score.values())
    print(f"總計: {good}/{len(CASES)} = {good / len(CASES):.0%}，"
          f"平均 {sum(times) / len(times):.2f} 秒，最慢 {max(times):.2f} 秒")
    direct_good, direct_total = score["直接"]
    return direct_good == direct_total and good / len(CASES) >= 0.9


if __name__ == "__main__":
    test_offline()
    if "--offline" not in sys.argv:
        sys.exit(0 if test_llm() else 1)
