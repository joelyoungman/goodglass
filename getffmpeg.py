"""Fetch ffmpeg and ffprobe for this copy of GoodGlass, from the people who build them. Run by the installers:

  <venv python> getffmpeg.py <folder>      # usually <install folder>/ffmpeg

They're separate GPL programs that GoodGlass runs, so the installers don't carry them: each computer downloads its own.
One pinned build each, checked against its SHA-256. Already there from last time: nothing is downloaded. Needed only
for videos, so failing here never fails an install. To move to a newer build, change the address and the hash together.
"""
import hashlib
import io
import os
import sys
import urllib.request
import zipfile
from pathlib import Path

# builds with libx264 plus the GPU encoder (NVENC on Windows, VideoToolbox on a Mac)
BUILDS = {
    "win32": [("https://github.com/GyanD/codexffmpeg/releases/download/7.1.1/ffmpeg-7.1.1-essentials_build.zip",
               "04861d3339c5ebe38b56c19a15cf2c0cc97f5de4fa8910e4d47e5e6404e4a2d4", ["ffmpeg.exe", "ffprobe.exe"])],
    "darwin": [("https://ffmpeg.martin-riedl.de/download/macos/arm64/1795207104_9.1/ffmpeg.zip",
                "1f66e9a690a7f1c9e60b012379f8869c11818d1797f45b21dbb2f2564ba61ae1", ["ffmpeg"]),
               ("https://ffmpeg.martin-riedl.de/download/macos/arm64/1795207104_9.1/ffprobe.zip",
                "6ef2df5f575042923a28537ab37adf936f28bf3e7b85de23a1447ed447ec1dbd", ["ffprobe"])],
}


def fetch(folder):
    folder = Path(folder)
    builds = BUILDS[sys.platform]
    have = folder / "build.txt"  # which build is here: written last, so a half-finished download is done again
    want = "\n".join(sha for _, sha, _ in builds)
    if have.is_file() and have.read_text("utf-8").strip() == want and all((folder / t).is_file() for _, _, ts in builds for t in ts):
        print("ffmpeg is already here")
        return
    try:
        import truststore  # the computer's own trusted certificates (uv's Python may lack some)

        truststore.inject_into_ssl()
    except ImportError:
        pass
    folder.mkdir(parents=True, exist_ok=True)
    have.unlink(missing_ok=True)
    for url, sha, tools in builds:
        print("downloading", url, flush=True)
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "GoodGlass-setup"}), timeout=60) as r:
            data = r.read()
        if hashlib.sha256(data).hexdigest() != sha:
            raise OSError(f"{url} isn't the file that was expected (checksum mismatch)")
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for tool in tools:
                member = next(m for m in z.namelist() if m.rsplit("/", 1)[-1] == tool)
                part = folder / (tool + ".part")
                part.write_bytes(z.read(member))
                part.chmod(0o755)
                os.replace(part, folder / tool)
    have.write_text(want, "utf-8")
    print("ffmpeg is ready")


if __name__ == "__main__":
    try:
        fetch(sys.argv[1])
    except Exception as e:
        print(f"couldn't get ffmpeg: {e}. Photos work without it; videos need it. Run the installer again to retry.")
        sys.exit(1)
