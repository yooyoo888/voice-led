# 語音語意控制 LED

對 ESP32（WROOM-32）或 ESP32-S3 說話，PC 上的本地模型聽懂意思後，決定 LED 的顏色、亮度和效果。
模型下載完成後，語音和文字都只在自己的電腦上處理。

```
按 BOOT 鍵 → ESP32 錄 5 秒 ──TCP 5000──→ PC：SenseVoice 轉文字 → qwen2.5:3b 判斷語意
WS2812 改變 ←──────────8 bytes LED 指令──────────┘
```

## 目前進度與測試重點

- PC 端已用合成語音和模擬的 ESP32 測過完整流程。韌體編譯通過，但**還沒在板子上實測**。
- 沒有板子也能測：照「PC 端」安裝後，用 `main.py --text` 試各種說法。
- 有板子請優先確認：LED 是否會亮、序列埠印出的音量峰值、`server/record.wav` 聽起來是否清楚、辨識出的文字是否正確。
- 回報問題時請附上：你說的話、伺服器印出的「語音內容」和「語意判斷」，以及 ESP32 序列埠的訊息。

需要的環境：Windows 的 WSL（Ubuntu）或 Linux、conda、[Ollama](https://ollama.com)，以及約 10 GB 硬碟空間。
開發時使用 RTX 5060 8 GB，兩個模型約占 4 GB 顯示記憶體。沒有 NVIDIA 顯示卡時會改用 CPU，速度較慢且尚未測試。

## 可以說什麼

| 類型 | 例子 |
|---|---|
| 直接 | 開燈、關燈、換成藍色、變成彩虹、亮度百分之二十 |
| 相對 | 亮一點、再暗一點、停止閃爍 |
| 組合 | 紅色快速閃爍、開綠燈然後調到最亮 |
| 間接 | 我要睡了（關燈）、太刺眼了（調暗） |

## PC 端（在 WSL 執行）

先用 `git clone` 下載這個專案並進入資料夾，再安裝。只需要做一次：

```bash
conda create -n voice_led python=3.11
conda activate voice_led
pip install torch==2.8.0 torchaudio==2.8.0 --index-url https://download.pytorch.org/whl/cu128
pip install -r server/requirements.txt
ollama pull qwen2.5:3b
```

啟動：

```bash
conda activate voice_led
cd server
python server.py
```

看到「等待 ESP32 連線」就可以開始使用。第一次啟動會下載約 940 MB 的語音模型。

不接 ESP32 的測試：

```bash
python main.py --text "把燈調暗"         # 只測語意
python main.py record.wav                # 測 WAV 檔，record.wav 是最後一次的錄音
python fake_esp32.py a.wav               # 模擬 ESP32，伺服器要先啟動
python test_commands.py                  # 35 句語意測試
```

## ESP32 端

1. 把 `firmware/voice_led/secrets.h.example` 複製成 `secrets.h`，填入 WiFi 帳密和 PC 的 IP。
2. 用 Arduino IDE 開啟 `voice_led.ino`，需要 FastLED 函式庫。開發板依晶片選擇，程式會自動套用對應的腳位：
   - ESP32-WROOM-32：**ESP32 Dev Module**
   - ESP32-S3：**ESP32S3 Dev Module**
3. 燒錄後開啟序列埠監控視窗（115200）。

### 接線

| INMP441 | ESP32（WROOM-32） | ESP32-S3 |
|---|---|---|
| VDD | 3.3V（不要接 5V） | 3.3V |
| GND | GND | GND |
| L/R | GND（輸出在左聲道） | GND |
| WS | GPIO 15 | GPIO 15 |
| SCK | GPIO 14 | GPIO 14 |
| SD | **GPIO 32** | **GPIO 13**（S3 沒有可用的 GPIO 32） |

LED：

- **ESP32-S3**：使用板載 WS2812，不用接線。預設是 DevKitC-1（WROOM-1 模組）的 GPIO 38；MINI-1 板要把 `LED_PIN` 改成 48。
- **ESP32（WROOM-32）**：沒有板載彩色 LED，要外接一種：
  - **WS2812 燈條（預設）**：DIN 接 GPIO 4，5V 接 VIN（或 5V），GND 接 GND。燈數在 `NUM_LEDS` 設定，預設 8。
  - **一般四腳 RGB LED**：把 `#else` 區塊裡的 `LED_TYPE` 改成 `LED_RGB`。R、G、B 各串一顆約 220Ω 電阻後接 GPIO 25、26、27。長腳接 GND 是共陰極；若長腳要接 3.3V（共陽極），把 `RGB_COMMON_ANODE` 改成 1。

GPIO 0 是板上的 BOOT 鍵，兩種板子都一樣。

每次錄音後，序列埠會印出音量峰值，可以用來檢查收音：

| peak | 意思 | 處理方式 |
|---|---|---|
| 0 | 沒收到聲音資料 | 檢查接線，L/R 要接 GND。仍是 0 時，把 `setupMic()` 裡的 `I2S_CHANNEL_FMT_ONLY_LEFT` 改成 `ONLY_RIGHT` |
| 低於約 300 | 太小聲 | 靠近一點說話，或把 `MIC_SHIFT` 減 1（放大 2 倍） |
| 32767 | 破音 | 把 `MIC_SHIFT` 加 1 |

| 燈號 | 意思 |
|---|---|
| 綠燈亮一下 | 開機完成，WiFi 已連線 |
| 紅燈恆亮 | 正在錄音，請說話 |
| 暗藍燈 | PC 處理中 |
| 白燈閃兩下 | 沒聽到聲音，或不是燈光指令 |
| 紅燈閃兩下 | WiFi、伺服器或麥克風有問題 |

## 網路

ESP32 和 PC 要在同一個網路，而且是 2.4 GHz。校園 WiFi 可能禁止裝置互連，展示時建議用手機熱點。

WSL 預設的 NAT 模式不接受區網連線，需要設定一次：

1. 在 Windows 的 `%USERPROFILE%\.wslconfig` 加入以下內容，再執行 `wsl --shutdown`：

   ```ini
   [wsl2]
   networkingMode=mirrored
   ```

2. 用系統管理員身分開啟 PowerShell，開放 TCP 5000：

   ```powershell
   New-NetFirewallHyperVRule -Name VoiceLED -DisplayName "Voice LED" -Direction Inbound -VMCreatorId '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}' -Protocol TCP -LocalPorts 5000 -Action Allow
   ```

還原方式：刪除 `.wslconfig` 裡的那一行並重新 `wsl --shutdown`，再執行 `Remove-NetFirewallHyperVRule -Name VoiceLED`。

## 通訊格式

同一條 TCP 連線，數值都是 little-endian：

- ESP32 → PC：`uint32` 資料長度，接著是 PCM（16 kHz、16-bit、單聲道）
- PC → ESP32：8 bytes

| byte | 0 | 1 | 2–4 | 5 | 6–7 |
|---|---|---|---|---|---|
| 內容 | status | effect | R、G、B | 亮度 0–255 | 效果週期（ms） |

- status：0 成功、1 沒聽到或不是指令、2 伺服器錯誤
- effect：0 恆亮、1 閃爍、2 呼吸、3 彩虹

## 已知限制

- 語意測試 35 句對 33 句。「我想看書」沒有調亮，「我昨天去看電影」會被誤認成燈光指令。
- 目前的燈光狀態記在 PC 上。ESP32 重新開機後燈是關的，但 PC 仍記得先前的顏色和亮度。
