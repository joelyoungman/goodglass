"""Checks what the page says when there isn't room for the image model, when the disk fills or the internet drops during
a run, and while the model downloads; and that an interrupted download carries on. Uses a scratch data folder, made-up
photos, a made-up amount of free space and a small made-up model from a server in here: nothing comes from the internet,
and the real library is never touched:

  <venv python> tests/disk_space_check.py [--serve <low | downloading | stalled | full | cloud>]

--serve leaves the app running in that state, to look at in a browser.
"""
import errno
import hashlib
import http.server
import json
import os
import random
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace

SCRATCH = Path(tempfile.mkdtemp(prefix="goodglass-disk-check-")).resolve()  # a Mac's temp folder is behind a link
FILE = random.Random(1).randbytes(4_000_123)  # stands in for model.safetensors
SYNC = 1 << 18


class ModelServer(http.server.BaseHTTPRequestHandler):
    """Hugging Face, as far as one file goes: redirects to a second address, which answers ranges. "plan" says what goes
    wrong with each request in turn; with nothing left in it, all goes well."""
    plan, asked = [], []

    def do_GET(self):
        if not self.path.startswith("/cdn"):
            if f"/resolve/{mi.MODEL_REVISION}/model.safetensors" not in self.path:
                return self.send_error(404)  # huggingface_hub asks for other things too
            self.send_response(302)
            self.send_header("Location", "/cdn")
            self.send_header("Content-Length", "0")
            return self.end_headers()
        how = self.plan.pop(0) if self.plan else {}
        start = int(self.headers["Range"][len("bytes="):-1])
        self.asked.append(start)
        self.close_connection = True
        if how.get("status"):
            return self.send_error(how["status"])
        if how.get("page"):  # a Wi-Fi sign-in page
            self.send_response(200)
            self.send_header("Content-Length", "5")
            self.end_headers()
            return self.wfile.write(b"hello")
        start = how.get("start", start)
        if how.get("whole"):  # ignores the range
            start = 0
            self.send_response(200)
        else:
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(FILE) - 1}/{len(FILE)}")
        self.send_header("Content-Length", str(len(FILE) - start))
        self.end_headers()
        body = FILE[start:][:how.get("drop", len(FILE))]
        try:
            for i in range(0, len(body), 100_000):
                self.wfile.write(body[i:i + 100_000])
                time.sleep(how.get("slow", 0))
            time.sleep(how.get("hang", 0))
        except OSError:
            pass  # the app was stopped

    def log_message(self, *args):
        pass


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ModelServer)
server.daemon_threads = True
threading.Thread(target=server.serve_forever, daemon=True).start()
with socket.socket() as s:  # any free port, so a GoodGlass that's running is left alone
    s.bind(("127.0.0.1", 0))
    PORT = s.getsockname()[1]
os.environ.update(MEDIA_INDEX_DATA=str(SCRATCH / "data"), HF_HOME=str(SCRATCH / "data" / "image-model"), MEDIA_INDEX_PORT=str(PORT),
                  MEDIA_LIBRARY="", HF_ENDPOINT=f"http://127.0.0.1:{server.server_port}", HF_HUB_OFFLINE="0", NO_PROXY="127.0.0.1")
(SCRATCH / "data").mkdir()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import desktop  # noqa: E402
import mediaindex as mi  # noqa: E402
import webui  # noqa: E402

assert desktop.inside(mi.DB_PATH, SCRATCH) and desktop.inside(desktop.HF_HOME, SCRATCH), "not the scratch folders"
mi.MODEL_FILE_BYTES, mi.MODEL_SHA256, mi.MODEL_SYNC = len(FILE), hashlib.sha256(FILE).hexdigest(), SYNC
GB = 1e9
free = {"bytes": 500 * GB}
desktop.free_space = lambda path: free["bytes"]

