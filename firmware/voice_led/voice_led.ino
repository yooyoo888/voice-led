// 語音語意控制 LED（ESP32 / ESP32-S3，依 Arduino IDE 選的開發板自動切換腳位）
// 按 BOOT 鍵 -> 錄 5 秒並即時傳給 PC -> 收到 8 bytes LED 指令 -> 改變燈光
//
// 狀態機：IDLE -> RECORD -> WAIT -> APPLY -> IDLE
//                   |         |
//                   +---------+--> FAIL -> IDLE

#include <WiFi.h>
#include <FastLED.h>
#include "driver/i2s.h"
#include "secrets.h"          // WIFI_SSID, WIFI_PASSWORD, SERVER_HOST

// ---------- 硬體設定 ----------
#define BUTTON_PIN   0        // 板上的 BOOT 鍵，按下為 LOW

// INMP441 麥克風：VDD 接 3.3V、GND 接 GND、L/R 接 GND（輸出在左聲道）
#define I2S_WS       15
#define I2S_SCK      14

// LED 種類：LED_WS2812（燈條或單顆 WS2812）或 LED_RGB（一般四腳 RGB LED，接三支腳）
#define LED_WS2812   1
#define LED_RGB      2

#if defined(CONFIG_IDF_TARGET_ESP32S3)
  // ESP32-S3：使用板載 WS2812
  #define I2S_SD     13
  #define LED_TYPE   LED_WS2812
  #define LED_PIN    38       // DevKitC-1（WROOM-1 模組）是 38；MINI-1 板改成 48
  #define NUM_LEDS   1
#else
  // ESP32（WROOM-32）：沒有板載彩色 LED，要外接
  #define I2S_SD     32
  #define LED_TYPE   LED_WS2812
  #define LED_PIN    4        // WS2812 的 DIN
  #define NUM_LEDS   8        // 燈條的燈數；設得比實際多沒關係
#endif

// LED_TYPE 改成 LED_RGB 時使用。每支腳串一顆約 220Ω 電阻
#define RGB_PIN_R    25
#define RGB_PIN_G    26
#define RGB_PIN_B    27
#define RGB_COMMON_ANODE 0    // 共陽極（長腳接 3.3V）設 1，共陰極（長腳接 GND）設 0

// ---------- 錄音設定 ----------
#define SAMPLE_RATE     16000
#define RECORD_SECONDS  5
#define CHUNK_SAMPLES   512
// INMP441 的 24-bit 資料放在 32-bit 的高位。右移 16 = 不放大，每少 1 放大 2 倍。
// 舊版錄音的人聲峰值約 -38 dBFS，右移 12（放大 16 倍）後約 -14 dBFS，還有約 13 dB 餘裕
// 錄音破音就加大，太小聲就減小
#define MIC_SHIFT       12

// ---------- 通訊設定 ----------
#define SERVER_PORT        5000
#define CONNECT_TIMEOUT_MS 3000
#define REPLY_TIMEOUT_MS   15000
#define FRAME_SIZE         8

enum State { ST_IDLE, ST_RECORD, ST_WAIT, ST_APPLY, ST_FAIL };
enum Effect { SOLID = 0, BLINK = 1, BREATHE = 2, RAINBOW = 3 };   // 編號要和 PC 端一致

struct LedCommand {
  uint8_t effect;
  CRGB color;
  uint8_t brightness;         // 0 = 關燈
  uint16_t periodMs;
};

CRGB leds[NUM_LEDS];
LedCommand led = { SOLID, CRGB::White, 0, 1500 };   // 目前的燈光狀態，開機時是關的
State state = ST_IDLE;
WiFiClient client;

uint8_t frame[FRAME_SIZE];
uint32_t samplesSent = 0;
uint32_t waitStart = 0;
int16_t micPeak = 0;          // 這次錄音的最大音量，印在序列埠方便檢查收音

// ==================== LED ====================

void setupLed() {
#if LED_TYPE == LED_RGB
  const uint8_t pins[3] = { RGB_PIN_R, RGB_PIN_G, RGB_PIN_B };
  for (uint8_t i = 0; i < 3; i++) {
  #if ESP_ARDUINO_VERSION_MAJOR >= 3
    ledcAttach(pins[i], 5000, 8);       // Arduino ESP32 3.x 的寫法
  #else
    ledcSetup(i, 5000, 8);              // Arduino ESP32 2.x 的寫法，通道 0-2
    ledcAttachPin(pins[i], i);
  #endif
  }
#else
  FastLED.addLeds<WS2812, LED_PIN, GRB>(leds, NUM_LEDS);
#endif
}

