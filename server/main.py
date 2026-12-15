"""不接 ESP32 的測試工具。

python main.py --text "把燈調暗"     只測語意判斷
python main.py record.wav            語音檔 -> 文字 -> LED 指令
"""
import argparse

import Text2Command as t2c


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("audio", nargs="?", help="WAV 檔 (單聲道, 16-bit)")
    parser.add_argument("--text", help="直接輸入文字，略過語音辨識")
    args = parser.parse_args()
    if not args.audio and not args.text:
        parser.error("請指定 WAV 檔或 --text")

    text = args.text
    if not text:
        import Audio2Text       # 只測文字時不必載入語音模型
        text = Audio2Text.transcribe_audio(Audio2Text.load_model(), args.audio)
        if text is None:
            return

    state = t2c.LedState(on=True)
    command = t2c.parse_command(text, state, timeout=t2c.WARMUP_TIMEOUT_SEC)
    new_state, status = t2c.apply_command(command, state)
    print(f"語音內容: {text or '（沒有聲音）'}")
    print(f"語意判斷: {command}")
    print(f"LED 狀態: {new_state}  status={status}")
    print(f"回傳封包: {t2c.encode_frame(new_state, status).hex(' ')}")


if __name__ == "__main__":
    main()
