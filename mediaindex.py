"""Local photo index: SigLIP 2 search, similarity, duplicates, blur and corrupt-file checks.

Originals are only ever opened for reading. Everything is stored in media-index.db.

  python mediaindex.py index "D:\\Photos"     (new photos, then EXIF, colours, faces, face groups)
  python mediaindex.py search "red car at the beach" -k 24
  python mediaindex.py similar "D:\\Photos\\owl.JPG"
  python mediaindex.py blurry -k 50
  python mediaindex.py duplicates [--kind exact|copies|bursts]
  python mediaindex.py corrupt
"""
import argparse
import atexit
import collections
import colorsys
import errno
import hashlib
import html
import io
import json
import logging
import math
import os
import re
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

import aesthetics
import desktop
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

register_heif_opener()
Image.MAX_IMAGE_PIXELS = None  # own files, not untrusted uploads; big panoramas and scans are fine

MODEL_ID = "google/siglip2-so400m-patch14-384"
# The exact model version the index was built with. A different version makes different vectors, so new
# searches wouldn't match old photos: change this only together with a full re-index.
MODEL_REVISION = "e8e487298228002f3d8a82e0cd5c8ea9c567f57f"
ROOT = desktop.APP_DIR  # the code and its models
DATA = desktop.DATA_DIR  # database, thumbnails, settings: next to the code in a git checkout, else the user's app data
DB_PATH = DATA / "media-index.db"
# Where "Sports\Soccer" style folders start when there's no locations.json. Without MEDIA_LIBRARY there's none, and
# the first run asks for a folder.
LIBRARY = Path(os.environ["MEDIA_LIBRARY"]) if os.environ.get("MEDIA_LIBRARY") else None
OUT_DIR = DATA / "out"
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".tif", ".tiff", ".bmp"}
RAW_EXTS = {".arw", ".cr2", ".cr3", ".nef", ".dng", ".orf", ".rw2", ".raf"}
BATCH = 32
# Look-alike thresholds: (max pHash bits different of 64, min SigLIP cosine).
# Calibrated by eye on the full library: SigLIP alone groups "same kind of scene"
# (e.g. different soccer moments), so layout must match too.
LOOKALIKE = {"copies": (6, 0.95), "bursts": (14, 0.90)}
# Camera-numbered shots further apart than this aren't one burst, however alike (a tripod scene over minutes);
# for phone names with a time in them it's seconds.
BURST_FRAMES = 10
# Sharpness below this is usually blurry, but plain scenes (fog, open water, night sky) also land here.
LIKELY_BLURRY = 60
# The library's median sharpness when LIKELY_BLURRY was set. A shoot culled outside the library
# is judged against its own median instead, as Photo Cull does: its line is LIKELY_BLURRY scaled by how its median
# compares with this, kept within half to twice LIKELY_BLURRY (a shoot of fog, or of fine detail, can't move it far).
LIBRARY_SHARP_MEDIAN = 1117
# A face scoring at least this (Laplacian variance on a 112 px crop) is in focus: the photo isn't blurry even
# if the grid score says so, e.g. a sharp face in a wide shot with a soft background. Calibrated on the
# library: faces in sharp photos score a median of ~110, faces in genuinely blurry ones ~40.
SHARP_FACE = 100
# Bump to redo EXIF, colours and faces for every photo (names given to faces carry over).
DETAILS_V = 1
FACE_PX = 1600  # faces are looked for on a copy this size: big enough for a team photo
MIN_FACE_PX = 40  # smaller faces are counted but too blurry to tell people apart
# Eyes and smiles (MediaPipe Face Landmarker blendshapes, Apache-2.0) are read for "main" faces only: at least
# MAIN_FACE_PX across at FACE_PX and at least MAIN_FACE of the biggest face's width. Smaller ones are people
# in the background. Thresholds from Photo Cull, checked by eye on shoots.
MAIN_FACE_PX = 36
MAIN_FACE = 0.45
EYES_CLOSED = 0.5  # eyeBlink score above this: eyes closed
SMILING = 0.45  # mouthSmile score above this: smiling
# Bump to read eyes and smiles again for every photo with faces.
# 2: faces' sharpness is measured on the eyes, on a bigger copy (FOCUS_PX), with high-ISO grain taken out (Photo Cull)
EXPRESSIONS_V = 2
FOCUS_PX = 3200  # faces' sharpness is measured on a copy this size: a slightly soft face hides when shrunk to 1600
EYES_PX = 96  # the eye band is scaled so the eyes are about this far apart (never up) before measuring
# Photos worked on at once by add_details. Kept low on purpose: all cores flat out for 15 minutes
# can overload some PCs. Each worker is single-threaded.
DETAIL_WORKERS = 3
SAVE_EVERY = 20  # photos between saves in add_details and the like: until then, a star given in Cull has to wait
MODELS = ROOT / "models"  # YuNet + SFace from github.com/opencv/opencv_zoo, face_landmarker.task from MediaPipe (see README)
COLORS = ("red", "orange", "yellow", "green", "teal", "blue", "purple", "pink", "brown", "black", "grey", "white")
os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")
logging.getLogger("exifread").setLevel(logging.CRITICAL)  # it logs a line for every PNG without EXIF

_model = None


# ---------- storage ----------

SCHEMA_V = 1  # kept in the database (PRAGMA user_version). Bump it when open_db's set-up changes


class LibraryProblem(RuntimeError):
    """The index database can't be used as it is. The message is for the person using the app."""


def shutter_seconds(exposure):
    """EXIF's exposure text ("1/250", "13/10", "0.004", "2") as seconds, or None."""
    try:
        a, _, b = str(exposure).partition("/")
        v = float(a) / float(b) if b else float(a)
        return v if v > 0 else None
    except (TypeError, ValueError, ZeroDivisionError):
        return None


# The shooting settings a search can be narrowed by: name -> (SQL expression, "min" | "max"). Shutter in seconds.
SETTING_FILTERS = {
    "iso_min": ("iso", ">="), "iso_max": ("iso", "<="), "focal_min": ("focal", ">="), "focal_max": ("focal", "<="),
    "aperture_min": ("fnumber", ">="), "aperture_max": ("fnumber", "<="),
    "shutter_min": ("shutter_seconds(exposure)", ">="), "shutter_max": ("shutter_seconds(exposure)", "<="),
}


def open_db():
    db = sqlite3.connect(DB_PATH, timeout=60)
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_V:  # before anything is written: this version doesn't know what the newer one keeps in there
        db.close()
        raise LibraryProblem(f"This library was last used by a newer version of {desktop.APP_NAME}, so this version leaves it "
                             f"alone. Nothing is lost: update {desktop.APP_NAME}, then open it again.")
    for left in range(50, -1, -1):
        try:
            db.execute("PRAGMA journal_mode=WAL")  # the MCP server reads while the indexer writes
            break
        except sqlite3.OperationalError:  # a new database that another process is switching over: SQLite doesn't wait here
            if version or not left:
                raise
            time.sleep(0.1)
    db.create_function("shutter_seconds", 1, shutter_seconds, deterministic=True)
    if version == SCHEMA_V:
        return db  # set up already: skip the writes below, which wait while the indexer holds the lock
    db.execute("BEGIN IMMEDIATE")  # one process sets it up, all of it or nothing; another that got here too finds it done
    if db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_V:
        db.rollback()
        return db
    # 0: a new database, or one from before versions were kept. Only adds what's missing: nothing is read again
    db.execute(
        "CREATE TABLE IF NOT EXISTS photos ("
        " path TEXT PRIMARY KEY, mtime REAL, size INTEGER, embedding BLOB)"
    )
    for col in (
        "sharpness REAL", "phash TEXT", "width INTEGER", "height INTEGER", "sha256 TEXT",
        "taken TEXT", "camera TEXT", "lens TEXT", "lat REAL", "lon REAL", "iso INTEGER", "focal REAL",
        "fnumber REAL", "exposure TEXT", "colors TEXT", "faces INTEGER", "details_v INTEGER",
        "face_sharpness REAL",  # sharpest recognisable face; 0 = none; NULL = not measured yet
        "expressions_v INTEGER",  # EXPRESSIONS_V once eyes and smiles are read for its faces; NULL = not yet
        # mean brightness 0-255, share of near-black and of blown-out pixels; NULL = not measured yet
        "brightness REAL", "dark REAL", "blown REAL",
        "lens_v INTEGER",  # LENS_V once the camera's maker notes were read for a lens EXIF doesn't name; NULL = not yet
    ):
        try:
            db.execute(f"ALTER TABLE photos ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass  # already there
    db.execute(
        "CREATE TABLE IF NOT EXISTS errors (path TEXT PRIMARY KEY, mtime REAL, size INTEGER, error TEXT)"
    )
    # One row per face found. x, y, w, h are fractions of the (EXIF-rotated) photo. embedding is NULL for
    # faces too small to recognise. cluster comes from cluster_faces(); person is a name you gave it.
    db.execute(
        "CREATE TABLE IF NOT EXISTS faces (id INTEGER PRIMARY KEY, path TEXT, x REAL, y REAL, w REAL, h REAL,"
        " score REAL, embedding BLOB, cluster INTEGER, person TEXT)"
    )
    db.execute("CREATE INDEX IF NOT EXISTS faces_path ON faces (path)")
    db.execute("CREATE INDEX IF NOT EXISTS faces_person ON faces (person)")
    db.execute("CREATE INDEX IF NOT EXISTS faces_cluster ON faces (cluster)")
    # not_person: a name you said this face isn't, so it never comes back as "likely" them.
    # main: one of the people the photo is of (not a small face behind them); sharp, closed and smile are only
    # read for main faces: sharpness of the face, how closed the eyes are (0-1) and how much it smiles (0-1).
    for col in ("not_person TEXT", "main INTEGER", "sharp REAL", "closed REAL", "smile REAL"):
        try:
            db.execute(f"ALTER TABLE faces ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass
    db.execute("CREATE INDEX IF NOT EXISTS faces_not_person ON faces (not_person)")
    db.execute("CREATE INDEX IF NOT EXISTS photos_face_sharpness ON photos (face_sharpness)")
    db.execute("CREATE INDEX IF NOT EXISTS photos_expressions ON photos (expressions_v)")
    db.execute("CREATE INDEX IF NOT EXISTS photos_brightness ON photos (brightness)")
    db.execute("CREATE INDEX IF NOT EXISTS photos_taken ON photos (taken)")  # raw_sources: the RAW an edit came from
    db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    db.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('siglip_model', ?)", (MODEL_ID,))
    # Cull marks, one per shot (a RAW and its JPEG twin share one): stars 0-5 and "pick" / "reject" / "".
    # shot is shot_key(): the file's path without extension, lower-case.
    db.execute("CREATE TABLE IF NOT EXISTS marks (shot TEXT PRIMARY KEY, rating INTEGER DEFAULT 0, flag TEXT DEFAULT '')")
    # Files the Cull view moved into a shoot's Deletes folder (dst), and where from, so they can be put back.
    db.execute("CREATE TABLE IF NOT EXISTS cull_moves (dst TEXT PRIMARY KEY, src TEXT, shot TEXT, at REAL)")
    # People who asked not to be in a shoot's photos: one face of theirs (SFace vector), and the shots they're in.
    db.execute("CREATE TABLE IF NOT EXISTS cull_people (id INTEGER PRIMARY KEY, folder TEXT, face INTEGER, vec BLOB, created REAL)")
    db.execute("CREATE TABLE IF NOT EXISTS cull_excluded (shot TEXT, person INTEGER, PRIMARY KEY (shot, person))")
    # Shots already compared with a left-out person (ticked or not), so only shots added later are checked.
    db.execute("CREATE TABLE IF NOT EXISTS cull_checked (shot TEXT, person INTEGER, PRIMARY KEY (shot, person))")
    # Videos: one row per file (seconds, frame size, date from its own tags; error if no frame could be read), and a
    # SigLIP vector for a handful of frames, t seconds in, so a search finds the moment that matches.
    db.execute(
        "CREATE TABLE IF NOT EXISTS videos (path TEXT PRIMARY KEY, mtime REAL, size INTEGER, duration REAL,"
        " width INTEGER, height INTEGER, taken TEXT, frames INTEGER, error TEXT)"
    )
    db.execute("CREATE TABLE IF NOT EXISTS video_frames (path TEXT, t REAL, embedding BLOB)")
    db.execute("CREATE INDEX IF NOT EXISTS video_frames_path ON video_frames (path)")
    # Cull: colour, contrast, framing and level of a shot (aesthetics.measure), made from its large preview.
    db.execute("CREATE TABLE IF NOT EXISTS cull_looks (path TEXT PRIMARY KEY, mtime REAL, looks TEXT)")
    # What kind of shoot a folder is (aesthetics.KINDS), for the suggested stars.
    db.execute("CREATE TABLE IF NOT EXISTS cull_kind (folder TEXT PRIMARY KEY, kind TEXT)")
    db.execute(f"PRAGMA user_version = {SCHEMA_V}")
    db.commit()  # don't hold the write lock for the connection's lifetime
    return db


# ---------- locations: the folders and drives that are indexed ----------

# The folders indexed, in locations.json next to the database (not committed: it's this PC's drives). Without the
# file there's one location, LIBRARY, if it's set. The first location is the main one: "Sports\\Soccer" style folder
# names are looked for there first.
LOCATIONS_PATH = DATA / "locations.json"
# Google Drive for desktop mirror: removing files here removes them from Drive. MEDIA_DRIVE_ROOT, else locations.json's
# "drive_root" (a library brought over from Photo Browser keeps its own there), else none.
DRIVE_ROOT = Path(os.environ["MEDIA_DRIVE_ROOT"]) if os.environ.get("MEDIA_DRIVE_ROOT") else None
_DRIVE_NAMES = {"my drive", "google drive", "shared drives"}  # Drive for desktop's own folder names
_locations_cache = {"mtime": None, "paths": None, "drive_root": None}
_locations_lock = threading.Lock()


def locations():
    """The indexed folders as Paths, main one first. Read again only when the file changes (it's asked per photo)."""
    try:
        mtime = LOCATIONS_PATH.stat().st_mtime
    except OSError:
        return _default_locations()
    if _locations_cache["mtime"] != mtime:
        try:
            data = json.loads(LOCATIONS_PATH.read_text(encoding="utf-8"))
            rows = data.get("locations") or []
            _locations_cache["paths"] = [Path(r["path"]) for r in rows if r.get("path")] or _default_locations()
            _locations_cache["drive_root"] = Path(data["drive_root"]) if isinstance(data.get("drive_root"), str) else None
        except (OSError, ValueError, AttributeError, TypeError):
            _locations_cache["paths"] = _default_locations()  # a damaged file must never make the index look empty
            _locations_cache["drive_root"] = None
        _locations_cache["mtime"] = mtime
    return list(_locations_cache["paths"])


def _default_locations():
    return [LIBRARY] if LIBRARY else []


def _save_locations(paths):
    with _locations_lock:
        tmp = LOCATIONS_PATH.with_suffix(".tmp")
        try:  # keep anything else in the file (drive_root)
            data = json.loads(LOCATIONS_PATH.read_text(encoding="utf-8"))
            data = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            data = {}
        data["locations"] = [{"path": str(p)} for p in paths]
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(LOCATIONS_PATH)
    _locations_cache["mtime"] = None


def drive_root():
    """The Google Drive for desktop mirror folder, or None (see DRIVE_ROOT)."""
    if os.environ.get("MEDIA_DRIVE_ROOT"):
        return DRIVE_ROOT
    locations()  # reads locations.json if it changed
    return _locations_cache["drive_root"] or DRIVE_ROOT


def _inside(path, folder):
    """Is path the folder or inside it (case-insensitive, as Windows is)?"""
    return desktop.inside(path, folder)


OWN_FOLDERS = list(dict.fromkeys([DATA, Path(os.path.realpath(DATA))]))  # the data folder, as given and as it really is


def in_own_data(path):
    """Is path GoodGlass's data folder, or inside it?"""
    return any(_inside(path, d) for d in OWN_FOLDERS)


def _refuse_own_data(folder):
    if in_own_data(folder):  # deleting the library (uninstall, Move data) would take these photos with it
        raise ValueError(f"{folder} is inside GoodGlass's own data folder ({DATA}): keep photos somewhere else")


def photos_inside(folder):
    """Every location and culled shoot that is this folder or is inside it, as Paths: photos that deleting it would take."""
    real = os.path.realpath(folder)
    return [p for p in [*locations(), *shoots()] if _inside(p, folder) or _inside(p, real)]


def folder_problem(folder):
    """Why a folder that's there can't be read (access refused), in plain words, or None. Without asking, it only looks
    empty."""
    if not os.path.isdir(folder):
        return None  # not there: callers say so themselves
    try:
        with os.scandir(folder) as entries:
            next(entries, None)
        return None
    except FileNotFoundError:
        return None
    except PermissionError:
        return (f"{desktop.APP_NAME} isn't allowed to look in {folder}, so its photos can't be read. " + (
            f"In System Settings > Privacy & Security > Files and Folders, allow {desktop.APP_NAME}, then try again."
            if desktop.IS_MAC else "Check who may open that folder, then try again."))
    except OSError as e:
        return f"{folder} can't be read ({e.strerror or e}). Check that its drive is connected, then try again."


def location_of(path):
    """The indexed location a path is in, or None."""
    return next((loc for loc in sorted(locations(), key=lambda l: -len(str(l))) if _inside(path, loc)), None)


# Shoot folders culled outside every location (an SD card, a client's folder, a library that's switched off): just
# that folder is indexed, so the Cull view can read it. In shoots.json beside the database (this PC's folders).
SHOOTS_PATH = DATA / "shoots.json"
_shoots_cache = {"mtime": None, "paths": []}


def shoots():
    """The shoot folders indexed outside the locations, as Paths."""
    try:
        mtime = SHOOTS_PATH.stat().st_mtime
    except OSError:
        return []
    if _shoots_cache["mtime"] != mtime:
        try:
            _shoots_cache["paths"] = [Path(p) for p in json.loads(SHOOTS_PATH.read_text(encoding="utf-8")).get("shoots") or []
                                      if isinstance(p, str)]
        except (OSError, ValueError, AttributeError):
            _shoots_cache["paths"] = []
        _shoots_cache["mtime"] = mtime
    return list(_shoots_cache["paths"])


def add_shoot(folder):
    """Remember a shoot folder outside the locations so it's indexed and can be culled. Returns its real path. A folder
    inside a location or a remembered shoot needs nothing; shoots inside this one are folded into it. Refuses one inside
    GoodGlass's data folder, or one it isn't allowed to read."""
    folder = Path(real_folders([folder])[0])
    _refuse_own_data(folder)
    if any(_inside(folder, f) for f in [*locations(), *shoots()]):
        return folder
    if problem := folder_problem(folder):
        raise ValueError(problem)
    keep = [s for s in shoots() if not _inside(s, folder)]
    with _locations_lock:
        tmp = SHOOTS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps({"shoots": [str(p) for p in [*keep, folder]]}, indent=1), encoding="utf-8")
        tmp.replace(SHOOTS_PATH)
    _shoots_cache["mtime"] = None
    return folder


def indexed_root(path):
    """The location or shoot folder a path is indexed under, or None."""
    return location_of(path) or next((s for s in shoots() if _inside(path, s)), None)


def in_drive(folder):
    """Is this folder inside a Google Drive for desktop mirror? Recycling there also deletes from Drive."""
    root = drive_root()
    return (root is not None and _inside(folder, root)) or any(part.lower() in _DRIVE_NAMES for part in Path(folder).parts)


def drive_root_of(folder):
    """The Drive mirror folder a location is in (drive_root(), or the location itself), or None."""
    root = drive_root()
    return root if root is not None and _inside(folder, root) else Path(folder) if in_drive(folder) else None


def add_location(folder):
    """Index this folder too. Refuses a folder that isn't there, one inside (or around) an indexed location, one
    inside GoodGlass's data folder, or one it isn't allowed to read."""
    folder = Path(str(folder).strip().strip('"'))
    if not folder.is_absolute() or not folder.is_dir():
        raise ValueError(f"{folder} isn't a folder")
    folder = Path(real_folders([folder])[0])
    _refuse_own_data(folder)
    for loc in locations():
        if _inside(folder, loc) or _inside(loc, folder):
            raise ValueError(f"{folder} overlaps {loc}, which is already indexed")
    if problem := folder_problem(folder):
        raise ValueError(problem)
    _save_locations([*locations(), folder])
    return folder


def remove_location(folder):
    """Stop indexing a location and forget its rows (photos, faces, videos). Files on disk are never touched."""
    loc = next((l for l in locations() if os.path.normcase(str(l)) == os.path.normcase(str(folder).rstrip("\\/"))), None)
    if loc is None:
        raise ValueError(f"{folder} isn't an indexed location")
    if len(locations()) == 1:
        raise ValueError("it's the only location; add another before removing this one")
    db = open_db()
    pattern = under(loc)
    counts = {t: db.execute(f"SELECT COUNT(*) FROM {t} WHERE path LIKE ? ESCAPE '!'", (pattern,)).fetchone()[0]
              for t in ("photos", "errors", "videos")}
    for table in ("faces", "photos", "errors", "video_frames", "videos"):
        db.execute(f"DELETE FROM {table} WHERE path LIKE ? ESCAPE '!'", (pattern,))
    db.commit()
    _save_locations([l for l in locations() if l != loc])
    return {"path": str(loc), **counts}


def folder_path(folder):
    """The folder a user typed: "Sports\\Soccer" means the one inside the main location (or, if it isn't there,
    the first location that has it); full paths stay."""
    folder = Path(str(folder).strip().strip('"'))
    if folder.is_absolute():
        return folder
    locs = locations()
    if not locs:  # no library: a relative name can only mean a folder beside wherever the app was started
        return folder.resolve()
    return next((loc / folder for loc in locs if (loc / folder).is_dir()), locs[0] / folder)


def under(folder):
    """SQL LIKE pattern for paths inside a folder (or everything)."""
    if not folder:
        return "%"
    escaped = str(folder_path(folder)).rstrip("\\/").replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return escaped + os.sep + "%"  # used with ESCAPE '!', since Windows paths are full of backslashes


# ---------- ignored folders and duplicate sets ----------

# Left out of Duplicates, Blurry and Unreadable for good (until un-ignored): folders (full paths) and duplicate
# sets ({"paths", "kind"}). Search still finds them. A file of its own, not a table, so ignoring something
# never waits for an index run's hold on the database (and survives rebuilding it).
IGNORED_PATH = DATA / "ignored.json"
_ignored_lock = threading.Lock()


def ignored():
    """Everything ignored, newest first: {"id", "folder", "added"} or {"id", "paths", "kind", "added"}."""
    try:
        return json.loads(IGNORED_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def _save_ignored(change):
    with _ignored_lock:
        rows = change(ignored())
        tmp = IGNORED_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows, indent=1), encoding="utf-8")
        tmp.replace(IGNORED_PATH)


