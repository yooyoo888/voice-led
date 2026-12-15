"""語音 -> 文字。介面沿用原專案 (load_model / transcribe_audio)，模型由 Vosk 換成 SenseVoice。"""
import os
import re
import wave

import numpy as np
import torch
from funasr import AutoModel
from huggingface_hub import snapshot_download
from huggingface_hub.errors import LocalEntryNotFoundError
from opencc import OpenCC

ASR_MODEL = os.environ.get("ASR_MODEL", "FunAudioLLM/SenseVoiceSmall")
SAMPLE_RATE = 16000
SILENCE_PEAK = 0.01             # 去除直流後，峰值低於 1% 視為沒有聲音
TARGET_PEAK = 0.8               # 音量正規化的目標峰值
MAX_GAIN = 30.0                 # 放大上限，避免把底噪放得太大

_to_traditional = OpenCC("s2twp")
_TAG = re.compile(r"<\|[^|]*\|>")   # SenseVoice 的標籤，例如 <|zh|><|NEUTRAL|>


def find_model(name):
    """回傳模型資料夾。已下載過就只用本機檔案，完全不連網。"""
    if os.path.isdir(name):
        return name
    skip = ["example/*", "fig/*", "image/*"]
    try:
        return snapshot_download(name, ignore_patterns=skip, local_files_only=True)
    except LocalEntryNotFoundError:
        print(f"[SenseVoice] 第一次使用，下載 {name}（約 940 MB）")
        return snapshot_download(name, ignore_patterns=skip)


def load_model(model_path=ASR_MODEL):
    device = "cuda:0" if torch.cuda.is_available() else "cpu"
    print(f"[SenseVoice] 載入 {model_path} ({device})")
    return AutoModel(model=find_model(model_path), device=device, disable_update=True,
                     disable_pbar=True, log_level="ERROR")


def normalize(audio):
    """去除直流偏移並放大到固定音量；幾乎無聲時回傳 None。"""
    if audio.size == 0:
        return None
    audio = audio - audio.mean()
    peak = float(np.percentile(np.abs(audio), 99.9))    # 用百分位數，不受單一爆音影響
    if peak < SILENCE_PEAK:
        return None
    return np.clip(audio * min(TARGET_PEAK / peak, MAX_GAIN), -1.0, 1.0)


def transcribe_pcm(model, pcm, sample_rate=SAMPLE_RATE):
    """pcm: 16-bit 單聲道 little-endian bytes。沒有聲音時回傳空字串。"""
    audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
    audio = normalize(audio)
    if audio is None:
        return ""
    if sample_rate != SAMPLE_RATE:
        import torchaudio.functional as F
        audio = F.resample(torch.from_numpy(audio), sample_rate, SAMPLE_RATE).numpy()
    result = model.generate(input=audio, fs=SAMPLE_RATE, cache={}, language="zh", use_itn=True)
    text = _TAG.sub("", result[0]["text"]).strip() if result else ""
    return _to_traditional.convert(text)


def transcribe_audio(model, audio_file):
    try:
        with wave.open(audio_file, "rb") as wf:
            if wf.getnchannels() != 1 or wf.getsampwidth() != 2:
                print("語音格式錯誤: 必須是 WAV 單聲道 (Mono), 16-bit PCM")
                return None
            return transcribe_pcm(model, wf.readframes(wf.getnframes()), wf.getframerate())
    except (OSError, wave.Error, EOFError) as e:
        print(f"無法讀取 WAV 檔: {e}")
        return None
