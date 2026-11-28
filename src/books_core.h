// books_core.h - the MyPod book file (.mpb) format, pure logic (no Arduino/TFT), unit-tested on the PC.
//
// A book is converted on the PC (MyPod Sync) into fixed-size page bitmaps, so the pod needs no PDF/EPUB
// parser, no fonts and almost no RAM: it only streams one page at a time from the SD card.
//
//   offset  size  field
//   0       4     "MPBK"
//   4       2     version (1)
//   6       2     page width  (240)
//   8       2     page height (<= 282)
//   10      1     bits per pixel (4)
//   11      1     flags: bit0 = right-to-left book (page turn directions are mirrored)
//   12      4     number of pages
//   16      4     bytes per page (= width * height / 2)
//   20      4     offset of page 0 (256)
//   24      96    title  (UTF-8, NUL terminated)
//   120     64    author (UTF-8, NUL terminated)
//   184     72    reserved
//   256 ... pages: width*height pixels, 4 bits each, two pixels per byte, high nibble first, rows top to bottom.
//           Version 1: just the bitmaps.   Version 2: every page is [40-byte record][bitmap], the record lists up
//           to 4 PICTURE RECTANGLES: u8 count, 3 pad bytes, then count x (x0, x1, y0, y1) as u16 (x1/y1 exclusive).
//
// Outside the picture rectangles a pixel is INK COVERAGE (0 = background, 15 = full ink), so the page is tinted
// with the pod's current theme: light text on a dark theme, dark text on a light one. Inside a rectangle the
// pixel is a GRAY level (0 black .. 15 white) shown as it is, so pictures look right in every theme.
// Version 1 books (no pictures) are what older firmware reads; the PC tool writes version 2 only for books
// that contain pictures.
#pragma once
#include <stdint.h>
#include <string.h>

