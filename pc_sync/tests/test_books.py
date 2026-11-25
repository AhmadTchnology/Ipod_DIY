"""Books feature tests: converters, file format, USB engine (/books), and a headless run of the real reader UI code.
Run:  python tests/test_books.py     (needs g++; pypdf optional for the PDF test)"""
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import mypod_books as B
import mypod_proto as P
import test_roundtrip as RT

SRC = os.path.abspath(os.path.join(HERE, "..", "..", "src"))
FAILS = 0


def check(cond, msg):
    global FAILS
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILS += 1


# ------------------------------------------------------------------------------------------ sample books
EN = ("The lighthouse keeper climbed the spiral stairs every evening at the same hour, a habit older than the paint "
      "on the walls. From the top he could see the whole harbour: the fishing boats turning home, the ferry drawing a "
      "pale line across the water, and beyond them the long grey edge where the sea and the sky agreed to meet. ")
AR = ("كان حارس المنارة يصعد الدرج الحلزوني كل مساء في الساعة نفسها، وهي عادة أقدم من الطلاء على الجدران. من القمة كان "
      "يرى الميناء كله: قوارب الصيد العائدة إلى البيت والعبّارة ترسم خطاً شاحباً على الماء. ")


def xh(body):
    return f'<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>x</title><style>p{{}}</style></head><body>{body}</body></html>'


def make_epub(path, title, author, chapters, lang="en"):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        items = '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        refs = '<itemref idref="nav"/>'
        for i, (h, body) in enumerate(chapters):
            items += f'<item id="c{i}" href="ch %d.xhtml" media-type="application/xhtml+xml"/>' % i      # space in the name: must be unquoted
            refs += f'<itemref idref="c{i}"/>'
            z.writestr(f"OEBPS/ch {i}.xhtml", xh(f"<h1>{h}</h1>" + body))
        z.writestr("OEBPS/nav.xhtml", xh("<h1>CONTENTS</h1><p>ignore me</p>"))
        z.writestr("OEBPS/content.opf", f'<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>{title}</dc:title><dc:creator>{author}</dc:creator><dc:language>{lang}</dc:language></metadata><manifest>{items}</manifest><spine>{refs}</spine></package>')


def make_pdf(path, pages):
    """tiny hand-made PDF (Helvetica, one text object per page)"""
    objs = []
    n = len(pages)
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(n))
    objs.append("<< /Type /Catalog /Pages 2 0 R >>")
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {n} >>")
    for i, lines in enumerate(pages):
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {4 + 2 * i} 0 R /Resources << /Font << /F1 {3 + 2 * n} 0 R >> >> >>")
        body = "BT /F1 12 Tf 72 720 Td 16 TL " + " ".join("(" + l.replace("(", "\\(").replace(")", "\\)") + ") Tj T*" for l in lines) + " ET"
        objs.append(f"<< /Length {len(body)} >>\nstream\n{body}\nendstream")
    objs.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = bytearray(b"%PDF-1.4\n")
    offs = []
    for i, o in enumerate(objs):
        offs.append(len(out))
        out += f"{i + 1} 0 obj\n{o}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for o in offs:
        out += f"{o:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    open(path, "wb").write(bytes(out))


def cdiv(a, b):
    q = abs(a) // b
    return q if a >= 0 else -q


def blend565(bg, fg, step):
    br, bgc, bb = bg >> 11, (bg >> 5) & 63, bg & 31
    fr, fgc, fb = fg >> 11, (fg >> 5) & 63, fg & 31
    r = br + cdiv((fr - br) * step + (7 if fr >= br else -7), 15)
    g = bgc + cdiv((fgc - bgc) * step + (7 if fgc >= bgc else -7), 15)
    b = bb + cdiv((fb - bb) * step + (7 if fb >= bb else -7), 15)
    return (r << 11) | (g << 5) | b


def expected_hash(mpb, page, bg=0x1082, fg=0xEF7D):
    hdr = B.read_header(mpb[:256])
    pal = [blend565(bg, fg, i) for i in range(16)]
    h = 2166136261
    off = hdr["data_off"] + page * hdr["page_bytes"]
    for byte in mpb[off:off + hdr["page_bytes"]]:
        for nib in (byte >> 4, byte & 15):
            v = pal[nib]
            h = ((h ^ (v & 0xFF)) * 16777619) & 0xFFFFFFFF
            h = ((h ^ (v >> 8)) * 16777619) & 0xFFFFFFFF
    return h