def _next_id(rows):
    return max((r["id"] for r in rows), default=0) + 1


def ignore_folder(folder, dupes_only=False):
    """Leave a folder out of Duplicates, Blurry and Unreadable; dupes_only: only its duplicates among themselves
    (a folder of look-alikes kept on purpose). A copy outside it still shows with it."""
    folder, key = str(folder_path(folder)).rstrip("\\/"), "dupes_folder" if dupes_only else "folder"
    _save_ignored(lambda rows: rows if any(r.get(key, "").lower() == folder.lower() for r in rows)
                  else [{"id": _next_id(rows), key: folder, "added": time.time()}, *rows])
    return folder


def ignore_set(paths, kind):
    _save_ignored(lambda rows: [{"id": _next_id(rows), "paths": sorted(paths), "kind": kind, "added": time.time()}, *rows])


def unignore(ids):
    ids = {int(i) for i in ids}
    _save_ignored(lambda rows: [r for r in rows if r["id"] not in ids])


def not_ignored():
    """SQL (with ESCAPE '!') and params that leave out paths inside ignored folders."""
    folders = [r["folder"] for r in ignored() if r.get("folder")]
    return "".join(" AND path NOT LIKE ? ESCAPE '!'" for _ in folders), [under(f) for f in folders]


def drop_ignored_sets(groups):
    """Leave out duplicate groups that are (all inside) a set you ignored, or all inside a folder whose duplicates you
    ignored. A group that gains a new photo, or a copy outside that folder, comes back."""
    rows = ignored()
    sets = [set(r["paths"]) for r in rows if r.get("paths")]
    folders = [os.path.normcase(r["dupes_folder"]).rstrip("\\/") + os.sep for r in rows if r.get("dupes_folder")]
    within = lambda g: any(all(os.path.normcase(os.path.normpath(p)).startswith(f) for p in g) for f in folders)
    return [g for g in groups if not any(set(g) <= s for s in sets) and not within(g)]


# ---------- model ----------

MODEL_BYTES = 4_582_800_000  # what MODEL_REVISION's files take on disk
MODEL_FILE_BYTES = 4_544_143_072  # its one big file, model.safetensors: exact, and checked
MODEL_SHA256 = "9f4f4a49f908ef0c979bce8ff5a5c0e88882dc6c5dc4304387cbbd152558e2c2"
# The small files that go with it: size, and Git's own id for the file (or its SHA-256, for the two biggest)
MODEL_SMALL_FILES = {
    "config.json": (559, "7c1e0ed1759922fc4eb362d3b405958e829f364d"),
    "preprocessor_config.json": (394, "e9e084ab5a0d74573432f1dcf11c1bdd8d9b3655"),
    "special_tokens_map.json": (636, "8d6368f7e735fbe4781bf6e956b7c6ad0586df80"),
    "tokenizer_config.json": (47_164, "d97c5412159422c3b56fbc99076b1dcc25dd7856"),
    "tokenizer.json": (34_363_039, "cb9140fae3ac5122c972d37adf83e1248471a38147ad76f8215c8872c6fd8322"),
    "tokenizer.model": (4_241_003, "61a7b147390c64585d6c3543dd6fc636906c9af3865a5548f27f31aee1d4c8e2"),
}
MODEL_SYNC = 8 << 20  # make sure of the partial file on the disk this often; a new start steps back to here
# Seconds without a single byte before a download gives up. Short where someone waits for a search; an index run, which
# is left to itself, sets an hour.
DOWNLOAD_PATIENCE = 60
MODEL_MARGIN = 1_000_000_000  # room left over: the index, previews, and the computer itself


class DiskFull(RuntimeError):
    """Not enough room on the disk. The message is for the person using the app."""


class FolderRefused(RuntimeError):
    """GoodGlass isn't allowed to read a folder it should. The message is for the person using the app."""


class DownloadFailed(RuntimeError):
    """The image model didn't finish downloading. The message is for the person using the app."""


def model_missing():
    """Does the image model still have to be downloaded?"""
    import migrate

    return migrate.model_snapshot(desktop.HF_HOME, MODEL_REVISION) is None


def _partial_model():
    """Where the image model's file grows while it downloads. Always the same file, so a stopped download carries on."""
    return Path(desktop.HF_HOME) / "hub" / ("models--" + MODEL_ID.replace("/", "--")) / "blobs" / (MODEL_SHA256 + ".partial")


def model_downloaded():
    """Bytes of the image model's file that an unfinished download has fetched so far."""
    try:
        return _partial_model().stat().st_size
    except OSError:
        return 0


def model_space_problem():
    """Why the image model can't be downloaded (not enough free space), in plain words, or None."""
    if not model_missing():
        return None
    got = model_downloaded()
    free, need = desktop.free_space(desktop.HF_HOME), MODEL_BYTES + MODEL_MARGIN - got
    if free is None or free >= need:
        return None
    what = f"a one-off {desktop.gb(MODEL_BYTES)} download" + (f" ({desktop.gb(got)} of it is already here)" if got >= 1e6 else "")
    return (f"Not enough space on {desktop.disk_name(desktop.HF_HOME)}. Before it can read photos, GoodGlass needs {what}. "
            f"{'The rest' if got >= 1e6 else 'That'} needs {desktop.gb(need)} free, with some working room; "
            f"{desktop.gb(free)} is free now. Free up some space, then try again."
            + (" (Finder may show more: it counts space macOS could clear later.)" if desktop.IS_MAC else ""))


def clear_partial_downloads(older_than=600):
    """Delete what Hugging Face's own downloader (which GoodGlass used for the big file before) left behind when it was
    stopped: it never picks such a file up again, and each can be gigabytes. One written to lately may still be going, so
    it stays. GoodGlass's own partial file is kept to carry on with, until the model is here some other way."""
    partial = _partial_model()
    for p in partial.parent.glob("*.incomplete"):
        try:
            if time.time() - p.stat().st_mtime >= older_than:
                p.unlink()
        except OSError:
            pass  # in use, or gone already
    if partial.exists() and not model_missing():
        try:
            partial.unlink()
        except OSError:
            pass


class _ModelProgress:
    """How far the image model's download is, as lines webui.py reads: "  model <bytes> of <total> at <bytes/s>"."""

    def __init__(self, n):
        self.recent = collections.deque([(time.monotonic(), n)])
        self.said = 0
        self.at(n, now=True)

    def at(self, n, now=False):
        t = time.monotonic()
        if not now and t - self.said < 2:
            return
        self.said = t
        self.recent.append((t, n))
        while len(self.recent) > 2 and t - self.recent[0][0] > 60:
            self.recent.popleft()
        t0, n0 = self.recent[0]
        rate = max(n - n0, 0) / (t - t0) if t > t0 else 0
        print(f"  model {n} of {MODEL_FILE_BYTES} at {rate:.0f}", file=sys.stderr, flush=True)


class _Dropped(Exception):
    """The connection failed. hopeless: trying again by itself won't help. gone: the internet works, but the model's host
    says the file isn't there (any more) or isn't for everyone."""

    def __init__(self, why, hopeless=False, gone=False):
        super().__init__(why)
        self.hopeless = hopeless or gone
        self.gone = gone


def _dropped(e):
    """A network error as a _Dropped."""
    import ssl
    import urllib.error

    if isinstance(e, urllib.error.HTTPError):
        e.close()
        return _Dropped(f"HTTP {e.code}", gone=e.code in (401, 404, 410))
    cause = getattr(e, "reason", e)
    return _Dropped(type(cause).__name__, hopeless=isinstance(cause, ssl.SSLCertVerificationError))


def _ask_host(name, **headers):
    """Open one of the image model's files on its host. Network problems come as they are: see _dropped."""
    import ssl
    import urllib.request

    from huggingface_hub import constants, hf_hub_url

    if constants.HF_HUB_OFFLINE:
        raise _Dropped("HF_HUB_OFFLINE is set", hopeless=True)
    try:  # the computer's own trusted certificates (uv's Python may lack some, and a company's network adds its own)
        import truststore

        tls = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:
        tls = ssl.create_default_context()
    req = urllib.request.Request(hf_hub_url(MODEL_ID, name, revision=MODEL_REVISION), headers={
        "User-Agent": "GoodGlass", "Accept-Encoding": "identity", **headers})
    return urllib.request.urlopen(req, timeout=30, context=tls)


def _why_stopped(problem, got=0):
    """Why a download gave up, for the person using the app. got: bytes kept to carry on from."""
    kept = f"The {desktop.gb(got)} that's here is kept" if got >= 1e6 else ""
    if problem.gone:
        return (f"The image model isn't where {desktop.APP_NAME} downloads it from any more (its host, Hugging Face, answered "
                f"{problem}). Your internet connection is fine. Look for a newer version of {desktop.APP_NAME}: it may know "
                f"where the model is now.{f' {kept}.' if kept else ''}")
    return ("The image model's download stopped before it finished. The internet connection may have dropped. "
            f"{kept + ', and it carries on from there: try' if kept else 'Try'} again when the internet is back. ({problem})")


def _model_bytes_from(pos):
    """The image model's file from byte pos on, in pieces, until it ends or the connection does. Every network problem is
    a _Dropped, so a problem writing the file can't be mistaken for one."""
    import http.client

    try:
        # asked afresh each time: it redirects to an address that expires after a while
        with _ask_host("model.safetensors", Range=f"bytes={pos}-") as r:
            if r.status == 206:
                if r.headers.get("Content-Range", "").replace(" ", "") != f"bytes{pos}-{MODEL_FILE_BYTES - 1}/{MODEL_FILE_BYTES}":
                    raise _Dropped("the server sent a different part of the file")
                skip = 0
            elif r.status == 200 and r.headers.get("Content-Length") == str(MODEL_FILE_BYTES):
                skip = pos  # something on the way ignores ranges and sends it all: pass over what's here already
            else:  # a Wi-Fi sign-in page, say
                raise _Dropped("something other than the image model answered")
            while piece := r.read1(1 << 20):
                if skip >= len(piece):
                    skip -= len(piece)
                    continue
                yield piece[skip:]
                skip = 0
    except (OSError, http.client.HTTPException) as e:
        raise _dropped(e) from e


def _fetch_small_files():
    """Download the small files that go with the image model, the same way as the big one and checked like it. Raises
    DownloadFailed."""
    import http.client

    folder = Path(desktop.HF_HOME) / "hub" / ("models--" + MODEL_ID.replace("/", "--")) / "snapshots" / MODEL_REVISION
    folder.mkdir(parents=True, exist_ok=True)
    waited = tries = 0
    for name, (size, digest) in MODEL_SMALL_FILES.items():
        to = folder / name
        while not (to.is_file() and to.stat().st_size == size):
            try:
                try:
                    with _ask_host(name) as r:
                        data = r.read(size + 1)
                except (OSError, http.client.HTTPException) as e:
                    raise _dropped(e) from e
                if digest not in (hashlib.sha256(data).hexdigest(), hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()):
                    raise _Dropped("something other than the image model answered")
            except _Dropped as e:
                if e.hopeless or waited >= DOWNLOAD_PATIENCE:
                    raise DownloadFailed(_why_stopped(e)) from e
                pause = min(2 ** tries, 30)
                time.sleep(pause)
                waited, tries = waited + pause, min(tries + 1, 5)
                continue
            tmp = folder / f"{name}.{os.getpid()}.tmp"  # another process may be fetching it too
            tmp.write_bytes(data)
            os.replace(tmp, to)
            waited = tries = 0


def _fetch_model(partial):
    """Add to the partial file until it's whole, waiting out dropped connections. Raises DownloadFailed."""
    pos = model_downloaded()
    if pos > MODEL_FILE_BYTES:
        pos = 0
    elif pos < MODEL_FILE_BYTES:
        pos -= pos % MODEL_SYNC  # after a power cut, only what was synced to the disk is sure to be right
    with open(partial, "r+b" if partial.exists() else "w+b") as f:
        f.truncate(pos)
        f.seek(pos)
        progress = _ModelProgress(pos)
        waited = tries = 0  # since the last byte arrived. Added up, not read off a clock: a computer's sleep doesn't count
        while pos < MODEL_FILE_BYTES:
            since = time.monotonic()
            try:
                for piece in _model_bytes_from(pos):
                    piece = piece[:MODEL_FILE_BYTES - pos]
                    f.write(piece)
                    synced, pos = pos // MODEL_SYNC, pos + len(piece)
                    if pos // MODEL_SYNC > synced:
                        f.flush()
                        os.fsync(f.fileno())
                    progress.at(pos)
                    waited, tries, since = 0, 0, time.monotonic()
                    if pos >= MODEL_FILE_BYTES:
                        break
                problem = _Dropped("the connection closed early")
            except _Dropped as e:
                problem = e
            f.flush()
            if pos >= MODEL_FILE_BYTES:
                break
            waited += min(time.monotonic() - since, 60)
            if problem.hopeless or waited >= DOWNLOAD_PATIENCE:
                raise DownloadFailed(_why_stopped(problem, pos)) from problem
            pause = min(2 ** tries, 30)
            time.sleep(pause)
            waited, tries = waited + pause, min(tries + 1, 5)
        os.fsync(f.fileno())
        progress.at(pos, now=True)


def _finish_model(partial):
    """Check the whole file, then put it where Hugging Face's cache has it. Raises DownloadFailed."""
    with open(partial, "rb") as f:
        good = os.fstat(f.fileno()).st_size == MODEL_FILE_BYTES and hashlib.file_digest(f, "sha256").hexdigest() == MODEL_SHA256
    if not good:
        partial.unlink()
        raise DownloadFailed("The image model arrived damaged, so it was deleted. Try again: the download starts from the beginning.")
    # the file itself, not a link to it: the same on Windows and Mac, and it's there whole or not at all
    to = partial.parent.parent / "snapshots" / MODEL_REVISION / "model.safetensors"
    to.parent.mkdir(parents=True, exist_ok=True)
    for left in range(9, -1, -1):
        try:
            return os.replace(partial, to)
        except PermissionError:  # Windows: a virus scanner may be looking at it
            if not left:
                raise
            time.sleep(1)


def download_model():
    """Download the image model's big file (the small ones follow by themselves), carrying on from where an earlier
    download stopped. Hugging Face's own downloader can't: it starts a new file each time. Raises DiskFull or DownloadFailed."""
    partial = _partial_model()
    # stderr: the MCP server talks over stdout
    print("Downloading the image model (only once)...", file=sys.stderr, flush=True)
    try:
        partial.parent.mkdir(parents=True, exist_ok=True)
        with open(partial.with_suffix(".lock"), "a+") as lock:  # the app, an index run and an AI app may all want it at once
            progress = None
            while not desktop.try_lock(lock):
                got = model_downloaded()
                if DOWNLOAD_PATIENCE < 3600:  # someone is waiting for an answer
                    raise DownloadFailed(f"The image model is still downloading: {desktop.gb(got)} of {desktop.gb(MODEL_FILE_BYTES)} "
                                         "is here. Try again when it's finished.")
                progress = progress or _ModelProgress(got)
                if got > progress.recent[-1][1]:
                    progress.at(got)
                time.sleep(1)
            try:
                if not model_missing():
                    return
                clear_partial_downloads()
                problem = model_space_problem()
                if problem:
                    raise DiskFull(problem)
                _fetch_model(partial)
                _finish_model(partial)
            finally:
                desktop.unlock(lock)
    except OSError as e:
        if disk_full(e):
            raise DiskFull(f"{desktop.disk_name(desktop.HF_HOME, True)} filled up while the image model was downloading. "
                           f"It needs {desktop.gb(max(MODEL_BYTES + MODEL_MARGIN - model_downloaded(), 0))} free for the rest. What's "
                           "here is kept: free up some space, then try again and it carries on.") from e
        raise DownloadFailed(f"The image model couldn't be saved in {desktop.HF_HOME} ({type(e).__name__}). Try again; what's "
                             "here is kept.") from e


def disk_full(e):
    """Was this error (or the one that led to it) a full disk?"""
    seen = set()
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if isinstance(e, DiskFull) or (isinstance(e, OSError) and (e.errno == errno.ENOSPC or getattr(e, "winerror", None) in (39, 112))):
            return True
        if re.search(r"no space left|disk is full|not enough space on the disk|os error (28|112)\b", str(e), re.I):
            return True
        # with no room at all, SQLite can also say "disk I/O error" or "unable to open database file"
        if isinstance(e, sqlite3.OperationalError) and (desktop.free_space(DATA) or 1e12) < 20e6:
            return True
        e = e.__cause__ or e.__context__
    return False


def stop_reason(e):
    """Why an index run stopped, in plain words."""
    if isinstance(e, (DiskFull, DownloadFailed, FolderRefused, LibraryProblem)):
        return str(e)
    if disk_full(e):
        free = desktop.free_space(DATA)
        return (f"{desktop.disk_name(DATA, True)} is full" + (f" ({desktop.gb(free)} free)" if free is not None and free < 1e9 else "")
                + ". Photos read so far are kept. Free up some space, then try again.")
    return f"Reading photos stopped because of a problem: {e or type(e).__name__}"


def model():
    global _model
    if _model is None:
        if model_missing():
            download_model()
        print("Loading the image model...", file=sys.stderr, flush=True)
        import torch
        from transformers import AutoModel, AutoProcessor

        _check_model_revision()
        device, dtype = desktop.torch_device()
        print(desktop.gpu_note(), file=sys.stderr, flush=True)  # the index log carries it to the page's progress line

        def load(cls, **kw):
            try:  # the copy on this PC first: no network needed, and nothing can update under us
                return cls.from_pretrained(MODEL_ID, revision=MODEL_REVISION, local_files_only=True, **kw)
            except OSError:  # first run: the small files that go with it
                _fetch_small_files()
            try:
                return cls.from_pretrained(MODEL_ID, revision=MODEL_REVISION, local_files_only=True, **kw)
            except OSError:  # a newer transformers may want a file that isn't on our list
                return cls.from_pretrained(MODEL_ID, revision=MODEL_REVISION, **kw)

        m = load(AutoModel, dtype=dtype).to(device).eval()
        _model = (m, load(AutoProcessor), device, dtype)
        print("The image model is ready", file=sys.stderr, flush=True)
    return _model


def _check_model_revision():
    """Refuse to mix vectors from two model versions in one index."""
    db = open_db()
    row = db.execute("SELECT value FROM meta WHERE key = 'siglip_revision'").fetchone()
    if row is None:
        db.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('siglip_revision', ?)", (MODEL_REVISION,))
        db.commit()
    elif row[0] != MODEL_REVISION:
        raise LibraryProblem(
            f"This library was read with another version of the image model ({row[0][:7]}; this {desktop.APP_NAME} uses "
            f"{MODEL_REVISION[:7]}), so searches wouldn't match its photos. Nothing is lost, and nothing needs deleting: "
            f"use the newest version of {desktop.APP_NAME} with it."
        )


def unit(feats):
    """L2-normalised numpy vectors. transformers 5 wraps features in an output object."""
    import torch

    if not torch.is_tensor(feats):
        feats = feats.pooler_output
    return torch.nn.functional.normalize(feats.float(), dim=-1).cpu().numpy()


def embed_images(images):
    import torch

    m, processor, device, dtype = model()
    inputs = processor(images=images, return_tensors="pt").to(device)
    with torch.no_grad():
        return unit(m.get_image_features(pixel_values=inputs["pixel_values"].to(dtype)))


def embed_text(text):
    import torch

    m, processor, device, _ = model()
    inputs = processor(text=[text.lower()], padding="max_length", max_length=64, return_tensors="pt").to(device)
    with torch.no_grad():
        return unit(m.get_text_features(**inputs))[0]


# ---------- reading photos ----------

# LibRaw's flip code for how the camera was held -> the turn that makes the preview upright. Every RAW in
# testing tagged its preview itself; this is for cameras that don't (from Photo Cull).
_FLIP = {3: Image.Transpose.ROTATE_180, 5: Image.Transpose.ROTATE_90, 6: Image.Transpose.ROTATE_270}


def open_image(path, max_px=768):
    """(RGB copy at most max_px on a side, original width, height). RAW files use their embedded JPEG preview.
    Raises on unreadable or damaged files."""
    if path.suffix.lower() in RAW_EXTS:
        import rawpy

        with rawpy.imread(str(path)) as raw:
            size = (raw.sizes.width, raw.sizes.height)
            flip = raw.sizes.flip
            thumb = raw.extract_thumb()
        if thumb.format != rawpy.ThumbFormat.JPEG:
            raise ValueError("RAW file has no JPEG preview")
        img = Image.open(io.BytesIO(thumb.data))
    else:
        img = Image.open(path)
        size, flip = img.size, 0
    tagged = img.getexif().get(0x0112, 1) != 1  # the photo (or RAW preview) says how to turn itself upright
    img.draft("RGB", (max_px, max_px))  # JPEG: decode at reduced size, much faster
    img = ImageOps.exif_transpose(img).convert("RGB")
    if not tagged and flip in _FLIP:  # a RAW preview stored sideways, with the turn only in the RAW itself
        img = img.transpose(_FLIP[flip])
    img.thumbnail((max_px, max_px))
    return img, size