namespace BooksCore {

static const uint32_t HDR_SIZE = 256;
static const uint32_t REC_BYTES = 40;       // per-page record in version 2
static const int      MAX_RECTS = 4;
static const int      PAGE_W = 240;
static const int      PAGE_H_MAX = 282;

struct Info {
  uint16_t version = 1;
  uint16_t w = 0, h = 0;
  uint32_t pages = 0, pageBytes = 0, dataOff = 0;
  uint32_t recBytes = 0, stride = 0;         // record size (0 in version 1) and bytes from one page to the next
  bool rtl = false;
  char title[96] = "";
  char author[64] = "";
};

static inline uint32_t le32(const uint8_t* p) { return p[0] | (p[1] << 8) | (p[2] << 16) | ((uint32_t)p[3] << 24); }
static inline uint16_t le16(const uint8_t* p) { return (uint16_t)(p[0] | (p[1] << 8)); }

// Validates a header block (at least HDR_SIZE bytes). Returns false for anything unexpected, so a damaged or
// foreign file can never make the reader read outside its page area.
static inline bool parseHeader(const uint8_t* b, uint32_t n, Info& o) {
  if (n < HDR_SIZE || memcmp(b, "MPBK", 4) != 0) return false;
  uint16_t ver = le16(b + 4);
  if (ver != 1 && ver != 2) return false;
  o.version = ver;
  o.w = le16(b + 6);
  o.h = le16(b + 8);
  if (o.w != PAGE_W || o.h < 16 || o.h > PAGE_H_MAX || b[10] != 4) return false;
  o.rtl = (b[11] & 1) != 0;
  o.pages = le32(b + 12);
  o.pageBytes = le32(b + 16);
  o.dataOff = le32(b + 20);
  if (o.pages == 0 || o.pages > 100000) return false;
  if (o.pageBytes != (uint32_t)o.w * o.h / 2 || o.dataOff < HDR_SIZE) return false;
  o.recBytes = (ver >= 2) ? REC_BYTES : 0;
  o.stride = o.pageBytes + o.recBytes;
  memcpy(o.title, b + 24, 95);  o.title[95] = 0;
  memcpy(o.author, b + 120, 63); o.author[63] = 0;
  return true;
}

// file offset of a page (its record, in version 2) and of row `row` of its bitmap (rows are w/2 bytes)
static inline uint32_t pageOffset(const Info& i, uint32_t page) { return i.dataOff + page * i.stride; }
static inline uint32_t rowOffset(const Info& i, uint32_t page, int row) {
  return pageOffset(i, page) + i.recBytes + (uint32_t)row * (i.w / 2);
}

// picture rectangles of one page (x1 / y1 exclusive)
struct Rect { uint16_t x0, x1, y0, y1; };
struct PageRec { uint8_t n = 0; Rect r[MAX_RECTS]; };

// Reads a version-2 page record. Rectangles that are empty or leave the page are ignored, so a damaged file
// can never make the reader touch memory outside its row buffers.
static inline void parsePageRec(const uint8_t* b, const Info& i, PageRec& o) {
  o.n = 0;
  uint8_t n = b[0];
  if (n > MAX_RECTS) return;
  for (int k = 0; k < n; k++) {
    Rect r{le16(b + 4 + k * 8), le16(b + 6 + k * 8), le16(b + 8 + k * 8), le16(b + 10 + k * 8)};
    if (r.x0 < r.x1 && r.x1 <= i.w && r.y0 < r.y1 && r.y1 <= i.h) o.r[o.n++] = r;
  }
}

// the 16 grays used inside picture rectangles (independent of the theme)
static inline void grayPalette(uint16_t pal[16]) {
  for (int v = 0; v < 16; v++) { int g = v * 17; pal[v] = (uint16_t)(((g >> 3) << 11) | ((g >> 2) << 5) | (g >> 3)); }
}

// 16-step palette between background and text colour (RGB565), per channel so it stays smooth
static inline uint16_t blend565(uint16_t bg, uint16_t fg, int step /*0..15*/) {
  int br = bg >> 11, bgc = (bg >> 5) & 63, bb = bg & 31;
  int fr = fg >> 11, fgc = (fg >> 5) & 63, fb = fg & 31;
  int r = br + ((fr - br) * step + (fr >= br ? 7 : -7)) / 15;
  int g = bgc + ((fgc - bgc) * step + (fgc >= bgc ? 7 : -7)) / 15;
  int b2 = bb + ((fb - bb) * step + (fb >= bb ? 7 : -7)) / 15;
  return (uint16_t)((r << 11) | (g << 5) | b2);
}
static inline void makePalette(uint16_t bg, uint16_t fg, uint16_t pal[16]) {
  for (int i = 0; i < 16; i++) pal[i] = blend565(bg, fg, i);
}

// expands `rows` rows of packed 4-bit ink (w/2 bytes per row) into RGB565 pixels
static inline void expandRows(const uint8_t* src, int rows, int w, const uint16_t pal[16], uint16_t* dst) {
  int n = rows * (w / 2);
  for (int i = 0; i < n; i++) {
    uint8_t v = src[i];
    *dst++ = pal[v >> 4];
    *dst++ = pal[v & 15];
  }
}

// like expandRows, for rows y0..y0+rows-1 of a page: pixels inside a picture rectangle use the gray palette
static inline void expandRowsMixed(const uint8_t* src, int rows, int w, int y0, const PageRec& rec,
                                   const uint16_t tpal[16], const uint16_t gpal[16], uint16_t* dst) {
  for (int j = 0; j < rows; j++) {
    int gx0 = 0, gx1 = 0;                                    // gray span of this row (pictures never share rows)
    for (int k = 0; k < rec.n; k++)
      if (y0 + j >= rec.r[k].y0 && y0 + j < rec.r[k].y1) { gx0 = rec.r[k].x0; gx1 = rec.r[k].x1; break; }
    const uint8_t* s = src + j * (w / 2);
    for (int x = 0; x < w; x += 2) {
      uint8_t v = s[x / 2];
      *dst++ = ((x >= gx0 && x < gx1) ? gpal : tpal)[v >> 4];
      *dst++ = ((x + 1 >= gx0 && x + 1 < gx1) ? gpal : tpal)[v & 15];
    }
  }
}

// progress helpers
static inline uint32_t clampPage(const Info& i, int64_t p) {
  if (p < 0) return 0;
  if (p >= (int64_t)i.pages) return i.pages - 1;
  return (uint32_t)p;
}
static inline uint32_t pageFromBar(const Info& i, int x, int x0, int w) {   // footer progress bar -> page
  if (w < 2 || i.pages == 0) return 0;
  int64_t rel = x - x0;
  if (rel < 0) rel = 0;
  if (rel > w - 1) rel = w - 1;
  return clampPage(i, rel * (int64_t)i.pages / w);
}
static inline int percent(const Info& i, uint32_t page) {
  return i.pages ? (int)(((uint64_t)(page + 1) * 100) / i.pages) : 0;
}

}  // namespace BooksCore
