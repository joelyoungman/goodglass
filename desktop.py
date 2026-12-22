"""Everything that differs between Windows and macOS, in one place: where the app keeps its data, opening and
revealing files, photo editors, folder and app pickers, low-priority background processes, the bin, ffmpeg and
its fastest H.264 encoder, and the torch device. The rest of the app calls these and stays OS-free.

Nothing here imports the rest of the app.
"""
import functools
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

APP_NAME = "GoodGlass"  # the installed app's name: its folders, installer, shortcuts and window title
HELP_URL = "https://github.com/joelyoungman/goodglass/issues"  # where to ask for help
APP_DIR = Path(__file__).resolve().parent  # the code: a git checkout, or where the installer put it
IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
CHECKOUT = (APP_DIR / ".git").exists()  # a git checkout or worktree: the development copy

if IS_WIN:
    import winreg


# ---------- where data lives ----------

APP_ID = "{6B7C2F4E-9D1A-4E55-A0F3-3C8B2D7E1A90}"  # the Windows installer's AppId (installer/windows/goodglass.iss)
DATA_POINTER = "data-location.txt"  # in the install folder: the data folder, when it isn't install folder\data


def _default_home():
    if IS_WIN:
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / APP_NAME
    if IS_MAC:
        return Path.home() / "Library" / "Application Support" / APP_NAME
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / APP_NAME


def install_home():
    """Where the installer put GoodGlass for this user (code in app/, Python in venv/, data in data/ unless
    data-location.txt says otherwise). An installed copy is in its own app/ folder; a git checkout looks up where
    the installer put it (on Windows the folder can be chosen while installing), else the default place."""
    if not CHECKOUT and APP_DIR.name == "app":
        return APP_DIR.parent
    if IS_WIN:
        try:
            key = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{APP_ID}_is1"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                return Path(winreg.QueryValueEx(k, "InstallLocation")[0].rstrip("\\"))
        except OSError:
            pass
    return _default_home()


def data_location(home):
    """The data folder of the GoodGlass installed in `home`: the path in its data-location.txt, else home/data."""
    try:
        for line in (Path(home) / DATA_POINTER).read_text("utf-8-sig").splitlines():
            if line.strip():
                return Path(line.strip())
    except OSError:
        pass
    return Path(home) / "data"


def set_data_location(home, folder):
    """Point the GoodGlass installed in `home` at another data folder (home/data: the pointer file goes)."""
    pointer = Path(home) / DATA_POINTER
    if same_path(folder, Path(home) / "data"):
        pointer.unlink(missing_ok=True)
        return
    tmp = pointer.with_suffix(".tmp")
    tmp.write_text(str(folder) + "\n", "utf-8-sig")  # with a BOM: the Windows uninstaller reads it too
    tmp.replace(pointer)


def _data_dir():
    """The folder for the database, thumbnails and settings. MEDIA_INDEX_DATA wins; a git checkout keeps them
    next to the code (as it always has); an installed copy uses its install folder's data/, or the folder it was
    moved to (Settings > Move data, or chosen in the Windows installer)."""
    if os.environ.get("MEDIA_INDEX_DATA"):
        return Path(os.environ["MEDIA_INDEX_DATA"])
    if CHECKOUT:
        return APP_DIR
    return data_location(install_home())


DATA_DIR = _data_dir()
# A data folder elsewhere (another drive) is made by the installer or Move data, never here: if it's missing, its
# drive is probably unplugged (or its letter now belongs to another drive), and a new empty library in its place
# would hide the real one. The app says so and stops (see DATA_MISSING).
DATA_ELSEWHERE = not CHECKOUT and not os.environ.get("MEDIA_INDEX_DATA") and (install_home() / DATA_POINTER).exists()
try:
    if DATA_ELSEWHERE:
        DATA_MISSING = not DATA_DIR.is_dir()
    else:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        DATA_MISSING = False
except OSError:
    DATA_MISSING = True


def data_missing_message():
    return (f"{APP_NAME} keeps its library in {DATA_DIR}, which isn't there right now. If it's on a drive that "
            f"isn't connected, connect it and open {APP_NAME} again.")
