"""Mac only: press Cull's "Choose shoot folder…" in a real browser window, as a person would, and check that macOS's
folder picker opens in front and the chosen shoot comes back with its photos. GoodGlass must already be running.

  <venv python> tests/mac_picker_check.py <Safari | "Google Chrome"> <shoot folder> <screenshots folder>
                               [--fullscreen] [--old]

--old reports what happened without failing, for trying an older version.
Needs Accessibility and Screen Recording permission, which GitHub's Mac runners have.
"""
import json
import subprocess
import sys
import time
import urllib.error
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import desktop  # noqa: E402
from ci_check import BASE, api, make_samples  # noqa: E402

# Windows on screen, front first: [{owner, name, layer, x, y, w, h}]
WINDOWS = """ObjC.import('CoreGraphics'); ObjC.import('Foundation');
const l = ObjC.deepUnwrap(ObjC.castRefToObject($.CGWindowListCopyWindowInfo(1 | 16, 0)));
JSON.stringify(l.map(w => ({owner: w.kCGWindowOwnerName, name: w.kCGWindowName || "", layer: w.kCGWindowLayer,
  x: w.kCGWindowBounds.X, y: w.kCGWindowBounds.Y, w: w.kCGWindowBounds.Width, h: w.kCGWindowBounds.Height})))"""
# The middle of a button in an app's windows, found by its label through Accessibility
BUTTON = """function run([app, label]) {
  const p = Application('System Events').processes.byName(app);
  const todo = [p.windows]; let n = 0, seen = 0;
  while (todo.length && n++ < 400) {
    const kids = todo.shift();  // asked for all at once: one call per container, not one per element
    let roles, titles, descs;
    try { roles = kids.role(); titles = kids.title(); descs = kids.description(); } catch (err) { continue; }
    seen += roles.length;
    for (let i = 0; i < roles.length; i++) {
      if (roles[i] === 'AXButton' && [titles[i], descs[i]].some(t => (t || '').startsWith(label))) {
        const [x, y] = kids[i].position(), [w, h] = kids[i].size();
        return JSON.stringify([x + w / 2, y + h / 2]);
      }
      if (!['AXButton', 'AXStaticText', 'AXImage', 'AXToolbar', 'AXMenuButton', 'AXPopUpButton'].includes(roles[i])) todo.push(kids[i].uiElements);
    }
  }
  console.log('looked at ' + seen + ' elements in ' + n + ' containers');  // goes to stderr
  return 'null';
}"""
CLICK = """ObjC.import('CoreGraphics');
function run([x, y]) {
  const at = $.CGPointMake(Number(x), Number(y));
  for (const t of [5, 1, 2]) { $.CGEventPost(0, $.CGEventCreateMouseEvent(null, t, at, 0)); delay(0.1); }
}"""
KEYS = """on run argv
  tell application "System Events"
    keystroke "g" using {command down, shift down}
    delay 1.5
    keystroke (item 1 of argv)
    delay 1.5
    key code 36
    delay 1.5
    key code 36
  end tell
end run"""


def osa(script, *args, js=False):
    r = subprocess.run(["osascript", *(["-l", "JavaScript"] if js else []), "-e", script, *map(str, args)],
                       capture_output=True, text=True, timeout=45)
    if r.returncode:
        raise RuntimeError(r.stderr.strip())
    if r.stderr.strip():
        print("  ", r.stderr.strip())
    return r.stdout.strip()


def wait(what, fn, seconds=30, every=0.5):
    end = time.time() + seconds
    while time.time() < end:
        got = fn()
        if got:
            return got
        time.sleep(every)
    raise AssertionError(f"waited {seconds} s for {what}")


def windows():
    return [w for w in json.loads(osa(WINDOWS, js=True)) if w["layer"] < 20 and w["w"] > 200 and w["h"] > 150]


def picker_running():
    return subprocess.run(["pgrep", "-f", "choose folder with prompt"], capture_output=True, text=True).stdout.split()


def main():
    old, full = "--old" in sys.argv, "--fullscreen" in sys.argv
    browser, shoot, shots = [a for a in sys.argv[1:] if not a.startswith("--")]
    shoot, shots = Path(shoot).resolve(), Path(shots)
    shots.mkdir(parents=True, exist_ok=True)
    make_samples(shoot)
    tag = ("old-" if old else "") + browser.split()[-1].lower() + ("-full" if full else "")

    def snap(name):
        subprocess.run(["screencapture", "-x", str(shots / f"{tag}-{name}.png")], timeout=20)

    url = f"{BASE}/?view=cull"
    if browser == "Safari":
        subprocess.run(["open", "-a", "Safari", url], check=True)
    else:  # as desktop.open_window does, plus what a fresh runner needs (no first-run page; Accessibility sees the page)
        subprocess.run(["open", "-na", browser, "--args", f"--app={url}", "--window-size=1200,800", "--no-first-run",
                        "--no-default-browser-check", "--force-renderer-accessibility"], check=True)
    find = lambda: (lambda b: b if b != "null" else None)(osa(BUTTON, browser, "Choose shoot folder", js=True))  # noqa: E731
    try:
        at = wait("the Choose shoot folder button", find, 60, 2)
        if browser == "Safari":  # Chrome's app window is already in front; opening Chrome again adds a tab over it
            subprocess.run(["open", "-a", browser], check=True)
        if full:
            osa('tell application "System Events" to keystroke "f" using {command down, control down}')
            time.sleep(4)  # the animation
            at = wait("the button in full screen", find, 60, 2)
    finally:
        snap("1-page")
    had = windows()
    osa(CLICK, *json.loads(at), js=True)
    try:
        wait("the picker to start", picker_running, 15)
        wait("the picker's window", lambda: len(windows()) > len(had), 20)
        time.sleep(1)  # let it finish opening
    finally:
        snap("2-clicked")
        order = windows()
        front = osa('tell application "System Events" to name of first process whose frontmost is true')
        print(f"{browser}: frontmost app: {front!r}; windows, front first:")
        for w in order:
            print("  ", w)
    assert order[0]["owner"] != browser, f"the picker isn't in front of {browser}"
    osa(CLICK, order[0]["x"] + order[0]["w"] * 0.6, order[0]["y"] + 18, js=True)  # on its empty top edge: now it has the keyboard
    time.sleep(1)
    osa(KEYS, shoot)
    get = f"/api/shoot?folder={urllib.parse.quote(str(shoot))}"
    got = {}

    def ready():
        if api("/api/status")["indexing"]:
            return False
        try:
            got.update(api(get, timeout=120))
        except urllib.error.HTTPError:  # not chosen yet
            return False
        return len(got["shots"]) >= 6 or old
    try:
        wait("the picker to close", lambda: not picker_running(), 20)
        time.sleep(5)  # the index run takes a moment to start
        wait("the chosen shoot's photos", ready, 240, 3)
        time.sleep(4)  # the page asks again every few seconds
    finally:
        snap("3-chosen")
        print(f"{browser}: {shoot} chosen; it shows {len(got.get('shots', []))} shots, {got.get('unindexed')} still to read")
    if old:
        return
    # Cancel isn't an error; anything else is, and the page shows it
    assert desktop._osascript("error number -128") is None
    try:
        desktop._osascript('error "no luck"')
        raise AssertionError("a failed picker was swallowed")
    except desktop.PickerError as e:
        assert "no luck" in str(e)


if __name__ == "__main__":
    main()