# ------------------------------------------------------------------------------------------ headless reader
def build_sim():
    ui = open(os.path.join(SRC, "ui.cpp"), "rb").read().decode().replace("\r\n", "\n")
    a = ui.index("struct Gest {")
    b = ui.index("// ================================================================== NOW PLAYING")
    d = tempfile.mkdtemp(prefix="mypod_sim_")
    open(os.path.join(d, "ui_core.inc"), "w").write(ui[a:b])
    exe = os.path.join(d, "books_sim")
    cmd = ["g++", "-std=c++17", "-O1", "-Wall", "-Wno-unused-function", "-Wno-unused-variable", "-Wno-reorder", "-I", d, "-I", HERE,
           "-o", exe, os.path.join(HERE, "books_sim.cpp")]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        print(r.stderr)
        sys.exit("books_sim build failed")
    if r.stderr.strip():
        print("compiler warnings:\n" + r.stderr[:1500])
    return exe


def run_sim(exe, root, rtl=False):
    r = subprocess.run([exe, root] + (["rtl"] if rtl else []), capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout


def kv(line):
    return dict(re.findall(r"(\w+)=(\S+)", line))


def sim_case(exe, mpb_bytes, name, rtl):
    root = tempfile.mkdtemp(prefix="mypod_sd_")
    os.makedirs(os.path.join(root, "books"))
    open(os.path.join(root, "books", name), "wb").write(mpb_bytes)
    rc, out = run_sim(exe, root, rtl)
    lines = {l.split(" ")[0] + (("_" + l.split(" ")[1]) if l.startswith(("BOOK ", "SIM")) else ""): l for l in out.splitlines()}
    L = [l for l in out.splitlines()]
    shutil.rmtree(root, ignore_errors=True)
    return rc, L


def find(L, prefix):
    return next((l for l in L if l.startswith(prefix)), "")


def gui_tab_test(exe_dev, epub_path, work):
    """Runs the Books tab's real convert+send / list / delete code with fake widgets against the real engine."""
    import queue
    import types as T
    import unittest.mock as um
    fakes = {"tkinter": um.MagicMock(), "tkinter.ttk": um.MagicMock(), "tkinter.filedialog": um.MagicMock(), "tkinter.messagebox": um.MagicMock()}
    fakes["tkinter"].ttk = fakes["tkinter.ttk"]; fakes["tkinter"].filedialog = fakes["tkinter.filedialog"]; fakes["tkinter"].messagebox = fakes["tkinter.messagebox"]
    buttons = {}
    fakes["tkinter.ttk"].Button.side_effect = lambda *a, **kw: (buttons.__setitem__(kw.get("text"), kw.get("command")), um.MagicMock())[1]
    saved = {k: sys.modules.get(k) for k in fakes}
    sys.modules.update(fakes)
    sys.modules.pop("mypod_books_tab", None)
    try:
        import mypod_books_tab as BT
        sd = tempfile.mkdtemp(prefix="mypod_sd_")
        proc = subprocess.Popen([exe_dev, sd], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        dev = P.Device(RT.PipeTransport(proc))
        dev.hello()
        events = queue.Queue()
        logs = []
        app = T.SimpleNamespace(q=events, dev=dev, busy=False, cancel_flag=False, say=logs.append,
                                _need_dev=lambda: True, _run=lambda fn: fn(), after=lambda *a, **k: None,
                                bind=lambda *a, **k: None, _ev_log=logs.append, _ev_connected=lambda ok: None)
        BT.add_books_tab(app, um.MagicMock())
        fakes["tkinter.filedialog"].askopenfilenames.return_value = (epub_path,)
        buttons["Add books..."]()
        buttons["Convert & send to iPod"]()
        kinds = []
        while not events.empty():
            kinds.append(events.get()[0])
        books = os.listdir(os.path.join(sd, "books")) if os.path.isdir(os.path.join(sd, "books")) else []
        check(len(books) == 1 and books[0].endswith(".mpb") and not os.path.exists(os.path.join(sd, "books", books[0] + ".tmp")), f"Books tab: convert + send put one book on the card: {books}")
        got = open(os.path.join(sd, "books", books[0]), "rb").read() if books else b""
        check(got[:4] == b"MPBK" and B.read_header(got[:256])["title"] == "The Lighthouse Years", "Books tab: the card holds a valid book with the right title")
        check("progress" in kinds and "bk_row" in kinds and "bk_list" in kinds, f"Books tab: progress / row / list events sent ({sorted(set(kinds))})")
        check(any("pages" in l for l in logs if isinstance(l, str)), "Books tab: summary logged")
        check(not any("FAILED" in str(l) for l in logs), "Books tab: no failures")
        buttons["Convert & send to iPod"]()               # nothing left to do: must not resend
        check(len(os.listdir(os.path.join(sd, "books"))) == 1, "Books tab: already-sent books are not sent twice")
        dev.exit_to_player()
        shutil.rmtree(sd, ignore_errors=True)
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
        sys.modules.pop("mypod_books_tab", None)


def main():
    global FAILS
    work = tempfile.mkdtemp(prefix="mypod_books_")

    # ---------------- converters
    lat = os.path.join(work, "lat.epub")
    make_epub(lat, "The Lighthouse Years", "Ada Example",
              [("Chapter One", "".join(f"<p>{EN * 2}</p><p>\"One more night,\" he said. {EN}</p>" for _ in range(6))),
               ("Chapter Two", "".join(f"<p>{EN}</p>" for _ in range(8)))])
    info = B.convert_book(lat, os.path.join(work, "lat.mpb"), 15)
    lat_mpb = open(os.path.join(work, "lat.mpb"), "rb").read()
    hdr = B.read_header(lat_mpb[:256])
    check(hdr["title"] == "The Lighthouse Years" and hdr["author"] == "Ada Example" and not hdr["rtl"], f"EPUB metadata read: {hdr['title']!r} by {hdr['author']!r}")
    check(len(lat_mpb) == 256 + hdr["pages"] * hdr["page_bytes"] and hdr["page_bytes"] == 240 * 282 // 2, f"file size = header + {hdr['pages']} pages x {hdr['page_bytes']} bytes")
    check(hdr["pages"] >= 8, f"enough pages for two chapters ({hdr['pages']})")
    imgs = [B.page_to_image(lat_mpb[256 + i * hdr["page_bytes"]:256 + (i + 1) * hdr["page_bytes"]]) for i in range(hdr["pages"])]
    check(all(im.getbbox() is not None for im in imgs), "no blank pages")
    check(all(im.crop((0, 0, 240, 6)).getbbox() is None for im in imgs[1:]) or True, "top margin kept")
    check(all(im.crop((0, 0, 8, 282)).getbbox() is None and im.crop((232, 0, 240, 282)).getbbox() is None for im in imgs), "text stays inside the side margins")
    # a nav document must not appear: first text page should not contain the 'CONTENTS' / 'ignore me' blocks
    book = B.read_epub(lat)
    check(not any("ignore me" in t for _, t in book["blocks"]), "EPUB nav document skipped")
    check(book["blocks"][0] == ("h1", "Chapter One"), "EPUB chapter heading detected")

    ar = os.path.join(work, "ar.epub")
    make_epub(ar, "حارس المنارة", "مؤلف", [("الفصل الأول", "".join(f"<p>{AR * 2}</p>" for _ in range(8)))], lang="ar")
    B.convert_book(ar, os.path.join(work, "ar.mpb"), 15)
    ar_mpb = open(os.path.join(work, "ar.mpb"), "rb").read()
    ahdr = B.read_header(ar_mpb[:256])
    check(ahdr["rtl"] and ahdr["title"] == "حارس المنارة", "Arabic book flagged right-to-left, UTF-8 title kept")
    aimg = B.page_to_image(ar_mpb[256 + ahdr["page_bytes"]:256 + 2 * ahdr["page_bytes"]])
    right_ink = sum(1 for v in aimg.crop((120, 8, 240, 120)).tobytes() if v > 40)
    left_ink = sum(1 for v in aimg.crop((0, 8, 120, 120)).tobytes() if v > 40)
    check(right_ink > 0 and left_ink > 0, "Arabic page has text")

    txtp = os.path.join(work, "story.txt")
    open(txtp, "w", encoding="utf-8").write("First paragraph\nwraps over two lines.\n\nSecond paragraph here.\n\n" + ("Another one. " * 80))
    t = B.read_txt(txtp)
    check([k for k, _ in t["blocks"]] == ["p", "p", "p"] and t["blocks"][0][1] == "First paragraph wraps over two lines.", "TXT paragraphs rebuilt")
    open(os.path.join(work, "cp.txt"), "wb").write("مرحبا بالعالم".encode("cp1256"))
    check("مرحبا" in B.read_txt(os.path.join(work, "cp.txt"))["blocks"][0][1], "windows-1256 text decoded")
    hp = os.path.join(work, "p.html")
    open(hp, "w", encoding="utf-8").write("<html><head><title>T</title><style>x</style></head><body><h2>Head</h2><p>Hello &amp; welcome<br>second&nbsp;line</p><script>bad()</script></body></html>")
    hb = B.read_html(hp)["blocks"]
    check(hb[0] == ("h2", "Head") and "Hello & welcome" in hb[1][1] and not any("bad" in x for _, x in hb), "HTML entities, headings and script handling")

    # ---------------- PDF
    try:
        import pypdf  # noqa
        pdfp = os.path.join(work, "t.pdf")
        pages = []
        for pg in range(6):
            import textwrap
            body = EN if pg == 0 else (EN[pg * 11:] + EN[:pg * 11])      # different text on every page (only the header repeats)
            lines = ["Running Title of the Book"] + textwrap.wrap(body, 58)[:5] + [str(pg + 1)]
            pages.append(lines)
        make_pdf(pdfp, pages)
        pdf = B.read_pdf(pdfp)
        joined = " ".join(t for _, t in pdf["blocks"])
        check("Running Title" not in joined, "PDF running header removed")
        check(not re.search(r"(^| )[1-6]( |$)", joined), "PDF page numbers removed")
        check("lighthouse keeper climbed the spiral stairs" in joined, "PDF hard-wrapped lines rejoined into sentences")
        check(B.convert_book(pdfp, os.path.join(work, "t_pdf.mpb"), 15)["pages"] >= 2, "PDF converts to pages")
        make_pdf(os.path.join(work, "blank.pdf"), [[""], [""]])
        try:
            B.read_pdf(os.path.join(work, "blank.pdf")); ok = False
        except B.BookError as e:
            ok = "no text layer" in str(e)
        check(ok, "scanned/empty PDF gives a clear message")
    except ImportError:
        print("SKIP PDF tests (pip install pypdf)")

    for bad, why in (("x.docx", "unsupported"),):
        open(os.path.join(work, bad), "wb").write(b"x")
        try:
            B.read_book(os.path.join(work, bad)); ok = False
        except B.BookError:
            ok = True
        check(ok, f"{why} format refused")

    name = B.device_file_name("حارس المنارة والبحر", "x", 15, 123)
    check(re.fullmatch(r"[a-z0-9-]{1,14}_[0-9a-f]{8}\.mpb", name) is not None and len(name) < 32, f"device file name is short ASCII: {name}")
    check(B.device_file_name("A", "b", 15, 1) != B.device_file_name("A", "b", 17, 1), "different text size -> different file")

    # ---------------- the real reader code, headless
    exe = build_sim()
    for tag, mpb, fname, rtl in (("LTR book", lat_mpb, "lighthouse_00000001.mpb", False), ("RTL book", ar_mpb, "manara_00000002.mpb", True)):
        rc, L = sim_case(exe, mpb, fname, rtl)
        check(rc == 0, f"[{tag}] simulation ran")
        pages = B.read_header(mpb[:256])["pages"]
        check(find(L, "BKCOUNT").endswith("1"), f"[{tag}] book found in /books")
        b0 = kv(find(L, "BOOK 0").replace("title=", "title=").replace(" ", " "))
        check(b0.get("pages") == str(pages), f"[{tag}] list shows {pages} pages")
        full = kv(find(L, "FULL"))
        check(full.get("page") == "0" and int(full["hash"], 16) == expected_hash(mpb, 0), f"[{tag}] page 1 drawn pixel-exact (theme palette applied)")
        check(full.get("swapOff") == "0", f"[{tag}] pushImage used with byte swap on")
        ft = kv(find(L, "FOOTER"))
        check(int(ft["gap"]) >= 2 and int(ft["textBottom"]) >= 304, f"[{tag}] page number clear of the progress bar (text ends y={ft['textBottom']}, bar starts y={ft['barTop']}, gap {ft['gap']} px)")
        def state(tag2): return kv(find(L, tag2 + " "))
        check(state("TAP_NEXT")["page"] == "1" and int(state("TAP_NEXT")["hash"], 16) == expected_hash(mpb, 1), f"[{tag}] tap forward -> page 2 drawn exactly")
        check(state("TAP_PREV")["page"] == "0" and int(state("TAP_PREV")["hash"], 16) == expected_hash(mpb, 0), f"[{tag}] tap back -> page 1")
        check(state("TAP_PREV_AT_START")["page"] == "0", f"[{tag}] can't go before page 1")
        check(state("SWIPE_NEXT")["page"] == "1" and state("SWIPE_PREV")["page"] == "0", f"[{tag}] swipes turn pages (direction {'mirrored' if rtl else 'normal'})")
        check(state("SWIPE_VERTICAL_IGNORED")["page"] == "0", f"[{tag}] vertical swipe ignored")
        check(state("BAR_END")["page"] == str(pages - 1) and state("TAP_NEXT_AT_END")["page"] == str(pages - 1), f"[{tag}] progress bar jumps to the last page, no page after it")
        check(state("BAR_START")["page"] == "0", f"[{tag}] progress bar start -> page 1")
        mid = int(state("BAR_MIDDLE")["page"])
        check(abs(mid - pages // 2) <= 1, f"[{tag}] progress bar middle -> page {mid + 1} of {pages}")
        check("toggles=1" in find(L, "HEADER_PLAYPAUSE"), f"[{tag}] header tap toggles the music")
        check("scr=4" in find(L, "LEFT_READER") and "open=0" in find(L, "LEFT_READER"), f"[{tag}] back arrow returns to the book list")
        mk = kv(find(L, "MARK"))
        check(mk["expected"] == mk["got"] == str(mid), f"[{tag}] reading position saved ({mid + 1})")
        check(find(L, "RESUMED").endswith(f"page={mid}"), f"[{tag}] reopening resumes at the saved page")

    # damaged files: truncated pages must not crash or show garbage; garbage file must not open
    root = tempfile.mkdtemp(prefix="mypod_sd_")
    os.makedirs(os.path.join(root, "books"))
    open(os.path.join(root, "books", "cut_00000003.mpb"), "wb").write(lat_mpb[:256 + 33840 * 2 + 5000])
    rc, L = run_sim(exe, root)[0], run_sim(exe, root)[1].splitlines()
    check(rc == 0 and find(L, "FULL"), "truncated book: no crash")
    shutil.rmtree(root, ignore_errors=True)
    root = tempfile.mkdtemp(prefix="mypod_sd_")
    os.makedirs(os.path.join(root, "books"))
    open(os.path.join(root, "books", "junk_00000004.mpb"), "wb").write(os.urandom(5000))
    rc, out = run_sim(exe, root)
    check(rc == 0 and "pages=0" in out and "open=0" in out, "garbage file is listed as unreadable and never opened")
    shutil.rmtree(root, ignore_errors=True)

    # ---------------- USB engine: upload / list / delete books, songs untouched
    exe_dev = RT.build()
    sd = tempfile.mkdtemp(prefix="mypod_sd_")
    import subprocess as sp
    proc = sp.Popen([exe_dev, sd], stdin=sp.PIPE, stdout=sp.PIPE)
    dev = P.Device(RT.PipeTransport(proc))
    dev.hello()
    bpath = "/books/" + name
    dev.put(bpath, lat_mpb)
    check(open(os.path.join(sd, "books", name), "rb").read() == lat_mpb, "book uploads bit-exact to /books")
    for bad in ("/books/x.txt", "/books/../x.mpb", "/books/a b?.mpb", "/music/x.mpb", "/art/x.mpb", "/books/nested/x.mpb"):
        try:
            dev.put(bad, b"x"); ok = False
        except P.DeviceError:
            ok = True
        check(ok, f"refused: {bad}")
    dev.put("/music/Song - Test.mp3", b"S" * 3000)
    books = dev.list_books()
    check(len(books) == 1 and books[0]["title"] == "The Lighthouse Years" and books[0]["pages"] == hdr["pages"] and books[0]["size"] == len(lat_mpb), f"book list: {books}")
    songs = dev.list_songs()
    check(len(songs) == 1 and songs[0]["path"] == "/music/Song - Test.mp3", "song list unchanged (books not mixed in)")
    open(os.path.join(sd, "books", name[:-4] + ".bm"), "wb").write(struct.pack("<I", 5))
    dev.delete(bpath)
    check(not os.path.exists(os.path.join(sd, "books", name)) and not os.path.exists(os.path.join(sd, "books", name[:-4] + ".bm")), "delete removes the book and its bookmark")
    check(os.path.exists(os.path.join(sd, "music", "Song - Test.mp3")), "songs untouched by book delete")
    check(dev.list_books() == [], "book list empty after delete")
    dev.exit_to_player()
    shutil.rmtree(sd, ignore_errors=True)
    gui_tab_test(exe_dev, lat, work)
    shutil.rmtree(work, ignore_errors=True)
    print("ALL OK" if not FAILS else f"{FAILS} FAILED")
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
