"""Move GoodGlass's data folder (the index, previews, settings and image model) to another folder or drive.

Settings > Move data runs this: the app quits so nothing writes to the library, then this copies everything, checks
the copy (the database with SQLite's backup API, its integrity and the rows in every table; every other file by
size), and only then points GoodGlass at the new folder (data-location.txt in the install folder) and starts the app
again. If anything goes wrong, the copy it made is removed and GoodGlass carries on with the old folder.
While it runs the old folder is locked (desktop.take_move_lock), so GoodGlass won't open the library half way.
The old folder is left as it was until you remove it from Settings (or yourself). Photos are never in it.

  python movedata.py --to "D:\\GoodGlass data"          # dry run: says what it would do
  python movedata.py --to "D:\\GoodGlass data" --go     # move (GoodGlass must be closed)
"""
import argparse
import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import desktop
import migrate

RESULT = "move-result.json"  # in the folder GoodGlass uses afterwards: how the last move went, for Settings
SKIP = {migrate.DB, migrate.DB + "-wal", migrate.DB + "-shm", migrate.DB + ".copying", "index.lock",
        "mcp-service.pid", desktop.MOVE_LOCK, RESULT}
# Everything GoodGlass itself puts in its data folder: all that "Remove old copy" deletes. The database goes last, so
# trying again after a file was in use still recognises the folder.
OWN_FOLDERS = ["thumbs", "image-model", "out"]
OWN_FILES = ["locations.json", "shoots.json", "ignored.json", "videos.json", "webui-settings.json", "locations.tmp", "shoots.tmp",
             "ignored.tmp", "videos.tmp", "backup.json", "backup.tmp", "webui-settings.tmp", "index.lock", desktop.MOVE_LOCK, "index-log.txt",
             "webui-log.txt", "mcp-service-log.txt", "mcp-service.pid", "migrate-result.json", RESULT, migrate.DB + ".copying", migrate.DB + "-shm",
             migrate.DB + "-wal", migrate.DB]
NEW_FOLDER = "GoodGlass data"  # made inside the folder chosen, when that folder already has other things in it


def movable():
    """Why this copy's data folder can't be moved from the app, or None."""
    if os.environ.get("MEDIA_INDEX_DATA"):
        return "its data folder is set by MEDIA_INDEX_DATA"
    if desktop.CHECKOUT:
        return "this is a development copy (a git checkout): its data is in the checkout"
    if desktop.DATA_MISSING:
        return desktop.data_missing_message()
    return None


def target_for(picked):
    """The data folder to use for a folder the person picked: the folder itself when it's empty or new, else a new
    "GoodGlass data" folder inside it."""
    picked = Path(picked)
    if picked.parent == picked or (picked.is_dir() and any(picked.iterdir())):  # a whole drive, or a full folder
        return picked / NEW_FOLDER
    return picked


def _entries(source):
    return [p for p in Path(source).iterdir() if p.name not in SKIP and not p.name.endswith(".copying")]


def _bytes(path):
    """Bytes on disk under path, each file once: links aren't followed (the image model's cache links its files)."""
    if path.is_symlink() or not path.is_dir():
        return path.lstat().st_size if path.is_file() and not path.is_symlink() else 0
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            p = Path(root, f)
            if not p.is_symlink():
                total += p.stat().st_size
    return total


def size(source):
    return sum(_bytes(p) for p in [*_entries(source), Path(source) / migrate.DB])


def check(source, target):
    """[problems] that stop a move, and its size in bytes."""
    source, target = Path(source), Path(target)
    problems = []
    why = movable()
    if why:
        return [f"can't move: {why}"], 0
    if not target.is_absolute():
        return ["choose a full folder path"], 0
    bad = desktop.data_folder_problem(target)  # first: a network folder may not even answer
    if bad:
        return [bad], 0
    try:
        problems = _place_problems(source, target)
    except OSError as e:
        return [f"can't reach {target}: {e.strerror or e}"], 0
    problems = problems or _photo_problems(target)
    if problems:
        return problems, 0
    try:  # can GoodGlass write there?
        probe = target.parent / f".goodglass-probe-{os.getpid()}"
        probe.write_text("ok")
        probe.unlink()
    except OSError:
        problems.append(f"GoodGlass can't write to {target.parent}")
    need = size(source)
    try:
        free = shutil.disk_usage(target.parent).free
        if free < need * 1.05 + 200e6:
            problems.append(f"not enough space: needs {need / 1e9:.1f} GB, {free / 1e9:.1f} GB free")
    except OSError:
        pass
    lock = source / "index.lock"
    if lock.exists():
        with open(lock, "a+") as f:
            if desktop.try_lock(f):
                desktop.unlock(f)
            else:
                problems.append("photos are being indexed; move the data when that's finished")
    return problems, need


