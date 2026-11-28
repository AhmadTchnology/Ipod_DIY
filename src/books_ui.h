// ======================================================================================= BOOKS
// Book list + reader screens. Included by ui.cpp (it uses that file's list helper, colours and txt()).
//
// Books are .mpb files in /books on the SD card, made by MyPod Sync on the PC (see books_core.h): every page
// is already a bitmap, so the pod just streams one page from the card a few rows at a time. That needs only
// ~3.6 KB of temporary RAM and ~1.2 KB of static RAM, so the Bluetooth stack's heap is not touched, and the
// music keeps playing while you read (the audio runs in its own tasks; a page draw takes roughly 150 ms and
// holds the SD lock only for one small band at a time, like the cover drawing).
#pragma once
#include <SD.h>
#include "books_core.h"

// ------------------------------------------------------------------ book list
static const int BK_HDR = 32, BK_ROWH = 44;
static const int BK_LIST_H = SCR_H - BK_HDR;
static const int BK_MAX = 24, BK_NAME = 32;                 // file names are "<slug>_<hash>.mpb", <= 27 chars
static char bkFile[BK_MAX][BK_NAME];
static int bkCount = 0;
static ListView bookList;

struct BkMeta { int idx; char title[40]; uint32_t pages; uint32_t mark; };   // mark = last page read, ~0 = none
static BkMeta bkMeta[8];

// strlcpy may cut a UTF-8 character in half: drop an incomplete trailing character
static void clipUtf8(char* s) {
  size_t n = strlen(s);
  if (!n) return;
  size_t i = n - 1;
  while (i > 0 && ((uint8_t)s[i] & 0xC0) == 0x80) i--;
  uint8_t lead = (uint8_t)s[i];
  size_t need = lead >= 0xF0 ? 4 : lead >= 0xE0 ? 3 : lead >= 0xC0 ? 2 : 1;
  if (n - i < need) s[i] = 0;
}

static void bkPath(const char* file, char* out, size_t n) { snprintf(out, n, "/books/%s", file); }

static void bkMarkPath(const char* file, char* out, size_t n) {            // "<stem>.bm" next to the book
  snprintf(out, n, "/books/%s", file);
  size_t l = strlen(out);
  if (l > 4) strcpy(out + l - 4, ".bm");
}

static uint32_t bkReadMark(const char* file) {
  char p[48];
  bkMarkPath(file, p, sizeof(p));
  uint8_t b[4] = {0, 0, 0, 0};
  int n = 0;
  Library::sdEnter();
  File f = SD.open(p, FILE_READ);
  if (f) { n = f.read(b, 4); f.close(); }
  Library::sdExit();
  return n == 4 ? BooksCore::le32(b) : 0xFFFFFFFFu;
}

static void bkWriteMark(const char* file, uint32_t page) {
  char p[48];
  bkMarkPath(file, p, sizeof(p));
  uint8_t b[4] = {(uint8_t)page, (uint8_t)(page >> 8), (uint8_t)(page >> 16), (uint8_t)(page >> 24)};
  Library::sdEnter();
  SD.remove(p);                                              // FILE_WRITE appends, so start from an empty file
  File f = SD.open(p, FILE_WRITE);
  if (f) { f.write(b, 4); f.close(); }
  Library::sdExit();
}

static bool bkReadHeader(const char* file, BooksCore::Info& inf) {
  char p[48];
  bkPath(file, p, sizeof(p));
  uint8_t h[BooksCore::HDR_SIZE];
  int n = 0;
  Library::sdEnter();
  File f = SD.open(p, FILE_READ);
  if (f) { n = f.read(h, sizeof(h)); f.close(); }
  Library::sdExit();
  return n == (int)sizeof(h) && BooksCore::parseHeader(h, (uint32_t)n, inf);
}

