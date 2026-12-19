"""End-to-end check of the Update button, over an installed copy that already has a library (run ci_check.py first):

  python3 tests/update_check.py --release <folder with the new installers>      # a pretend release, served from here
  python3 tests/update_check.py --release <folder> --version 99.0.0 --broken    # one whose library setup fails
  python3 tests/update_check.py --live                                          # the real latest release on GitHub

Runs with any Python 3.10+ except the installed app's own, which the update replaces. It opens the installed app, switches
the MCP service on, presses Update the way the page does, waits for the new version to answer, and checks that the
library, settings, data folder and MCP service came through and that search still works. With --broken it checks the old
version comes back instead, with its library, and says why.
"""
import argparse
import functools
import http.server
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

WIN = sys.platform == "win32"
HOME = (Path(os.environ["LOCALAPPDATA"]) / "GoodGlass" if WIN
        else Path.home() / "Library" / "Application Support" / "GoodGlass")
PORT = int(os.environ.get("MEDIA_INDEX_PORT", 8000))


def api(path, body=None, timeout=60):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "X-Media-Index": "1"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def running():
    """The version answering on the port, or None."""
    try:
        return api("/api/ping", timeout=2).get("version")
    except (OSError, ValueError):
        return None


def wait_for(what, test, seconds):
    end = time.time() + seconds
    while time.time() < end:
        got = test()
        if got:
            return got
        time.sleep(1)
    sys.exit(f"FAILED: {what} (waited {seconds} s)")


def on_disk():
    return re.search(r'^VERSION = "([^"]+)"', (HOME / "app" / "webui.py").read_text("utf-8"), re.M).group(1)


def serve(folder, version):
    """A pretend GitHub: /releases/latest answers like the API, and the files download from the same place."""
    class Handler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.path.endswith("/releases/latest"):
                return super().do_GET()
            base = f"http://127.0.0.1:{self.server.server_port}"
            body = json.dumps({"tag_name": f"v{version}", "body": "- A test release", "assets": [
                {"name": f.name, "browser_download_url": f"{base}/{f.name}"} for f in folder.iterdir()]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(folder)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}"


def snapshot():
    st, se = api("/api/status"), api("/api/settings")
    pointer = HOME / "data-location.txt"
    return {"photos": st["photos"], "videos": st["videos"], "data": se["data_folder"], "library": se["library"],
            "mcp": se["mcp"], "tips": se.get("tips"), "pointer": pointer.read_text("utf-8-sig").strip() if pointer.exists() else None}


def check_put_back(old, before, marker):
    wait_for("the app didn't stop for the update", lambda: not running(), 600)
    wait_for("the old version didn't come back", running, 600)
    assert on_disk() == running() == old and marker.exists(), "that isn't the old copy"
    why = api("/api/version")["update_error"]
    print("it says:", why)
    assert why, "nothing says the update failed"
    after = snapshot()
    assert after == before, (before, after)
    api("/api/update-seen", {})
    assert not api("/api/version")["update_error"]
    api("/api/settings", {"mcp": False, "tips": True})
    api("/api/quit", {})
    print("PUT BACK", old, "after a failed update: ALL GOOD")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--release", type=Path, help="folder with GoodGlassSetup.exe, or GoodGlass-mac.zip and install.sh")
    ap.add_argument("--version", help="the version those installers are")
    ap.add_argument("--live", action="store_true", help="update from the real latest release")
    ap.add_argument("--broken", action="store_true", help="make the installer's library setup fail")
    a = ap.parse_args()
    env = {**os.environ, "MEDIA_INDEX_NO_BROWSER": "1"}
    if a.broken:
        env["UV_CONCURRENT_DOWNLOADS"] = "broken"  # uv refuses to start with that
    if a.release:
        base = serve(a.release.resolve(), a.version)
        env |= {"MEDIA_INDEX_RELEASES": base, "MEDIA_INDEX_ZIP": f"{base}/GoodGlass-mac.zip"}
    elif not a.live:
        sys.exit("say --release <folder> or --live")

    old = on_disk()
    if running():  # it must start with the settings above
        api("/api/quit", {})
        wait_for("the app didn't quit", lambda: not running(), 30)
    if WIN and a.release and not a.broken:  # 2.0.0 started the installer from its own app folder, which Windows then won't rename
        page = HOME / "app" / "webui.py"
        was = page.read_text("utf-8")
        assert was.count(", cwd=str(Path(target).parent)") == 1
        page.write_text(was.replace(", cwd=str(Path(target).parent)", ""), "utf-8")
    py = HOME / "venv" / ("Scripts/pythonw.exe" if WIN else "bin/python")
    log = open(Path(os.environ.get("RUNNER_TEMP") or HOME) / "before-update.log", "w")
    subprocess.Popen([str(py), str(HOME / "app" / "webui.py"), "--restarted"], cwd=HOME / "app", env=env, stdout=log, stderr=log,
                     **({"creationflags": 0x00000008 | 0x00000200} if WIN else {"start_new_session": True}))
    wait_for("the installed app didn't start", running, 120)
    api("/api/settings", {"mcp": True, "tips": False})
    wait_for("the MCP service didn't start", lambda: api("/api/settings")["mcp_running"], 60)
    before = snapshot()
    print("before:", old, before)
    assert before["photos"] >= 6, "nothing is indexed: run ci_check.py first"

    check = api("/api/checkupdate")
    print("check:", check)
    new = check["latest"]
    assert check["changes"] and new != old, "the app doesn't see the new version"
    marker = HOME / "app" / "this-copy.txt"  # goes with the old version's folder
    marker.write_text("old", "utf-8")
    print("update:", api("/api/update", {}, timeout=600))
    if a.broken:
        return check_put_back(old, before, marker)
    wait_for(f"version {new} didn't come up", lambda: running() == new, 1500)
    assert on_disk() == new and not marker.exists() and not (HOME / "app-old").exists()

    after = snapshot()
    print("after:", new, after)
    assert after == before, "something changed in the update"
    assert (Path(after["data"]) / "media-index.db").is_file(), "the index is missing"
    wait_for("the MCP service didn't come back", lambda: api("/api/settings")["mcp_running"], 120)
    assert not api("/api/checkupdate")["changes"], "it still offers the update after updating"
    hits = api("/api/search?q=a%20red%20square&k=3&media=photos", timeout=600)
    assert hits and hits[0]["name"] == "red_square.jpg", hits
    api("/api/settings", {"mcp": False, "tips": True})
    api("/api/quit", {})
    print(f"UPDATED {old} -> {new}: ALL GOOD")


if __name__ == "__main__":
    main()
