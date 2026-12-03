/*
 * Cyber clock —— DeepSeek Harness 状态显示器固件
 * 硬件: Wemos D1 mini (ESP8266) + 8x32 WS2812B (AWTRIX 2.x 载板 / PXBOOM 8.32)
 *
 * 两套模式:
 *   PRICE  —— 显示币价（默认，行情来自 Binance，60s 刷新）
 *   TEXT   —— 显示推送来的任意文字（滚动），用于 Agent 状态/审批提醒
 *
 * HTTP API（给 Mac 上的 statusd 用）:
 *   GET /say?text=APPROVE%20bash&color=FFC800&dur=0   推送文字，dur=0 表示常驻
 *   GET /clear                                         回到 PRICE 模式
 *   GET /mode?m=price|text                             手动切模式
 *   GET /status                                        当前状态 JSON
 *   GET /                                              配置页（引脚/币种/亮度/走线）
 *   POST /update                                       固件上传（免密 OTA）
 *
 * 烧写: ./flash-clock.sh   （或 curl -F "update=@firmware.bin" http://192.168.1.98/update）
 */

#include <Arduino.h>
#include <ESP8266WiFi.h>
#include <ESP8266WebServer.h>
#include <ESP8266HTTPClient.h>
#include <EEPROM.h>
#include <WiFiManager.h>
#include <FastLED.h>
#include <ArduinoOTA.h>
#include <Updater.h>
#include <time.h>

// ---------------- 屏幕 ----------------
#define MATRIX_W 32
#define MATRIX_H 8
#define LED_COUNT (MATRIX_W * MATRIX_H)
CRGB leds[LED_COUNT];

// ---------------- 配置 ----------------
struct Config {
  uint32_t magic;
  uint8_t  pinIndex;     // 0..8 -> D0..D8
  uint8_t  brightness;
  uint8_t  zigzag;
  uint8_t  flip;
  uint8_t  order;        // 0=GRB  1=RGB
  uint8_t  map;          // 0=逐行(y*32+x)  1=逐列(x*8+y)
  uint8_t  test;         // 0=正常  1..9=校准图案
  uint8_t  clk;          // 时钟配色：0=固定蓝 1=彩虹流动 2=按小时 3=横向渐变
  char     coin[16];          // 城市代码（天气）
};
Config cfg;
#define CFG_MAGIC 0xC1CC0C4FUL   // v5: 时钟配色模式

const uint8_t PIN_MAP[9]  = {16, 5, 4, 0, 2, 14, 12, 13, 15};
const char*   PIN_NAME[9] = {"D0","D1","D2","D3","D4","D5","D6","D7","D8"};

ESP8266WebServer server(80);

// ---------------- 状态 ----------------
enum Mode { MODE_CLOCK, MODE_TEXT, MODE_HOLD };
Mode mode = MODE_CLOCK;

String   priceStr  = "----";
float    changePct = 0.0f;
bool     haveData  = false;
uint32_t lastFetch = 0;
const uint32_t FETCH_MS = 60000;
int16_t  scrollX   = MATRIX_W;

String   msgText   = "HELLO";
CRGB     msgColor  = CRGB(0, 200, 255);
uint32_t msgUntil  = 0;          // 0 = 常驻
int16_t  msgScroll = MATRIX_W;
uint32_t msgBlink  = 0;
bool     msgBlinkOn = true;

// ---------------- 5x7 字体 (ASCII 32..90, 列优先, bit0=顶行) ----------------
static const uint8_t FONT5X7[59][5] = {
  {0x00,0x00,0x00,0x00,0x00}, // ' '
  {0x00,0x00,0x5F,0x00,0x00}, // !
  {0x00,0x07,0x00,0x07,0x00}, // "
  {0x14,0x7F,0x14,0x7F,0x14}, // #
  {0x24,0x2A,0x7F,0x2A,0x12}, // $
  {0x23,0x13,0x08,0x64,0x62}, // %
  {0x36,0x49,0x55,0x22,0x50}, // &
  {0x00,0x05,0x03,0x00,0x00}, // '
  {0x00,0x1C,0x22,0x41,0x00}, // (
  {0x00,0x41,0x22,0x1C,0x00}, // )
  {0x08,0x2A,0x1C,0x2A,0x08}, // *
  {0x08,0x08,0x3E,0x08,0x08}, // +
  {0x00,0x50,0x30,0x00,0x00}, // ,
  {0x08,0x08,0x08,0x08,0x08}, // -
  {0x00,0x60,0x60,0x00,0x00}, // .
  {0x20,0x10,0x08,0x04,0x02}, // /
  {0x3E,0x51,0x49,0x45,0x3E}, // 0
  {0x00,0x42,0x7F,0x40,0x00}, // 1
  {0x42,0x61,0x51,0x49,0x46}, // 2
  {0x21,0x41,0x45,0x4B,0x31}, // 3
  {0x18,0x14,0x12,0x7F,0x10}, // 4
  {0x27,0x45,0x45,0x45,0x39}, // 5
  {0x3C,0x4A,0x49,0x49,0x30}, // 6
  {0x01,0x71,0x09,0x05,0x03}, // 7
  {0x36,0x49,0x49,0x49,0x36}, // 8
  {0x06,0x49,0x49,0x29,0x1E}, // 9
  {0x00,0x36,0x36,0x00,0x00}, // :
  {0x00,0x56,0x36,0x00,0x00}, // ;
  {0x08,0x14,0x22,0x41,0x00}, // <
  {0x14,0x14,0x14,0x14,0x14}, // =
  {0x00,0x41,0x22,0x14,0x08}, // >
  {0x02,0x01,0x51,0x09,0x06}, // ?
  {0x32,0x49,0x79,0x41,0x3E}, // @
  {0x7E,0x11,0x11,0x11,0x7E}, // A
  {0x7F,0x49,0x49,0x49,0x36}, // B
  {0x3E,0x41,0x41,0x41,0x22}, // C
  {0x7F,0x41,0x41,0x22,0x1C}, // D
  {0x7F,0x49,0x49,0x49,0x41}, // E
  {0x7F,0x09,0x09,0x09,0x01}, // F
  {0x3E,0x41,0x49,0x49,0x7A}, // G
  {0x7F,0x08,0x08,0x08,0x7F}, // H
  {0x00,0x41,0x7F,0x41,0x00}, // I
  {0x20,0x40,0x41,0x3F,0x01}, // J
  {0x7F,0x08,0x14,0x22,0x41}, // K
  {0x7F,0x40,0x40,0x40,0x40}, // L
  {0x7F,0x02,0x0C,0x02,0x7F}, // M
  {0x7F,0x04,0x08,0x10,0x7F}, // N
  {0x3E,0x41,0x41,0x41,0x3E}, // O
  {0x7F,0x09,0x09,0x09,0x06}, // P
  {0x3E,0x41,0x51,0x21,0x5E}, // Q
  {0x7F,0x09,0x19,0x29,0x46}, // R
  {0x46,0x49,0x49,0x49,0x31}, // S
  {0x01,0x01,0x7F,0x01,0x01}, // T
  {0x3F,0x40,0x40,0x40,0x3F}, // U
  {0x1F,0x20,0x40,0x20,0x1F}, // V
  {0x3F,0x40,0x38,0x40,0x3F}, // W
  {0x63,0x14,0x08,0x14,0x63}, // X
  {0x07,0x08,0x70,0x08,0x07}, // Y
  {0x61,0x51,0x49,0x45,0x43}, // Z
};

