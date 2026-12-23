"""Build this computer's installer into dist/.

  python scripts/build_installer.py            # the one for this OS
  python scripts/build_installer.py --stage    # only stage build/payload (for testing install scripts)
  python scripts/build_installer.py --models   # only put the face models in models/, to run from a checkout
  python scripts/build_installer.py --as-version 0.0.1 --dist dist-old    # the same app calling itself an older
                                               # version, to test updating from it (tests/update_check.py)

Windows: dist/GoodGlassSetup.exe, an Inno Setup installer (needs Inno Setup 6's ISCC.exe; CI installs it).
macOS:   dist/GoodGlass-mac.zip holding "Install GoodGlass.app" (osacompile, ad-hoc signed), as Photo Cull does.

Both carry the code and the face models; the installer itself fetches uv, Python, the libraries (uv.lock) and ffmpeg
(getffmpeg.py) on the user's computer. Downloads are cached in build/cache. Runs with any Python 3.10+, no packages needed.
"""
import argparse
import hashlib
import io
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
CACHE = BUILD / "cache"
PAYLOAD = BUILD / "payload"  # what gets installed: payload/app (+ payload/uv on Windows)
DIST = ROOT / "dist"
NAME = "GoodGlass"
UV_VERSION = "0.13.6"

APP_FILES = ["aesthetics.py", "cardimport.py", "desktop.py", "exporting.py", "getffmpeg.py", "mediaindex.py", "mcp_server.py", "migrate.py", "movedata.py",
             "webui.py",
             "webui.html", "webui.ico", "style_words.npz", "pyproject.toml", "uv.lock", ".python-version", "README.md", "THIRD-PARTY.md",
             "docs/API.md", "docs/GUIDE.md", "docs/INDEX-FORMAT.md"]
APP_DIRS = ["fonts", "installer", "licenses"]
MODELS = {  # name: (url, sha256), checked against the copies the index was built with
    "face_detection_yunet_2023mar.onnx": (
        "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    "face_recognition_sface_2021dec.onnx": (
        "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"),
    "face_landmarker.task": (
        "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task",
        "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff"),
    "efficientdet_lite2.tflite": (  # what a photo is of, for where the subject sits
        "https://storage.googleapis.com/mediapipe-models/object_detector/efficientdet_lite2/float16/1/efficientdet_lite2.tflite",
        "5d4ebec1029bc9907aeadb9e7b4ac9cb1da6a19d01ad375210a9ae18ba173302"),
}
UV_WIN = f"https://github.com/astral-sh/uv/releases/download/{UV_VERSION}/uv-x86_64-pc-windows-msvc.zip"
UV_WIN_SHA = "a2a8820d5eea32f08ef467ef3b7f66883a9b076d5737a2fc2fbb5f458d1bb50f"


def fetch(url, sha256=None):
    """The bytes at url, cached in build/cache; checked against sha256 when given."""
    CACHE.mkdir(parents=True, exist_ok=True)
    cached = CACHE / hashlib.sha1(url.encode()).hexdigest()
    if not cached.exists():
        print("downloading", url)
        req = urllib.request.Request(url, headers={"User-Agent": "media-index-build"})
        with urllib.request.urlopen(req, timeout=300) as r:
            cached.write_bytes(r.read())
    data = cached.read_bytes()
    got = hashlib.sha256(data).hexdigest()
    if sha256 and got != sha256:
        cached.unlink()
        sys.exit(f"{url}: checksum mismatch ({got})")
    if not sha256:
        print(f"  sha256 {got}")
    return data


def version():
    """The app's version (webui.VERSION), which pyproject.toml must match: the Mac app's Get Info shows that one."""
    v = re.search(r'^VERSION = "([^"]+)"', (ROOT / "webui.py").read_text("utf-8"), re.M).group(1)
    p = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text("utf-8"), re.M).group(1)
    if v != p:
        sys.exit(f"webui.py says {v} but pyproject.toml says {p}: change both together")
    return v


def get_models(folder):
    """The face and object models, into folder."""
    folder.mkdir(exist_ok=True)
    for name, (url, sha) in MODELS.items():
        (folder / name).write_bytes(fetch(url, sha))


def stamp(v):
    """Make the staged app call itself version v."""
    for name, pattern in (("webui.py", r'^VERSION = "[^"]+"'), ("pyproject.toml", r'^version = "[^"]+"')):
        f = PAYLOAD / "app" / name
        key = "VERSION" if name == "webui.py" else "version"
        text, n = re.subn(pattern, f'{key} = "{v}"', f.read_text("utf-8"), count=1, flags=re.M)
        assert n == 1, name
        f.write_bytes(text.encode("utf-8"))


def stage(target_os):
    shutil.rmtree(PAYLOAD, ignore_errors=True)
    app = PAYLOAD / "app"
    app.mkdir(parents=True)
    for name in APP_FILES:
        (app / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, app / name)
    for d in APP_DIRS:
        for path in sorted((ROOT / d).rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                (app / path.relative_to(ROOT)).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, app / path.relative_to(ROOT))
    shutil.copy2(ROOT / "LICENSE.md", app / "LICENSE.txt")
    get_models(app / "models")
    if target_os == "win":
        (PAYLOAD / "uv").mkdir()
        with zipfile.ZipFile(io.BytesIO(fetch(UV_WIN, UV_WIN_SHA))) as z:
            (PAYLOAD / "uv" / "uv.exe").write_bytes(z.read("uv.exe"))
    else:
        for sh in (app / "installer" / "mac").glob("*.sh"):
            sh.chmod(0o755)
    print("staged", PAYLOAD)


