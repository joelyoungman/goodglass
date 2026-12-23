"""Bring a shoot in from a camera's memory card: find cards (a drive with a DCIM folder), list their folders and
what's new, and copy the chosen ones into the photos folder, each card folder as it is (or renamed). The card is
only read, never changed: format it in the camera when you're ready.

Cameras plugged in by USB show up here only in "mass storage" mode (most do by default); in PTP/MTP mode they're a
device, not a drive, and a card reader is the way.
"""
import json
import os
import re
import shutil
import string
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
SONY_VIDEO = Path("PRIVATE") / "M4ROOT" / "CLIP"  # Sony keeps its video clips (and an .XML beside each) out of DCIM
SKIP = {"MISC", "CANONMSC", "EOSMISC"}  # cameras' own housekeeping folders in DCIM
PART = ".goodglass-part"  # a file still being copied: renamed to its own name once it's all there


def card_roots(skip=()):
    """[(root, label)] of the drives with a DCIM folder that aren't this computer's own disk: memory cards, card
    readers and cameras in mass-storage mode. skip: folders (the indexed ones, the import folder) whose drive isn't a
    card even when it has a DCIM folder at its top."""
    found = []
    mine = {os.path.splitdrive(str(p))[0].upper() for p in skip if p} if IS_WIN else set()
    if IS_WIN:
        import ctypes

        k32 = ctypes.windll.kernel32
        system = os.environ.get("SystemDrive", "C:").upper()
        old = ctypes.c_uint()
        k32.SetThreadErrorMode(0x0001, ctypes.byref(old))  # an empty card slot: no "insert a disk" box
        try:
            mask = k32.GetLogicalDrives()
            for i, letter in enumerate(string.ascii_uppercase):
                if not mask >> i & 1 or f"{letter}:" in (system, *mine):
                    continue
                root = f"{letter}:\\"
                if k32.GetDriveTypeW(root) not in (2, 3):  # removable or fixed (some readers say fixed); not CD or network
                    continue
                name = ctypes.create_unicode_buffer(261)
                if not k32.GetVolumeInformationW(root, name, 261, None, None, None, None, 0):
                    continue  # an empty card slot
                if os.path.isdir(root + "DCIM"):
                    found.append((root, name.value or f"{letter}:"))
        finally:
            k32.SetThreadErrorMode(old.value, None)
    elif IS_MAC:
        for v in Path("/Volumes").iterdir() if Path("/Volumes").is_dir() else ():
            try:
                if any(str(p).startswith(str(v) + "/") for p in skip if p):
                    continue
                if not v.is_symlink() and (v / "DCIM").is_dir():  # the start-up disk is a symlink to /
                    found.append((str(v), v.name))
            except OSError:
                continue
    return found


def _files(folder):
    out = []
    try:
        with os.scandir(folder) as it:
            for e in it:
                if e.is_file() and not e.name.startswith("."):
                    st = e.stat()
                    out.append((e.name, st.st_size, st.st_mtime))
    except OSError:
        pass
    return sorted(out)


def date_name(name, files):
    """The folder's date as YYYY-MM-DD, for a tidier name: from a Sony-style name (100 + last digit of the year +
    month + day, as 10061204) checked against the files' dates, else the first file's date. None without files."""
    if not files:
        return None
    first = datetime.fromtimestamp(min(f[2] for f in files))
    m = re.fullmatch(r"\d{3}(\d)(\d{2})(\d{2})", name)
    if m and int(m.group(1)) == first.year % 10 and 1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(3)) <= 31:
        return f"{first.year}-{m.group(2)}-{m.group(3)}"
    return first.strftime("%Y-%m-%d")


def scan(root):
    """[{name, files, bytes, first, last, date_name, videos}] for each folder on the card, newest first. A Sony card's
    video clips go with the folder of the same day ("videos": how many), or in a folder of their own."""
    root = Path(root)
    folders = []
    try:
        names = sorted(p.name for p in (root / "DCIM").iterdir() if p.is_dir())
    except OSError:
        return []
    for name in names:
        if name.upper() in SKIP or name.startswith("."):
            continue
        files = _files(root / "DCIM" / name)
        if files:
            folders.append({"name": name, "path": str(root / "DCIM" / name), "list": files})
    clips = [f for f in _files(root / SONY_VIDEO) if f[0].upper().endswith((".MP4", ".XML"))]
    by_day = {}
    for f in clips:
        by_day.setdefault(datetime.fromtimestamp(f[2]).date(), []).append(f)
    for day, group in sorted(by_day.items()):
        home = next((d for d in folders if any(datetime.fromtimestamp(x[2]).date() == day for x in d["list"])), None)
        if home:
            home.setdefault("clips", []).extend(group)
        else:
            folders.append({"name": f"{day:%Y-%m-%d} videos", "path": None, "list": [], "clips": group})
    out = []
    for d in folders:
        every = d["list"] + d.get("clips", [])
        out.append({"name": d["name"], "files": len(every), "bytes": sum(f[1] for f in every),
                    "first": min(f[2] for f in every), "last": max(f[2] for f in every),
                    "date_name": date_name(d["name"], every) if d["path"] else d["name"].replace(" videos", ""),
                    "videos": sum(1 for f in d.get("clips", []) if f[0].upper().endswith(".MP4")),
                    "_list": [(Path(d["path"]) / f[0] if d["path"] else None, f) for f in d["list"]]
                             + [(root / SONY_VIDEO / f[0], f) for f in d.get("clips", [])]})
    return sorted(out, key=lambda d: -d["last"])