# The indexer as the app starts it, with one thing made to go wrong
INDEXER = r"""
import errno, os, sqlite3, sys, time
sys.path.insert(0, os.environ["CHECK_APP"])
import numpy as np
import desktop, mediaindex as mi
mode = os.environ["CHECK_MODE"]
desktop.free_space = lambda path: 500e9
mi.MODEL_FILE_BYTES, mi.MODEL_SHA256, mi.MODEL_SYNC = int(os.environ["CHECK_SIZE"]), os.environ["CHECK_SHA"], 1 << 18
real_run = mi.run_index
def run_index(a):
    if mode == "offline": mi.DOWNLOAD_PATIENCE = 2
    real_run(a)
mi.run_index = run_index
if mode == "download-full":
    def fsync(fd): raise OSError(errno.ENOSPC, "No space left on device")
    mi.os = type("os", (), {**vars(os), "fsync": staticmethod(fsync)})
if mode in ("downloading", "stalled", "offline", "download-full", "resume"):
    def embed(images):  # the download, without the model itself
        mi.download_model(); os._exit(0)
    mi.embed_images = embed
if mode == "index-full":  # a real "database or disk is full" from SQLite, part-way through the photos
    mi.BATCH = 2
    mi.embed_images = lambda images: np.ones((len(images), 200000), np.float32)
    real = mi.open_db
    def open_db():
        db = real(); n = db.execute("PRAGMA page_count").fetchone()[0]
        db.execute(f"PRAGMA max_page_count = {n + 350}"); return db
    mi.open_db = open_db
if mode == "log-full":
    class Full:
        def write(self, s): raise OSError(errno.ENOSPC, "No space left on device")
        def flush(self): pass
    sys.stdout = sys.stderr = Full()
if mode == "crash": os._exit(7)
sys.argv = ["mediaindex.py", *sys.argv[1:]]
mi.main()
"""
started = []
popen = subprocess.Popen


def fake_popen(args, **kw):
    if len(args) > 2 and str(args[2]).endswith("mediaindex.py"):
        started.append(args)
        args = [args[0], "-u", "-c", INDEXER, *args[3:]]
        kw["env"] = {**os.environ, "CHECK_APP": str(mi.ROOT), "CHECK_MODE": mode["now"],
                     "CHECK_SIZE": str(len(FILE)), "CHECK_SHA": mi.MODEL_SHA256}
    return popen(args, **kw)


mode = {"now": ""}
webui.subprocess.Popen = fake_popen


def api(path, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "X-Media-Index": "1"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        return {"code": e.code, **json.load(e)}


def make_shoot(name, n=8):
    import numpy as np
    from PIL import Image

    folder = SCRATCH / name
    folder.mkdir()
    for i in range(n):
        Image.fromarray(np.random.default_rng(i).integers(0, 255, (120, 160, 3), np.uint8)).save(folder / f"{i}.jpg")
    return str(folder)


def model_file():
    return desktop.HF_HOME / "hub" / ("models--" + mi.MODEL_ID.replace("/", "--")) / "snapshots" / mi.MODEL_REVISION / "model.safetensors"


def have_model(yes):
    f = model_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"") if yes else f.unlink(missing_ok=True)


def run(how, folder):
    """Open a shoot with the run made to fail this way; (status, shoot) once it has."""
    mode["now"] = how
    r = api("/api/cull", {"folder": folder})
    assert r.get("indexing"), r
    webui._index["proc"].wait(120)
    return api("/api/status"), api("/api/shoot?folder=" + urllib.parse.quote(folder))


def fetch(*plan, partial=None, patience=60):
    """Download the model in this process with these things going wrong. (What it said when it failed or None, where
    each request started, the seconds it would have waited.)"""
    ModelServer.plan[:], ModelServer.asked[:], pauses = plan, [], []
    if partial is not None:
        mi._partial_model().parent.mkdir(parents=True, exist_ok=True)
        mi._partial_model().write_bytes(partial)
    mi.time = SimpleNamespace(**{**vars(time), "sleep": pauses.append})
    mi.DOWNLOAD_PATIENCE = patience
    try:
        mi.download_model()
        said = None
    except (mi.DownloadFailed, mi.DiskFull) as e:
        said = str(e)
    finally:
        mi.time = time
    return said, list(ModelServer.asked), pauses