int glyphIndex(char c) {
  if (c >= 'a' && c <= 'z') c -= 32;
  if (c < 32 || c > 90) return 0;
  return c - 32;
}

int textWidth(const String& s) { return s.length() * 6 - 1; }

// ---------------- 坐标 ----------------
uint16_t xy(uint8_t x, uint8_t y) {
  if (cfg.flip) x = MATRIX_W - 1 - x;
  uint8_t yy = (cfg.zigzag && (x & 1)) ? (MATRIX_H - 1 - y) : y;
  if (cfg.map == 1) return (uint16_t)x * MATRIX_H + yy;   // 列优先（本机面板）
  return (uint16_t)yy * MATRIX_W + x;                     // 逐行
}

void drawPixelSafe(int16_t x, int16_t y, CRGB c) {
  if (x < 0 || x >= MATRIX_W || y < 0 || y >= MATRIX_H) return;
  leds[xy((uint8_t)x, (uint8_t)y)] = c;
}
void drawChar(char ch, int16_t x0, CRGB c) {
  int gi = glyphIndex(ch);
  for (uint8_t col = 0; col < 5; col++) {
    uint8_t bits = FONT5X7[gi][col];
    for (uint8_t row = 0; row < 7; row++)
      if (bits & (1 << row)) drawPixelSafe(x0 + col, row, c);
  }
}
// 时钟配色：按模式算出某一像素的颜色
CRGB clockColorAt(int16_t x, int16_t y) {
  switch (cfg.clk) {
    case 1:                                   // 彩虹流动
      return CHSV((uint8_t)(millis() / 120), 220, 255);
    case 2: {                                 // 按小时
      time_t now = time(nullptr);
      struct tm t; localtime_r(&now, &t);
      uint8_t h = (t.tm_year > 100) ? (uint8_t)((t.tm_hour * 255) / 24) : 140;
      return CHSV(h, 210, 255);
    }
    case 3:                                   // 横向渐变
      return CHSV((uint8_t)(x * 7), 210, 255);
    default:                                  // 固定蓝
      return CRGB(0, 150, 255);
  }
}

// 用"逐像素配色"画一串字符（时钟专用）
void drawTextStyled(const String& str, int16_t x0, int16_t y0) {
  int16_t x = x0;
  for (uint16_t i = 0; i < str.length(); i++) {
    int gi = glyphIndex(str[i]);
    for (uint8_t col = 0; col < 5; col++) {
      uint8_t bits = FONT5X7[gi][col];
      for (uint8_t row = 0; row < 7; row++)
        if (bits & (1 << row))
          drawPixelSafe(x + col, y0 + row, clockColorAt(x + col, y0 + row));
    }
    x += 6;
  }
}

void drawText(const String& s, int16_t x0, CRGB c) {
  int16_t x = x0;
  for (uint16_t i = 0; i < s.length(); i++) { drawChar(s[i], x, c); x += 6; }
}

// ---------------- 行情 ----------------
String trimPrice(double v) {
  char buf[24];
  if (v >= 1000)     snprintf(buf, sizeof(buf), "%.0f", v);
  else if (v >= 100) snprintf(buf, sizeof(buf), "%.1f", v);
  else               snprintf(buf, sizeof(buf), "%.2f", v);
  String s(buf), out;
  int dot = s.indexOf('.');
  String ip = (dot < 0) ? s : s.substring(0, dot);
  String fp = (dot < 0) ? "" : s.substring(dot);
  int n = ip.length();
  for (int i = 0; i < n; i++) {
    out += ip[i];
    if ((n - i - 1) % 3 == 0 && i != n - 1) out += ',';
  }
  return out + fp;
}


// 裸 HTTP 抓取（腾讯接口对 chunked/UA 敏感，自己拼请求最稳）
String httpGetRaw(const String& host, const String& path, int& codeOut,
                  const String& referer = "") {
  codeOut = 0;
  WiFiClient c;
  if (!c.connect(host.c_str(), 80)) return "";
  String req = String("GET ") + path + " HTTP/1.1\r\nHost: " + host +
               "\r\nUser-Agent: ESP8266\r\nConnection: close\r\n";
  if (referer.length()) req += "Referer: " + referer + "\r\n";
  req += "\r\n";
  c.print(req);
  uint32_t t0 = millis();
  while (!c.available() && millis() - t0 < 4000) delay(10);
  String resp;
  t0 = millis();
  while (millis() - t0 < 5000) {
    while (c.available()) { resp += (char)c.read(); t0 = millis(); }
    if (!c.connected() && !c.available()) break;
    delay(5);
  }
  c.stop();
  int sp = resp.indexOf(' ');
  if (sp > 0) codeOut = resp.substring(sp + 1, sp + 4).toInt();
  return resp;
}