def _place_problems(source, target):
    problems = []
    if desktop.same_path(source, target):
        problems.append("that's where the data is already")
    elif desktop.inside(target, source):
        problems.append("that folder is inside the current data folder")
    elif desktop.inside(source, target):
        problems.append("the current data folder is inside that folder")
    elif target.exists() and (not target.is_dir() or any(target.iterdir())):
        problems.append(f"{target} already has files in it; choose an empty folder")
    elif not target.parent.is_dir():
        problems.append(f"{target.parent} isn't there (is the drive connected?)")
    return problems


def _photo_problems(target):
    """Photos and GoodGlass's data never share a folder: the data would be indexed as photos, or the photos deleted with
    the data."""
    import mediaindex as mi

    within = next((p for p in [*mi.locations(), *mi.shoots()] if desktop.inside(target, p)), None)
    if within:
        return [f"that folder is inside your photos ({within}); choose one somewhere else"]
    held = mi.photos_inside(target)
    return [f"that folder holds photos GoodGlass indexes ({held[0]}); choose one somewhere else"] if held else []


def _files(folder):
    """{relative path: size, or "-> link" for a symbolic link} for every file under folder (SKIP left out at the top)."""
    out = {}
    for top in _entries(folder):
        items = [top] if not top.is_dir() or top.is_symlink() else [top, *top.rglob("*")]
        for p in items:
            rel = str(p.relative_to(folder))
            if p.is_symlink():
                out[rel] = "-> " + os.readlink(p)
            elif p.is_file():
                out[rel] = p.stat().st_size
    return out


def move(source, target, say=print):
    """Copy the data folder to target, check the copy and point GoodGlass at it. Returns {table: rows}. On any
    failure, removes what it copied and raises; the old folder is never changed."""
    source, target = Path(source), Path(target)
    moving = desktop.take_move_lock(source)
    if not moving:
        raise RuntimeError("the data is being moved already")
    try:
        return _move(source, target, say)
    finally:
        moving.close()  # lets go of the lock
        (source / desktop.MOVE_LOCK).unlink(missing_ok=True)


def _move(source, target, say):
    # Kept open all through: its data_version changes when anything else writes to the library
    watch = sqlite3.connect(Path(os.path.abspath(source / migrate.DB)).as_uri() + "?mode=rw", uri=True, timeout=10)
    made = not target.exists()
    target.mkdir(exist_ok=True)
    version = lambda: watch.execute("PRAGMA data_version").fetchone()[0]
    try:
        before = version()
        counts = migrate.copy_db(source, target, say)
        for p in _entries(source):
            say(f"Copying {p.name}...")
            if p.is_dir() and not p.is_symlink():
                # links stay links: the image model's cache (on a Mac) links its files within itself
                shutil.copytree(p, target / p.name, symlinks=True)
            else:
                shutil.copy2(p, target / p.name, follow_symlinks=False)
        say("Checking the copy...")
        want, got = _files(source), _files(target)
        # a log another process still appends to (an AI app's MCP server) may grow while it's copied
        wrong = [k for k, v in want.items() if got.get(k) != v and not (k.endswith("log.txt") and k in got)]
        if wrong:
            raise RuntimeError(f"{len(wrong)} files didn't copy right, for example {wrong[0]}")
        watch.execute("BEGIN IMMEDIATE")  # nothing can be written between this check and the switch
        if version() != before:
            raise RuntimeError("something changed the library while it was being copied (an AI app or another copy of GoodGlass?). "
                               "Close it and try again")
        desktop.set_data_location(desktop.install_home(), target)
    except BaseException:
        if made:
            shutil.rmtree(target, ignore_errors=True)
        else:  # an empty folder that was there before: empty it again
            with contextlib.suppress(OSError):  # what went wrong first is what the person needs to hear
                for p in list(target.iterdir()):
                    with contextlib.suppress(OSError):
                        shutil.rmtree(p, ignore_errors=True) if p.is_dir() and not p.is_symlink() else p.unlink(missing_ok=True)
        raise
    finally:
        watch.close()
    return counts


