"""GoodGlass's app: a local web page over media-index.db: search, preview, duplicates, blurry, unreadable.

No LLM calls. Thumbnails are made on the fly and cached in thumbs/.
Originals change only when you press an action button: Recycle Bin, move to _review and back,
or copy out. Nothing is ever hard-deleted.

  .venv\\Scripts\\python webui.py          then open http://localhost:8000
  .venv\\Scripts\\pythonw webui.py --open  what the GoodGlass shortcut runs: no console, opens its own
                                         window, and stops a few minutes after that window is closed
"""
import base64
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import uvicorn
from PIL import Image
from starlette.applications import Starlette
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

import cardimport
import desktop
import mediaindex as mi

VERSION = "2.1.0"
PORT = int(os.environ.get("MEDIA_INDEX_PORT", 8000))  # another port only for trying out a second copy
REVIEW = "_review"  # each location has its own: <location>\_review\<same subfolder>
EXPORT_DIR = Path.home() / "Downloads" / "GoodGlass export"
THUMBS = mi.DATA / "thumbs"
SIZES = {"s": 400, "l": 1600}
ALLOWED_HOSTS = {f"localhost:{PORT}", f"127.0.0.1:{PORT}"}

_model_lock = threading.Lock()
_dupes = {}  # (kind, folder) -> groups; cleared after any action
_disk = {"checked": 0, "result": None, "running": False}  # last scan of the library for new or changed files
_index = {"proc": None, "was_running": False, "folder": None}  # an index run started from the browser (folder: one shoot)
INDEX_LOG = mi.DATA / "index-log.txt"
# ticks: half minutes since the page last asked for anything (the app stops when its window is gone). update_error: why
# the update this copy started didn't happen
_seen = {"ticks": 0, "updating": False, "update_error": None}


# ---------- helpers ----------

def in_review(path):
    return any(desktop.inside(path, loc / REVIEW) for loc in mi.locations())


class Meta(dict):
    """path -> (width, height, sharpness, size), plus .twins: (folder, name without extension) -> every file
    of that shot, so a RAW and its JPEG show as one photo. Only RAW + other pairs count: Goggles.jpg and
    Goggles.tif are an export and its edit master, not one shot."""
    @property
    def twins(self):
        if not hasattr(self, "_twins"):
            self._twins = {}
            for p in self:
                self._twins.setdefault(_shot(p), []).append(p)
        return self._twins


def _shot(path):
    p = Path(path)
    return (str(p.parent).lower(), p.stem.lower())


def meta():
    """Every indexed photo; fast enough to do per request (27k rows)."""
    rows = mi.open_db().execute("SELECT path, width, height, sharpness, size FROM photos").fetchall()
    return Meta((r[0], r[1:]) for r in rows)


def item(path, m, **extra):
    p = Path(path)
    w, h, sharp, size = m.get(path, (None, None, None, None))
    # the same shot's other files (RAW / JPEG): the page shows them as one photo and acts on all of them
    is_raw = p.suffix.lower() in mi.RAW_EXTS
    twins = [{"path": t, "ext": Path(t).suffix.upper()[1:], "size": m[t][3]}
             for t in (m.twins.get(_shot(path), []) if isinstance(m, Meta) else [])
             if t != path and (Path(t).suffix.lower() in mi.RAW_EXTS) != is_raw]
    return {
        "path": path, "name": p.name, "folder": str(p.parent), "w": w, "h": h,
        "sharpness": None if sharp is None else round(sharp, 1), "size": size,
        "raw": p.suffix.lower() in mi.RAW_EXTS, "in_review": in_review(path), "renamed": mi.renamed(path),
        "twins": twins, **extra,
    }


def best_index(group, m, prefer_renamed=False):
    """Highest resolution, then sharpest, then RAW over JPEG; first path wins ties. prefer_renamed (for exact copies,
    where every copy is the same bytes): a name you gave it beats a camera's name before all of that."""
    def rank(i):
        w, h, sharp, _ = m.get(group[i], (0, 0, 0, 0))
        return (prefer_renamed and mi.renamed(group[i]), (w or 0) * (h or 0), sharp or 0,
                Path(group[i]).suffix.lower() in mi.RAW_EXTS, -i)
    return max(range(len(group)), key=rank)


def known_paths(paths):
    """The paths that are indexed photos or videos, or videos inside a location (not indexed yet, but Duplicates
    finds them straight from the folders)."""
    db = mi.open_db()
    found = set()
    for p in paths:
        if db.execute("SELECT 1 FROM photos WHERE path = ? UNION SELECT 1 FROM errors WHERE path = ?"
                      " UNION SELECT 1 FROM videos WHERE path = ?", (p, p, p)).fetchone():
            found.add(p)
        elif is_video(p) and os.path.isfile(p):
            found.add(p)
    return found


def is_video(path):
    p = Path(path)
    return (p.suffix.lower() in mi.VIDEO_EXTS and p.is_absolute() and _in_photo_folders(p)  # as text first: resolve() touches the disk
            and mi.indexed_root(p.resolve()) is not None)


def _in_photo_folders(path):
    """Is this path inside a location or a culled shoot? Decided from the text alone, without touching the disk."""
    return mi.indexed_root(str(path).strip().strip('"')) is not None


def videos_meta(paths):
    """{path: (width, height, seconds, size, [frame times])} for indexed videos."""
    db, out = mi.open_db(), {}
    for p in paths:
        row = db.execute("SELECT width, height, duration, size FROM videos WHERE path = ?", (p,)).fetchone()
        if row:
            out[p] = (*row, [t for (t,) in db.execute("SELECT t FROM video_frames WHERE path = ? ORDER BY t", (p,))])
    return out


def video_item(path, vm, **extra):
    """A video for the page: length, frame size, the frames indexed (for the preview when the browser can't play it)."""
    w, h, seconds, size, frames = vm.get(path, (None, None, None, None, []))
    return item(path, {}, **{"video": True, "w": w, "h": h, "seconds": seconds, "size": size, "frames": frames,
                             "plays": Path(path).suffix.lower() in mi.BROWSER_PLAYS, "proxy": _has_proxy(path), **extra})


def _has_proxy(path):
    try:
        return proxy_path(path).exists()
    except OSError:
        return False


def _thumb_file(path, size, t=None):
    """Where a preview is cached."""
    st = Path(path).stat()
    key = hashlib.sha1(f"{path}|{st.st_mtime}|{st.st_size}|{size}{'' if t is None else f'|{t:.2f}'}".encode()).hexdigest()
    return THUMBS / key[:2] / f"{key}.jpg"


def _would_download(path):
    """Would making this photo's large preview pull it down from the cloud?"""
    try:
        return mi.cloud_only(os.stat(path)) and not _thumb_file(path, "l").exists()
    except OSError:
        return True  # gone: nothing to make it from


def make_thumb(path, size, t=None):
    """A cached JPEG of a photo, or of a video's frame at t seconds (a second in, if no t)."""
    p = Path(path)
    out = _thumb_file(path, size, t)
    if not out.exists():
        if is_video(path):
            seconds = (mi.video_info([path]).get(path) or [None])[0] if t is None else None
            img = mi.video_frame(path, t if t is not None else min(1, seconds / 2) if seconds else 0, SIZES[size])
            if img is None:
                raise ValueError("no frame")
        else:
            img, _ = mi.open_image(p, SIZES[size])
        _save(out, lambda f: img.save(f, "JPEG", quality=85))
    return out


def _save(out, write):
    """Write a cached file through a temp file of this thread's own, so two requests making the same preview at once
    don't clash; if the other one finished first, its file is kept."""
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f"{out.stem}.{os.getpid()}-{threading.get_ident()}.tmp")
    try:
        write(tmp)
        tmp.replace(out)
    except OSError:
        tmp.unlink(missing_ok=True)
        if not out.exists():
            raise


def guard(request):
    """Only answer pages served from localhost (no DNS rebinding); actions need a custom header,
    which a foreign web page can't send without a CORS preflight this server never approves."""
    if request.headers.get("host") not in ALLOWED_HOSTS:
        return JSONResponse({"error": "bad host"}, 403)
    # Another website's page (or another local server's) mustn't show photos or probe for files through this one:
    # the browser says where a request comes from. Opening a link to the app itself (an AI's ui_link) still works.
    site = request.headers.get("sec-fetch-site")
    if site in ("cross-site", "same-site") and not (request.url.path == "/" and request.headers.get("sec-fetch-mode") == "navigate"):
        return JSONResponse({"error": "not from this app's page"}, 403)
    if request.method == "POST" and request.headers.get("x-media-index") != "1":
        return JSONResponse({"error": "missing header"}, 403)
    # Such a link can also carry a folder or photo for the page to ask for. One on a stranger's server is refused before
    # anything looks for it: Windows would sign in to that server.
    for name in ("path", "folder"):
        v = request.query_params.get(name, "")
        if desktop.network_path(v) and not _in_photo_folders(v):
            return JSONResponse({"error": f"{v} isn't in one of your photo folders"}, 400)
    return None


def safe_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def endpoint(fn):
    async def wrapped(request):
        _seen["ticks"] = 0
        try:
            response = guard(request) or await fn(request)
        except desktop.PickerError as e:
            response = JSONResponse({"error": str(e)}, 500)
        return safe_headers(response)
    return wrapped


def q(request, name, default=None):
    v = request.query_params.get(name, "").strip()
    return v or default


def run_sync(fn, *args):
    from starlette.concurrency import run_in_threadpool
    return run_in_threadpool(fn, *args)


# ---------- views ----------

# The page may only load from and talk to this server: even if something ever slipped a script into it,
# that script couldn't send photos anywhere. Only webui.html's own script block runs, known by its hash (so no
# onclick="..." attributes in the page: they'd be refused). Inline style is ours (webui.html is one file).
CSP = (
    "default-src 'self'; script-src 'sha256-{script}'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "media-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


async def page(request):
    html = (mi.ROOT / "webui.html").read_text("utf-8")  # line ends become \n, as browsers hash them
    script = html.split("<script>", 1)[1].split("</script>", 1)[0]
    csp = CSP.format(script=base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode())
    return Response(html, media_type="text/html", headers={"Cache-Control": "no-store", "Content-Security-Policy": csp})


def _scan_disk():
    """Compare the locations on disk with the index: new, changed and vanished photos and videos. Takes a few
    seconds. A location that isn't connected is left out: its files aren't "gone", just not here now."""
    try:
        db = mi.open_db()
        here = mi.real_folders([loc for loc in mi.locations() if loc.is_dir()])
        known = {p: (t, s) for p, t, s in db.execute("SELECT path, mtime, size FROM photos")}
        known.update({p: (t, s) for p, t, s in db.execute("SELECT path, mtime, size FROM errors")})
        new = changed = 0
        seen, skipped = set(), []  # skipped: what couldn't be read just now, which isn't gone
        for path in mi.find_photos(here, skipped):
            key = str(path)
            seen.add(key)
            try:
                st = path.stat()
            except OSError:  # gone this moment, or there but not readable
                continue
            if mi.cloud_only(st):
                continue  # never read, so never "new"
            if key not in known:
                new += 1
            elif known[key] != (st.st_mtime, st.st_size):
                changed += 1
        vknown = {p: (t, s) for p, t, s in db.execute("SELECT path, mtime, size FROM videos")}
        vnew = vchanged = 0
        vseen = set()
        for loc in here:
            for p, st in mi._walk_videos(loc, skipped):
                vseen.add(p)
                if mi.cloud_only(st):
                    continue
                if p not in vknown:
                    vnew += 1
                elif vknown[p] != (st.st_mtime, st.st_size):
                    vchanged += 1
        if not _videos_work():  # they can't be read yet, so Update index would never clear them
            vnew = vchanged = 0
        connected = lambda p: any(desktop.inside(p, loc) for loc in here) and not any(desktop.inside(p, s) for s in skipped)
        _disk["result"] = {"new": new, "changed": changed, "gone": sum(1 for p in known if p not in seen and connected(p)),
                           "videos_new": vnew, "videos_changed": vchanged,
                           "videos_gone": sum(1 for p in vknown if p not in vseen and connected(p))}
    finally:
        _disk["checked"] = time.time()
        _disk["running"] = False


def _chatter(line):
    """Start-up messages from libraries (MediaPipe's C++ logging, model loading), not the indexer's own words."""
    return "Loading weights" in line or line.startswith(("WARNING: Logging", "INFO: ", "Downloading the image model",
                                                         "model ", "Loading the image model", "The image model is ready")) or re.match(r"[WIE]\d{4} ", line)


def _progress():
    """What the indexer is doing, or the last progress line it wrote, e.g. '1200/3000  14.1 photos/s'."""
    said = _index_steps().get("text")
    if said:
        return said
    try:
        with open(INDEX_LOG, "rb") as f:
            f.seek(max(0, INDEX_LOG.stat().st_size - 4000))
            tail = f.read().decode("utf-8", "replace")
    except OSError:
        return ""
    lines = [l.strip() for l in tail.replace("\r", "\n").split("\n") if l.strip() and not _chatter(l.strip())]
    return lines[-1] if lines else ""


# The indexer's steps, from the line each one starts with, in the words the Cull view shows
_PHASES = [("photos to process", "Reading photos"), ("need exposure measured", "Measuring exposure"),
           ("need EXIF, colours and faces", "Finding faces"), ("need face sharpness", "Checking focus"),
           ("need eyes and smiles", "Reading eyes and smiles"), ("need their lens read", "Reading lens names"),
           ("videos to index", "Reading videos")]


def _index_steps():
    """{phase, done, total} of the index run going now, read from its log: which step, and how far through it. With
    "text" when there's more to say: the one-off download, or why nothing seems to be happening."""
    try:
        quiet = time.time() - INDEX_LOG.stat().st_mtime  # seconds since it last wrote anything
        text = INDEX_LOG.read_text(encoding="utf-8", errors="replace").replace("\r", "\n")
    except OSError:
        return {"phase": "Starting", "done": 0, "total": 0}
    phase, done, total = "Starting", 0, 0
    download = loading = where = None
    for line in text.split("\n"):
        if line.startswith("Using the "):  # where the image model runs: the graphics card or the processor, and why
            where = line.strip()
        elif line.startswith("Downloading the image model"):
            download = (0, 0, 0)
        elif line.startswith("Loading the image model"):
            download, loading = None, True
        elif line.startswith("The image model is ready"):
            loading = None
        elif download and (m := re.match(r"  model (\d+) of (\d+) at (\d+)", line)):
            download = tuple(map(int, m.groups()))
        hit = next((label for key, label in _PHASES if key in line), None)
        if hit:
            phase, done = hit, 0
            m = re.match(r"\s*(\d+)", line)
            total = int(m[1]) if m else 0
        m = re.match(r"\s*(\d+)/(\d+)\s", line)
        if m:
            done, total = int(m[1]), int(m[2])
    if download:
        got, size, rate = download
        return {"phase": "Downloading the image model", "done": got, "total": size, "text": _download_words(got, size, rate, quiet)}
    out = {"phase": phase, "done": done, "total": total}
    if where:
        out["where"] = where
    if loading:
        out["text"] = "Getting the image model ready: this can take a minute or two" + (
            f" ({_ago(quiet)} so far)" if quiet > 60 else "")
    elif quiet > 60:
        out["text"] = (f"{phase}{f' {done} / {total}' if total else ''}: still going, but no news for {_ago(quiet)}. Large photos, "
                       "a slow drive or a busy computer can cause this")
    return out


def _ago(seconds):
    """A stretch of time in words: "40 seconds", "12 min", "2 h 10 min"."""
    if seconds < 10:
        return "10 seconds"
    if seconds < 90:
        return f"{seconds:.0f} seconds"
    minutes = round(seconds / 60)
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60} min"