bool fetchPrice() {
  if (WiFi.status() != WL_CONNECTED) return false;
  String code = String(cfg.coin);
  code.trim();
  if (!code.length()) code = "hf_BTC";

  double last = 0, prev = 0;
  int st = 0;

  if (code.startsWith("hf_") || code.startsWith("fx_") || code.startsWith("gb_")) {
    // ---- 新浪外盘：hf_BTC（比特币现货）、hf_GC（纽约金）、fx_sbtcusd 等 ----
    String resp = httpGetRaw("hq.sinajs.cn", "/list=" + code, st,
                             "https://finance.sina.com.cn");
    if (st != 200 || !resp.length()) { haveData = false; return false; }
    int a = resp.indexOf('"');
    int b = resp.indexOf('"', a + 1);
    if (a < 0 || b < 0) { haveData = false; return false; }
    String body = resp.substring(a + 1, b);

    String f[16];
    int n = 0, from = 0;
    while (n < 16) {
      int p = body.indexOf(',', from);
      if (p < 0) { f[n++] = body.substring(from); break; }
      f[n++] = body.substring(from, p);
      from = p + 1;
    }
    if (n < 8) { haveData = false; return false; }
    last = f[0].toFloat();
    prev = f[7].toFloat();
  } else {
    // ---- 腾讯：usBTC / hkHSI / sh000001 …… ----
    String resp = httpGetRaw("qt.gtimg.cn", "/q=" + code, st);
    if (st != 200 || !resp.length()) { haveData = false; return false; }
    int a = resp.indexOf('"');
    int b = resp.indexOf('"', a + 1);
    if (a < 0 || b < 0) { haveData = false; return false; }
    String body = resp.substring(a + 1, b);

    String f[40];
    int n = 0, from = 0;
    while (n < 40) {
      int p = body.indexOf('~', from);
      if (p < 0) { f[n++] = body.substring(from); break; }
      f[n++] = body.substring(from, p);
      from = p + 1;
    }
    if (n < 4) { haveData = false; return false; }
    last = f[3].toFloat();
    if (n > 4) prev = f[4].toFloat();          // 昨收
  }

  if (last <= 0) { haveData = false; return false; }

  priceStr = trimPrice(last);
  if (textWidth(priceStr) > MATRIX_W) {          // 太宽就只留整数部分
    int dot = priceStr.indexOf('.');
    if (dot > 0) priceStr = priceStr.substring(0, dot);
  }
  changePct = (prev > 0) ? ((last - prev) / prev * 100.0f) : 0.0f;
  haveData = true;
  scrollX = MATRIX_W;
  Serial.printf("[quote] %s = %s (%.2f%%)\n", code.c_str(), priceStr.c_str(), changePct);
  return true;
}


// ---------------- 天气时钟（默认画面） ----------------
uint8_t  wxIcon = 0;           // 0=未知 1=晴 2=多云 3=阴 4=雨 5=雷 6=雪 7=雾霾
String   wxText = "";
float    wxTemp = 0;
bool     wxHave = false;
uint32_t lastWx = 0;
const uint32_t WX_MS = 1800000UL;   // 30 分钟

// 8x8 图标，bit7 = 最左
// 7 宽 x 8 高图标（bit6 = 最左）；WX_ACC 为"高亮部分"（太阳/闪电/雨点）
static const uint8_t WX_BMP[8][8] = {
  // 0 未知
  {0b0111100,0b1000010,0b0000010,0b0001100,0b0001000,0b0000000,0b0001000,0b0000000},
  // 1 晴
  {0b0001000,0b0101010,0b0011100,0b1110111,0b0011100,0b0101010,0b0001000,0b0000000},
  // 2 多云：云为主体（太阳在 WX_ACC）
  {0b0000000,0b0000000,0b0000110,0b0001111,0b1111111,0b1111111,0b0111110,0b0000000},
  // 3 阴
  {0b0000000,0b0011000,0b0111100,0b1111110,0b1111111,0b0111110,0b0000000,0b0000000},
  // 4 雨：云 + 雨点
  {0b0011000,0b0111100,0b1111110,0b1111111,0b0111110,0b0000000,0b0000000,0b0000000},
  // 5 雷：云 + 闪电
  {0b0011000,0b0111100,0b1111110,0b1111111,0b0111110,0b0000000,0b0000000,0b0000000},
  // 6 雪：雪花
  {0b0001000,0b0101010,0b0011100,0b1111111,0b0011100,0b0101010,0b0001000,0b0000000},
  // 7 雾霾：横纹
  {0b0000000,0b1111111,0b0000000,0b0111110,0b0000000,0b1111111,0b0000000,0b0000000},
};
static const uint8_t WX_ACC[8][8] = {
  {},                                                                          // 0
  {},                                                                          // 1 晴（全暖色）
  {0b0110000,0b1111000,0b0110000,0b0000000,0b0000000,0b0000000,0b0000000,0},   // 2 多云的太阳
  {},                                                                          // 3
  {0,0,0,0,0,0b0101010,0b1010100,0b0000000},                                   // 4 雨点
  {0,0,0,0,0b0010000,0b0100000,0b0010000,0b0100000},                           // 5 闪电
  {},                                                                          // 6
  {},                                                                          // 7
};

void box(int16_t x, int16_t y, int16_t w, int16_t h, CRGB c) {
  for (int16_t i = 0; i < w; i++)
    for (int16_t j = 0; j < h; j++)
      drawPixelSafe(x + i, y + j, c);
}