// 把 leds[] 的內容以指定亮度輸出到實際的 LED
void outputLeds(uint8_t brightness) {
#if LED_TYPE == LED_RGB
  const uint8_t pins[3] = { RGB_PIN_R, RGB_PIN_G, RGB_PIN_B };
  for (uint8_t i = 0; i < 3; i++) {
    uint8_t duty = scale8(leds[0][i], brightness);
    if (RGB_COMMON_ANODE) duty = 255 - duty;
  #if ESP_ARDUINO_VERSION_MAJOR >= 3
    ledcWrite(pins[i], duty);
  #else
    ledcWrite(i, duty);
  #endif
  }
#else
  FastLED.setBrightness(brightness);
  FastLED.show();
#endif
}

void showColor(CRGB color, uint8_t brightness) {
  fill_solid(leds, NUM_LEDS, color);
  outputLeds(brightness);
}

// 依照目前的燈光狀態畫出一格動畫，要一直重複呼叫
void updateLed() {
  static uint32_t lastDraw = 0;
  uint32_t now = millis();
  if (now - lastDraw < 20) return;      // 每秒 50 格
  lastDraw = now;

  uint32_t phase = now % led.periodMs;  // 目前在一個週期中的位置
  switch (led.effect) {
    case BLINK:
      showColor(led.color, phase < led.periodMs / 2 ? led.brightness : 0);
      break;
    case BREATHE: {
      uint8_t wave = cos8(phase * 256 / led.periodMs);
      showColor(led.color, scale8(led.brightness, wave));
      break;
    }
    case RAINBOW:
      fill_rainbow(leds, NUM_LEDS, phase * 256 / led.periodMs, 256 / NUM_LEDS);
      outputLeds(led.brightness);
      break;
    default:
      showColor(led.color, led.brightness);
  }
}

// 閃兩下提示：白色 = 聽不懂，紅色 = 連線或伺服器錯誤
void flashTwice(CRGB color) {
  for (int i = 0; i < 2; i++) {
    showColor(color, 60);
    delay(150);
    showColor(color, 0);
    delay(150);
  }
}

// ==================== 麥克風 ====================

void setupMic() {
  i2s_config_t config = {};
  config.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX);
  config.sample_rate = SAMPLE_RATE;
  config.bits_per_sample = I2S_BITS_PER_SAMPLE_32BIT;
  config.channel_format = I2S_CHANNEL_FMT_ONLY_LEFT;
  config.communication_format = I2S_COMM_FORMAT_STAND_I2S;
  config.intr_alloc_flags = ESP_INTR_FLAG_LEVEL1;
  config.dma_buf_count = 16;            // 約 0.5 秒緩衝，容許 WiFi 短暫停頓
  config.dma_buf_len = CHUNK_SAMPLES;

  i2s_pin_config_t pins = {};
  pins.mck_io_num = I2S_PIN_NO_CHANGE;
  pins.bck_io_num = I2S_SCK;
  pins.ws_io_num = I2S_WS;
  pins.data_out_num = I2S_PIN_NO_CHANGE;
  pins.data_in_num = I2S_SD;

  ESP_ERROR_CHECK(i2s_driver_install(I2S_NUM_0, &config, 0, NULL));
  ESP_ERROR_CHECK(i2s_set_pin(I2S_NUM_0, &pins));
  i2s_stop(I2S_NUM_0);                  // 需要錄音時才啟動
}

// 讀取一段聲音並轉成 16-bit，回傳取樣數
size_t readMic(int16_t *out) {
  static int32_t raw[CHUNK_SAMPLES];
  size_t bytesRead = 0;
  i2s_read(I2S_NUM_0, raw, sizeof(raw), &bytesRead, pdMS_TO_TICKS(500));
  size_t count = bytesRead / sizeof(int32_t);
  for (size_t i = 0; i < count; i++) {
    out[i] = (int16_t)constrain(raw[i] >> MIC_SHIFT, -32768, 32767);
  }
  return count;
}

// ==================== 狀態機 ====================

bool buttonPressed() {
  if (digitalRead(BUTTON_PIN) == HIGH) return false;
  delay(30);                            // 防彈跳
  return digitalRead(BUTTON_PIN) == LOW;
}