static void bkScan() {
  bkCount = 0;
  for (auto& m : bkMeta) m.idx = -1;
  if (!Library::sdOk()) return;
  Library::sdEnter();
  File d = SD.open("/books");
  if (d && d.isDirectory()) {
    for (;;) {
      File e = d.openNextFile();
      if (!e) break;
      const char* nm = e.name();
      size_t l = strlen(nm);
      if (!e.isDirectory() && nm[0] != '.' && l > 4 && l < (size_t)BK_NAME && !strcasecmp(nm + l - 4, ".mpb") &&
          bkCount < BK_MAX)
        strlcpy(bkFile[bkCount++], nm, BK_NAME);
      e.close();
    }
  }
  if (d) d.close();
  Library::sdExit();
  for (int i = 1; i < bkCount; i++) {                        // names start with a slug of the title: sort them
    char tmp[BK_NAME];
    strlcpy(tmp, bkFile[i], BK_NAME);
    int j = i - 1;
    while (j >= 0 && strcasecmp(bkFile[j], tmp) > 0) { strlcpy(bkFile[j + 1], bkFile[j], BK_NAME); j--; }
    strlcpy(bkFile[j + 1], tmp, BK_NAME);
  }
}

static const BkMeta& bkMetaFor(int idx) {
  BkMeta& m = bkMeta[idx % 8];
  if (m.idx != idx) {
    m.idx = idx; m.title[0] = 0; m.pages = 0; m.mark = 0xFFFFFFFFu;
    BooksCore::Info inf;
    if (bkReadHeader(bkFile[idx], inf)) {
      strlcpy(m.title, inf.title, sizeof(m.title));
      clipUtf8(m.title);
      m.pages = inf.pages;
      m.mark = bkReadMark(bkFile[idx]);
      if (m.mark >= inf.pages) m.mark = 0xFFFFFFFFu;
    }
  }
  return m;
}

static void bkRow(TFT_eSPI& g, int y, int idx, bool pressed) {
  const BkMeta& m = bkMetaFor(idx);
  uint16_t bgc = pressed ? C_SU2 : C_BG;
  g.fillRect(0, y, SCR_W, BK_ROWH, bgc);
  char tb[60];
  fitText(g, m.title[0] ? m.title : bkFile[idx], 2, 214, tb, sizeof(tb));
  txt(g, tb, 12, y + 5, 2, 1, m.pages ? C_TXT : C_DIM, bgc);
  char sb[44];
  if (m.pages == 0) snprintf(sb, sizeof(sb), "unreadable book file");
  else if (m.mark == 0xFFFFFFFFu) snprintf(sb, sizeof(sb), "%u pages  -  not started", (unsigned)m.pages);
  else snprintf(sb, sizeof(sb), "page %u / %u  -  %u%%", (unsigned)m.mark + 1, (unsigned)m.pages,
                (unsigned)(((uint64_t)(m.mark + 1) * 100) / m.pages));
  txt(g, sb, 12, y + 26, 1, 1, C_DIM, bgc);
  if (m.pages && m.mark != 0xFFFFFFFFu) {                    // thin progress line
    int w = (int)((uint64_t)(SCR_W - 24) * (m.mark + 1) / m.pages);
    g.fillRect(12, y + BK_ROWH - 4, SCR_W - 24, 2, C_SUR);
    g.fillRect(12, y + BK_ROWH - 4, w, 2, C_ACC);
  } else {
    g.drawFastHLine(12, y + BK_ROWH - 1, SCR_W - 24, C_SUR);
  }
}

static void bkHeader() {
  T.fillRect(0, 0, SCR_W, BK_HDR, C_BG);
  T.fillTriangle(16, 16, 24, 9, 24, 23, C_ACC);              // back chevron
  txt(T, "Books", 38, 8, 2, 1, C_TXT, C_BG);
  char b[20];
  snprintf(b, sizeof(b), "%d %s", bkCount, bkCount == 1 ? "book" : "books");
  txt(T, b, 232, 12, 1, 1, C_DIM, C_BG, TR_DATUM);
  T.drawFastHLine(0, BK_HDR - 1, SCR_W, C_SU2);
}

static void bkEnter() {                                      // called by go(SC_BOOKS)
  bkScan();
  bookList.setCount(bkCount, BK_ROWH);
  bookList.pos = 0; bookList.vel = 0; bookList.kinetic = false; bookList.pressed = -1;
  bookList.layout(BK_LIST_H);
}