// 用形状拼图标：7 列 x 8 行，比手抠位图好读
void drawIcon7(uint8_t idx, int16_t x0, int16_t y0, CRGB base, CRGB acc) {
  switch (idx) {
    case 1:  // 晴：中间太阳 + 四向光线
      box(x0 + 2, y0 + 2, 3, 3, acc);
      box(x0 + 3, y0 + 0, 1, 1, acc);
      box(x0 + 3, y0 + 6, 1, 1, acc);
      box(x0 + 0, y0 + 3, 1, 1, acc);
      box(x0 + 6, y0 + 3, 1, 1, acc);
      break;
    case 2:  // 多云：左上小太阳 + 下方云朵（有轮廓，不是方块）
      box(x0 + 0, y0 + 0, 3, 3, acc);      // 太阳
      box(x0 + 3, y0 + 1, 1, 1, acc);      // 光线
      box(x0 + 1, y0 + 3, 1, 1, acc);      // 光线
      box(x0 + 2, y0 + 4, 1, 1, acc);      // 云顶的暖色余晖
      box(x0 + 2, y0 + 4, 5, 1, base);     // 云：上沿窄
      box(x0 + 1, y0 + 5, 6, 1, base);
      box(x0 + 0, y0 + 6, 7, 2, base);     // 云：下沿宽
      break;
    case 3:  // 阴：厚云
      box(x0 + 1, y0 + 3, 6, 4, base);
      box(x0 + 2, y0 + 2, 3, 1, base);
      break;
    case 4:  // 雨：云 + 雨点
      box(x0 + 0, y0 + 1, 7, 4, base);
      box(x0 + 1, y0 + 6, 1, 1, acc);
      box(x0 + 3, y0 + 6, 1, 1, acc);
      box(x0 + 5, y0 + 6, 1, 1, acc);
      break;
    case 5:  // 雷：云 + 闪电
      box(x0 + 0, y0 + 1, 7, 4, base);
      box(x0 + 3, y0 + 5, 2, 1, acc);
      box(x0 + 2, y0 + 6, 2, 1, acc);
      box(x0 + 3, y0 + 6, 1, 1, acc);
      break;
    case 6:  // 雪：雪花
      box(x0 + 3, y0 + 1, 1, 6, acc);
      box(x0 + 1, y0 + 2, 1, 1, acc);
      box(x0 + 5, y0 + 2, 1, 1, acc);
      box(x0 + 1, y0 + 5, 1, 1, acc);
      box(x0 + 5, y0 + 5, 1, 1, acc);
      box(x0 + 2, y0 + 3, 3, 1, acc);
      break;
    case 7:  // 雾霾：三条横线
      box(x0 + 0, y0 + 1, 7, 1, acc);
      box(x0 + 1, y0 + 3, 5, 1, base);
      box(x0 + 0, y0 + 5, 7, 1, acc);
      break;
    default: // 未知
      box(x0 + 2, y0 + 2, 3, 3, base);
      break;
  }
}

// 4x7 大号数字（行存，bit3 = 最左），字符间距 5
static const uint8_t F4X7[11][7] = {
  {0b0110,0b1001,0b1001,0b1001,0b1001,0b1001,0b0110}, // 0
  {0b0010,0b0110,0b0010,0b0010,0b0010,0b0010,0b0111}, // 1
  {0b1110,0b0001,0b0001,0b0110,0b1000,0b1000,0b1111}, // 2
  {0b1110,0b0001,0b0001,0b0110,0b0001,0b0001,0b1110}, // 3
  {0b0010,0b0110,0b1010,0b1010,0b1111,0b0010,0b0010}, // 4
  {0b1111,0b1000,0b1110,0b0001,0b0001,0b1001,0b0110}, // 5
  {0b0110,0b1000,0b1000,0b1110,0b1001,0b1001,0b0110}, // 6
  {0b1111,0b0001,0b0010,0b0100,0b0100,0b0100,0b0100}, // 7
  {0b0110,0b1001,0b1001,0b0110,0b1001,0b1001,0b0110}, // 8
  {0b0110,0b1001,0b1001,0b0111,0b0001,0b0001,0b0110}, // 9
  {0b0000,0b0110,0b0110,0b0000,0b0110,0b0110,0b0000}, // :
};

void drawTimeBig(int16_t x0, int16_t y0, CRGB c) {
  time_t now = time(nullptr);
  struct tm t;
  localtime_r(&now, &t);
  char buf[8];
  if (t.tm_year > 100) snprintf(buf, sizeof(buf), "%02d:%02d", t.tm_hour, t.tm_min);
  else                 snprintf(buf, sizeof(buf), "--:--");

  int16_t x = x0;
  for (char* p = buf; *p; p++) {
    int gi = (*p == ':') ? 10 : (*p - '0');
    if (gi < 0 || gi > 10) gi = 10;
    for (uint8_t row = 0; row < 7; row++) {
      uint8_t bits = F4X7[gi][row];
      for (uint8_t col = 0; col < 4; col++)
        if (bits & (0b1000 >> col)) drawPixelSafe(x + col, y0 + row, c);
    }
    x += 5;
  }
}

uint8_t wxIconFor(const String& t) {
  if (t.indexOf("雷") >= 0) return 5;
  if (t.indexOf("雪") >= 0) return 6;
  if (t.indexOf("雨") >= 0) return 4;
  if (t.indexOf("雾") >= 0 || t.indexOf("霾") >= 0 || t.indexOf("沙") >= 0) return 7;
  if (t.indexOf("阴") >= 0) return 3;
  if (t.indexOf("云") >= 0) return 2;
  if (t.indexOf("晴") >= 0) return 1;
  return 0;
}