# An installed copy (no git) updates from releases and may add login items. A git checkout never does, even when
# MEDIA_INDEX_DATA gives it a data folder of its own for testing.
INSTALLED = not CHECKOUT
# Hugging Face's cache (where the image model is downloaded): the shared one in the home folder, unless this is an
# installed copy, which keeps the model in its own data folder so uninstalling can leave nothing behind.
# HF_HOME_OURS says which HF_HOME an app like this one set itself. The programs it starts inherit both, and work their own
# out again: after Move data the app restarts with another data folder. An HF_HOME the user set is kept.
HF_HOME_OURS = "MEDIA_INDEX_HF_HOME"
if os.environ.pop(HF_HOME_OURS, None) == os.environ.get("HF_HOME"):
    os.environ.pop("HF_HOME", None)
SHARED_HF_HOME = Path(os.environ.get("HF_HOME") or Path.home() / ".cache" / "huggingface")
if INSTALLED and not os.environ.get("MEDIA_INDEX_DATA"):  # not a test data folder
    # (the same folder without the mark comes from version 2.0.0, which didn't make one: ours too)
    _own = str(DATA_DIR / "image-model")
    if (os.environ.get("HF_HOME") or _own) == _own:
        os.environ["HF_HOME"] = os.environ[HF_HOME_OURS] = _own  # before anything imports huggingface_hub
HF_HOME = Path(os.environ.get("HF_HOME") or SHARED_HF_HOME)


def data_id():
    """A short fingerprint of this copy's data folder, for telling two copies of GoodGlass on one computer apart (two
    people signed in, say) without giving away where it is."""
    return hashlib.sha256(os.path.normcase(os.path.abspath(DATA_DIR)).encode("utf-8", "surrogatepass")).hexdigest()[:12]


MOVE_LOCK = "moving.lock"  # in a data folder: locked (not just there) while movedata.py is moving it


def take_move_lock(folder):
    """Mark a data folder as being moved: the open file to close when it's over, or None if another move has it. It's a
    lock the system drops with the process, so a move that's cut off doesn't keep the library shut."""
    f = open(Path(folder) / MOVE_LOCK, "a+")
    for _ in range(20):  # a copy that's just starting may be looking at it
        if try_lock(f):
            return f
        time.sleep(0.1)
    f.close()
    return None


def data_moving(folder=None):
    """Is this copy's data folder being moved right now? Nothing may open the library then: a star given in the old
    folder would be left behind."""
    path = Path(folder or DATA_DIR) / MOVE_LOCK
    for _ in range(3):  # two copies looking at the same moment: neither is a move
        if not path.exists():
            return False
        try:
            with open(path, "a+") as f:
                if try_lock(f):
                    unlock(f)
                    return False
        except OSError:
            pass
        time.sleep(0.1)
    return True


def data_moving_message():
    return f"{APP_NAME} is moving its library to another folder. It opens again by itself when that's finished."


# ---------- processes ----------

def popen_kwargs(low=False):
    """subprocess keyword arguments for a helper process: no console window on Windows, and below normal
    priority if `low` (so long jobs leave the computer responsive)."""
    if IS_WIN:
        return {"creationflags": 0x08000000 | (0x00004000 if low else 0)}  # CREATE_NO_WINDOW | BELOW_NORMAL
    return {"preexec_fn": (lambda: os.nice(10))} if low else {}


def lower_priority():
    """Run this process below normal priority."""
    if IS_WIN:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        # Declare the handle types: passed as a plain int, the pseudo-handle -1 is cut to 32 bits on 64-bit
        # Windows and the call fails with "invalid handle".
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        if not kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), 0x4000):  # BELOW_NORMAL
            print(f"warning: couldn't lower priority (Windows error {ctypes.GetLastError()})", file=sys.stderr)
    else:
        try:
            os.nice(10)
        except OSError:
            pass


def _powershell(script, *flags, env=None, timeout=None):
    """What a PowerShell script prints. Told to write UTF-8: by itself it uses the old DOS code page, which spoils
    names like José or Māori."""
    script = "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false; " + script
    r = subprocess.run(["powershell", "-NoProfile", *flags, "-Command", script], capture_output=True, encoding="utf-8",
                       errors="replace", timeout=timeout, env={**os.environ, **(env or {})}, **popen_kwargs())
    return r.stdout.strip()


