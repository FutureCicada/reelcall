# ReelCall

A local, browser-based video import tool built for photographers and
videographers who are tired of using a full photo-management suite just to
get clips off a card. Thumbnail grid, drag-select batching, automatic
dedup, live transfer progress, and a fully customizable color theme.

No cloud, no accounts, no subscriptions — it's a small Flask app that runs
on your own machine.

![screenshot placeholder](docs/screenshot.png)

## Features

- **Thumbnail grid** with hover metadata (resolution, bit depth, chroma
  subsampling) and always-visible capture date/time
- **Range selection** — click a file, shift-click another to select
  everything between them, just like a typical media picker
- **Multi-batch import** — queue up several event/folder combos from the
  same card before running them, or import a single selection immediately
- **Smart dedup** — already-imported files (matched by original filename +
  size) show greyed out and can't be re-selected; if you later delete the
  imported copy, it automatically becomes available again
- **Automatic renaming**: `MonthName_EventName_s00e01.mov`, sorted into a
  `N - EventName` folder (e.g. `7 - Beach Trip`)
- **Folder-aware event naming** — browse into an existing event folder and
  the event name field fills itself in; type a new name over a browsed
  parent folder and a new subfolder gets created automatically
- **Live progress** — percentage, transfer rate, and current/total size
  while a batch copies
- **Fully custom theme** — an XY pad to dial in your own panel/background
  combination (with automatic text-contrast correction so nothing goes
  unreadable), a color wheel for the accent color, and a favorites system
  for both

## Requirements

- Python 3.9+
- [ffmpeg](https://ffmpeg.org/download.html) on your PATH (for thumbnails
  and video metadata — everything else works fine without it, you'll just
  get no thumbnails)
- Windows, though the Python/Flask backend is cross-platform; the native
  folder-picker (`tkinter`) ships with most Python installs on all three
  major OSes

## Setup

1. Install Python from [python.org](https://python.org) if you don't have
   it (check "Add to PATH" during install).
2. Install ffmpeg:
   - Windows: `winget install ffmpeg`
   - macOS: `brew install ffmpeg`
   - Linux: `apt install ffmpeg` (or your distro's package manager)
3. Clone this repo and run the app:

   **Windows:** double-click `run.bat` — it creates a virtual environment,
   installs dependencies, and opens `http://127.0.0.1:5151` in your browser
   automatically.

   **macOS/Linux:**
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   python app.py
   ```
   Then open `http://127.0.0.1:5151` yourself.

## How to use

1. Plug in your card. Pick it from the "Source" dropdown (auto-detected by
   a `DCIM` folder), or type a path manually.
2. Click "Scan for videos" — only `.MOV` files show up; everything else
   (JPGs, RAWs, sidecar files) is ignored automatically. Already-imported
   files show greyed out.
3. Click a file to select it. Shift-click another to select the whole
   range between them.
4. Type an event name and pick a destination folder (Browse opens a native
   folder picker), then either:
   - **Add selected as batch** — queue it up, repeat for other
     ranges/events on the same card, then **Import all batches** when
     ready, or
   - **Import this now** — skip the queue and import immediately.
5. Files are copied (never moved — your card stays untouched) and renamed.

Click the gear icon in the bottom-left to open Settings, where you can
adjust the accent color and the panel/background theme, and save favorites
for both.

## Notes

- The dedup database is `imported.db`, created in this folder on first run.
  Back it up if you move the app somewhere else.
- Dedup key is filename + file size, so a coincidentally same-named file of
  a different size won't be wrongly skipped — and if you delete an
  imported file later, re-scanning the same card will offer it again.

## Contributing

Issues and pull requests are welcome. This is a fairly small, single-file
Flask app (`app.py` + `templates/index.html`), so it should be easy to dig
into.

## License

MIT — see [LICENSE](LICENSE).