def last_result():
    try:
        return json.loads((desktop.DATA_DIR / RESULT).read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def remove_old(old):
    """Delete GoodGlass's own files from the folder the data was moved from, after the person said so in Settings, and
    the folder itself if that leaves it empty. Only a folder the last move left behind, that isn't the one in use and
    holds no photos. Returns [files that couldn't be deleted]."""
    old = Path(old)
    r = last_result()
    if not r.get("ok") or not desktop.same_path(r.get("from", ""), old):
        raise ValueError("that isn't the folder GoodGlass's data was moved from")
    if desktop.same_path(old, desktop.DATA_DIR) or desktop.inside(desktop.DATA_DIR, old) or desktop.inside(old, desktop.DATA_DIR):
        raise ValueError("that's the data folder GoodGlass is using")
    if not old.is_dir():
        r["old_removed"] = True
        (desktop.DATA_DIR / RESULT).write_text(json.dumps(r, indent=1), "utf-8")
        return []
    if not (old / migrate.DB).is_file():
        raise ValueError(f"{old} doesn't look like GoodGlass's old data folder")
    import mediaindex as mi

    photos = [str(p) for p in mi.photos_inside(old)]
    if photos:  # never delete photos along with the library
        raise ValueError(f"{old} holds photos GoodGlass indexes ({photos[0]}): move them out first, then remove it")
    failed = []

    def note(func, path, exc):
        failed.append(str(path))

    for name in OWN_FOLDERS:
        if not (old / name).exists():
            continue
        if sys.version_info >= (3, 12):
            shutil.rmtree(old / name, onexc=note)
        else:
            shutil.rmtree(old / name, onerror=lambda f, p, e: note(f, p, e))
    for name in OWN_FILES:
        if failed and name == migrate.DB:
            break
        try:
            (old / name).unlink(missing_ok=True)
        except OSError:
            failed.append(str(old / name))
    if not failed:
        try:
            old.rmdir()
        except OSError:
            pass  # something in it isn't GoodGlass's: that stays, and so does the folder
        r["old_removed"] = True
        (desktop.DATA_DIR / RESULT).write_text(json.dumps(r, indent=1), "utf-8")
    return failed


def _answers(port):
    return migrate._answers(port)


def from_app(source, target, port):
    """Settings' Move data: the app has quit (so the library isn't open); move, note the result for the page, then
    start the app again (the page waits for it and reloads; the app starts the MCP service again if it's switched on)."""
    moving = desktop.take_move_lock(source)  # before the app has gone (it waits for this), so nothing opens in between
    for _ in range(60):
        if not _answers(port):
            break
        time.sleep(0.5)
    result = {"from": str(source), "to": str(target), "at": time.strftime("%Y-%m-%d %H:%M")}
    try:
        if not moving:
            raise RuntimeError("the data is being moved already")
        if _answers(port):
            raise RuntimeError("GoodGlass didn't close; quit it and try again")
        problems, need = check(source, target)
        if problems:
            raise RuntimeError("; ".join(problems))
        result["counts"] = _move(Path(source), Path(target), lambda s: None)
        result.update(ok=True, size=need)
        here = Path(target)
    except Exception as e:  # reported in Settings; the app must come back either way
        result.update(ok=False, error=str(e))
        here = Path(source)
    try:
        (here / RESULT).write_text(json.dumps(result, indent=1), "utf-8")
    except OSError:
        pass
    if moving:
        moving.close()  # lets go of the lock: the app can open the library again
        (Path(source) / desktop.MOVE_LOCK).unlink(missing_ok=True)
    subprocess.Popen([desktop.python_exe(), str(desktop.APP_DIR / "webui.py"), "--restarted"], cwd=str(desktop.APP_DIR),
                     start_new_session=True, **desktop.popen_kwargs())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--to", required=True, help="the new data folder (empty or new)")
    ap.add_argument("--go", action="store_true", help="move (without it, only say what would happen)")
    ap.add_argument("--from-app", action="store_true", help="started by Settings: wait for the app to quit, move, reopen it")
    ap.add_argument("--port", type=int, default=int(os.environ.get("MEDIA_INDEX_PORT", 8000)))
    a = ap.parse_args()
    source, target = desktop.DATA_DIR, Path(a.to)
    if a.from_app:
        return from_app(source, target, a.port)
    problems, need = check(source, target)
    print(f"From: {source}\nTo:   {target}\nSize: {need / 1e9:.2f} GB")
    if problems:
        sys.exit("Can't move:\n  - " + "\n  - ".join(problems))
    if not a.go:
        print("Dry run: nothing copied. Add --go to move (close GoodGlass first).")
        return
    if _answers(a.port):
        sys.exit(f"GoodGlass (or another app) is running on port {a.port}: close it first.")
    counts = move(source, target)
    print("Moved and checked: " + ", ".join(f"{t} {n}" for t, n in counts.items() if n))
    print(f"GoodGlass now uses {target}. The old folder is untouched: {source}")


if __name__ == "__main__":
    main()
