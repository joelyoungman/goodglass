"""Checks the app around the library: updates, moving the data, ports, links from other websites, settings and missing tools.
Scratch folders, free ports and a pretend GitHub in here: nothing is downloaded or installed, and the real library, the
installed app and its ports are never touched.

  <venv python> tests/app_check.py
"""
import asyncio
import base64
import hashlib
import http.server
import json
import os
import re
import shutil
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

if __name__ == "__main__" and len(sys.argv) < 2:  # the checks run in a second process: Windows can't delete a database that's open
    folder = tempfile.mkdtemp(prefix="goodglass-app-check-")
    code = subprocess.run([sys.executable, __file__, folder]).returncode
    shutil.rmtree(folder, ignore_errors=True)
    sys.exit(code)
SCRATCH = Path(sys.argv[1] if __name__ == "__main__" else tempfile.mkdtemp(prefix="goodglass-app-check-")).resolve()
ROOT = Path(__file__).resolve().parent.parent
DATA, HOME = SCRATCH / "data", SCRATCH / "home"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


PORT, MCP_PORT = free_port(), free_port()
os.environ.update(MEDIA_INDEX_DATA=str(DATA), HF_HOME=str(DATA / "image-model"), MEDIA_INDEX_PORT=str(PORT),
                  MEDIA_INDEX_MCP_PORT=str(MCP_PORT), MEDIA_LIBRARY="", HF_HUB_OFFLINE="1", NO_PROXY="127.0.0.1,localhost")
os.environ.pop("MEDIA_INDEX_HF_HOME", None)
DATA.mkdir()
HOME.mkdir()
tempfile.tempdir = str(SCRATCH)  # the pretend updates' downloads too
sys.path.insert(0, str(ROOT))
import desktop  # noqa: E402

desktop.install_home = lambda: HOME  # never the GoodGlass installed on this computer
desktop.tell = lambda title, message: print("box:", message)
import mediaindex as mi  # noqa: E402
import movedata  # noqa: E402
import webui  # noqa: E402

assert desktop.inside(mi.DB_PATH, SCRATCH) and desktop.inside(desktop.HF_HOME, SCRATCH), "not the scratch folders"


class swap:
    """with swap(thing, name=value): put back afterwards."""

    def __init__(self, thing, **new):
        self.thing, self.new = thing, new

    def __enter__(self):
        self.old = {k: getattr(self.thing, k) for k in self.new}
        for k, v in self.new.items():
            setattr(self.thing, k, v)

    def __exit__(self, *exc):
        for k, v in self.old.items():
            setattr(self.thing, k, v)