bool fetchWeather() {
  if (WiFi.status() != WL_CONNECTED) return false;
  String city = String(cfg.coin);           // 复用配置字段：城市代码，默认 101280101 广州
  city.trim();
  if (!city.length()) city = "101280101";

  int st = 0;
  String resp = httpGetRaw("t.weather.sojson.com", "/api/weather/city/" + city, st);
  if (st != 200 || !resp.length()) { wxHave = false; return false; }

  int t = resp.indexOf("\"type\":\"");
  String type = "";
  if (t > 0) {
    t += 8;
    int e = resp.indexOf('"', t);
    if (e > t) type = resp.substring(t, e);
  }
  int w = resp.indexOf("\"wendu\":\"");
  float temp = 0;
  if (w > 0) {
    w += 9;
    int e = resp.indexOf('"', w);
    if (e > w) temp = resp.substring(w, e).toFloat();
  }

  wxText = type;
  wxTemp = temp;
  wxIcon = wxIconFor(type);
  wxHave = true;
  Serial.printf("[wx] %s %.1fC icon=%u\n", wxText.c_str(), wxTemp, wxIcon);
  return true;
}

// ---------------- 状态呼吸点 ----------------
#define DOT_SLOTS 8
bool     dotOn[DOT_SLOTS]     = {false};
CRGB     dotColor[DOT_SLOTS];
uint8_t  dotPeriod[DOT_SLOTS] = {12, 12, 12, 12, 12, 12, 12, 12};
bool     dotBlink[DOT_SLOTS]  = {false};   // true = 硬闪（审批用），false = 呼吸
uint32_t dotUntil[DOT_SLOTS]  = {0};

// ---------------- 渲染 ----------------
void paintTest(uint8_t pnum) {
  fill_solid(leds, LED_COUNT, CRGB::Black);
  switch (pnum) {
    case 1: for (int x = 0; x < MATRIX_W; x++) leds[xy(x, 0)] = CRGB(140); break;
    case 2: for (int y = 0; y < MATRIX_H; y++) leds[xy(0, y)] = CRGB(140); break;
    case 3: leds[xy(0,0)] = CRGB(160,0,0);
            leds[xy(MATRIX_W-1,0)] = CRGB(0,160,0);
            leds[xy(0,MATRIX_H-1)] = CRGB(0,0,160);
            leds[xy(MATRIX_W-1,MATRIX_H-1)] = CRGB(160); break;
    case 4: drawText("1234", 2, CRGB(0, 160, 255)); break;
    case 5: for (int i = 0; i < LED_COUNT; i++) leds[i] = CRGB(0, 60, 0); break;
    case 7: for (int x = 0; x < MATRIX_W; x++) leds[xy(x, x % MATRIX_H)] = CRGB(0, 160, 60); break;  // 对角线
    case 8: for (int x = 0; x < MATRIX_W; x++) leds[xy(x, 0)] = CRGB(160, 0, 0);                        // 顶行红
            for (int x = 0; x < MATRIX_W; x++) leds[xy(x, MATRIX_H-1)] = CRGB(0, 0, 160); break;        // 底行蓝
    case 6: for (int x = 0; x < MATRIX_W; x++) leds[xy(x, 0)] = CRGB(120);
            for (int y = 0; y < MATRIX_H; y++) leds[xy(0, y)] = CRGB(0,0,120); break;
    default: break;
  }
}

void render() {
  if (cfg.test) { paintTest(cfg.test); FastLED.show(); return; }
  if (mode == MODE_HOLD) { FastLED.show(); return; }
  fill_solid(leds, LED_COUNT, CRGB::Black);   // 整帧清屏：滚动要清晰，不留拖尾

  bool textMode = (mode == MODE_TEXT) && (msgUntil == 0 || (int32_t)(msgUntil - millis()) > 0);
  if (mode == MODE_TEXT && msgUntil && (int32_t)(msgUntil - millis()) <= 0) mode = MODE_CLOCK;

  if (textMode) {
    // 审批类提醒闪烁
    if (msgBlinkOn == false) { FastLED.show(); return; }
    int w = textWidth(msgText);
    if (w <= MATRIX_W) drawText(msgText, (MATRIX_W - w) / 2, msgColor);
    else {
      drawText(msgText, msgScroll, msgColor);
      msgScroll--;
      if (msgScroll < -w) msgScroll = MATRIX_W;
    }
  } else {
    // 默认画面：满宽大号时钟（5x7 字形，字距 6），状态点占最右一列
    time_t now = time(nullptr);
    struct tm t;
    localtime_r(&now, &t);
    char tb[8];
    if (t.tm_year > 100) snprintf(tb, sizeof(tb), "%02d:%02d", t.tm_hour, t.tm_min);
    else                 snprintf(tb, sizeof(tb), "--:--");
    int w = textWidth(tb);                     // 5 字符 = 29px
    int16_t x0 = (MATRIX_W - 1 - w) / 2;       // 留出第 31 列给状态点
    if (x0 < 0) x0 = 0;
    drawTextStyled(String(tb), x0, 0);
  }

  // 状态点：最右一列，第 1 个任务占最上面那颗，依次向下
  for (uint8_t i = 0; i < DOT_SLOTS; i++) {
    if (!dotOn[i]) continue;
    if (dotUntil[i] && millis() > dotUntil[i]) { dotOn[i] = false; continue; }
    float ph = (float)(millis() % (dotPeriod[i] * 100UL)) / (float)(dotPeriod[i] * 100UL);
    float b;
    if (dotBlink[i]) b = (ph < 0.5f) ? 1.0f : 0.04f;                 // 硬闪：亮/灭
    else             b = 0.15f + 0.85f * (0.5f + 0.5f * sinf(ph * 6.2831853f));
    CRGB c = dotColor[i];
    c.nscale8_video((uint8_t)(b * 255));
    drawPixelSafe(31, i, c);
  }
  FastLED.show();
}