def _download_words(got, size, rate, quiet):
    """How the image model's download is going, and why it's slow or stuck."""
    if not size:
        return "Downloading the image model (one-off): connecting" + (
            f". No answer for {_ago(quiet)}: the internet connection may be down or very slow" if quiet > 30 else "…")
    said = f"Downloading the image model (one-off): {desktop.gb(got)} of {desktop.gb(size)}, {100 * got // size}%"
    if got >= size:
        return said + ". Finishing off…"
    if quiet > 30:
        return said + (f". Waiting for the internet: nothing has arrived for {_ago(quiet)}. The connection may be down or very "
                       "slow. It carries on by itself when the internet is back; if it gives up, it says so here")
    if rate:
        said += f". {f'About {_ago((size - got) / rate)}' if size - got > 60 * rate else 'Less than a minute'} left at {rate * 8 / 1e6:.1f} Mbps, the speed of your internet just now"
    return said + ". Your photos are read after that. If GoodGlass is closed, the download carries on from here next time"


def _summary():
    """What the last run did, from its log: the result lines, without progress counters."""
    try:
        text = INDEX_LOG.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    lines = [l.strip() for l in text.replace(chr(13), chr(10)).split(chr(10))]
    return " · ".join(l for l in lines if l and "photos/s" not in l and "videos/s" not in l and not _chatter(l)
                      and "[" not in l[:1])


async def start_index(request):
    """Run the indexer in the background, at low priority, with no window: on every location, or on one folder
    (the Cull view's "Index them now", a location just added)."""
    if mi.index_running():
        return JSONResponse({"error": "an index run is already going"}, 409)
    body = await request.json() if int(request.headers.get("content-length") or 0) else {}
    try:
        folder = body.get("folder")
        whole = next((loc for loc in mi.locations() if folder and os.path.normcase(str(loc)) == os.path.normcase(folder)), None)
        if whole and not whole.is_dir():
            raise ValueError(f"{whole} isn't connected")
        # none: every connected location
        target = [] if not folder else [str(whole)] if whole else [str(_shoot_folder(folder))]
    except ValueError as e:
        return JSONResponse({"error": str(e)}, 400)
    _run_index(target)
    return JSONResponse({"started": True})


def _index_failed():
    """Why the last index run this app started stopped early, in plain words, or None (it's going, or it finished)."""
    proc = _index["proc"]
    code = proc.poll() if proc is not None else None
    if not code:
        return None
    try:
        lines = [l.strip() for l in INDEX_LOG.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
    except OSError:
        lines = []
    said = next((l[len("STOPPED: "):] for l in reversed(lines) if l.startswith("STOPPED: ")), None)
    if said:
        return said
    if code == mi.EXIT_DISK_FULL:  # no room even for the log
        return mi.stop_reason(mi.DiskFull(f"{desktop.disk_name(mi.DATA, True)} is full. Photos read so far are kept. "
                                          "Free up some space, then try again."))
    if code == 1 and lines:  # it said why itself, e.g. another run is going
        return lines[-1]
    return f"Reading photos stopped unexpectedly (code {code}). Photos read so far are kept. Try again."


def _index_problem(path):
    """Why photos in this folder aren't being read: no room for the image model, or the last run stopped. None if neither."""
    space = mi.model_space_problem()
    if space:
        return space
    ran = _index["folder"]  # None: every location
    return _index_failed() if not ran or desktop.same_path(ran, path) else None


def _model_note():
    """For Cull's start screen, only while the image model is missing: the one-off download, and whether it fits."""
    if not mi.model_missing():
        return None
    size, got = desktop.gb(mi.MODEL_BYTES), mi.model_downloaded()
    left = _ago(max(mi.MODEL_BYTES - got, 0) * 8 / 10e6)
    if got >= 1e6:
        return mi.model_space_problem() or (
            f"{desktop.gb(got)} of the one-off {size} download is here. It carries on from there when you open a shoot; the rest "
            f"takes about {left} at 10 Mbps.")
    return mi.model_space_problem() or (
        f"The first shoot needs a one-off {size} download before its photos can be read. At 10 Mbps that takes about "
        f"{left}; slower internet takes longer. You'll see how far it's got. Keep GoodGlass open and the computer awake while "
        "it downloads; if it's interrupted, it carries on from there next time.")


def _run_index(target):
    """Start `mediaindex.py index` on these folders (none: every location), in the background. Raises mi.DiskFull when
    the image model still has to be downloaded and there isn't room for it."""
    mi.clear_partial_downloads()  # an older version's leftovers may be what's taking the room
    problem = mi.model_space_problem()
    if problem:
        raise mi.DiskFull(problem)
    with open(INDEX_LOG, "w", encoding="utf-8") as log:
        _index["folder"] = target[0] if len(target) == 1 else None
        _index["proc"] = subprocess.Popen(
            [sys.executable, "-u", str(mi.ROOT / "mediaindex.py"), "index", *target],
            cwd=mi.ROOT, stdout=log, stderr=subprocess.STDOUT, **desktop.popen_kwargs(low=True),
        )
    _index["was_running"] = True


def _stop_index(proc, wait=15):
    """Stop an index run this app started. Each batch is saved in one transaction, so stopping between or during
    them loses nothing that was saved; the next run carries on. So does a download of the image model."""
    proc.terminate()
    try:
        proc.wait(wait)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(5)


def _new_videos(path):
    """Videos in the folder the index hasn't got (or has an older version of). None without ffmpeg: a run can't read them."""
    if not _videos_work():
        return 0
    db = mi.open_db()
    known = {p: (t, s) for p, t, s in db.execute("SELECT path, mtime, size FROM videos WHERE path LIKE ? ESCAPE '!'",
                                                 (mi.under(path),))}
    return sum(known.get(p) != (st.st_mtime, st.st_size) for p, st in mi._walk_videos(path) if not mi.cloud_only(st))


def _videos_work():
    return bool(desktop.tool("ffmpeg") and desktop.tool("ffprobe"))


CULL_MAX_FILES = 2 * mi.SHOOT_MAX  # photo files (RAW + JPEG pairs count twice): more is a whole drive, not a shoot


def cull_folder(folder):
    """Open any folder for culling: one outside the locations is remembered as a shoot and just that
    folder is indexed, in the background (the page shows the progress and fills in as photos are done). A shoot
    outside the library is re-checked for new photos each time it's opened. Returns {folder, indexing}."""
    path = mi.folder_path(folder) if folder else None
    if not path or not path.is_absolute() or not path.is_dir():
        raise ValueError(f"{folder} isn't a folder")
    if in_review(path):
        raise ValueError("a _review folder can't be culled")
    in_library = any(desktop.inside(path, loc) for loc in mi.locations())  # a location itself too (an SD card added as one)
    if not in_library:
        n = 0
        for _ in mi.find_photos([path]):
            n += 1
            if n > CULL_MAX_FILES:
                raise ValueError(f"more than {CULL_MAX_FILES:,} photos in {path}: that's more than one shoot. Pick the "
                                 "folder of one job.")
        path = mi.add_shoot(path)
    else:
        path = _shoot_folder(str(path))
    todo = not in_library and not _index_is(path) and (_unindexed(str(path))[0] or _new_videos(path))
    busy = todo and mi.index_running()
    started = False
    if todo and not busy:
        try:
            _run_index([str(path)])
            started = True
        except mi.DiskFull:  # photos read before can still be culled (the page says why the rest aren't read)
            if not mi.open_db().execute("SELECT 1 FROM photos WHERE path LIKE ? ESCAPE '!' LIMIT 1", (mi.under(path),)).fetchone():
                raise
    return {"folder": str(path), "indexing": started or _index_is(path), "waiting": bool(busy)}


def _index_is(path):
    """Is an index run this app started going now on this folder? (The lock comes a second later than the process.)"""
    proc = _index.get("proc")
    return bool(proc and proc.poll() is None and _index.get("folder")
                and os.path.normcase(_index["folder"]) == os.path.normcase(str(path)))


async def cull(request):
    body = await request.json()
    try:
        return JSONResponse(await run_sync(cull_folder, body.get("folder")))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, 400)


async def status(request):
    """Is the index up to date? Disk is rescanned in the background at most every 2 minutes."""
    running = mi.index_running()
    if _index["was_running"] and not running:  # a run just finished: views and the disk check are stale
        _index["was_running"] = False
        _dupes.clear()
        _disk["checked"] = 0
    _index["was_running"] = _index["was_running"] or running
    if library_on() and not _disk["running"] and time.time() - _disk["checked"] > 120:
        _disk["running"] = True
        threading.Thread(target=_scan_disk, daemon=True).start()
    db = mi.open_db()
    photos, pending = db.execute(
        "SELECT COUNT(*), SUM(details_v IS NULL OR face_sharpness IS NULL OR expressions_v IS NULL) FROM photos"
    ).fetchone()
    recognisable = db.execute("SELECT COUNT(*) FROM faces WHERE embedding IS NOT NULL").fetchone()[0]
    grouped = db.execute("SELECT value FROM meta WHERE key = 'grouped_faces'").fetchone()
    locs = mi.locations()
    return JSONResponse({
        "photos": photos,
        "videos": db.execute("SELECT COUNT(*) FROM videos WHERE error IS NULL").fetchone()[0],
        "videos_unreadable": db.execute("SELECT COUNT(*) FROM videos WHERE error IS NOT NULL").fetchone()[0],
        "offline": [str(loc) for loc in locs if not loc.is_dir()],
        "unreadable": db.execute("SELECT COUNT(*) FROM errors").fetchone()[0],
        "details_pending": pending,
        "faces_ungrouped": max(0, recognisable - int(grouped[0])) if grouped else recognisable,
        "disk": _disk["result"],
        "indexing": running,
        "progress": _progress() if running else "",
        "last_run": _summary() if not running else "",
        "failed": None if running else _index_failed(),
        "model_note": _model_note(),
        "disk_checking": _disk["running"],
        # the command for a git checkout's console; an installed copy has none (its Update index button does it)
        "command": "" if desktop.INSTALLED else
                   '.venv\\Scripts\\python mediaindex.py index' + (f' "{locs[0]}"' if len(locs) == 1 else ""),
    })


def _git(*args, timeout=60):
    # git prints UTF-8 (file contents, commit subjects); Windows' default code page can't decode it
    r = subprocess.run(["git", *args], cwd=mi.ROOT, capture_output=True, encoding="utf-8", errors="replace",
                       timeout=timeout, **desktop.popen_kwargs())
    if r.returncode or r.stdout is None:  # a failed call is "no answer" (RuntimeError), never a crash
        said = (r.stderr or r.stdout or "").strip()
        raise RuntimeError(said.splitlines()[-1] if said else f"git {args[0]} failed")
    return r.stdout.strip()


def _running_commit():
    try:
        return _git("rev-parse", "--short", "HEAD")
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        return None


RUNNING = None  # the commit this copy started from (set at start-up); the files on disk can be newer than that


# An installed copy updates from GitHub releases (desktop.RELEASES_REPO): each has the Windows installer and the Mac
# update script.
RELEASES = desktop.RELEASES_REPO
UPDATE_ASSET = "GoodGlassSetup.exe" if desktop.IS_WIN else "install.sh"


def _pretend_releases():
    """Is MEDIA_INDEX_RELEASES a pretend GitHub on this computer (tests/update_check.py)?"""
    return bool(re.fullmatch(r"http://127\.0\.0\.1:\d+(/[\w./-]*)?", RELEASES))


def _releases_url():
    if _pretend_releases():
        return f"{RELEASES.rstrip('/')}/releases/latest"
    return f"https://api.github.com/repos/{RELEASES}/releases/latest"


def _https(url, accept="application/vnd.github+json"):
    """Open a web address: https only, except for the pretend releases on this computer."""
    if not url.startswith("https://") and not (_pretend_releases() and url.startswith(RELEASES.rstrip("/") + "/")):
        raise RuntimeError("the release isn't at a safe (https) address")
    import urllib.request

    try:
        import truststore  # the computer's own trusted certificates (uv's Python may lack some)

        truststore.inject_into_ssl()
    except ImportError:
        pass
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "GoodGlass-updater"})
    return urllib.request.urlopen(req, timeout=60)


def _version_tuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


def _latest_release():
    """(version, its installer as GitHub lists it: {"browser_download_url", "size", "digest"...} or None, [notes])."""
    with _https(_releases_url()) as r:
        rel = json.load(r)
    latest = rel.get("tag_name", "").lstrip("v") or VERSION
    asset = next((a for a in rel.get("assets", []) if a.get("name") == UPDATE_ASSET), None)
    notes = [ln.strip("-* ").strip() for ln in (rel.get("body") or "").splitlines() if ln.strip()]
    return latest, asset, notes


CHECK_EVERY = 24 * 3600  # how often the page's own quiet check may ask GitHub. Clicking the version always asks


def _checked_lately():
    return 0 <= time.time() - ((settings().get("update_check") or {}).get("at") or 0) < CHECK_EVERY


def _check_release(quiet=False):
    """Is there a newer release? quiet: answers from the last check if that was in the last day."""
    kept = settings().get("update_check") or {}
    if not (quiet and _checked_lately()):
        import urllib.error

        try:
            latest, asset, notes = _latest_release()
        except Exception as e:
            if not isinstance(e, OSError) or isinstance(e, urllib.error.HTTPError):  # it answered, just not usefully
                save_settings(update_check={**kept, "at": time.time()})
            raise
        kept = {"latest": latest if asset else VERSION, "changes": notes or [f"version {latest}"], "at": time.time()}
        save_settings(update_check=kept)
    latest = kept.get("latest") or VERSION
    newer = _version_tuple(latest) > _version_tuple(VERSION)
    return {"version": VERSION, "commit": VERSION, "stale": False, "on_disk": VERSION, "latest": latest,
            "changes": (kept.get("changes") or [f"version {latest}"]) if newer else [], "local_edits": False}


def _download_asset(asset, target):
    """Fetch a release file and check it's whole: the size and SHA-256 GitHub lists for it, when it does. Raises
    RuntimeError if it isn't."""
    sha, got = hashlib.sha256(), 0
    with _https(asset["browser_download_url"], accept="application/octet-stream") as r, open(target, "wb") as f:
        while piece := r.read(1 << 20):  # a dropped connection just ends early, without an error
            f.write(piece)
            sha.update(piece)
            got += len(piece)
        size = asset.get("size") or int(r.headers.get("Content-Length") or 0)
    digest = asset.get("digest") or ""
    if size and got != size:
        raise RuntimeError("the download was cut short. Try again")
    if not got or (digest.startswith("sha256:") and sha.hexdigest() != digest[7:].lower()):
        raise RuntimeError("the download is damaged, so it wasn't used. Try again")


