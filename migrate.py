"""Bring an existing Photo Browser library (a media-index git checkout) into the installed GoodGlass.

  python migrate.py --from "C:\\path\\to\\old-checkout"            # dry run: says what it would do
  python migrate.py --from "C:\\path\\to\\old-checkout" --go       # copy and check
  python migrate.py --from "C:\\path\\to\\old-checkout" --go --switch-over   # and move the shortcuts and MCP service

Copies, never moves: the checkout's data stays as it was, as a backup, until you delete it yourself. The database is
copied with SQLite's backup API (a consistent copy), then checked: integrity, and the same rows in every table.
Afterwards the checkout gets data-moved.json, so its webui.py and mcp_server.py say the library moved and open
GoodGlass instead of using either copy (unless MEDIA_INDEX_DATA is set on purpose, for development).
Photos, videos and other originals are never opened for writing: only the app's own files are read and copied.
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import desktop

DB = "media-index.db"
FILES = ["locations.json", "shoots.json", "ignored.json", "videos.json", "webui-settings.json"]  # the app's settings and caches
FOLDERS = ["thumbs"]  # thumbnails, face crops and video copies (thumbs/video)
# models/ isn't copied: the installer ships the same files (same SHA-256).
MCP_LOGIN_KEY = "photo search"
MODEL_ID = "google/siglip2-so400m-patch14-384"  # as mediaindex.MODEL_ID (not imported: that would load numpy and PIL)


def model_snapshot(hf_home, revision):
    """The image model's files for this revision in a Hugging Face cache, or None."""
    snap = Path(hf_home) / "hub" / ("models--" + MODEL_ID.replace("/", "--")) / "snapshots" / revision
    return snap if (snap / "model.safetensors").exists() else None


def _model_revision():
    text = (desktop.APP_DIR / "mediaindex.py").read_text("utf-8")
    return re.search(r'^MODEL_REVISION = "([0-9a-f]+)"', text, re.M).group(1)


def model_to_copy(target):
    """(source snapshot, destination snapshot) when the shared cache has the image model and GoodGlass's own cache
    (target/image-model) doesn't; else None. Saves a 4.3 GB download."""
    rev = _model_revision()
    src = model_snapshot(desktop.SHARED_HF_HOME, rev)
    dst_home = Path(target) / "image-model"
    if not src or model_snapshot(dst_home, rev) or desktop.same_path(desktop.SHARED_HF_HOME, dst_home):
        return None
    return src, dst_home / src.relative_to(desktop.SHARED_HF_HOME)


def copy_model(target, say=print):
    """Copy the image model into GoodGlass's own cache: the files of its one snapshot, with links resolved (no
    symlinks needed). Only copies: the shared cache is left as it was."""
    pair = model_to_copy(target)
    if not pair:
        return False
    src, dst = pair
    say("Copying the image model (4.3 GB, saves downloading it again)...")
    tmp = dst.with_name(dst.name + ".copying")
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.copytree(src, tmp, symlinks=False)
    refs = dst.parent.parent / "refs"
    refs.mkdir(parents=True, exist_ok=True)
    (refs / "main").write_text(dst.name, "utf-8")
    tmp.replace(dst)
    return True  # webui.py's login item for the MCP service has the same key


def _size(path):
    if path.is_file():
        return path.stat().st_size
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file()) if path.is_dir() else 0


def _answers(port):
    """What answers on a local port: the app's version info, "something", or None."""
    for path in ("/api/ping", "/api/version"):
        try:
            with urllib.request.urlopen(urllib.request.Request(f"http://localhost:{port}{path}"), timeout=2) as r:
                return json.load(r)
        except urllib.error.HTTPError:
            continue
        except (OSError, ValueError):
            return None
    return {"app": "something"}


def check(source, target, port=8000, from_app=False):
    """[problems] that stop a migration, and a plan {what: bytes}."""
    source, target = Path(source), Path(target)
    problems, plan = [], {}
    if not (source / DB).is_file():
        problems.append(f"no Photo Browser library in {source} (no {DB})")
        return problems, plan
    if desktop.same_path(source, target):
        problems.append("that's this app's own data folder")
    if (target / DB).is_file():
        try:
            n = sqlite3.connect(f"file:{target / DB}?mode=ro", uri=True).execute("SELECT COUNT(*) FROM photos").fetchone()[0]
        except sqlite3.Error:
            n = 0
        if n:
            problems.append(f"GoodGlass already has a library here ({n} photos); it won't be overwritten")
    lock = source / "index.lock"
    if lock.exists():
        with open(lock, "a+") as f:
            if not desktop.try_lock(f):
                problems.append("an index run is going in the old copy; wait until it finishes")
            else:
                desktop.unlock(f)
    if not from_app and _answers(port):
        # the old Photo Browser (or GoodGlass itself) is open: its marks and moves would change the old copy after it
        problems.append(f"an app is running on port {port}; close Photo Browser and GoodGlass first")
    for name in [DB, *FILES, *FOLDERS]:
        if (source / name).exists():
            plan[name] = _size(source / name)
    pair = model_to_copy(target)
    if pair:
        plan["image model"] = _size(pair[0])
    need = sum(plan.values()) * 1.1
    try:
        free = shutil.disk_usage(target if target.exists() else target.parent).free
        if free < need:
            problems.append(f"not enough space: needs {need / 1e9:.1f} GB, {free / 1e9:.1f} GB free")
    except OSError:
        pass
    return problems, plan


