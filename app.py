#!/usr/bin/env python3
"""
S1RII Import UI — local web app
Run: python app.py, then open http://127.0.0.1:5151
"""

import calendar
import concurrent.futures
import hashlib
import json
import os
import re
import shutil
import sqlite3
import string
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from flask import Flask, jsonify, request, send_file, render_template

app = Flask(__name__)

DB_PATH = Path(__file__).parent / "imported.db"
THUMB_CACHE = Path(tempfile.gettempdir()) / "s1rii_thumbs"
THUMB_CACHE.mkdir(exist_ok=True)

VIDEO_EXTENSIONS = {".mov"}
# RAW photo formats, keyed by manufacturer for easy expansion later.
RAW_EXTENSIONS = {
    ".rw2",          # Panasonic / Lumix
    ".cr2", ".cr3",  # Canon
    ".nef",          # Nikon
    ".arw",          # Sony
}
JPEG_EXTENSIONS = {".jpg", ".jpeg"}
PHOTO_EXTENSIONS = RAW_EXTENSIONS | JPEG_EXTENSIONS


# ---------- DB ----------

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS imported_files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            original_filename TEXT NOT NULL,
            file_size INTEGER NOT NULL,
            source_path TEXT,
            dest_path TEXT,
            event_name TEXT,
            imported_at TEXT,
            UNIQUE(original_filename, file_size)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)
    conn.commit()
    conn.close()


def get_setting(key, default=None):
    conn = get_db()
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else default


def set_setting(key, value):
    conn = get_db()
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()
    conn.close()


def is_already_imported(conn, filename, size):
    row = conn.execute(
        "SELECT dest_path FROM imported_files WHERE original_filename = ? AND file_size = ?",
        (filename, size),
    ).fetchone()
    if row is None:
        return False
    dest_path = row["dest_path"]
    if dest_path and Path(dest_path).exists():
        return True
    # destination was deleted/moved since import — clear the stale record
    # so this file becomes available to re-import
    conn.execute(
        "DELETE FROM imported_files WHERE original_filename = ? AND file_size = ?",
        (filename, size),
    )
    conn.commit()
    return False