def _run_installer(target):
    """Start the downloaded installer on its own, so it carries on when this copy stops. Returns its process."""
    env = {**os.environ, "MEDIA_INDEX_UPDATING": "1"}
    if desktop.IS_WIN:
        # Inno Setup: no questions, then the installer starts the app again (installer/windows)
        return subprocess.Popen([str(target), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/UPDATING"], env=env, cwd=str(Path(target).parent),
                                creationflags=0x00000008 | 0x00000200)  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    log = open(Path.home() / "Library" / "Logs" / f"{desktop.APP_NAME} update.log", "w")
    return subprocess.Popen(["/bin/bash", str(target)], env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)


def _setup_failed_file():
    return desktop.install_home() / "setup-failed.txt"  # the installers leave the reason here when they put the last version back


def _update_problem():
    """Why the last update (or setup) didn't finish, until the page has shown it; or None."""
    if not desktop.INSTALLED or _seen["updating"]:
        return None
    if _seen["update_error"]:
        return _seen["update_error"]
    try:
        return _setup_failed_file().read_bytes().decode("utf-8-sig", "replace").strip()[:500] or None
    except OSError:
        return None


def _watch_installer(proc, grace=5):
    """A working installer stops this copy. One that ends while this copy is still here didn't update it: allow another
    try, and keep the reason for the page."""
    code = proc.wait()
    time.sleep(grace)  # it may have asked this copy to quit just now
    _seen["updating"] = False
    _seen["update_error"] = _update_problem() or (f"the installer stopped early (code {code})" if code else
                                                  "the installer finished without restarting GoodGlass. Quit GoodGlass and open it again")


def _update_from_release():
    """Download the latest release's installer and run it on its own. It stops this copy (/api/quit), installs,
    and starts the new one, which the page waits for."""
    latest, asset, notes = _latest_release()
    if not asset or _version_tuple(latest) <= _version_tuple(VERSION):
        raise RuntimeError("this is already the latest version")
    import tempfile

    work = Path(tempfile.mkdtemp(prefix="goodglass-update-"))
    try:
        _download_asset(asset, work / UPDATE_ASSET)
        _seen["update_error"] = None
        _setup_failed_file().unlink(missing_ok=True)  # an earlier attempt's
        proc = _run_installer(work / UPDATE_ASSET)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    threading.Thread(target=_watch_installer, args=(proc,), daemon=True).start()
    return notes or [f"version {latest}"]


def _check_update(quiet=False):
    """Ask GitHub what's new: an installed copy looks at the latest release; a git checkout at main. quiet: the page's
    own check, which asks GitHub once a day at most."""
    if desktop.INSTALLED:
        return _check_release(quiet)
    if not (quiet and _checked_lately()):
        _git("fetch", "--quiet", "origin", "main")
        save_settings(update_check={"at": time.time()})
    remote = re.search(r'^VERSION = "([^"]+)"', _git("show", "origin/main:webui.py"), re.M)
    on_disk = _git("rev-parse", "--short", "HEAD")
    here = re.search(r'^VERSION = "([^"]+)"', (mi.ROOT / "webui.py").read_text("utf-8"), re.M)
    return {
        "version": VERSION, "commit": RUNNING or on_disk,
        # downloaded already (by "git pull" or another copy) but this copy is still running the old code
        "stale": bool(RUNNING and on_disk != RUNNING), "on_disk": here.group(1) if here else VERSION,
        "latest": remote.group(1) if remote else VERSION,
        "changes": _git("log", "--format=%s", "HEAD..origin/main").splitlines(),
        "local_edits": bool(_git("status", "--porcelain", "--untracked-files=no")),
    }


async def version(request):
    if desktop.INSTALLED:
        return JSONResponse({"version": VERSION, "commit": VERSION, "update_error": _update_problem()})
    return JSONResponse({"version": VERSION, "commit": RUNNING or await run_sync(_git, "rev-parse", "--short", "HEAD")})


async def update_seen(request):
    """The page has shown why the last update didn't finish: don't say it again."""
    _seen["update_error"] = None
    if desktop.INSTALLED:
        _setup_failed_file().unlink(missing_ok=True)
    return JSONResponse({"ok": True})


async def migrate(request):
    """"Use an existing Photo Browser library". GET: how the last one went. POST {from}: what would be copied (and
    what stops it); POST {from, go: true}: this app quits, migrate.py copies and checks the library, then starts the
    app again (the page waits for it, like an update). The old library is copied, never moved or changed."""
    import migrate as mg

    result = mi.DATA / "migrate-result.json"
    if request.method == "GET":
        try:
            return JSONResponse(json.loads(result.read_text("utf-8")))
        except (OSError, ValueError):
            return JSONResponse({})
    body = await request.json()
    source = str(body.get("from") or "").strip()
    if not source:
        picked = await run_sync(desktop.choose_folder, None, "Choose the old Photo Browser folder")
        if not picked:
            return JSONResponse({"cancelled": True})
        source = picked
    problems, plan = await run_sync(mg.check, source, mi.DATA, PORT, True)
    if not body.get("go") or problems:
        return JSONResponse({"from": source, "problems": problems, "plan": plan}, 409 if body.get("go") else 200)
    if mi.index_running():
        return JSONResponse({"error": "an index run is going; try when it's finished"}, 409)
    result.unlink(missing_ok=True)
    subprocess.Popen([desktop.python_exe(), str(mi.ROOT / "migrate.py"), "--from", source, "--to", str(mi.DATA), "--then-open"],
                     cwd=mi.ROOT, **desktop.popen_kwargs())
    threading.Timer(0.5, os._exit, [0]).start()  # let go of the database; migrate.py starts the app again
    return JSONResponse({"started": True, "from": source, "plan": plan})


_data_size = {"at": None, "bytes": 0}


def _size_of_data():
    """The data folder's size, for Settings. Counted once an hour at most: a big library has tens of thousands of previews."""
    import movedata as md

    if _data_size["at"] is None or time.monotonic() - _data_size["at"] > 3600:
        _data_size.update(bytes=md.size(mi.DATA), at=time.monotonic())
    return _data_size["bytes"]


def _has_the_library(mover, seconds=60):
    """Wait until the move holds the library's lock, so no other copy can open it once this one has gone."""
    end = time.monotonic() + seconds
    while time.monotonic() < end and mover.poll() is None:
        if desktop.data_moving(mi.DATA):
            return True
        time.sleep(0.2)
    return False


async def move_data(request):
    """Settings > Move data. GET: where the data is, its size, and how the last move went. POST {to} (or {pick: true}
    for the folder picker): what stops a move there; POST {to, go: true}: this app quits (and stops the MCP service so
    nothing has the library open), movedata.py copies, checks and switches, then starts the app again (the page waits
    for it, like an update). POST {remove_old: path}: delete the folder the last move left behind (asked first)."""
    import movedata as md

    if request.method == "GET":
        why = md.movable()
        return JSONResponse({"data": str(mi.DATA), "size": await run_sync(_size_of_data) if not why else 0,
                             "movable": not why, "why": why, "last": md.last_result()})
    body = await request.json()
    if body.get("remove_old"):
        try:
            failed = await run_sync(md.remove_old, body["remove_old"])
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 409)
        if failed:
            return JSONResponse({"error": f"{len(failed)} files couldn't be deleted (in use? an AI app may still have "
                                          f"the old library open: restart it and try again), e.g. {failed[0]}"}, 409)
        kept = Path(body["remove_old"]).exists()  # it has files that aren't GoodGlass's: those are left alone
        return JSONResponse({"removed": True, "kept": kept})
    to = str(body.get("to") or "").strip()
    if not to:
        picked = await run_sync(desktop.choose_folder, None, "Choose where GoodGlass should keep its data")
        if not picked:
            return JSONResponse({"cancelled": True})
        to = str(md.target_for(picked))
    problems, need = await run_sync(md.check, mi.DATA, to)
    if not body.get("go") or problems:
        if body.get("go"):
            return JSONResponse({"error": "can't move there: " + "; ".join(problems), "problems": problems}, 409)
        return JSONResponse({"to": to, "problems": problems, "size": need})
    proc = _index["proc"]
    if mi.index_running() and not (proc is not None and proc.poll() is None):
        return JSONResponse({"error": "photos are being indexed from the command line; move when that's finished"}, 409)
    if proc is not None and proc.poll() is None:
        await run_sync(_stop_index, proc)  # safe to stop any time: it carries on next time
    try:
        await run_sync(_kill_mcp)  # it reads the library; the app starts it again afterwards if it's switched on
    except ValueError as e:
        return JSONResponse({"error": f"{e}. Move the data after restarting the computer."}, 409)
    mover = subprocess.Popen([desktop.python_exe(), str(mi.ROOT / "movedata.py"), "--to", to, "--from-app", "--port", str(PORT)],
                             cwd=mi.ROOT, start_new_session=True, **desktop.popen_kwargs())
    if not await run_sync(_has_the_library, mover):
        mover.kill()
        if app_settings()["mcp"]:
            threading.Thread(target=_start_mcp_if_free, daemon=True).start()
        return JSONResponse({"error": "the move didn't start. Your data is where it was; try again"}, 500)
    threading.Timer(0.5, os._exit, [0]).start()  # let go of the database; movedata.py starts the app again
    return JSONResponse({"started": True, "to": to, "size": need})


async def ping(request):
    """For the installers and launchers: is it this app answering on the port, and with which library (a fingerprint)?"""
    return JSONResponse({"app": "media-index", "version": VERSION, "library": desktop.data_id()})


async def quit_app(request):
    """Stop the app (the installer asks before replacing it). An index run this app started (reading a shoot, or
    Update index) is stopped too: it's safe to stop any time and carries on next time. A run started from the
    command line is left alone, so Quit says no while it's going."""
    proc = _index["proc"]
    ours = proc is not None and proc.poll() is None
    if mi.index_running() and not ours and not os.environ.get("MEDIA_INDEX_FORCE_QUIT"):
        return JSONResponse({"error": "an index run started outside the app is going; quit when it's finished"}, 409)
    if ours:
        await run_sync(_stop_index, proc)
    threading.Timer(0.5, os._exit, [0]).start()
    return JSONResponse({"quitting": True})


async def restart(request):
    """Restart into the version already on disk."""
    if mi.index_running():
        return JSONResponse({"error": "an index run is going; restart when it's finished"}, 409)
    threading.Timer(1.0, _restart).start()
    return JSONResponse({"restarting": True})


async def check_update(request):
    try:
        return JSONResponse(await run_sync(_check_update, bool(q(request, "quiet"))))
    except Exception as e:  # no connection, GitHub busy, or a sign-in page's answer instead of GitHub's
        return JSONResponse({"error": f"Couldn't reach GitHub: {e}"}, 502)


def _update():
    if mi.index_running():
        raise RuntimeError("an index run is going; update when it's finished")
    if desktop.INSTALLED:
        return _update_from_release()
    if _git("status", "--porcelain", "--untracked-files=no"):
        raise RuntimeError("this copy has changes of its own that aren't on GitHub: commit or undo them, then try again")
    before = _git("rev-parse", "HEAD")
    _git("pull", "--ff-only", "--quiet", "origin", "main", timeout=120)
    if _git("diff", "--name-only", before, "HEAD", "--", "uv.lock"):
        raise RuntimeError("the new version is downloaded, and it needs different libraries: run uv sync (see the README), then restart it")
    return _git("log", "--format=%s", f"{before}..HEAD").splitlines()


def _restart():
    """Start a fresh copy of the app (it waits for this one to let go of the port), then stop this one."""
    _seen["updating"] = False  # if it can't start, this copy stays and can try again
    desktop.restart(mi.ROOT / "webui.py", "--restarted")


async def update(request):
    if _seen["updating"]:
        return JSONResponse({"error": "already updating"}, 409)
    _seen["updating"] = True
    try:
        changes = await run_sync(_update)
    except Exception as e:  # whatever it was, another try must be possible
        _seen["updating"] = False
        return JSONResponse({"error": f"Not updated: {e}"}, 409)
    if not desktop.INSTALLED:  # an installed copy: the installer stops this one and starts the new one
        threading.Timer(1.0, _restart).start()  # after this answer has gone back to the page
    return JSONResponse({"updated": True, "changes": changes})


async def favicon(request):
    return FileResponse(mi.ROOT / "webui.ico", headers={"Cache-Control": "max-age=86400"})


FONTS = {"Manrope.ttf": "font/ttf"}  # the page's typeface (SIL Open Font License, licenses/Manrope-OFL.txt)


async def font(request):
    name = request.path_params["name"]
    if name not in FONTS or not (mi.ROOT / "fonts" / name).is_file():
        return Response(status_code=404)
    return FileResponse(mi.ROOT / "fonts" / name, media_type=FONTS[name], headers={"Cache-Control": "max-age=604800"})


async def config(request):
    db = mi.open_db()
    photos = db.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
    locs = mi.locations()
    # Drive mirrors among the locations: the Recycle Bin warning is only for files inside one of these
    drives = sorted({str(d) for d in map(mi.drive_root_of, locs) if d})
    return JSONResponse({
        "library": str(locs[0]) if locs else "", "locations": [str(l) for l in locs], "drive_roots": drives,
        "review_dir": str(locs[0] / REVIEW) if locs else "",
        # the words for this computer's file manager and bin, for the page's buttons and messages
        "os": {"mac": desktop.IS_MAC, "bin": desktop.bin_name(), "files": "Finder" if desktop.IS_MAC else "Explorer"},
        "export_dir": str(EXPORT_DIR), "photos": photos, "likely_blurry": mi.LIKELY_BLURRY,
        "videos": db.execute("SELECT COUNT(*) FROM videos WHERE error IS NULL").fetchone()[0],
    })


_fetching = {"thread": None, "error": None}
_fetching_lock = threading.Lock()


def _need_model():
    """Searching needs the image model. While it isn't here, start its download in the background (once) and say so,
    rather than leave the search waiting an hour with no word."""
    if not mi.model_missing():
        return
    problem = mi.model_space_problem()
    if problem:
        raise mi.DiskFull(problem)

    def work():
        try:
            mi.download_model()
        except Exception as e:
            _fetching["error"] = str(e)

    with _fetching_lock:
        failed, _fetching["error"] = _fetching["error"], None
        if not failed and not (_fetching["thread"] and _fetching["thread"].is_alive()) and not mi.index_running():
            _fetching["thread"] = threading.Thread(target=work, daemon=True)
            _fetching["thread"].start()
    raise mi.DownloadFailed(failed or (
        f"Search needs the image model, a one-off {desktop.gb(mi.MODEL_BYTES)} download. It's downloading now "
        f"({desktop.gb(mi.model_downloaded())} is here): try again when it's finished."))


def _search(text, k, folder, person=None, media="all", **filters):
    _need_model()
    with _model_lock:  # load the model once even if two searches race
        mi.model()
    return mi.search(text, k, folder, media, person=person, **filters)


def setting_filters(request):
    """The lens and shooting-settings filters in a request (see mi.SETTING_FILTERS); ValueError if one isn't a number."""
    out = {name: float(q(request, name)) for name in mi.SETTING_FILTERS if q(request, name) not in (None, "")}
    if q(request, "lens"):
        out["lens"] = q(request, "lens")
    return out


