"""模擬 ESP32：把 WAV 檔傳給 server.py，印出收到的 LED 指令。

python fake_esp32.py a.wav b.wav --host 127.0.0.1
"""
import argparse
import socket
import struct
import time
import wave

RECORD_BYTES = 16000 * 2 * 5        # 和韌體一樣固定送 5 秒


def send_wav(host, port, path):
    with wave.open(path, "rb") as wf:
        if (wf.getframerate(), wf.getnchannels(), wf.getsampwidth()) != (16000, 1, 2):
            raise ValueError(f"{path} 必須是 16 kHz、單聲道、16-bit")
        pcm = wf.readframes(wf.getnframes())
    pcm = pcm[:RECORD_BYTES].ljust(RECORD_BYTES, b"\x00")
    with socket.create_connection((host, port), timeout=15) as s:
        s.sendall(struct.pack("<I", len(pcm)) + pcm)
        t0 = time.perf_counter()
        frame = b""
        while len(frame) < 8:
            chunk = s.recv(8 - len(frame))
            if not chunk:
                raise ConnectionError("伺服器提早關閉連線")
            frame += chunk
    return struct.unpack("<6BH", frame), time.perf_counter() - t0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("wav", nargs="+")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5000)
    args = parser.parse_args()
    for path in args.wav:
        (status, effect, r, g, b, brightness, period), seconds = send_wav(args.host, args.port, path)
        print(f"{path}: status={status} effect={effect} rgb=({r},{g},{b}) "
              f"brightness={brightness} period={period}  {seconds:.2f}s")