def mark_imported(conn, filename, size, source_path, dest_path, event_name):
    conn.execute(
        """INSERT OR REPLACE INTO imported_files
           (original_filename, file_size, source_path, dest_path, event_name, imported_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (filename, size, source_path, dest_path, event_name, datetime.now().isoformat()),
    )
    conn.commit()


# ---------- helpers ----------

def find_removable_drives():
    drives = []
    for letter in string.ascii_uppercase:
        root = Path(f"{letter}:/")
        if root.exists() and (root / "DCIM").exists():
            drives.append(str(root))
    return drives


def sanitize_event_name(name):
    # strip characters Windows won't allow in filenames, but keep spaces
    cleaned = re.sub(r'[\\/:*?"<>|]', "", name)
    return cleaned.strip()


def get_video_metadata(path):
    """Extract resolution, bit depth, chroma subsampling, and capture date/time via ffprobe."""
    result = {
        "resolution": None,
        "bit_depth": None,
        "chroma": None,
        "date_time": None,
    }
    try:
        proc = subprocess.run(
            [
                "ffprobe", "-v", "quiet", "-print_format", "json",
                "-show_format", "-show_streams", str(path),
            ],
            capture_output=True, text=True, timeout=10,
        )
        info = json.loads(proc.stdout)
    except Exception:
        info = {}

    video_stream = next(
        (s for s in info.get("streams", []) if s.get("codec_type") == "video"), None
    )

    if video_stream:
        width = video_stream.get("width")
        height = video_stream.get("height")
        if width:
            if width >= 7000:
                result["resolution"] = "8K"
            elif width >= 5000:
                result["resolution"] = "6K"
            elif width >= 3500:
                result["resolution"] = "4K"
            elif width >= 1800:
                result["resolution"] = "1080p"
            else:
                result["resolution"] = f"{width}x{height}"

        pix_fmt = video_stream.get("pix_fmt", "")
        result["bit_depth"] = "10-bit" if "10le" in pix_fmt or "10be" in pix_fmt else "8-bit"
        if "444" in pix_fmt:
            result["chroma"] = "4:4:4"
        elif "422" in pix_fmt:
            result["chroma"] = "4:2:2"
        elif "420" in pix_fmt:
            result["chroma"] = "4:2:0"

        creation_time = video_stream.get("tags", {}).get("creation_time")
        if not creation_time:
            creation_time = info.get("format", {}).get("tags", {}).get("creation_time")
        if creation_time:
            try:
                dt = datetime.fromisoformat(creation_time.replace("Z", "+00:00")).astimezone()
                result["date_time"] = dt.strftime("%Y-%m-%d %I:%M %p")
            except ValueError:
                pass

    if result["date_time"] is None:
        # fall back to filesystem modified time if no embedded creation date
        try:
            dt = datetime.fromtimestamp(Path(path).stat().st_mtime)
            result["date_time"] = dt.strftime("%Y-%m-%d %I:%M %p")
        except OSError:
            pass

    return result


def get_photo_metadata(path):
    """Extract resolution, f-stop, shutter speed, ISO, and capture date/time via exiftool.
    Single-file version — kept for one-off lookups, but scan_source uses the
    batched version below since spawning exiftool per file is very slow on a
    card with hundreds of RAW files."""
    batch = get_photo_metadata_batch([path])
    return batch.get(str(path), {
        "resolution": None, "fstop": None, "shutter_speed": None,
        "iso": None, "date_time": None,
    })


EXIFTOOL_BATCH_SIZE = 50   # smaller chunks = more visible waves of progress as they land
METADATA_WORKERS = 4       # how many exiftool chunk calls run concurrently


def chunked(items, size):
    for i in range(0, len(items), size):
        yield items[i:i + size]


def _run_metadata_chunk(chunk):
    """Runs one exiftool call for a chunk of paths, returns its parsed results dict."""
    empty_result = {"resolution": None, "fstop": None, "shutter_speed": None, "iso": None, "date_time": None}
    chunk_results = {}
    try:
        proc = subprocess.run(
            [
                "exiftool", "-fast2", "-j", "-DateTimeOriginal", "-ImageSize",
                "-FNumber", "-ShutterSpeed", "-ISO",
            ] + [str(p) for p in chunk],
            capture_output=True, text=True, timeout=120,
        )
        data = json.loads(proc.stdout)
    except Exception:
        data = []

    for info in data:
        source_file = info.get("SourceFile")
        if not source_file:
            continue

        result = dict(empty_result)
        if info.get("ImageSize"):
            result["resolution"] = str(info["ImageSize"])
        if info.get("FNumber") is not None:
            result["fstop"] = f"f/{info['FNumber']}"
        if info.get("ShutterSpeed"):
            result["shutter_speed"] = str(info["ShutterSpeed"])
        if info.get("ISO") is not None:
            result["iso"] = f"ISO {info['ISO']}"

        date_str = info.get("DateTimeOriginal")  # exiftool format: "2026:08:23 14:05:12"
        if date_str:
            try:
                dt = datetime.strptime(date_str, "%Y:%m:%d %H:%M:%S")
                result["date_time"] = dt.strftime("%Y-%m-%d %I:%M %p")
            except ValueError:
                pass

        # exiftool always reports SourceFile with forward slashes, even on
        # Windows — normalize here so the lookup in scan_source matches
        # regardless of which separator style the caller's paths use
        chunk_results[source_file.replace("\\", "/")] = result

    return chunk_results


def get_photo_metadata_batch(paths):
    """
    exiftool invocations across chunks of paths, run concurrently, instead of
    one process per file run one at a time. exiftool's own startup overhead
    (spawning a new process each time) dominates on large batches — a card
    with a few hundred RAW files can take minutes if called one file at a
    time and sequentially, and seconds when batched and parallelized.

    Chunked rather than one giant call for the whole card: Windows caps how
    long a single command line can be (~32K characters), and a few hundred
    full file paths in one invocation can exceed that, which fails the whole
    call silently rather than partially. Uses -fast2 since we only need a
    handful of early-EXIF tags — skips exiftool's slower full-file scanning.
    Returns {path_string: metadata_dict}.
    """
    if not paths:
        return {}

    results = {}
    chunks = list(chunked(paths, EXIFTOOL_BATCH_SIZE))
    with concurrent.futures.ThreadPoolExecutor(max_workers=METADATA_WORKERS) as executor:
        for chunk_result in executor.map(_run_metadata_chunk, chunks):
            results.update(chunk_result)

    return results


def find_media_candidates(source_root, mode="video"):
    """Fast filesystem walk only — no metadata extraction. Returns a list of
    (full_path, filename, size, mtime) tuples. This is the part that should
    stay quick regardless of card size, since metadata (which needs exiftool/
    ffprobe subprocess calls) is fetched separately and asynchronously."""
    extensions = VIDEO_EXTENSIONS if mode == "video" else PHOTO_EXTENSIONS
    candidates = []
    for dirpath, _, filenames in os.walk(source_root):
        for f in filenames:
            ext = Path(f).suffix.lower()
            if ext not in extensions:
                continue
            full_path = Path(dirpath) / f
            try:
                size = full_path.stat().st_size
                mtime = full_path.stat().st_mtime
            except OSError:
                continue
            candidates.append((full_path, f, size, mtime))
    candidates.sort(key=lambda c: c[3])  # by mtime, same order the grid displays
    return candidates


def empty_metadata_fields(mode):
    if mode == "video":
        return {"resolution": None, "bit_depth": None, "chroma": None, "date_time": None}
    return {"resolution": None, "fstop": None, "shutter_speed": None, "iso": None, "date_time": None}


def compute_metadata_job(job_id, candidates, mode):
    """
    Runs in a background thread. Fetches real metadata (resolution, EXIF
    fields, capture date) for every candidate, updating scan_jobs after each
    chunk finishes — not just once at the very end — so a poll mid-flight
    sees a growing partial result instead of nothing until everything's done.
    """
    accumulated = {}

    def publish():
        with scan_jobs_lock:
            job = scan_jobs.get(job_id)
            if job is not None:
                job["metadata"] = dict(accumulated)

    if mode == "photo":
        chunk_groups = list(chunked(candidates, EXIFTOOL_BATCH_SIZE))
        with concurrent.futures.ThreadPoolExecutor(max_workers=METADATA_WORKERS) as executor:
            futures = {
                executor.submit(_run_metadata_chunk, [c[0] for c in group]): group
                for group in chunk_groups
            }
            for future in concurrent.futures.as_completed(futures):
                group = futures[future]
                metadata_by_path = future.result()
                for full_path, f, size, mtime in group:
                    metadata = dict(metadata_by_path.get(
                        str(full_path).replace("\\", "/"), empty_metadata_fields("photo")
                    ))
                    if metadata["date_time"] is None:
                        try:
                            dt = datetime.fromtimestamp(mtime)
                            metadata["date_time"] = dt.strftime("%Y-%m-%d %I:%M %p")
                        except OSError:
                            pass
                    accumulated[str(full_path)] = metadata
                publish()  # this chunk's results are visible to the next poll immediately
    else:
        for full_path, f, size, mtime in candidates:
            accumulated[str(full_path)] = get_video_metadata(full_path)
            publish()

    with scan_jobs_lock:
        job = scan_jobs.get(job_id)
        if job is not None:
            job["metadata"] = dict(accumulated)
            job["status"] = "complete"


def thumb_cache_key(path):
    return hashlib.md5(path.encode("utf-8")).hexdigest() + ".jpg"


def thumb_cache_key_large(path):
    # separate cache namespace from the grid-size thumbnail for the same file
    return hashlib.md5((path + "|large").encode("utf-8")).hexdigest() + ".jpg"


def generate_thumbnail(video_path):
    cache_file = THUMB_CACHE / thumb_cache_key(video_path)
    if cache_file.exists():
        return cache_file
    try:
        subprocess.run(
            [
                "ffmpeg", "-y", "-ss", "1", "-i", video_path,
                "-frames:v", "1", "-vf", "scale=320:-1",
                str(cache_file),
            ],
            check=True,
            capture_output=True,
            timeout=15,
        )
        return cache_file if cache_file.exists() else None
    except Exception:
        return None


def generate_thumbnail_large(video_path):
    """Same idea as generate_thumbnail but sized for the lightbox instead of the grid."""
    cache_file = THUMB_CACHE / thumb_cache_key_large(video_path)
    if cache_file.exists():
        return cache_file
    try:
        subprocess.run(
            [
                "ffmpeg", "-y", "-ss", "1", "-i", video_path,
                "-frames:v", "1", "-vf", "scale=1600:-1",
                str(cache_file),
            ],
            check=True,
            capture_output=True,
            timeout=20,
        )
        return cache_file if cache_file.exists() else None
    except Exception:
        return None


def generate_jpeg_thumbnail(jpeg_path):
    """JPEGs are already displayable — just resize with ffmpeg, no need for
    the exiftool preview-extraction dance RAW files need."""
    cache_file = THUMB_CACHE / thumb_cache_key(jpeg_path)
    if cache_file.exists():
        return cache_file
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(jpeg_path), "-vf", "scale=320:-1", str(cache_file)],
            check=True,
            capture_output=True,
            timeout=15,
        )
        return cache_file if cache_file.exists() else None
    except Exception:
        return None


def generate_photo_thumbnail(photo_path):
    """RAW files don't decode with ffmpeg — extract the embedded preview JPEG instead.
    Different manufacturers/models expose it under different tag names, so try a
    few in order of typical quality/availability."""
    cache_file = THUMB_CACHE / thumb_cache_key(photo_path)
    if cache_file.exists():
        return cache_file
    for tag in ("PreviewImage", "JpgFromRaw", "ThumbnailImage"):
        try:
            proc = subprocess.run(
                ["exiftool", "-b", f"-{tag}", str(photo_path)],
                capture_output=True,
                timeout=15,
            )
            # sanity-check we actually got image bytes back, not an empty/error response
            if proc.returncode == 0 and proc.stdout and len(proc.stdout) > 500:
                cache_file.write_bytes(proc.stdout)
                return cache_file
        except Exception:
            continue
    return None


def generate_photo_thumbnails_batch(paths):
    """
    Pre-warms the thumbnail cache for many RAW files in a handful of exiftool
    calls instead of one process per file. Same spawn-overhead problem as the
    metadata extraction, so the fix is the same shape: batch it.

    exiftool's -w flag writes each file's extracted preview to its own output
    file (named from that source file), so — unlike naively concatenating
    stdout across files — there's no risk of a preview ending up attached to
    the wrong photo if some files in the batch don't have a given preview tag.
    Meant to be run in a background thread; doesn't return anything, callers
    just check the cache afterward.
    """
    to_process = [Path(p) for p in paths if not (THUMB_CACHE / thumb_cache_key(str(p))).exists()]
    if not to_process:
        return

    tmp_dir = Path(tempfile.mkdtemp(prefix="reelcall_preview_"))
    try:
        remaining = to_process
        for tag in ("PreviewImage", "JpgFromRaw", "ThumbnailImage"):
            if not remaining:
                break

            next_remaining = []
            for chunk in chunked(remaining, EXIFTOOL_BATCH_SIZE):
                try:
                    subprocess.run(
                        ["exiftool", "-b", f"-{tag}", "-w", str(tmp_dir / "%f_%e.jpg")]
                        + [str(p) for p in chunk],
                        capture_output=True,
                        timeout=300,
                    )
                except Exception:
                    pass

                # match output files back to source files case-insensitively —
                # exiftool's naming pattern preserves the source extension's case,
                # which can vary between cameras/cards
                produced = {out.stem.lower(): out for out in tmp_dir.glob("*.jpg")}

                for p in chunk:
                    key = f"{p.stem}_{p.suffix.lstrip('.')}".lower()
                    out_file = produced.get(key)
                    if out_file and out_file.stat().st_size > 500:
                        cache_file = THUMB_CACHE / thumb_cache_key(str(p))
                        try:
                            shutil.copy2(out_file, cache_file)
                        except Exception:
                            pass
                        out_file.unlink(missing_ok=True)
                    else:
                        next_remaining.append(p)

            remaining = next_remaining
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------- routes ----------

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/drives")
def api_drives():
    return jsonify({"drives": find_removable_drives()})


scan_jobs = {}
scan_jobs_lock = threading.Lock()


@app.route("/api/scan")
def api_scan():
    source = request.args.get("source")
    mode = request.args.get("mode", "video")
    if not source or not Path(source).exists():
        return jsonify({"error": "Source path not found"}), 400

    conn = get_db()
    candidates = find_media_candidates(source, mode)

    # fast pass: filenames, sizes, dates, dedup status — no exiftool/ffprobe yet
    files = []
    for full_path, f, size, mtime in candidates:
        entry = {
            "path": str(full_path),
            "filename": f,
            "size": size,
            "mtime": mtime,
            "already_imported": is_already_imported(conn, f, size),
        }
        entry.update(empty_metadata_fields(mode))
        files.append(entry)
    conn.close()

    job_id = uuid.uuid4().hex
    with scan_jobs_lock:
        scan_jobs[job_id] = {"status": "running", "metadata": {}}
    threading.Thread(
        target=compute_metadata_job, args=(job_id, candidates, mode), daemon=True
    ).start()

    if mode == "photo" and files:
        # pre-warm RAW thumbnails in the background — the exiftool preview
        # extraction is the slow part worth pre-warming. JPEGs resize fast
        # enough via ffmpeg that lazy per-request generation is fine as-is.
        raw_paths = [f["path"] for f in files if Path(f["path"]).suffix.lower() in RAW_EXTENSIONS]
        if raw_paths:
            threading.Thread(
                target=generate_photo_thumbnails_batch, args=(raw_paths,), daemon=True
            ).start()

    return jsonify({"files": files, "metadata_job_id": job_id})


@app.route("/api/scan_metadata/<job_id>")
def api_scan_metadata(job_id):
    with scan_jobs_lock:
        job = scan_jobs.get(job_id)
        if job is None:
            return jsonify({"error": "job not found"}), 404
        return jsonify(dict(job))


@app.route("/api/settings", methods=["GET", "POST"])
def api_settings():
    if request.method == "POST":
        data = request.get_json() or {}
        for key, value in data.items():
            set_setting(key, value)
        return jsonify({"ok": True})
    return jsonify({
        "last_dest_folder_video": get_setting("last_dest_folder_video"),
        "last_dest_folder_photo": get_setting("last_dest_folder_photo"),
        "accent_color": get_setting("accent_color", "#c9a24b"),
        "accent_favorites": get_setting("accent_favorites", "[]"),
        "panel_color": get_setting("panel_color", "#232323"),
        "bg_color": get_setting("bg_color", "#1a1a1a"),
        "theme_favorites": get_setting("theme_favorites", "[]"),
        "lightbox_prefs_video": get_setting(
            "lightbox_prefs_video",
            '{"always":["filename","date_time"],"hover":["resolution","bit_depth","chroma"]}',
        ),
        "lightbox_prefs_photo": get_setting(
            "lightbox_prefs_photo",
            '{"always":["filename","date_time","iso"],"hover":["resolution","fstop","shutter_speed"]}',
        ),
    })


@app.route("/api/pick_folder")
def api_pick_folder():
    """Opens a native Windows folder picker and returns the chosen path."""
    try:
        import tkinter as tk
        from tkinter import filedialog

        mode = request.args.get("mode", "video")
        setting_key = f"last_dest_folder_{mode}"

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)  # bring dialog to front
        starting_dir = request.args.get("start") or get_setting(setting_key) or str(Path.home())
        path = filedialog.askdirectory(initialdir=starting_dir, title="Select destination folder")
        root.destroy()
        if not path:
            return jsonify({"path": None})  # user cancelled
        set_setting(setting_key, path)
        return jsonify({"path": path})
    except Exception as e:
        return jsonify({"error": f"Folder picker unavailable: {e}"}), 500


@app.route("/api/thumbnail")
def api_thumbnail():
    path = request.args.get("path")
    size = request.args.get("size", "grid")  # 'grid' or 'large' (lightbox)
    if not path or not Path(path).exists():
        return jsonify({"error": "not found"}), 404

    ext = Path(path).suffix.lower()
    if ext in JPEG_EXTENSIONS:
        if size == "large":
            # already a real displayable image — no need to regenerate anything
            return send_file(path, mimetype="image/jpeg")
        thumb = generate_jpeg_thumbnail(path)
        error_msg = "thumbnail generation failed (is ffmpeg installed?)"
    elif ext in RAW_EXTENSIONS:
        # the embedded preview extracted here is already native-resolution,
        # so the same cached file serves both the grid and the lightbox
        thumb = generate_photo_thumbnail(path)
        error_msg = "thumbnail generation failed (is exiftool installed?)"
    else:
        if size == "large":
            thumb = generate_thumbnail_large(path)
        else:
            thumb = generate_thumbnail(path)
        error_msg = "thumbnail generation failed (is ffmpeg installed?)"

    if thumb is None:
        return jsonify({"error": error_msg}), 500
    return send_file(thumb, mimetype="image/jpeg")


# ---------- background import jobs (for progress reporting) ----------

import_jobs = {}
import_jobs_lock = threading.Lock()

COPY_CHUNK_SIZE = 4 * 1024 * 1024  # 4MB


def resolve_event_folder(browsed_folder, event_name):
    """
    Shared by both video and photo imports. If the browsed folder already
    matches this event (i.e. it's named 'N - EventName'), reuse it as-is
    and return ITS month number — not today's date. This matters when
    importing footage from an earlier month into a folder created back
    then (e.g. importing July footage in August shouldn't create a new
    "8 - EventName" folder next to the existing "7 - EventName" one).

    Otherwise, treat the browsed folder as a parent and create a new
    subfolder using the current month.

    Returns (dest_root, folder_month_num). Video naming uses the month
    number to look up a month name; photo naming ignores it entirely
    since each photo's filename uses its own capture date instead.
    """
    current_month_num = datetime.now().month

    match = re.match(r"^(\d{1,2})\s*-\s*(.+)$", browsed_folder.name.strip())
    if match:
        folder_month_num = int(match.group(1))
        folder_event_name = match.group(2).strip()
        if 1 <= folder_month_num <= 12 and folder_event_name.lower() == event_name.strip().lower():
            dest_root = browsed_folder
            dest_root.mkdir(parents=True, exist_ok=True)
            return dest_root, folder_month_num

    # not an existing matching folder — create a new one using the current month
    folder_name = f"{current_month_num} - {event_name}"
    dest_root = browsed_folder / folder_name
    dest_root.mkdir(parents=True, exist_ok=True)
    return dest_root, current_month_num


def copy_single_file(src, dest_path, job_id, bytes_done):
    """Chunked copy with live progress reporting. Returns the updated
    bytes_done total; raises on failure so the caller can record an error."""
    with open(src, "rb") as fsrc, open(dest_path, "wb") as fdst:
        while True:
            chunk = fsrc.read(COPY_CHUNK_SIZE)
            if not chunk:
                break
            fdst.write(chunk)
            bytes_done += len(chunk)
            with import_jobs_lock:
                import_jobs[job_id]["bytes_done"] = bytes_done
    shutil.copystat(src, dest_path)  # preserve timestamps, like copy2
    return bytes_done


def run_import_job(job_id, files, event_name, browsed_folder_str, mode="video"):
    browsed_folder = Path(browsed_folder_str)
    dest_root, folder_month_num = resolve_event_folder(browsed_folder, event_name)
    set_setting(f"last_dest_folder_{mode}", str(browsed_folder))

    conn = get_db()
    results = []
    bytes_done = 0

    if mode == "video":
        month = calendar.month_name[folder_month_num]
        existing = list(dest_root.glob(f"{month}_{event_name}_s00e*.mov"))
        start_seq = len(existing) + 1
    else:
        # photo sequence is folder-wide and continuous across every capture
        # date already in this folder — NOT reset per day, and counted across
        # every photo extension (RAW or JPEG) so a mixed-format folder still
        # shares one counter
        existing_count = 0
        for ext in PHOTO_EXTENSIONS:
            existing_count += len(list(dest_root.glob(f"*_{event_name}_*{ext}")))
        start_seq = existing_count + 1

    for i, f in enumerate(files, start=start_seq):
        src = Path(f["path"])

        if mode == "video":
            new_name = f"{calendar.month_name[folder_month_num]}_{event_name}_s00e{i:02d}.mov"
        else:
            file_date_time = f.get("date_time")  # "2026-08-23 02:05 PM" from scan metadata
            if file_date_time:
                date_part = file_date_time.split(" ")[0].replace("-", "")  # -> "20260823"
            else:
                date_part = datetime.now().strftime("%Y%m%d")
            ext = src.suffix.lower()
            new_name = f"{date_part}_{event_name}_{i}{ext}"

        dest_path = dest_root / new_name

        with import_jobs_lock:
            import_jobs[job_id]["current_file"] = f["filename"]

        if dest_path.exists():
            results.append({"filename": f["filename"], "status": "skipped_exists"})
            bytes_done += f["size"]
            with import_jobs_lock:
                import_jobs[job_id]["bytes_done"] = bytes_done
                import_jobs[job_id]["files_done"] = i - start_seq + 1
            continue

        try:
            bytes_done = copy_single_file(src, dest_path, job_id, bytes_done)
        except Exception as e:
            results.append({"filename": f["filename"], "status": "error", "error": str(e)})
            with import_jobs_lock:
                import_jobs[job_id]["files_done"] = i - start_seq + 1
            continue

        mark_imported(conn, f["filename"], f["size"], str(src), str(dest_path), event_name)
        results.append({"filename": f["filename"], "status": "imported", "new_name": new_name})
        with import_jobs_lock:
            import_jobs[job_id]["files_done"] = i - start_seq + 1

    conn.close()
    with import_jobs_lock:
        import_jobs[job_id]["status"] = "complete"
        import_jobs[job_id]["results"] = results
        import_jobs[job_id]["dest_folder"] = str(dest_root)
        import_jobs[job_id]["current_file"] = None


@app.route("/api/start_import_batch", methods=["POST"])
def api_start_import_batch():
    data = request.get_json()
    files = data.get("files", [])
    event_name = sanitize_event_name(data.get("event_name", "Event"))
    dest_folder = data.get("dest_folder", str(Path.home() / "Videos" / "Imports"))
    mode = data.get("mode", "video")

    job_id = uuid.uuid4().hex
    total_bytes = sum(f.get("size", 0) for f in files)

    with import_jobs_lock:
        import_jobs[job_id] = {
            "status": "running",
            "event_name": event_name,
            "bytes_done": 0,
            "total_bytes": total_bytes,
            "files_done": 0,
            "total_files": len(files),
            "current_file": None,
            "started_at": time.time(),
            "results": None,
            "dest_folder": None,
        }

    thread = threading.Thread(
        target=run_import_job, args=(job_id, files, event_name, dest_folder, mode), daemon=True
    )
    thread.start()
    return jsonify({"job_id": job_id})


@app.route("/api/import_progress/<job_id>")
def api_import_progress(job_id):
    with import_jobs_lock:
        job = import_jobs.get(job_id)
        if job is None:
            return jsonify({"error": "job not found"}), 404
        return jsonify(dict(job))  # shallow copy so we're not holding the lock during jsonify


if __name__ == "__main__":
    init_db()
    print("Starting S1RII Import UI at http://127.0.0.1:5151")
    app.run(port=5151, debug=True, threaded=True)