static void bkFull() {
  T.fillScreen(C_BG);
  bkHeader();
  if (bkCount == 0) {
    txt(T, Library::sdOk() ? "No books yet" : "No SD card", SCR_W / 2, 130, 2, 1, C_TXT, C_BG, MC_DATUM);
    txt(T, "Add EPUB / PDF / TXT books with", SCR_W / 2, 160, 1, 1, C_DIM, C_BG, MC_DATUM);
    txt(T, "MyPod Sync on your PC (Books tab)", SCR_W / 2, 174, 1, 1, C_DIM, C_BG, MC_DATUM);
    return;
  }
  bookList.dirty = true;
}

static void bkTick(uint32_t now) {
  stepKinetic(bookList, now, BK_LIST_H);
  if (bookList.dirty && bkCount && now - bookList.lastDraw >= 18) {
    renderList(bookList, BK_HDR, BK_LIST_H, bkRow);
    bookList.lastDraw = now;
  }
}

static void bkPress(int x, int y) {
  bookList.kinetic = false; bookList.vel = 0;
  if (y >= BK_HDR) { bookList.pressed = bookList.rowAt(y, BK_HDR); bookList.dirty = true; }
}

static void bkMove(int x, int y) {
  int dy = y - G.y0;
  if (!G.moved && abs(dy) > TAP_SLOP) { G.moved = true; bookList.pressed = -1; }
  static float startPos = 0;
  static bool init = false;
  if (!init || !G.moved) { startPos = bookList.pos; init = true; }
  if (G.moved) {
    bookList.pos = constrain(startPos - dy, 0.0f, (float)bookList.maxPos);
    bookList.dirty = true;
  }
}

// ------------------------------------------------------------------ reader
static const int RD_HDR = 22;                                // header strip: back, title, music
static const int RD_FTR = 16;                                // footer: page text row, then the progress bar
static const int RD_BAR_X = 10, RD_BAR_W = SCR_W - 20;
static const int RD_TXT_Y = SCR_H - RD_FTR;                  // 304: page number text (8 px tall -> rows 304..311)
static const int RD_BAR_Y = SCR_H - 6;                       // 314: progress bar (4 px -> rows 314..317), 2 px gap above

static struct {
  bool open = false;
  char file[BK_NAME] = "";
  BooksCore::Info info;
  uint32_t page = 0;
  uint32_t savedPage = 0xFFFFFFFFu;
  uint8_t turns = 0;
  int scrub = -1;                                            // page shown while dragging the bar, -1 = none
  uint32_t hdrSerial = 0xFFFFFFFFu;                          // what the header currently shows
  bool hdrPlaying = false, hdrLoaded = false;
  char now[48] = "";
} rd;

static void rdSave() {
  if (!rd.open || rd.page == rd.savedPage) return;
  bkWriteMark(rd.file, rd.page);
  rd.savedPage = rd.page;
}

static void rdHeader() {
  T.fillRect(0, 0, SCR_W, RD_HDR, C_BG);
  T.fillTriangle(12, 11, 19, 5, 19, 17, C_ACC);              // back chevron
  char tb[60];
  fitText(T, rd.info.title[0] ? rd.info.title : rd.file, 2, 100, tb, sizeof(tb));
  txt(T, tb, 26, 3, 2, 1, C_TXT, C_BG);
  bool playing = Player::loaded() && !Player::paused();       // music transport: tap to play / pause
  if (playing) { T.fillRect(137, 6, 3, 10, C_ACC); T.fillRect(143, 6, 3, 10, C_ACC); }
  else T.fillTriangle(137, 5, 137, 17, 147, 11, Player::loaded() ? C_ACC : C_DIM);
  if (Player::loaded()) {
    char nb[52];
    fitText(T, rd.now, 1, 80, nb, sizeof(nb));
    txt(T, nb, 153, 7, 1, 1, C_DIM, C_BG);
  }
  T.drawFastHLine(0, RD_HDR - 1, SCR_W, C_SU2);
  rd.hdrSerial = Player::serial();
  rd.hdrPlaying = playing;
  rd.hdrLoaded = Player::loaded();
}