def same(path, size, mtime):
    """Is the file at path this card file's copy? Same size and time (copies keep the time; a FAT card stores it to
    2 seconds). Size alone isn't enough: a camera's uncompressed RAWs are all the same size."""
    try:
        st = Path(path).stat()
    except OSError:
        return False
    return st.st_size == size and abs(st.st_mtime - mtime) <= 2


def place(folder, name, size, mtime):
    """(path, done) for a card file in folder: its copy when it's there already (done), else the first free name:
    name, then name-2, name-3... A different photo that already has the name is never replaced."""
    stem, ext = os.path.splitext(name)
    for n in range(1, 1000):
        path = Path(folder) / (name if n == 1 else f"{stem}-{n}{ext}")
        if same(path, size, mtime):
            return path, True
        if not path.exists():  # a .goodglass-part left by a crash is simply copied over
            return path, False
    raise OSError(f"too many files called {name} in {folder}")


def copied(folder, dest):
    """How many of a card folder's files are already in dest (same name, size and time)."""
    return sum(place(dest, name, size, mtime)[1] for _, (name, size, mtime) in folder["_list"])


class History:
    """Where each card folder was copied to, so a renamed folder still counts as copied. Kept in the data folder."""

    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.Lock()

    @staticmethod
    def key(label, folder):
        first = min(folder["_list"], key=lambda x: x[1][2])[1]
        return f"{label}|{folder['name']}|{first[0]}|{int(first[2])}"

    def read(self):
        try:
            d = json.loads(self.path.read_text("utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def add(self, key, dest):
        with self.lock:
            d = self.read()
            d[key] = str(dest)
            tmp = self.path.with_suffix(".tmp")
            try:
                tmp.write_text(json.dumps(d, indent=1), "utf-8")
                tmp.replace(self.path)
            except OSError:
                tmp.unlink(missing_ok=True)


def describe(root, label, dest, history):
    """The card for the page: {root, label, folders: [{name, files, bytes, first, last, date_name, videos, copied,
    to}]}. to: where it went before (or would go now); copied: how many of its files are there already."""
    seen = history.read()
    folders = []
    for f in scan(root):
        was = seen.get(History.key(label, f))
        to = Path(was) if was else (Path(dest) / f["name"] if dest else None)
        folders.append({**{k: v for k, v in f.items() if k != "_list"}, "to": str(to) if to else None,
                        "copied": copied(f, to) if to else 0, "before": bool(was)})
    return {"root": root, "label": label, "folders": folders}


def safe_name(name):
    """A folder name the user typed, made safe: no path separators or characters Windows refuses."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", str(name)).strip().strip(".")
    return name[:120] or None


class Importer:
    """One copy at a time, in the background. state: {running, done, total, bytes_done, bytes_total, current,
    folders: [dest paths], error, stopped}."""

    def __init__(self, history):
        self.history = history
        self.state = {"running": False}
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def start(self, root, label, dest, choices):
        """choices: [{name, as}] of the card's folders to copy; as: the folder name to use (or the same)."""
        with self._lock:
            if self.state.get("running"):
                raise RuntimeError("an import is already going")
            dest = Path(dest)
            card = {f["name"]: f for f in scan(root)}
            jobs = []
            for c in choices:
                f = card.get(c.get("name"))
                if not f:
                    raise ValueError(f"{c.get('name')} isn't on the card any more")
                name = safe_name(c.get("as") or f["name"])
                if not name:
                    raise ValueError("a folder needs a name")
                jobs.append((f, dest / name))
            if not jobs:
                raise ValueError("choose at least one folder")
            need = sum(size for f, to in jobs for _, (name, size, mtime) in f["_list"] if not place(to, name, size, mtime)[1])
            free = _free(dest)
            if free is not None and free < need + 200_000_000:
                raise ValueError(f"not enough room on that drive: the folders need {need / 1e9:.1f} GB and "
                                 f"{free / 1e9:.1f} GB is free")
            self._stop.clear()
            self.state = {"running": True, "done": 0, "total": sum(len(f["_list"]) for f, _ in jobs), "bytes_done": 0,
                          "bytes_total": need, "current": None, "folders": [str(t) for _, t in jobs], "error": None,
                          "stopped": False, "started": time.time(), "skipped": 0}
            threading.Thread(target=self._run, args=(label, jobs), daemon=True).start()
            return self.state

    def stop(self):
        self._stop.set()

    def _run(self, label, jobs):
        s = self.state
        try:
            for folder, to in jobs:
                to.mkdir(parents=True, exist_ok=True)
                for src, (name, size, mtime) in folder["_list"]:
                    if self._stop.is_set():
                        s["stopped"] = True
                        return
                    s["current"] = name
                    target, done = place(to, name, size, mtime)
                    if done:  # copied before
                        s["skipped"] += 1
                        s["done"] += 1
                        s["bytes_done"] += size
                        continue
                    part = target.with_name(target.name + PART)
                    try:
                        shutil.copy2(src, part)
                        if part.stat().st_size != size:
                            raise OSError(f"{name} didn't copy whole: the card may have been taken out")
                        if target.exists():  # appeared meanwhile: never replace it
                            raise OSError(f"{target.name} appeared in the folder while copying")
                        os.replace(part, target)
                    except BaseException:
                        part.unlink(missing_ok=True)
                        raise
                    s["done"] += 1
                    s["bytes_done"] += size
                self.history.add(History.key(label, folder), to)
        except Exception as e:  # shown on the page; what was copied stays
            s["error"] = str(e)
        finally:
            s["running"] = False
            s["current"] = None
            s["finished"] = time.time()


def _free(path):
    for p in (Path(path), *Path(path).parents):
        try:
            return shutil.disk_usage(p).free
        except OSError:
            continue
    return None