def check_resume():
    from huggingface_hub import hf_hub_download

    partial = mi._partial_model()

    def whole():
        assert model_file().read_bytes() == FILE and not partial.exists() and not mi.model_missing()
        # where Hugging Face itself looks
        assert Path(hf_hub_download(mi.MODEL_ID, "model.safetensors", revision=mi.MODEL_REVISION, local_files_only=True)) == model_file()
        model_file().unlink()

    # every way a connection goes wrong, one after another: it asks only for what's missing
    said, asked, pauses = fetch({"drop": 1_000_000}, {"status": 503}, {"page": True}, {"start": 7}, {"drop": 500_000}, {"whole": True, "drop": 2_000_000}, {})
    print("drops: asked from", asked, "waited", pauses)
    assert said is None and asked == [0, 1_000_000, 1_000_000, 1_000_000, 1_000_000, 1_500_000, 2_000_000], (said, asked)
    assert pauses == [1, 2, 4, 8, 1, 1]
    whole()

    # gives up after long enough without a byte, keeps what's here, and the next start carries on from the last sync
    said, asked, pauses = fetch({"drop": 1_000_000}, *[{"status": 503}] * 50)
    print("gave up:", said)
    assert "is kept, and it carries on from there" in said and "503" in said and 60 <= sum(pauses) < 120
    assert partial.stat().st_size == 1_000_000 == mi.model_downloaded() and mi.model_missing()
    free["bytes"] = mi.MODEL_BYTES + mi.MODEL_MARGIN - 1_000_000  # what's here counts towards the space
    assert mi.model_space_problem() is None
    free["bytes"] -= 1
    assert "already here" in mi.model_space_problem()
    assert "already here" in fetch()[0] and partial.stat().st_size == 1_000_000
    free["bytes"] = 500 * GB
    note = api("/api/status")["model_note"]
    print("start screen:", note)
    assert "carries on from there" in note
    said, asked, _ = fetch()
    assert said is None and asked == [1_000_000 // SYNC * SYNC], (said, asked)
    whole()

    # a power cut can leave rubbish after the last sync: that bit is fetched again
    said, asked, _ = fetch(partial=FILE[:3 * SYNC] + bytes(1000))
    assert said is None and asked == [3 * SYNC]
    whole()
    # whole already, but stopped before it was checked: nothing to fetch
    said, asked, _ = fetch(partial=FILE)
    assert said is None and asked == []
    whole()
    # damaged: never put in place, and the next try starts again
    for bad in (b"\0" * SYNC, b"\0" * len(FILE)):
        said, _, _ = fetch(partial=bad)
        assert "damaged" in said and not partial.exists() and mi.model_missing(), said
    print("damaged:", said)
    # no point in waiting when the file isn't there at all
    said, asked, pauses = fetch({"status": 404})
    assert "404" in said and not pauses

    # only one at a time: a search says how far the other one is; an index run waits for it
    partial.write_bytes(FILE[:SYNC])
    with open(partial.with_suffix(".lock"), "a+") as lock:
        assert desktop.try_lock(lock)
        said, asked, _ = fetch()
        print("two at once:", said)
        assert "still downloading" in said and not asked and partial.exists()
        mi.DOWNLOAD_PATIENCE = 3600
        waiter = threading.Thread(target=mi.download_model)
        ModelServer.asked.clear()
        waiter.start()
        time.sleep(1.5)
        assert waiter.is_alive() and not ModelServer.asked
        desktop.unlock(lock)
    waiter.join(30)
    assert ModelServer.asked == [SYNC]
    whole()

    # an older version's leftovers go; our partial file stays until the model is here some other way
    old = partial.with_name("abc.1234.incomplete")
    old.write_bytes(b"x")
    partial.write_bytes(b"x")
    mi.clear_partial_downloads()
    assert old.exists() and partial.exists()  # the first was just written: may still be going
    os.utime(old, (1, 1))
    mi.clear_partial_downloads()
    assert not old.exists() and partial.exists()
    have_model(True)
    mi.clear_partial_downloads()
    assert not partial.exists()
    have_model(False)


def check():
    check_resume()
    shoot = make_shoot("Wedding")

    # 1. no room for the download: nothing starts, and the page gets the figures
    free["bytes"] = 3 * GB
    r = api("/api/cull", {"folder": shoot})
    print("no room:", r)
    assert r["code"] == 507 and not started
    assert desktop.gb(3 * GB) in r["error"] and desktop.gb(mi.MODEL_BYTES + mi.MODEL_MARGIN) in r["error"], r
    assert api("/api/index", {"folder": shoot})["code"] == 507 and not started
    assert api("/api/status")["model_note"] == r["error"]
    assert api("/api/shoot?folder=" + urllib.parse.quote(shoot))["problem"] == r["error"]
    free["bytes"] = mi.MODEL_BYTES + mi.MODEL_MARGIN - 1
    assert mi.model_space_problem()
    free["bytes"] += 1
    assert mi.model_space_problem() is None

    # 2. room: the start screen mentions the download, only while the model is missing (and then low space is no bar)
    note = api("/api/status")["model_note"]
    print("start screen:", note)
    assert "one-off" in note and desktop.gb(mi.MODEL_BYTES) in note
    have_model(True)
    free["bytes"] = 1 * GB
    assert api("/api/status")["model_note"] is None and mi.model_space_problem() is None
    have_model(False)
    free["bytes"] = 500 * GB

    # 3. the disk fills, the internet drops, or the run just dies: the page says which, and the next good run clears it
    for how, words in (("download-full", "filled up while the image model was downloading"), ("offline", "internet connection may have dropped"),
                       ("log-full", "is full"), ("crash", "code 7")):
        have_model(how in ("log-full", "crash"))
        ModelServer.plan[:] = [{"drop": 700_000}] + [{"status": 503}] * 50 if how == "offline" else []
        st, sh = run(how, shoot)
        print(f"{how}:", st["failed"])
        assert words in st["failed"] and sh["problem"] == st["failed"] and sh["unindexed"] == 8, (st, sh)
    st, sh = run("index-full", shoot)
    print("index-full:", st["failed"], "| read:", 8 - sh["unindexed"])
    assert "is full" in st["failed"] and sh["problem"] == st["failed"], st
    assert 0 < sh["unindexed"] < 8, sh["unindexed"]  # what was read is kept
    # photos read before can still be culled when there's no room for the model
    have_model(False)
    free["bytes"] = 1 * GB
    r = api("/api/cull", {"folder": shoot})
    assert r.get("folder") and not r["indexing"], r
    free["bytes"] = 500 * GB

    # 4. while it downloads: how far, how fast, how long; and why when nothing arrives
    other = make_shoot("Party", 3)
    mi._partial_model().unlink(missing_ok=True)
    ModelServer.plan[:] = [{"drop": 1_100_000, "slow": 0.4, "hang": 600}]
    mode["now"] = "downloading"
    assert api("/api/cull", {"folder": other})["indexing"]
    for _ in range(100):
        p = api("/api/shoot?folder=" + urllib.parse.quote(other))["progress"] or {}
        if p.get("done", 0) >= 500_000 or webui._index["proc"].poll() is not None:
            break
        time.sleep(0.2)
    print("downloading:", p["text"])
    assert f"{100 * p['done'] // len(FILE)}%" in p["text"] and "carries on from here" in p["text"] and "Mbps" in p["text"] and "left" in p["text"], p
    assert api("/api/status")["progress"].startswith("Downloading the image model")
    waits = api("/api/shoot?folder=" + urllib.parse.quote(shoot))
    assert waits["waiting"] and waits["problem"] is None, waits
    old = time.time() - 300
    os.utime(webui.INDEX_LOG, (old, old))
    said = webui._index_steps()["text"]
    print("stalled:", said)
    assert "nothing has arrived for 5 min" in said
    # stopped part-way (Quit does this), what's here is kept, and the next run carries on from it
    webui._stop_index(webui._index["proc"])
    webui._index["proc"] = None
    for _ in range(100):  # Windows lets go of a stopped program's lock a moment after it's gone
        if not mi.index_running():
            break
        time.sleep(0.1)
    kept = mi.model_downloaded()
    assert kept >= 500_000 and mi.model_missing(), kept
    ModelServer.asked.clear()
    mode["now"] = "resume"
    assert api("/api/cull", {"folder": other})["indexing"]
    assert webui._index["proc"].wait(120) == 0
    print("stopped at", kept, "carried on from", ModelServer.asked)
    assert ModelServer.asked == [kept // SYNC * SYNC] and model_file().read_bytes() == FILE
    have_model(False)

    # 5. other quiet stretches
    webui.INDEX_LOG.write_text("10 photos to process (10 need embeddings)\nLoading the image model...\n")
    assert "Getting the image model ready" in webui._index_steps()["text"]
    webui.INDEX_LOG.write_text("10 photos to process (10 need embeddings)\n  4/10  1.0 photos/s\n")
    assert "text" not in webui._index_steps()
    os.utime(webui.INDEX_LOG, (old, old))
    assert "no news for 5 min" in webui._index_steps()["text"]
    # photos only in the cloud are counted, explained and never read (Windows' own "offline" mark stands in for Drive's)
    if desktop.IS_WIN:
        import ctypes

        cloud = make_shoot("Cloud", 4)
        files = sorted(Path(cloud).iterdir())
        for f in files[:3]:
            assert ctypes.windll.kernel32.SetFileAttributesW(str(f), 0x1000)
        mi.add_shoot(Path(cloud))
        n, online = webui._unindexed(cloud)
        assert (n, online["count"]) == (1, 3) and online["bytes"] == sum(f.stat().st_size for f in files[:3])
        ctypes.windll.kernel32.SetFileAttributesW(str(files[3]), 0x1000)
        runs = len(started)
        have_model(False)
        r = api("/api/cull", {"folder": cloud})
        sh = api("/api/shoot?folder=" + urllib.parse.quote(cloud))
        print("cloud:", sh["online"])
        assert not r["indexing"] and len(started) == runs and sh["unindexed"] == 0 and sh["online"].startswith("4 files"), (r, sh)
        assert webui._would_download(files[0])
        free["bytes"] = 3 * GB
        said = webui._online_words({"count": 400, "bytes": 9 * GB}, cloud)
        print("cloud, no room:", said)
        assert "isn't room" in said and desktop.gb(9 * GB) in said
        free["bytes"] = 500 * GB

    # 6. anything else that can't be saved says so
    real = mi.add_shoot
    mi.add_shoot = lambda p: (_ for _ in ()).throw(OSError(28, "No space left on device"))
    r = api("/api/cull", {"folder": make_shoot("Third", 1)})
    mi.add_shoot = real
    assert r["code"] == 507 and "couldn't be saved" in r["error"], r
    print("disk space: all good")


def serve(state):
    shoot = make_shoot("Wedding")
    if state == "cloud":
        import ctypes

        for f in Path(shoot).iterdir():
            ctypes.windll.kernel32.SetFileAttributesW(str(f), 0x1000)
        api("/api/cull", {"folder": shoot})
    elif state == "low":
        free["bytes"] = 3 * GB
    elif state == "full":
        have_model(True)
        run("index-full", shoot)
    else:
        ModelServer.plan[:] = [{"drop": 1_100_000, "slow": 0.4, "hang": 86400}]
        mode["now"] = state
        api("/api/cull", {"folder": shoot})
        if state == "stalled":
            time.sleep(8)
            t = time.time() - 300
            os.utime(webui.INDEX_LOG, (t, t))
    print(f"http://localhost:{PORT}/?view=cull  shoot: {shoot}", flush=True)
    while True:
        time.sleep(60)


if __name__ == "__main__":
    import uvicorn

    threading.Thread(target=lambda: uvicorn.run(webui.app, host="127.0.0.1", port=PORT, log_level="warning"), daemon=True).start()
    for _ in range(100):
        if webui.already_running():
            break
        time.sleep(0.1)
    try:
        serve(sys.argv[2]) if sys.argv[1:2] == ["--serve"] else check()
    finally:
        proc = webui._index["proc"]
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait(10)
        import shutil

        shutil.rmtree(SCRATCH, ignore_errors=True)