def sharpness(img):
    """Variance of the Laplacian in the sharpest of 4x4 tiles, so a sharp subject on a
    soft background still counts as sharp. Higher is sharper."""
    import cv2

    gray = np.asarray(img.convert("L"), dtype=np.float32)
    lap = cv2.Laplacian(gray, cv2.CV_32F)
    h, w = lap.shape
    tiles = [lap[y * h // 4 : (y + 1) * h // 4, x * w // 4 : (x + 1) * w // 4] for y in range(4) for x in range(4)]
    return float(max(t.var() for t in tiles))


def exposure(img):
    """(mean brightness 0-255, share of near-black pixels, share of blown-out pixels)."""
    gray = np.asarray(img.convert("L"))
    return round(float(gray.mean()), 1), round(float((gray < 12).mean()), 4), round(float((gray > 250).mean()), 4)


# Share of blown-out pixels that counts as "blown highlights". Photo Cull uses 6%, but on a large test library that flags
# one photo in ten, nearly all an ordinary white sky; at 20% it's large burnt-out skies behind backlit people.
BLOWN = 0.20


def exposure_problem(brightness, dark, blown):
    """Plain-English exposure problem, or None (other thresholds from Photo Cull)."""
    if brightness is None:
        return None
    if blown > BLOWN:
        return "blown highlights"
    if brightness > 205:
        return "too bright"
    if brightness < 35 or (brightness < 55 and dark > 0.5):
        return "too dark"
    return None


def unavailable(path, error=None, whole=True):
    """Why a file can't be read just now (in use, access refused, its drive gone), or None: what's wrong is then the file
    itself. error: what stopped the decoder, whose word alone won't do (Pillow says OSError for a damaged photo too, and a
    damaged one can send it to an impossible place in the file: EINVAL). whole: read it all, not just both ends."""
    try:
        with open(path, "rb") as f:
            if whole:
                while f.read(1 << 20):
                    pass
            else:
                f.read(1 << 20)
                f.seek(max(0, os.fstat(f.fileno()).st_size - (1 << 20)))
                f.read()
    except OSError as e:
        return str(e)
    # readable again by now, but it wasn't a moment ago
    return str(error) if isinstance(error, OSError) and error.errno not in (None, errno.EINVAL) else None


def analyse(path, again=True):
    """Everything we learn from one decode of a photo, or the error that stopped it. "later": it couldn't be read just now,
    which says nothing about the photo."""
    import imagehash

    try:
        img, (w, h) = open_image(path)
        return {"img": img, "sharpness": sharpness(img), "phash": str(imagehash.phash(img)), "width": w, "height": h,
                "exposure": exposure(img)}
    except Exception as e:
        if why := unavailable(path, e):
            return {"later": why}
        if again:  # LibRaw doesn't say why it couldn't open a RAW: one that was in use a moment ago works now
            return analyse(path, False)
        return {"error": describe_failure(path, e)}


def describe_failure(path, e):
    """Plain-English reason a file couldn't be read."""
    try:
        with open(path, "rb") as f:
            head = f.read(12)
    except OSError as oe:
        return f"can't open: {oe}"
    if not head:
        return "empty file (0 bytes)"
    kinds = {b"RIFF": "AVI video" if head[8:11] == b"AVI" else "RIFF file", b"\x1aE\xdf\xa3": "MKV/WebM video", b"%PDF": "PDF"}
    kind = kinds.get(head[:4]) or ("MP4/MOV video" if head[4:8] == b"ftyp" else None)
    if kind:
        return f"not an image: {kind} with a {path.suffix} extension"
    return f"damaged: {e}"


def cloud_only(st):
    """Is this os.stat() result a cloud placeholder whose contents aren't on this computer (Google Drive streaming,
    OneDrive "free up space", iCloud)? Reading one downloads it, so bulk passes skip them."""
    return desktop.cloud_only(st)


BACKUP = "photoindex"  # a copy of the index in the main location, for any AI to find and for backups (never indexed)
SELECTS = "Selects"  # where the Cull view copies picks; copies of indexed photos, so never indexed themselves
DELETES = "Deletes"  # where the Cull view moves rejects (still indexed, like _review; left out of the shoot)


def _walk(folder, skipped=None, leave_out=lambda path: False):
    """os.walk for photos and videos: (folder, file names), without Selects, the backup copy, GoodGlass's own data folder
    (its previews aren't photos) and macOS's "._name" files (they go with a file copied to a memory card, and hold no
    picture). skipped: a list that gets what couldn't be read, so nothing in it is taken for deleted."""
    def unreadable(e):
        if skipped is not None:
            print(f"couldn't look in {e.filename or folder} ({e.strerror or e}): left as it is")
            skipped.append(e.filename or str(folder))  # no name: it could be any of them

    def own(path):
        if not any(desktop.same_path(path, d) for d in OWN_FOLDERS):
            return False
        if skipped is not None:
            skipped.append(str(path))
        return True

    if own(folder):
        return
    for dirpath, dirs, names in os.walk(folder, onerror=unreadable):
        dirs[:] = [d for d in dirs if d.lower() not in (SELECTS.lower(), BACKUP)
                   and not leave_out(os.path.join(dirpath, d)) and not own(os.path.join(dirpath, d))]
        yield dirpath, [n for n in names if not n.startswith("._")]


def _never_indexed(path):
    """Is this a file that earlier versions indexed but _walk now leaves out: a "._" file, or one of GoodGlass's previews?"""
    return os.path.basename(path).startswith("._") or any(_inside(path, d / sub) for d in OWN_FOLDERS for sub in ("thumbs", "out"))


def find_photos(folders, skipped=None):
    """Every photo in these folders. skipped: see _walk."""
    for folder in folders:
        for dirpath, names in _walk(folder, skipped):
            for name in names:
                p = Path(dirpath) / name
                if p.suffix.lower() in IMAGE_EXTS | RAW_EXTS:
                    yield p


# ---------- indexing ----------

def real_folders(folders):
    """Folders spelled the way Windows stores them (lower-case "e:/my/pictures" becomes the real "E:" path), so paths found
    on disk match the ones in the index. Otherwise every photo would look new and be indexed twice."""
    return [str(Path(f).resolve()) for f in folders]


def forget_vanished(db, folders, seen, indexed, skipped=()):
    """Drop index rows (and their faces) for files deleted or moved outside GoodGlass.
    Refuses when it would drop more than a quarter of the index: that's an unplugged drive or a
    Drive hiccup, not a tidy-up, and names given to faces would be lost with the rows. A folder that isn't
    there at all (a drive that's unplugged) is skipped entirely: its photos stay indexed until it's back. So is anything
    in skipped, the folders and files that couldn't be read this time."""
    missing = [f for f in folders if not Path(f).is_dir()]
    for f in missing:
        print(f"{f} isn't there (drive unplugged?): left as it is")
    gone = [
        path
        for folder in folders if folder not in missing
        for table in ("photos", "errors")
        for (path,) in db.execute(f"SELECT path FROM {table} WHERE path LIKE ? ESCAPE '!'", (under(folder),))
        if path not in seen
    ]
    left_out = [p for p in gone if _never_indexed(p)]
    gone = [p for p in gone if not _never_indexed(p) and not any(_inside(p, s) for s in skipped)]
    if len(gone) > max(50, indexed // 4):
        print(f"WARNING: {len(gone)} indexed photos seem to be missing; not forgetting them (is the drive there?)")
        gone = []
    for path in left_out + gone:
        for table in ("photos", "errors", "faces"):
            db.execute(f"DELETE FROM {table} WHERE path = ?", (path,))
    db.commit()
    if gone:
        print(f"forgot {len(gone)} photos that are no longer on disk")


def index(folders):
    folders = real_folders(folders)
    _gentle()
    db = open_db()
    known = {r[0]: r[1:] for r in db.execute("SELECT path, mtime, size, sharpness FROM photos")}
    # "can't open": earlier versions put files there that were only in use at the time. Those are tried again
    failed = {r[0]: r[1:] for r in db.execute("SELECT path, mtime, size FROM errors WHERE error NOT LIKE 'can''t open:%'")}
    todo = []  # (path, stat, needs_embedding)
    seen, skipped = set(), []
    remote = 0
    for p in find_photos(folders, skipped):
        try:
            st = p.stat()
        except FileNotFoundError:
            continue  # deleted or moved while we were looking
        except OSError:
            skipped.append(str(p))  # there, but not readable just now
            continue
        key = str(p)
        seen.add(key)
        if cloud_only(st):
            remote += 1
            continue
        if failed.get(key) == (st.st_mtime, st.st_size):
            continue
        row = known.get(key)
        changed = row is None or row[:2] != (st.st_mtime, st.st_size)
        if changed or row[2] is None:
            todo.append((p, st, changed))
    forget_vanished(db, folders, seen, len(known) + len(failed), skipped)
    if remote:
        print(f"skipped {remote} photos that are only in the cloud (not downloaded to this PC)")
    print(f"{len(todo)} photos to process ({sum(t[2] for t in todo)} need embeddings)")
    if not todo:
        return

    start = time.time()
    done = errors = later = 0
    with ThreadPoolExecutor(max_workers=DETAIL_WORKERS) as pool:  # decoding is CPU work: keep it cool
        for i in range(0, len(todo), BATCH):
            chunk = todo[i : i + BATCH]
            results = list(pool.map(analyse, [p for p, _, _ in chunk]))
            later += sum("later" in r for r in results)  # left as they are in the index, names and all
            ok = [(c, r) for c, r in zip(chunk, results) if "img" in r]
            to_embed = [(c, r) for c, r in ok if c[2]]
            # Before this batch's first write: the first one loads the model, which writes to the database itself and may
            # download for hours. Nobody else (a star given in Cull) should wait for that either.
            vectors = embed_images([r["img"] for _, r in to_embed]) if to_embed else []
            for (p, st, _), r in zip(chunk, results):
                if "error" in r:
                    errors += 1
                    db.execute("INSERT OR REPLACE INTO errors (path, mtime, size, error) VALUES (?, ?, ?, ?)",
                               (str(p), st.st_mtime, st.st_size, r["error"]))
                    db.execute("DELETE FROM photos WHERE path = ?", (str(p),))
            for ((p, st, _), r), v in zip(to_embed, vectors):
                db.execute(
                    "INSERT OR REPLACE INTO photos (path, mtime, size, embedding) VALUES (?, ?, ?, ?)",
                    (str(p), st.st_mtime, st.st_size, v.astype(np.float16).tobytes()),
                )
            db.executemany(
                "UPDATE photos SET sharpness = ?, phash = ?, width = ?, height = ?, brightness = ?, dark = ?, blown = ?"
                " WHERE path = ?",
                [(r["sharpness"], r["phash"], r["width"], r["height"], *r["exposure"], str(p)) for (p, _, _), r in ok],
            )
            db.executemany("DELETE FROM errors WHERE path = ?", [(str(p),) for (p, _, _), _ in ok])
            db.commit()
            done += len(chunk)
            print(f"  {done}/{len(todo)}  {done / max(time.time() - start, 0.01):.1f} photos/s  {errors} unreadable", end="\r")
    print(f"\nprocessed {done} photos in {time.time() - start:.0f}s, {errors} unreadable")
    if later:
        print(f"{later} photos couldn't be opened just now (in use, or the drive went away): the next run tries them again")


# ---------- details: EXIF, main colours, faces ----------

def _date(v):
    """EXIF '2017:12:24 10:11:12' -> '2017-12-24T10:11:12', or None for blanks like '0000:00:00'."""
    m = re.match(r"(\d{4})[:-](\d\d)[:-](\d\d)[ T]?(\d\d)?:?(\d\d)?:?(\d\d)?", v or "")
    if not m or not 1980 <= int(m[1]) <= 2100 or m[2] == "00":
        return None
    return f"{m[1]}-{m[2]}-{m[3]}T{m[4] or '00'}:{m[5] or '00'}:{m[6] or '00'}"


LENS_V = 1


def makernote_lens(path):
    """The lens from the camera's own maker notes (older Canon DSLRs name it only there), or None. Never raises."""
    import exifread

    try:
        with open(path, "rb") as f:
            tags = exifread.process_file(f, details=True)
    except Exception:
        return None
    for key in ("MakerNote LensModel", "MakerNote LensType"):
        v = str(tags.get(key) or "").strip().strip("\x00").strip()
        if v and not v.isdigit() and "unknown" not in v.lower():
            return v
    return None


_focal35s = {}


def _focal35_cached(path):
    """focal35(), remembered (it reads the file), for the soft photos the Why? card explains."""
    if path not in _focal35s:
        if len(_focal35s) > 5000:
            _focal35s.clear()
        _focal35s[path] = focal35(path)
    return _focal35s[path]


def focal35(path):
    """The photo's focal length as on a 35 mm (full-frame) camera, so a phone's 4.5 mm and a compact's 20 mm can be
    told from a DSLR's: the camera's own FocalLengthIn35mmFilm, else worked out from the sensor's width (focal plane
    resolution). None when the file gives neither; never raises."""
    import exifread

    try:
        with open(path, "rb") as f:
            tags = exifread.process_file(f, details=False)
        num = lambda k: float(tags[k].values[0]) if k in tags else None
        f35, focal = num("EXIF FocalLengthIn35mmFilm"), num("EXIF FocalLength")
        if f35 and f35 > 0:
            return round(f35)
        res = num("EXIF FocalPlaneXResolution")  # along the sensor's long side, whichever way the photo was held
        width = max(num("EXIF ExifImageWidth") or 0, num("EXIF ExifImageLength") or 0)
        unit = {2: 25.4, 3: 10.0, 4: 1.0}.get(int(num("EXIF FocalPlaneResolutionUnit") or 2))
        if focal and res and width and unit:
            crop = 36 / (width / res * unit)  # 36 mm across a full-frame sensor
            if 0.9 <= crop <= 8:
                return round(focal * crop)
    except Exception:
        pass
    return None


def read_exif(path):
    """Date taken, camera, lens, GPS and exposure. Missing tags come back as None; never raises."""
    import exifread

    try:
        with open(path, "rb") as f:
            tags = exifread.process_file(f, details=False)
    except Exception:
        return {}

    def text(key):
        v = tags.get(key)
        v = str(v).strip().strip("\x00").strip() if v is not None else ""
        return v or None

    def number(key, i=0):
        try:
            return float(tags[key].values[i])
        except (KeyError, IndexError, ValueError, ZeroDivisionError, TypeError):
            return None

    def degrees(key):
        try:
            d, m, s = (float(x) for x in tags[key].values[:3])
        except (KeyError, ValueError, ZeroDivisionError, TypeError):
            return None
        sign = -1 if text(key + "Ref") in ("S", "W") else 1
        return round(sign * (d + m / 60 + s / 3600), 6)

    make, model_ = text("Image Make"), text("Image Model")
    camera = model_
    if make and model_ and make.split()[0].lower() not in model_.lower():
        camera = f"{make.split()[0]} {model_}"  # "OLYMPUS IMAGING CORP." + "E-M10" -> "OLYMPUS E-M10"
    lat, lon = degrees("GPS GPSLatitude"), degrees("GPS GPSLongitude")
    if not lat and not lon:
        lat = lon = None  # 0,0 is a blank GPS block, not the Gulf of Guinea
    # Panasonic RW2 files keep ISO in their own tag 0x0017; newer cameras may use the EXIF 2.3 names
    iso = (number("EXIF ISOSpeedRatings") or number("EXIF PhotographicSensitivity")
           or number("EXIF RecommendedExposureIndex") or number("Image Tag 0x0017"))
    return {
        "taken": _date(text("EXIF DateTimeOriginal") or text("Image DateTime")),
        "camera": camera or make,
        "lens": text("EXIF LensModel") or makernote_lens(path),
        "lat": lat,
        "lon": lon,
        "iso": int(iso) if iso else None,
        "focal": number("EXIF FocalLength"),
        "fnumber": number("EXIF FNumber"),
        "exposure": text("EXIF ExposureTime"),
    }


def color_name(rgb):
    """Plain colour name for an RGB triple (0-255): one of COLORS."""
    h, s, v = colorsys.rgb_to_hsv(*(c / 255 for c in rgb))
    h *= 360
    if v < 0.2 or (v < 0.3 and s < 0.35):
        return "black"
    if s < 0.2 or (s < 0.3 and v < 0.45):
        return "white" if v > 0.8 else "grey"
    if h < 15 or h >= 345:
        return "pink" if s < 0.45 and v > 0.7 else "brown" if v < 0.45 else "red"
    if h < 45:
        return "brown" if v < 0.65 or s < 0.45 else "orange"  # skin, wood and sand are browns
    if h < 70:
        return "brown" if v < 0.45 else "yellow"
    if h < 165:
        return "green"
    if h < 195:
        return "teal"
    if h < 255:
        return "blue"
    if h < 290:
        return "purple"
    return "pink"


def main_colors(img, k=6):
    """[{name, share, hex}] biggest first: k-means on a 64x64 copy, clusters named and merged by name."""
    import cv2

    px = np.asarray(img.resize((64, 64)), dtype=np.float32).reshape(-1, 3)
    cv2.setRNGSeed(0)
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 1.0)
    _, labels, centers = cv2.kmeans(px, k, None, criteria, 2, cv2.KMEANS_PP_CENTERS)
    shares = np.bincount(labels.ravel(), minlength=k) / len(labels)
    named = {}
    for center, share in sorted(zip(centers, shares), key=lambda t: -t[1]):
        name = color_name(center)
        if name in named:
            named[name]["share"] += float(share)
        else:
            named[name] = {"name": name, "share": float(share), "hex": "#%02x%02x%02x" % tuple(int(c) for c in center)}
    out = sorted(named.values(), key=lambda c: -c["share"])
    for c in out:
        c["share"] = round(c["share"], 3)
    return out


_face_models = threading.local()  # OpenCV's DNN objects aren't safe to share between threads


def _model_bytes(name):
    """A face model's file, read here: on Windows, OpenCV and MediaPipe can't open a path with accents or another alphabet
    in it (a user called José)."""
    return np.fromfile(MODELS / name, dtype=np.uint8)


_NO_CONFIG = np.empty(0, np.uint8)  # ONNX models have no separate config file


def find_faces(img):
    """[(x, y, w, h, score, unit vector or None)] with the box as fractions of the photo.
    YuNet finds faces; SFace turns faces at least MIN_FACE_PX across into 128-number vectors."""
    import cv2

    if not hasattr(_face_models, "det"):
        _face_models.det = cv2.FaceDetectorYN.create(
            "onnx", _model_bytes("face_detection_yunet_2023mar.onnx"), _NO_CONFIG, (320, 320), 0.8, 0.3, 5000
        )
        _face_models.rec = cv2.FaceRecognizerSF.create("onnx", _model_bytes("face_recognition_sface_2021dec.onnx"), _NO_CONFIG)
    det, rec = _face_models.det, _face_models.rec
    bgr = cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)
    height, width = bgr.shape[:2]
    det.setInputSize((width, height))
    _, found = det.detect(bgr)
    faces = []
    for f in found if found is not None else []:
        x, y, w, h = (float(v) for v in f[:4])
        vector = None
        if min(w, h) >= MIN_FACE_PX:
            v = rec.feature(rec.alignCrop(bgr, f)).ravel()
            vector = v / np.linalg.norm(v)
        faces.append((x / width, y / height, w / width, h / height, float(f[14]), vector))
    return faces


def face_turn(img, box):
    """Which way a face looks: how far the nose sits to one side of the eyes and mouth, as a share of the face's width
    (+ towards the right of the photo, about 0.25 in profile), or None if the face isn't found again. box: fractions."""
    import cv2

    if not hasattr(_face_models, "turn"):
        _face_models.turn = cv2.FaceDetectorYN.create("onnx", _model_bytes("face_detection_yunet_2023mar.onnx"), _NO_CONFIG,
                                                          (320, 320), 0.6)
    bgr = cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)
    height, width = bgr.shape[:2]
    _face_models.turn.setInputSize((width, height))
    _, found = _face_models.turn.detect(bgr)
    x, y, w, h = box
    same = [f for f in (found if found is not None else []) if abs((f[0] + f[2] / 2) / width - (x + w / 2)) < 0.4 * w
            and abs((f[1] + f[3] / 2) / height - (y + h / 2)) < 0.4 * h]
    if not same:
        return None
    f = max(same, key=lambda f: f[2])  # x, y, w, h, then (x, y) of the eyes, the nose and the corners of the mouth
    return round(float((f[8] - (f[4] + f[6] + f[10] + f[12]) / 4) / f[2]), 3)


def face_sharpness(img, boxes):
    """Sharpness of the sharpest face big enough to recognise, 0 if there's none. boxes are (x, y, w, h)
    fractions of img. Each face is scaled to 112 px so big and small faces score alike."""
    import cv2

    width, height = img.size
    best = 0.0
    for x, y, w, h in boxes:
        if min(w * width, h * height) < MIN_FACE_PX:
            continue
        crop = img.crop((int(x * width), int(y * height), int((x + w) * width), int((y + h) * height)))
        gray = np.asarray(crop.resize((112, 112)).convert("L"), dtype=np.float32)
        best = max(best, float(cv2.Laplacian(gray, cv2.CV_32F).var()))
    return best


_markers = []  # every thread's landmarker, closed before exit: MediaPipe's own clean-up fails at interpreter shutdown


@atexit.register
def _close_markers():
    for m in _markers:
        m.close()


def _landmarker():
    if not hasattr(_face_models, "marker"):
        import mediapipe as mp
        from mediapipe.tasks.python import BaseOptions, vision

        options = vision.FaceLandmarkerOptions(
            base_options=BaseOptions(model_asset_buffer=_model_bytes("face_landmarker.task").tobytes()),
            output_face_blendshapes=True, num_faces=1, min_face_detection_confidence=0.3,
        )
        _face_models.marker = vision.FaceLandmarker.create_from_options(options)
        _face_models.mp = mp
        _markers.append(_face_models.marker)
    return _face_models.marker, _face_models.mp


OBJECT_MODEL = "efficientdet_lite2.tflite"  # MediaPipe's object detector (COCO's 80 kinds of thing), for the subject


def find_objects(img):
    """[(name, score, [x, y, w, h] fractions)] of the things the object detector sees in a photo (PIL image or RGB
    array, about 1000 px), surest first. [] when the model isn't there (a checkout without it): the subject is then
    found by what stands out."""
    if not hasattr(_face_models, "objects"):
        _face_models.objects = None
        if (MODELS / OBJECT_MODEL).is_file():
            import mediapipe as mp
            from mediapipe.tasks.python import BaseOptions, vision

            _face_models.objects = vision.ObjectDetector.create_from_options(vision.ObjectDetectorOptions(
                base_options=BaseOptions(model_asset_buffer=_model_bytes(OBJECT_MODEL).tobytes()), score_threshold=0.3, max_results=10))
            _face_models.mp = mp
            _markers.append(_face_models.objects)
    det = _face_models.objects
    if det is None:
        return []
    rgb = np.ascontiguousarray(np.asarray(img)[..., :3])
    h, w = rgb.shape[:2]
    found = det.detect(_face_models.mp.Image(image_format=_face_models.mp.ImageFormat.SRGB, data=rgb)).detections
    return [(d.categories[0].category_name, round(float(d.categories[0].score), 2),
             [round(d.bounding_box.origin_x / w, 3), round(d.bounding_box.origin_y / h, 3),
              round(d.bounding_box.width / w, 3), round(d.bounding_box.height / h, 3)]) for d in found if d.categories]