def command_line(pid):
    """The command line a running process was started with, or "" if there's no such process (or it can't be read)."""
    try:
        if IS_WIN:
            return _powershell(f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine", timeout=20)
        r = subprocess.run(["ps", "-o", "command=", "-p", str(int(pid))], capture_output=True, text=True, timeout=10)
        return r.stdout.strip()
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return ""


def python_exe(windowless=True):
    """The Python running this app; on Windows its pythonw.exe twin when `windowless` (no console)."""
    if IS_WIN and windowless:
        w = Path(sys.executable).with_name("pythonw.exe")
        if w.exists():
            return str(w)
    return sys.executable


# ---------- files ----------

def cloud_only(st):
    """Is this os.stat() result a placeholder for a file that's only in the cloud (reading it would download it)?
    Windows: Google Drive streaming, OneDrive "free up space". macOS: iCloud Drive and File Provider "dataless"."""
    if IS_WIN:
        return bool(getattr(st, "st_file_attributes", 0) & (0x400000 | 0x40000 | 0x1000))  # RECALL_*, OFFLINE
    return bool(getattr(st, "st_flags", 0) & 0x40000000)  # SF_DATALESS


def open_path(path):
    """Open a file or folder in whatever app the system uses for it."""
    if IS_WIN:
        os.startfile(str(path))
    elif IS_MAC:
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def reveal(path):
    """Show a file selected in Explorer / Finder."""
    if IS_WIN:
        subprocess.Popen(["explorer", "/select,", str(path)])
    elif IS_MAC:
        subprocess.Popen(["open", "-R", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(Path(path).parent)])


def open_in(app, paths):
    """Open files in an app given by its path (an .exe on Windows, a .app on macOS)."""
    paths = [str(p) for p in paths]
    if IS_MAC:
        subprocess.Popen(["open", "-a", str(app), *paths])
    else:
        subprocess.Popen([str(app), *paths])


# ---------- photo editors ----------

# (name, Windows pattern under Program Files / LocalAppData, macOS pattern under /Applications)
EDITORS = [
    ("Adobe Photoshop", "Adobe/Adobe Photoshop*/Photoshop.exe", "Adobe Photoshop*/Adobe Photoshop*.app"),
    ("Lightroom Classic", "Adobe/Adobe Lightroom Classic/Lightroom.exe", "Adobe Lightroom Classic/Adobe Lightroom Classic.app"),
    ("Affinity Photo", "Affinity/Photo*/Photo.exe", "Affinity Photo*.app"),
    ("Capture One", "Capture One*/CaptureOne.exe", "Capture One*.app"),
    ("darktable", "darktable/bin/darktable.exe", "darktable.app"),
    ("GIMP", "GIMP*/bin/gimp-*.exe", "GIMP*.app"),
]


def _photoshop_registered():
    """Photoshop.exe from the path Windows registers for it, or None."""
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\Photoshop.exe") as k:
                exe = winreg.QueryValueEx(k, "")[0]
            if Path(exe).is_file():
                return exe
        except OSError:
            pass
    return None


def find_editors():
    """[{name, path}] of the photo editors installed here, Photoshop first."""
    found = []
    if IS_WIN:
        roots = [Path(os.environ[v]) for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA") if os.environ.get(v)]
    elif IS_MAC:
        roots = [Path("/Applications"), Path.home() / "Applications"]
    else:
        return found
    for name, win, mac in EDITORS:
        hits = sorted(h for r in roots for h in r.glob(win if IS_WIN else mac))
        if IS_WIN and name == "Adobe Photoshop" and _photoshop_registered():
            hits.append(Path(_photoshop_registered()))
        if hits:
            found.append({"name": name, "path": str(hits[-1])})
    return found


def app_exists(path):
    return bool(path) and (Path(path).is_dir() if IS_MAC else Path(path).is_file())


def app_name(path):
    p = Path(path)
    return p.stem if not IS_MAC else p.name.removesuffix(".app")


# ---------- pickers ----------

class PickerError(RuntimeError):
    """The system's picker couldn't be shown. The message is for the page."""


def _osascript(script, *args):
    """Run AppleScript; args reach its `on run argv` as text, never as part of the script. None if cancelled."""
    r = subprocess.run(["osascript", "-e", script, *[str(a) for a in args]], capture_output=True, text=True)
    if r.returncode and "(-128)" not in r.stderr:  # -128: they pressed Cancel
        raise PickerError(r.stderr.strip() or f"macOS's picker stopped (code {r.returncode})")
    return r.stdout.strip() or None


# macOS pickers. The prompt and start folder come in as arguments, so a quote in a folder name can't change the script.
MAC_CHOOSE_FOLDER = """on run argv
  if item 2 of argv is "" then
    return POSIX path of (choose folder with prompt (item 1 of argv))
  end if
  return POSIX path of (choose folder with prompt (item 1 of argv) default location (POSIX file (item 2 of argv)))
end run"""
MAC_CHOOSE_APP = """on run argv
  return POSIX path of (choose application with prompt (item 1 of argv) as alias)
end run"""


def choose_folder(start=None, prompt="Choose a folder"):
    """The system's own folder picker, opened at start. The chosen path, or None if cancelled."""
    if IS_MAC:
        path = _osascript(MAC_CHOOSE_FOLDER, prompt, start if start and Path(start).is_dir() else "")
        return path.rstrip("/") if path else None
    if not IS_WIN:
        return None
    # Windows won't let a background process bring a window to the front, so the picker opened behind the
    # app's window. Owning it with a shown (invisible, always-on-top) form puts it on top instead.
    ps = ("Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.Application]::EnableVisualStyles(); "
          "$f = New-Object System.Windows.Forms.Form -Property @{TopMost=$true; ShowInTaskbar=$false; Opacity=0; "
          "FormBorderStyle='None'; StartPosition='CenterScreen'; Width=1; Height=1}; $f.Show(); $f.Activate(); "
          "$d = New-Object System.Windows.Forms.FolderBrowserDialog; $d.Description = $env:PICK_PROMPT; "
          "$d.ShowNewFolderButton = $false; $d.SelectedPath = $env:PICK_START; "
          "$r = $d.ShowDialog($f); $f.Close(); if ($r -eq 'OK') { $d.SelectedPath }")
    return _powershell(ps, "-STA", env={"PICK_START": str(start or ""), "PICK_PROMPT": prompt}) or None


def choose_app(prompt="Open photos in which app?"):
    """The system's own picker for an app. {name, path}, or None if cancelled."""
    if IS_MAC:
        path = _osascript(MAC_CHOOSE_APP, prompt)
        path = path.rstrip("/") if path else None
    elif IS_WIN:
        ps = ("Add-Type -AssemblyName System.Windows.Forms; $d = New-Object System.Windows.Forms.OpenFileDialog; "
              "$d.Title = $env:PICK_PROMPT; $d.Filter = 'Apps (*.exe)|*.exe'; $d.InitialDirectory = $env:ProgramFiles; "
              "$f = New-Object System.Windows.Forms.Form -Property @{TopMost=$true}; "
              "$r = $d.ShowDialog($f); $f.Close(); if ($r -eq 'OK') { $d.FileName }")
        path = _powershell(ps, "-STA", env={"PICK_PROMPT": prompt}) or None
    else:
        path = None
    return {"name": app_name(path), "path": path} if path else None


# ---------- the bin ----------

def bin_name():
    return "Recycle Bin" if IS_WIN else "Trash"


def trash(path):
    from send2trash import send2trash

    send2trash(str(path))


def _win_bin_limit(root):
    """The Recycle Bin size limit for a drive in bytes, 0 if the bin is turned off, None if unknown.
    Read from Explorer's own settings, which Microsoft doesn't document, so treat it as a best effort."""
    import ctypes

    try:
        buf = ctypes.create_unicode_buffer(64)
        if not ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW(root, buf, 64):
            return None
        guid = buf.value.rstrip("\\").rsplit("Volume", 1)[1]
        key = rf"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume\{guid}"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            if winreg.QueryValueEx(k, "NukeOnDelete")[0]:
                return 0
            return int(winreg.QueryValueEx(k, "MaxCapacity")[0]) * 1024 * 1024
    except (OSError, IndexError, ValueError, TypeError):
        return None


def bin_key(path):
    """Files with the same key share a bin (and its room)."""
    if IS_WIN:
        return Path(path).anchor.lower()
    try:
        return os.stat(path).st_dev
    except OSError:
        return None


def bin_room(path):
    """Bytes the bin for path's drive can still take without anything being deleted for good.
    Windows: past its limit the Recycle Bin permanently deletes the oldest binned files to make room, or skips
    the bin for a file bigger than the limit (and send2trash answers its "delete permanently?" prompt with
    yes). 0 if the drive has no bin or it's off. If the limit can't be read, assume a cautious budget: 2% of the
    drive, at most 10 GB. macOS: the Trash has no limit; a file is moved within its own volume, so it fits if
    the volume has a Trash we can write to (a read-only or network volume has none)."""
    if IS_MAC or not IS_WIN:
        try:
            mount = Path(path).resolve()
            while not os.path.ismount(mount):
                mount = mount.parent
            if str(mount) == "/":
                return float("inf")  # the home Trash
            return float("inf") if os.access(mount, os.W_OK) else 0
        except OSError:
            return 0
    import ctypes

    class _BinInfo(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_ulong), ("i64Size", ctypes.c_longlong), ("i64NumItems", ctypes.c_longlong)]

    root = Path(path).anchor
    info = _BinInfo(cbSize=ctypes.sizeof(_BinInfo))
    if ctypes.windll.shell32.SHQueryRecycleBinW(root, ctypes.byref(info)) != 0:
        return 0  # documented call: no Recycle Bin on this drive (network share, cloud-only drive)
    limit = _win_bin_limit(root)
    if limit is None:
        try:
            limit = min(shutil.disk_usage(root).total // 50, 10 * 1024**3)
        except OSError:
            return 0
    return int(limit * 0.95) - info.i64Size  # margin: Windows rounds sizes up to clusters


# ---------- ffmpeg ----------

def tool(name):
    """Full path of ffmpeg or ffprobe: the copy the installer fetched into the install folder, else one in the app's bin
    folder, else one on PATH. None if there isn't one: photos don't need it, videos do."""
    exe = name + (".exe" if IS_WIN else "")
    for d in (install_home() / "ffmpeg", APP_DIR / "bin", APP_DIR.parent / "bin"):
        if (d / exe).is_file():
            return str(d / exe)
    return shutil.which(name)


FFMPEG_MISSING = "ffmpeg isn't installed, and videos need it: run the GoodGlass installer again to get it"


@functools.lru_cache(maxsize=1)
def _encoders(exe):
    if not exe:
        return ""
    try:
        return subprocess.run([exe, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=20,
                              **popen_kwargs()).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def h264_encoders(quality=24):
    """ffmpeg arguments for H.264 encoders to try in order: the GPU's own (NVENC on Windows with an NVIDIA card,
    VideoToolbox on a Mac), then libx264, which every ffmpeg build has."""
    found = _encoders(tool("ffmpeg"))
    tries = []
    if IS_MAC and "h264_videotoolbox" in found:
        # VideoToolbox has no constant-quality mode on Intel Macs; -q:v works on Apple Silicon (0-100, higher is better)
        tries.append(["-c:v", "h264_videotoolbox", "-q:v", str(max(1, 100 - quality * 2)), "-allow_sw", "1"])
    if IS_WIN and "h264_nvenc" in found:
        tries.append(["-c:v", "h264_nvenc", "-preset", "p4", "-cq", str(quality)])
    tries.append(["-c:v", "libx264", "-preset", "veryfast", "-crf", str(quality)])
    return tries


# ---------- torch ----------

@functools.lru_cache(maxsize=1)
def _cuda_works():
    """Can PyTorch really use the NVIDIA card? is_available() also says yes to cards too old (or too new) for this
    PyTorch, which then fail at the first sum, so try one."""
    import torch

    try:
        if not torch.cuda.is_available():
            return False
        x = torch.ones(8, 8, device="cuda", dtype=torch.float16)
        return float((x @ x).sum()) == 512
    except Exception:  # what it raises depends on the card and driver; the processor always works
        return False


# Auto leaves the card alone if more than this share of its memory is in use, or less than this much is free: someone
# is gaming, rendering or running a local AI, and GoodGlass can wait on the processor.
GPU_MAX_USED = 0.25
GPU_MIN_FREE = 3 * 1024 ** 3
_gpu_note = [None]  # why the last model load chose what it did, for Settings


def gpu_mode():
    """'auto', 'cpu' or 'gpu': MEDIA_INDEX_GPU, else the "gpu" setting in webui-settings.json, else auto."""
    mode = os.environ.get("MEDIA_INDEX_GPU", "")
    if not mode:
        try:
            mode = json.loads((DATA_DIR / "webui-settings.json").read_text("utf-8")).get("gpu", "")
        except (OSError, ValueError, AttributeError):
            mode = ""
    mode = str(mode).lower()
    return mode if mode in ("cpu", "gpu") else "auto"


def gpu_note():
    return _gpu_note[0]


def _cuda_busy():
    """A sentence if the NVIDIA card is in use by something else (so GoodGlass should step aside), else None."""
    import torch

    try:
        free, total = torch.cuda.mem_get_info()
    except Exception:  # can't tell: don't guess busy, the card already passed its test
        return None
    used = total - free
    if used > total * GPU_MAX_USED or free < GPU_MIN_FREE:
        return f"the graphics card is busy ({used / 1024 ** 3:.1f} of {total / 1024 ** 3:.1f} GB in use)"
    return None


def torch_device():
    """(device, dtype) for the image model: an NVIDIA GPU that works and isn't busy, else Apple Silicon's GPU, else the
    CPU. The "gpu" setting overrides: cpu never uses the card, gpu uses it even when busy."""
    import torch

    mode = gpu_mode()
    if mode == "cpu":
        _gpu_note[0] = "Using the processor: Graphics card is set to CPU."
        return "cpu", torch.float32
    if _cuda_works():
        busy = _cuda_busy() if mode == "auto" else None
        if not busy:
            _gpu_note[0] = "Using the graphics card."
            return "cuda", torch.float16
        _gpu_note[0] = f"Using the processor because {busy}. Searching and indexing are slower; set Graphics card to GPU to override."
        return "cpu", torch.float32
    if IS_MAC and getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
        _gpu_note[0] = "Using the Apple Silicon graphics."
        return "mps", torch.float16
    _gpu_note[0] = "Using the processor: no usable graphics card."
    return "cpu", torch.float32



# ---------- what's answering on a port ----------

def who_answers(port, path="/api/ping"):
    """What's on a port of this computer: None if nothing is, the answer to GET path if it's JSON (a dict), else {}."""
    import http.client
    import socket

    with socket.socket() as s:
        s.settimeout(0.5)
        if s.connect_ex(("127.0.0.1", port)):
            return None
    for _ in range(2):  # a busy GoodGlass can be slow to answer
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)  # straight there, never through a proxy
        try:
            c.request("GET", path)
            r = c.getresponse()
            said = json.loads(r.read(10_000)) if r.status == 200 else {}
            return said if isinstance(said, dict) else {}
        except ConnectionRefusedError:
            return None  # it's just stopped
        except (OSError, ValueError, http.client.HTTPException) as e:
            if not isinstance(e, TimeoutError):
                return {}
        finally:
            c.close()
    return {}


# ---------- the app's window ----------

def _win_browser(exe):
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}") as k:
                path = winreg.QueryValue(k, None)
        except OSError:
            continue
        if path and Path(path).exists():
            return path
    return None


def open_window(url):
    """Its own window (Edge or Chrome in app mode: no tabs or address bar), else a tab in the default browser."""
    if IS_WIN:
        for exe in ("msedge.exe", "chrome.exe"):
            browser = _win_browser(exe)
            if browser:
                subprocess.Popen([browser, f"--app={url}", "--window-size=1500,950"])
                return
    elif IS_MAC:
        for app in ("Google Chrome", "Microsoft Edge", "Brave Browser"):
            for root in ("/Applications", str(Path.home() / "Applications")):
                if Path(root, app + ".app").is_dir():
                    subprocess.Popen(["open", "-na", str(Path(root, app + ".app")), "--args", f"--app={url}",
                                      "--window-size=1500,950"])
                    return
    webbrowser.open(url)


def restart(script, *args):
    """Start a fresh copy of a script (windowless), then stop this process."""
    subprocess.Popen([python_exe(), str(script), *args], cwd=str(APP_DIR), **popen_kwargs())
    os._exit(0)



def same_path(a, b):
    """Do two path strings name the same place? Case-insensitive on Windows and (by default) macOS."""
    na, nb = os.path.normpath(str(a)), os.path.normpath(str(b))
    return na.lower() == nb.lower() if (IS_WIN or IS_MAC) else na == nb


def _volume(path):
    """(file system type, is it a network drive) for the drive a path is on, as far as can be told."""
    path = os.path.abspath(str(path))
    if IS_WIN:
        import ctypes

        if path.startswith("\\\\"):
            return "", True
        root = os.path.splitdrive(path)[0] + "\\"
        fs = ctypes.create_unicode_buffer(64)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(root, None, 0, None, None, None, fs, 64)
        return (fs.value if ok else ""), ctypes.windll.kernel32.GetDriveTypeW(root) == 4  # DRIVE_REMOTE
    try:  # macOS and Linux: the longest mount point the path is under
        out = subprocess.run(["mount"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return "", False
    import re

    best, kind = "", ""
    for line in out.splitlines():  # macOS: "/dev/disk4s1 on /Volumes/X (exfat, local, ...)"; Linux: "... on /x type ext4 (rw,...)"
        m = re.match(r"^.+? on (.+?) (?:type (\S+) )?\(([^,)]+)", line)
        if m and inside(path, m.group(1)) and len(m.group(1)) > len(best):
            best, kind = m.group(1), m.group(2) or m.group(3)
    return kind, kind in ("smbfs", "afpfs", "nfs", "webdav", "cifs", "nfs4", "fuse.sshfs")


def data_folder_problem(folder):
    """Why a folder can't hold GoodGlass's data (the index database, previews and the 4.3 GB image model), or None."""
    words = str(folder).lower()
    if any(w in words for w in ("google drive", "my drive", "onedrive", "dropbox", "icloud", "cloudstorage")):
        return "that's a cloud-synced folder: syncing can damage the index database while GoodGlass uses it"
    fs, network = _volume(folder)
    if network:
        return "that's a network drive: the index database needs a drive connected to this computer"
    if fs.upper() in ("FAT", "FAT32", "MSDOS", "VFAT"):
        return "that drive is FAT32, which can't hold the 4.3 GB image model: use an NTFS, exFAT or APFS drive"
    return None


def free_space(path):
    """Bytes free on the drive a path is (or will be) on, or None if it can't be told."""
    path = Path(os.path.abspath(str(path)))
    for p in (path, *path.parents):
        try:
            return shutil.disk_usage(p).free
        except OSError:
            continue  # not made yet: ask about the folder it will go in
    return None


def gb(n):
    """Bytes as "4.3 GB", counted as this computer's own file manager does (Finder in 1000s, Explorer in 1024s)."""
    k = 1000 if IS_MAC else 1024
    return f"{n / k ** 3:.1f} GB" if n >= 0.1 * k ** 3 else f"{n / k ** 2:.0f} MB"


def disk_name(path, start=False):
    """The drive a path is on, in plain words (start: to begin a sentence)."""
    if start:
        name = disk_name(path)
        return name[0].upper() + name[1:]
    path = Path(os.path.abspath(str(path)))
    if IS_MAC:
        return f"the drive {path.parts[2]}" if path.parts[1:2] == ("Volumes",) and len(path.parts) > 2 else "this Mac's disk"
    return f"drive {path.drive}" if path.drive else "the disk"


def network_path(path):
    """Is this text a network address (\\\\server\\share, in any spelling)? Just looking for such a file makes Windows sign in
    to that server."""
    return IS_WIN and str(path).strip().strip('"').strip().replace("/", "\\").startswith("\\\\")


def inside(path, folder):
    """Is path inside folder (or folder itself)? Same case rules as same_path."""
    p, f = os.path.normpath(str(path)), os.path.normpath(str(folder))
    if IS_WIN or IS_MAC:
        p, f = p.lower(), f.lower()
    return p == f or p.startswith(f.rstrip(os.sep) + os.sep)



# ---------- a one-byte file lock (one index run at a time) ----------

def try_lock(f):
    """Lock an open file without waiting. False if another process holds it."""
    try:
        if IS_WIN:
            import msvcrt

            f.seek(0)  # every run locks the same byte
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def unlock(f):
    if IS_WIN:
        import msvcrt

        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(f.fileno(), fcntl.LOCK_UN)


# ---------- releases, the installed copy, and a library that moved ----------

# Where releases (and the installed app's updates) come from: the public GoodGlass repo. One place to change;
# MEDIA_INDEX_RELEASES overrides it for testing (another owner/repo, or http://127.0.0.1:<port> for a pretend GitHub).
RELEASES_REPO = os.environ.get("MEDIA_INDEX_RELEASES", "joelyoungman/goodglass")


def installed_python(windowless=True):
    """The installed GoodGlass's Python, or None if it isn't installed."""
    home = install_home()
    exe = home / "venv" / ("Scripts" if IS_WIN else "bin") / (("pythonw.exe" if windowless else "python.exe") if IS_WIN else "python")
    return exe if exe.is_file() and (home / "app" / "webui.py").is_file() else None


MOVED_MARKER = "data-moved.json"  # left in a git checkout whose library was copied into the installed app


def moved_to():
    """If this copy's library has moved to the installed GoodGlass (and MEDIA_INDEX_DATA isn't set on purpose),
    the folder it moved to; else None. A copy whose library moved must not use either copy of the data."""
    if os.environ.get("MEDIA_INDEX_DATA") or DATA_DIR != APP_DIR:
        return None
    try:
        return Path(json.loads((APP_DIR / MOVED_MARKER).read_text("utf-8"))["to"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def open_installed_app():
    """Start (or show) the installed GoodGlass. False if it isn't installed."""
    if IS_MAC and Path("/Applications", APP_NAME + ".app").is_dir():
        subprocess.Popen(["open", "-a", APP_NAME])
        return True
    py = installed_python()
    if not py:
        return False
    app = install_home() / "app"
    subprocess.Popen([str(py), str(app / "webui.py"), "--open"], cwd=str(app), **popen_kwargs())
    return True


def tell(title, message):
    """A message box, for a copy with no window of its own (pythonw, a login item)."""
    try:
        if IS_WIN:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, title, 0x40)  # MB_ICONINFORMATION
        elif IS_MAC:
            subprocess.run(["osascript", "-e", f'display dialog {json.dumps(message)} with title {json.dumps(title)} buttons {{"OK"}}'],
                           capture_output=True)
        else:
            print(f"{title}: {message}", file=sys.stderr)
    except Exception:
        print(f"{title}: {message}", file=sys.stderr)


# ---------- starting something at login ----------

def make_shortcut(lnk, target, args="", workdir=None, icon=None, description=""):
    """A Windows .lnk shortcut."""
    ps = ("$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:L); $s.TargetPath = $env:T; "
          "$s.Arguments = $env:A; $s.WorkingDirectory = $env:W; if ($env:I) { $s.IconLocation = $env:I }; "
          "$s.Description = $env:D; $s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, capture_output=True, **popen_kwargs(),
                   env={**os.environ, "L": str(lnk), "T": str(target), "A": args, "W": str(workdir or ""),
                        "I": str(icon or ""), "D": description})


def _login_paths(key):
    if IS_WIN:
        startup = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
        return startup / f"{APP_NAME} {key}.lnk"
    if IS_MAC:
        return Path.home() / "Library" / "LaunchAgents" / f"nz.co.gbiz.goodglass.{key}.plist"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart" / f"goodglass-{key}.desktop"


def set_login_item(key, script, args=(), enabled=True, description=""):
    """Start `script` (in the app folder) with this app's Python at every login, or stop doing so. Doesn't start or stop
    it now. Windows: a shortcut in the Startup folder. macOS: a LaunchAgent. Returns the file it wrote or removed."""
    path = _login_paths(key)
    if not enabled:
        path.unlink(missing_ok=True)
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    script = APP_DIR / script
    if IS_WIN:
        make_shortcut(path, python_exe(), " ".join([f'"{script}"', *args]), APP_DIR, description=description)
    elif IS_MAC:
        import plistlib

        logs = Path.home() / "Library" / "Logs"
        with open(path, "wb") as f:
            plistlib.dump({"Label": path.stem, "ProgramArguments": [python_exe(), str(script), *args],
                           "WorkingDirectory": str(APP_DIR), "RunAtLoad": True, "ProcessType": "Background",
                           "StandardOutPath": str(logs / f"{APP_NAME} {key}.log"),
                           "StandardErrorPath": str(logs / f"{APP_NAME} {key}.log")}, f)
    else:
        path.write_text(f"[Desktop Entry]\nType=Application\nName={APP_NAME} {key}\n"
                        f"Exec={python_exe()} {script} {' '.join(args)}\nPath={APP_DIR}\n", "utf-8")
    return path


def login_item(key):
    """Is `key` set to start at login?"""
    return _login_paths(key).exists()
