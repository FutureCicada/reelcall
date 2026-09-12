# ReelCall

A local, browser-based media import tool for photographers and
videographers who are tired of using a full photo-management suite just to
get files off a card. Thumbnail grid, drag-select batching, automatic
dedup, live transfer progress, RAW/JPEG/video support, a click-to-enlarge
lightbox, and a fully customizable color theme.

No cloud, no accounts, no subscriptions — it's a small Flask app that runs
on your own machine.

| Video mode | Photo mode |
|---|---|
| ![Video grid view](docs/grid-view-videos.png) | ![Photo grid view](docs/grid-view-photos.png) |

## Features

- **Video and Photo modes** — a toggle switches the whole app between
  importing video clips and importing photos, each with its own file
  detection, naming scheme, and remembered destination folder (so the two
  never get mixed up, even when the paths look similar)
- **Video**: detects `.MOV` files; thumbnails via `ffmpeg`; hover shows
  resolution, bit depth, and chroma subsampling
- **Photo — RAW**: auto-detects Panasonic/Lumix (`.RW2`), Canon
  (`.CR2`/`.CR3`), Nikon (`.NEF`), and Sony (`.ARW`) — no camera selection
  needed, just whatever's actually on the card. Thumbnails come from each
  file's embedded preview image; hover shows resolution, f-stop, and
  shutter speed; ISO shows in the always-visible footer next to the
  capture time
- **Photo — JPEG**: `.jpg`/`.jpeg` auto-detected alongside RAW, with
  lighter/faster thumbnail generation since a JPEG is already a
  displayable image

  | Video hover | Photo hover |
  |---|---|
  | ![Video hover metadata](docs/hover-metadata-videos.png) | ![Photo hover metadata](docs/hover-metadata-photos.png) |

- **Lightbox viewer** — hover a thumbnail and click the loupe icon in the
  corner to open a larger view, with prev/next navigation (arrow keys or
  on-screen buttons). Works on already-imported files too, not just
  selectable ones. Hover the lightbox itself to reveal a small settings
  icon, which opens a panel to choose exactly which metadata fields show
  always vs. only on hover — independently for Video and Photo mode

  | Video lightbox | Photo lightbox |
  |---|---|
  | ![Video lightbox](docs/lightbox-videos.png) | ![Photo lightbox](docs/lightbox-photos.png) |

- **Two-phase loading** — scanning a card returns the file grid (filenames,
  dates, dedup status) almost instantly; EXIF/video metadata and RAW
  thumbnails fill in progressively in the background afterward, so you're
  never staring at a blank screen while a big card's metadata loads
- **Range selection** — click a file, shift-click another to select
  everything between them
- **Multi-batch import** — queue up several event/folder combos from the
  same card before running them, or import a single selection immediately

  ![Queued batches](docs/batch-queue.png)

- **Smart dedup** — already-imported files (matched by original filename +
  size) show greyed out and can't be re-selected; if you later delete the
  imported copy, it automatically becomes available again. A toggle lets
  you show already-imported files instead of hiding them
- **Automatic renaming**:
  - Video: `MonthName_EventName_s00e01.mov`, sorted into a `N - EventName`
    folder (e.g. `7 - Beach Trip`)
  - Photo: `YYYYMMDD_EventName_sequence.ext` using each photo's own
    capture date — the sequence number is folder-wide and continuous
    across every date and file type already in that folder (not reset per
    day), same `N - EventName` folder structure as video
- **Folder-aware event naming** — browse into an existing event folder and
  the event name field fills itself in (stripping the `N - ` month
  prefix); type a new name over a browsed parent folder and a new
  subfolder gets created automatically. Reusing an existing folder also
  reuses *that folder's own month* for video naming, even if you're
  importing in a later month than the folder was created
- **Live progress** — percentage, transfer rate, and current/total size
  while a batch copies

  ![Transfer progress](docs/transfer-progress.png)

- **Grouped by day** — thumbnails from the same calendar day get a subtle
  alternating shade so a shoot reads as one visual block
- **Fully custom theme** — an XY pad to dial in your own panel/background
  combination (with automatic text-contrast correction so nothing goes
  unreadable regardless of how light or dark you go), a color wheel for
  the accent color, and a favorites system for both, all in a settings
  panel behind the gear icon

  | Theme (panel/background) | Appearance (accent color) |
  |---|---|
  | ![Theme XY pad](docs/theme-settings-XYpad.png) | ![Accent color picker](docs/theme-settings-accentpicker.png) |

## Requirements

- Python 3.9+
- [ffmpeg](https://ffmpeg.org/download.html) on your PATH — video
  thumbnails, JPEG thumbnails, and video metadata all use it
- [exiftool](https://exiftool.org) on your PATH — RAW thumbnails and all
  photo EXIF metadata (resolution, f-stop, shutter speed, ISO, capture
  date) use it
- Windows, though the Python/Flask backend is cross-platform; the native
  folder-picker (`tkinter`) ships with most Python installs on all three
  major OSes

If either dependency is missing, the app still runs — you'll just lose
thumbnails (ffmpeg) or all photo metadata/RAW thumbnails (exiftool) for
whichever one isn't installed.

## Setup

1. Install Python from [python.org](https://python.org) if you don't have
   it (check "Add to PATH" during install).
2. Install ffmpeg:
   - Windows: `winget install ffmpeg`
   - macOS: `brew install ffmpeg`
   - Linux: `apt install ffmpeg` (or your distro's package manager)
3. Install exiftool:
   - Windows: `winget install ExifTool`
   - macOS: `brew install exiftool`
   - Linux: `apt install libimage-exiftool-perl` (or your distro's
     package manager)
   - Or grab it directly from [exiftool.org](https://exiftool.org)
4. Clone this repo and run the app:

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

1. Pick **Video** or **Photo** mode at the top of the sidebar.
2. Plug in your card. Pick it from the "Source" dropdown (auto-detected by
   a `DCIM` folder), or type a path manually.
3. Click "Scan for videos"/"Scan for photos" — the grid populates almost
   immediately with filenames and dates; resolution/EXIF details and RAW
   thumbnails fill in over the next several seconds. Already-imported
   files show greyed out by default (toggle "Show already imported" in
   the top-right to reveal them).
4. Click a file to select it. Shift-click another to select the whole
   range between them. Hover a thumbnail and click the loupe icon to open
   it larger in the lightbox instead.
5. Type an event name and pick a destination folder (Browse opens a native
   folder picker — each mode remembers its own last-used folder), then
   either:
   - **Add selected as batch** — queue it up, repeat for other
     ranges/events on the same card, then **Import all batches** when
     ready, or
   - **Import this now** — skip the queue and import immediately.
6. Files are copied (never moved — your card stays untouched) and renamed.

Click the gear icon in the bottom-left to open Settings, where you can
adjust the accent color and the panel/background theme, and save
favorites for both.

## Notes

- The dedup database is `imported.db`, created in this folder on first run.
  Back it up if you move the app somewhere else.
- Dedup key is filename + file size, so a coincidentally same-named file of
  a different size won't be wrongly skipped — and if you delete an
  imported file later, re-scanning the same card will offer it again.
- On a large card (hundreds of RAW files), the metadata pass runs in
  chunks in the background and can take a little while to fully finish —
  the grid and thumbnails are usable well before that completes.

## Contributing

Issues and pull requests are welcome. This is a fairly small, single-file
Flask app (`app.py` + `templates/index.html`), so it should be easy to dig
into.

## License

MIT — see [LICENSE](LICENSE).
