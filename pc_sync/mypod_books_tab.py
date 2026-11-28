"""The "Books" tab of MyPod Sync: turn EPUB / PDF / TXT / HTML books into pod books and send them over USB.

Plugs into the existing App with two lines in mypod_sync.py:
    import mypod_books_tab as BKT         (imports)
    BKT.add_books_tab(self, nb)           (end of App._build)
It reuses the app's connection (app.dev), background runner (app._run), progress bars and Cancel button.
"""
import os
import shutil
import tempfile
import threading
import types
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import mypod_books as BK
import mypod_proto as P

APP = "MyPod Sync"
SIZES = [("Small - 13 px (about 34 characters per line)", 13),
         ("Medium - 15 px (about 29 characters per line)", 15),
         ("Large - 17 px (about 26 characters per line)", 17)]
BOOK_TYPES = [("Books", "*.epub *.pdf *.txt *.html *.htm"), ("All files", "*.*")]


def _human(n):
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024


def add_books_tab(app, nb):
    st = types.SimpleNamespace(items=[], font=None, tmp=tempfile.mkdtemp(prefix="mypod_books_"), preview_win=None, photo=None)

    tab = ttk.Frame(nb, padding=6)
    nb.add(tab, text="Books")

    # ---------------------------------------------------------------- queue of books to convert + send
    bar = ttk.Frame(tab)
    bar.pack(fill="x")
    ttk.Button(bar, text="Add books...", command=lambda: add_files()).pack(side="left")
    ttk.Button(bar, text="Remove selected", command=lambda: remove()).pack(side="left", padx=4)
    ttk.Button(bar, text="Clear list", command=lambda: clear()).pack(side="left")
    try:
        import pypdf  # noqa
        pdf_note = "PDF: ready"
    except ImportError:
        pdf_note = "PDF: not installed  (pip install pypdf)"
    ttk.Label(bar, text="EPUB, TXT, HTML: ready    " + pdf_note, foreground="#555").pack(side="right")

    cols = ("file", "format", "size", "status")
    st.tree = ttk.Treeview(tab, columns=cols, show="headings", selectmode="extended", height=7)
    for c, w, t in (("file", 380, "Book"), ("format", 60, "Format"), ("size", 80, "Size"), ("status", 220, "Status")):
        st.tree.heading(c, text=t)
        st.tree.column(c, width=w, anchor="w")
    st.tree.pack(fill="both", expand=True, pady=6)

    opt = ttk.LabelFrame(tab, text="Reading options", padding=6)
    opt.pack(fill="x")
    row = ttk.Frame(opt)
    row.pack(fill="x")
    ttk.Label(row, text="Text size:").pack(side="left")
    st.size_var = tk.StringVar(value=SIZES[1][0])
    ttk.Combobox(row, textvariable=st.size_var, values=[s[0] for s in SIZES], width=44, state="readonly").pack(side="left", padx=6)
    row2 = ttk.Frame(opt)
    row2.pack(fill="x", pady=(4, 0))
    ttk.Label(row2, text="Font:").pack(side="left")
    st.font_var = tk.StringVar(value="automatic (serif for English, an Arabic font for Arabic)")
    ttk.Label(row2, textvariable=st.font_var, foreground="#555").pack(side="left", padx=6)
    ttk.Button(row2, text="Choose font file...", command=lambda: choose_font()).pack(side="left")
    ttk.Button(row2, text="Automatic", command=lambda: choose_font(reset=True)).pack(side="left", padx=4)
    ttk.Label(opt, text="The pod shows pages as pictures made here on the PC, so any language works. The text size is fixed "
                        "when the book is converted. Pictures inside books are placed where the book has them, in 16 gray levels "
                        "(never enlarged; tiny decorations, logos repeated on every page and full-page scans are left out).",
              foreground="#777", wraplength=820, justify="left").pack(anchor="w", pady=(4, 0))

    btns = ttk.Frame(tab)
    btns.pack(fill="x", pady=6)
    ttk.Button(btns, text="Preview a page", command=lambda: preview()).pack(side="left")
    ttk.Button(btns, text="Convert & send to iPod", command=lambda: send()).pack(side="left", padx=6)
    ttk.Label(btns, text="(connect to the iPod first; use the Cancel button at the bottom to stop)", foreground="#888").pack(side="left")

    # ---------------------------------------------------------------- books already on the pod
    dev_box = ttk.LabelFrame(tab, text="Books on the iPod", padding=6)
    dev_box.pack(fill="both", expand=True, pady=(6, 0))
    dbar = ttk.Frame(dev_box)
    dbar.pack(fill="x")
    ttk.Button(dbar, text="Refresh", command=lambda: refresh()).pack(side="left")
    ttk.Button(dbar, text="Delete selected", command=lambda: delete()).pack(side="left", padx=4)
    st.dtree = ttk.Treeview(dev_box, columns=("title", "pages", "size"), show="headings", selectmode="extended", height=5)
    for c, w, t in (("title", 440, "Title"), ("pages", 70, "Pages"), ("size", 90, "Size")):
        st.dtree.heading(c, text=t)
        st.dtree.column(c, width=w, anchor="w")
    st.dtree.pack(fill="both", expand=True, pady=(6, 0))
    st.books = {}                                        # iid -> device path

    # ---------------------------------------------------------------- helpers
    def size_px():
        for label, px in SIZES:
            if label == st.size_var.get():
                return px
        return 15

    def add_files():
        paths = filedialog.askopenfilenames(title="Choose books (EPUB, PDF, TXT, HTML)", filetypes=BOOK_TYPES)
        have = {it["path"] for it in st.items}
        for p in paths:
            if p in have:
                continue
            ext = os.path.splitext(p)[1].lower().lstrip(".")
            iid = st.tree.insert("", "end", values=(os.path.basename(p), ext.upper(), _human(os.path.getsize(p)), "ready"))
            st.items.append({"path": p, "iid": iid, "status": "ready"})

    def remove():
        if app.busy:
            return
        sel = set(st.tree.selection())
        st.items = [it for it in st.items if it["iid"] not in sel]
        for iid in sel:
            st.tree.delete(iid)

    def clear():
        if app.busy:
            return
        st.tree.delete(*st.tree.get_children())
        st.items = []

    def choose_font(reset=False):
        if reset:
            st.font = None
            st.font_var.set("automatic (serif for English, an Arabic font for Arabic)")
            return
        p = filedialog.askopenfilename(title="Choose a font file", filetypes=[("Fonts", "*.ttf *.otf *.ttc"), ("All files", "*.*")])
        if p:
            st.font = p
            st.font_var.set(os.path.basename(p))

    # ---------------------------------------------------------------- preview (page 2 = first page of text)
    def preview():
        sel = st.tree.selection()
        it = next((i for i in st.items if i["iid"] in sel), st.items[0] if st.items else None)
        if not it:
            messagebox.showinfo(APP, "Add a book first.")
            return
        size, font = size_px(), st.font
        app.say(f"Preparing a preview of {os.path.basename(it['path'])} ...")

        def work():
            try:
                book = BK.read_book(it["path"])
                pages, rtl, fonts = BK.layout(book, size, font)
                idx = next((i for i, ops in enumerate(pages) if any(op[0] == "IMG" for op in ops)),   # show a page with a picture if there is one
                           1 if len(pages) > 1 else 0)
                data, rects = BK.render_page_ex(pages[idx], fonts)
                app.q.put(("bk_preview", BK.page_rgb(data, rects), f"{book['title']} - page {idx + 1} of {len(pages)}"))
            except Exception as e:
                app.q.put(("error", f"Preview failed: {e}"))
        threading.Thread(target=work, daemon=True).start()

    def ev_preview(img, caption):
        from PIL import Image, ImageTk
        if st.preview_win is not None:
            try:
                st.preview_win.destroy()
            except Exception:
                pass
        win = tk.Toplevel(app)
        win.title(caption)
        st.preview_win = win
        rgb = img.resize((img.width * 2, img.height * 2), Image.LANCZOS)      # img is already what the pod shows (dark theme)
        st.photo = ImageTk.PhotoImage(rgb)
        ttk.Label(win, image=st.photo).pack(padx=8, pady=8)
        ttk.Label(win, text=caption + "\n(the pod shows this in its current theme colours)", foreground="#555").pack(pady=(0, 8))

    # ---------------------------------------------------------------- convert + send
    def send():
        if not app._need_dev():
            return
        todo = [it for it in st.items if not it["status"].startswith("done")]
        if not todo:
            messagebox.showinfo(APP, "Add some books first.")
            return
        size, font = size_px(), st.font
        app.cancel_flag = False

        def job():
            dev = app.dev
            q = app.q.put
            sent = failed = 0
            for n, it in enumerate(todo, 1):
                if app.cancel_flag:
                    break
                name = os.path.basename(it["path"])
                tmp = os.path.join(st.tmp, "current.mpb")

                def conv_prog(f, n=n, name=name, iid=it["iid"]):
                    q(("progress", int(f * 1000), 1000, n - 1, len(todo), f"[{n}/{len(todo)}] converting {name}  {f * 100:.0f}%"))
                    q(("bk_row", iid, f"converting {f * 100:.0f}%"))
                try:
                    info = BK.convert_book(it["path"], tmp, size, font, progress=conv_prog, cancel=lambda: app.cancel_flag)
                    dpath = "/books/" + BK.device_file_name(info["title"], info["author"], size, os.path.getsize(it["path"]))

                    def up_prog(d, t, n=n, name=name, iid=it["iid"]):
                        q(("progress", d, t, n - 1, len(todo), f"[{n}/{len(todo)}] sending {name}   {_human(d)} / {_human(t)}"))
                        q(("bk_row", iid, f"sending {d * 100 // max(1, t)}%"))
                    dev.put(dpath, tmp, progress=up_prog, cancel=lambda: app.cancel_flag)
                    q(("bk_row", it["iid"], f"done - {info['pages']} pages"))
                    it["status"] = "done"
                    sent += 1
                    note = []
                    if info["images"]:
                        note.append(f"{info['images']} picture(s) included")
                    if info.get("images_skipped"):
                        note.append(f"{info['images_skipped']} picture(s) left out (too small, missing or unsupported)")
                    if info["rtl"]:
                        note.append("right-to-left book")
                    app.say(f"'{info['title']}': {info['pages']} pages, {_human(info['bytes'])}" + (" (" + ", ".join(note) + ")" if note else ""))
                except (BK.Cancelled, P.Cancelled):
                    q(("bk_row", it["iid"], "cancelled"))
                    app.say("Cancelled.")
                    break
                except Exception as e:
                    failed += 1
                    q(("bk_row", it["iid"], "FAILED"))
                    app.say(f"  {name}: {e}")
                finally:
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
            msg = f"Books: {sent} sent, {failed} failed"
            q(("progress", 1, 1, 1, 1, msg))
            app.say(msg + ". Open the book icon on the iPod's Now Playing screen to read.")
            q(("bk_list", dev.list_books()))
        app._run(job)

    # ---------------------------------------------------------------- books on the pod
    def ev_row(iid, text):
        if st.tree.exists(iid):
            st.tree.set(iid, "status", text)

    def ev_list(books):
        st.dtree.delete(*st.dtree.get_children())
        st.books = {}
        for b in sorted(books, key=lambda b: b["title"].lower()):
            iid = st.dtree.insert("", "end", values=(b["title"] or b["path"], b["pages"], _human(b["size"])))
            st.books[iid] = b["path"]
        app._ev_log(f"{len(books)} book(s) on the iPod")

    def refresh(quiet=False):
        if quiet:
            if not app.dev or app.busy:
                return
        elif not app._need_dev():
            return
        app._run(lambda: app.q.put(("bk_list", app.dev.list_books())))

    def delete():
        if not app._need_dev():
            return
        paths = [st.books[i] for i in st.dtree.selection() if i in st.books]
        if not paths:
            return
        if not messagebox.askyesno(APP, f"Delete {len(paths)} book(s) from the iPod's SD card?"):
            return

        def job():
            for p in paths:
                app.dev.delete(p)
                app.say(f"deleted {p}")
            app.q.put(("bk_list", app.dev.list_books()))
        app._run(job)

    # events are looked up by name in App._pump ("_ev_" + kind), instance attributes work like methods
    app._ev_bk_preview = ev_preview
    app._ev_bk_row = ev_row
    app._ev_bk_list = ev_list

    orig_connected = app._ev_connected

    def on_connected(ok):
        orig_connected(ok)
        if ok:
            app.after(3000, lambda: refresh(quiet=True))
        else:
            st.dtree.delete(*st.dtree.get_children())
            st.books = {}
    app._ev_connected = on_connected

    def cleanup():
        shutil.rmtree(st.tmp, ignore_errors=True)
    app.bind("<Destroy>", lambda e: cleanup() if e.widget is app else None, add="+")
    return tab