def api(path, body=None, port=PORT, headers=None, timeout=60):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=None if body is None else json.dumps(body).encode(),
                                 headers=headers or {"Content-Type": "application/json", "X-Media-Index": "1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        return {"code": e.code, **json.load(e)}


def wait_for(what, test, seconds=60):
    end = time.time() + seconds
    while time.time() < end:
        got = test()
        if got:
            return got
        time.sleep(0.1)
    raise AssertionError(f"{what} (waited {seconds} s)")


def raises(kind, fn, *args, **kw):
    try:
        fn(*args, **kw)
    except kind as e:
        return str(e)
    raise AssertionError(f"{fn} didn't raise {kind}")


class Handler(http.server.BaseHTTPRequestHandler):
    """Answers with whatever `pages` has for a path: (status, body bytes, claimed length or None)."""

    def do_GET(self):
        self.server.asked.append(self.path)
        status, body, length = self.server.pages.get(self.path, (404, b"{}", None))
        self.send_response(status)
        self.send_header("Content-Length", str(length or len(body)))
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def log_message(self, *args):
        pass


def serve(port=0, **pages):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.pages, server.asked = pages, []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# ---------- 1. updates ----------

def check_updates():
    for repo, url in {"someone/goodglass": "https://api.github.com/repos/someone/goodglass/releases/latest",
                      "http://127.0.0.1:1234": "http://127.0.0.1:1234/releases/latest"}.items():
        with swap(webui, RELEASES=repo):
            assert webui._releases_url() == url
    for bad in ("http://127.0.0.1:80@elsewhere.example", "http://elsewhere.example:80"):  # only this computer may do without https
        with swap(webui, RELEASES=bad):
            assert webui._releases_url().startswith("https://api.github.com/")
            raises(RuntimeError, webui._https, bad + "/x")

    hub = serve()
    base = f"http://127.0.0.1:{hub.server_port}"
    setup = os.urandom(300_000)
    ran, installer = [], {"code": "import sys; sys.exit(3)"}

    def release(version="9.9.9", **asset):
        hub.pages["/releases/latest"] = (200, json.dumps({"tag_name": f"v{version}", "body": "- Better <b>things</b>", "assets": [
            {"name": webui.UPDATE_ASSET, "browser_download_url": f"{base}/setup", **asset}]}).encode(), None)

    def run(target):
        ran.append(target.read_bytes())
        return subprocess.Popen([sys.executable, "-c", installer["code"]])

    def press():
        return api("/api/update", {})

    with swap(desktop, INSTALLED=True), swap(webui, RELEASES=base, _run_installer=run):
        # the quiet check asks once a day; clicking always asks
        release()
        asked = lambda: hub.asked.count("/releases/latest")
        assert api("/api/checkupdate?quiet=1")["changes"] == ["Better <b>things</b>"] and asked() == 1
        assert api("/api/checkupdate?quiet=1")["latest"] == "9.9.9" and asked() == 1, "the quiet check asked GitHub again"
        assert api("/api/checkupdate")["changes"] and asked() == 2
        webui.save_settings(update_check={**webui.settings()["update_check"], "at": time.time() - 90_000})
        assert api("/api/checkupdate?quiet=1")["changes"] and asked() == 3, "a day later it should ask again"
        with swap(webui, VERSION="9.9.9"):
            assert not api("/api/checkupdate?quiet=1")["changes"], "still offers the version that's running"

        # a download that isn't what GitHub lists is never run
        hub.pages["/setup"] = (200, setup, None)
        release(size=len(setup) + 1)
        r = press()
        assert "cut short" in r["error"] and not ran, r
        release(size=len(setup), digest="sha256:" + "0" * 64)
        r = press()
        assert "damaged" in r["error"] and not ran, r
        hub.pages["/setup"] = (200, setup[:5000], len(setup))  # the connection drops; GitHub's size isn't known
        release()
        r = press()
        assert "cut short" in r["error"] and not ran, r
        # any failure leaves the button working
        hub.pages["/releases/latest"] = (200, b"<html>sign in to this Wi-Fi</html>", None)
        for _ in range(2):
            r = press()
            assert r["code"] == 409 and "already updating" not in r["error"], r
        assert api("/api/checkupdate")["code"] == 502

        # a good one is run. An installer that stops while this copy is still here: the reason, and another try
        hub.pages["/setup"] = (200, setup, None)
        release(size=len(setup), digest="sha256:" + hashlib.sha256(setup).hexdigest())
        real = webui._watch_installer
        with swap(webui, _watch_installer=lambda proc: real(proc, grace=0)):
            assert press()["updated"] and ran == [setup]
            said = wait_for("the failed installer went unnoticed", lambda: api("/api/version")["update_error"])
            assert "code 3" in said and not webui._seen["updating"], said
            release()  # no size or digest, as the test release answers
            installer["code"] = f"import sys; open({str(HOME / 'setup-failed.txt')!r}, 'w').write('the disk is full'); sys.exit(1)"
            assert press()["updated"] and len(ran) == 2
            said = wait_for("the installer's own reason wasn't used", lambda: api("/api/version")["update_error"])
            assert said == "the disk is full", said
        api("/api/update-seen", {})
        assert api("/api/version")["update_error"] is None and not (HOME / "setup-failed.txt").exists()
        # left by an installer that put the last version back and started it (PowerShell writes a BOM)
        (HOME / "setup-failed.txt").write_text("couldn't download the libraries", "utf-8-sig")
        assert api("/api/version")["update_error"] == "couldn't download the libraries"
        api("/api/update-seen", {})
        assert api("/api/version")["update_error"] is None
    hub.shutdown()
    print("updates: good")


# ---------- 2, 3, 4. moving the data ----------

def lock_holder(folder):
    """Another process that holds a data folder's move lock."""
    code = ("import sys, time; sys.path.insert(0, sys.argv[1]); import desktop; f = desktop.take_move_lock(sys.argv[2]); "
            "print('held', flush=True); time.sleep(600)")
    p = subprocess.Popen([sys.executable, "-c", code, str(ROOT), str(folder)], stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "held"
    return p


def check_move_lock():
    holder = lock_holder(DATA)
    try:
        assert desktop.data_moving()
        for script, args in (("webui.py", []), ("mcp_server.py", []), ("mcp_server.py", ["--http"])):
            code = ("import sys, runpy; sys.path.insert(0, '.'); import desktop; desktop.tell = lambda *a: None; "
                    "s = sys.argv[1]; sys.argv = sys.argv[1:]; runpy.run_path(s, run_name='__main__')")
            r = subprocess.run([sys.executable, "-c", code, script, *args], cwd=ROOT, capture_output=True, text=True, timeout=120,
                               stdin=subprocess.DEVNULL, env={**os.environ, "MEDIA_INDEX_PORT": str(free_port())})
            assert r.returncode and "moving its library" in r.stderr, (script, r.stderr[-500:])
    finally:
        holder.kill()
        holder.wait()
    assert not desktop.data_moving(), "a move that was cut off keeps the library shut"
    print("move lock: good")


def check_move():
    source, target = SCRATCH / "src", SCRATCH / "dst"
    source.mkdir()
    db = movedata.sqlite3.connect(source / movedata.migrate.DB)
    db.execute("CREATE TABLE marks (shot TEXT)")
    db.commit()
    real = movedata.migrate.copy_db

    def star_meanwhile(*args):
        counts = real(*args)
        db.execute("INSERT INTO marks VALUES ('a')")
        db.commit()
        return counts

    with swap(movedata.migrate, copy_db=star_meanwhile):
        said = raises(RuntimeError, movedata.move, source, target, lambda s: None)
    assert "changed the library" in said and not target.exists() and not (HOME / desktop.DATA_POINTER).exists(), said
    assert movedata.move(source, target, lambda s: None) == {"marks": 1}
    assert desktop.same_path(desktop.data_location(HOME), target) and not (source / desktop.MOVE_LOCK).exists()
    db.close()
    (HOME / desktop.DATA_POINTER).unlink()

    # where data can go: never in or around photos
    photos, shoot = SCRATCH / "Photos", SCRATCH / "old" / "Wedding"
    photos.mkdir()
    shoot.mkdir(parents=True)
    with swap(mi, locations=lambda: [photos], shoots=lambda: [shoot]), swap(movedata, movable=lambda: None):
        for to, why in ((photos / "GoodGlass data", "inside your photos"), (SCRATCH / "old" / "Wedding" / "x", "inside your photos")):
            problems = movedata.check(source, to)[0]
            assert problems and why in problems[0], (to, problems)
        assert movedata._photo_problems(SCRATCH / "old")
        assert not movedata.check(source, SCRATCH / "fine")[0]
        # removing the old copy: not while it holds a culled shoot; then only GoodGlass's own files
        old = SCRATCH / "old"
        for name in ("locations.json", "thumbs/ab/x.jpg", "image-model/hub/m.bin", "webui-settings.json", movedata.migrate.DB):
            (old / name).parent.mkdir(parents=True, exist_ok=True)
            (old / name).write_text("{}")
        with swap(movedata, last_result=lambda: {"ok": True, "from": str(old)}):
            said = raises(ValueError, movedata.remove_old, old)
            assert "holds photos" in said and (old / movedata.migrate.DB).exists(), said
            mi.shoots = lambda: []
            (shoot / "a.jpg").write_text("a photo")
            (old / "letter.txt").write_text("mine")
            assert movedata.remove_old(old) == []
            assert sorted(p.name for p in old.iterdir()) == ["Wedding", "letter.txt"] and (shoot / "a.jpg").exists()
            shutil.rmtree(shoot)
            (old / "letter.txt").unlink()
            (old / movedata.migrate.DB).write_text("")
            assert movedata.remove_old(old) == [] and not old.exists()
    (DATA / movedata.RESULT).unlink(missing_ok=True)
    print("moving data: good")


def check_whole_move():
    """An installed layout, moved from its own Settings: the app goes, comes back, and uses the new folder's image model."""
    home, port = SCRATCH / "installed", free_port()
    app, old, new = home / "app", home / "data", SCRATCH / "Élan Māori data"
    app.mkdir(parents=True)
    for p in ROOT.iterdir():
        if p.suffix in (".py", ".html", ".ico", ".npz", ".toml"):
            shutil.copy2(p, app / p.name)
    old.mkdir()
    (old / "webui-settings.json").write_text('{"library": false, "mcp": false}')
    model = Path("image-model", "hub", "models--" + mi.MODEL_ID.replace("/", "--"), "snapshots", mi.MODEL_REVISION, "model.safetensors")
    (old / model).parent.mkdir(parents=True)
    (old / model).write_text("pretend")
    env = {k: v for k, v in os.environ.items() if k not in ("MEDIA_INDEX_DATA", "HF_HOME", "MEDIA_INDEX_HF_HOME", "HF_HUB_OFFLINE")}
    env.update(MEDIA_INDEX_PORT=str(port), LOCALAPPDATA=str(SCRATCH / "local"), MEDIA_INDEX_RELEASES="http://127.0.0.1:9")
    log = open(SCRATCH / "installed.log", "w")
    first = subprocess.Popen([sys.executable, "webui.py"], cwd=app, env=env, stdout=log, stderr=log)

    def up():
        there = desktop.who_answers(port)
        return there and there.get("app") == "media-index" and there

    try:
        ping = wait_for("the app didn't start", up, 120)
        assert set(ping) == {"app", "version", "library"} and str(home) not in json.dumps(ping), ping
        assert api("/api/status", port=port)["model_note"] is None
        r = api("/api/move-data", {"to": str(new), "go": True}, port=port)
        assert r.get("started"), r
        wait_for("the old copy didn't stop", lambda: first.poll() is not None)
        wait_for("the app didn't come back", lambda: (up() or {}).get("library") not in (None, ping["library"]), 180)
        after = api("/api/move-data", port=port)
        assert after["last"].get("ok") and desktop.same_path(after["data"], new), after
        r = api("/api/move-data", {"remove_old": str(old)}, port=port)
        assert r == {"removed": True, "kept": False} and not old.exists(), (r, list(old.rglob("*")))
        assert api("/api/status", port=port)["model_note"] is None, "still using the image model in the old folder"
        assert (new / model).exists()
    finally:
        if up():
            api("/api/quit", {}, port=port)
            wait_for("the app didn't quit", lambda: not up())
        if first.poll() is None:
            first.kill()
        log.close()

    # an HF_HOME the user set is kept, and passed on
    code = "import desktop, os; print(os.environ['HF_HOME'])"
    mine = str(SCRATCH / "my models")
    for given, want in (({"HF_HOME": mine}, mine), ({}, str(new / "image-model")),
                        ({"HF_HOME": str(old), "MEDIA_INDEX_HF_HOME": str(old)}, str(new / "image-model"))):
        got = subprocess.run([sys.executable, "-X", "utf8", "-c", code], cwd=app, env={**env, **given}, capture_output=True,
                             encoding="utf-8").stdout.strip()
        assert got == want, (given, got)
    print("a whole move: good")


# ---------- 5, 6, 12. this computer ----------

def check_computer():
    import torch

    def broken(*args, **kw):
        raise RuntimeError("CUDA error: no kernel image is available for execution on the device")

    with swap(torch.cuda, is_available=lambda: True), swap(torch, ones=broken), swap(desktop, IS_MAC=False):
        desktop._cuda_works.cache_clear()
        assert desktop.torch_device()[0] == "cpu", "a card this PyTorch can't use should leave it to the processor"
    desktop._cuda_works.cache_clear()

    gb = 1024 ** 3
    mem = {"free": 11 * gb}

    def pick(mode):
        os.environ["MEDIA_INDEX_GPU"] = mode
        try:
            with swap(desktop, _cuda_works=lambda: True, IS_MAC=False), \
                    swap(torch.cuda, mem_get_info=lambda: (mem["free"], 12 * gb)):
                return desktop.torch_device()[0]
        finally:
            os.environ.pop("MEDIA_INDEX_GPU", None)

    assert pick("auto") == "cuda", "an idle card should be used"
    mem["free"] = 6 * gb  # half full: someone else's work
    assert pick("auto") == "cpu" and "busy" in desktop.gpu_note(), "a half-full card should be left alone"
    assert pick("gpu") == "cuda", "the override should use a busy card"
    mem["free"] = 11 * gb
    assert pick("cpu") == "cpu", "CPU only should never use the card"
    mem["free"] = 2 * gb
    assert pick("auto") == "cpu", "a card with under 3 GB free should be left alone"
    os.environ["MEDIA_INDEX_GPU"] = "nonsense"
    assert desktop.gpu_mode() == "auto"
    os.environ.pop("MEDIA_INDEX_GPU")
    print("graphics card choice: good")

    if desktop.IS_WIN:
        for name in (r"C:\Photos\José", r"C:\Photos\Māori 写真 Łódź"):
            real, asked = subprocess.run, []

            def picked(args, **kw):  # the same PowerShell call, with the dialog's answer in place of the dialog
                asked.append(args[-1])
                head = args[-1].split("Add-Type")[0]
                return real([*args[:-1], head + "$env:PICKED"], **{**kw, "env": {**kw["env"], "PICKED": name}})

            with swap(desktop.subprocess, run=picked):
                assert desktop.choose_folder() == name and desktop.choose_app()["path"] == name
            assert all("ShowDialog" in a for a in asked)

    exe = ".exe" if desktop.IS_WIN else ""
    for tool in ("ffmpeg", "ffprobe"):
        (HOME / "ffmpeg").mkdir(exist_ok=True)
        (HOME / "ffmpeg" / (tool + exe)).write_text("")
        assert desktop.tool(tool) == str(HOME / "ffmpeg" / (tool + exe))
    shutil.rmtree(HOME / "ffmpeg")
    print("this computer: good")


# ---------- 7. ports ----------

def check_ports():
    assert webui.port_problem() == "", "doesn't know its own copy"
    assert webui._mcp_there() is None
    page = json.dumps({"app": "media-index", "version": "2.0.1", "library": "someone else"}).encode()
    for pages, words in (({"/": (200, b"hello", None)}, "Another program"), ({"/api/ping": (200, b"[1]", None)}, "Another program"),
                         ({"/api/ping": (200, page, None)}, "different library")):
        other = serve(**{})
        other.pages = pages
        with swap(webui, PORT=other.server_port):
            assert words in webui.port_problem(), (pages, webui.port_problem())
        other.shutdown()
    closed = free_port()
    with swap(webui, PORT=closed):
        assert webui.port_problem() is None

    taken = serve(MCP_PORT)
    started = []
    with swap(webui.subprocess, Popen=lambda *a, **kw: started.append(a)):
        r = api("/api/settings", {"mcp": True})
    assert r["code"] == 409 and str(MCP_PORT) in r["error"] and not started, r
    assert not webui.app_settings()["mcp"] and not webui.mcp_running()
    taken.shutdown()
    taken.server_close()
    service = subprocess.Popen([sys.executable, "mcp_server.py", "--http"], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_for("the MCP service didn't start", webui.mcp_running, 90)
        with swap(desktop, data_id=lambda: "someone else"):
            assert webui._mcp_there() == "other"
        assert api("/ping", port=MCP_PORT, headers={"Host": "evil.example"})["code"] == 403
    finally:
        service.kill()
        service.wait()
    print("ports: good")


# ---------- 8. links from other websites ----------

def newer_library():
    raise mi.LibraryProblem("This library was last used by a newer version of GoodGlass")


def check_links():
    touched = []

    def watch(real):
        def look(p, *args, **kw):
            if "attacker" in str(p):
                touched.append(str(p))
                raise OSError("no such server")
            return real(p, *args, **kw)
        return look

    shoot = SCRATCH / "Job 12"
    shoot.mkdir()
    from PIL import Image

    Image.new("RGB", (40, 30)).save(shoot / "a.jpg")
    P = type(shoot)
    quote = urllib.parse.quote
    spellings = [r"\\attacker\s", "//attacker/s", r"\\attacker", r"\\?\UNC\attacker\s", ' "\\\\attacker\\s"']
    with swap(P, is_dir=watch(P.is_dir), is_file=watch(P.is_file), resolve=watch(P.resolve), stat=watch(P.stat), exists=watch(P.exists)), \
            swap(os, stat=watch(os.stat), scandir=watch(os.scandir)), \
            swap(os.path, isfile=watch(os.path.isfile), isdir=watch(os.path.isdir), realpath=watch(os.path.realpath)), \
            swap(mi, open_image=watch(mi.open_image)):
        for s in spellings if desktop.IS_WIN else []:
            for url in (f"/api/shoot?folder={quote(s)}", f"/api/similar?path={quote(s + chr(92) + 'x.jpg')}",
                        f"/api/similar?path={quote(str(shoot / 'a.jpg'))}&folder={quote(s)}", f"/api/search?q=x&folder={quote(s)}",
                        f"/api/blurry?folder={quote(s)}", f"/thumb?path={quote(s + chr(92) + 'x.mp4')}"):
                r = api(url)
                assert r["code"] == 400, (url, r)
            raises(ValueError, webui._shoot_folder, s)
            assert not webui.known_paths([s + r"\x.mp4"])
        for s in (str(SCRATCH / "attacker"), "attacker", r"C:\attacker"):  # a local one: not looked for either
            assert "isn't indexed yet" in api(f"/api/shoot?folder={quote(s)}")["error"]
        assert not touched, touched

        import mcp_server
        from mcp.server.mcpserver.exceptions import ToolError

        assert mcp_server.mcp.name == "goodglass"

        async def tool(name, **args):
            try:
                await mcp_server.mcp.call_tool(name, args)
            except ToolError as e:
                return str(e)

        assert "isn't in the index" in asyncio.run(tool("similar_photos", path=r"\\attacker\s\x.jpg"))
        if desktop.IS_WIN:
            assert "photo folders" in asyncio.run(tool("blurry_photos", folder=r"\\attacker\s"))
        assert not touched, touched
        holder = lock_holder(DATA)
        try:
            assert "moving its library" in asyncio.run(tool("index_status"))
        finally:
            holder.kill()
            holder.wait()
        with swap(mcp_server, _open_db=newer_library):
            assert "newer version" in asyncio.run(tool("index_status"))
        mi.open_db, mi.folder_path = mcp_server._open_db, mcp_server._folder_path

    # a shoot picked in the app works, whatever its spelling
    with swap(webui, _run_index=lambda target: None):
        r = api("/api/cull", {"folder": str(shoot)})
    assert desktop.same_path(r["folder"], shoot), r
    d = api(f"/api/shoot?folder={quote(str(shoot).upper() if desktop.IS_WIN else str(shoot))}")
    assert d["unindexed"] == 1 and not d["refused"], d
    print("links: good")
    return str(shoot)


# ---------- 9, 10, 11, 12. the app ----------

def check_app(shoot):
    quote = urllib.parse.quote
    # searching without the image model answers at once, and downloads it once in the background
    fetches, go = [], threading.Event()
    with swap(mi, model_missing=lambda: True, model_space_problem=lambda: None, download_model=lambda: (fetches.append(1), go.wait(30))):
        for _ in range(2):
            t = time.time()
            r = api("/api/search?q=dog")
            assert r["code"] == 502 and "downloading now" in r["error"] and time.time() - t < 10, r
        assert len(fetches) == 1
        go.set()

    with swap(mi, open_db=newer_library):
        r = api("/api/config")
        assert r["code"] == 409 and "newer version" in r["error"], r
        try:  # errors carry the same headers as answers
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/config")
        except urllib.error.HTTPError as e:
            assert e.code == 409 and e.headers["X-Content-Type-Options"] == "nosniff", e.headers

    # only the page's own script may run, so nothing in the page can rely on an onclick="..." attribute
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/") as r:
        html, csp = r.read().decode("utf-8"), r.headers["Content-Security-Policy"]
    script = html.split("<script>")[1].split("</script>")[0]
    assert html.count("<script") == 1 and "script-src 'sha256-" + base64.b64encode(hashlib.sha256(script.encode()).digest()).decode() + "';" in csp, csp
    assert not re.search(r"<[a-z][^<>]* on[a-z]+=", html), "an inline handler: the policy refuses it"

    # duplicates found while an action was changing the library aren't kept
    with swap(mi, exact_duplicates=lambda folder: (webui._dupes.clear(), [["old"]])[1]):
        assert webui._groups("exact", "x") == [["old"]] and ("exact", "x") not in webui._dupes

    # photos in the data folder are never culled, even when a location is around it
    (DATA / "Shoot").mkdir()
    with swap(mi, locations=lambda: [SCRATCH]):
        assert "own data folder" in api(f"/api/shoot?folder={quote(str(DATA / 'Shoot'))}")["error"]

    # a folder that can't be read just now isn't "gone from disk"
    loc = SCRATCH / "Library"
    (loc / "locked").mkdir(parents=True)
    db = mi.open_db()
    for p in (loc / "locked" / "a.jpg", loc / "deleted.jpg"):
        db.execute("INSERT INTO photos (path, mtime, size) VALUES (?, 1, 1)", (str(p),))
    db.commit()

    def no_entry(p="."):
        if desktop.same_path(p, loc / "locked"):
            raise PermissionError(13, "Permission denied", str(p))
        return os_scandir(p)

    os_scandir = os.scandir
    with swap(mi, locations=lambda: [loc]), swap(os, scandir=no_entry):
        webui._scan_disk()
    assert webui._disk["result"]["gone"] == 1, webui._disk["result"]
    db.execute("DELETE FROM photos")
    db.commit()
    db.close()

    # a full disk while saving a setting leaves the others
    webui.save_settings(tips=False)
    P = type(webui.SETTINGS)
    real = P.write_text

    def full(p, text, *args, **kw):
        real(p, text[:5], *args, **kw)
        raise OSError(28, "No space left on device")

    with swap(P, write_text=full):
        raises(OSError, webui.save_settings, tips=True)
    assert webui.settings().get("tips") is False, "the settings were lost"

    # a folder the system won't let it read isn't "empty"
    scandir = os.scandir

    def denied(p="."):
        if desktop.same_path(p, shoot):
            raise PermissionError(13, "Permission denied", str(p))
        return scandir(p)

    with swap(os, scandir=denied):
        d = api(f"/api/shoot?folder={quote(shoot)}")
        assert "isn't allowed" in d["refused"], d

    # reading a shoot: the page asks every few seconds, and the folder isn't walked each time
    walks, find = [], mi.find_photos
    with swap(webui, _index_is=lambda p: True), swap(mi, find_photos=lambda *a, **kw: (walks.append(1), find(*a, **kw))[1]):
        for _ in range(3):
            assert api(f"/api/shoot?folder={quote(shoot)}")["indexing"]
    assert len(walks) <= 1, f"{len(walks)} walks"

    # opening Settings again doesn't count the data folder again
    counts = []
    with swap(movedata, movable=lambda: None, size=lambda folder: counts.append(1) or 5):
        assert [api("/api/move-data")["size"] for _ in range(3)] == [5, 5, 5] and len(counts) == 1

    # no ffmpeg: photos carry on, videos say why
    (Path(shoot) / "clip.avi").write_bytes(b"not really")
    which = desktop.tool
    with swap(desktop, tool=lambda name: None):
        assert "ffmpeg" in api(f"/api/videoprep?path={quote(str(Path(shoot) / 'clip.avi'))}")["error"]
        assert webui._new_videos(shoot) == 0  # or each opening would start a run that can't read them
        assert desktop.h264_encoders() and mi.video_info([str(Path(shoot) / "clip.avi")]) is not None
        d = api(f"/api/shoot?folder={quote(shoot)}")
        if any(s.get("video") for s in d["shots"]):
            assert "ffmpeg" in d["no_videos"], d
    assert desktop.tool is which

    # a computer waking from sleep: the clock jumps hours, but the window hasn't been silent
    class Stop(Exception):
        pass

    def run_for(ticks, jump):
        slept = []

        def sleep(s):
            slept.append(s)
            if len(slept) > ticks:
                raise Stop

        def leave(code):
            raise SystemExit("it quit")

        webui._seen.update(ticks=0, updating=False)
        with swap(webui, time=SimpleNamespace(sleep=sleep, time=lambda: time.time() + jump, monotonic=time.monotonic),
                  os=SimpleNamespace(_exit=leave)):
            try:
                webui.stop_when_closed()
            except Stop:
                return "running"
            except SystemExit:
                return "quit"

    assert run_for(3, 8 * 3600) == "running", "it quit when the computer woke up"
    assert run_for(40, 0) == "quit", "it never quits"
    print("the app: good")


def check():
    check_updates()
    check_move_lock()
    check_move()
    check_computer()
    check_ports()
    check_app(check_links())
    check_whole_move()
    print("app: all good")


if __name__ == "__main__":
    import uvicorn

    threading.Thread(target=lambda: uvicorn.run(webui.app, host="127.0.0.1", port=PORT, log_level="warning"), daemon=True).start()
    wait_for("the app didn't start", webui.already_running)
    check()