def focus_point(path):
    """(x, y) fractions of the upright photo where the camera focused, or None if its file doesn't say (or it was
    focused by hand). Sony keeps it in its maker notes (FocusLocation: width, height, x, y), Fujifilm as FocusPixel."""
    import exifread

    try:
        with open(path, "rb") as f:
            tags = exifread.process_file(f, details=True, stop_tag="FocusPixel")
    except Exception:  # an unreadable or unusual file: no focus point
        return None
    if "manual" in str(tags.get("MakerNote FocusMode", "")).lower():
        return None
    x = y = None
    loc = tags.get("MakerNote Tag 0x2027") if "sony" in str(tags.get("Image Make", "")).lower() else None
    pixel = tags.get("MakerNote FocusPixel")
    try:
        if loc and len(loc.values) == 4 and loc.values[0] and loc.values[1]:
            w, h, fx, fy = (float(v) for v in loc.values)
            x, y = fx / w, fy / h
        elif pixel and len(pixel.values) == 2:
            w = float(str(tags.get("EXIF ExifImageWidth", 0)) or 0)
            h = float(str(tags.get("EXIF ExifImageLength", 0)) or 0)
            if w and h:
                x, y = float(pixel.values[0]) / w, float(pixel.values[1]) / h
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    if x is None or not (0 < x < 1 and 0 < y < 1):
        return None
    turn = str(tags.get("Image Orientation", ""))  # the sensor's coordinates, turned the way the photo is shown
    if "90 CW" in turn:
        x, y = 1 - y, x
    elif "90 CCW" in turn:
        x, y = y, 1 - x
    elif "180" in turn:
        x, y = 1 - x, 1 - y
    return round(x, 3), round(y, 3)


def _eyes_and_smile(rgb, box):
    """(eyes closed 0-1, smile 0-1) for one face box in pixels, or (None, None) if the landmarker can't read it."""
    import cv2

    marker, mp = _landmarker()
    x, y, w, h = box
    side = max(w, h) * 1.8  # the landmarker wants the whole head with some margin
    cx, cy = x + w / 2, y + h / 2
    x0, y0 = int(max(0, cx - side / 2)), int(max(0, cy - side / 2))
    x1, y1 = int(min(rgb.shape[1], cx + side / 2)), int(min(rgb.shape[0], cy + side / 2))
    crop = np.ascontiguousarray(rgb[y0:y1, x0:x1])
    if crop.size == 0:
        return None, None
    if max(crop.shape[:2]) < 256:
        scale = 256 / max(crop.shape[:2])
        crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    result = marker.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=crop))
    if not result.face_blendshapes:
        return None, None
    s = {c.category_name: c.score for c in result.face_blendshapes[0]}
    closed = (s.get("eyeBlinkLeft", 0) + s.get("eyeBlinkRight", 0)) / 2
    smile = (s.get("mouthSmileLeft", 0) + s.get("mouthSmileRight", 0)) / 2
    return round(closed, 3), round(smile, 3)


_NOISE_K = np.array([[1, -2, 1], [-2, 4, -2], [1, -2, 1]], np.float32)  # sees grain, hardly sees smooth shading
_NOISE_SHARE = 0.112  # what focus_detail() measures on pure grain of strength 1 (worked out on random noise)


def focus_detail(gray):
    """How much fine detail a grayscale (float32) patch has, as Photo Cull measures it: variance of the Laplacian
    after a light blur (sigma 1), less the part that is only grain (estimated from the patch, median so its real
    edges barely count), per unit of the patch's own contrast. Sharp eyes measure about 7-10, slightly soft 5,
    clearly soft 2, whatever the ISO or the light."""
    import cv2

    if gray.size == 0 or min(gray.shape) < 8:
        return None
    measured = float(cv2.Laplacian(cv2.GaussianBlur(gray, (0, 0), 1.0), cv2.CV_32F).var())
    grain = 1.4826 * float(np.median(np.abs(cv2.filter2D(gray, cv2.CV_32F, _NOISE_K)[1:-1, 1:-1]))) / 6
    return 1000 * max(0.0, measured - _NOISE_SHARE * grain ** 2) / (float(gray.var()) + 25)