def _checkout_defaults(source):
    """(main location, Google Drive mirror) that a Photo Browser checkout used when its locations.json didn't say: the
    environment's MEDIA_LIBRARY / MEDIA_DRIVE_ROOT, else the defaults written in its own mediaindex.py."""
    try:
        text = (Path(source) / "mediaindex.py").read_text("utf-8")
    except OSError:
        text = ""

    def find(name, env):
        if os.environ.get(env):
            return os.environ[env]
        m = re.search(rf'^{name} = .*?r"([^"]+)"', text, re.M)
        return m.group(1) if m else None

    return find("LIBRARY", "MEDIA_LIBRARY"), find("DRIVE_ROOT", "MEDIA_DRIVE_ROOT")


def keep_defaults(source, target):
    """The installed app has no built-in folders, so write the old copy's default location and Drive mirror into the
    copied locations.json, where they don't say otherwise. Only the copy changes. Returns what was added."""
    library, drive = _checkout_defaults(source)
    path = Path(target) / "locations.json"
    try:
        data = json.loads(path.read_text("utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        return {}  # a damaged file: left as it is
    if not isinstance(data, dict):
        return {}
    added = {}
    if not data.get("locations") and library:
        data["locations"] = added["locations"] = [{"path": library}]
    if drive and not data.get("drive_root"):
        data["drive_root"] = added["drive_root"] = drive
    if added:
        path.write_text(json.dumps(data, indent=1), "utf-8")
    return added


def _tables(db):
    return [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]


def copy_db(source, target, say=print):
    """Copy source/media-index.db into target with SQLite's backup API, check it (integrity, and the same rows in
    every table), then put it in place. Returns {table: rows}. Raises RuntimeError if the copy doesn't match."""
    source, target = Path(source), Path(target)
    tmp = target / (DB + ".copying")
    tmp.unlink(missing_ok=True)
    say("Copying the database...")
    src = sqlite3.connect(f"file:{source / DB}?mode=ro", uri=True, timeout=60)
    try:
        dst = sqlite3.connect(tmp)
        src.backup(dst, pages=4096)
        dst.close()
        say("Checking the copy...")
        dst = sqlite3.connect(tmp)
        try:
            ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
            if ok != "ok":
                raise RuntimeError(f"the copied database failed its check: {ok}")
            counts = {}
            for t in _tables(src):
                a = src.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
                b = dst.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
                if a != b:
                    raise RuntimeError(f"table {t}: {a} rows in the old library, {b} in the copy")
                counts[t] = a
            dst.execute("PRAGMA journal_mode=WAL")
        finally:
            dst.close()
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    finally:
        src.close()
    for leftover in (target / DB, target / (DB + "-wal"), target / (DB + "-shm")):
        leftover.unlink(missing_ok=True)  # an empty library's, which must not be replayed into the copy
    tmp.replace(target / DB)
    return counts


def copy(source, target, say=print):
    """Copy the library and check it. Returns {table: rows}. Raises RuntimeError if the copy doesn't match."""
    source, target = Path(source), Path(target)
    target.mkdir(parents=True, exist_ok=True)
    counts = copy_db(source, target, say)
    for name in FILES:
        if (source / name).is_file():
            shutil.copy2(source / name, target / name)
    for name in FOLDERS:
        if (source / name).is_dir():
            say(f"Copying {name} ({_size(source / name) / 1e6:.0f} MB)...")
            shutil.copytree(source / name, target / name, dirs_exist_ok=True)
    keep_defaults(source, target)
    try:  # the library is already in place; without the model GoodGlass downloads it when it first needs it
        copy_model(target, say)
    except OSError as e:
        say(f"Couldn't copy the image model ({e}); GoodGlass downloads it the first time it's needed.")
    (source / desktop.MOVED_MARKER).write_text(json.dumps(
        {"to": str(target), "at": time.strftime("%Y-%m-%d %H:%M"), "app": desktop.APP_NAME}, indent=1), "utf-8")
    return counts


# ---------- switching over (Windows: shortcuts and the login-time MCP service) ----------

def _processes_running(script, folder):
    """Process ids of Pythons running `script` from `folder` (Windows)."""
    ps = ("Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
          "Where-Object { $_.CommandLine -like ('*' + $env:S + '*') } | ForEach-Object { $_.ProcessId }")
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                       env={**os.environ, "S": str(Path(folder) / script)}, **desktop.popen_kwargs())
    return [int(x) for x in r.stdout.split() if x.isdigit()]


def switch_over(source, say=print):
    """Point the old copy's shortcuts and login-time MCP service at the installed GoodGlass. Windows only.
    Returns notes for things left for the person to do (Claude Desktop's own MCP entry)."""
    notes = []
    if not desktop.IS_WIN:
        return ["switch-over is for Windows; on a Mac the installer already made the app"]
    py, home = desktop.installed_python(), desktop.install_home()
    if not py:
        raise RuntimeError("GoodGlass isn't installed: run GoodGlassSetup.exe first")
    app = home / "app"
    startup = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    old_service = startup / "Photo search service.lnk"  # the old copy's start-at-login item
    for pid in _processes_running("mcp_server.py", source):
        say(f"Stopping the old photo search service (process {pid})...")
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, **desktop.popen_kwargs())
    if old_service.exists():
        # GoodGlass's own login item replaces it, and its Settings switch is on (it can turn it off again)
        desktop.make_shortcut(desktop._login_paths(MCP_LOGIN_KEY), py, f'"{app / "mcp_server.py"}" --http', app,
                              description="GoodGlass: one shared photo search service for AI apps")
        old_service.unlink()
        settings = desktop.data_location(home) / "webui-settings.json"
        try:
            s = json.loads(settings.read_text("utf-8"))
        except (OSError, ValueError):
            s = {}
        settings.write_text(json.dumps({**s, "mcp": True}, indent=1), "utf-8")
        say("The photo search service now starts GoodGlass's copy at login; starting it...")
        subprocess.Popen([str(py), str(app / "mcp_server.py"), "--http"], cwd=str(app), **desktop.popen_kwargs())
    for folder in (Path(os.environ["USERPROFILE"]) / "Desktop",
                   Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"):
        old = folder / "Photo Browser.lnk"
        if old.exists():
            desktop.make_shortcut(folder / f"{desktop.APP_NAME}.lnk", py, f'"{app / "webui.py"}" --open', app, app / "webui.ico",
                      "Search, tidy and cull your photos")
            old.unlink()
            say(f"Replaced {old} with {desktop.APP_NAME}.lnk")
    cfg = Path(os.environ["APPDATA"]) / "Claude" / "claude_desktop_config.json"
    try:
        servers = json.loads(cfg.read_text("utf-8")).get("mcpServers", {})
        for name, s in servers.items():
            if str(source).lower() in json.dumps(s).lower():
                notes.append(f'Claude Desktop\'s MCP server "{name}" still runs the old copy ({cfg}): point it at '
                             f'{py.with_name("python.exe")} "{app / "mcp_server.py"}"')
    except (OSError, ValueError, AttributeError):
        pass
    return notes


def from_app(source, target, port=int(os.environ.get("MEDIA_INDEX_PORT", 8000))):
    """The app's "Use an existing Photo Browser library": it has quit so its database isn't open; copy, note the
    result for the page, and start the app again (the page waits for it and reloads)."""
    for _ in range(60):
        if not _answers(port):
            break
        time.sleep(0.5)
    result = {"from": str(source), "at": time.strftime("%Y-%m-%d %H:%M")}
    try:
        problems, _ = check(source, target, port)
        if problems:
            raise RuntimeError("; ".join(problems))
        result["counts"] = copy(source, target, say=lambda s: None)
        result["ok"] = True
    except Exception as e:  # reported on the page; the app must come back either way
        result.update(ok=False, error=str(e))
    (Path(target) / "migrate-result.json").write_text(json.dumps(result, indent=1), "utf-8")
    subprocess.Popen([desktop.python_exe(), str(desktop.APP_DIR / "webui.py"), "--restarted"], cwd=str(desktop.APP_DIR),
                     **desktop.popen_kwargs())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="source", required=True, help="the old Photo Browser folder (the git checkout)")
    ap.add_argument("--to", help="GoodGlass's data folder (default: the installed app's)")
    ap.add_argument("--go", action="store_true", help="copy (without it, only say what would happen)")
    ap.add_argument("--switch-over", action="store_true", help="also move shortcuts and the MCP service to GoodGlass")
    ap.add_argument("--then-open", action="store_true",
                    help="started by the app's own button: wait for the app to close, copy, write migrate-result.json, reopen it")
    a = ap.parse_args()
    target = Path(a.to) if a.to else desktop.data_location(desktop.install_home())
    if a.then_open:
        return from_app(a.source, target)
    problems, plan = check(a.source, target)
    print(f"From: {a.source}\nTo:   {target}")
    for name, size in plan.items():
        print(f"  {name:22} {size / 1e6:8.0f} MB")
    if problems:
        sys.exit("Can't copy yet:\n  - " + "\n  - ".join(problems))
    if not a.go:
        print("Dry run: nothing copied. Add --go to copy.")
        return
    counts = copy(a.source, target)
    print("Copied and checked: " + ", ".join(f"{t} {n}" for t, n in counts.items() if n))
    print(f"The old library is untouched in {a.source}; it now says it moved to GoodGlass.")
    if a.switch_over:
        for note in switch_over(a.source):
            print("To do:", note)


if __name__ == "__main__":
    main()