def shot_settings(paths):
    """path -> {camera, lens, iso, focal, fnumber, exposure, taken} for these photos, for sorting and the cards."""
    keys = ("camera", "lens", "iso", "focal", "fnumber", "exposure", "taken")
    db, out, paths = mi.open_db(), {}, list(paths)
    for i in range(0, len(paths), 500):
        part = paths[i:i + 500]
        for row in db.execute(f"SELECT path, {', '.join(keys)} FROM photos WHERE path IN ({', '.join('?' * len(part))})", part):
            out[row[0]] = dict(zip(keys, row[1:]))
    return out


def _results(rows):
    """Search and similar results for the page: photos with their size and twins, videos with their best frame."""
    m, vm = meta(), videos_meta([r["path"] for r in rows if r.get("media") == "video"])
    shots = shot_settings(r["path"] for r in rows if r.get("media") != "video")
    return [video_item(r["path"], vm, score=r["score"], t=r["t"]) if r.get("media") == "video"
            else item(r["path"], m, score=r["score"], shot=shots.get(r["path"])) for r in rows]


# ---------- locations switched on and off in the page ----------
# The header has a switch per location. Switched-off ones are sent as off=["D:\\Photos", ...] and left out of
# Search, More like this, Duplicates, Blurry, Unreadable and person pages. A folder filter, when set, wins.

def _norm(path):
    return os.path.normcase(str(path)).rstrip("\\/")


def _off(request):
    try:
        off = json.loads(q(request, "off", "[]"))
    except ValueError:
        return set()
    return {_norm(p) for p in off if isinstance(p, str)} if isinstance(off, list) else set()


def _on_locations(request):
    off = _off(request)
    return [loc for loc in mi.locations() if _norm(loc) not in off]


def _in_on(request):
    """A test for paths in a switched-on location (anything outside every location counts as on)."""
    off = _off(request)
    if not off:
        return lambda p: True

    def ok(p):
        loc = mi.location_of(p)
        return loc is None or _norm(loc) not in off

    return ok


def _each_location(request, fn, folder, sort_key, k):
    """fn(folder) once when a folder filter is set or nothing is switched off, else once per switched-on
    location, merged by sort_key and cut to k."""
    if folder or not _off(request):
        return fn(folder)
    rows = [r for loc in _on_locations(request) for r in fn(str(loc))]
    return sorted(rows, key=sort_key)[:k]


async def search(request):
    k = int(q(request, "k", 60))
    media = q(request, "media", "all")
    if media not in mi.MEDIA:
        return JSONResponse({"error": "media must be all, photos or videos"}, 400)
    text, person = q(request, "q", ""), q(request, "person")
    try:
        filters = setting_filters(request)
    except ValueError:
        return JSONResponse({"error": "iso, focal, aperture and shutter filters must be numbers"}, 400)
    rows = await run_sync(_each_location, request, lambda f: _search(text, k, f, person, media, **filters),
                          q(request, "folder"), lambda r: -r["score"], k)
    return JSONResponse(_results(rows))


async def lenses(request):
    """Every lens in the index with how many photos it took, most used first, for the search's lens picker."""
    db = mi.open_db()
    return JSONResponse([{"lens": r[0], "photos": r[1]} for r in db.execute(
        "SELECT lens, COUNT(*) FROM photos WHERE lens IS NOT NULL GROUP BY lens ORDER BY COUNT(*) DESC")])


async def names(request):
    """Names given to faces, for the search box to recognise."""
    db = mi.open_db()
    return JSONResponse([r[0] for r in db.execute(
        "SELECT person FROM faces WHERE person IS NOT NULL GROUP BY person ORDER BY COUNT(*) DESC"
    )])


async def similar(request):
    k = int(q(request, "k", 60))
    media = q(request, "media", "all")
    if media not in mi.MEDIA:
        return JSONResponse({"error": "media must be all, photos or videos"}, 400)
    t = q(request, "t")
    path = q(request, "path")
    try:
        filters = setting_filters(request)
    except ValueError:
        return JSONResponse({"error": "iso, focal, aperture and shutter filters must be numbers"}, 400)
    try:
        rows = await run_sync(_each_location, request, lambda f: mi.similar(path, k, f, media, float(t) if t else None, **filters),
                              q(request, "folder"), lambda r: -r["score"], k)
    except ValueError as e:  # not one of the user's photos
        return JSONResponse({"error": str(e)}, 400)
    return JSONResponse(_results(rows))


def _groups(kind, folder):
    key = (kind, folder)
    groups = _dupes.get(key)
    if groups is None:
        since = _dupes.setdefault("since", object())  # gone if an action clears _dupes while this looks: then it's out of date
        groups = (mi.exact_duplicates(folder) if kind == "exact" else mi.video_duplicates(folder) if kind == "videos"
                  else mi.near_duplicates(folder, kind))
        if _dupes.get("since") is since:
            _dupes[key] = groups
    return groups


async def duplicates(request):
    kind = q(request, "kind", "exact")
    if kind not in ("exact", "videos", *mi.LOOKALIKE):
        return JSONResponse({"error": "kind must be exact, videos, copies or bursts"}, 400)
    groups = await run_sync(_groups, kind, q(request, "folder"))
    on = _in_on(request)
    groups = [g for g in ([p for p in g if on(p)] for g in groups) if len(g) > 1]
    if kind == "videos":
        return JSONResponse(await run_sync(_video_groups, groups))
    m = meta()
    groups = [[p for p in g if p in m and not in_review(p)] for g in groups]
    groups = [g for g in groups if len(g) > 1]
    # Copies are one shot: only flag problems. Bursts are different shots: also suggest the best one, with reasons.
    quality = await run_sync(mi._quality, [p for g in groups for p in g]) if kind != "exact" else {}
    out = []
    for g in groups:
        pick, reasons, scores, _, sharpest = mi.judge_group(g, quality) if kind == "bursts" else (None, [], {}, set(), None)
        # A burst keeps its best shot (or, if every frame is soft, its sharpest) and that shot's RAW/JPEG twin;
        # copies keep the highest resolution; exact copies keep one, a renamed one if there is one. Copies and bursts
        # also keep any file you renamed: usually your own edit of a favourite.
        keeper = pick or sharpest
        keep = {p for p in g if p == keeper or mi._same_shot(p, keeper)} if keeper else {g[best_index(g, m, kind == "exact")]}
        if kind != "exact":
            keep |= mi.renamed_keepers(g, keep)
        # never the RAW a renamed or edited photo was made from (or its JPEG twin), wherever that edit is
        raw_of = await run_sync(_raws_kept, [p for p in g if Path(p).suffix.lower() in mi.RAW_EXTS])
        keep |= {p for p in g if any(p == r or mi._same_shot(p, r) for r in raw_of)}
        if keep >= set(g):
            continue  # everything in it is kept: nothing to do here
        out.append([
            item(p, m, best=p in keep, raw_of=raw_of.get(p), problems=mi.problems(quality[p]) if p in quality else [],
                 pick=p == pick, reasons=reasons if p == pick else [], quality=scores.get(p))
            for p in g
        ])
    out.sort(key=len, reverse=True)
    return JSONResponse({
        "groups": out,
        "redundant": sum(not it["best"] for g in out for it in g),
        "redundant_bytes": sum(it["size"] or 0 for g in out for it in g if not it["best"]),
    })


def _video_groups(groups):
    """Copies of a video keep one: a name you gave it, then the biggest frame, then the biggest file, then the
    plainest name (DJI_0543 over "Copy of DJI_0543 - Copy")."""
    groups = [[p for p in g if not in_review(p) and os.path.isfile(p)] for g in groups]
    groups = [g for g in groups if len(g) > 1]
    info = mi.video_info([p for g in groups for p in g])
    out = []
    for g in groups:
        size = {p: os.path.getsize(p) for p in g}
        def rank(i):
            secs, w, h, _ = info.get(g[i], (None,) * 4)
            return mi.renamed(g[i]), (w or 0) * (h or 0), size[g[i]], -len(Path(g[i]).name), -i
        keep = g[max(range(len(g)), key=rank)]
        out.append([
            item(p, {}, best=p == keep, video=True, size=size[p], w=info.get(p, [None] * 4)[1], h=info.get(p, [None] * 4)[2],
                 seconds=info.get(p, [None])[0])
            for p in g
        ])
    out.sort(key=len, reverse=True)
    return {
        "groups": out,
        "redundant": sum(not it["best"] for g in out for it in g),
        "redundant_bytes": sum(it["size"] or 0 for g in out for it in g if not it["best"]),
    }


async def blurry(request):
    k = int(q(request, "k", 200))
    rows = await run_sync(_each_location, request, lambda f: mi.blurry(k + 500, f), q(request, "folder"),
                          lambda r: r["sharpness"], k + 500)  # head room for files parked in _review
    m = meta()
    paths = [r["path"] for r in rows if not in_review(r["path"])][:k]
    sharper = await run_sync(mi.sharper_shots, paths)
    raw_of = await run_sync(_raws_kept, paths)
    return JSONResponse([
        item(p, m, sharper=item(sharper[p], m) if p in sharper and sharper[p] in m else None, raw_of=raw_of.get(p))
        for p in paths
    ])


def _raws_kept(paths):
    """{RAW: name of the renamed or edited photo made from it}: those RAWs are never removed from here."""
    out = {}
    for p in paths:
        edit = mi.kept_raw(p)
        if edit:
            out[p] = Path(edit).name
    return out


async def unreadable(request):
    m = meta()
    on = _in_on(request)
    return JSONResponse([item(r["path"], m, error=r["error"]) for r in mi.corrupt(q(request, "folder"))
                         if not in_review(r["path"]) and on(r["path"])])


async def ignored(request):
    m = meta()
    rows = await run_sync(mi.ignored)
    for r in rows:
        if "paths" in r:
            r["items"] = [item(p, m) for p in r.pop("paths")]
    return JSONResponse(rows)


async def ignore(request):
    """Leave a folder, a folder's duplicates, or one duplicate set out of Duplicates (a folder also out of Blurry and
    Unreadable) until un-ignored."""
    body = await request.json()
    if body.get("folder"):
        if not mi.folder_path(body["folder"]).is_dir():
            return JSONResponse({"error": f"{body['folder']} isn't a folder"}, 400)
        result = {"folder": await run_sync(mi.ignore_folder, body["folder"])}
    elif body.get("dupes_folder"):  # only its duplicates among themselves: Blurry and Unreadable still look there
        if not mi.folder_path(body["dupes_folder"]).is_dir():
            return JSONResponse({"error": f"{body['dupes_folder']} isn't a folder"}, 400)
        result = {"folder": await run_sync(mi.ignore_folder, body["dupes_folder"], True)}
    else:
        paths = [p for p in body.get("paths") or [] if isinstance(p, str)]
        if len(paths) < 2 or body.get("kind") not in ("exact", "videos", *mi.LOOKALIKE):
            return JSONResponse({"error": "send a folder, or a set's paths and kind"}, 400)
        await run_sync(mi.ignore_set, paths, body["kind"])
        result = {"set": len(paths)}
    _dupes.clear()
    return JSONResponse(result)


async def unignore(request):
    await run_sync(mi.unignore, (await request.json()).get("ids") or [])
    _dupes.clear()
    return JSONResponse({"ok": True})


async def people(request):
    return JSONResponse({"people": await run_sync(mi.people), "groups": await run_sync(mi.face_groups, 60)})


async def person(request):
    name = q(request, "name", "")
    found = await run_sync(mi.person_paths, name)
    on = _in_on(request)
    found = {p: v for p, v in found.items() if on(p)}
    doubt = await run_sync(mi.doubtful_photos, name)
    m = meta()
    taken = dict(mi.open_db().execute("SELECT path, taken FROM photos WHERE faces > 0").fetchall())
    # photos to check first, then named, then likely; each part oldest first
    order = sorted(found, key=lambda p: (p not in doubt, found[p] != "named", taken.get(p) or ""))
    return JSONResponse([
        item(p, m, likely=found[p] == "likely", looks_like=doubt.get(p)) for p in order if p in m and not in_review(p)
    ])


_composition = {}  # (path, mtime, has a vector): what made it work, measured once per version of the file


def composition(path):
    """What made a photo work, for the overlay (aesthetics.composition), from its large preview and its main faces.
    None for a path that isn't an indexed photo."""
    db = mi.open_db()
    row = db.execute("SELECT embedding, exposure FROM photos WHERE path = ?", (path,)).fetchone()
    if not row:
        return None
    key = (path, os.path.getmtime(path), bool(row[0]))  # measured again once the image model has seen it
    if key not in _composition:
        boxes = [list(b) for b in db.execute("SELECT x, y, w, h FROM faces WHERE main = 1 AND path = ?", (path,))]
        img = Image.open(make_thumb(path, "l")).convert("RGB")
        img.thumbnail((1024, 1024))
        if len(_composition) > 500:
            _composition.clear()
        model = db.execute("SELECT value FROM meta WHERE key = 'siglip_revision'").fetchone()
        same = not model or model[0] == mi.aesthetics.style_words().get("revision")  # vectors only compare within one model
        vec = np.frombuffer(row[0], dtype=np.float16).astype(np.float32) if row[0] and same else None
        _composition[key] = mi.aesthetics.composition(np.asarray(img), boxes, vec, mi.shutter_seconds(row[1]),
                                                      mi.find_objects(img), mi.focus_point(path))
    return _composition[key]


async def composition_view(request):
    try:
        c = await run_sync(composition, q(request, "path", ""))
    except OSError as e:
        return JSONResponse({"error": str(e)}, 404)
    return JSONResponse(c) if c else JSONResponse({"error": "not an indexed photo"}, 404)


_focal35 = {}


async def focal35_view(request):
    """{focal35}: an indexed photo's focal length as on a full-frame camera (None if its file doesn't say), so the
    settings can be explained for the camera's own sensor."""
    path = q(request, "path", "")
    if path not in _focal35:
        if not await run_sync(known_paths, [path]):
            return JSONResponse({"error": "not an indexed photo"}, 404)
        if len(_focal35) > 5000:
            _focal35.clear()
        _focal35[path] = await run_sync(mi.focal35, path)
    return JSONResponse({"focal35": _focal35[path]})


async def info(request):
    return JSONResponse(mi.photo_info(q(request, "path", "")) or {})


async def name(request):
    body = await request.json()
    cluster = body.get("cluster")
    face_ids = [int(f) for f in body.get("faces") or []]
    exclude = [int(f) for f in body.get("exclude") or []]
    await run_sync(mi.name_faces, body.get("name"), None if cluster is None else int(cluster), face_ids, exclude)
    return JSONResponse({"ok": True})


async def rename(request):
    body = await request.json()
    try:
        result = await run_sync(mi.rename_person, str(body.get("old") or ""), str(body.get("new") or ""))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, 400)
    return JSONResponse(result)


async def notperson(request):
    body = await request.json()
    paths = [p for p in body.get("paths") or [] if isinstance(p, str)]
    changed = await run_sync(mi.not_person, str(body.get("name") or ""), paths)
    return JSONResponse({"faces": changed})


