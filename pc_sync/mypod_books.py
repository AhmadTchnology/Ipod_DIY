"""Convert EPUB / PDF / TXT / HTML books into MyPod book files (.mpb) for the iPod's reader.

The pod has no room for a PDF/EPUB parser or fonts (the Bluetooth stack needs the RAM), so the PC lays the
book out and renders every page as a 240x282 bitmap (16 levels of ink coverage). The pod only streams pages.
Format: see src/books_core.h.

    python mypod_books.py book.epub out.mpb [--size 15] [--font C:\\Windows\\Fonts\\georgia.ttf]
"""
import base64
import glob
import hashlib
import html
import io
import math
import os
import posixpath
import re
import struct
import sys
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
import zlib
from html.parser import HTMLParser

PAGE_W, PAGE_H = 240, 282
HDR_SIZE = 256
MARGIN_X, MARGIN_Y = 10, 8
REC_BYTES = 40                 # per-page record in version-2 books: picture rectangles (see src/books_core.h)
MAX_PICS_PER_PAGE = 4
SIZES = {"small": 13, "medium": 15, "large": 17}      # px; ~34 / 29 / 26 characters per line


class BookError(Exception):
    pass


class Cancelled(Exception):
    pass


# ------------------------------------------------------------------------------------------ text extraction
def decode_bytes(b):
    if b.startswith(b"\xef\xbb\xbf"):
        return b[3:].decode("utf-8", "replace")
    if b.startswith((b"\xff\xfe", b"\xfe\xff")):
        return b.decode("utf-16", "replace")
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        pass
    arabic = sum(1 for x in b if 0xC1 <= x <= 0xED)         # windows-1256 letters
    return b.decode("cp1256" if arabic > len(b) * 0.2 else "cp1252", "replace")


