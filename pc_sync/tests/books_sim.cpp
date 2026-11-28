// Headless simulation of the Books screens: compiles the REAL src/books_ui.h (and the real Gest/ListView/
// renderList/stepKinetic code extracted from src/ui.cpp) against a mock screen + a directory acting as the SD card.
// usage: books_sim <sd-root> [rtl]
#include "host_shim.h"
#include <stdint.h>
#include <math.h>
#include <vector>
#include <string>
#include <algorithm>
using std::min;
using std::max;
SDClass SD;

#define constrain(a, lo, hi) ((a) < (lo) ? (lo) : ((a) > (hi) ? (hi) : (a)))
#define SCR_W 240
#define SCR_H 320
static uint32_t g_ms = 0;
static uint32_t millis() { return g_ms; }
enum { TL_DATUM = 0, TC_DATUM = 1, TR_DATUM = 2, MC_DATUM = 4 };

struct TFT_eSPI {
  uint16_t fb[SCR_W * SCR_H];
  bool swap = false;
  int swapOffPush = 0;
  struct Rect { int x, y, w, h; uint16_t c; };
  std::vector<Rect> rects;
  void fillScreen(uint16_t c) { for (auto& p : fb) p = c; }
  void fillRect(int x, int y, int w, int h, uint16_t c) {
    rects.push_back({x, y, w, h, c});
    for (int j = y; j < y + h; j++) for (int i = x; i < x + w; i++) if (i >= 0 && i < SCR_W && j >= 0 && j < SCR_H) fb[j * SCR_W + i] = c;
  }
  void fillTriangle(int, int, int, int, int, int, uint16_t) {}
  void drawFastHLine(int x, int y, int w, uint16_t c) { fillRect(x, y, w, 1, c); }
  void pushImage(int x, int y, int w, int h, uint16_t* d) {
    if (!swap) swapOffPush++;                       // the real driver would send the bytes in the wrong order
    for (int j = 0; j < h; j++) for (int i = 0; i < w; i++) fb[(y + j) * SCR_W + x + i] = d[j * w + i];
  }
  void setViewport(int, int, int, int, bool) {}
  void resetViewport() {}
  bool getSwapBytes() { return swap; }
  void setSwapBytes(bool b) { swap = b; }
};
struct TFT_eSprite : TFT_eSPI {
  TFT_eSprite(TFT_eSPI*) {}
  void setColorDepth(int) {}
  bool createSprite(int, int) { return false; }
  void deleteSprite() {}
  void pushSprite(int, int) {}
};
static struct { uint32_t getFreeHeap() { return 0; } uint32_t getMaxAllocHeap() { return 0; } } ESP;

static TFT_eSPI T;
static struct { template <class... A> void printf(const char* f, A... a) { ::printf(f, a...); } } Serial;
namespace Th { static uint16_t bg = 0x1082, surf = 0x2104, surf2 = 0x39E7, txt = 0xEF7D, dim = 0x8410, acc = 0xF9A9; }
#define C_BG  (Th::bg)
#define C_SUR (Th::surf)
#define C_SU2 (Th::surf2)
#define C_TXT (Th::txt)
#define C_DIM (Th::dim)
#define C_ACC (Th::acc)

struct TxtRec { int x, y, h; uint8_t datum; std::string s; };
static std::vector<TxtRec> txtLog;
static void txt(TFT_eSPI& g, const char* s, int x, int y, uint8_t font, uint8_t size, uint16_t fg, uint16_t bg,
                uint8_t datum = TL_DATUM, int pad = 0) {
  (void)g; (void)size; (void)fg; (void)bg; (void)pad;
  txtLog.push_back({x, y, font == 1 ? 8 : 16, datum, s});
}
static void fitText(TFT_eSPI& g, const char* s, uint8_t font, int maxPx, char* out, size_t outN) {
  (void)g; (void)font; (void)maxPx;
  strlcpy(out, s, outN);
}

namespace Library { static void sdEnter() {} static void sdExit() {} static bool sdOk() { return true; } }
namespace Player {
  static bool g_loaded = false, g_paused = false; static uint32_t g_serial = 1; static int toggles = 0;
  static bool loaded() { return g_loaded; }
  static bool paused() { return g_paused; }
  static uint32_t serial() { return g_serial; }
  static void toggle() { toggles++; g_paused = !g_paused; g_loaded = true; }
  static void meta(char* t, size_t tn, char* a, size_t an) { strlcpy(t, "Test Song", tn); strlcpy(a, "Artist", an); }
}

enum Screen : uint8_t { SC_NOW, SC_LIB, SC_SET, SC_PICK, SC_BOOKS, SC_READ };
static Screen scr = SC_NOW;
static bool needFull = false;
static void go(Screen s);

