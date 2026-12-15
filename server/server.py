"""接收 ESP32 的語音，判斷語意後回傳 LED 指令。

同一條 TCP 連線：
  ESP32 -> PC : 4 bytes PCM 長度 (uint32, little-endian) + PCM (16 kHz, 16-bit, mono)
  PC -> ESP32 : 8 bytes LED 指令，格式見 Text2Command.encode_frame
"""
import argparse
import socket
import struct
import time
import wave
from pathlib import Path

import Audio2Text
import Text2Command as t2c

PORT = 5000
MAX_PCM_BYTES = Audio2Text.SAMPLE_RATE * 2 * 15     # 最多 15 秒
SOCKET_TIMEOUT_SEC = 5
RECORD_FILE = Path(__file__).parent / "record.wav"  # 保留最後一次錄音供除錯


def recv_exact(conn, size):
    data = bytearray()
    while len(data) < size:
        chunk = conn.recv(min(4096, size - len(data)))
        if not chunk:
            raise ConnectionError(f"連線中斷，只收到 {len(data)}/{size} bytes")
        data.extend(chunk)
    return bytes(data)


def receive_pcm(conn):
    (size,) = struct.unpack("<I", recv_exact(conn, 4))
    if size == 0 or size % 2 or size > MAX_PCM_BYTES:
        raise ValueError(f"音訊長度不合理: {size} bytes")
    return recv_exact(conn, size)


def save_wav(pcm):
    with wave.open(str(RECORD_FILE), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(Audio2Text.SAMPLE_RATE)
        wf.writeframes(pcm)


def handle(conn, model, state):
    """處理一次語音指令，回傳新的 LED 狀態。"""
    pcm = receive_pcm(conn)
    t0 = time.perf_counter()
    new_state, status = state, t2c.STATUS_ERROR
    try:
        save_wav(pcm)
        text = Audio2Text.transcribe_pcm(model, pcm)
        t1 = time.perf_counter()
        command = t2c.parse_command(text, state)
        t2 = time.perf_counter()
        new_state, status = t2c.apply_command(command, state)
        print(f"語音內容: {text or '（沒有聲音）'}")
        print(f"語意判斷: {command}")
        print(f"LED 狀態: {new_state}  status={status}")
        print(f"耗時: 轉文字 {t1 - t0:.2f}s + 語意 {t2 - t1:.2f}s = {t2 - t0:.2f}s")
    except Exception as e:      # 模型出錯也要回覆 ESP32，不要讓它一直等
        print(f"處理失敗: {type(e).__name__}: {e}")
    conn.sendall(t2c.encode_frame(new_state, status))
    return new_state


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()

    model = Audio2Text.load_model()
    state = t2c.LedState()
    print(f"[{t2c.LLM_MODEL}] 暖機中...")
    try:
        Audio2Text.transcribe_pcm(model, (b"\x00\x20\x00\xe0" * 8000))
        t2c.parse_command("開燈", state, timeout=t2c.WARMUP_TIMEOUT_SEC)
    except Exception as e:
        print(f"警告: 暖機失敗，請確認 Ollama 已啟動: {e}")

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((args.host, args.port))
        server.listen(1)
        print(f"等待 ESP32 連線，port {args.port}（Ctrl+C 結束）", flush=True)
        while True:
            conn, addr = server.accept()
            with conn:
                conn.settimeout(SOCKET_TIMEOUT_SEC)
                print(f"\n--- {addr[0]} 已連線")
                try:
                    state = handle(conn, model, state)
                except (OSError, ValueError) as e:
                    print(f"連線錯誤: {e}")
            print("", end="", flush=True)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n結束")