def make_face(face_id):
    row = mi.open_db().execute("SELECT path, x, y, w, h FROM faces WHERE id = ?", (face_id,)).fetchone()
    if not row:
        raise FileNotFoundError(face_id)
    path, x, y, w, h = row
    st = Path(path).stat()
    key = hashlib.sha1(f"{path}|{st.st_mtime}|{x:.4f},{y:.4f},{w:.4f},{h:.4f}".encode()).hexdigest()
    out = THUMBS / "faces" / f"{key}.jpg"
    if not out.exists():
        img, _ = mi.open_image(Path(path), mi.FACE_PX)
        W, H = img.size
        pad = 0.35 * max(w * W, h * H)  # a little hair and chin around the box
        cx, cy, side = (x + w / 2) * W, (y + h / 2) * H, max(w * W, h * H) + 2 * pad
        box = [round(cx - side / 2), round(cy - side / 2), round(cx + side / 2), round(cy + side / 2)]
        crop = img.crop(box).resize((160, 160))
        _save(out, lambda f: crop.save(f, "JPEG", quality=85))
    return out


async def face(request):
    try:
        out = await run_sync(make_face, int(q(request, "id", "0")))
    except Exception:
        return Response(status_code=404)
    return FileResponse(out, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


async def review(request):
    db = mi.open_db()
    m = meta()
    out = []
    for loc in mi.locations():  # every location's _review folder
        pattern = mi.under(loc / REVIEW)
        photos = [r[0] for r in db.execute("SELECT path FROM photos WHERE path LIKE ? ESCAPE '!' ORDER BY path", (pattern,))]
        errors = db.execute("SELECT path, error FROM errors WHERE path LIKE ? ESCAPE '!' ORDER BY path", (pattern,)).fetchall()
        found = list(mi.find_videos(loc / REVIEW)) if (loc / REVIEW).is_dir() else []
        vm = videos_meta([p for p, _ in found])
        videos = [video_item(p, vm, size=st.st_size) for p, st in found]
        out += [item(p, m) for p in photos] + [item(p, m, error=e) for p, e in errors] + videos
    return JSONResponse(out)


async def thumb(request):
    path, size, t = q(request, "path"), q(request, "size", "s"), q(request, "t")
    if size not in SIZES or not path or not known_paths([path]):
        return Response(status_code=404)
    try:
        out = await run_sync(make_thumb, path, size, round(float(t), 2) if t else None)
    except Exception:
        return Response(status_code=404)  # unreadable or gone; the page shows a placeholder
    return FileResponse(out, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


VIDEO_TYPES = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/mp4", ".webm": "video/webm", ".mkv": "video/webm"}


async def video(request):
    """A video file itself, for the preview's player. FileResponse answers Range requests, so seeking works without
    sending the whole file. .mov is sent as mp4 (the same container family), which Edge and Chrome then play.
    proxy=1 sends its playable copy instead (made by /api/videoprep)."""
    path = q(request, "path")
    if not path or Path(path).suffix.lower() not in mi.VIDEO_EXTS or not known_paths([path]) or not os.path.isfile(path):
        return Response(status_code=404)
    if q(request, "proxy"):
        out = proxy_path(path)
        return FileResponse(out, media_type="video/mp4") if out.exists() else Response(status_code=404)
    return FileResponse(path, media_type=VIDEO_TYPES.get(Path(path).suffix.lower(), "application/octet-stream"),
                        headers={"Cache-Control": "no-cache"})


# Videos the browser can't play (AVI, MTS, WMV, 3GP, MPG, or an MP4 in a codec it lacks) get a 720p H.264 copy in
# thumbs/video the first time they're played: on the graphics card (NVENC) when it can, a few CPU threads otherwise.
# One at a time; asking for another video stops the one being made.
PROXIES = THUMBS / "video"
_prep = {"path": None, "proc": None, "progress": 0.0, "error": None}
_prep_lock = threading.Lock()


def proxy_path(path):
    st = os.stat(path)
    return PROXIES / (hashlib.sha1(f"{path}|{st.st_mtime}|{st.st_size}".encode()).hexdigest() + ".mp4")


def _make_proxy(path, out, seconds, exe):
    tmp = out.with_suffix(".tmp.mp4")
    video = ["-vf", "yadif=deint=interlaced,scale=-2:'min(720,ih)'", "-pix_fmt", "yuv420p"]
    audio = ["-c:a", "aac", "-b:a", "128k", "-ac", "2"]
    for codec in desktop.h264_encoders(24):
        with _prep_lock:
            if _prep["path"] != path:
                return
            proc = _prep["proc"] = subprocess.Popen(
                [exe, "-y", "-v", "error", "-threads", "4", "-i", path, "-map", "0:v:0",
                 "-map", "0:a:0?", *video, *codec, *audio, "-threads", "4", "-movflags", "+faststart",
                 "-progress", "pipe:1", "-nostats", str(tmp)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, **desktop.popen_kwargs(low=True))
        for line in proc.stdout:
            if line.startswith(b"out_time_us=") and seconds:
                try:
                    _prep["progress"] = min(0.99, int(line.split(b"=")[1]) / 1e6 / seconds)
                except ValueError:
                    pass
        err = proc.stderr.read().decode("utf-8", "replace").strip()
        if proc.wait() == 0 and tmp.exists():
            tmp.replace(out)
            return
        tmp.unlink(missing_ok=True)
        with _prep_lock:
            if _prep["path"] != path:  # stopped for another video
                return
        _prep["error"] = (err.splitlines() or ["ffmpeg couldn't convert it"])[-1][:200]


def video_prep(path):
    """{ready, progress, error} for a video's playable copy, starting it if nothing is making it yet."""
    out = proxy_path(path)
    if out.exists():
        return {"ready": True, "progress": 1.0}
    with _prep_lock:
        if _prep["path"] == path:
            return {"ready": False, "progress": _prep["progress"], "error": _prep["error"]}
        if _prep["proc"] and _prep["proc"].poll() is None:
            _prep["proc"].kill()
        exe = desktop.tool("ffmpeg")
        if not exe:
            return {"ready": False, "progress": 0, "error": desktop.FFMPEG_MISSING}
        _prep.update(path=path, proc=None, progress=0.0, error=None)
    PROXIES.mkdir(parents=True, exist_ok=True)
    seconds = (videos_meta([path]).get(path) or (None, None, None))[2] or (mi.video_info([path]).get(path) or [None])[0]
    threading.Thread(target=_make_proxy, args=(path, out, seconds, exe), daemon=True).start()
    return {"ready": False, "progress": 0.0}


async def videoprep(request):
    path = q(request, "path")
    if not path or Path(path).suffix.lower() not in mi.VIDEO_EXTS or not known_paths([path]) or not os.path.isfile(path):
        return JSONResponse({"error": "not an indexed video"}, 404)
    return JSONResponse(await run_sync(video_prep, path))


# ---------- locations: the folders and drives that are indexed ----------

def _locations():
    db = mi.open_db()
    out = []
    for loc in mi.locations():
        pattern = mi.under(loc)
        count = lambda sql: db.execute(sql + " WHERE path LIKE ? ESCAPE '!'", (pattern,)).fetchone()[0]
        out.append({
            "path": str(loc), "connected": loc.is_dir(), "drive": str(mi.drive_root_of(loc) or ""),
            "photos": count("SELECT COUNT(*) FROM photos"), "unreadable": count("SELECT COUNT(*) FROM errors"),
            "videos": count("SELECT COUNT(*) FROM videos"),
        })
    return out


async def locations(request):
    return JSONResponse({"locations": await run_sync(_locations), "indexing": mi.index_running()})


async def change_location(request):
    """action "add" (path): index this folder too, from the next Update index. "remove" (path): stop indexing it and
    forget its photos, faces and videos from the index. Neither touches a file."""
    body = await request.json()
    act, path = body.get("action"), str(body.get("path") or "")
    if mi.index_running():
        return JSONResponse({"error": "an index run is going; change locations when it's finished"}, 409)
    try:
        if act == "add":
            return JSONResponse({"added": str(await run_sync(mi.add_location, path))})
        if act == "remove":
            result = await run_sync(mi.remove_location, path)
            _dupes.clear()
            _disk["checked"] = 0
            return JSONResponse({"removed": result})
    except ValueError as e:
        return JSONResponse({"error": str(e)}, 400)
    return JSONResponse({"error": "unknown action"}, 400)


# ---------- actions ----------

def _move(db, src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        raise FileExistsError(f"{dst} already exists")
    shutil.move(src, dst)  # same drive: a rename, mtime kept, so the indexer won't redo it
    for table in ("photos", "errors", "faces", "videos", "video_frames"):
        db.execute(f"UPDATE {table} SET path = ? WHERE path = ?", (str(dst), str(src)))


def _tidy(folder):
    """Remove _review folders a restore left empty. Best effort: the file is already back."""
    try:
        while folder not in mi.locations() and folder.name and not any(folder.iterdir()):
            folder.rmdir()
            folder = folder.parent
    except OSError:
        pass


def _unique(folder, name):
    dst = folder / name
    n = 1
    while dst.exists():
        dst = folder / f"{Path(name).stem}_{n}{Path(name).suffix}"
        n += 1
    return dst


# ---------- culling a shoot ----------

FOCUS_FROM, FOCUS_FULL = 15.0, 45.0  # local sharpness where the focus overlay starts to glow, and where it's full


def _xmp(rating):
    """A sidecar holding just the star rating, which Bridge, Camera Raw and Lightroom read for a RAW file."""
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="media-index">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about="" xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmp:Rating="{int(rating)}"/>
 </rdf:RDF>
</x:xmpmeta>
"""


def _shoot_folder(folder):
    """The shoot folder as a Path, or ValueError: it must be a real folder inside an indexed location, not _review."""
    if not folder:
        raise ValueError("choose the shoot's folder first")
    # A link on another website can put any folder here. Only one that's inside a location or a shoot, going by its
    # text, is ever looked for on the disk (or on someone's server).
    given = Path(str(folder).strip().strip('"'))
    places = [p for p in ([given] if given.is_absolute() else [loc / given for loc in mi.locations()]) if _in_photo_folders(p)]
    if not places:
        raise ValueError(f"{given} isn't indexed yet: choose it as a shoot to index it")
    path = next((p for p in places if p.is_dir()), None)
    if path is None:
        raise ValueError(f"{places[0]} isn't a folder")
    if in_review(path):
        raise ValueError("a _review folder can't be culled")
    if mi.in_own_data(path):
        raise ValueError(f"{path} is inside GoodGlass's own data folder: keep photos somewhere else")
    return path  # mi.shoot refuses one too big to be a shoot


def choose_folder(start):
    """The system's own folder picker, opened at start. Returns the chosen path, or None if cancelled."""
    return desktop.choose_folder(start)


SETTINGS = mi.DATA / "webui-settings.json"


_settings_lock = threading.RLock()


def _read_settings():
    try:
        with _settings_lock:
            s = json.loads(SETTINGS.read_text("utf-8"))
        return s if isinstance(s, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def settings():
    try:
        return _read_settings()
    except OSError:
        return {}


def save_settings(**changes):
    """Change some settings. Written beside the file and swapped in, so a full disk leaves the old ones as they were."""
    with _settings_lock:
        tmp = SETTINGS.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps({**_read_settings(), **changes}, indent=1), "utf-8")
            tmp.replace(SETTINGS)
        except OSError:
            tmp.unlink(missing_ok=True)
            raise


# ---------- app settings: the photo library and the MCP server, each switched on in Settings ----------

MCP_PORT = int(os.environ.get("MEDIA_INDEX_MCP_PORT", 8767))  # the shared MCP service (mcp_server.py --http)
MCP_PID = mi.DATA / "mcp-service.pid"  # written by the service, so Settings can stop it


def app_settings():
    """{library, mcp, tips}. A new install starts with the library and MCP off (just Cull). One that already has a
    library keeps it, and keeps its MCP service if it has one: decided once, the first time, and remembered. Tips
    (what made it work, settings explained, why this one, the shoot tip) are on until switched off."""
    s = settings()
    if "library" in s and "mcp" in s:
        return {"library": bool(s["library"]), "mcp": bool(s["mcp"]), "tips": bool(s.get("tips", True))}
    had_library = mi.LOCATIONS_PATH.exists() or (mi.DB_PATH.exists() and not mi.SHOOTS_PATH.exists()
                                                 and mi.open_db().execute("SELECT 1 FROM photos LIMIT 1").fetchone())
    had_mcp = mcp_running() or (mi.DATA / "mcp-service-log.txt").exists()
    out = {"library": bool(s.get("library", had_library)), "mcp": bool(s.get("mcp", had_mcp))}
    save_settings(**out)
    return {**out, "tips": bool(s.get("tips", True))}


def library_on():
    return app_settings()["library"]


MCP_TAKEN = (f"Another program, or GoodGlass for someone else signed in to this computer, is using the MCP server's address "
             f"(port {MCP_PORT}). Close that first, then switch this on again.")


def _mcp_there():
    """What's on the MCP service's port: "ours" (the service for this library), "other", or None."""
    there = desktop.who_answers(MCP_PORT, "/ping")
    if there is None:
        return None
    if "library" in there:
        return "ours" if there["library"] == desktop.data_id() else "other"
    try:  # before 2.0.1 the service didn't answer /ping: the file it wrote in the data folder says which process it is
        was = json.loads(MCP_PID.read_text("utf-8"))
        return "ours" if was["port"] == MCP_PORT and "mcp_server.py" in desktop.command_line(was["pid"]) else "other"
    except (OSError, ValueError, KeyError, TypeError):
        return "other"


def mcp_running():
    return _mcp_there() == "ours"


def _start_mcp_if_free():
    """At start-up nobody is waiting for the answer: Settings says it if the port is taken."""
    try:
        start_mcp()
    except (ValueError, OSError) as e:
        print(f"MCP server not started: {e}", flush=True)


def start_mcp():
    """Start the shared MCP service in the background, on its own: it keeps running when this app stops (a second copy
    exits by itself, so this is safe when one is already going). Raises ValueError if something else has its port."""
    there = _mcp_there()
    if there == "other":
        raise ValueError(MCP_TAKEN)
    _mcp_at_login(True)
    if there:
        return
    subprocess.Popen([desktop.python_exe(), str(mi.ROOT / "mcp_server.py"), "--http"],
                     cwd=mi.ROOT, env={**os.environ, "MEDIA_INDEX_MCP_PORT": str(MCP_PORT)},
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, **desktop.popen_kwargs())  # its own session: it outlives this app


def _mcp_at_login(on):
    """While the switch is on, the MCP service also starts at login (Startup folder / LaunchAgent)."""
    import migrate

    if not desktop.INSTALLED:  # a git checkout or worktree leaves the login items alone
        return
    try:
        if on != desktop.login_item(migrate.MCP_LOGIN_KEY):
            desktop.set_login_item(migrate.MCP_LOGIN_KEY, "mcp_server.py", ["--http"], on,
                                   f"{desktop.APP_NAME}: one shared photo search service for AI apps")
    except (OSError, subprocess.CalledProcessError) as e:
        print(f"couldn't {'add' if on else 'remove'} the MCP login item: {e}", flush=True)


def stop_mcp():
    """Stop the shared MCP service, from the process id it wrote. Raises ValueError if it can't tell which it is."""
    _mcp_at_login(False)
    _kill_mcp()


def _kill_mcp():
    """Stop the running MCP service (its start-at-login item stays as it is)."""
    if not mcp_running():
        return
    try:
        pid = int(json.loads(MCP_PID.read_text("utf-8"))["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError("the MCP server was started some other way (by an older version, or at login), so it can't "
                         "be stopped from here: it stops when the computer restarts")
    if "mcp_server.py" not in desktop.command_line(pid):  # a stale file: that number may be another program by now
        MCP_PID.unlink(missing_ok=True)
        raise ValueError("the MCP server on this port isn't the one GoodGlass started, so it can't be stopped from "
                         "here: it stops when the computer restarts")
    import signal

    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    for _ in range(20):
        if not mcp_running():
            break
        time.sleep(0.25)
    MCP_PID.unlink(missing_ok=True)


def mcp_config():
    """What to paste into an AI app so it can use the photo tools: [{client, where, text}]. Any MCP client works: over
    HTTP to the service (while the switch is on), or by starting mcp_server.py itself over stdio."""
    url = f"http://127.0.0.1:{MCP_PORT}/mcp"
    stdio = {"command": desktop.python_exe(windowless=False), "args": [str(mi.ROOT / "mcp_server.py")]}
    servers = lambda entry: json.dumps({"mcpServers": {"goodglass": entry}}, indent=2)
    return {"url": url, "clients": [
        {"client": "Claude Code", "where": "run once in a terminal",
         "text": f"claude mcp add --transport http --scope user goodglass {url}"},
        {"client": "Claude Desktop", "where": "Settings → Developer → Edit Config, add this, then restart it",
         "text": servers(stdio)},
        {"client": "Cursor", "where": "Settings → MCP → Add new MCP server (or ~/.cursor/mcp.json)", "text": servers({"url": url})},
        {"client": "LM Studio", "where": "Program tab → Install → Edit mcp.json", "text": servers({"url": url})},
        {"client": "Any app, over HTTP", "where": "Streamable HTTP, this computer only", "text": url},
        {"client": "Any app, over stdio", "where": "the app starts it itself (the switch can stay off)",
         "text": json.dumps(stdio, indent=2)},
    ]}


# A link for people GoodGlass helps to chip in. Empty: no link is shown. webui-settings.json's "tip_url" overrides it.
TIP_URL = ""


def tip_url():
    url = (settings().get("tip_url") or TIP_URL or "").strip()
    return url if url.startswith("https://") else ""


DOCS = {"API.md", "INDEX-FORMAT.md"}  # the docs the page links to, shown as plain text


async def doc(request):
    name = request.path_params["name"]
    if name not in DOCS or not (mi.ROOT / "docs" / name).is_file():
        return Response(status_code=404)
    return FileResponse(mi.ROOT / "docs" / name, media_type="text/plain; charset=utf-8")


async def export(request):
    """Settings' Export. what "lists": the CSV and JSON into the export folder; "sidecars": XMP sidecars beside the
    photos (dry_run: just the counts). Never changes a photo."""
    import exporting

    body = await request.json()
    if body.get("what") == "lists":
        return JSONResponse(await run_sync(exporting.write_lists, EXPORT_DIR))
    if body.get("what") == "sidecars":
        return JSONResponse(await run_sync(exporting.write_sidecars, bool(body.get("dry_run", True))))
    return JSONResponse({"error": "what is lists or sidecars"}, 400)


async def app_settings_view(request):
    """GET: the settings. POST {library}, {mcp} or {tips}: switch one on or off."""
    if request.method == "POST":
        body = await request.json()
        try:
            if "library" in body:
                save_settings(library=bool(body["library"]))
            if "tips" in body:
                save_settings(tips=bool(body["tips"]))
            if "gpu" in body:
                if body["gpu"] not in ("auto", "cpu", "gpu"):
                    raise ValueError("Graphics card must be auto, cpu or gpu")
                save_settings(gpu=body["gpu"])
                mi._model = None  # the next search picks the card or the processor again
            if "mcp" in body:
                await run_sync(start_mcp if body["mcp"] else stop_mcp)
                save_settings(mcp=bool(body["mcp"]))
        except (ValueError, OSError) as e:
            return JSONResponse({"error": str(e)}, 409)
    s = await run_sync(app_settings)
    there = await run_sync(_mcp_there)
    return JSONResponse({**s, "gpu": desktop.gpu_mode(), "gpu_note": desktop.gpu_note(), "mcp_running": there == "ours", "mcp_config": mcp_config(),
                         "mcp_problem": MCP_TAKEN if s["mcp"] and there == "other" else None, "version": VERSION,
                         "index_file": str(mi.DB_PATH), "data_folder": str(mi.DATA), "export_dir": str(EXPORT_DIR),
                         "api": f"http://localhost:{PORT}/api/", "tip_url": tip_url(), "backup": await run_sync(mi.backup_info)})


async def backup(request):
    """POST: copy the index into <main location>\\photoindex now (it's also done after every index run)."""
    try:
        where = await run_sync(mi.backup_index)
    except (OSError, mi.sqlite3.Error) as e:
        return JSONResponse({"error": f"couldn't copy the index: {e}"}, 409)
    if not where:
        return JSONResponse({"error": "no photo location is connected to copy it into"}, 409)
    return JSONResponse(await run_sync(mi.backup_info))


def find_editors():
    """[{name, path}] of the photo editors installed here, Photoshop first."""
    return desktop.find_editors()


def editor():
    chosen = settings().get("editor")
    if chosen and desktop.app_exists(chosen.get("path")):
        return chosen
    found = find_editors()
    return found[0] if found else None


def choose_app():
    """The system's own picker for an app. {name, path}, or None if cancelled."""
    return desktop.choose_app()


def open_with(paths, app=None):
    """Open files in the chosen editor (app "editor" or "photoshop"; a RAW opens in its RAW converter), show one in
    Explorer or Finder ("reveal"), or open a folder."""
    paths = [str(p) for p in paths]
    ed = editor() if app in ("editor", "photoshop") else None
    if app == "reveal":
        desktop.reveal(paths[0])
    elif ed:
        desktop.open_in(ed["path"], paths)
    else:
        for p in paths:
            desktop.open_path(p)  # no editor: whatever app opens these files
    return True


def focus_map(path):
    """A transparent PNG the size of the large preview that glows green where the photo is in focus, like a camera's
    focus peaking. The scale is fixed, not stretched per photo, so a blurry photo barely glows."""
    import cv2

    src = make_thumb(path, "l")
    out = src.with_name(src.stem + "-focus.png")
    if not out.exists():
        gray = np.asarray(Image.open(src).convert("L"), dtype=np.float32)
        energy = cv2.GaussianBlur(np.abs(cv2.Laplacian(gray, cv2.CV_32F, ksize=3)), (0, 0), 6)
        alpha = np.clip((energy - FOCUS_FROM) / (FOCUS_FULL - FOCUS_FROM), 0, 1) * 170
        rgba = np.zeros(gray.shape + (4,), np.uint8)
        rgba[..., 0], rgba[..., 1], rgba[..., 2] = 40, 255, 90
        rgba[..., 3] = alpha.astype(np.uint8)
        _save(out, lambda f: Image.fromarray(rgba, "RGBA").save(f, "PNG", optimize=True))
    return out


def _shots(folder, keys=None):
    """{key: shot} for this shoot, or just these keys (unknown keys are left out)."""
    shots = {s["key"]: s for s in mi.shoot(str(_shoot_folder(folder))) if not in_review(s["source"])}
    return shots if keys is None else {k: shots[k] for k in keys if k in shots}


def _sidecars(files):
    """The .xmp sidecars next to these RAW files: Camera Raw / Photoshop / Lightroom edits and stars."""
    return [str(Path(f).with_suffix(".xmp")) for f in files
            if Path(f).suffix.lower() in mi.RAW_EXTS and Path(f).with_suffix(".xmp").exists()]


def selects_plan(folder, keys):
    """[(shot key, source file, target file, kind)] for copying these shots into <folder>\\Selects. kind is "photo", or
    "sidecar" for a RAW's .xmp. Two cameras can both have a P1000123: a name taken by a different file becomes
    "P1000123 (2)"."""
    dest = _shoot_folder(folder) / mi.SELECTS
    plan, taken = [], set()
    for key, shot in _shots(folder, keys).items():
        files, sides = list(shot["files"]), _sidecars(shot["files"])
        stem, n = Path(files[0]).stem, 1
        while True:
            targets = [dest / (stem + Path(f).suffix) for f in files]
            clash = any(t.exists() and t.stat().st_size != Path(f).stat().st_size for t, f in zip(targets, files))
            if not clash and not any(str(t).lower() in taken for t in targets):
                break
            n += 1
            stem = f"{Path(files[0]).stem} ({n})"
        taken.update(str(t).lower() for t in targets)
        plan.extend((key, f, t, "photo") for f, t in zip(files, targets))
        plan.extend((key, f, dest / (stem + ".xmp"), "sidecar") for f in sides)
    return dest, plan


def selects_copies(folder, keys):
    """{key: the shot's copy in Selects to open (the RAW if there is one)} for shots already copied there."""
    out = {}
    for key, f, target, kind in selects_plan(folder, keys)[1]:
        if kind == "photo" and target.exists() and (key not in out or target.suffix.lower() in mi.RAW_EXTS):
            out[key] = target
    return out


def copy_selects(folder, keys):
    """Copy the shots' files into <shoot>\\Selects. Never touches the originals and never overwrites a photo. A RAW's
    .xmp sidecar (Camera Raw / Photoshop edits) comes along and is refreshed when the original's is newer, but never
    replaces edits made later on the Selects copy. A RAW without one gets a new .xmp holding its stars (kept up to date)."""
    dest, plan = selects_plan(folder, keys)
    ratings = dict(mi.open_db().execute("SELECT shot, rating FROM marks").fetchall())
    copied, skipped, failed = [], [], []
    dest.mkdir(exist_ok=True)
    for key, f, target, kind in plan:
        src = Path(f)
        if target.exists() and (kind == "photo" or target.stat().st_mtime >= src.stat().st_mtime):
            skipped.append(target.name)  # an earlier copy (same size), or a sidecar edited since
        else:
            try:
                shutil.copy2(src, target)  # final name straight away: Drive uploads one finished file
                if target.stat().st_size != src.stat().st_size:
                    raise OSError("copy is incomplete")
                copied.append(target.name)
            except OSError as e:
                if kind == "photo":
                    try:  # never leave a half-copied photo behind; it didn't exist before this attempt
                        target.unlink(missing_ok=True)
                    except OSError:
                        pass
                failed.append(f"{src.name}: {e}")
                continue
        if kind == "photo" and target.suffix.lower() in mi.RAW_EXTS:
            side = target.with_suffix(".xmp")
            ours = not side.exists() or 'x:xmptk="media-index"' in side.read_text("utf-8", "replace")
            if ours and not any(t == side for _, _, t, _ in plan):
                side.write_text(_xmp(ratings.get(key, 0)), "utf-8")
    return {"folder": str(dest), "copied": copied, "skipped": skipped, "failed": failed}


def deletes_plan(folder, keys):
    """[(shot key, source file, target file)] for moving these shots, sidecars included, into <folder>\\Deletes.
    Names never collide with something already there: a whole shot gets " (2)" etc. instead."""
    dest = _shoot_folder(folder) / mi.DELETES
    plan, taken = [], set()
    for key, shot in _shots(folder, keys).items():
        files = list(shot["files"]) + _sidecars(shot["files"])
        stem, n = Path(files[0]).stem, 1
        while True:
            targets = [dest / (stem + Path(f).suffix) for f in files]
            if not any(t.exists() or str(t).lower() in taken for t in targets):
                break
            n += 1
            stem = f"{Path(files[0]).stem} ({n})"
        taken.update(str(t).lower() for t in targets)
        plan.extend((key, f, t) for f, t in zip(files, targets))
    return dest, plan


def _move_file(db, src, dst):
    """Move a photo (the index follows it) or a sidecar, never overwriting anything."""
    if Path(src).suffix.lower() != ".xmp":
        return _move(db, Path(src), Path(dst))
    if Path(dst).exists():
        raise FileExistsError(f"{Path(dst).name} is already there")
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    shutil.move(src, dst)


def move_to_deletes(folder, keys):
    """Move these shots' files into <shoot>\\Deletes. Nothing is deleted (in Drive they move too); the index follows
    them, and each move is recorded so it can be put back."""
    dest, plan = deletes_plan(folder, keys)
    db = mi.open_db()
    moved, failed = [], []
    # a shot whose RAW a renamed or edited photo was made from stays, whatever it's marked
    kept = {}
    for key, f, _ in plan:
        kept[key] = kept.get(key) or mi.kept_raw(f)
    for key, edit in kept.items():
        if edit:
            failed.append(f"{key.rsplit(chr(92), 1)[-1]}: kept, it's the RAW of {Path(edit).name}")
    for key, f, target in plan:
        if kept.get(key):
            continue
        try:
            _move_file(db, f, target)
            db.execute("INSERT OR REPLACE INTO cull_moves (dst, src, shot, at) VALUES (?, ?, ?, ?)", (str(target), f, key, time.time()))
            db.commit()
            moved.append(Path(f).name)
        except Exception as e:
            db.rollback()
            failed.append(f"{Path(f).name}: {e}")
    _dupes.clear()
    return {"folder": str(dest), "moved": moved, "failed": failed}


def put_back(folder, keys=None):
    """Move files the Cull view put in this shoot's Deletes back where they came from (all of them, or these shots').
    Files since removed from Deletes, or whose old place is taken again, are left alone and reported."""
    dest = _shoot_folder(folder) / mi.DELETES
    db = mi.open_db()
    rows = db.execute("SELECT dst, src, shot FROM cull_moves WHERE dst LIKE ? ESCAPE '!'", (mi.under(dest),)).fetchall()
    restored, failed = [], []
    for dst, src, key in rows:
        if keys is not None and key not in keys:
            continue
        try:
            if Path(dst).exists():
                _move_file(db, dst, src)
                restored.append(Path(src).name)
            else:
                failed.append(f"{Path(dst).name}: no longer in Deletes")
            db.execute("DELETE FROM cull_moves WHERE dst = ?", (dst,))
            db.commit()
        except Exception as e:
            db.rollback()
            failed.append(f"{Path(dst).name}: {e}")
    try:
        dest.rmdir()  # only if put-back left it empty
    except OSError:
        pass
    _dupes.clear()
    return {"restored": restored, "failed": failed}


def _in_deletes_count(folder):
    dest = _shoot_folder(folder) / mi.DELETES
    rows = mi.open_db().execute("SELECT dst FROM cull_moves WHERE dst LIKE ? ESCAPE '!'", (mi.under(dest),))
    return sum(Path(d).exists() for (d,) in rows)


def _refocus(folder):
    """Photos of people in the shoot whose faces' focus hasn't been measured the current way yet."""
    return mi.open_db().execute(
        "SELECT COUNT(*) FROM photos WHERE COALESCE(faces, 0) > 0 AND details_v IS NOT NULL"
        " AND COALESCE(expressions_v, 0) < ? AND path LIKE ? ESCAPE '!'", (mi.EXPRESSIONS_V, mi.under(_shoot_folder(folder)))
    ).fetchone()[0]


_in_cloud = {}  # shoot folder -> what the last look through it found only in the cloud (_unindexed's second answer)


def _unindexed(folder):
    """(photos in the shoot folder that the index hasn't got or has an older version of, and the photos and videos it
    hasn't got because they're only in the cloud: {"count", "bytes"}). Those are never read: that would download them."""
    db = mi.open_db()
    path = _shoot_folder(folder)
    known = {}
    for table in ("photos", "errors"):
        known.update({p: (t, s) for p, t, s in db.execute(f"SELECT path, mtime, size FROM {table} WHERE path LIKE ? ESCAPE '!'", (mi.under(path),))})
    n, online = 0, {"count": 0, "bytes": 0}

    def in_cloud(st):
        online["count"] += 1
        online["bytes"] += st.st_size

    for p in mi.find_photos([path]):
        try:
            st = p.stat()
        except OSError:
            continue
        if known.get(str(p)) != (st.st_mtime, st.st_size):
            if mi.cloud_only(st):
                in_cloud(st)
            else:
                n += 1
    videos = {p: (t, s) for p, t, s in db.execute("SELECT path, mtime, size FROM videos WHERE path LIKE ? ESCAPE '!'", (mi.under(path),))}
    for p, st in mi._walk_videos(path):
        if mi.cloud_only(st) and videos.get(p) != (st.st_mtime, st.st_size):
            in_cloud(st)
    if len(_in_cloud) > 100:
        _in_cloud.clear()
    _in_cloud[str(path)] = online
    return n, online


def _online_words(online, folder):
    """What to say about files in a shoot that are only in the cloud, or None: what they'd cost to download, and how."""
    if not online["count"]:
        return None
    n, size, free = online["count"], online["bytes"], desktop.free_space(folder)
    one = n == 1
    said = (f"{n:,} file{'' if one else 's'} here {'is' if one else 'are'} only in the cloud (Google Drive, iCloud or similar), not on "
            f"this computer, so {'it is' if one else 'they are'} left out. GoodGlass won't download {'it' if one else 'them'} by itself: "
            f"that's {desktop.gb(size)}, about {_ago(size * 8 / 10e6)} at 10 Mbps. ")
    if free is not None and free < size + mi.MODEL_MARGIN:
        return said + (f"There isn't room for all of it: {desktop.gb(free)} is free on {desktop.disk_name(folder)}. Free up some space, "
                       "or download part of the shoot.")
    return said + ((f"{desktop.gb(free)} is free on {desktop.disk_name(folder)}. " if free is not None else "")
                   + f"To cull {'it' if one else 'them'}, right-click the folder in {'Finder' if desktop.IS_MAC else 'Explorer'} and choose "
                   "to download it or keep it offline. When that's done, press Check for new photos.")


async def choose(request):
    """Windows' folder picker, opened at the folder given (or the main location). The answer is relative to the main
    location when it's inside it (full: always the whole path); inside says whether any location has it."""
    body = await request.json()
    main = (mi.locations() or [Path.home()])[0]
    start = str(body.get("start") or "")
    known = start and (_in_photo_folders(start) or not desktop.network_path(start))  # a link may have filled the folder box
    start = mi.folder_path(start) if known else main
    picked = await run_sync(choose_folder, start if start.is_dir() else main if main.is_dir() else Path.home())
    if not picked:
        return JSONResponse({"cancelled": True})
    p = Path(picked)
    inside = any(desktop.inside(p, loc) and not desktop.same_path(p, loc) for loc in mi.locations())
    short = desktop.inside(p, main) and not desktop.same_path(p, main) and not body.get("full")
    return JSONResponse({"folder": str(p.relative_to(main)) if short else str(p), "inside": inside})


LOOKS = {"folder": None, "done": 0, "total": 0, "running": False}
_looks_lock = threading.Lock()


def start_looks(folder, sources):
    """Measure colour, contrast, framing and level for this shoot's shots that don't have it yet, in the background,
    from their large previews (made if missing). Returns {done, total} while it runs, else None."""
    with _looks_lock:
        if LOOKS["running"]:
            return {"done": LOOKS["done"], "total": LOOKS["total"]} if LOOKS["folder"] == folder else None
        todo = [t for t in mi.looks_todo(sources) if not _would_download(t[0])]
        if not todo:
            return None
        LOOKS.update(folder=folder, done=0, total=len(todo), running=True)

    def work():
        from concurrent.futures import ThreadPoolExecutor

        def one(item):
            path, mtime, boxes = item
            try:
                img = Image.open(make_thumb(path, "l")).convert("RGB")
                img.thumbnail((1024, 1024))
                turn = mi.face_turn(img, boxes[0]) if len(boxes) == 1 and boxes[0][3] >= 0.08 else None
                mi.save_looks(path, mtime, mi.aesthetics.measure(np.asarray(img), boxes, mi.focus_point(path), turn,
                                                                 mi.find_objects(img)))
            except Exception:  # an unreadable photo: left without, judged on the rest
                pass
            LOOKS["done"] += 1

        try:
            with ThreadPoolExecutor(4) as pool:
                list(pool.map(one, todo))
        finally:
            LOOKS["running"] = False

    threading.Thread(target=work, daemon=True).start()
    return {"done": 0, "total": len(todo)}


async def shoot_kind(request):
    body = await request.json()
    try:
        _shoot_folder(body.get("folder"))
        await run_sync(mi.set_shoot_kind, body.get("folder"), body.get("kind"))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, 400)
    return JSONResponse({"ok": True})


async def editors(request):
    """GET: the editor photos open in and the ones installed. POST {path}: use that one; {choose: true}: pick any app."""
    if request.method == "POST":
        body = await request.json()
        if body.get("choose"):
            chosen = await run_sync(choose_app)
            if not chosen:
                return JSONResponse({"cancelled": True, "editor": await run_sync(editor), "found": await run_sync(find_editors)})
        else:
            chosen = next((e for e in await run_sync(find_editors) if e["path"] == body.get("path")), None)
            if not chosen:
                return JSONResponse({"error": "that app isn't installed here"}, 400)
        save_settings(editor=chosen)
    return JSONResponse({"editor": await run_sync(editor), "found": await run_sync(find_editors)})


async def shoot(request):
    folder = q(request, "folder")
    try:
        path = _shoot_folder(folder)
        shots = (await run_sync(_shots, folder)).values()
        for s in shots:
            if s.get("video"):
                s["proxy"] = _has_proxy(s["source"])  # a playable copy made already: hover plays it straight away
        moved = await run_sync(_in_deletes_count, folder)
        reading = _index_is(path)  # the page asks again every few seconds while this app reads the shoot
        if reading and str(path) in _in_cloud:  # nothing new to learn until it's done, and the folder may be slow to walk
            unindexed, online = 0, _in_cloud[str(path)]
        else:
            unindexed, online = await run_sync(_unindexed, folder)
            unindexed = 0 if reading else unindexed
        refused = await run_sync(mi.folder_problem, path)  # it would only look empty
        no_videos = desktop.FFMPEG_MISSING if any(s.get("video") for s in shots) and not _videos_work() else None
        waiting = bool(unindexed) and mi.index_running()  # another folder's run is going: only one at a time
        problem = _index_problem(path) if unindexed and not waiting else None
        refocus = await run_sync(_refocus, folder)
        people = await run_sync(mi.excluded_people, folder)
        scoring = await run_sync(start_looks, folder, [s["source"] for s in shots])
        kind = await run_sync(mi.shoot_kind, folder)
        tip = mi.shoot_tip(shots, kind or "general") if app_settings()["tips"] and not reading else None  # Tips off in Settings: none
    except ValueError as e:
        return JSONResponse({"error": str(e)}, 400)
    return JSONResponse({"shots": list(shots), "path": str(path), "selects": str(path / mi.SELECTS), "folder": folder,
                         "in_deletes": moved, "unindexed": unindexed, "refocus": refocus, "excluded_people": len(people),
                         "scoring": scoring, "kind": kind, "tip": tip, "kinds": {k: v["label"] for k, v in mi.aesthetics.KINDS.items()},
                         "indexing": reading, "progress": _index_steps() if reading else None,
                         "problem": problem, "refused": refused, "no_videos": no_videos, "online": _online_words(online, path), "waiting": _progress() or "starting" if waiting else None,
                         "in_library": mi.location_of(path) is not None},
                        headers={"Cache-Control": "no-store"})


async def focus(request):
    path = q(request, "path")
    if not path or not known_paths([path]):
        return Response(status_code=404)
    try:
        out = await run_sync(focus_map, path)
    except Exception:
        return Response(status_code=404)
    return FileResponse(out, media_type="image/png", headers={"Cache-Control": "max-age=86400"})


def _keys(body):
    return [k for k in body.get("keys") or [] if isinstance(k, str)]


async def mark(request):
    body = await request.json()
    rating, flag = body.get("rating"), body.get("flag")
    if rating is not None and rating not in range(6) or flag not in (None, "", "pick", "reject"):
        return JSONResponse({"error": "rating is 0-5, flag is pick, reject or empty"}, 400)
    await run_sync(mi.mark_shots, _keys(body), rating, flag)
    return JSONResponse({"marked": len(_keys(body))})


async def selects(request):
    """dry_run: the files that would be copied; otherwise copy them."""
    body = await request.json()
    try:
        if body.get("dry_run"):
            dest, plan = await run_sync(selects_plan, body.get("folder"), _keys(body))
            return JSONResponse({"folder": str(dest), "files": [
                {"from": f, "to": t.name, "exists": t.exists(), "kind": k} for _, f, t, k in plan]})
        result = await run_sync(copy_selects, body.get("folder"), _keys(body))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, 400)
    return JSONResponse(result)


async def deletes(request):
    """action "plan": what moving these shots to Deletes would move; "move": move them; "putback": move back what
    the Cull view put in Deletes (or just these shots); "folder": open the Deletes folder."""
    body = await request.json()
    folder, act = body.get("folder"), body.get("action")
    try:
        if act == "plan":
            dest, plan = await run_sync(deletes_plan, folder, _keys(body))
            return JSONResponse({"folder": str(dest), "files": [{"from": f, "to": t.name} for _, f, t in plan]})
        if act == "move":
            return JSONResponse(await run_sync(move_to_deletes, folder, _keys(body)))
        if act == "putback":
            return JSONResponse(await run_sync(put_back, folder, _keys(body) if body.get("keys") else None))
        if act == "folder":
            dest = _shoot_folder(folder) / mi.DELETES
            if not dest.is_dir():
                raise ValueError("there's no Deletes folder yet")
            return JSONResponse({"ok": await run_sync(open_with, [dest])})
    except ValueError as e:
        return JSONResponse({"error": str(e)}, 400)
    return JSONResponse({"error": "unknown action"}, 400)


# ---------- import from a camera's card: copy its new folders in as they are, then cull ----------

_imports = cardimport.Importer(cardimport.History(mi.DATA / "imports.json"))


def _card_roots(dest):
    """The cards that are in, leaving out drives that hold the library or the import folder (a photo drive with a
    DCIM folder at its top isn't a card)."""
    return cardimport.card_roots([*(mi.locations() if library_on() else []), dest])


def _cards(quick=False):
    """quick: just which cards are in (the page asks every few seconds); else each card's folders and what's new."""
    s = settings()
    dest = s.get("import_to") or None
    roots = _card_roots(dest)
    cards = [{"root": root, "label": label} for root, label in roots] if quick else \
        [cardimport.describe(root, label, dest, _imports.history) for root, label in roots]
    return {"cards": cards, "dest": dest, "ask": s.get("card_ask", True), "import": _imports.state}


async def cards(request):
    """GET: {cards: [{root, label, folders}], dest: the folder imports go to (or None), ask: offer an import when a
    card goes in, import: the copy's progress}. POST {ask} or {dest}: change those; {choose: true}: pick dest."""
    if request.method == "POST":
        body = await request.json()
        if "ask" in body:
            save_settings(card_ask=bool(body["ask"]))
        if body.get("choose"):
            start = Path(settings().get("import_to") or "")
            picked = await run_sync(choose_folder, start if str(start) != "." and start.is_dir() else Path.home())
            if not picked:
                return JSONResponse({"cancelled": True})
            save_settings(import_to=str(Path(picked)))
        elif body.get("dest"):
            dest = Path(str(body["dest"]).strip().strip('"'))
            if not dest.is_absolute():
                return JSONResponse({"error": "give the whole path of the folder, e.g. E:\\Pictures"}, 400)
            save_settings(import_to=str(dest))
    return JSONResponse(await run_sync(_cards, request.method == "GET" and request.query_params.get("quick") == "1"))


async def card_import(request):
    """POST {root, folders: [{name, as}]}: copy those card folders into the import folder, in the background.
    {stop: true}: stop after the file being copied. GET: progress."""
    if request.method == "GET":
        return JSONResponse(_imports.state)
    body = await request.json()
    if body.get("stop"):
        _imports.stop()
        return JSONResponse(_imports.state)
    dest = settings().get("import_to")
    roots = dict(_card_roots(dest))
    try:
        if not dest:
            raise ValueError("choose where imports go first")
        if body.get("root") not in roots:
            raise ValueError("that card isn't there any more")
        state = await run_sync(_imports.start, body["root"], roots[body["root"]], dest, body.get("folders") or [])
    except (ValueError, RuntimeError, OSError) as e:
        return JSONResponse({"error": str(e)}, 400)
    return JSONResponse(state)


# ---------- the activity meter: how busy the computer is, and what GoodGlass itself is doing ----------

_load = {"t": 0.0, "io": 0, "recv": 0, "sent": 0, "gpu": None, "lock": threading.Lock()}


def _gpu_load():
    """An NVIDIA card's load in %, or None (no card, a Mac, or no driver). NVML is set up once."""
    if _load["gpu"] is None:
        try:
            import pynvml
            pynvml.nvmlInit()
            _load["gpu"] = pynvml.nvmlDeviceGetHandleByIndex(0)
        except Exception:  # no NVIDIA driver, or not Windows: no GPU reading
            _load["gpu"] = False
    if not _load["gpu"]:
        return None
    try:
        import pynvml
        return pynvml.nvmlDeviceGetUtilizationRates(_load["gpu"]).gpu
    except Exception:
        return None


def _activity():
    import psutil
    with _load["lock"]:
        now = time.monotonic()
        d, n = psutil.disk_io_counters(), psutil.net_io_counters()
        io = (d.read_bytes + d.write_bytes) if d else 0
        dt = now - _load["t"]
        out = {"cpu": psutil.cpu_percent(None), "gpu": _gpu_load(), "disk": None, "down": None, "up": None}
        if _load["t"] and dt > 0.2:
            out["disk"] = max(0, io - _load["io"]) / dt
            out["down"] = max(0, n.bytes_recv - _load["recv"]) / dt
            out["up"] = max(0, n.bytes_sent - _load["sent"]) / dt
        _load.update(t=now, io=io, recv=n.bytes_recv, sent=n.bytes_sent)
    tasks = []
    if mi.index_running():
        tasks.append({"what": "Indexing", "detail": _progress()})
    if LOOKS.get("running"):
        tasks.append({"what": "Reading the shoot", "detail": f"{LOOKS['done']} of {LOOKS['total']} photos"})
    s = _imports.state
    if s.get("running"):
        tasks.append({"what": "Copying from the card", "detail": f"{s['done']} of {s['total']} files"})
    if _disk["running"]:
        tasks.append({"what": "Checking for new photos", "detail": ""})
    out["tasks"] = tasks
    return out


async def activity(request):
    """{cpu, gpu (None without an NVIDIA card), disk, down, up (bytes a second since the last call; None the first
    time), tasks: [{what, detail}] GoodGlass is doing}. For the meter in the header; nothing leaves the computer."""
    return JSONResponse(await run_sync(_activity))


async def open_file(request):
    """Open one shot in Photoshop (its copy in Selects once it's there; a RAW opens in Camera Raw), or show it in Explorer."""
    body = await request.json()
    folder, key = body.get("folder"), body.get("key")
    try:
        shot = (await run_sync(_shots, folder, [key])).get(key)
        if not shot:
            raise ValueError("no such photo in this shoot")
        target = next((f for f in shot["files"] if Path(f).suffix.lower() in mi.RAW_EXTS), shot["files"][0])
        copy = (await run_sync(selects_copies, folder, [key])).get(key)
        if copy is not None and body.get("app") != "reveal":  # edit the copy in Selects, so the original stays untouched
            target = copy
        await run_sync(open_with, [target], body.get("app"))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, 400)
    return JSONResponse({"ok": True, "file": Path(target).name, "in_selects": copy is not None})


async def open_selects(request):
    """what = "folder": open the Selects folder. Otherwise open these shots' Selects copies in Photoshop."""
    body = await request.json()
    try:
        dest = _shoot_folder(body.get("folder")) / mi.SELECTS
        if not dest.is_dir():
            raise ValueError("there's no Selects folder yet: copy some picks first")
        if body.get("what") == "folder":
            await run_sync(open_with, [dest])
            return JSONResponse({"ok": True})
        copies = list((await run_sync(selects_copies, body.get("folder"), _keys(body))).values())
        if not copies:
            raise ValueError("none of these are in Selects yet")
        await run_sync(open_with, copies, "photoshop")
    except ValueError as e:
        return JSONResponse({"error": str(e)}, 400)
    return JSONResponse({"ok": True, "count": len(copies)})


async def cull_person(request):
    """Leaving out someone who asked not to be in the photos. action: "find" (face) -> likely and maybe matches;
    "exclude" (face, keys) -> reject those shots; "list"; "stop" (id)."""
    body = await request.json()
    folder, act = body.get("folder"), body.get("action")
    try:
        _shoot_folder(folder)
        if act == "find":
            return JSONResponse({"matches": await run_sync(mi.find_person, folder, int(body["face"]))})
        if act == "exclude":
            return JSONResponse(await run_sync(mi.exclude_person, folder, int(body["face"]), _keys(body)))
        if act == "list":
            return JSONResponse({"people": await run_sync(mi.excluded_people, folder)})
        if act == "stop":
            return JSONResponse(await run_sync(mi.stop_excluding, int(body["id"])))
    except (ValueError, KeyError) as e:
        return JSONResponse({"error": str(e)}, 400)
    return JSONResponse({"error": "unknown action"}, 400)


def _same_file(a, b):
    """Two spellings of one file (different capitals or slashes) are never each other's other copy."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _last_copy_check(path, group, paths, kind):
    """Refuse to recycle a duplicate unless another copy from its group is still on disk and isn't going
    too, so a stale page, a grouping bug or a file deleted elsewhere can't remove every copy."""
    others = [p for p in group if p not in paths and Path(p).is_file() and not _same_file(p, path)]
    if not others:
        raise ValueError("it's the last copy left in its duplicate group")
    if kind == "exact" and mi._sha256(path) != mi._sha256(others[0]):
        raise ValueError(f"no longer identical to {Path(others[0]).name}")


def _never_kept_raw(path):
    edit = mi.kept_raw(path)
    if edit:
        raise ValueError(f"it's the RAW of {Path(edit).name}, which you renamed or edited; it's never removed from here")


def do_action(action, paths, dest, groups=(), kind=None):
    db = mi.open_db()
    done, failed = [], []
    group_of = {p: g for g in groups for p in g}
    asked = set(paths)
    room = {}  # drive -> bytes the bin can still take safely
    for path in paths:
        src = Path(path)
        try:
            if action == "recycle":
                _never_kept_raw(path)
                if path in group_of:
                    _last_copy_check(path, group_of[path], asked, kind)
                drive = desktop.bin_key(src)
                if drive not in room:
                    room[drive] = desktop.bin_room(src)
                size = src.stat().st_size
                if size > room[drive]:
                    raise ValueError(f"the {desktop.bin_name()} is too full (or off) to keep it; empty it or use Move to _review")
                desktop.trash(src)
                room[drive] -= size
                for table in ("photos", "errors", "faces", "videos", "video_frames"):
                    db.execute(f"DELETE FROM {table} WHERE path = ?", (path,))
            elif action == "review":
                _never_kept_raw(path)
                if in_review(path):
                    raise ValueError("already in _review")
                loc = mi.location_of(src)
                if loc is None:
                    raise ValueError("not inside an indexed location")
                _move(db, src, loc / REVIEW / src.relative_to(loc))
            elif action == "restore":
                if not in_review(path):
                    raise ValueError("not in _review")
                loc = mi.location_of(src)
                _move(db, src, loc / src.relative_to(loc / REVIEW))
                _tidy(src.parent)
            elif action == "export":
                folder = Path(dest or EXPORT_DIR)
                folder.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, _unique(folder, src.name))
            elif action == "reveal":
                desktop.reveal(src)
            db.commit()
            done.append(path)
        except Exception as e:
            db.rollback()
            failed.append({"path": path, "error": str(e)})
    if action in ("recycle", "review", "restore"):
        _dupes.clear()
    return {"done": done, "failed": failed}


def _raw_twin(path):
    p = Path(path)
    for ext in mi.RAW_EXTS:
        for e in (ext, ext.upper()):
            twin = p.with_suffix(e)
            if twin != p and twin.is_file():
                return str(twin)
    return path


async def action(request):
    body = await request.json()
    act, paths = body.get("action"), body.get("paths") or []
    if act not in ("recycle", "review", "restore", "export", "reveal", "edit", "play"):
        return JSONResponse({"error": "unknown action"}, 400)
    known = known_paths(paths)
    if act == "play":  # a video in the system's own player (whatever app opens that kind of file)
        done = [p for p in paths if p in known and is_video(p)]
        for p in done:
            desktop.open_path(p)
        return JSONResponse({"done": done, "failed": []})
    if act == "edit":  # open in the photo editor; a JPEG with a RAW twin beside it opens the RAW
        targets = list(dict.fromkeys(_raw_twin(p) for p in paths if p in known))  # a JPEG and its RAW: one
        if targets:
            await run_sync(open_with, targets, "editor")
        return JSONResponse({"done": targets, "failed": [], "editor": (editor() or {}).get("name")})
    unknown = [{"path": p, "error": "not in the index"} for p in paths if p not in known]
    groups = [g for g in body.get("groups") or [] if isinstance(g, list) and all(isinstance(p, str) for p in g)]
    result = await run_sync(do_action, act, [p for p in paths if p in known], body.get("dest"), groups, body.get("kind"))
    result["failed"] += unknown
    return JSONResponse(result)


async def disk_error(request, e):
    """Any request that failed because the disk is full says so on the page (a pick that couldn't be saved, say)."""
    if not mi.disk_full(e):
        raise e
    return safe_headers(JSONResponse({"error": str(e) if isinstance(e, mi.DiskFull) else
                         f"{desktop.disk_name(mi.DATA, True)} is full, so that couldn't be saved. Free up some space, then try again."}, 507))


async def download_error(request, e):
    return safe_headers(JSONResponse({"error": str(e)}, 502))


async def library_error(request, e):
    return safe_headers(JSONResponse({"error": str(e)}, 409))


app = Starlette(exception_handlers={mi.LibraryProblem: library_error, mi.DiskFull: disk_error, OSError: disk_error, sqlite3.OperationalError: disk_error,
                                    mi.DownloadFailed: download_error}, routes=[
    Route("/", endpoint(page)),
    Route("/api/config", endpoint(config)),
    Route("/api/search", endpoint(search)),
    Route("/api/similar", endpoint(similar)),
    Route("/api/duplicates", endpoint(duplicates)),
    Route("/api/blurry", endpoint(blurry)),
    Route("/api/unreadable", endpoint(unreadable)),
    Route("/api/review", endpoint(review)),
    Route("/thumb", endpoint(thumb)),
    Route("/video", endpoint(video)),
    Route("/api/videoprep", endpoint(videoprep)),
    Route("/api/locations", endpoint(locations)),
    Route("/api/location", endpoint(change_location), methods=["POST"]),
    Route("/face", endpoint(face)),
    Route("/api/people", endpoint(people)),
    Route("/api/names", endpoint(names)),
    Route("/api/status", endpoint(status)),
    Route("/api/activity", endpoint(activity)),
    Route("/api/index", endpoint(start_index), methods=["POST"]),
    Route("/api/person", endpoint(person)),
    Route("/api/info", endpoint(info)),
    Route("/api/composition", endpoint(composition_view)),
    Route("/api/focal35", endpoint(focal35_view)),
    Route("/api/name", endpoint(name), methods=["POST"]),
    Route("/api/notperson", endpoint(notperson), methods=["POST"]),
    Route("/api/rename", endpoint(rename), methods=["POST"]),
    Route("/api/action", endpoint(action), methods=["POST"]),
    Route("/api/shoot", endpoint(shoot)),
    Route("/api/cull", endpoint(cull), methods=["POST"]),
    Route("/api/mark", endpoint(mark), methods=["POST"]),
    Route("/api/selects", endpoint(selects), methods=["POST"]),
    Route("/api/choose", endpoint(choose), methods=["POST"]),
    Route("/focus", endpoint(focus)),
    Route("/api/deletes", endpoint(deletes), methods=["POST"]),
    Route("/api/openfile", endpoint(open_file), methods=["POST"]),
    Route("/api/cards", endpoint(cards), methods=["GET", "POST"]),
    Route("/api/import", endpoint(card_import), methods=["GET", "POST"]),
    Route("/api/shootkind", endpoint(shoot_kind), methods=["POST"]),
    Route("/api/editors", endpoint(editors), methods=["GET", "POST"]),
    Route("/api/openselects", endpoint(open_selects), methods=["POST"]),
    Route("/api/cullperson", endpoint(cull_person), methods=["POST"]),
    Route("/api/ignored", endpoint(ignored)),
    Route("/api/ignore", endpoint(ignore), methods=["POST"]),
    Route("/api/unignore", endpoint(unignore), methods=["POST"]),
    Route("/api/version", endpoint(version)),
    Route("/api/checkupdate", endpoint(check_update)),
    Route("/api/update", endpoint(update), methods=["POST"]),
    Route("/api/update-seen", endpoint(update_seen), methods=["POST"]),
    Route("/api/restart", endpoint(restart), methods=["POST"]),
    Route("/api/settings", endpoint(app_settings_view), methods=["GET", "POST"]),
    Route("/api/backup", endpoint(backup), methods=["POST"]),
    Route("/api/export", endpoint(export), methods=["POST"]),
    Route("/api/lenses", endpoint(lenses)),
    Route("/docs/{name}", endpoint(doc)),
    Route("/api/ping", endpoint(ping)),
    Route("/api/migrate", endpoint(migrate), methods=["GET", "POST"]),
    Route("/api/move-data", endpoint(move_data), methods=["GET", "POST"]),
    Route("/api/quit", endpoint(quit_app), methods=["POST"]),
    Route("/favicon.ico", endpoint(favicon)),
    Route("/fonts/{name}", endpoint(font)),
])


def already_running():
    import socket

    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", PORT)) == 0


def port_problem():
    """Why GoodGlass can't start on its port, in plain words. None if the port is free, "" if this same copy has it."""
    there = desktop.who_answers(PORT)
    if there is None:
        return None
    if there.get("app") != "media-index":
        return (f"Another program is using the address {desktop.APP_NAME} needs (port {PORT}). Close that program, or restart "
                f"the computer, then open {desktop.APP_NAME} again.")
    if there.get("library", desktop.data_id()) != desktop.data_id():  # (a version before 2.0.1 doesn't say which)
        return (f"{desktop.APP_NAME} is already open with a different library, perhaps for someone else signed in to this "
                f"computer. Quit it there, then open {desktop.APP_NAME} again.")
    return ""


def open_window(url):
    """Its own window (Edge or Chrome in app mode: no tabs or address bar), else a browser tab."""
    desktop.open_window(url)


def stop_when_closed(ticks=20, tick=30):
    """The window asks for index status every 30 s (once a minute when minimised). Once nothing has asked for `ticks`
    ticks (10 minutes) the window is gone, so stop, unless an index run or an update is going. Ticks, not the clock:
    while the computer sleeps the clock moves on but nothing can ask."""
    while True:
        time.sleep(tick)
        _seen["ticks"] += 1
        if _seen["ticks"] > ticks and not mi.index_running() and not _seen["updating"]:
            os._exit(0)


if __name__ == "__main__":
    if desktop.DATA_MISSING:  # moved to a drive that isn't connected: say so rather than start on an empty library
        desktop.tell(desktop.APP_NAME, desktop.data_missing_message())
        sys.exit(desktop.data_missing_message())
    if desktop.moved_to():  # this old copy's library was copied into GoodGlass: two copies mustn't share one library
        if not desktop.open_installed_app():
            desktop.tell(desktop.APP_NAME, f"Your library has moved to {desktop.APP_NAME}, but {desktop.APP_NAME} isn't "
                         "installed here. Install it, or set MEDIA_INDEX_DATA to use this copy for development.")
        sys.exit(f"Your library has moved to {desktop.APP_NAME} ({desktop.moved_to()}); opened {desktop.APP_NAME} instead.")
    if desktop.data_moving():  # a star given now would be left behind in the old folder
        desktop.tell(desktop.APP_NAME, desktop.data_moving_message())
        sys.exit(desktop.data_moving_message())
    if sys.stdout is None:  # pythonw: no console, so keep what would have been printed in a log
        sys.stdout = sys.stderr = open(mi.DATA / "webui-log.txt", "w", encoding="utf-8", buffering=1)  # this run only
    url = f"http://localhost:{PORT}"
    if "--restarted" in sys.argv:  # after an update: wait for the old copy to let go of the port
        for _ in range(50):
            if not already_running():
                break
            time.sleep(0.2)
    problem = port_problem()
    if problem:
        desktop.tell(desktop.APP_NAME, problem)
        sys.exit(problem)
    if problem is not None:  # the shortcut, with the app already going: just show it
        if "--open" in sys.argv:
            open_window(url)
        sys.exit()
    try:
        mi.open_db().close()
    except mi.LibraryProblem as e:  # a newer version's library, say
        desktop.tell(desktop.APP_NAME, str(e))
        sys.exit(str(e))
    if "--open" in sys.argv:
        threading.Timer(1.5, open_window, [url]).start()
    if "--open" in sys.argv or "--restarted" in sys.argv:
        threading.Thread(target=stop_when_closed, daemon=True).start()
    if library_on() and not mi.model_missing():  # first search is instant (Cull alone never needs the search model loaded)
        threading.Thread(target=lambda: _search("warm up", 1, None), daemon=True).start()
    if app_settings()["mcp"]:
        threading.Thread(target=_start_mcp_if_free, daemon=True).start()
    RUNNING = VERSION if desktop.INSTALLED else _running_commit()
    print(f"{desktop.APP_NAME} {VERSION}: {url}", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