class _Html(HTMLParser):
    BLOCK = {"p", "div", "li", "blockquote", "section", "article", "tr", "pre", "dd", "dt", "figcaption",
             "td", "th", "ul", "ol", "table", "br", "hr"}
    HEAD = {"h1": "h1", "h2": "h2", "h3": "h2", "h4": "h2", "h5": "h2", "h6": "h2"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks, self.cur, self.kind, self.skip = [], [], "p", 0

    def flush(self):
        text = re.sub(r"\s+", " ", "".join(self.cur)).strip()
        if text:
            self.blocks.append((self.kind, text))
        self.cur, self.kind = [], "p"

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head", "title"):
            self.skip += 1
        elif tag in self.HEAD:
            self.flush()
            self.kind = self.HEAD[tag]
        elif tag in ("img", "image"):                           # <img src>, or <image xlink:href> inside an svg cover
            if not self.skip:
                d = dict(attrs)
                src = d.get("src") or d.get("xlink:href") or d.get("href")
                if src:
                    self.flush()
                    self.blocks.append(("img", src))            # resolved to bytes by the caller
        elif tag in self.BLOCK:
            self.flush()

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head", "title"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.HEAD or tag in self.BLOCK:
            self.flush()

    def handle_data(self, data):
        if not self.skip:
            self.cur.append(data)


def html_to_blocks(text):
    """-> (blocks, image count). Picture blocks are ("img", src) until the caller turns src into bytes."""
    p = _Html()
    p.feed(text)
    p.close()
    p.flush()
    return p.blocks, sum(1 for k, _ in p.blocks if k == "img")


def _resolve_images(blocks, loader):
    """("img", src) -> ("img", bytes); pictures that cannot be loaded (missing, svg, huge) are dropped."""
    out, dropped = [], 0
    for kind, v in blocks:
        if kind != "img":
            out.append((kind, v))
            continue
        data = None
        try:
            if v.startswith("data:"):
                head, _, payload = v.partition(",")
                if ";base64" in head:
                    data = base64.b64decode(payload)
            else:
                data = loader(v)
        except Exception:
            data = None
        if data and len(data) < 30_000_000 and not data.lstrip()[:5].lower() in (b"<?xml", b"<svg ") and data[:4] != b"<svg":
            out.append(("img", data))
        else:
            dropped += 1
    return out, dropped


def read_txt(path):
    text = decode_bytes(open(path, "rb").read()).replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    blank = sum(1 for l in lines if not l.strip())
    blocks = []
    if blank < len(lines) / 20:                              # no blank lines: every line is a paragraph
        blocks = [("p", re.sub(r"\s+", " ", l).strip()) for l in lines if l.strip()]
    else:
        for para in re.split(r"\n\s*\n", text):
            t = re.sub(r"\s+", " ", para).strip()
            if t:
                blocks.append(("p", t))
    return dict(title=os.path.splitext(os.path.basename(path))[0], author="", blocks=blocks, images=0)


def read_html(path):
    base = os.path.dirname(os.path.abspath(path))
    blocks, _ = html_to_blocks(decode_bytes(open(path, "rb").read()))

    def load(src):
        rel = urllib.parse.unquote(src.split("#")[0].split("?")[0])
        with open(os.path.join(base, rel), "rb") as f:
            return f.read()
    blocks, dropped = _resolve_images(blocks, load)
    return dict(title=os.path.splitext(os.path.basename(path))[0], author="", blocks=blocks,
                images=sum(1 for k, _ in blocks if k == "img"), dropped_images=dropped)


def read_epub(path):
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise BookError("not a valid EPUB (zip) file")
    try:
        cont = ET.fromstring(z.read("META-INF/container.xml"))
        rootfile = next(e for e in cont.iter() if e.tag.endswith("rootfile")).get("full-path")
        opf = ET.fromstring(z.read(rootfile))
    except Exception:
        raise BookError("EPUB has no readable package file")
    base = posixpath.dirname(rootfile)
    title = author = ""
    manifest, spine = {}, []
    for el in opf.iter():
        tag = el.tag.split("}")[-1]
        if tag == "title" and not title and (el.text or "").strip():
            title = el.text.strip()
        elif tag == "creator" and not author and (el.text or "").strip():
            author = el.text.strip()
        elif tag == "item":
            manifest[el.get("id")] = (el.get("href", ""), el.get("media-type", ""), el.get("properties", ""))
        elif tag == "itemref":
            spine.append(el.get("idref"))
    blocks, dropped = [], 0
    for idref in spine:
        href, mtype, props = manifest.get(idref, ("", "", ""))
        if not href or "nav" in props.split() or "html" not in mtype and "xml" not in mtype:
            continue
        name = posixpath.normpath(posixpath.join(base, urllib.parse.unquote(href.split("#")[0])))
        try:
            data = z.read(name)
        except KeyError:
            continue
        b, _ = html_to_blocks(decode_bytes(data))

        def load(src, name=name):
            rel = urllib.parse.unquote(src.split("#")[0].split("?")[0])
            return z.read(posixpath.normpath(posixpath.join(posixpath.dirname(name), rel)))
        b, d = _resolve_images(b, load)
        dropped += d
        blocks += b
    if not any(k != "img" for k, _ in blocks):
        raise BookError("no text found in this EPUB")
    return dict(title=title or os.path.splitext(os.path.basename(path))[0], author=author, blocks=blocks,
                images=sum(1 for k, _ in blocks if k == "img"), dropped_images=dropped)


_END = tuple('.!?:;"\')\u201d\u00bb\u061f\u06d4\u2026')


def _pdf_items(page, page_area):
    """One pypdf page -> ([("t", text) | ("img", bytes)] in the order they are drawn, pictures that failed)."""
    events, skipped = [], [0]
    try:
        imgs = {im.name.rsplit(".", 1)[0]: im for im in page.images}
    except Exception:
        imgs = {}

    def before(op, args, cm, tm):
        if op != b"Do" or not args:
            return
        im = imgs.get(str(args[0]).lstrip("/"))
        if im is None:
            return                                           # a form XObject / something that is not a picture
        w, h = math.hypot(cm[0], cm[1]), math.hypot(cm[2], cm[3])      # size on the page in points
        if w < 36 or h < 30:
            return                                           # decoration: bullets, rules, icons
        if page_area and w * h > page_area * 0.7:
            return                                           # a full-page scan behind an OCR text layer
        try:
            events.append(("img", im.data))
        except Exception:
            skipped[0] += 1

    def text(t, cm, tm, font, size):
        if t:
            events.append(("t", t))
    try:
        page.extract_text(visitor_operand_before=before, visitor_text=text)
    except Exception:
        events[:] = [("t", page.extract_text() or "")]
    items = []
    for kind, v in events:                                   # merge consecutive text chunks
        if kind == "t" and items and items[-1][0] == "t":
            items[-1] = ("t", items[-1][1] + v)
        else:
            items.append((kind, v))
    return items, skipped[0]


def pdf_blocks(pages):
    """Rebuild paragraphs (and keep pictures in place) from a PDF's pages. A page is a string or a list of
    ("t", text) / ("img", bytes). Page numbers and running headers/footers are dropped, hard-wrapped lines and
    hyphenated words are joined, and a short line that ends a sentence starts a new paragraph."""
    flat = []
    for p in pages:
        items = [("t", p)] if isinstance(p, str) else p
        ls = []
        for kind, v in items:
            if kind == "t":
                ls += [l.strip() for l in (v or "").replace("\r", "\n").split("\n")]
            else:
                ls.append(v)                                  # bytes = a picture
        flat.append(ls)
    freq = {}
    for ls in flat:
        ne_ = [l for l in ls if isinstance(l, str) and l]
        for l in set(ne_[:1] + ne_[-1:]):                     # headers/footers are the first and last line only
            freq[l] = freq.get(l, 0) + 1
    npages = max(1, len(flat))
    blocks, cur = [], ""
    for ls in flat:
        ne = [l for l in ls if isinstance(l, str) and l]
        lens = sorted(len(l) for l in ne)
        longest = lens[int(len(lens) * 0.8)] if lens else 0
        for l in ls:
            if isinstance(l, bytes):
                if cur:
                    blocks.append(("p", cur)); cur = ""
                blocks.append(("img", l))
                continue
            if not l:
                if cur:
                    blocks.append(("p", cur)); cur = ""
                continue
            if re.fullmatch(r"[-\u2013\u2014\s]*\d{1,4}[-\u2013\u2014\s]*|page \d+( of \d+)?", l, re.I):
                continue                                           # page number
            if npages > 4 and freq.get(l, 0) > npages * 0.4 and len(l) < 80:
                continue                                           # running header / footer
            if cur and cur.endswith("-") and l[:1].islower():
                cur = cur[:-1] + l                                  # hyphenated word
            else:
                cur = (cur + " " + l).strip()
            if len(l) < longest * 0.6 and cur.endswith(_END):
                blocks.append(("p", cur)); cur = ""
    if cur:
        blocks.append(("p", cur))
    return blocks


def read_pdf(path):
    pages, title, author, skipped = [], "", "", 0
    try:
        from pypdf import PdfReader
        r = PdfReader(path)
        if r.is_encrypted:
            try:
                r.decrypt("")
            except Exception:
                raise BookError("this PDF is password protected")
        md = r.metadata
        if md:
            title, author = (md.title or "").strip(), (md.author or "").strip()
        for p in r.pages:
            try:
                area = float(p.mediabox.width) * float(p.mediabox.height)
            except Exception:
                area = 0
            try:
                items, sk = _pdf_items(p, area)
            except Exception:
                try:
                    items, sk = [("t", p.extract_text() or "")], 0
                except Exception:
                    items, sk = [], 0
            pages.append(items)
            skipped += sk
    except ImportError:
        try:
            from pdfminer.high_level import extract_text
            pages = [[("t", t)] for t in (extract_text(path) or "").split("\f")]
        except ImportError:
            raise BookError("PDF support needs one package:  pip install pypdf")
    if sum(len(v.strip()) for items in pages for k, v in items if k == "t") < 40:
        raise BookError("this PDF has no text layer (scanned pages?) - the pod cannot read it")
    npages = len(pages)                                       # a picture repeated on many pages is a logo/decoration
    if npages > 3:
        seen = {}
        for items in pages:
            for h in {hashlib.md5(v).hexdigest() for k, v in items if k == "img"}:
                seen[h] = seen.get(h, 0) + 1
        limit = max(2, int(npages * 0.3))
        pages = [[(k, v) for k, v in items if not (k == "img" and seen[hashlib.md5(v).hexdigest()] > limit)] for items in pages]
    blocks = pdf_blocks(pages)
    return dict(title=title or os.path.splitext(os.path.basename(path))[0], author=author, blocks=blocks,
                images=sum(1 for k, _ in blocks if k == "img"), dropped_images=skipped)


def read_book(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".epub":
        return read_epub(path)
    if ext == ".pdf":
        return read_pdf(path)
    if ext in (".txt", ".text", ".md"):
        return read_txt(path)
    if ext in (".html", ".htm", ".xhtml"):
        return read_html(path)
    raise BookError(f"unsupported book format: {ext or 'no extension'} (use EPUB, PDF, TXT or HTML)")


# ------------------------------------------------------------------------------------------ fonts
def _font_dirs():
    dirs = []
    if os.name == "nt":
        dirs += [os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Microsoft\Windows\Fonts")]
    dirs += ["/System/Library/Fonts", "/System/Library/Fonts/Supplemental", "/Library/Fonts",
             os.path.expanduser("~/Library/Fonts"), "/usr/share/fonts", "/usr/local/share/fonts",
             os.path.expanduser("~/.fonts")]
    return [d for d in dirs if d and os.path.isdir(d)]


_FONT_INDEX = None


def find_font(names):
    global _FONT_INDEX
    if _FONT_INDEX is None:
        _FONT_INDEX = {}
        for d in _font_dirs():
            for p in glob.glob(os.path.join(d, "**", "*.*"), recursive=True):
                if p.lower().endswith((".ttf", ".otf", ".ttc")):
                    _FONT_INDEX.setdefault(os.path.basename(p).lower(), p)
    for n in names:
        if n.lower() in _FONT_INDEX:
            return _FONT_INDEX[n.lower()]
    return None


SERIF = [("georgia.ttf", "georgiab.ttf"), ("times.ttf", "timesbd.ttf"), ("cambria.ttc", None),
         ("Georgia.ttf", "Georgia Bold.ttf"), ("Times New Roman.ttf", "Times New Roman Bold.ttf"),
         ("LiberationSerif-Regular.ttf", "LiberationSerif-Bold.ttf"), ("NotoSerif-Regular.ttf", "NotoSerif-Bold.ttf"),
         ("DejaVuSerif.ttf", "DejaVuSerif-Bold.ttf")]
ARABIC = [("tahoma.ttf", "tahomabd.ttf"), ("arial.ttf", "arialbd.ttf"), ("segoeui.ttf", "segoeuib.ttf"),
          ("times.ttf", "timesbd.ttf"), ("Arial.ttf", "Arial Bold.ttf"), ("Times New Roman.ttf", "Times New Roman Bold.ttf"),
          ("NotoNaskhArabic-Regular.ttf", "NotoNaskhArabic-Bold.ttf"), ("NotoSansArabic-Regular.ttf", "NotoSansArabic-Bold.ttf"),
          ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf"), ("LiberationSans-Regular.ttf", "LiberationSans-Bold.ttf")]


def pick_fonts(rtl, user_font=None):
    """-> (regular_path, bold_path or None)"""
    if user_font and os.path.isfile(user_font):
        return user_font, None
    for reg, bold in (ARABIC if rtl else SERIF):
        p = find_font([reg])
        if p:
            return p, (find_font([bold]) if bold else None)
    return None, None


_RTL_RE = re.compile(r"[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufeff]")
_LAT_RE = re.compile(r"[A-Za-z\u00c0-\u024f\u0400-\u04ff]")


def is_rtl(text):
    s = text[:120]
    return len(_RTL_RE.findall(s)) > len(_LAT_RE.findall(s))


# ------------------------------------------------------------------------------------------ layout + render
class _Fonts:
    def __init__(self, size, user_font):
        from PIL import ImageFont, features
        self.ImageFont = ImageFont
        self.raqm = features.check("raqm")
        self.size = size
        self.user_font = user_font
        self.paths = {}
        self.cache = {}

    @property
    def reg_path(self):
        return self.paths.get(False, (None, None))[0]

    def _family(self, rtl):
        if rtl not in self.paths:                            # serif for Latin text, an Arabic-capable font for RTL
            self.paths[rtl] = pick_fonts(rtl, self.user_font)
        return self.paths[rtl]

    def get(self, bold=False, delta=0, rtl=False):
        key = (bold, delta, rtl)
        if key in self.cache:
            return self.cache[key]
        reg, bld = self._family(rtl)
        path = bld if bold and bld else reg
        px = self.size + delta + (0 if not bold or bld else 1)
        kw = {"layout_engine": self.ImageFont.Layout.RAQM} if self.raqm else {}
        try:
            f = self.ImageFont.truetype(path, px, **kw) if path else self.ImageFont.load_default(size=px)
        except Exception:
            f = self.ImageFont.load_default(size=px)
        self.cache[key] = f
        return f


class _Measure:
    def __init__(self, fonts):
        self.fonts = fonts
        self.cache = {}
        try:
            import arabic_reshaper
            from bidi.algorithm import get_display
            self._shape = lambda t: get_display(arabic_reshaper.reshape(t))
        except Exception:
            self._shape = None

    def visual(self, text, rtl):
        """text actually drawn for a logical line (only needed when libraqm is missing)"""
        if rtl and not self.fonts.raqm and self._shape:
            return self._shape(text)
        return text

    def width(self, font, text, rtl):
        key = (id(font), text, rtl)
        w = self.cache.get(key)
        if w is None:
            try:
                if self.fonts.raqm:
                    w = font.getlength(text, direction="rtl" if rtl else "ltr", language="ar" if rtl else None)
                else:
                    w = font.getlength(self.visual(text, rtl))
            except Exception:
                w = font.getlength(text)
            if len(self.cache) > 50000:
                self.cache.clear()
            self.cache[key] = w
        return w


def _wrap(meas, font, text, rtl, max_w, first_indent=0):
    """greedy word wrap -> list of lines (logical order)"""
    words = text.split(" ")
    space = meas.width(font, " ", rtl) or font.size * 0.3
    lines, cur, cur_w, limit = [], [], 0.0, max_w - first_indent
    for w in words:
        ww = meas.width(font, w, rtl)
        if ww > limit and not cur:                              # a single over-long word: split by characters
            part = ""
            for ch in w:
                if meas.width(font, part + ch, rtl) > limit and part:
                    lines.append(part); part = ch; limit = max_w
                else:
                    part += ch
            cur, cur_w = [part], meas.width(font, part, rtl)
            continue
        add = ww if not cur else ww + space
        if cur_w + add <= limit or not cur:
            cur.append(w); cur_w += add
        else:
            lines.append(" ".join(cur))
            limit = max_w
            cur, cur_w = [w], ww
    if cur:
        lines.append(" ".join(cur))
    return lines


def layout(book, size=15, user_font=None, progress=None, cancel=None):
    """-> (pages, rtl_book, fonts). pages = list of op lists: (x, y, text, font, rtl)"""
    blocks = book["blocks"]
    tblocks = [(k, t) for k, t in blocks if k != "img"]
    rtl_chars = sum(len(t) for _, t in tblocks if is_rtl(t))
    total_chars = sum(len(t) for _, t in tblocks) or 1
    rtl_book = rtl_chars > total_chars * 0.5
    fonts = _Fonts(size, user_font)
    if rtl_chars and not fonts.raqm:
        try:
            import arabic_reshaper, bidi  # noqa
        except Exception:
            raise BookError("Arabic/Hebrew text needs libraqm in Pillow (update Pillow: pip install -U Pillow) "
                            "or: pip install arabic-reshaper python-bidi")
    meas = _Measure(fonts)
    lh = int(round(size * 1.38))
    max_w = PAGE_W - 2 * MARGIN_X
    avail = PAGE_H - 2 * MARGIN_Y
    pages, ops, y = [], [], MARGIN_Y

    def new_page():
        nonlocal ops, y
        if ops:
            pages.append(ops)
        ops, y = [], MARGIN_Y

    def place(lines, font, rtl, center=False, indent=0, bold=False):
        nonlocal y
        for i, ln in enumerate(lines):
            w = meas.width(font, ln, rtl)
            if center:
                x = (PAGE_W - w) / 2
            elif rtl:
                x = PAGE_W - MARGIN_X - w - (indent if i == 0 else 0)
            else:
                x = MARGIN_X + (indent if i == 0 else 0)
            ops.append((x, y, ln, font, rtl))
            y += lh

    # title page
    if book.get("title"):
        trtl = is_rtl(book["title"])
        tf = fonts.get(True, 5, trtl)
        tl = _wrap(meas, tf, book["title"], trtl, max_w)
        y = max(MARGIN_Y, int(avail * 0.28))
        place(tl, tf, trtl, center=True)
        y += lh
        if book.get("author"):
            artl = is_rtl(book["author"])
            af = fonts.get(False, 0, artl)
            place(_wrap(meas, af, book["author"], artl, max_w), af, artl, center=True)
        new_page()

    after_heading = True
    n = len(blocks)
    for bi, (kind, text) in enumerate(blocks):
        if cancel and cancel():
            raise Cancelled()
        if progress and bi % 25 == 0:
            progress(bi, n)
        if kind == "img":                                         # a picture, exactly where the book puts it
            img = _prep_image(text, max_w, avail)                  # (for pictures the "text" is the file's bytes)
            if img is None:
                continue
            n_img = sum(1 for o in ops if o[0] == "IMG")
            room = MARGIN_Y + avail - y
            if img.height > room or n_img >= MAX_PICS_PER_PAGE:
                if ops and n_img < MAX_PICS_PER_PAGE and room >= 60 and room >= 0.6 * img.height:
                    from PIL import Image
                    img = img.resize((max(1, round(img.width * room / img.height)), room), Image.LANCZOS)   # squeeze into the gap
                else:
                    new_page()
            ops.append(("IMG", (PAGE_W - img.width) // 2, y, img))
            y += img.height + int(lh * 0.5)
            after_heading = True
            continue
        rtl = is_rtl(text)
        if kind in ("h1", "h2"):
            hf = fonts.get(True, 2 if kind == "h1" else 1, rtl)
            lines = _wrap(meas, hf, text, rtl, max_w)
            need = len(lines) * lh + lh + 2 * lh                 # heading + gap + room for 2 body lines
            if kind == "h1" and ops:
                new_page()
            elif ops and y + need > MARGIN_Y + avail:
                new_page()
            elif ops:
                y += int(lh * 0.6)
            place(lines, hf, rtl, center=True)
            y += int(lh * 0.4)
            after_heading = True
            continue
        indent = 0 if after_heading else int(size * 1.2)
        body = fonts.get(False, 0, rtl)
        lines = _wrap(meas, body, text, rtl, max_w, indent)
        after_heading = False
        i = 0
        while i < len(lines):
            room = (MARGIN_Y + avail - y) // lh
            if room <= 0:
                new_page(); continue
            take = lines[i:i + room]
            if len(take) < len(lines) - i and len(take) == 1 and i == 0 and ops:    # avoid a lone first line
                new_page(); continue
            if len(take) < len(lines) - i and (len(lines) - i - len(take)) == 1 and len(take) > 2:
                take = take[:-1]                                 # avoid a lone last line on the next page
            place(take, body, rtl, indent=indent if i == 0 else 0)
            i += len(take)
            if i < len(lines):
                new_page()
        y += int(lh * 0.35)
    if ops:
        pages.append(ops)
    if not pages:
        raise BookError("the book has no text")
    return pages, rtl_book, fonts


def _prep_image(data, max_w, max_h):
    """picture bytes -> grayscale PIL image that fits max_w x max_h (None if unreadable or just decoration)."""
    from PIL import Image, ImageOps
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
    except Exception:
        return None
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
        bg.alpha_composite(im)
        im = bg
    im = im.convert("L")
    w, h = im.size
    if w < 24 or h < 24 or w * h < 1500:
        return None
    scale = min(max_w / w, max_h / h, 1.0)                       # never enlarged: that only blurs
    if scale < 1.0:
        im = im.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.LANCZOS)
    return ImageOps.autocontrast(im, cutoff=1)


_GRAY_PAL = None


def _gray16(img):
    """grayscale picture -> bytes of levels 0..15 (0 black, 15 white), Floyd-Steinberg dithered"""
    global _GRAY_PAL
    from PIL import Image
    if _GRAY_PAL is None:
        pal = Image.new("P", (1, 1))
        pal.putpalette([v * 17 for v in range(16) for _ in range(3)])
        _GRAY_PAL = pal
    try:
        q = img.convert("RGB").quantize(palette=_GRAY_PAL, dither=Image.Dither.FLOYDSTEINBERG)
    except AttributeError:                                       # older Pillow
        q = img.convert("RGB").quantize(palette=_GRAY_PAL, dither=1)
    out = bytearray(min(15, v) for v in q.tobytes())
    for i, v in enumerate(img.tobytes()):                        # error diffusion leaks faint dots into flat areas:
        if v >= 250:                                             # keep white backgrounds / black fills exactly white / black
            out[i] = 15
        elif v <= 5:
            out[i] = 0
    return bytes(out)


_Q = bytes((v * 15 + 127) // 255 for v in range(256))


def render_page_ex(ops, fonts):
    """-> (packed 4-bit page, picture rectangles [(x0, x1, y0, y1)]).
    Text pixels hold INK coverage (the pod tints them with the theme); inside a picture rectangle the
    pixels hold GRAY levels (shown as they are, whatever the theme)."""
    from PIL import Image, ImageDraw
    im = Image.new("L", (PAGE_W, PAGE_H), 0)
    d = ImageDraw.Draw(im)
    meas = None
    for op in ops:
        if op[0] == "IMG":
            continue
        x, y, text, font, rtl = op
        if fonts.raqm:
            d.text((x, y), text, font=font, fill=255, direction="rtl" if rtl else "ltr", language="ar" if rtl else None)
        else:
            if meas is None:
                meas = _Measure(fonts)
            d.text((x, y), meas.visual(text, rtl), font=font, fill=255)
    q = bytearray(im.tobytes().translate(_Q))
    rects = []
    for op in ops:
        if op[0] != "IMG":
            continue
        _, x, y, img = op
        g = _gray16(img)
        w, h = img.size
        for r in range(h):
            q[(y + r) * PAGE_W + x:(y + r) * PAGE_W + x + w] = g[r * w:(r + 1) * w]
        rects.append((x, x + w, y, y + h))
    hi, lo = q[0::2], q[1::2]
    return bytes((a << 4) | b for a, b in zip(hi, lo)), rects


def render_page(ops, fonts):
    return render_page_ex(ops, fonts)[0]


def page_record(rects):
    """40-byte per-page record of version-2 books: count, then up to 4 rectangles (x0, x1, y0, y1)"""
    rec = bytearray(REC_BYTES)
    rec[0] = min(len(rects), MAX_PICS_PER_PAGE)
    for i, (x0, x1, y0, y1) in enumerate(rects[:MAX_PICS_PER_PAGE]):
        struct.pack_into("<HHHH", rec, 4 + i * 8, x0, x1, y0, y1)
    return bytes(rec)


def page_to_image(packed):
    """packed 4-bit page -> PIL 'L' image (for previews / tests)"""
    from PIL import Image
    out = bytearray()
    for v in packed:
        out.append((v >> 4) * 17)
        out.append((v & 15) * 17)
    return Image.frombytes("L", (PAGE_W, PAGE_H), bytes(out))


def _cut(s, n):
    b = s.encode("utf-8")[:n - 1]
    return b.decode("utf-8", "ignore").encode("utf-8")


def make_header(title, author, pages, rtl, version=1):
    h = bytearray(HDR_SIZE)
    h[0:4] = b"MPBK"
    struct.pack_into("<HHHBB", h, 4, version, PAGE_W, PAGE_H, 4, 1 if rtl else 0)
    struct.pack_into("<III", h, 12, pages, PAGE_W * PAGE_H // 2, HDR_SIZE)
    t, a = _cut(title, 96), _cut(author, 64)
    h[24:24 + len(t)] = t
    h[120:120 + len(a)] = a
    return bytes(h)


def read_header(b):
    if len(b) < HDR_SIZE or b[:4] != b"MPBK":
        raise BookError("not a MyPod book file")
    ver, w, h, bpp, flags = struct.unpack_from("<HHHBB", b, 4)
    pages, pbytes, off = struct.unpack_from("<III", b, 12)
    rec = REC_BYTES if ver >= 2 else 0
    return dict(version=ver, w=w, h=h, bpp=bpp, rtl=bool(flags & 1), pages=pages, page_bytes=pbytes, data_off=off,
                rec_bytes=rec, stride=pbytes + rec,
                title=b[24:120].split(b"\0")[0].decode("utf-8", "replace"),
                author=b[120:184].split(b"\0")[0].decode("utf-8", "replace"))


def read_page(data, hdr, index):
    """-> (packed 4-bit bitmap, picture rectangles) of page `index` of a whole .mpb file in memory"""
    off = hdr["data_off"] + index * hdr["stride"]
    rects = []
    if hdr["rec_bytes"]:
        n = min(data[off], MAX_PICS_PER_PAGE)
        rects = [struct.unpack_from("<HHHH", data, off + 4 + i * 8) for i in range(n)]
    return data[off + hdr["rec_bytes"]:off + hdr["rec_bytes"] + hdr["page_bytes"]], rects


def page_rgb(packed, rects, bg=(16, 16, 20), fg=(232, 232, 236)):
    """What the pod shows for a page: text tinted with the theme colours, pictures in their own grays."""
    from PIL import Image
    pal_t = [tuple(int(bg[c] + (fg[c] - bg[c]) * v / 15) for c in range(3)) for v in range(16)]
    pal_g = [(v * 17,) * 3 for v in range(16)]
    out = bytearray()
    row_rect = {}
    for (x0, x1, y0, y1) in rects:
        for y in range(y0, y1):
            row_rect[y] = (x0, x1)
    for y in range(PAGE_H):
        base = y * (PAGE_W // 2)
        gx0, gx1 = row_rect.get(y, (0, 0))
        for i in range(PAGE_W // 2):
            v = packed[base + i]
            for k, nib in enumerate((v >> 4, v & 15)):
                x = i * 2 + k
                out += bytes(pal_g[nib] if gx0 <= x < gx1 else pal_t[nib])
    return Image.frombytes("RGB", (PAGE_W, PAGE_H), bytes(out))


def device_file_name(title, author, size, source_size=0):
    try:
        from mypod_media import to_ascii
    except Exception:
        to_ascii = lambda s: unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", to_ascii(title).lower()).strip("-")[:14].strip("-") or "book"
    h = zlib.crc32(f"{title}|{author}|{size}|{source_size}".encode("utf-8")) & 0xFFFFFFFF
    return f"{slug}_{h:08x}.mpb"


def convert_book(src, out_path, size=15, user_font=None, progress=None, cancel=None):
    """Convert src (EPUB/PDF/TXT/HTML) to out_path (.mpb).
    Returns dict(title, author, pages, rtl, images, images_skipped, bytes, font)."""
    book = read_book(src)
    pages, rtl, fonts = layout(book, size, user_font,
                               progress=(lambda a, b: progress(a / max(1, b) * 0.4)) if progress else None, cancel=cancel)
    used = sum(1 for ops in pages for op in ops if op[0] == "IMG")
    wanted = sum(1 for k, _ in book["blocks"] if k == "img")
    version = 2 if used else 1                                   # books without pictures stay readable by older firmware
    tmp = out_path + ".part"
    try:
        with open(tmp, "wb") as f:
            f.write(make_header(book["title"], book["author"], len(pages), rtl, version))
            for i, ops in enumerate(pages):
                if cancel and cancel():
                    raise Cancelled()
                data, rects = render_page_ex(ops, fonts)
                if version == 2:
                    f.write(page_record(rects))
                f.write(data)
                if progress and i % 5 == 0:
                    progress(0.4 + 0.6 * i / len(pages))
        os.replace(tmp, out_path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return dict(title=book["title"], author=book["author"], pages=len(pages), rtl=rtl, images=used,
                images_skipped=wanted - used + book.get("dropped_images", 0),
                bytes=os.path.getsize(out_path), font=fonts.reg_path)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src"); ap.add_argument("out")
    ap.add_argument("--size", type=int, default=15); ap.add_argument("--font")
    a = ap.parse_args()
    info = convert_book(a.src, a.out, a.size, a.font, progress=lambda p: print(f"\r{p * 100:3.0f}%", end=""))
    print("\n", info)