// ---------------- 配置存取 ----------------
// 配置存 EEPROM 偏移 1024（WiFiManager 用 0 号区，绝不重叠）
#define CFG_OFFSET 1024
#define CFG_SIZE   2048

void saveConfig() {
  EEPROM.begin(CFG_SIZE);
  EEPROM.put(CFG_OFFSET, cfg);
  EEPROM.commit();
  EEPROM.end();
}

void loadConfig() {
  EEPROM.begin(CFG_SIZE);
  EEPROM.get(CFG_OFFSET, cfg);
  EEPROM.end();

  if (cfg.magic != CFG_MAGIC) {
    cfg.magic      = CFG_MAGIC;
    cfg.pinIndex   = 2;            // D2 = GPIO4（AWTRIX 惯例）
    cfg.brightness = 120;
    cfg.zigzag     = 1;   // 蛇形（本机面板必须）
    cfg.flip       = 0;
    cfg.order      = 0;   // 0=GRB（本机面板必须）
    cfg.map        = 1;   // 1=逐列
    cfg.clk        = 1;   // 1=彩虹流动
    strncpy(cfg.coin, "101280101", sizeof(cfg.coin));   // 广州市（天气城市代码）
    saveConfig();
  }
  if (!cfg.brightness)         cfg.brightness = 120;
  if (cfg.pinIndex > 8)        cfg.pinIndex   = 2;
  cfg.coin[sizeof(cfg.coin) - 1] = 0;
  if (strcmp(cfg.coin, "USBTC") == 0) strcpy(cfg.coin, "usBTC");
}

// ---------------- 网页 ----------------
String htmlPage() {
  String pinOpts;
  for (uint8_t i = 0; i < 9; i++) {
    pinOpts += "<option value='" + String(i) + "'";
    if (i == cfg.pinIndex) pinOpts += " selected";
    pinOpts += ">" + String(PIN_NAME[i]) + "</option>";
  }
  String h = F("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
    "<title>Cyber clock</title><style>body{font:15px/1.6 -apple-system,sans-serif;max-width:520px;margin:24px auto;padding:0 16px}"
    "input,select{width:100%;padding:8px;margin:4px 0 14px;box-sizing:border-box;font-size:15px}"
    "button{width:100%;padding:11px;font-size:16px;background:#111;color:#fff;border:0;border-radius:6px}"
    "code{background:#f2f2f2;padding:2px 5px;border-radius:3px}</style><h2>Cyber clock</h2><p>");
  h += "SSID <code>" + WiFi.SSID() + "</code> · IP <code>" + WiFi.localIP().toString() + "</code></p>";
  h += F("<form method='POST' action='/save'><label>数据引脚 (DIN)</label><select name='pin'>") + pinOpts + F("</select>");
  h += F("<label>城市代码（如 101280101 广州 / 101010100 北京 / 101280601 深圳）</label><input name='coin' value='") + String(cfg.coin) + F("'>");
  h += F("<label>亮度 1-255</label><input name='bri' type='number' min='1' max='255' value='") + String(cfg.brightness) + F("'>");
  h += F("<label>走线</label><select name='zig'><option value='1'");
  if (cfg.zigzag) h += F(" selected");
  h += F(">蛇形</option><option value='0'");
  if (!cfg.zigzag) h += F(" selected");
  h += F(">直排</option></select><label>水平翻转</label><select name='flip'><option value='0'");
  if (!cfg.flip) h += F(" selected");
  h += F(">否</option><option value='1'");
  if (cfg.flip) h += F(" selected");
  h += F(">是</option></select><button>保存并重启</button></form>");
  h += F("<p>推送文字：<code>/say?text=APPROVE&amp;color=FFC800&amp;dur=0</code><br>"
         "回行情：<code>/clear</code> · 状态：<code>/status</code> · 重配网：<code>/reset</code></p>");
  return h;
}