// 連上 PC、送出資料長度並啟動麥克風
bool startRecording() {
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("WiFi not connected");
    return false;
  }
  if (!client.connect(SERVER_HOST, SERVER_PORT, CONNECT_TIMEOUT_MS)) {
    Serial.println("Cannot connect to server");
    return false;
  }
  uint32_t totalBytes = (uint32_t)SAMPLE_RATE * RECORD_SECONDS * 2;   // ESP32 本身是 little-endian
  if (client.write((uint8_t *)&totalBytes, 4) != 4) return false;

  int16_t discard[CHUNK_SAMPLES];
  i2s_start(I2S_NUM_0);
  for (int i = 0; i < 20; i++) readMic(discard);   // 丟掉殘留資料與麥克風啟動雜音
  samplesSent = 0;
  micPeak = 0;
  return true;
}

State doIdle() {
  updateLed();
  if (!buttonPressed()) return ST_IDLE;
  if (!startRecording()) return ST_FAIL;
  Serial.println("Recording, please speak...");
  showColor(CRGB::Red, 40);             // 紅燈亮 = 正在錄音，請說話
  return ST_RECORD;
}

State doRecord() {
  static int16_t pcm[CHUNK_SAMPLES];
  const uint32_t total = (uint32_t)SAMPLE_RATE * RECORD_SECONDS;

  size_t count = readMic(pcm);
  if (count == 0) {
    Serial.println("Microphone has no data");
    return ST_FAIL;
  }
  count = min((uint32_t)count, total - samplesSent);
  for (size_t i = 0; i < count; i++) {
    micPeak = max(micPeak, (int16_t)(pcm[i] == -32768 ? 32767 : abs(pcm[i])));
  }
  if (client.write((uint8_t *)pcm, count * 2) != count * 2) {
    Serial.println("Send failed");
    return ST_FAIL;
  }
  samplesSent += count;
  if (samplesSent < total) return ST_RECORD;

  i2s_stop(I2S_NUM_0);
  // 峰值參考：0 = 麥克風沒資料（檢查接線與 L/R），低於 300 = 太小聲，32767 = 破音
  Serial.printf("Recording done, peak = %d (%.0f dBFS), waiting for result...\n",
                micPeak, 20 * log10f(max((int)micPeak, 1) / 32768.0f));
  showColor(CRGB::Blue, 20);            // 暗藍燈 = PC 處理中
  waitStart = millis();
  return ST_WAIT;
}

State doWait() {
  if (client.available() >= FRAME_SIZE) {
    client.read(frame, FRAME_SIZE);
    Serial.printf("Reply after %lu ms\n", (unsigned long)(millis() - waitStart));
    return ST_APPLY;
  }
  if (!client.connected() || millis() - waitStart > REPLY_TIMEOUT_MS) {
    Serial.println("No reply from server");
    return ST_FAIL;
  }
  delay(5);
  return ST_WAIT;
}

State doApply() {
  client.stop();
  uint8_t status = frame[0];
  Serial.printf("status=%u effect=%u rgb=(%u,%u,%u) brightness=%u period=%u\n",
                status, frame[1], frame[2], frame[3], frame[4], frame[5],
                frame[6] | (frame[7] << 8));
  if (status == 1) {
    flashTwice(CRGB::White);
  } else if (status != 0) {
    flashTwice(CRGB::Red);
  } else {
    led.effect = frame[1];
    led.color = CRGB(frame[2], frame[3], frame[4]);
    led.brightness = frame[5];
    led.periodMs = max(100, frame[6] | (frame[7] << 8));
  }
  return ST_IDLE;                          // 失敗時 led 沒有改變，會恢復原本的燈光
}

State doFail() {
  i2s_stop(I2S_NUM_0);
  client.stop();
  flashTwice(CRGB::Red);
  return ST_IDLE;
}

void setup() {
  Serial.begin(115200);
  pinMode(BUTTON_PIN, INPUT_PULLUP);
  setupLed();
  showColor(CRGB::Black, 0);
  setupMic();

  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  Serial.print("Connecting WiFi");
  for (int i = 0; i < 40 && WiFi.status() != WL_CONNECTED; i++) {
    delay(500);
    Serial.print(".");
  }
  if (WiFi.status() == WL_CONNECTED) {
    Serial.println("\nWiFi connected, IP = " + WiFi.localIP().toString());
    showColor(CRGB::Green, 40);         // 綠燈一下 = 準備完成
    delay(500);
  } else {
    Serial.println("\nWiFi failed, will keep retrying");
    flashTwice(CRGB::Red);
  }
}

void loop() {
  switch (state) {
    case ST_IDLE:   state = doIdle();   break;
    case ST_RECORD: state = doRecord(); break;
    case ST_WAIT:   state = doWait();   break;
    case ST_APPLY:  state = doApply();  break;
    case ST_FAIL:   state = doFail();   break;
  }
}
