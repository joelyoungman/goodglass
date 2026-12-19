"""End-to-end check of an installed copy: make a sample folder, add it as a location, index it through the app, then
search it and make a playable copy of its video. Run with the installed app's Python, from its app folder:

  <venv python> tests/ci_check.py [sample folder] [--move-to <new data folder>]

--move-to then moves the data folder there with Settings' Move data (the app quits, copies, checks and comes back),
checks the library still searches from the new folder, and removes the old copy.

Starts the app on its port unless it's already answering (the Mac CI opens it like a double-click first).
Indexing needs the image model: the first run downloads it (4.3 GB).
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import desktop  # noqa: E402

PORT = int(os.environ.get("MEDIA_INDEX_PORT", 8000))
BASE = f"http://localhost:{PORT}"


def api(path, body=None, timeout=60):
    req = urllib.request.Request(BASE + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "X-Media-Index": "1"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def up():
    try:
        return api("/api/ping", timeout=2).get("app") == "media-index"
    except OSError:
        return False


def make_samples(folder):
    from PIL import Image, ImageDraw

    folder.mkdir(parents=True, exist_ok=True)
    shapes = {"red_square": ("white", "red", "rect"), "blue_circle": ("white", "blue", "ellipse"),
              "green_field": ("#2e8b2e", None, None), "night_sky": ("#05051a", "white", "stars"),
              "yellow_sun": ("#87ceeb", "yellow", "ellipse"), "orange_triangle": ("white", "orange", "tri")}
    for name, (bg, fg, kind) in shapes.items():
        im = Image.new("RGB", (800, 600), bg)
        d = ImageDraw.Draw(im)
        if kind == "rect":
            d.rectangle([250, 150, 550, 450], fill=fg)
        elif kind == "ellipse":
            d.ellipse([250, 150, 550, 450], fill=fg)
        elif kind == "tri":
            d.polygon([(400, 120), (620, 480), (180, 480)], fill=fg)
        elif kind == "stars":
            for i in range(80):
                x, y = (i * 97) % 800, (i * 53) % 600
                d.ellipse([x, y, x + 3, y + 3], fill=fg)
        im.save(folder / f"{name}.jpg", quality=92)
    ffmpeg = desktop.tool("ffmpeg")
    assert ffmpeg, "ffmpeg isn't bundled or on PATH"
    subprocess.run([ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=3:size=640x360:rate=25",
                    "-c:v", "mpeg4", str(folder / "clip.avi")], check=True)  # .avi: browsers can't play it, so a copy is made
    return folder


def search_red(where):
    # the first search after a start loads the image model (minutes on a slow CI runner)
    hits = api("/api/search?q=" + urllib.request.quote("a red square") + "&k=3&media=photos", timeout=600)
    print(f"search 'a red square' ({where}):", [h["name"] for h in hits])
    assert hits and hits[0]["name"] == "red_square.jpg", "search didn't find the red square first"


def move_data(to):
    before = api("/api/move-data")
    st0 = api("/api/status")
    print("data:", before["data"], before["size"], "bytes; movable:", before["movable"], before["why"] or "")
    assert before["movable"], before["why"]
    plan = api("/api/move-data", {"to": str(to)})
    print("move plan:", plan)
    assert not plan["problems"], plan["problems"]
    api("/api/move-data", {"to": plan["to"], "go": True})
    for _ in range(60):  # it quits...
        if not up():
            break
        time.sleep(0.5)
    for _ in range(600):  # ...and comes back from the new folder
        if up():
            break
        time.sleep(1)
    assert up(), "the app didn't come back after moving its data"
    after = api("/api/move-data")
    print("after:", after)
    assert after["last"].get("ok"), after["last"]
    assert desktop.same_path(after["data"], plan["to"]), "the app isn't using the new folder"
    st = api("/api/status")
    assert (st["photos"], st["videos"]) == (st0["photos"], st0["videos"]), (st0, st)
    search_red("after the move")
    assert Path(before["data"]).exists(), "the old copy went before it was asked to"
    print("remove old:", api("/api/move-data", {"remove_old": before["data"]}))
    assert not Path(before["data"]).exists(), "the old copy is still there"
    assert api("/api/move-data")["last"].get("old_removed")


def main():
    args = sys.argv[1:]
    move_to = None
    if "--move-to" in args:
        i = args.index("--move-to")
        move_to = Path(args[i + 1])
        del args[i:i + 2]
    folder = Path(args[0]) if args else Path(tempfile.mkdtemp()) / "Sample shoot"
    make_samples(folder)
    print("platform:", sys.platform, "| data:", desktop.DATA_DIR, "| ffmpeg:", desktop.tool("ffmpeg"))
    print("encoders:", [e[1] for e in desktop.h264_encoders()])
    proc = None
    if not up():
        proc = subprocess.Popen([sys.executable, str(HERE / "webui.py")], cwd=str(HERE))
        for _ in range(120):
            if up():
                break
            time.sleep(0.5)
        assert up(), "the app didn't start"
    try:
        print("added:", api("/api/location", {"action": "add", "path": str(folder)}))
        api("/api/index", {})
        t0 = time.time()
        while True:
            time.sleep(5)
            st = api("/api/status")
            if not st["indexing"] and time.time() - t0 > 10:
                break
            print(f"  {int(time.time() - t0)} s: {st.get('progress', '')[:120]}", flush=True)
            assert time.time() - t0 < 3600, "indexing took over an hour"
        log = desktop.DATA_DIR / "index-log.txt"
        if log.exists():
            print(log.read_text("utf-8", "replace")[-3000:])
        st = api("/api/status")
        print("status:", {k: st[k] for k in ("photos", "videos", "videos_unreadable", "unreadable")})
        assert st["photos"] >= 6, "photos weren't indexed"
        assert st["videos"] >= 1, "the video wasn't indexed"
        search_red("first index")
        video = str(folder / "clip.avi")
        for _ in range(120):
            prep = api("/api/videoprep?path=" + urllib.request.quote(video))
            if prep.get("ready") or prep.get("error"):
                break
            time.sleep(1)
        print("video copy:", prep)
        assert prep.get("ready"), "couldn't make a playable copy of the video"
        if move_to:
            move_data(move_to)
        print("ALL GOOD")
    finally:
        if proc:
            proc.terminate()
        if move_to:  # the app the move started again isn't this script's child
            try:
                api("/api/quit", {})
            except OSError:
                pass


if __name__ == "__main__":
    main()
