# MyPod Sync (PC program)

Copies MP3 files, their tags and their **album covers** to the DIY iPod over the USB cable.

## Run without installing anything (single .exe)

`MyPodSync.exe` — a single file, ~80 MB, nothing to install. Copy it anywhere
(Desktop, USB stick, another PC) and double-click. It needs no Python and no
admin rights; it saves `mypod_cfg.json`, `downloads/` and `selftest.log` next
to itself, so put it in its own folder.

It can also be built from this folder with:
`pip install pyinstaller` then `py -m PyInstaller --clean --noconfirm MyPodSync.spec`
(the exe appears in `dist/`). Add `--selftest` on the command line to check a
build (ffmpeg + YouTube search) without opening the window.

## Install (once)

1. Install Python 3.9 or newer (on Windows tick "Add Python to PATH"; on Linux also `sudo apt install python3-tk`).
2. In this folder: `pip install -r requirements.txt`
3. Windows only, if the pod does not show up as a COM port: install the CH340 or CP210x USB driver
   (the one used for flashing the board).

## Use

1. On the iPod: **Settings -> USB SYNC -> Copy songs from PC (USB)... -> Restart**. The screen shows "USB SYNC".
2. Run `python mypod_sync.py` (Windows: double-click `run_windows.bat`).
3. Pick the pod's port, press **Connect**. The window shows the card size and the songs already on it.
4. Add songs from your files (**Add files...** / **Add folder...**), import an
   **.m3u playlist** (see below), or from YouTube (next section),
   check the list (select a row to preview its cover), press **Send to iPod**.
5. When finished press **Finish & start the player**. The pod restarts and scans the card by itself.

## Playlists (.m3u)

**Import .m3u playlist...** on the *Songs to send* tab loads a playlist file
and queues every entry of it:

* **YouTube links** (a playlist exported from YouTube, a browser or a media player)
  are handled like anything from the YouTube tab: downloaded, converted, tagged with
  the cover art. Songs that are already in the local cache are reused as-is.
* **Local MP3 paths** (absolute or relative to the playlist file) are added directly.
* Entries that are neither (dead link, missing file) are skipped and listed in the log.
* The same song listed twice is queued only once.
* UTF-8 (Arabic, Russian, CJK...) and Windows-1252 playlists are both decoded correctly.
* A 121-entry playlist imports in about a second; nothing is downloaded until you
  press **Download now** or **Send to iPod**.

## From YouTube

The **YouTube** tab searches YouTube itself:

1. Type what you are looking for, press **Search** (or Enter). Results appear with
   thumbnails, the channel name and the duration; the "(Official Music Video)" and similar
   junk is cleaned from the song name automatically.
2. **Double-click a result** (or select several and press **Add selected to send list**,
   or use **Add all shown**) — they are queued in the *Songs to send* tab with a fresh name guess.
3. Press **Download now** (bottom bar) to fetch + convert them right away **without**
   needing the pod, or go straight to **Send to iPod**, which downloads first and then
   transfers (only the connected pod is needed for the send itself).

Details worth knowing:

* **Audio quality**: 192 kbps by default, 128-320 selectable - lower saves card space.
* **MP3 conversion needs ffmpeg.** The app looks for it in this order: your PATH, the
  `imageio-ffmpeg` pip package (installed as part of `requirements.txt`), or a specific
  location chosen with **Pick ffmpeg.exe...** (saved in `mypod_cfg.json`).
* Downloads land in `pc_sync/downloads/` - when you send the same song again it is reused
  and not downloaded twice. Deleting the folder is always safe.
* YouTube changes its site often: if downloads suddenly fail with errors like *403*,
  update the downloader:  `pip install -U yt-dlp`  (that already fixed it once during
  this program's development).
* Only the *audio* is used, the YouTube cover/thumbnail becomes the pod's 200x200 album art.

The *On the iPod* tab lists what is on the card and lets you delete songs (their covers are deleted too).

## What it does to your files

* The pod only plays **MP3**. Other formats are skipped (convert them with ffmpeg or Audacity first).
* The file is saved as `/music/Artist - Title.mp3` (taken from the tags; accents and other alphabets are
  converted to plain letters because the pod's font is ASCII only. `pip install unidecode` improves Arabic,
  Russian, Chinese ... titles).
* **Cover:** the embedded picture (JPEG, PNG, progressive, any size) is centre-cropped to a square, scaled to
  200x200 and stored in `/art/` on the card. By default the big picture is also removed from the *copy* that
  goes to the card (your original is never touched) - transfers are faster and the card stays small.
* Songs with the same name and size that are already on the card are skipped.

## Cover quality

The pod shows covers on a small 200x200 panel that only stores 5 bits of red / 6 of green / 5 of
blue per pixel. The converter takes that seriously:

* **Colour profiles are honoured.** Embedded ICC profiles (Adobe RGB, Display P3, CMYK) are
  converted to sRGB before resizing, so pro-photo covers stop looking washed out.
* **Proper rounding + dithering.** Values are *rounded* to the panel's levels (pure white
  stays pure white) with Floyd-Steinberg error diffusion, so gradients and skin tones stay
  smooth instead of banding. Near-white (246+) and near-black (5-) pixels are snapped to
  pure white / black first, so pale JPEG background mush doesn't turn into visible grain.
* **Light sharpening** compensates for the blur of shrinking the picture (can't be turned off;
  it is calibrated so flat areas stay flat).
* **Cover colour boost** — the *Songs to send* tab has a spinbox (default **1.25**, range
  1.0-2.0) that lifts saturation; the little screen tends to look flat otherwise. The cover
  preview and any *Send* use the value currently in the box.

### Freshening up covers that are already on the iPod

Music sent with an older version (or a lower boost) keeps its old, duller cover because songs
that are already on the card are skipped. To refresh only the pictures: **add the same MP3
files again**, tick *"Also re-send the covers of songs that are already on the iPod"*, pick a
boost value and press **Send to iPod** — the songs themselves are still skipped, only their
cover files are replaced.

## Speed

Default 921600 baud (about 60-90 KB/s, a 5 MB song in roughly a minute). "1500000" / "2000000" are faster on
most boards. If the faster speed does not work the program falls back by itself.

## Troubleshooting

* *"The iPod did not answer"* - the pod is not in USB sync mode, or another program (serial monitor, flasher)
  has the port open. Close it and try again.
* Port missing - another USB cable (some are charge-only) or missing driver.
* The pod resets when you press Connect - normal on some boards; wait 3 seconds, it stays in USB sync mode.

## Developer test

`python tests/test_roundtrip.py` compiles the pod's real protocol code (`../src/usbsync_engine.h`) for the PC and
runs the transfer code against it (lost packets, corrupted frames, bad paths, covers, cancel ...). Needs `g++`.

## Books tab (reader)
Add EPUB / PDF / TXT / HTML books, pick a text size (small 13 px, medium 15 px, large 17 px), optionally choose a
font file, and press *Convert & send to iPod*. The PC lays the book out and sends it as page pictures (`/books/*.mpb`),
so the pod needs no PDF/EPUB support and any language works. *Preview a page* shows how a page will look.
The lower list shows the books on the pod (with page counts) and can delete them. On the pod, open them with the book
icon on the Now Playing screen. Needs `pip install pypdf` for PDFs (EPUB and TXT work without it). PDFs must contain real
text. Pictures in the book are placed where the book has them (grayscale, never enlarged); *Preview a page* shows one.