void setupServer() {
  server.on("/", []() { server.send(200, "text/html; charset=utf-8", htmlPage()); });

  server.on("/say", []() {
    if (cfg.test) { cfg.test = 0; saveConfig(); }
    if (server.hasArg("text")) {
      msgText = server.arg("text");
      msgText.trim();
      if (!msgText.length()) msgText = " ";
      if (msgText.length() > 96) msgText = msgText.substring(0, 96);
    }
    if (server.hasArg("color")) {
      String c = server.arg("color"); c.replace("#", "");
      long v = strtol(c.c_str(), NULL, 16);
      msgColor = CRGB((v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF);
    } else msgColor = CRGB(0, 200, 255);

    uint32_t dur = server.hasArg("dur") ? server.arg("dur").toInt() : 0;
    msgUntil = dur ? (millis() + dur * 1000UL) : 0;
    msgScroll = MATRIX_W;
    mode = MODE_TEXT;
    server.send(200, "application/json", "{\"ok\":true,\"text\":\"" + msgText + "\"}");
  });

  server.on("/fetch", []() {
    String code = server.hasArg("code") ? server.arg("code") : String(cfg.coin);
    int st = 0;
    String resp = httpGetRaw("qt.gtimg.cn", "/q=" + code, st);
    String out = "status=" + String(st) + " len=" + String(resp.length()) +
                 "\n---\n" + resp.substring(0, 400);
    server.send(200, "text/plain; charset=utf-8", out);
  });

  server.on("/test", []() {
    int pnum = server.hasArg("p") ? server.arg("p").toInt() : 0;
    cfg.test = (uint8_t)constrain(pnum, 0, 9);
    saveConfig();
    mode = MODE_HOLD; msgUntil = 0;
    FastLED.clear();
    switch (pnum) {
      case 0: fill_solid(leds, LED_COUNT, CRGB(80, 0, 0)); break;                 // 全红
      case 1: for (int x = 0; x < MATRIX_W; x++) leds[xy(x, 0)] = CRGB(120); break; // 第 0 行白
      case 2: for (int y = 0; y < MATRIX_H; y++) leds[xy(0, y)] = CRGB(120); break; // 第 0 列白
      case 3: leds[xy(0, 0)] = CRGB(200, 0, 0); leds[xy(MATRIX_W-1, 0)] = CRGB(0, 200, 0);
              leds[xy(0, MATRIX_H-1)] = CRGB(0, 0, 200); leds[xy(MATRIX_W-1, MATRIX_H-1)] = CRGB(200); break; // 四角
      case 4: drawText("1234", 2, CRGB(0, 160, 255)); break;                      // 文字
      default: break;
    }
    FastLED.show();
    server.send(200, "text/plain", "pattern " + String(pnum));
  });

  server.on("/dbg", []() {
    bool ok = fetchPrice();
    server.send(200, "text/plain; charset=utf-8",
                String("ok=") + (ok ? "1" : "0") + " price=" + priceStr +
                " have=" + (haveData ? "1" : "0") + " pct=" + String(changePct));
  });

  server.on("/dot", []() {
    uint8_t idx = server.hasArg("idx") ? constrain(server.arg("idx").toInt(), 0, DOT_SLOTS - 1) : 0;
    if (server.hasArg("color")) {
      String c = server.arg("color"); c.replace("#", "");
      long v = strtol(c.c_str(), NULL, 16);
      dotColor[idx] = CRGB((v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF);
    }
    if (server.hasArg("speed")) dotPeriod[idx] = constrain(server.arg("speed").toInt(), 4, 200);
    if (server.hasArg("blink")) dotBlink[idx] = server.arg("blink").toInt() ? true : false;
    uint32_t dur = server.hasArg("dur") ? server.arg("dur").toInt() : 0;
    dotUntil[idx] = dur ? (millis() + dur * 1000UL) : 0;
    dotOn[idx] = true;
    server.send(200, "application/json",
                "{\"ok\":true,\"idx\":" + String(idx) + "}");
  });

  server.on("/ack", []() {
    if (server.hasArg("idx")) {
      uint8_t i = constrain(server.arg("idx").toInt(), 0, DOT_SLOTS - 1);
      dotOn[i] = false;
    } else {
      for (uint8_t i = 0; i < DOT_SLOTS; i++) dotOn[i] = false;
    }
    server.send(200, "application/json", "{\"ok\":true,\"ack\":true}");
  });

  server.on("/clear", []() {
    cfg.test = 0; for (uint8_t i = 0; i < DOT_SLOTS; i++) dotOn[i] = false; saveConfig();
    mode = MODE_CLOCK;
    msgUntil = 0;
    server.send(200, "application/json", "{\"ok\":true,\"mode\":\"price\"}");
  });

  server.on("/mode", []() {
    if (cfg.test) { cfg.test = 0; saveConfig(); }
    String m = server.arg("m");
    mode = (m == "text") ? MODE_TEXT : MODE_CLOCK;
    server.send(200, "application/json", "{\"ok\":true}");
  });

  server.on("/status", []() {
    String j = "{\"wifi\":\"" + WiFi.SSID() + "\",\"ip\":\"" + WiFi.localIP().toString() +
               "\",\"mode\":\"" + (mode == MODE_TEXT ? "text" : (mode == MODE_HOLD ? "hold" : "clock")) +
               "\",\"msg\":\"" + msgText + "\",\"coin\":\"" + String(cfg.coin) +
               "\",\"price\":\"" + priceStr + "\",\"change24h\":" + String(changePct, 3) +
               ",\"dots\":\"" + String([&]{ String d; for (uint8_t i=0;i<DOT_SLOTS;i++) d += dotOn[i] ? "1" : "0"; return d; }()) + "\"" +
               ",\"clk\":" + String(cfg.clk) +
               ",\"wx\":\"" + wxText + "\",\"temp\":" + String(wxTemp, 1) +
               ",\"icon\":" + String(wxIcon) +
               ",\"pin\":\"" + String(PIN_NAME[cfg.pinIndex]) +
               "\",\"brightness\":" + String(cfg.brightness) +
               ",\"freeHeap\":" + String(ESP.getFreeHeap()) + "}";
    server.send(200, "application/json", j);
  });

  server.on("/save", HTTP_POST, []() {
    if (server.hasArg("pin")) cfg.pinIndex = constrain(server.arg("pin").toInt(), 0, 8);
    if (server.hasArg("coin")) {
      String c = server.arg("coin"); c.trim();   // 腾讯代码区分大小写，不能转大写
      if (!c.length()) c = "hf_BTC";
      strncpy(cfg.coin, c.c_str(), sizeof(cfg.coin) - 1);
      cfg.coin[sizeof(cfg.coin) - 1] = 0;
    }
    if (server.hasArg("bri")) cfg.brightness = constrain(server.arg("bri").toInt(), 1, 255);
    if (server.hasArg("zig")) cfg.zigzag = server.arg("zig").toInt() ? 1 : 0;
    if (server.hasArg("flip")) cfg.flip = server.arg("flip").toInt() ? 1 : 0;
    if (server.hasArg("ord"))  cfg.order = server.arg("ord").toInt() ? 1 : 0;
    if (server.hasArg("map"))  cfg.map   = server.arg("map").toInt() ? 1 : 0;
    if (server.hasArg("clk"))  cfg.clk   = constrain(server.arg("clk").toInt(), 0, 3);
    saveConfig();
    server.send(200, "text/html; charset=utf-8", "<meta charset=utf-8><p>已保存，重启中…</p>");
    delay(1000);
    ESP.restart();
  });

  // 同款 OTA 上传口
  server.on("/update", HTTP_POST,
    []() {
      server.sendHeader("Connection", "close");
      server.send(200, "text/plain", Update.hasError() ? "FAIL" : "OK, rebooting");
      delay(500);
      ESP.restart();
    },
    []() {
      HTTPUpload& up = server.upload();
      if (up.status == UPLOAD_FILE_START) {
        uint32_t maxSpace = (ESP.getFreeSketchSpace() - 0x1000) & 0xFFFFF000;
        Update.begin(maxSpace, U_FLASH);
      } else if (up.status == UPLOAD_FILE_WRITE) {
        Update.write(up.buf, up.currentSize);
      } else if (up.status == UPLOAD_FILE_END) {
        Update.end(true);
      }
    });

  server.on("/reset", []() {
    server.send(200, "text/html; charset=utf-8", "<meta charset=utf-8><p>已清空 WiFi，重启中…</p>");
    delay(800);
    WiFiManager wm; wm.resetSettings();
    ESP.restart();
  });

  server.onNotFound([]() { server.send(404, "text/plain", "not found"); });
  server.begin();
}

// ---------------- 启动 ----------------
void setupLeds(uint8_t pin, uint8_t order) {
  if (order) {
    switch (pin) {
      case 16: FastLED.addLeds<WS2812B, 16, RGB>(leds, LED_COUNT); break;
      case 5:  FastLED.addLeds<WS2812B, 5,  RGB>(leds, LED_COUNT); break;
      case 4:  FastLED.addLeds<WS2812B, 4,  RGB>(leds, LED_COUNT); break;
      case 0:  FastLED.addLeds<WS2812B, 0,  RGB>(leds, LED_COUNT); break;
      case 2:  FastLED.addLeds<WS2812B, 2,  RGB>(leds, LED_COUNT); break;
      case 14: FastLED.addLeds<WS2812B, 14, RGB>(leds, LED_COUNT); break;
      case 12: FastLED.addLeds<WS2812B, 12, RGB>(leds, LED_COUNT); break;
      case 13: FastLED.addLeds<WS2812B, 13, RGB>(leds, LED_COUNT); break;
      case 15: FastLED.addLeds<WS2812B, 15, RGB>(leds, LED_COUNT); break;
      default: FastLED.addLeds<WS2812B, 4,  RGB>(leds, LED_COUNT); break;
    }
  } else {
    switch (pin) {
      case 16: FastLED.addLeds<WS2812B, 16, GRB>(leds, LED_COUNT); break;
      case 5:  FastLED.addLeds<WS2812B, 5,  GRB>(leds, LED_COUNT); break;
      case 4:  FastLED.addLeds<WS2812B, 4,  GRB>(leds, LED_COUNT); break;
      case 0:  FastLED.addLeds<WS2812B, 0,  GRB>(leds, LED_COUNT); break;
      case 2:  FastLED.addLeds<WS2812B, 2,  GRB>(leds, LED_COUNT); break;
      case 14: FastLED.addLeds<WS2812B, 14, GRB>(leds, LED_COUNT); break;
      case 12: FastLED.addLeds<WS2812B, 12, GRB>(leds, LED_COUNT); break;
      case 13: FastLED.addLeds<WS2812B, 13, GRB>(leds, LED_COUNT); break;
      case 15: FastLED.addLeds<WS2812B, 15, GRB>(leds, LED_COUNT); break;
      default: FastLED.addLeds<WS2812B, 4,  GRB>(leds, LED_COUNT); break;
    }
  }
  FastLED.setBrightness(cfg.brightness);
  FastLED.clear(true);
}

void setup() {
  Serial.begin(115200);
  Serial.println("\n[cyberclock] boot");
  loadConfig();
  setupLeds(PIN_MAP[cfg.pinIndex], cfg.order);

  // 开机测试画面：DSH
  drawText("DSH", 1, CRGB(0, 160, 255));
  FastLED.show();
  delay(600);

  WiFiManager wm;
  wm.setConfigPortalTimeout(0);   // 不超时：配网模式下一直等，随时可救回
  wm.setAPCallback([](WiFiManager*) {
    fill_solid(leds, LED_COUNT, CRGB(0, 20, 90));
    FastLED.show();
  });
  WiFiManagerParameter pCoin("coin", "城市代码", cfg.coin, 16);
  wm.addParameter(&pCoin);

  if (!wm.autoConnect("CyberClock-Setup")) {
    Serial.println("[wifi] 配网超时");
    ESP.restart();
  }
  String c = pCoin.getValue(); c.trim();
  if (c.length() && c != String(cfg.coin)) {
    strncpy(cfg.coin, c.c_str(), sizeof(cfg.coin) - 1);
    cfg.coin[sizeof(cfg.coin) - 1] = 0;
    saveConfig();
  }
  Serial.printf("[wifi] %s / %s\n", WiFi.SSID().c_str(), WiFi.localIP().toString().c_str());

  // 时间（用于 idle 显示）
  configTime(8 * 3600, 0, "ntp.aliyun.com", "cn.pool.ntp.org");

  ArduinoOTA.setHostname("cyberclock");
  ArduinoOTA.onStart([]() { fill_solid(leds, LED_COUNT, CRGB(20, 20, 0)); FastLED.show(); });
  ArduinoOTA.onEnd([]() { fill_solid(leds, LED_COUNT, CRGB(0, 40, 0)); FastLED.show(); });
  ArduinoOTA.begin();

  fetchWeather();
  setupServer();

  mode = MODE_TEXT;
  msgText = String("READY ") + WiFi.localIP().toString();
  msgColor = CRGB(0, 180, 90);
  msgUntil = millis() + 6000;
  msgScroll = MATRIX_W;
}

void loop() {
  server.handleClient();
  ArduinoOTA.handle();

  if (millis() - lastWx > WX_MS || lastWx == 0) {
    lastWx = millis();
    fetchWeather();
  }

  // 审批类提醒闪 4 下/秒（仅当文本以 ! 开头）
  if (mode == MODE_TEXT && msgText.length() && msgText[0] == '!') {
    if (millis() - msgBlink > 180) { msgBlink = millis(); msgBlinkOn = !msgBlinkOn; }
  } else msgBlinkOn = true;

  render();
  delay(30);
}