def eyes_sharpness(gray, box):
    """Sharpness of the eyes of one face: the band across the face where the eyes are, in gray (a big grayscale
    copy of the photo), box (x, y, w, h) in its pixels. Scaled so faces of any size measure alike."""
    import cv2

    x, y, w, h = box
    H, W = gray.shape
    band = gray[int(max(0, y + 0.2 * h)):int(min(H, y + 0.55 * h)), int(max(0, x + 0.05 * w)):int(min(W, x + 0.95 * w))]
    scale = min(1.0, EYES_PX / max(1.0, 0.4 * w))  # the eyes are about 0.4 of a face's width apart
    if band.size and scale < 1:
        band = cv2.resize(band, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    s = focus_detail(band)
    return None if s is None else round(s, 2)


def face_expressions(img, boxes, big=None):
    """[(main, sharp, closed, smile)] for each (x, y, w, h) fraction box of img (a FACE_PX copy). Only main faces
    are judged; the others get (0, None, None, None). sharp is measured on the eyes in big (a FOCUS_PX copy), if
    given."""
    import cv2

    width, height = img.size
    big = big or img
    gray = np.asarray(big.convert("L"), dtype=np.float32)
    biggest = max((w * width for _, _, w, _ in boxes), default=0)
    rgb = np.asarray(img)
    out = []
    for x, y, w, h in boxes:
        px = (x * width, y * height, w * width, h * height)
        if px[2] < MAIN_FACE_PX or px[2] < MAIN_FACE * biggest:
            out.append((0, None, None, None))
            continue
        sharp = eyes_sharpness(gray, (x * big.width, y * big.height, w * big.width, h * big.height))
        out.append((1, sharp, *_eyes_and_smile(rgb, px)))
    return out


def details(path):
    """EXIF, main colours, faces (with eyes and smiles) and face sharpness for one photo. Unreadable photos get EXIF only.
    None if it can't be read just now."""
    out = {"exif": read_exif(path), "colors": None, "faces": [], "expressions": [], "face_sharpness": None}
    try:
        img, _ = open_image(Path(path), FACE_PX)
    except Exception as e:
        return None if unavailable(path, e) else out
    out["colors"] = main_colors(img)
    out["faces"] = find_faces(img)
    boxes = [f[:4] for f in out["faces"]]
    out["face_sharpness"] = face_sharpness(img, boxes)
    big = None
    if boxes:
        try:
            big, _ = open_image(Path(path), FOCUS_PX)
        except Exception:
            pass
    out["expressions"] = face_expressions(img, boxes, big)
    return out


def _face_sharpness_for(path):
    """face_sharpness for an already-detailed photo, from its stored face boxes (no re-detection). None if it can't be read
    just now."""
    boxes = open_db().execute("SELECT x, y, w, h FROM faces WHERE path = ?", (path,)).fetchall()
    try:
        img, _ = open_image(Path(path), FACE_PX)
    except Exception as e:
        return None if unavailable(path, e) else 0.0
    return face_sharpness(img, boxes)


def add_face_sharpness(folders):
    """Measure face sharpness for detailed photos that don't have it yet (added after the first details pass)."""
    folders = real_folders(folders)
    _gentle()
    db = open_db()
    for folder in folders:  # photos without faces need no work
        db.execute(
            "UPDATE photos SET face_sharpness = 0 WHERE face_sharpness IS NULL AND details_v IS NOT NULL"
            " AND COALESCE(faces, 0) = 0 AND path LIKE ? ESCAPE '!'", (under(folder),)
        )
    db.commit()
    todo = [
        r[0]
        for folder in folders
        for r in db.execute(
            "SELECT path FROM photos WHERE face_sharpness IS NULL AND details_v IS NOT NULL AND path LIKE ? ESCAPE '!'",
            (under(folder),),
        )
    ]
    print(f"{len(todo)} photos need face sharpness")
    if not todo:
        return
    start = time.time()
    with ThreadPoolExecutor(max_workers=DETAIL_WORKERS) as pool:
        for i, (path, score) in enumerate(zip(todo, pool.map(_face_sharpness_for, todo)), 1):
            db.execute("UPDATE photos SET face_sharpness = ? WHERE path = ?", (score, path))
            if i % SAVE_EVERY == 0 or i == len(todo):
                db.commit()
                print(f"  {i}/{len(todo)}  {i / max(time.time() - start, 0.01):.1f} photos/s", end="\r")
    print(f"\nmeasured face sharpness for {len(todo)} photos in {time.time() - start:.0f}s")


def _expressions_for(job):
    """[(face id, main, sharp, closed, smile)] for one already-detailed photo, from its stored face boxes. None if it can't
    be read just now."""
    path, faces = job
    try:
        big, _ = open_image(Path(path), FOCUS_PX)
    except Exception as e:
        return None if unavailable(path, e) else []
    img = big.copy()
    img.thumbnail((FACE_PX, FACE_PX))
    return [(f[0], *e) for f, e in zip(faces, face_expressions(img, [f[1:] for f in faces], big))]


def add_expressions(folders):
    """Read eyes and smiles for the faces of detailed photos that don't have them yet (added after the first
    details pass). Uses the stored face boxes, so names and face groups are untouched. Safe to stop at any time."""
    folders = real_folders(folders)
    _gentle()
    db = open_db()
    for folder in folders:  # photos without faces need no work
        db.execute(
            "UPDATE photos SET expressions_v = ? WHERE (expressions_v IS NULL OR expressions_v < ?)"
            " AND details_v IS NOT NULL AND COALESCE(faces, 0) = 0 AND path LIKE ? ESCAPE '!'",
            (EXPRESSIONS_V, EXPRESSIONS_V, under(folder)),
        )
    db.commit()
    todo = []
    for folder in folders:
        for (path,) in db.execute(
            "SELECT path FROM photos WHERE (expressions_v IS NULL OR expressions_v < ?) AND details_v IS NOT NULL"
            " AND path LIKE ? ESCAPE '!'", (EXPRESSIONS_V, under(folder)),
        ).fetchall():
            try:
                if cloud_only(os.stat(path)):
                    continue  # reading it would download it
            except OSError:
                continue  # gone; the next index run forgets it
            todo.append((path, db.execute("SELECT id, x, y, w, h FROM faces WHERE path = ?", (path,)).fetchall()))
    print(f"{len(todo)} photos need eyes and smiles read")
    if not todo:
        return
    start = time.time()
    with ThreadPoolExecutor(max_workers=DETAIL_WORKERS) as pool:
        for i, ((path, _), faces) in enumerate(zip(todo, pool.map(_expressions_for, todo)), 1):
            if faces is not None:  # None: the next run tries again
                db.executemany("UPDATE faces SET main = ?, sharp = ?, closed = ?, smile = ? WHERE id = ?",
                               [(*f[1:], f[0]) for f in faces])
                db.execute("UPDATE photos SET expressions_v = ? WHERE path = ?", (EXPRESSIONS_V, path))
            if i % SAVE_EVERY == 0 or i == len(todo):
                db.commit()
                print(f"  {i}/{len(todo)}  {i / max(time.time() - start, 0.01):.1f} photos/s", end="\r")
    print(f"\nread eyes and smiles in {len(todo)} photos in {time.time() - start:.0f}s")


def _exposure_for(path):
    try:
        return exposure(open_image(Path(path))[0])
    except Exception:
        return None


def add_exposure(folders):
    """Measure exposure for indexed photos that don't have it yet (added after the first index run)."""
    folders = real_folders(folders)
    _gentle()
    db = open_db()
    todo = []
    for folder in folders:
        for (path,) in db.execute(
            "SELECT path FROM photos WHERE brightness IS NULL AND path LIKE ? ESCAPE '!'", (under(folder),)
        ).fetchall():
            try:
                if not cloud_only(os.stat(path)):
                    todo.append(path)
            except OSError:
                pass  # gone; the next index run forgets it
    print(f"{len(todo)} photos need exposure measured")
    if not todo:
        return
    start = time.time()
    with ThreadPoolExecutor(max_workers=DETAIL_WORKERS) as pool:
        for i, (path, e) in enumerate(zip(todo, pool.map(_exposure_for, todo)), 1):
            if e:
                db.execute("UPDATE photos SET brightness = ?, dark = ?, blown = ? WHERE path = ?", (*e, path))
            if i % SAVE_EVERY == 0 or i == len(todo):
                db.commit()
                print(f"  {i}/{len(todo)}  {i / max(time.time() - start, 0.01):.1f} photos/s", end="\r")
    print(f"\nmeasured exposure for {len(todo)} photos in {time.time() - start:.0f}s")


def _lens_for(path):
    """(lens or None, was the file readable?)"""
    lens = makernote_lens(path)
    return lens, bool(lens) or not unavailable(path, whole=False)


def add_lens(folders):
    """Read the lens from the maker notes of photos whose EXIF didn't name one (indexed before GoodGlass read them).
    Once per photo: lens_v marks it tried, found or not. Gentle like the other steps; cloud-only files are skipped."""
    folders = real_folders(folders)
    _gentle()
    db = open_db()
    todo = []
    for folder in folders:
        for (path,) in db.execute(
            "SELECT path FROM photos WHERE lens IS NULL AND lens_v IS NULL AND details_v IS NOT NULL"
            " AND path LIKE ? ESCAPE '!'", (under(folder),)
        ).fetchall():
            try:
                if not cloud_only(os.stat(path)):
                    todo.append(path)
            except OSError:
                pass  # gone; the next index run forgets it
    print(f"{len(todo)} photos need their lens read")
    if not todo:
        return
    start, found = time.time(), 0
    with ThreadPoolExecutor(max_workers=DETAIL_WORKERS) as pool:
        for i, (path, (lens, read)) in enumerate(zip(todo, pool.map(_lens_for, todo)), 1):
            if read:
                db.execute("UPDATE photos SET lens = ?, lens_v = ? WHERE path = ?", (lens, LENS_V, path))
            found += lens is not None
            if i % SAVE_EVERY == 0 or i == len(todo):
                db.commit()
                print(f"  {i}/{len(todo)}  {i / max(time.time() - start, 0.01):.1f} photos/s", end="\r")
    print(f"\nfound the lens of {found} of {len(todo)} photos in {time.time() - start:.0f}s")


def _overlap(a, b):
    """Intersection over union of two (x, y, w, h) boxes."""
    ix = max(0.0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    inter = ix * iy
    return inter / (a[2] * a[3] + b[2] * b[3] - inter or 1)


def _gentle():
    """Run this process below normal priority and keep OpenCV to one thread per worker,
    so a long details pass leaves the PC responsive and cool."""
    import cv2

    cv2.setNumThreads(1)
    if not getattr(_gentle, "done", False):
        desktop.lower_priority()
        _gentle.done = True


def add_details(folders):
    """EXIF, colours and faces for photos that don't have them yet (or have an older DETAILS_V).
    Safe to stop at any time: progress is saved every few photos and the next run carries on."""
    folders = real_folders(folders)
    _gentle()
    db = open_db()
    db.execute("DELETE FROM faces WHERE path NOT IN (SELECT path FROM photos)")  # recycled or moved away
    db.commit()
    todo = [
        r[0]
        for folder in folders
        for r in db.execute(
            "SELECT path FROM photos WHERE (details_v IS NULL OR details_v < ?) AND path LIKE ? ESCAPE '!'",
            (DETAILS_V, under(folder)),
        )
    ]
    local = []
    for path in todo:
        try:
            if not cloud_only(os.stat(path)):
                local.append(path)
        except OSError:
            pass  # gone; the next index run forgets it
    if len(local) < len(todo):
        print(f"skipped {len(todo) - len(local)} photos that are missing or only in the cloud")
    todo = local
    print(f"{len(todo)} photos need EXIF, colours and faces")
    if not todo:
        return
    start = time.time()
    with ThreadPoolExecutor(max_workers=DETAIL_WORKERS) as pool:
        for i, (path, d) in enumerate(zip(todo, pool.map(details, todo)), 1):
            if i % SAVE_EVERY == 0 or i == len(todo):  # the ones before this; this one goes with the next few
                db.commit()
                print(f"  {i}/{len(todo)}  {i / max(time.time() - start, 0.01):.1f} photos/s", end="\r")
            if d is None:
                continue  # can't be read just now: its faces and names stay, and the next run tries again
            e = d["exif"]
            named = db.execute(
                "SELECT x, y, w, h, person, not_person FROM faces WHERE path = ?"
                " AND (person IS NOT NULL OR not_person IS NOT NULL)", (path,)
            ).fetchall()
            db.execute(
                "UPDATE photos SET taken=?, camera=?, lens=?, lat=?, lon=?, iso=?, focal=?, fnumber=?, exposure=?,"
                " colors=?, faces=?, details_v=?, lens_v=? WHERE path=?",
                (
                    e.get("taken"), e.get("camera"), e.get("lens"), e.get("lat"), e.get("lon"), e.get("iso"),
                    e.get("focal"), e.get("fnumber"), e.get("exposure"),
                    json.dumps(d["colors"]) if d["colors"] else None, len(d["faces"]), DETAILS_V,
                    LENS_V if e else None, path,
                ),
            )
            db.execute(
                "UPDATE photos SET face_sharpness = ?, expressions_v = ? WHERE path = ?",
                (d["face_sharpness"], EXPRESSIONS_V if d["colors"] is not None else None, path),
            )
            db.execute("DELETE FROM faces WHERE path = ?", (path,))
            for (x, y, w, h, score, vector), expr in zip(d["faces"], d["expressions"]):
                # keep a name given to this face (or ruled out) before it was re-detected
                old = next((n for n in named if _overlap((x, y, w, h), n[:4]) > 0.5), (None,) * 6)
                db.execute(
                    "INSERT INTO faces (path, x, y, w, h, score, embedding, person, not_person, main, sharp, closed, smile)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (path, x, y, w, h, score, None if vector is None else vector.astype(np.float16).tobytes(), old[4], old[5], *expr),
                )
    db.commit()
    print(f"\nadded details to {len(todo)} photos in {time.time() - start:.0f}s")


def cluster_faces(min_size=4):
    """Group recognisable faces that look like the same person (HDBSCAN on SFace vectors).
    Group numbers change every run; names live on the faces, so they survive."""
    from sklearn.cluster import HDBSCAN

    db = open_db()
    rows = db.execute("SELECT id, embedding FROM faces WHERE embedding IS NOT NULL").fetchall()
    if len(rows) < min_size:
        return 0
    start = time.time()
    vectors = np.stack([np.frombuffer(r[1], dtype=np.float16) for r in rows]).astype(np.float32)
    labels = HDBSCAN(min_cluster_size=min_size, min_samples=3, copy=False).fit_predict(vectors)
    db.execute("UPDATE faces SET cluster = NULL")
    db.executemany(
        "UPDATE faces SET cluster = ? WHERE id = ?",
        [(int(label), r[0]) for r, label in zip(rows, labels) if label >= 0],
    )
    db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('grouped_faces', ?)", (str(len(rows)),))
    db.commit()
    groups = int(labels.max()) + 1
    print(f"grouped {int((labels >= 0).sum())} of {len(rows)} faces into {groups} people in {time.time() - start:.0f}s")
    return groups


# ---------- people ----------

def _cluster_names(db):
    """cluster -> the name most of its named faces have, for clusters with any named face."""
    names = {}
    for cluster, person, _ in db.execute(
        "SELECT cluster, person, COUNT(*) FROM faces WHERE cluster IS NOT NULL AND person IS NOT NULL"
        " GROUP BY cluster, person ORDER BY COUNT(*)"
    ):
        names[cluster] = person  # ordered by count, so the biggest wins
    return names


# An unnamed face is "likely" a named person when it is at least this similar (SFace cosine) to one of their
# named faces and beats every other named person by MATCH_MARGIN. Tested on the library by matching named faces
# against other events only: ~92% found, 99.6% right; look-alike relatives are the usual mix-up.
MATCH_SIMILARITY = 0.50
MATCH_MARGIN = 0.10
_matches = {"key": None, "value": {}}


def face_matches():
    """{name: {paths}} of photos with an unnamed face matching that person's named faces. Cached until
    faces or names change."""
    db = open_db()
    key = db.execute(
        "SELECT COUNT(*), MAX(id), COUNT(person), COUNT(not_person), TOTAL(LENGTH(person) * id),"
        " TOTAL(LENGTH(not_person) * id) FROM faces"
    ).fetchone()
    if _matches["key"] == key:
        return _matches["value"]
    rows = db.execute("SELECT path, person, not_person, embedding FROM faces WHERE embedding IS NOT NULL").fetchall()
    out = collections.defaultdict(set)
    named = [r for r in rows if r[1]]
    names = sorted({r[1] for r in named})
    if len(names) >= 1:
        unnamed = [r for r in rows if not r[1]]
        if unnamed:
            U = np.stack([np.frombuffer(r[3], dtype=np.float16).astype(np.float32) for r in unnamed])
            N = np.stack([np.frombuffer(r[3], dtype=np.float16).astype(np.float32) for r in named])
            labels = np.array([r[1] for r in named], dtype=object)
            best = np.stack([(U @ N[labels == n].T).max(axis=1) for n in names], axis=1)  # faces x people
            order = np.argsort(-best, axis=1)
            top = best[np.arange(len(U)), order[:, 0]]
            second = best[np.arange(len(U)), order[:, 1]] if len(names) > 1 else np.full(len(U), -1.0)
            for i in np.nonzero((top >= MATCH_SIMILARITY) & (top - second >= MATCH_MARGIN))[0]:
                name = names[order[i, 0]]
                if (unnamed[i][2] or "").lower() != name.lower():  # "Not <name>" wins
                    out[name].add(unnamed[i][0])
    _matches.update(key=key, value=dict(out))
    return _matches["value"]


def person_paths(name, matches=None, clusters=None):
    """{path: "named" | "likely"}. Named: you named a face in it. Likely: an unnamed face in it matches this
    person's named faces, or is in a face group that is mostly this person. matches and clusters: face_matches() and
    _cluster_names(), from a caller that asks about many people."""
    db = open_db()
    out = {}
    matches = face_matches() if matches is None else matches
    match = next((n for n in matches if n.lower() == name.lower()), None)
    for path in matches.get(match, ()):
        out[path] = "likely"
    clusters = [c for c, n in (_cluster_names(db) if clusters is None else clusters).items() if n.lower() == name.lower()]
    if clusters:
        marks = ",".join("?" * len(clusters))
        for (path,) in db.execute(
            f"SELECT DISTINCT path FROM faces WHERE person IS NULL AND cluster IN ({marks})"
            " AND (not_person IS NULL OR not_person <> ? COLLATE NOCASE)", (*clusters, name)
        ):
            out[path] = "likely"
    for (path,) in db.execute("SELECT DISTINCT path FROM faces WHERE person = ? COLLATE NOCASE", (name,)):
        out[path] = "named"
    return out


def doubtful_photos(name, margin=0.1):
    """{path: name it looks more like} for photos where a face named `name` looks clearly more like
    someone else you've named (by at least `margin` cosine against each person's average face).
    Usually a face group that held two similar people (a parent and child) got one name."""
    db = open_db()
    vectors = collections.defaultdict(list)
    for person, emb in db.execute("SELECT person, embedding FROM faces WHERE person IS NOT NULL AND embedding IS NOT NULL"):
        vectors[person].append(np.frombuffer(emb, dtype=np.float16).astype(np.float32))
    match = next((n for n in vectors if n.lower() == name.lower()), None)
    if match is None or len(vectors) < 2:
        return {}
    others = [n for n in vectors if n != match]
    own = _unit(np.mean(vectors[match], axis=0))
    centres = np.stack([_unit(np.mean(vectors[n], axis=0)) for n in others])
    out = {}
    for path, emb in db.execute(
        "SELECT path, embedding FROM faces WHERE person = ? AND embedding IS NOT NULL", (match,)
    ):
        v = np.frombuffer(emb, dtype=np.float16).astype(np.float32)
        sims = centres @ v
        best = int(np.argmax(sims))
        if sims[best] - float(own @ v) >= margin:
            out[path] = others[best]
    return out


def people():
    """Named people with how many photos they're in (named + likely)."""
    db = open_db()
    names = [r[0] for r in db.execute("SELECT DISTINCT person FROM faces WHERE person IS NOT NULL ORDER BY person")]
    out = []
    matches, clusters = face_matches(), _cluster_names(db)
    for n in names:
        paths = person_paths(n, matches, clusters)
        face = db.execute(
            "SELECT id FROM faces WHERE person = ? AND embedding IS NOT NULL ORDER BY score * w DESC LIMIT 1", (n,)
        ).fetchone()
        out.append({
            "name": n, "photos": len(paths), "named": sum(v == "named" for v in paths.values()),
            "face": face[0] if face else None,
        })
    return sorted(out, key=lambda p: -p["photos"])


# Words in file and folder names that are never someone's name.
NOT_NAMES = set("""
the and for with from our his her you all off out new old day days night again party team boys girls kids
pics pic photo photos picture pictures image images img dsc dji edit edited edits copy final crop cropped
small sml large big low high res jpg jpeg png raw enhanced lightened brighter export misc other others random
folder file stuff sort sorted best select favourites favorites album camera phone iphone android whatsapp
facebook received screenshot wallpapers wallpaper profile linkedin avatars sigs version family families
christmas birthday bday holiday holidays trip trips summer winter spring autumn beach house moving church
worship baptisms baptism wedding weddings stag hens engagement soccer sports sport football rugby surf surfing
cup plate final finals game games school lights jan feb mar apr may jun jul aug sep sept oct nov dec
january february march april june july august september october november december
""".split())


def _name_words(path):
    """Words in a photo's file name (weight 2) and folders (weight 0.5) that might be a name."""
    p = Path(path)
    parts = [(_FRAME.sub(" ", p.stem), 2.0)] + [(f, 0.5) for f in p.parent.parts[1:]]
    words = {}
    for part, weight in parts:
        for w in re.findall(r"[a-z]+", part.lower()):
            if len(w) >= 3 and w not in NOT_NAMES:
                words[w] = max(words.get(w, 0), weight)
    return words


def name_suggestions(db, clusters):
    """cluster -> up to 3 suggested names. First any named person whose faces look like the group, then
    words that turn up in this group's file and folder names but not across many other groups
    (a person's name sticks to one group; an event name like "Tutukaka" is shared by everyone there)."""
    faces_in = dict(db.execute("SELECT path, faces FROM photos WHERE faces > 0"))
    paths = collections.defaultdict(set)
    vectors = collections.defaultdict(list)
    named = collections.defaultdict(list)
    for cluster, path, emb, person in db.execute(
        "SELECT cluster, path, embedding, person FROM faces WHERE embedding IS NOT NULL AND (cluster IS NOT NULL OR person IS NOT NULL)"
    ):
        v = np.frombuffer(emb, dtype=np.float16).astype(np.float32)
        if cluster is not None:
            paths[cluster].add(path)
            vectors[cluster].append(v)
        if person:
            named[person].append(v)
    # look-alikes: group centre vs each named person's centre
    people = {n: _unit(np.mean(vs, axis=0)) for n, vs in named.items()}
    shares, spread = {}, collections.Counter()
    for c, ps in paths.items():
        score = collections.Counter()
        for path in ps:
            for w, weight in _name_words(path).items():
                score[w] += weight / max(1, faces_in.get(path) or 1)  # a name means more in a one-face photo
        shares[c] = {w: v / len(ps) for w, v in score.items()}
        spread.update(w for w, v in shares[c].items() if v >= 0.05)
    out = {}
    for c in clusters:
        found = []
        if people and vectors.get(c):
            centre = _unit(np.mean(vectors[c], axis=0))
            found += [n for sim, n in sorted(((float(centre @ v), n) for n, v in people.items()), reverse=True) if sim >= 0.55][:2]
        ranked = sorted(((v * np.log(len(paths) / max(1, spread[w])), w) for w, v in shares.get(c, {}).items()), reverse=True)
        found += [w.title() for score, w in ranked if score > 0.15 and w.title() not in found]
        out[c] = found[:3]
    return out


def _unit(v):
    return v / (np.linalg.norm(v) or 1)


def face_groups(limit=50, unnamed_only=True):
    """Face groups biggest first: {cluster, faces, photos, name, sample: [face ids], suggest: [names]}."""
    db = open_db()
    names = _cluster_names(db)
    rows = db.execute(
        "SELECT cluster, COUNT(*), COUNT(DISTINCT path) FROM faces WHERE cluster IS NOT NULL"
        " GROUP BY cluster ORDER BY COUNT(*) DESC"
    ).fetchall()
    out = []
    for cluster, faces, photos in rows:
        if unnamed_only and cluster in names:
            continue
        sample = [r[0] for r in db.execute(
            "SELECT id FROM faces WHERE cluster = ? ORDER BY score * w DESC LIMIT 12", (cluster,)
        )]
        out.append({"cluster": cluster, "faces": faces, "photos": photos, "name": names.get(cluster), "sample": sample})
        if len(out) == limit:
            break
    suggestions = name_suggestions(db, [g["cluster"] for g in out])
    for g in out:
        g["suggest"] = suggestions.get(g["cluster"], [])
    return out


def rename_person(old, new):
    """Rename a person everywhere. If `new` is already someone's name, the two become one person."""
    new = (new or "").strip()
    if not new:
        raise ValueError("the new name is empty")
    db = open_db()
    existing = db.execute("SELECT person FROM faces WHERE person = ? COLLATE NOCASE LIMIT 1", (new,)).fetchone()
    if existing and existing[0].lower() == old.lower():
        existing = None  # only the capitals change ("Sam lee" -> "Sam Lee"): a rename, not a merge
    new = existing[0] if existing else new  # merging into "Sam" keeps its spelling, not "sam"
    faces = db.execute("UPDATE faces SET person = ? WHERE person = ? COLLATE NOCASE", (new, old)).rowcount
    db.execute("UPDATE faces SET not_person = ? WHERE not_person = ? COLLATE NOCASE", (new, old))
    db.commit()
    return {"name": new, "faces": faces, "merged": bool(existing) and existing[0].lower() != old.lower()}


def not_person(name, paths):
    """Say these photos aren't of `name`: their faces named `name`, or "likely" `name`, lose it for good."""
    db = open_db()
    clusters = [c for c, n in _cluster_names(db).items() if n.lower() == name.lower()]
    changed = 0
    for path in paths:
        for fid, person, cluster in db.execute("SELECT id, person, cluster FROM faces WHERE path = ?", (path,)).fetchall():
            if (person or "").lower() == name.lower() or (person is None and cluster in clusters):
                db.execute("UPDATE faces SET person = NULL, not_person = ? WHERE id = ?", (name, fid))
                changed += 1
    db.commit()
    return changed


def name_faces(name, cluster=None, face_ids=(), exclude=()):
    """Give a name to a whole face group (minus the faces in exclude) and/or single faces.
    An empty name clears it."""
    db = open_db()
    name = (name or "").strip() or None
    if cluster is not None:
        # a face you said isn't this person stays out, even if regrouping put it here
        db.execute(
            "UPDATE faces SET person = ? WHERE cluster = ? AND (? IS NULL OR not_person IS NULL OR not_person <> ? COLLATE NOCASE)",
            (name, cluster, name, name),
        )
        for fid in exclude:
            db.execute("UPDATE faces SET person = NULL, cluster = NULL WHERE id = ?", (fid,))
    for fid in face_ids:  # naming one face by hand is deliberate, so it also lifts an old "not"
        db.execute("UPDATE faces SET person = ?, not_person = NULL WHERE id = ?", (name, fid))
    db.commit()


# ---------- queries (used by the CLI and the MCP server) ----------

def _where(folder=None, date_from=None, date_to=None, camera=None, color=None, min_faces=None, lens=None, **settings):
    """SQL filter on photos for search and filter_photos. Dates are prefixes: '2018', '2018-12', '2018-12-24'.
    lens is part of the lens's name; settings are SETTING_FILTERS (iso_min=800, aperture_max=2.8, shutter_max=1/500...)."""
    sql, params = ["path LIKE ? ESCAPE '!'"], [under(folder)]
    part = lambda text: "%" + text.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"  # as typed: no wildcards
    if lens:
        sql.append("lens LIKE ? ESCAPE '!'")
        params.append(part(lens))
    for name, value in settings.items():
        if name not in SETTING_FILTERS:
            raise TypeError(f"unknown filter {name}")
        if value is not None:
            column, op = SETTING_FILTERS[name]
            sql.append(f"{column} {op} ?")
            params.append(float(value))
    if date_from:
        sql.append("substr(taken, 1, length(?)) >= ?")
        params += [date_from, date_from]
    if date_to:
        sql.append("substr(taken, 1, length(?)) <= ?")
        params += [date_to, date_to]
    if camera:
        sql.append("(camera LIKE ? ESCAPE '!' OR lens LIKE ? ESCAPE '!')")
        params += [part(camera), part(camera)]
    if color:
        if color.lower() not in COLORS:
            raise ValueError(f"color must be one of {', '.join(COLORS)}")
        sql.append(
            "EXISTS (SELECT 1 FROM json_each(photos.colors)"
            " WHERE json_extract(value, '$.name') = ? AND json_extract(value, '$.share') >= 0.15)"
        )
        params.append(color.lower())
    if min_faces:
        sql.append("faces >= ?")
        params.append(min_faces)
    return " AND ".join(sql), params


def photo_info(path):
    """Date, camera, colours and named people for one photo (for a video: its length, frame size and date)."""
    db = open_db()
    keys = ("taken", "camera", "lens", "lat", "lon", "iso", "focal", "fnumber", "exposure", "colors", "faces", "width", "height")
    row = db.execute(f"SELECT {', '.join(keys)} FROM photos WHERE path = ?", (path,)).fetchone()
    if not row:
        return video_info_row(path)
    info = dict(zip(keys, row))
    info["colors"] = [c["name"] for c in json.loads(info["colors"])] if info["colors"] else []
    info["people"] = [r[0] for r in db.execute(
        "SELECT DISTINCT person FROM faces WHERE path = ? AND person IS NOT NULL", (path,)
    )]
    return {k: v for k, v in info.items() if v not in (None, [])}

def _vectors(db, folder=None, person=None, **filters):
    where, params = _where(folder, **filters)
    rows = db.execute(f"SELECT path, embedding FROM photos WHERE {where}", params).fetchall()
    if person:
        keep = person_paths(person)
        rows = [r for r in rows if r[0] in keep]
    if not rows:
        return [], np.zeros((0, 1), dtype=np.float32)
    return [r[0] for r in rows], np.stack([np.frombuffer(r[1], dtype=np.float16) for r in rows]).astype(np.float32)


def _top(paths, matrix, q, k):
    """Best k matches, showing a RAW+JPEG pair once (whichever ranks first)."""
    scores = matrix @ q
    results, shots = [], set()
    for i in np.argsort(-scores):
        p = Path(paths[i])
        shot = (str(p.parent).lower(), p.stem.lower())
        if shot in shots:
            continue
        shots.add(shot)
        results.append({"path": paths[i], "score": round(float(scores[i]), 3)})
        if len(results) == k:
            break
    return results


def _photos_and_videos(db, q, k, folder, media, **filters):
    """Best k photos and/or videos for vector q. Videos come with media="video", the time of their best frame (t)
    and their length; filters only photos have (camera, colour, faces, person) leave videos out."""
    if media not in MEDIA:
        raise ValueError(f"media must be one of {', '.join(MEDIA)}")
    out = []
    if media != "videos":
        paths, matrix = _vectors(db, folder, **filters)
        out += _top(paths, matrix, q, k) if paths else []
    if media != "photos":
        out += _video_top(db, q, k, folder, **filters)
    return sorted(out, key=lambda r: -r["score"])[:k]


def search(query, k=24, folder=None, media="all", **filters):
    """Best matches for a description, among photos (and videos, see media) passing the filters (see _where, plus
    person=name)."""
    return _photos_and_videos(open_db(), embed_text(query), k, folder, media, **filters)


def filter_photos(k=50, folder=None, person=None, **filters):
    """Photos passing the filters, newest first, for when there's nothing to describe."""
    where, params = _where(folder, **filters)
    rows = open_db().execute(f"SELECT path, taken FROM photos WHERE {where} ORDER BY taken DESC, path", params).fetchall()
    if person:
        keep = person_paths(person)
        rows = [r for r in rows if r[0] in keep]
    return [{"path": p, "taken": t} for p, t in rows[:k]]


def similar(path, k=24, folder=None, media="photos", t=None, **filters):
    """Photos (or videos too, see media) that look like a photo, or like a video's frame at t seconds (its frame
    nearest t; the first if no t). A photo that isn't indexed has to be inside a location or a culled shoot, and that's
    decided from its name alone: only looking at \\\\server\\share\\x.jpg makes Windows sign in to that server, and the path
    can come from a web link or from text an AI app has read. Raises ValueError for any other path."""
    if not path:
        raise ValueError("which photo? Give its full path")
    db = open_db()
    row = db.execute("SELECT embedding FROM photos WHERE path = ?", (str(Path(path)),)).fetchone()
    frames = [] if row else db.execute("SELECT t, embedding FROM video_frames WHERE path = ? ORDER BY t", (str(Path(path)),)).fetchall()
    if row:
        q = np.frombuffer(row[0], dtype=np.float16).astype(np.float32)
    elif frames:
        near = min(frames, key=lambda f: abs(f[0] - float(t or 0)))
        q = np.frombuffer(near[1], dtype=np.float16).astype(np.float32)
    else:
        p = Path(os.path.normpath(path))
        if not p.is_absolute() or indexed_root(p) is None:
            raise ValueError(f"{path} isn't in the index, or in a folder {desktop.APP_NAME} reads")
        q = embed_images([open_image(p)[0]])[0]
    return _photos_and_videos(db, q, k, folder, media, **filters)


def blurry(k=50, folder=None, max_sharpness=None):
    """Blurriest first. Photos with an in-focus face (face_sharpness >= SHARP_FACE) are left out: a sharp
    face on a soft background is a good photo, even when the grid score is low."""
    sql = (
        "SELECT path, sharpness FROM photos WHERE sharpness IS NOT NULL AND path LIKE ? ESCAPE '!'"
        f" AND COALESCE(face_sharpness, 0) < {SHARP_FACE}"
    )
    skip, params = not_ignored()
    sql += skip
    params = [under(folder), *params]
    if max_sharpness is not None:
        sql += " AND sharpness <= ?"
        params.append(max_sharpness)
    rows = open_db().execute(sql + " ORDER BY sharpness LIMIT ?", (*params, k)).fetchall()
    return [{"path": p, "sharpness": round(s, 1)} for p, s in rows]


SAME_MOMENT_SECONDS = 300


def _same_moment(taken_a, taken_b, path_a, path_b):
    """Taken within SAME_MOMENT_SECONDS by EXIF, or (without both dates) in the same folder."""
    if taken_a and taken_b:
        try:
            gap = abs((datetime.fromisoformat(taken_a) - datetime.fromisoformat(taken_b)).total_seconds())
            return gap <= SAME_MOMENT_SECONDS
        except ValueError:
            pass
    return Path(path_a).parent == Path(path_b).parent


def sharper_shots(paths):
    """{blurry path: a clearly sharper shot of the same moment}, for the paths that have one.
    Same moment = burst look-alike (pHash + SigLIP, within BURST_FRAMES camera frames) taken within
    SAME_MOMENT_SECONDS of each other, or in the same folder when either has no date; looks alone pair up
    a 2008 beach with a 2025 one. Clearly sharper = at least twice as sharp and above LIKELY_BLURRY.
    A RAW+JPEG twin is the same shot, so never counts."""
    db = open_db()
    rows = db.execute("SELECT path, embedding, phash, sharpness, taken FROM photos WHERE phash IS NOT NULL").fetchall()
    index = {r[0]: i for i, r in enumerate(rows)}
    asked = [index[p] for p in paths if p in index]
    if not asked:
        return {}
    matrix = np.stack([np.frombuffer(r[1], dtype=np.float16) for r in rows]).astype(np.float32)
    hashes = np.array([int(r[2], 16) for r in rows], dtype=np.uint64)
    sharp = np.array([r[3] or 0 for r in rows], dtype=np.float32)
    max_hamming, min_similarity = LOOKALIKE["bursts"]
    sims = matrix[asked] @ matrix.T
    out = {}
    for row, i in enumerate(asked):
        best = None
        for j in np.nonzero((sims[row] >= min_similarity) & (sharp >= max(LIKELY_BLURRY, 2 * sharp[i])))[0]:
            a, b = rows[i][0], rows[j][0]
            if _same_shot(a, b) or int(np.bitwise_count(hashes[i] ^ hashes[j])) > max_hamming:
                continue
            if (_frame_gap(a, b) or 0) > BURST_FRAMES or not _same_moment(rows[i][4], rows[j][4], a, b):
                continue
            if best is None or sharp[j] > sharp[best]:
                best = j
        if best is not None:
            out[rows[i][0]] = rows[best][0]
    return out


def corrupt(folder=None):
    skip, params = not_ignored()
    rows = open_db().execute(
        f"SELECT path, error FROM errors WHERE path LIKE ? ESCAPE '!'{skip} ORDER BY path", (under(folder), *params)
    ).fetchall()
    return [{"path": p, "error": e} for p, e in rows]


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def exact_duplicates(folder=None):
    """Byte-identical files. Only files sharing a size are hashed."""
    db = open_db()
    skip, params = not_ignored()
    rows = db.execute(
        f"SELECT path, sha256 FROM photos WHERE path LIKE ? ESCAPE '!'{skip} AND size IN "
        f"(SELECT size FROM photos WHERE path LIKE ? ESCAPE '!'{skip} GROUP BY size HAVING COUNT(*) > 1)",
        (under(folder), *params, under(folder), *params),
    ).fetchall()
    groups = {}
    for path, digest in rows:
        if digest is None:
            try:
                if cloud_only(os.stat(path)):
                    continue  # hashing would download it
                digest = _sha256(path)
            except OSError:
                continue  # deleted or moved since it was indexed; the next index run drops it
            db.execute("UPDATE photos SET sha256 = ? WHERE path = ?", (digest, path))
        groups.setdefault(digest, []).append(path)
    db.commit()
    return drop_ignored_sets([sorted(g) for g in groups.values() if len(g) > 1])


# ---------- video duplicates ----------

# Videos aren't indexed (no SigLIP for them): Duplicates finds copies of them straight from the folders, by size
# and by name and length. Lengths and frame sizes come from ffprobe, kept in a file so each video is probed once.
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".avi", ".mts", ".m2ts", ".3gp", ".wmv", ".mpg", ".mpeg", ".mkv", ".webm"}
VIDEO_INFO_PATH = DATA / "videos.json"
SAME_LENGTH = 0.5  # seconds: a copy re-saved by an app or phone keeps its length to well within this
SAME_FRAMES = 10  # max pHash bits different (of 64) between the frames a quarter and three quarters in
_video_lock = threading.Lock()


def _walk_videos(folder, skipped=None):
    """(path, os.stat) of every video in a folder, cloud-only ones included, leaving out ignored folders and Selects.
    skipped: see _walk."""
    skip = [os.path.normcase(r["folder"]) for r in ignored() if r.get("folder")]
    for dirpath, names in _walk(folder, skipped, lambda d: os.path.normcase(d) in skip):
        for name in names:
            if os.path.splitext(name)[1].lower() in VIDEO_EXTS:
                p = os.path.join(dirpath, name)
                try:
                    yield p, os.stat(p)
                except FileNotFoundError:
                    continue
                except OSError:
                    if skipped is not None:
                        skipped.append(p)  # there, but not readable just now


def find_videos(folder=None):
    """(path, os.stat) of every video in a folder (or every location), leaving out ignored folders, Selects and
    videos that are only in the cloud (reading one would download it)."""
    for f in [folder_path(folder)] if folder else locations():
        for p, st in _walk_videos(f):
            if not cloud_only(st):
                yield p, st


def _run(tool, args):
    """stdout of ffprobe or ffmpeg (b"" if it isn't installed, fails or hangs), with no console window and at
    below-normal priority, so a long video pass leaves the PC responsive (and cool)."""
    import subprocess
    exe = desktop.tool(tool)
    if not exe:
        return b""
    try:
        return subprocess.run([exe, "-v", "error", *args], capture_output=True, timeout=60,
                              **desktop.popen_kwargs(low=True)).stdout
    except (OSError, subprocess.TimeoutExpired):
        return b""


def _probe(path):
    """(seconds, width, height) from ffprobe; Nones if it isn't installed or can't read the file."""
    try:
        info = json.loads(_run("ffprobe", ["-select_streams", "v:0", "-show_entries", "stream=width,height:format=duration",
                                           "-of", "json", path]) or b"{}")
        stream = (info.get("streams") or [{}])[0]
        dur = info.get("format", {}).get("duration")
        return (float(dur) if dur not in (None, "N/A") else None), stream.get("width"), stream.get("height")
    except ValueError:
        return None, None, None


def video_frame(path, seconds, width):
    """A PIL image of the frame at `seconds`, `width` pixels wide, or None. One thread for decoding and filters:
    ffmpeg otherwise starts a thread per core, and all cores flat out can overload some PCs."""
    data = _run("ffmpeg", ["-threads", "1", "-filter_threads", "1", "-ss", f"{max(seconds, 0):.2f}", "-i", path,
                           "-frames:v", "1", "-vf", f"scale={width}:-2", "-threads", "1",
                           "-f", "image2pipe", "-vcodec", "bmp", "-"])
    try:
        return Image.open(io.BytesIO(data)).convert("RGB") if data else None
    except OSError:
        return None


def _frame_hashes(path, seconds):
    """pHashes of the frames a quarter and three quarters of the way in: what the video shows, whatever its size."""
    import imagehash
    frames = [video_frame(path, seconds * t, 256) for t in (0.25, 0.75)]
    return [str(imagehash.phash(f)) for f in frames] if all(frames) else None


def video_info(paths, frames=False):
    """{path: (seconds, width, height, frame hashes or None)}, probing only videos that are new or changed since
    last time. Frame hashes (slower: two ffmpeg seeks) only when asked for."""
    with _video_lock:
        try:
            cache = json.loads(VIDEO_INFO_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cache = {}
        out, changed = {}, False
        for p in paths:
            try:
                st = os.stat(p)
            except OSError:
                continue
            hit = cache.get(p)
            if not hit or hit[:2] != [st.st_mtime, st.st_size] or len(hit) != 6:
                hit = [st.st_mtime, st.st_size, *_probe(p), None]
                cache[p], changed = hit, True
            if frames and hit[5] is None and hit[2]:
                hit[5] = _frame_hashes(p, hit[2]) or []
                changed = True
            out[p] = tuple(hit[2:])
        if changed:
            tmp = VIDEO_INFO_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(cache), encoding="utf-8")
            tmp.replace(VIDEO_INFO_PATH)
        return out


def _ends_hash(path, size):
    """The first and last MB of a file: enough to tell two videos of one size apart without reading gigabytes."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read(1 << 20))
        if size > 2 << 20:
            f.seek(-(1 << 20), os.SEEK_END)
            h.update(f.read())
    return h.hexdigest()


def _look_alike(a, b):
    import imagehash
    return bool(a and b) and all(imagehash.hex_to_hash(x) - imagehash.hex_to_hash(y) <= SAME_FRAMES for x, y in zip(a, b))


def video_duplicates(folder=None):
    """Groups of copies of one video: the same size (and the same first and last MB), or the same name (ignoring
    "- Copy", "(2)"), the same length and frames that look alike. A camera's name (MVI_0012, 00034.MTS) comes round
    again on every card, and AVCHD clip lengths come in steps, so name and length alone would pair different clips."""
    videos = dict(find_videos(folder))
    parent = {p: p for p in videos}

    def root(p):
        while parent[p] != p:
            parent[p] = p = parent[parent[p]]
        return p

    by_size = collections.defaultdict(list)
    for p, st in videos.items():
        by_size[st.st_size].append(p)
    for size, same in by_size.items():
        if len(same) < 2 or size == 0:
            continue
        by_ends = collections.defaultdict(list)
        for p in same:
            try:
                by_ends[_ends_hash(p, size)].append(p)
            except OSError:
                pass
        for g in by_ends.values():
            for p in g[1:]:
                parent[root(p)] = root(g[0])

    by_name = collections.defaultdict(list)
    for p in videos:
        by_name[_name_key(p)].append(p)
    info = video_info([p for same in by_name.values() if len(same) > 1 for p in same])
    pairs = [(a, b) for same in by_name.values() for i, a in enumerate(same) for b in same[i + 1:]
             if root(a) != root(b) and info.get(a, [None])[0] is not None and info.get(b, [None])[0] is not None
             and abs(info[a][0] - info[b][0]) <= SAME_LENGTH]
    frames = video_info({p for pair in pairs for p in pair}, frames=True)
    for a, b in pairs:
        if _look_alike(frames.get(a, [None] * 4)[3], frames.get(b, [None] * 4)[3]):
            parent[root(b)] = root(a)

    groups = collections.defaultdict(list)
    for p in videos:
        groups[root(p)].append(p)
    return drop_ignored_sets([sorted(g) for g in groups.values() if len(g) > 1])


# ---------- video search ----------

# Videos are searched by a handful of their frames: about one every VIDEO_EVERY seconds, at most VIDEO_FRAMES, each
# from the middle of an equal slice of the video, so the very first and last moments (black, a fade, a thumb over
# the lens) are left out. A video ranks by its best-matching frame.
VIDEO_EVERY = 10
VIDEO_FRAMES = 12
VIDEO_FRAME_PX = 512  # SigLIP looks at 384 px; a little more survives its own resize
BROWSER_PLAYS = {".mp4", ".m4v", ".mov", ".webm", ".mkv"}  # Edge/Chrome play these (codec allowing); others show frames


def frame_times(seconds):
    """Where to take a video's frames, in seconds."""
    if not seconds or seconds <= 0:
        return [0.0]
    n = max(1, min(VIDEO_FRAMES, math.ceil(seconds / VIDEO_EVERY)))
    return [round(seconds * (i + 0.5) / n, 2) for i in range(n)]


def _video_date(created, path):
    """Date taken as local time 'YYYY-MM-DDTHH:MM:SS': the video's creation_time tag (UTC), else a phone-style name
    (VID_20190714_031233), else None."""
    if created:
        try:
            t = datetime.fromisoformat(created.replace("Z", "+00:00"))
            if t.year >= 1980:  # cameras without a clock write 1904 or 1970
                return (t.astimezone() if t.tzinfo else t).replace(tzinfo=None, microsecond=0).isoformat()
        except ValueError:
            pass
    m = _STAMP.search(Path(path).stem)
    return _date(f"{m[1][:4]}:{m[1][4:6]}:{m[1][6:]} {m[2][:2]}:{m[2][2:4]}:{m[2][4:]}") if m else None


def video_meta(path):
    """(seconds, width, height as shown (turned for portrait phone videos), date taken) from ffprobe; None for what it
    can't tell."""
    try:
        info = json.loads(_run("ffprobe", [
            "-select_streams", "v:0", "-show_entries",
            "stream=width,height:stream_tags=rotate,creation_time:stream_side_data=rotation:format=duration:format_tags=creation_time",
            "-of", "json", path]) or b"{}")
    except ValueError:
        info = {}
    stream, fmt = (info.get("streams") or [{}])[0], info.get("format") or {}
    try:
        seconds = float(fmt.get("duration"))
    except (TypeError, ValueError):
        seconds = None
    w, h = stream.get("width"), stream.get("height")
    turn = (stream.get("tags") or {}).get("rotate") or next(
        (sd["rotation"] for sd in stream.get("side_data_list") or [] if "rotation" in sd), 0)
    try:
        if abs(int(float(turn))) % 180 == 90:
            w, h = h, w
    except (TypeError, ValueError):
        pass
    created = (fmt.get("tags") or {}).get("creation_time") or (stream.get("tags") or {}).get("creation_time")
    return seconds, w, h, _video_date(created, path)


def _video_frames(path, again=True):
    """(meta, [(t, frame)]) for one video, or (None, []) if it can't be read just now. Frames one after another: three
    videos are read at once."""
    meta = video_meta(path)
    frames = [(t, video_frame(path, t, VIDEO_FRAME_PX)) for t in frame_times(meta[0])]
    good = [(t, f) for t, f in frames if f is not None]
    if len(good) < len(frames) and unavailable(path, whole=False):
        return None, []
    if not good and again:  # ffmpeg doesn't say why: one that was in use a moment ago works now
        return _video_frames(path, False)
    return meta, good


def _forget_videos(db, folders, seen, indexed, skipped=()):
    """Drop rows for videos gone from these folders, as forget_vanished does for photos: never a folder that isn't
    there (unplugged drive) or anything in skipped, never more than a quarter at once. Videos in ignored folders are left out on purpose."""
    skip = [r["folder"] for r in ignored() if r.get("folder")]
    gone = [p for f in folders if Path(f).is_dir()
            for (p,) in db.execute("SELECT path FROM videos WHERE path LIKE ? ESCAPE '!'", (under(f),)) if p not in seen]
    left_out = [p for p in gone if _never_indexed(p) or any(_inside(p, s) for s in skip)]
    vanished = [p for p in gone if p not in left_out and not any(_inside(p, s) for s in skipped)]
    if len(vanished) > max(50, indexed // 4):
        print(f"WARNING: {len(vanished)} indexed videos seem to be missing; not forgetting them (is the drive there?)")
        vanished = []
    for p in left_out + vanished:
        db.execute("DELETE FROM video_frames WHERE path = ?", (p,))
        db.execute("DELETE FROM videos WHERE path = ?", (p,))
    db.commit()
    if vanished:
        print(f"forgot {len(vanished)} videos that are no longer on disk")


def index_videos(folders):
    """Frames of new and changed videos, embedded with the same SigLIP as photos, so search finds them. Incremental
    (mtime and size), skips videos only in the cloud, ignored folders and Selects. ffmpeg runs one thread at
    below-normal priority, DETAIL_WORKERS videos at a time."""
    import shutil

    if not (desktop.tool("ffmpeg") and desktop.tool("ffprobe")):
        print("videos not indexed: ffmpeg and ffprobe aren't on PATH")
        return
    folders = real_folders(folders)
    _gentle()
    db = open_db()
    known = {r[0]: r[1:] for r in db.execute("SELECT path, mtime, size FROM videos")}
    todo, seen, skipped, remote = [], set(), [], 0
    for folder in folders:
        for p, st in _walk_videos(folder, skipped):
            seen.add(p)
            if cloud_only(st):
                remote += 1
            elif known.get(p) != (st.st_mtime, st.st_size):
                todo.append((p, st))
    _forget_videos(db, folders, seen, len(known), skipped)
    if remote:
        print(f"skipped {remote} videos that are only in the cloud (not downloaded to this PC)")
    print(f"{len(todo)} videos to index")
    if not todo:
        return
    start, frames_done, errors, later = time.time(), 0, 0, 0
    with ThreadPoolExecutor(max_workers=DETAIL_WORKERS) as pool:
        for i, ((p, st), (meta, frames)) in enumerate(zip(todo, pool.map(_video_frames, [p for p, _ in todo])), 1):
            if meta is None:
                later += 1  # what the index has stays, and the next run tries again
                continue
            seconds, w, h, taken = meta
            vectors = embed_images([f for _, f in frames]) if frames else []  # before the first write, as in index()
            db.execute("DELETE FROM video_frames WHERE path = ?", (p,))
            if frames:
                db.executemany("INSERT INTO video_frames (path, t, embedding) VALUES (?, ?, ?)",
                               [(p, t, v.astype(np.float16).tobytes()) for (t, _), v in zip(frames, vectors)])
            else:
                errors += 1
            db.execute("INSERT OR REPLACE INTO videos (path, mtime, size, duration, width, height, taken, frames, error)"
                       " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (p, st.st_mtime, st.st_size, seconds, w, h, taken, len(frames),
                        None if frames else "no frame could be read (damaged, or a format ffmpeg can't open)"))
            db.commit()
            frames_done += len(frames)
            print(f"  {i}/{len(todo)}  {i / max(time.time() - start, 0.01):.2f} videos/s  {frames_done} frames  {errors} unreadable", end="\r")
    print(f"\nindexed {len(todo) - later} videos ({frames_done} frames) in {time.time() - start:.0f}s, {errors} unreadable")
    if later:
        print(f"{later} videos couldn't be opened just now (in use, or the drive went away): the next run tries them again")


def _video_where(folder=None, date_from=None, date_to=None, camera=None, color=None, min_faces=None, person=None,
                 lens=None, **settings):
    """SQL filter on videos like _where, or None when a filter only photos have is used (camera, colour, faces,
    lens and the shooting settings)."""
    if camera or color or min_faces or person or lens or any(v is not None for v in settings.values()):
        return None, []
    sql, params = ["v.path LIKE ? ESCAPE '!'"], [under(folder)]
    if date_from:
        sql.append("substr(v.taken, 1, length(?)) >= ?")
        params += [date_from, date_from]
    if date_to:
        sql.append("substr(v.taken, 1, length(?)) <= ?")
        params += [date_to, date_to]
    return " AND ".join(sql), params


def _video_top(db, q, k, folder=None, **filters):
    """Best k videos for vector q, each scored by its best-matching frame, with that frame's time."""
    where, params = _video_where(folder, **filters)
    if where is None:
        return []
    rows = db.execute("SELECT f.path, f.t, f.embedding, v.duration FROM video_frames f JOIN videos v ON v.path = f.path"
                      f" WHERE {where}", params).fetchall()
    if not rows:
        return []
    scores = np.stack([np.frombuffer(r[2], dtype=np.float16) for r in rows]).astype(np.float32) @ q
    best = {}
    for i in np.argsort(-scores):
        p, t, _, seconds = rows[i]
        if p not in best:
            best[p] = {"path": p, "score": round(float(scores[i]), 3), "media": "video", "t": t,
                       "duration": None if seconds is None else round(seconds, 1)}
            if len(best) == k:
                break
    return list(best.values())


MEDIA = ("all", "photos", "videos")


def video_info_row(path):
    """What the index knows about one video, or None."""
    row = open_db().execute("SELECT duration, width, height, taken, frames, error FROM videos WHERE path = ?",
                            (path,)).fetchone()
    if not row:
        return None
    info = dict(zip(("duration", "width", "height", "taken", "frames", "error"), row))
    info["frame_times"] = [t for (t,) in open_db().execute("SELECT t FROM video_frames WHERE path = ? ORDER BY t", (path,))]
    return {"media": "video", **{k: v for k, v in info.items() if v not in (None, [])}}


def _same_shot(a, b):
    """A RAW file and its JPEG twin are one shot, not a duplicate."""
    pa, pb = Path(a), Path(b)
    return pa.parent == pb.parent and pa.stem.lower() == pb.stem.lower() and pa.suffix.lower() != pb.suffix.lower()


# Camera file names, with any edit suffix: IMG_0081, PC120082, P6050041, DSC01843-Enhanced-NR, DJI_0539 - Copy.
# Up to 7 digits: 8 would be a date (phone names are matched by _STAMP instead).
_FRAME = re.compile(r"([A-Za-z]+_?)(\d{3,7})(?!\d)")
# Phone file names carry the time taken: IMG_20211202_143546, PXL_20251207_221740525, 20211202_143546.
_STAMP = re.compile(r"(?:[A-Za-z]+_)?(\d{8})_(\d{6})(\d{0,3})(?!\d)")


# Words in the names cameras, phones, apps and editors give files (IMG_1234, PXL_20251207_221740525,
# IMG-20230101-WA0001, Screenshot 2023-01-01 at 10.00.00, DSC01843-Enhanced-NR - Copy, image (3)).
_GIVEN_WORDS = {
    "img", "image", "images", "imgp", "cimg", "mvimg", "photo", "photos", "pic", "pict", "picture", "pxl", "dsc", "dscf",
    "dscn", "dcim", "dji", "gopr", "vid", "video", "mov", "scan", "scanned", "screenshot", "screen", "shot", "untitled",
    "unnamed", "download", "downloaded", "file", "copy", "edit", "edited", "enhanced", "hdr", "pano", "panorama", "burst",
    "cover", "raw", "jpg", "jpeg", "heic", "export", "exported", "final", "version", "received", "messenger", "creation",
    "snapseed", "signal", "whatsapp", "sam", "cap", "capture", "frame", "still", "the", "and", "at",
}


def renamed(path):
    """True when a file has a name you gave it ("kiss", "Beach day 012") rather than one a camera, phone or app gave
    it. Usually your own edit of a favourite, so the duplicate views keep it."""
    stem = Path(path).stem.lower()
    if re.fullmatch(r"[0-9a-f_-]{16,}", stem):  # a hash or UUID some app named it
        return False
    # a word of its own (not glued to digits, like 462fgd830 or P4220024) that no camera or app uses
    return any(w.isalpha() and len(w) >= 3 and w not in _GIVEN_WORDS for w in re.split(r"[^a-z0-9]+", stem))


_EDIT_WORDS = {"edit", "edited", "enhanced", "hdr", "pano", "nr", "denoise", "copy", "export"}


def edited(path):
    """A camera file name with an edit added: DSC01843-Enhanced-NR, IMG_1234-Edit, P4220024 copy."""
    stem = Path(path).stem
    m = _STAMP.match(stem) or _FRAME.match(stem)
    return bool(m) and any(w in _EDIT_WORDS for w in re.split(r"[^a-z0-9]+", stem[m.end():].lower()))


SOURCE_SECONDS = 2  # edits keep the capture time; a burst's frames sit a second or so apart
SOURCE_SIMILARITY = 0.8


def raw_sources(paths):
    """{renamed or edited photo: the RAW it was made from}, for those whose RAW is indexed. The RAW is taken within
    SOURCE_SECONDS of the edit (edits keep the capture time), and the most alike one if a burst has several."""
    db, out = open_db(), {}
    for p in paths:
        if not (renamed(p) or edited(p)):
            continue
        row = db.execute("SELECT taken, embedding FROM photos WHERE path = ?", (p,)).fetchone()
        if not row or not row[0] or row[1] is None:
            continue
        try:
            t = datetime.fromisoformat(row[0])
        except ValueError:
            continue
        span = [(t + timedelta(seconds=s)).isoformat() for s in (-SOURCE_SECONDS, SOURCE_SECONDS)]
        cands = [(c, e) for c, e in db.execute(
            "SELECT path, embedding FROM photos WHERE taken BETWEEN ? AND ? AND path != ?", (*span, p))
            if Path(c).suffix.lower() in RAW_EXTS and not edited(c) and e is not None]
        if not cands:
            continue
        v = np.frombuffer(row[1], dtype=np.float16).astype(np.float32)
        sim, src = max((float(np.frombuffer(e, dtype=np.float16).astype(np.float32) @ v), c) for c, e in cands)
        if sim >= SOURCE_SIMILARITY:
            out[p] = src
    return out


def kept_raw(raw):
    """The renamed or edited photo a RAW is the source of, or None. Such a RAW is never removed from here."""
    if Path(raw).suffix.lower() not in RAW_EXTS:
        return None
    db = open_db()
    row = db.execute("SELECT taken FROM photos WHERE path = ?", (raw,)).fetchone()
    try:
        t = datetime.fromisoformat(row[0]) if row and row[0] else None
    except ValueError:
        t = None
    if t is None:
        return None
    span = [(t + timedelta(seconds=s)).isoformat() for s in (-SOURCE_SECONDS, SOURCE_SECONDS)]
    near = [c for (c,) in db.execute("SELECT path FROM photos WHERE taken BETWEEN ? AND ? AND path != ?", (*span, raw))]
    return next((e for e, src in raw_sources(near).items() if src == raw), None)


def _name_key(path):
    """A file's name without "- Copy", " (2)" and the like, to tell a different name from a copy of the same one."""
    return re.sub(r"(\s*-\s*copy|\s*\(\d+\)|[-_ ]copy)+$", "", Path(path).stem.lower()).strip()


def renamed_keepers(group, keep):
    """Files in a duplicate group to keep as well as `keep` (a set of paths): each renamed file whose name isn't
    already kept, with its RAW/JPEG twin. Copies of one renamed file (same name, other folders) keep just one."""
    names = {_name_key(p) for p in keep}
    extra = set()
    for p in group:
        if p not in keep and renamed(p) and _name_key(p) not in names:
            names.add(_name_key(p))
            extra |= {q for q in group if q == p or _same_shot(q, p)}
    return extra


def _frame_gap(a, b):
    """How far apart two shots are by their file names (0 = the same shot), or None if the names don't say.
    Camera names: frames apart. Phone names: seconds apart (at least 1 if the times differ at all).
    Tripod shots a second apart look identical to pHash and SigLIP, so only the name tells them apart."""
    sa, sb = _STAMP.match(Path(a).stem), _STAMP.match(Path(b).stem)
    if sa and sb:
        if sa.groups() == sb.groups():
            return 0
        try:
            ta, tb = (datetime.strptime(m[1] + m[2], "%Y%m%d%H%M%S") for m in (sa, sb))
        except ValueError:
            return None
        return max(1, round(abs((ta - tb).total_seconds())))
    ma, mb = _FRAME.match(Path(a).stem), _FRAME.match(Path(b).stem)
    if ma and mb and ma[1].lower() == mb[1].lower():
        return abs(int(ma[2]) - int(mb[2]))
    return None


def near_duplicates(folder=None, kind="copies"):
    """Groups of look-alike photos. kind="copies": resized or re-saved copies of one photo.
    kind="bursts": shots of the same moment a second apart, for picking the best one.
    A pair must match on both layout (pHash) and content (SigLIP); either alone over-groups.
    Groups are stars, not chains: the best photo (highest resolution, then sharpest, then RAW,
    the one the web UI keeps) anchors a group and only photos matching it directly join, so a
    sequence of shots can't link up end to end. Members must also be close enough in camera
    frame number to each other, so an edited export can't pull in the frames either side of it."""
    max_hamming, min_similarity = LOOKALIKE[kind]
    max_frames = 0 if kind == "copies" else BURST_FRAMES  # a copy is the same frame; a burst is nearby frames
    skip, params = not_ignored()
    rows = open_db().execute(
        "SELECT path, embedding, phash, width, height, sharpness FROM photos"
        f" WHERE phash IS NOT NULL AND path LIKE ? ESCAPE '!'{skip} ORDER BY path",
        (under(folder), *params),
    ).fetchall()
    if not rows:
        return []
    paths = [r[0] for r in rows]
    matrix = np.stack([np.frombuffer(r[1], dtype=np.float16) for r in rows]).astype(np.float32)
    hashes = np.array([int(r[2], 16) for r in rows], dtype=np.uint64)
    neighbours = [[] for _ in paths]
    for start in range(0, len(paths), 2048):
        sims = matrix[start : start + 2048] @ matrix.T
        for a, b in zip(*np.nonzero(sims >= min_similarity)):
            a += start
            if (
                a < b
                and int(np.bitwise_count(hashes[a] ^ hashes[b])) <= max_hamming
                and not _same_shot(paths[a], paths[b])
                and (_frame_gap(paths[a], paths[b]) or 0) <= max_frames
            ):
                neighbours[a].append((float(sims[a - start, b]), b))
                neighbours[b].append((float(sims[a - start, b]), a))

    def rank(i):
        _, _, _, w, h, sharp = rows[i]
        return ((w or 0) * (h or 0), sharp or 0, Path(paths[i]).suffix.lower() in RAW_EXTS, -i)

    taken, groups = set(), []
    for anchor in sorted(range(len(paths)), key=rank, reverse=True):
        if anchor in taken or not neighbours[anchor]:
            continue
        members = []
        for _, b in sorted(neighbours[anchor], reverse=True):  # closest first
            if b not in taken and all((_frame_gap(paths[b], paths[m]) or 0) <= max_frames for m in members):
                members.append(b)
        if members:
            taken.update(members, [anchor])
            groups.append(sorted(paths[i] for i in [anchor, *members]))
    return sorted(drop_ignored_sets(groups), key=len, reverse=True)


# ---------- best of a burst ----------

# Focus, as Photo Cull judges it. A frame is soft when its subject (its sharpest main face, else the whole frame)
# has less than SOFT_SHARE of the detail the same subject has in the sharpest frame of its moment, or its sharpest
# face's eyes measure below FACES_SOFT (focus_detail). A soft frame is never suggested; a moment of only soft
# frames gets no suggestion, and its sharpest frame stands for it in "Best of each".
FACES_SOFT = 3.0
SOFT_SHARE = 0.55


def _quality(paths):
    """{path: {sharpness, face_sharpness, brightness, dark, blown, faces: [(sharp, closed, smile, (x, y, w, h))] of main
    faces}}. A face's sharpness is left out (None) until it's measured the current way (EXPRESSIONS_V), so old and
    new measures are never compared."""
    db = open_db()
    paths = list(paths)
    out = {}
    for i in range(0, len(paths), 500):
        chunk = paths[i : i + 500]
        marks = ",".join("?" * len(chunk))
        for p, *v in db.execute(
            f"SELECT path, sharpness, face_sharpness, brightness, dark, blown, expressions_v FROM photos WHERE path IN ({marks})",
            chunk,
        ):
            out[p] = dict(zip(("sharpness", "face_sharpness", "brightness", "dark", "blown", "expressions_v"), v), faces=[])
        for p, sharp, closed, smile, *box in db.execute(
            f"SELECT path, sharp, closed, smile, x, y, w, h FROM faces WHERE main = 1 AND path IN ({marks})", chunk
        ):
            current = (out[p]["expressions_v"] or 0) >= EXPRESSIONS_V
            out[p]["faces"].append((sharp if current else None, closed, smile, tuple(box)))
    return out


def blurry_line(sharpnesses):
    """The blurry line for a shoot outside the library, from its photos' sharpness (LIKELY_BLURRY for a handful)."""
    values = [v for v in sharpnesses if v is not None]
    if len(values) < 8:
        return LIKELY_BLURRY
    scaled = LIKELY_BLURRY * float(np.median(values)) / LIBRARY_SHARP_MEDIAN
    return min(2 * LIKELY_BLURRY, max(LIKELY_BLURRY / 2, scaled))


def problems(q, blurry=LIKELY_BLURRY):
    """Plain-English problems with one photo, from a _quality() row: blurry (below the blurry line), eyes closed, exposure."""
    out = []
    e = exposure_problem(q["brightness"], q["dark"], q["blown"])
    faces = [f for f in q["faces"] if f[0] is not None]
    if e == "too dark":
        pass  # a dark frame has little contrast, so it always measures soft: don't call it blurry too
    elif (q["sharpness"] or 0) < blurry and (q["face_sharpness"] or 0) < SHARP_FACE:
        out.append("blurry")
    elif faces and max(f[0] for f in faces) < FACES_SOFT:
        out.append("faces out of focus")  # even the sharpest face's eyes are soft
    judged = [f for f in q["faces"] if f[1] is not None]
    closed = sum(f[1] >= EYES_CLOSED for f in judged)
    if closed:
        out.append("eyes closed" if len(judged) == 1 else f"eyes closed ({closed} of {len(judged)})")
    if e:
        out.append(e)
    return out


def _subject_face(fs):
    """The sharpest main face that has been measured: in a group shot the focus lands on someone."""
    judged = [f for f in fs if f[0] is not None]
    return max(judged, key=lambda f: f[0]) if judged else None


def _same_subject(a, b):
    """Two frames' subject faces are about the same place and size, so very likely the same person."""
    if a is None or b is None:
        return False
    (ax, ay, aw, ah), (bx, by, bw, bh) = a[3], b[3]
    return abs((ax + aw / 2) - (bx + bw / 2)) <= 0.15 and abs((ay + ah / 2) - (by + bh / 2)) <= 0.15 and 0.6 <= aw / bw <= 1.6


def judge_group(paths, quality=None):
    """(the suggested best of a group of shots of one moment or None, its reasons, {path: score 0-100}, {soft paths},
    the sharpest frame). Shots are compared with each other, as Photo Cull does: focus on the subject first (a soft
    frame can't make up for it with a smile; it's never suggested), then everyone's eyes open, smiles, nobody
    missing, exposure."""
    quality = quality or _quality(paths)
    paths = [p for p in paths if p in quality]
    if not paths:
        return None, [], {}, set(), None
    rows = [quality[p] for p in paths]
    faces = [r["faces"] for r in rows]
    subjects = [_subject_face(fs) for fs in faces]
    by_face = all(s is not None for s in subjects)  # like is compared with like: eyes, else the whole frame
    sharp = [s[0] if by_face else (r["sharpness"] or 0) for r, s in zip(rows, subjects)]
    top_sharp = max(sharp) or 1
    top_subject = subjects[sharp.index(max(sharp))]
    most_faces = max(len(fs) for fs in faces)
    scores, reasons, soft = {}, {}, set()
    for p, r, fs, s, subject in zip(paths, rows, faces, sharp, subjects):
        # softer than the sharpest frame counts only for the same subject (not someone else's face)
        comparable = not by_face or _same_subject(subject, top_subject)
        if (len(paths) > 1 and comparable and s < SOFT_SHARE * top_sharp) or (by_face and s < FACES_SOFT):
            soft.add(p)
        judged = [f for f in fs if f[1] is not None]
        eyes = sum(f[1] < EYES_CLOSED for f in judged) / len(judged) if judged else 1
        smile = float(np.mean([f[2] for f in judged])) if judged else 0
        present = len(fs) / most_faces if most_faces else 1
        expo = 0 if exposure_problem(r["brightness"], r["dark"], r["blown"]) else 1
        sharp_rel = s / top_sharp
        scores[p] = round(45 * sharp_rel + 25 * eyes + 10 * smile + 10 * present + 10 * expo if most_faces
                          else 75 * sharp_rel + 25 * expo, 1)
        why = []
        if s == top_sharp:
            why.append("sharpest eyes" if by_face and most_faces else "sharpest")
        if judged and eyes == 1:
            why.append("everyone's eyes open" if len(judged) > 1 else "eyes open")
        smiling = sum(f[2] >= SMILING for f in judged)
        if smiling:
            why.append(f"{smiling} of {len(judged)} smiling" if len(judged) > 1 else "smiling")
        if expo and r["brightness"] is not None:
            why.append("well exposed")
        reasons[p] = why
    fine = [p for p in paths if p not in soft]
    best = max(fine, key=lambda p: scores[p]) if fine else None
    sharpest = paths[sharp.index(max(sharp))]
    return best, reasons[best] if best else [], scores, soft, sharpest


# ---------- culling one shoot ----------

# A shoot is split into moments as Photo Cull does, per camera: frames at most BURST_SECONDS apart are one
# burst; within MOMENT_SECONDS a frame joins if it looks like one of the last three (MOMENT_LOOKALIKE: pHash
# bits, SigLIP cosine), or looks very alike (MOMENT_SIMILAR); a moment never spans more than MOMENT_SPAN.
# Capture times here are whole seconds, so a burst is the same or the next second.
BURST_SECONDS = 1
MOMENT_SECONDS = 45
MOMENT_SPAN = 180
MOMENT_LOOKALIKE = (20, 0.85)
MOMENT_SIMILAR = 0.93
SHOOT_MAX = 5000  # more shots than this isn't one shoot: pick a smaller folder


def shot_key(path):
    """One key for a shot: a RAW and its JPEG twin share it."""
    return os.path.normcase(str(Path(path).with_suffix("")))


def _seconds(taken):
    try:
        return datetime.fromisoformat(taken).timestamp() if taken else None
    except ValueError:
        return None


def _moment_alike(a, b):
    sim = float(a["vec"] @ b["vec"])
    max_bits, min_sim = MOMENT_LOOKALIKE
    return sim >= MOMENT_SIMILAR or (sim >= min_sim and int(np.bitwise_count(a["hash"] ^ b["hash"])) <= max_bits)


def _moments(shots):
    """Split shots (in time order) into moments. A moment only grows forward in time and only from shots like its
    recent members, so a long event never chains into one giant group. Each camera (and card folder) has its own
    open moment, so two cameras firing at once don't break each other's bursts."""
    groups, open_group = [], {}
    for s in shots:
        cam = (s["camera"], s["folder"])
        g = open_group.get(cam)
        if g and s["t"] is not None and g[-1]["t"] is not None:
            gap = s["t"] - g[-1]["t"]
            frames = _frame_gap(s["source"], g[-1]["source"])
            if 0 <= gap <= BURST_SECONDS and (frames is None or frames <= BURST_FRAMES):
                g.append(s)
                continue
            if 0 <= gap <= MOMENT_SECONDS and s["t"] - g[0]["t"] <= MOMENT_SPAN and any(_moment_alike(s, m) for m in g[-3:]):
                g.append(s)
                continue
        open_group[cam] = [s]
        groups.append(open_group[cam])
    return groups


def in_deletes(path):
    return any(part.lower() == DELETES.lower() for part in Path(path).parent.parts)


def _sharp_scores(quality):
    """{path: 0-100} sharpness compared with the rest of this shoot, as Photo Cull shows it: 90 = sharper than 90%
    of it. Photos of people are scored on their sharpest main face against the other photos of people; the rest on
    their sharpest part against the whole shoot."""
    def percentiles(values):
        ordered = sorted(values.values())
        if len(ordered) < 2:
            return {k: 100 for k in values}
        return {k: round(100 * float(np.searchsorted(ordered, v, side="left")) / (len(ordered) - 1)) for k, v in values.items()}

    frame = percentiles({p: q["sharpness"] or 0 for p, q in quality.items()})
    faces = {p: max(f[0] for f in q["faces"] if f[0] is not None) for p, q in quality.items()  # its sharpest face's eyes
             if any(f[0] is not None for f in q["faces"])}
    by_face = percentiles(faces) if len(faces) >= 3 else {}
    return {p: by_face.get(p, v) for p, v in frame.items()}


def shoot_kind(folder):
    row = open_db().execute("SELECT kind FROM cull_kind WHERE folder = ?", (str(folder).lower(),)).fetchone()
    return row[0] if row and row[0] in aesthetics.KINDS else None


def set_shoot_kind(folder, kind):
    if kind not in aesthetics.KINDS:
        raise ValueError("unknown kind of shoot")
    db = open_db()
    db.execute("INSERT OR REPLACE INTO cull_kind (folder, kind) VALUES (?, ?)", (str(folder).lower(), kind))
    db.commit()


def looks_todo(sources):
    """[(path, mtime, main face boxes)] of these shots with no current looks measurement."""
    db = open_db()
    have = {}
    for i in range(0, len(sources), 500):
        chunk = sources[i : i + 500]
        have.update({p: (m, l) for p, m, l in db.execute(
            f"SELECT path, mtime, looks FROM cull_looks WHERE path IN ({','.join('?' * len(chunk))})", chunk)})
    todo = []
    for p in sources:
        try:
            mtime = os.path.getmtime(p)
        except OSError:
            continue
        m, looks = have.get(p, (None, None))
        if m == mtime and looks and json.loads(looks).get("v") == aesthetics.LOOKS_V:
            continue
        boxes = [list(b) for b in db.execute("SELECT x, y, w, h FROM faces WHERE main = 1 AND path = ?", (p,))]
        todo.append((p, mtime, boxes))
    return todo


def save_looks(path, mtime, looks):
    db = open_db()
    db.execute("INSERT OR REPLACE INTO cull_looks (path, mtime, looks) VALUES (?, ?, ?)", (path, mtime, json.dumps(looks)))
    db.commit()


def _looks(sources):
    db = open_db()
    out = {}
    for i in range(0, len(sources), 500):
        chunk = sources[i : i + 500]
        for p, l in db.execute(f"SELECT path, looks FROM cull_looks WHERE path IN ({','.join('?' * len(chunk))})", chunk):
            out[p] = json.loads(l)
    return out


def _marks(db, keys):
    """{shot key: (rating, flag)} for the shots of these that have a mark."""
    out = {}
    for i in range(0, len(keys), 500):
        chunk = keys[i : i + 500]
        for k, r, f in db.execute(f"SELECT shot, rating, flag FROM marks WHERE shot IN ({','.join('?' * len(chunk))})", chunk):
            out[k] = (r, f)
    return out


def shoot(folder):
    """Every shot in a folder (and its subfolders), in time order, split into moments, with the suggested best of
    each moment, plain reasons, problems and your marks. A RAW and its JPEG twin are one shot, judged by the JPEG.
    Shots in a Deletes folder are left out. The fields are the ones Photo Cull's review page uses."""
    db = open_db()
    rows = db.execute(
        "SELECT path, taken, camera, phash, embedding, width, height, sharpness, size, iso, exposure, fnumber, focal, lens"
        " FROM photos WHERE phash IS NOT NULL AND path LIKE ? ESCAPE '!'", (under(folder),)
    ).fetchall()
    by_key = {}
    for path, taken, camera, phash, emb, w, h, sharp, size, iso, exposure, fnumber, focal, lens in rows:
        if in_deletes(path):
            continue
        by_key.setdefault(shot_key(path), []).append(
            {"path": path, "taken": taken, "camera": camera, "phash": phash, "emb": emb, "w": w, "h": h,
             "sharpness": sharp, "size": size, "iso": iso, "exposure": exposure, "fnumber": fnumber, "focal": focal,
             "lens": lens})
    if len(by_key) > SHOOT_MAX:
        raise ValueError(f"{len(by_key):,} shots: that's more than one shoot. Pick a smaller folder.")
    shots = []
    for key, files in by_key.items():
        files.sort(key=lambda f: Path(f["path"]).suffix.lower() in RAW_EXTS)  # the camera's JPEG beats a RAW preview
        src = files[0]
        first = lambda field: next((f[field] for f in files if f[field] is not None), None)
        shots.append({
            "key": key, "source": src["path"], "files": [f["path"] for f in files], "name": Path(src["path"]).stem,
            "folder": str(Path(src["path"]).parent), "taken": first("taken"), "camera": first("camera"),
            "iso": first("iso"), "exposure": first("exposure"), "fnumber": first("fnumber"), "focal": first("focal"),
            "lens": first("lens"), "w": src["w"], "h": src["h"], "sharpness": None if src["sharpness"] is None else round(src["sharpness"], 1),
            "size": sum(f["size"] or 0 for f in files), "raw": any(Path(f["path"]).suffix.lower() in RAW_EXTS for f in files),
            "vec": np.frombuffer(src["emb"], dtype=np.float16).astype(np.float32), "hash": np.uint64(int(src["phash"], 16)),
        })
    for s in shots:
        s["t"] = _seconds(s["taken"])
    shots.sort(key=lambda s: (s["t"] is None, s["t"] or 0, s["source"].lower()))
    quality = _quality([s["source"] for s in shots])
    sharp_scores = _sharp_scores(quality)
    # in the library: its own calibration; a shoot culled on its own: its own median, as Photo Cull does
    blurry = LIKELY_BLURRY if location_of(folder_path(folder)) else blurry_line(q["sharpness"] for q in quality.values())
    boxes = {}  # every face, background ones too: [x, y, w, h, eyes shut, main face, face id]
    who = {}  # main faces' people: their name, else the face group the indexer put them in
    sources = [s["source"] for s in shots]
    for i in range(0, len(sources), 500):
        chunk = sources[i : i + 500]
        for p, fid, x, y, w, h, main, closed, cluster, person in db.execute(
            f"SELECT path, id, x, y, w, h, main, closed, cluster, person FROM faces WHERE path IN ({','.join('?' * len(chunk))}) ORDER BY id", chunk
        ):
            boxes.setdefault(p, []).append([x, y, w, h, int(closed is not None and closed >= EYES_CLOSED), int(bool(main)), fid])
            if main and (person or (cluster is not None and cluster >= 0)):
                ids = who.setdefault(p, [])
                pid = person or f"#{cluster}"
                if not any(x[0] == pid for x in ids):
                    ids.append([pid, fid])
    looks = _looks(sources)
    kind = shoot_kind(folder) or "general"
    best_of = {}
    excluded = check_excluded(folder, shots)
    marks = _marks(db, [s["key"] for s in shots])
    out = []
    for gid, g in enumerate(_moments(shots)):
        pick, reasons, scores, soft, sharpest = (judge_group([s["source"] for s in g], quality) if len(g) > 1
                                                 else (None, [], {}, set(), None))
        lead = pick or sharpest  # stands for the moment in "Best of each", even when every frame is soft
        if pick:
            best_of[gid] = pick
        for s in g:
            rating, flag = marks.get(s["key"], (0, ""))
            q = quality.get(s["source"])
            judged = [f for f in q["faces"] if f[1] is not None] if q else []
            found = problems(q, blurry) if q else []
            if s["source"] in soft and not any(p in found for p in ("blurry", "faces out of focus")):
                found.insert(0, "softer than the others")
            out.append({
                **{k: v for k, v in s.items() if k not in ("vec", "hash", "t")},
                "group": gid, "group_size": len(g), "suggested": s["source"] == pick, "lead": s["source"] == lead,
                "reasons": reasons if s["source"] == pick else [], "score": scores.get(s["source"]),
                "problems": found, "rating": rating, "flag": flag,
                "sharp_score": sharp_scores.get(s["source"]), "face_boxes": boxes.get(s["source"], []),
                "main_faces": len(q["faces"]) if q else 0, "eyes_open": sum(f[1] < EYES_CLOSED for f in judged),
                "smiling": sum(f[2] >= SMILING for f in judged), "excluded": s["key"] in excluded,
                "people": who.get(s["source"], []), "_soft": s["source"] in soft and len(g) > 1,
            })
    # overall quality, suggested stars and a report for each shot (aesthetics), stars shared out across the shoot
    by_group = {}
    for s in out:
        q = quality.get(s["source"])
        main = [list(f[3]) for f in q["faces"]] if q else []
        weak = any(p in ("blurry", "faces out of focus") for p in s["problems"])
        j = aesthetics.judge(looks.get(s["source"]), problems=s["problems"], sharp_score=s["sharp_score"], soft=s.pop("_soft"),
                             faces=s["main_faces"], judged=sum(1 for f in (q["faces"] if q else []) if f[1] is not None),
                             eyes_open=s["eyes_open"], smiling=s["smiling"], kind=kind, shutter=shutter_seconds(s.get("exposure")),
                             focal=s.get("focal"), f35=_focal35_cached(s["source"]) if weak and s.get("focal") else None,
                             face_boxes=main, all_faces=len(s["face_boxes"]))
        s["quality"], s["report"], s["coach"], s["shot_type"], s["_j"] = j["score"], j["report"], j["coach"], aesthetics.shot_type(main), j
        if s["group_size"] > 1:
            by_group.setdefault(s["group"], {})[s["source"]] = j
    aesthetics.share_stars([s["_j"] for s in out])
    for gid, judged in by_group.items():
        aesthetics.rank_group(judged, best_of.get(gid))
    for s in out:
        s["stars_suggested"] = s.pop("_j")["stars"]
    return _with_videos(out, folder)


# ---------- one tip per shoot ----------

# One short tip from the shoot itself, about something to change next time. Only problems that are rarely a choice
# count (soft from too slow a shutter, faces out of focus wide open, eyes closed): exposure and long exposures are
# often on purpose, so they never make a tip. Shots you picked are left out, whatever they measured. The shutter tip
# uses the Why? card's own rule (aesthetics.why_soft: the handheld rule for this lens, a speed that freezes people or
# action), so the shoot's tip and a photo's card never disagree.
TIP_MIN = 3  # at least this many shots must share the problem
ON_PURPOSE = 1 / 8  # slower than this, blur is often the point (a waterfall, a pan): never a shutter tip
WIDE_OPEN = 2.8  # f-numbers this wide or wider have a thin slice of focus...
SMALL_SENSOR_FOCAL = 10  # ...on a real camera: under 10 mm is a phone or compact, sharp near to far even at f/1.8


def _too_slow(shots, kind):
    """{id(shot): why_soft's tip} for the photos whose shutter speed was too slow to hold or to freeze the subject
    (as if they came out soft). The 35 mm focal length is read once per camera and focal length, not per photo."""
    f35s, out = {}, {}
    for s in shots:
        t, focal = shutter_seconds(s.get("exposure")), s.get("focal")
        if not t or t > ON_PURPOSE:  # unknown, or slow enough to be a choice
            continue
        if focal and (s.get("camera"), focal) not in f35s:
            f35s[(s.get("camera"), focal)] = _focal35_cached(s["source"])
        why = aesthetics.why_soft(t, f35s.get((s.get("camera"), focal)), focal, bool(s.get("main_faces")), kind)
        # why_soft's causes, by its wording: shake and a subject that moved are the shutter's; missed focus isn't
        if why and (why[0].startswith("probably camera shake") or " may have moved " in why[0]):
            out[id(s)] = why[1]
    return out


def shoot_tip(shots, kind="general"):
    """{rule, text, count, keys} for the one tip that fits the most shots of a shoot (shoot()'s shots), or None."""
    photos = [s for s in shots if not s.get("video") and s.get("flag") != "pick"]
    soft = lambda s: any(p in ("blurry", "softer than the others") for p in s.get("problems") or ())
    tips = []

    slow_tip = _too_slow(photos, kind)
    slow = [s for s in photos if id(s) in slow_tip]
    rest = [s for s in photos if id(s) not in slow_tip and (shutter_seconds(s.get("exposure")) or 1) <= ON_PURPOSE]
    hit = [s for s in slow if soft(s)]
    share = len(hit) / len(slow) if slow else 0
    if len(hit) >= TIP_MIN and share >= 0.3 and (not rest or sum(map(soft, rest)) / len(rest) < share):
        ts = sorted({shutter_seconds(s["exposure"]) for s in hit})
        at = aesthetics.speed(ts[0]) if len(ts) == 1 else f"{aesthetics.speed(ts[-1])[:-1]} to {aesthetics.speed(ts[0])}"
        advice = max(set(slow_tip[id(s)] for s in hit), key=[slow_tip[id(s)] for s in hit].count)
        tips.append(("slow-shutter", hit, f"{len(hit)} shots at {at} came out soft; {advice[0].lower()}{advice[1:]}"))

    faces = [s for s in photos if s.get("main_faces")]
    wide = [s for s in faces if s.get("fnumber") and s["fnumber"] <= WIDE_OPEN and (s.get("focal") or 0) >= SMALL_SENSOR_FOCAL]
    hit = [s for s in wide if "faces out of focus" in (s.get("problems") or ()) or soft(s)]
    if len(hit) >= TIP_MIN and len(hit) / len(wide) >= 0.25:
        fs = sorted({s["fnumber"] for s in hit})
        at = f"f/{fs[0]:g}" if len(fs) == 1 else f"f/{fs[0]:g} to f/{fs[-1]:g}"
        group = sum(1 for s in hit if s["main_faces"] > 1) * 2 > len(hit)
        tips.append(("wide-aperture", hit, f"{len(hit)} shots of people at {at} had soft faces; try f/4 so "
                     + ("everyone's face stays sharp" if group else "the whole face stays sharp")))

    hit = [s for s in faces if any(p.startswith("eyes closed") for p in s.get("problems") or ())]
    if len(hit) >= TIP_MIN and len(hit) / len(faces) >= 0.15:
        tip = aesthetics._tip("eyes", "", kind)  # the Why? card's words
        tips.append(("eyes-closed", hit, f"Eyes were closed in {len(hit)} shots; {tip[0].lower()}{tip[1:]}"))

    if not tips:
        return None
    rule, hit, text = max(tips, key=lambda t: len(t[1]))  # the first rule wins a tie
    return {"rule": rule, "text": text, "count": len(hit), "keys": [s["key"] for s in hit]}


def shoot_videos(folder):
    """The shoot's indexed videos (not in Deletes), as Cull shots: one moment each, marked like photos (keyed by the
    whole path, so IMG_1234.MOV never shares marks with its Live Photo IMG_1234.HEIC)."""
    db = open_db()
    rows = db.execute("SELECT path, duration, width, height, taken, size FROM videos WHERE error IS NULL"
                      " AND path LIKE ? ESCAPE '!'", (under(folder),)).fetchall()
    marks = _marks(db, [os.path.normcase(r[0]) for r in rows])
    out = []
    for path, seconds, w, h, taken, size in rows:
        if in_deletes(path):
            continue
        key = os.path.normcase(path)
        rating, flag = marks.get(key, (0, ""))
        if not taken:  # older cameras don't record when they filmed: the file's own time is usually it
            try:
                taken = datetime.fromtimestamp(os.path.getmtime(path)).isoformat(timespec="seconds")
            except OSError:
                pass
        out.append({
            "key": key, "source": path, "files": [path], "name": Path(path).name, "folder": str(Path(path).parent),
            "taken": taken, "camera": None, "w": w, "h": h, "sharpness": None, "size": size or 0, "raw": False,
            "video": True, "seconds": seconds, "plays": Path(path).suffix.lower() in BROWSER_PLAYS,
            "frames": [t for (t,) in db.execute("SELECT t FROM video_frames WHERE path = ? ORDER BY t", (path,))],
            "group_size": 1, "suggested": False, "lead": True, "reasons": [], "score": None, "problems": [],
            "rating": rating, "flag": flag, "sharp_score": None, "face_boxes": [], "main_faces": 0, "eyes_open": 0,
            "smiling": 0, "excluded": False, "people": [], "quality": None, "report": None, "shot_type": "video",
            "stars_suggested": 0,
        })
    return out


def _with_videos(shots, folder):
    """The photos' moments with the shoot's videos slotted in where they were filmed (undated ones at the end)."""
    videos = sorted(shoot_videos(folder), key=lambda v: (_seconds(v["taken"]) is None, _seconds(v["taken"]) or 0))
    if not videos:
        return shots
    gid = max((s["group"] for s in shots), default=-1) + 1
    for v in videos:
        v["group"], gid = gid, gid + 1
    out, vi = [], 0
    for i, s in enumerate(shots):
        if i == 0 or s["group"] != shots[i - 1]["group"]:  # a moment starts: videos filmed before it go first
            t = _seconds(s["taken"])
            while vi < len(videos) and t is not None and _seconds(videos[vi]["taken"]) is not None \
                    and _seconds(videos[vi]["taken"]) < t:
                out.append(videos[vi])
                vi += 1
        out.append(s)
    return out + videos[vi:]


# ---------- leaving someone out of a shoot (they asked not to be in the photos) ----------

SAME_PERSON = 0.363  # SFace cosine: OpenCV's recommended "same person" threshold (as Photo Cull)
MAYBE_PERSON = 0.28  # shown to decide, but not ticked


def _shoot_faces(folder):
    """[(shot key, face id, unit vector)] for every recognisable face in the shoot (Deletes left out)."""
    rows = open_db().execute(
        "SELECT path, id, embedding FROM faces WHERE embedding IS NOT NULL AND path LIKE ? ESCAPE '!'", (under(folder),)
    ).fetchall()
    return [(shot_key(p), fid, np.frombuffer(e, dtype=np.float16).astype(np.float32)) for p, fid, e in rows if not in_deletes(p)]


def find_person(folder, face_id):
    """Every shot in the shoot that seems to include the person of this face: [{key, face, sim, likely}], the best
    match per shot, most alike first. "likely" ones are ticked; the rest are "maybe"."""
    row = open_db().execute("SELECT path, embedding FROM faces WHERE id = ?", (face_id,)).fetchone()
    if not row or row[1] is None:
        raise ValueError("that face is too small or unclear to recognise; try a photo where they're bigger")
    target = np.frombuffer(row[1], dtype=np.float16).astype(np.float32)
    best = {}
    for key, fid, v in _shoot_faces(folder):
        sim = float(target @ v)
        if sim >= MAYBE_PERSON and sim > best.get(key, (None, -1))[1]:
            best[key] = (fid, sim)
    best[shot_key(row[0])] = (face_id, 1.0)
    return sorted(({"key": k, "face": f, "sim": round(s, 3), "likely": s >= SAME_PERSON} for k, (f, s) in best.items()),
                  key=lambda m: -m["sim"])


def exclude_person(folder, face_id, keys):
    """Remember this person as left out of the shoot and mark these shots rejected (with an "excluded" badge)."""
    db = open_db()
    row = db.execute("SELECT embedding FROM faces WHERE id = ?", (face_id,)).fetchone()
    if not row or row[0] is None:
        raise ValueError("that face is too small or unclear to recognise")
    person = db.execute("INSERT INTO cull_people (folder, face, vec, created) VALUES (?, ?, ?, ?)",
                        (os.path.normcase(str(folder_path(folder))), face_id, row[0], time.time())).lastrowid
    db.executemany("INSERT OR REPLACE INTO cull_excluded (shot, person) VALUES (?, ?)", [(k, person) for k in keys])
    # every shot there now has been looked at (the unticked ones too): only shots indexed later are checked
    seen = {k for k, _, _ in _shoot_faces(folder)} | set(keys)
    db.executemany("INSERT OR REPLACE INTO cull_checked (shot, person) VALUES (?, ?)", [(k, person) for k in seen])
    db.commit()
    mark_shots(keys, flag="reject")
    return {"person": person, "marked": len(keys)}


def check_excluded(folder, shots):
    """Shot keys showing a person left out of this shoot. Shots indexed since they were left out that clearly
    show them are marked rejected too, once (unmarking one later sticks)."""
    db = open_db()
    people = db.execute("SELECT id, vec FROM cull_people WHERE folder = ?", (os.path.normcase(str(folder_path(folder))),)).fetchall()
    if not people:
        return set()
    keys = {s["key"] for s in shots}
    ids = {p for p, _ in people}
    checked = set(db.execute(f"SELECT shot, person FROM cull_checked WHERE person IN ({','.join('?' * len(ids))})", list(ids)))
    faces = [(k, v) for k, _, v in _shoot_faces(folder) if k in keys]
    hits, looked = set(), set()
    for person, pv in people:
        pv = np.frombuffer(pv, dtype=np.float16).astype(np.float32)
        for key, v in faces:
            if (key, person) not in checked:
                looked.add((key, person))
                if float(pv @ v) >= SAME_PERSON:
                    hits.add((key, person))
    if looked:
        db.executemany("INSERT OR REPLACE INTO cull_excluded (shot, person) VALUES (?, ?)", sorted(hits))
        db.executemany("INSERT OR REPLACE INTO cull_checked (shot, person) VALUES (?, ?)", sorted(looked))
        db.commit()
        if hits:
            mark_shots(sorted({k for k, _ in hits}), flag="reject")
    return {k for k, p in db.execute("SELECT shot, person FROM cull_excluded") if p in ids and k in keys}


def excluded_people(folder):
    rows = open_db().execute(
        "SELECT p.id, p.face, COUNT(e.shot) FROM cull_people p LEFT JOIN cull_excluded e ON e.person = p.id"
        " WHERE p.folder = ? GROUP BY p.id ORDER BY p.created", (os.path.normcase(str(folder_path(folder))),)
    ).fetchall()
    return [{"id": pid, "face": face, "photos": n} for pid, face, n in rows]


def stop_excluding(person):
    """Forget a left-out person. Their shots lose the badge, and the reject unless someone else left out is in them."""
    db = open_db()
    keys = [k for (k,) in db.execute("SELECT shot FROM cull_excluded WHERE person = ?", (person,))]
    db.execute("DELETE FROM cull_excluded WHERE person = ?", (person,))
    db.execute("DELETE FROM cull_checked WHERE person = ?", (person,))
    db.execute("DELETE FROM cull_people WHERE id = ?", (person,))
    db.commit()
    still = {k for (k,) in db.execute("SELECT DISTINCT shot FROM cull_excluded")}
    flags = dict(db.execute("SELECT shot, flag FROM marks"))
    unmark = [k for k in keys if k not in still and flags.get(k) == "reject"]
    mark_shots(unmark, flag="")
    return {"unmarked": len(unmark)}


def mark_shots(keys, rating=None, flag=None):
    """Set stars (0-5) and/or the pick/reject flag ("" clears it) on shots, by shot_key."""
    db, keys = open_db(), list(keys)
    db.executemany("INSERT OR IGNORE INTO marks (shot) VALUES (?)", [(k,) for k in keys])
    if rating is not None:
        db.executemany("UPDATE marks SET rating = ? WHERE shot = ?", [(int(rating), k) for k in keys])
    if flag is not None:
        db.executemany("UPDATE marks SET flag = ? WHERE shot = ?", [(flag, k) for k in keys])
    db.execute("DELETE FROM marks WHERE rating = 0 AND flag = ''")
    db.commit()


# ---------- CLI ----------

LOCK_PATH = DATA / "index.lock"
_lock_file = None


# ---------- the backup copy: <main location>\photoindex ----------

# The live database stays in DATA (a synced folder could damage it while it's open). After an index run a finished
# copy (if anything changed since the last one) goes beside the photos, so it's backed up with them (Google Drive syncs a closed file safely) and any AI pointed
# at the photo folder finds it, with a README saying what it is. Previews and the image model aren't copied: they
# come back by themselves.
BACKUP_FILES = ["locations.json", "shoots.json", "ignored.json", "videos.json", "webui-settings.json"]
BACKUP_README = """# photoindex: GoodGlass's index of this photo library

A copy of what GoodGlass knows about the photos and videos here, refreshed after each index run (last: {at}).
GoodGlass itself works from its own copy in {data}; this one is for backups and for any AI or script to read.

- `media-index.db`: a SQLite database, one row per photo (path, date taken, camera, lens, sharpness, colours,
  exposure, an image embedding for search) plus faces and the names given to them, and videos. Open it read-only.
  `INDEX-FORMAT.md` says what every table and column means.
- The `.json` files: GoodGlass's settings (locations, ignored folders and sets, recent shoots).

Paths in it are full paths on the computer that made it ({where}). Nothing here is needed to view the photos,
and deleting this folder loses nothing GoodGlass can't rebuild except face names and marks made since the last copy.
"""


def backup_dir():
    """<main location>\\photoindex, or None when there's no main location connected."""
    locs = locations()
    return locs[0] / BACKUP if locs and locs[0].is_dir() else None


# What the database looked like when it was last copied, and where to: a run that changes nothing needn't copy it again
BACKUP_STATE = DATA / "backup.json"


def _db_state():
    """The size and time of the database file and of what's waiting beside it (-wal): any change to the index changes them."""
    state = []
    for p in (DB_PATH, DB_PATH.with_name(DB_PATH.name + "-wal")):
        try:
            st = p.stat()
            state += [st.st_size, st.st_mtime_ns] if st.st_size else [0, 0]  # an empty -wal comes and goes by itself
        except OSError:
            state += [0, 0]
    return state


def _backed_up(dest):
    """Is the database's copy in dest still the same as the index (marks and names included)?"""
    try:
        was = json.loads(BACKUP_STATE.read_text(encoding="utf-8"))
        return was == {"folder": str(dest), "state": _db_state()} and (dest / "media-index.db").is_file()
    except (OSError, ValueError):
        return False


def _backup_settings(dest):
    """Copy the settings files that changed."""
    import filecmp
    import shutil

    for name in BACKUP_FILES:
        if (DATA / name).is_file() and not ((dest / name).is_file() and filecmp.cmp(DATA / name, dest / name, shallow=False)):
            shutil.copy2(DATA / name, dest / (name + ".tmp"))
            (dest / (name + ".tmp")).replace(dest / name)


def backup_index():
    """Copy the database (SQLite's own backup, safe while it's in use), the settings and a README into backup_dir().
    Each file is written beside its old copy and swapped in, so a reader or a sync never sees half a file.
    Returns the folder, or None if there's nowhere to put it. Raises OSError if it can't be written."""
    import shutil

    dest = backup_dir()
    if not dest or not DB_PATH.is_file():
        return None
    dest.mkdir(exist_ok=True)
    tmp = dest / "media-index.db.tmp"
    tmp.unlink(missing_ok=True)
    src, out = sqlite3.connect(DB_PATH), sqlite3.connect(tmp)
    try:
        try:  # into the database file itself, so closing it later doesn't look like a change
            src.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        except sqlite3.OperationalError:
            pass  # busy
        state = _db_state()  # before copying: a change made meanwhile then counts as not copied
        src.backup(out)
        out.execute("PRAGMA journal_mode=DELETE")  # one self-contained file: no -wal beside it
    finally:
        out.close()
        src.close()
    tmp.replace(dest / "media-index.db")
    _backup_settings(dest)
    doc = ROOT / "docs" / "INDEX-FORMAT.md"
    if doc.is_file():
        shutil.copy2(doc, dest / "INDEX-FORMAT.md")
    at = datetime.now().strftime("%Y-%m-%d %H:%M")
    (dest / "README.md").write_text(BACKUP_README.format(at=at, data=DATA, where=", ".join(map(str, locations()))),
                                    encoding="utf-8")
    BACKUP_STATE.write_text(json.dumps({"folder": str(dest), "state": state}), encoding="utf-8")
    return dest


def backup_info():
    """{"folder", "at"} of the backup copy (at: None if there isn't one yet), or None with no main location."""
    dest = backup_dir()
    if not dest:
        return None
    db = dest / "media-index.db"
    return {"folder": str(dest), "at": db.stat().st_mtime if db.is_file() else None}


def take_index_lock():
    """True if this process now holds the index lock (kept until it exits), False if another run has it."""
    global _lock_file
    f = open(LOCK_PATH, "a+")
    if not desktop.try_lock(f):
        f.close()
        return False
    _lock_file = f
    return True


def index_running():
    """Is an index run going on (from the command line or the app)?"""
    try:
        with open(LOCK_PATH, "a+") as f:
            if not desktop.try_lock(f):
                return True
            desktop.unlock(f)
        return False
    except OSError:
        return True


def contact_sheet(paths, title, labels=None):
    OUT_DIR.mkdir(exist_ok=True)
    out = OUT_DIR / "results.html"
    labels = labels or [""] * len(paths)
    cards = "".join(
        f'<figure><a href="{Path(p).as_uri()}">'
        + (f'<video src="{Path(p).as_uri()}" preload="metadata" muted></video>' if Path(p).suffix.lower() in VIDEO_EXTS
           else f'<img src="{Path(p).as_uri()}" loading="lazy">') + '</a>'
        f"<figcaption>{html.escape(str(l))} · {html.escape(Path(p).name)}</figcaption></figure>"
        for p, l in zip(paths, labels)
    )
    out.write_text(
        "<!doctype html><meta charset=utf-8><title>Photo search</title><style>"
        "body{font:14px system-ui;margin:16px;background:#111;color:#ddd}"
        "main{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:10px}"
        "figure{margin:0}img,video{width:100%;height:220px;object-fit:cover;border-radius:6px}"
        "figcaption{font-size:12px;opacity:.7;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}"
        f"</style><h2>{html.escape(title)}</h2><main>{cards}</main>",
        encoding="utf-8",
    )
    print(f"\ncontact sheet: {out}")


EXIT_DISK_FULL = 28  # an index run's exit code when there's no room left


def run_index(a):
    """The `index` command: every step, for the folders given or every location."""
    if not take_index_lock():
        sys.exit("another index run is already going; try again when it finishes")
    if not a.folders:  # every location that's connected; an unplugged drive is left as it is, never forgotten
        a.folders = [str(f) for f in locations() if f.is_dir()]
        for f in locations():
            if not f.is_dir():
                print(f"{f} isn't there (drive unplugged?): skipped")
    refused = {f: problem for f in a.folders if (problem := folder_problem(f))}
    a.folders = [f for f in a.folders if f not in refused]
    if refused and not a.folders:
        raise FolderRefused(" ".join(refused.values()))
    index(a.folders)
    add_exposure(a.folders)
    add_details(a.folders)
    add_face_sharpness(a.folders)
    add_expressions(a.folders)
    add_lens(a.folders)
    db = open_db()
    faces = db.execute("SELECT COUNT(*) FROM faces WHERE embedding IS NOT NULL").fetchone()[0]
    grouped = db.execute("SELECT value FROM meta WHERE key = 'grouped_faces'").fetchone()
    if grouped and int(grouped[0]) == faces:
        print("faces already grouped")
    else:
        cluster_faces()
    index_videos(a.folders)  # last: a first run over a big library takes a while, and photos come first
    try:
        where = backup_dir()
        if where and _backed_up(where):  # with the photos in Google Drive, it would all be uploaded again
            _backup_settings(where)
            print(f"the copy of the index in {where} is up to date")
        elif backup_index():
            print(f"copied the index to {where}")
    except (OSError, sqlite3.Error) as e:  # a full drive or Drive holding the old copy: the index itself is fine
        print(f"couldn't copy the index to the photo folder: {e}")
    if refused:  # last, so the other folders were read; as a failed run, because that's what the app shows
        raise FolderRefused(" ".join(refused.values()))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("index")
    p.add_argument("folders", nargs="*", help="default: every location in locations.json (or MEDIA_LIBRARY)")
    for name in ("search", "similar"):
        p = sub.add_parser(name)
        p.add_argument("query" if name == "search" else "path")
        p.add_argument("-k", type=int, default=24)
        p.add_argument("--folder")
        p.add_argument("--media", choices=MEDIA, default="all" if name == "search" else "photos")
    p = sub.add_parser("blurry")
    p.add_argument("-k", type=int, default=50)
    p.add_argument("--folder")
    p = sub.add_parser("duplicates")
    p.add_argument("--kind", choices=["exact", *LOOKALIKE], default="exact")
    p.add_argument("--folder")
    p = sub.add_parser("corrupt")
    p.add_argument("--folder")
    a = ap.parse_args()
    if desktop.DATA_MISSING:
        sys.exit(desktop.data_missing_message())
    if desktop.moved_to():  # this old copy's library was copied into GoodGlass: two copies mustn't share one library
        sys.exit(f"Your library has moved to {desktop.APP_NAME} ({desktop.moved_to()}). Use {desktop.APP_NAME}, "
                 "or set MEDIA_INDEX_DATA to use this copy for development.")

    if a.cmd == "index":
        global DOWNLOAD_PATIENCE
        DOWNLOAD_PATIENCE = 3600
        try:
            run_index(a)
        except Exception as e:
            import traceback

            reason = stop_reason(e)
            try:  # with the disk full, the log may have no room either: the exit code still says so
                traceback.print_exc()
                print(f"\nSTOPPED: {reason}", flush=True)
            except OSError:
                pass
            os._exit(EXIT_DISK_FULL if disk_full(e) else 1)  # not sys.exit: worker threads may still hold photos
    elif a.cmd in ("search", "similar", "blurry"):
        if a.cmd == "search":
            rows, key = search(a.query, a.k, a.folder, a.media), "score"
        elif a.cmd == "similar":
            try:
                rows, key = similar(os.path.abspath(a.path), a.k, a.folder, a.media), "score"
            except ValueError as e:
                sys.exit(str(e))
        else:
            rows, key = blurry(a.k, a.folder), "sharpness"
        for r in rows:
            print(f"{r[key]:8}  {r['path']}" + (f"  (video, best at {r['t']:.0f} s)" if r.get("media") == "video" else ""))
        contact_sheet([r["path"] for r in rows], getattr(a, "query", None) or a.cmd, [r[key] for r in rows])
    elif a.cmd == "duplicates":
        groups = exact_duplicates(a.folder) if a.kind == "exact" else near_duplicates(a.folder, a.kind)
        for g in groups:
            print("\n".join(g) + "\n")
        print(f"{len(groups)} groups, {sum(len(g) - 1 for g in groups)} redundant files")
        flat = [(p, i + 1) for i, g in enumerate(groups[:60]) for p in g]
        contact_sheet([p for p, _ in flat], f"{a.kind} duplicates", [f"group {i}" for _, i in flat])
    elif a.cmd == "corrupt":
        rows = corrupt(a.folder)
        for r in rows:
            print(f"{r['path']}\n    {r['error']}")
        print(f"{len(rows)} unreadable files")


if __name__ == "__main__":
    main()