def build_windows(v):
    iscc = shutil.which("ISCC") or next((str(p) for p in (Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
                                                          Path(r"C:\Program Files\Inno Setup 6\ISCC.exe")) if p.exists()), None)
    if not iscc:
        sys.exit("Inno Setup 6 isn't installed (ISCC.exe); the payload is staged in build/payload")
    DIST.mkdir(exist_ok=True)
    subprocess.run([iscc, f"/DAppVersion={v}", f"/DPayload={PAYLOAD}", f"/O{DIST}",
                    str(ROOT / "installer" / "windows" / "goodglass.iss")], check=True)
    out = DIST / "GoodGlassSetup.exe"
    print(out, f"{out.stat().st_size / 1e6:.0f} MB")


def run(*cmd):
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)


def build_mac():
    stage_dir = BUILD / "mac" / NAME
    shutil.rmtree(stage_dir.parent, ignore_errors=True)
    stage_dir.mkdir(parents=True)
    inst = stage_dir / f"Install {NAME}.app"
    run("osacompile", "-o", str(inst), str(ROOT / "installer" / "mac" / "installer.applescript"))
    resources = inst / "Contents" / "Resources"
    shutil.copytree(PAYLOAD / "app", resources / "payload" / "app", symlinks=True)
    shutil.copy2(ROOT / "installer" / "mac" / "install-mac.sh", resources / "payload" / "install-mac.sh")
    (resources / "payload" / "install-mac.sh").chmod(0o755)
    plist = str(inst / "Contents" / "Info.plist")
    run("plutil", "-replace", "CFBundleIdentifier", "-string", "nz.co.gbiz.goodglass.installer", plist)
    iconset = BUILD / "mac" / "GoodGlass.iconset"
    iconset.mkdir()
    for s in (16, 32, 128, 256, 512):
        for scale, suffix in ((1, ""), (2, "@2x")):
            run("sips", "-z", str(s * scale), str(s * scale), str(ROOT / "installer" / "mac" / "icon.png"),
                "--out", str(iconset / f"icon_{s}x{s}{suffix}.png"))
    run("iconutil", "-c", "icns", str(iconset), "-o", str(resources / "applet.icns"))
    subprocess.run(["plutil", "-remove", "CFBundleIconName", plist], capture_output=True)
    (resources / "Assets.car").unlink(missing_ok=True)
    run("codesign", "--force", "--deep", "--sign", "-", str(inst))
    # and its uninstaller: asks, then runs the installed copy's uninstall-mac.sh (it carries no files of its own)
    uninst = stage_dir / f"Uninstall {NAME}.app"
    run("osacompile", "-o", str(uninst), str(ROOT / "installer" / "mac" / "uninstaller.applescript"))
    run("plutil", "-replace", "CFBundleIdentifier", "-string", "nz.co.gbiz.goodglass.uninstaller",
        str(uninst / "Contents" / "Info.plist"))
    run("codesign", "--force", "--deep", "--sign", "-", str(uninst))
    shutil.copy2(ROOT / "installer" / "mac" / "Read me first.txt", stage_dir / "Read me first.txt")
    shutil.copy2(ROOT / "LICENSE.md", stage_dir / "LICENSE.txt")
    shutil.copy2(ROOT / "THIRD-PARTY.md", stage_dir / "THIRD-PARTY.md")
    DIST.mkdir(exist_ok=True)
    out = DIST / "GoodGlass-mac.zip"
    out.unlink(missing_ok=True)
    run("ditto", "-c", "-k", "--keepParent", str(stage_dir), str(out))  # keeps permissions and the signature
    script = (ROOT / "installer" / "install.sh").read_text("utf-8")  # it checks the zip it downloads is this one
    assert script.count('ZIP_SHA256=""') == 1
    (DIST / "install.sh").write_bytes(
        script.replace('ZIP_SHA256=""', f'ZIP_SHA256="{hashlib.sha256(out.read_bytes()).hexdigest()}"').encode("utf-8"))
    print(out, f"{out.stat().st_size / 1e6:.0f} MB")


def main():
    global DIST
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", action="store_true", help="only stage build/payload")
    ap.add_argument("--models", action="store_true", help="only put the face models in models/, to run from a checkout")
    ap.add_argument("--as-version", help="call this build another version (for testing updates)")
    ap.add_argument("--dist", type=Path, default=DIST, help="where the installer goes")
    ap.add_argument("--os", choices=["win", "mac"], default="win" if sys.platform == "win32" else "mac")
    a = ap.parse_args()
    if a.models:
        return get_models(ROOT / "models")
    v = version()  # stops here if the two version numbers differ
    DIST = a.dist.resolve()
    stage(a.os)
    if a.as_version:
        v = a.as_version
        stamp(v)
    if a.stage:
        return
    if a.os == "win" and sys.platform == "win32":
        build_windows(v)
    elif a.os == "mac" and sys.platform == "darwin":
        build_mac()
    else:
        sys.exit("build each installer on its own OS (CI does both); the payload is staged in build/payload")


if __name__ == "__main__":
    main()