static void rdRefreshNow() {                                  // song title for the header
  char t[64], a[48];
  Player::meta(t, sizeof(t), a, sizeof(a));
  strlcpy(rd.now, t, sizeof(rd.now));
  clipUtf8(rd.now);
}

static void rdFooter(uint32_t shown) {
  using namespace BooksCore;
  T.fillRect(0, RD_TXT_Y, SCR_W, SCR_H - RD_TXT_Y, C_BG);
  char b[28];
  snprintf(b, sizeof(b), "%u / %u", (unsigned)shown + 1, (unsigned)rd.info.pages);
  txt(T, b, SCR_W / 2, RD_TXT_Y, 1, 1, C_DIM, C_BG, TC_DATUM);          // rows 304..311
  T.fillRect(RD_BAR_X, RD_BAR_Y, RD_BAR_W, 4, C_SU2);                     // rows 314..317
  int fw = (int)((uint64_t)RD_BAR_W * (shown + 1) / rd.info.pages);
  T.fillRect(RD_BAR_X, RD_BAR_Y, fw, 4, C_ACC);
}

static void rdDrawPage() {
  using namespace BooksCore;
  uint16_t pal[16], gpal[16];
  makePalette(C_BG, C_TXT, pal);                              // follows the theme (light text on dark, etc.)
  grayPalette(gpal);                                          // pictures keep their own grays
  const int w = rd.info.w, h = rd.info.h, rb = w / 2;
  int br = 6;                                                 // rows per SD read / SPI burst
  size_t need = (size_t)br * rb + (size_t)br * w * 2;
  uint8_t* blk = (uint8_t*)malloc(need);
  if (!blk) { br = 2; need = (size_t)br * rb + (size_t)br * w * 2; blk = (uint8_t*)malloc(need); }
  if (!blk) {
    txt(T, "Not enough memory", SCR_W / 2, 150, 2, 1, C_TXT, C_BG, MC_DATUM);
    return;
  }
  uint8_t* src = blk;
  uint16_t* px = (uint16_t*)(blk + br * rb);                  // br*rb is even: 2-byte aligned
  char path[48];
  bkPath(rd.file, path, sizeof(path));
  PageRec rec;                                                // picture rectangles (version-2 books)
  Library::sdEnter();
  File f = SD.open(path, FILE_READ);
  if (f && rd.info.recBytes) {
    uint8_t rb[REC_BYTES];
    f.seek(pageOffset(rd.info, rd.page));
    if (f.read(rb, sizeof(rb)) == (int)sizeof(rb)) parsePageRec(rb, rd.info, rec);
  }
  Library::sdExit();
  bool oldSwap = T.getSwapBytes();
  T.setSwapBytes(true);
  for (int r = 0; r < h; r += br) {
    int rows = min(br, h - r);
    int want = rows * rb, n = 0;
    if (f) {
      Library::sdEnter();                                      // short hold: the audio decoder shares this lock
      f.seek(rowOffset(rd.info, rd.page, r));
      n = f.read(src, want);
      Library::sdExit();
    }
    if (n != want) memset(src, 0, want);                       // damaged / short file: blank rows, never garbage
    if (rec.n) expandRowsMixed(src, rows, w, r, rec, pal, gpal, px);
    else expandRows(src, rows, w, pal, px);
    T.pushImage(0, RD_HDR + r, w, rows, px);
  }
  if (h < SCR_H - RD_HDR - RD_FTR) T.fillRect(0, RD_HDR + h, SCR_W, SCR_H - RD_HDR - RD_FTR - h, C_BG);
  T.setSwapBytes(oldSwap);
  if (f) { Library::sdEnter(); f.close(); Library::sdExit(); }
  free(blk);
}

static void rdGoto(uint32_t p) {
  p = BooksCore::clampPage(rd.info, (int64_t)p);
  if (p == rd.page) { rdFooter(rd.page); return; }
  rd.page = p;
  rdDrawPage();
  rdFooter(rd.page);
  if (++rd.turns >= 12) { rd.turns = 0; rdSave(); }           // keep the bookmark fresh without hammering the card
}