#include "ui_core.inc"     // real Gest / ListView / renderList / stepKinetic, extracted from src/ui.cpp by the test
#include "../../src/books_ui.h"

static void go(Screen s) {
  if (s == scr) return;
  scr = s; needFull = true;
  if (s == SC_BOOKS) bkEnter();
}

static uint32_t fnvRows(int y0, int y1) {
  uint32_t h = 2166136261u;
  for (int y = y0; y < y1; y++) for (int x = 0; x < SCR_W; x++) {
    uint16_t v = T.fb[y * SCR_W + x];
    h = (h ^ (v & 0xFF)) * 16777619u; h = (h ^ (v >> 8)) * 16777619u;
  }
  return h;
}
static void tap(int x, int y) { G.x0 = x; G.y0 = y; G.x = x; G.y = y; G.moved = false; rdPress(x, y); rdRelease(x, y, true); }
static void swipe(int x0, int y0, int x1, int y1) { G.x0 = x0; G.y0 = y0; G.x = x1; G.y = y1; G.moved = true; rdPress(x0, y0); rdMove(x1, y1); rdRelease(x1, y1, false); }
static void show(const char* tag) {
  printf("%s page=%u hash=%08x swapOff=%d scr=%d\n", tag, (unsigned)rd.page, fnvRows(RD_HDR, RD_HDR + 282), T.swapOffPush, (int)scr);
}

int main(int argc, char** argv) {
  SD.root = argv[1];
  bool rtl = argc > 2;
  bkEnter();
  bkFull();
  bkTick(100);
  printf("BKCOUNT %d\n", bkCount);
  for (int i = 0; i < bkCount; i++) { const BkMeta& m = bkMetaFor(i); printf("BOOK %d file=%s title=%s pages=%u mark=%d\n", i, bkFile[i], m.title, (unsigned)m.pages, m.mark == 0xFFFFFFFFu ? -1 : (int)m.mark); }
  bkOpen(0);
  printf("OPENED scr=%d open=%d rtl=%d pages=%u\n", (int)scr, rd.open, rd.info.rtl, (unsigned)rd.info.pages);
  if (!rd.open) { printf("NOT_OPENED\n"); return 0; }
  txtLog.clear(); T.rects.clear();
  rdFull();
  show("FULL");
  // footer geometry: the page text must end above the bar (no overlap)
  int textBottom = -1, barTop = -1;
  for (auto& t : txtLog) if (t.s.find(" / ") != std::string::npos) textBottom = t.y + t.h - 1;
  for (auto& r : T.rects) if (r.h == 4 && r.w == RD_BAR_W) barTop = r.y;
  printf("FOOTER textBottom=%d barTop=%d gap=%d\n", textBottom, barTop, barTop - textBottom - 1);
  // taps / swipes (right-to-left books mirror the directions)
  int nextX = rtl ? 40 : 200, prevX = rtl ? 200 : 40;
  tap(nextX, 150); show("TAP_NEXT");
  tap(prevX, 150); show("TAP_PREV");
  tap(prevX, 150); show("TAP_PREV_AT_START");
  swipe(rtl ? 100 : 200, 150, rtl ? 200 : 100, 160); show("SWIPE_NEXT");
  swipe(rtl ? 200 : 100, 150, rtl ? 100 : 200, 160); show("SWIPE_PREV");
  swipe(120, 150, 130, 260); show("SWIPE_VERTICAL_IGNORED");
  tap(RD_BAR_X + RD_BAR_W - 1, RD_BAR_Y + 1); show("BAR_END");
  tap(nextX, 150); show("TAP_NEXT_AT_END");
  tap(RD_BAR_X, RD_BAR_Y + 1); show("BAR_START");
  int target = (int)rd.info.pages / 2;
  int bx = RD_BAR_X + (int)((int64_t)target * RD_BAR_W / rd.info.pages) + 1;
  tap(bx, RD_BAR_Y + 1); show("BAR_MIDDLE");
  int mid = (int)rd.page;
  tap(200, 10); printf("HEADER_PLAYPAUSE toggles=%d\n", Player::toggles);
  tap(20, 10);
  printf("LEFT_READER scr=%d open=%d\n", (int)scr, rd.open);
  bkEnter();
  const BkMeta& m = bkMetaFor(0);
  printf("MARK expected=%d got=%d\n", mid, m.mark == 0xFFFFFFFFu ? -1 : (int)m.mark);
  bkOpen(0);
  printf("RESUMED page=%u\n", (unsigned)rd.page);
  for (uint32_t p = 0; p < rd.info.pages && p < 80; p++) {          // every page, picture pages included
    rd.page = p;
    rdDrawPage();
    printf("PAGEHASH %u %08x\n", (unsigned)p, fnvRows(RD_HDR, RD_HDR + 282));
  }
  // a damaged file must not crash or draw garbage
  return 0;
}
