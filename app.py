#!/usr/bin/env python3
"""
S1RII Import UI — local web app
Run: python app.py, then open http://127.0.0.1:5151
"""

import calendar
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

VIDEO_EXTENSIONS = {".mov"}  # camera JPG/RW2 are always ignored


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


def scan_source(source_root):
    """Return video files under source_root, newest-safe sorted, excluding already imported."""
    conn = get_db()
    files = []
    for dirpath, _, filenames in os.walk(source_root):
        for f in filenames:
            ext = Path(f).suffix.lower()
            if ext not in VIDEO_EXTENSIONS:
                continue  # skips .jpg/.rw2/.thm/etc automatically
            full_path = Path(dirpath) / f
            try:
                size = full_path.stat().st_size
                mtime = full_path.stat().st_mtime
            except OSError:
                continue
            already = is_already_imported(conn, f, size)
            metadata = get_video_metadata(full_path)
            files.append({
                "path": str(full_path),
                "filename": f,
                "size": size,
                "mtime": mtime,
                "already_imported": already,
                "resolution": metadata["resolution"],
                "bit_depth": metadata["bit_depth"],
                "chroma": metadata["chroma"],
                "date_time": metadata["date_time"],
            })
    conn.close()
    files.sort(key=lambda x: x["mtime"])
    return files


def thumb_cache_key(path):
    return hashlib.md5(path.encode("utf-8")).hexdigest() + ".jpg"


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


# ---------- routes ----------

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/drives")
def api_drives():
    return jsonify({"drives": find_removable_drives()})


@app.route("/api/scan")
def api_scan():
    source = request.args.get("source")
    if not source or not Path(source).exists():
        return jsonify({"error": "Source path not found"}), 400
    files = scan_source(source)
    return jsonify({"files": files})


@app.route("/api/settings", methods=["GET", "POST"])
def api_settings():
    if request.method == "POST":
        data = request.get_json() or {}
        for key, value in data.items():
            set_setting(key, value)
        return jsonify({"ok": True})
    return jsonify({
        "last_dest_folder": get_setting("last_dest_folder"),
        "accent_color": get_setting("accent_color", "#c9a24b"),
        "accent_favorites": get_setting("accent_favorites", "[]"),
        "panel_color": get_setting("panel_color", "#232323"),
        "bg_color": get_setting("bg_color", "#1a1a1a"),
        "theme_favorites": get_setting("theme_favorites", "[]"),
    })


@app.route("/api/pick_folder")
def api_pick_folder():
    """Opens a native Windows folder picker and returns the chosen path."""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)  # bring dialog to front
        starting_dir = request.args.get("start") or get_setting("last_dest_folder") or str(Path.home())
        path = filedialog.askdirectory(initialdir=starting_dir, title="Select destination folder")
        root.destroy()
        if not path:
            return jsonify({"path": None})  # user cancelled
        set_setting("last_dest_folder", path)
        return jsonify({"path": path})
    except Exception as e:
        return jsonify({"error": f"Folder picker unavailable: {e}"}), 500


@app.route("/api/thumbnail")
def api_thumbnail():
    path = request.args.get("path")
    if not path or not Path(path).exists():
        return jsonify({"error": "not found"}), 404
    thumb = generate_thumbnail(path)
    if thumb is None:
        return jsonify({"error": "thumbnail generation failed (is ffmpeg installed?)"}), 500
    return send_file(thumb, mimetype="image/jpeg")


# ---------- background import jobs (for progress reporting) ----------

import_jobs = {}
import_jobs_lock = threading.Lock()

COPY_CHUNK_SIZE = 4 * 1024 * 1024  # 4MB


def resolve_dest_root_and_month(browsed_folder, event_name):
    """
    If the browsed folder already matches this event (i.e. it's named
    'N - EventName'), reuse it as-is and use ITS month number for file
    naming — not today's date. This matters when importing footage from
    an earlier month into a folder created back then (e.g. importing July
    footage in August shouldn't create a new "8 - EventName" folder next
    to the existing "7 - EventName" one).

    Otherwise, treat the browsed folder as a parent and create a new
    subfolder using the current month.
    """
    current_month_num = datetime.now().month
    current_month_name = calendar.month_name[current_month_num]

    match = re.match(r"^(\d{1,2})\s*-\s*(.+)$", browsed_folder.name.strip())
    if match:
        folder_month_num = int(match.group(1))
        folder_event_name = match.group(2).strip()
        if 1 <= folder_month_num <= 12 and folder_event_name.lower() == event_name.strip().lower():
            dest_root = browsed_folder
            month_name = calendar.month_name[folder_month_num]
            dest_root.mkdir(parents=True, exist_ok=True)
            return dest_root, month_name

    # not an existing matching folder — create a new one using the current month
    folder_name = f"{current_month_num} - {event_name}"
    dest_root = browsed_folder / folder_name
    dest_root.mkdir(parents=True, exist_ok=True)
    return dest_root, current_month_name


def run_import_job(job_id, files, event_name, browsed_folder_str):
    browsed_folder = Path(browsed_folder_str)
    dest_root, month = resolve_dest_root_and_month(browsed_folder, event_name)
    set_setting("last_dest_folder", str(browsed_folder))

    conn = get_db()
    existing = list(dest_root.glob(f"{month}_{event_name}_s00e*.mov"))
    start_seq = len(existing) + 1

    results = []
    bytes_done = 0

    for i, f in enumerate(files, start=start_seq):
        src = Path(f["path"])
        new_name = f"{month}_{event_name}_s00e{i:02d}.mov"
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
        target=run_import_job, args=(job_id, files, event_name, dest_folder), daemon=True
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