static void rdFull() {                                        // called when the reader screen is (re)drawn
  T.fillScreen(C_BG);
  rdRefreshNow();
  rdHeader();
  rdDrawPage();
  rdFooter(rd.page);
}

static void rdTick(uint32_t now) {
  if (!rd.open) return;
  bool playing = Player::loaded() && !Player::paused();
  if (Player::serial() != rd.hdrSerial || playing != rd.hdrPlaying || Player::loaded() != rd.hdrLoaded) {
    rdRefreshNow();                                           // song changed / paused: only the small header redraws
    rdHeader();
  }
  (void)now;
}

static void bkOpen(int idx) {
  BooksCore::Info inf;
  if (idx < 0 || idx >= bkCount || !bkReadHeader(bkFile[idx], inf)) { bookList.dirty = true; return; }
  strlcpy(rd.file, bkFile[idx], sizeof(rd.file));
  rd.info = inf;
  uint32_t mark = bkReadMark(rd.file);
  rd.page = (mark < inf.pages) ? mark : 0;
  rd.savedPage = rd.page;
  rd.turns = 0; rd.scrub = -1; rd.open = true;
  rd.hdrSerial = 0xFFFFFFFFu;
  Serial.printf("[books] open '%s' (%u pages, page %u), heap free=%u maxblock=%u\n", rd.info.title,
                (unsigned)inf.pages, (unsigned)rd.page + 1, (unsigned)ESP.getFreeHeap(), (unsigned)ESP.getMaxAllocHeap());
  go(SC_READ);
}

static void rdLeave() {
  rdSave();
  rd.open = false;
  go(SC_BOOKS);
}

static void rdPress(int x, int y) { rd.scrub = -1; (void)x; (void)y; }

static bool rdOnBar(int y) { return y >= RD_TXT_Y - 4; }       // generous touch area around the footer bar

static void rdMove(int x, int y) {
  (void)y;
  if (rdOnBar(G.y0)) {                                         // dragging the progress bar: preview the page number
    G.moved = true;
    int p = (int)BooksCore::pageFromBar(rd.info, x, RD_BAR_X, RD_BAR_W);
    if (p != rd.scrub) { rd.scrub = p; rdFooter((uint32_t)p); }
  }
}

static void rdRelease(int x, int y, bool tap) {
  if (rdOnBar(G.y0)) {                                         // tap or drag end on the bar: jump there
    uint32_t p = BooksCore::pageFromBar(rd.info, x, RD_BAR_X, RD_BAR_W);
    rd.scrub = -1;
    rdGoto(p);
    return;
  }
  if (tap) {
    if (y < RD_HDR + 4) {
      if (x < 70) { rdLeave(); return; }                       // back to the book list
      if (x >= 130) { Player::toggle(); rdRefreshNow(); rdHeader(); return; }   // play / pause the music
      return;
    }
    bool left = x < 80;                                        // left third = previous, the rest = next
    bool next = rd.info.rtl ? left : !left;                    // right-to-left books turn the other way
    rdGoto(BooksCore::clampPage(rd.info, (int64_t)rd.page + (next ? 1 : -1)));
  } else {
    int dx = x - G.x0, dy = y - G.y0;
    if (abs(dx) > 36 && abs(dx) > abs(dy)) {                   // swipe
      bool toNext = dx < 0;
      if (rd.info.rtl) toNext = !toNext;
      rdGoto(BooksCore::clampPage(rd.info, (int64_t)rd.page + (toNext ? 1 : -1)));
    }
  }
}

static void bkRelease(int x, int y, bool tap) {
  int pr = bookList.pressed;
  bookList.pressed = -1; bookList.dirty = true;
  if (tap) {
    if (y < BK_HDR && x < 80) { go(SC_NOW); return; }
    if (pr >= 0) { bkOpen(pr); return; }
  } else if (fabsf(G.vy) > 150) {
    bookList.vel = constrain(G.vy, -2500.0f, 2500.0f);
    bookList.kinetic = true;
    bookList.lastStep = millis();
  }
}
