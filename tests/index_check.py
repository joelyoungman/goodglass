"""Checks that reading photos never gets stuck, never forgets what it couldn't see, and never goes where it shouldn't.
Uses a scratch data folder, made-up photos, a made-up image model and a server in here instead of Hugging Face: nothing
comes from the internet, and the real library is never touched:

  <venv python> tests/index_check.py [case ...]

The face case needs the face models: this copy's models/ folder, the main checkout's, or GOODGLASS_MODELS.
"""
import contextlib
import hashlib
import http.server
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import types
from pathlib import Path

SCRATCH = Path(os.path.realpath(tempfile.mkdtemp(prefix="goodglass-index-check-")))
SMALL = {"config.json": b'{"made": "up"}', "tokenizer.json": b"x" * 5000}


class Host(http.server.BaseHTTPRequestHandler):
    """Hugging Face, as far as small files go. status: what it answers instead."""
    status, asked = None, []

    def do_GET(self):
        name = self.path.rsplit("/", 1)[-1]
        self.asked.append(name)
        if self.status or name not in SMALL:
            return self.send_error(self.status or 404)
        self.send_response(200)
        self.send_header("Content-Length", str(len(SMALL[name])))
        self.end_headers()
        self.wfile.write(SMALL[name])

    def log_message(self, *args):
        pass


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Host)
server.daemon_threads = True
threading.Thread(target=server.serve_forever, daemon=True).start()
(SCRATCH / "data").mkdir()
os.environ.update(MEDIA_INDEX_DATA=str(SCRATCH / "data"), HF_HOME=str(SCRATCH / "data" / "image-model"), MEDIA_LIBRARY="",
                  MEDIA_DRIVE_ROOT="", HF_ENDPOINT=f"http://127.0.0.1:{server.server_port}", HF_HUB_OFFLINE="0", NO_PROXY="127.0.0.1")
APP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP))
import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

import desktop  # noqa: E402
import mediaindex as mi  # noqa: E402

assert desktop.inside(mi.DB_PATH, SCRATCH) and desktop.inside(desktop.HF_HOME, SCRATCH), "not the scratch folders"


def find_models():
    git = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=APP, capture_output=True, text=True).stdout.strip()
    for folder in (os.environ.get("GOODGLASS_MODELS"), mi.MODELS, git and (APP / git).resolve().parent / "models"):
        if folder and (Path(folder) / "face_landmarker.task").is_file():
            return Path(folder)
    return None


MODELS = find_models()
if MODELS:
    mi.MODELS = MODELS


# ---------- helpers ----------

@contextlib.contextmanager
def swap(where, **new):
    """Set attributes for a while."""
    old = {k: getattr(where, k) for k in new}
    for k, v in new.items():
        setattr(where, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(where, k, v)


def embed(images):
    """Stands in for the image model. Loading the real one writes to the database, so nobody may be writing to it now."""
    db = sqlite3.connect(mi.DB_PATH, timeout=0.2)
    try:
        db.execute("BEGIN IMMEDIATE")
        db.rollback()
    except sqlite3.OperationalError as e:
        raise AssertionError(f"the image model is loaded while a write is open ({e}): the real one would wait for itself") from e
    finally:
        db.close()
    mi._check_model_revision()
    return np.eye(1152, dtype=np.float32)[:len(images)]


mi.embed_images = embed
mi.take_index_lock = lambda: True  # kept until the process ends, and the checks run more than once


def fresh(name):
    """An empty index, no locations and no shoots; a folder for this case's photos."""
    (SCRATCH / "db").mkdir(exist_ok=True)
    mi.DB_PATH = SCRATCH / "db" / f"{name}.db"
    if hasattr(mi, "_schema_ready"):
        mi._schema_ready = False
    for p in (mi.LOCATIONS_PATH, mi.SHOOTS_PATH, mi.IGNORED_PATH):
        p.unlink(missing_ok=True)
    mi._locations_cache["mtime"] = mi._shoots_cache["mtime"] = None
    folder = SCRATCH / name
    folder.mkdir()
    return folder


def photo(path, seed=0):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(np.random.default_rng(seed).integers(0, 255, (90, 120, 3), np.uint8)).save(path)
    return path


def rows(table, column="path"):
    return sorted(r[0] for r in mi.open_db().execute(f"SELECT {column} FROM {table}"))


def names(paths):
    return sorted(Path(p).name for p in paths)


def refuse(*folders):
    """os.scandir as it is when access to these folders is refused."""
    real, bad = os.scandir, [os.path.normcase(str(f)) for f in folders]

    def scandir(path="."):
        if os.path.normcase(str(path)) in bad:
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)
    return swap(os, scandir=scandir)


def raises(kind, fn, *words):
    try:
        got = fn()
    except kind as e:
        assert all(w in str(e) for w in words), f"it says: {e}"
        return str(e)
    raise AssertionError(f"nothing was refused: {got}")


def fake_videos():
    """Videos without ffmpeg: every file gives two frames."""
    frame = Image.new("RGB", (32, 32))
    return swap(mi, _video_frames=lambda p: ((3.0, 32, 32, None), [(0.5, frame), (1.5, frame)]),
                desktop=types.SimpleNamespace(**{**vars(desktop), "tool": lambda name: name}))


# ---------- the checks ----------

def first_run_bad_photo():
    """An early photo that can't be read doesn't stop the first run."""
    folder = fresh("badphoto")
    (folder / "a.jpg").write_bytes(b"not a photo")
    photo(folder / "b.jpg")
    mi.index([str(folder)])
    assert names(rows("photos")) == ["b.jpg"] and names(rows("errors")) == ["a.jpg"]


def first_run_videos_only():
    folder = fresh("videosonly")
    (folder / "a.mp4").write_bytes(b"1")
    (folder / "b.mp4").write_bytes(b"2")
    with fake_videos():
        mi.index([str(folder)])
        mi.index_videos([str(folder)])
    assert names(rows("videos")) == ["a.mp4", "b.mp4"] and len(rows("video_frames")) == 4


@contextlib.contextmanager
def in_use(*paths, error=None):
    """These files can't be opened, as when another program has them or their drive went away."""
    import builtins

    real, bad = open, [os.path.normcase(str(p)) for p in paths]

    def opens(file, *args, **kw):
        if isinstance(file, (str, os.PathLike)) and os.path.normcase(str(file)) in bad:
            raise error or PermissionError(13, "The process cannot access the file because it is being used by another process")
        return real(file, *args, **kw)
    with swap(builtins, open=opens):
        yield


def cant_open_just_now():
    """A photo or video that can't be opened for a moment keeps its row, names and stars, isn't called unreadable, and is
    read next time. A damaged one still is unreadable."""
    folder = fresh("inuse")
    a, new, video = photo(folder / "a.jpg"), folder / "new.jpg", folder / "v.mp4"
    video.write_bytes(b"1")
    frame = Image.new("RGB", (32, 32))

    def ffmpeg(path, *args):  # fails without a word when it can't open the file, or the file is damaged
        try:
            with open(path, "rb") as f:
                return None if f.read().startswith(b"bad") else frame
        except OSError:
            return None
    everything = lambda: (mi.index([str(folder)]), mi.add_details([str(folder)]), mi.add_face_sharpness([str(folder)]),
                          mi.add_expressions([str(folder)]), mi.add_lens([str(folder)]), mi.index_videos([str(folder)]))
    one = lambda sql: mi.open_db().execute(sql).fetchone()
    tools = types.SimpleNamespace(**{**vars(desktop), "tool": lambda name: name})
    face = [(0.1, 0.1, 0.5, 0.5, 0.9, None)]
    with swap(mi, desktop=tools, video_frame=ffmpeg, video_meta=lambda p: (3.0, 32, 32, None), find_faces=lambda img: face,
              face_expressions=lambda img, boxes, big=None: [(0, None, None, None)] * len(boxes)):
        everything()
        db = mi.open_db()
        db.execute("UPDATE faces SET person = 'Sam'")
        db.commit()
        mi.mark_shots([mi.shot_key(str(a))], rating=5)
        was = one("SELECT * FROM photos"), one("SELECT * FROM videos"), one("SELECT * FROM video_frames")
        assert was[0] and was[1] and was[2]

        photo(a, 1)  # edited, and still open in the editor
        photo(new, 2)
        video.write_bytes(b"22")
        for error in (None, OSError(22, "Invalid argument"), FileNotFoundError(2, "No such file"), OSError(5, "Input/output error")):
            with in_use(a, new, video, error=error):
                everything()
            assert (one("SELECT * FROM photos"), one("SELECT * FROM videos"), one("SELECT * FROM video_frames")) == was
            assert not rows("errors") and rows("photos") == [str(a)] and rows("faces", "person") == ["Sam"]
            assert one("SELECT rating FROM marks") == (5,)

        # indexed, but in use when its faces are read again: names stay, and nothing is marked as done
        db.execute("UPDATE photos SET details_v = NULL, face_sharpness = NULL, expressions_v = NULL, lens_v = NULL")
        db.commit()
        os.utime(a, (was[0][1], was[0][1]))
        db.execute("UPDATE photos SET size = ?", (a.stat().st_size,))
        db.execute("UPDATE photos SET mtime = ?", (a.stat().st_mtime,))
        db.commit()
        for version in (None, mi.DETAILS_V):  # each step on its own too
            db.execute("UPDATE photos SET details_v = ?", (version,))
            db.commit()
            with in_use(a):
                mi.add_details([str(folder)])
                mi.add_face_sharpness([str(folder)])
                mi.add_expressions([str(folder)])
                mi.add_lens([str(folder)])
            assert one("SELECT details_v, face_sharpness, expressions_v, lens_v FROM photos") == (version, None, None, None)
            assert rows("faces", "person") == ["Sam"]

        # an earlier version's "can't open" is tried again
        db.execute("INSERT INTO errors (path, mtime, size, error) VALUES (?, ?, ?, 'can''t open: in use')",
                   (str(new), new.stat().st_mtime, new.stat().st_size))
        db.execute("UPDATE photos SET mtime = 1, details_v = NULL")
        db.commit()
        everything()
        assert names(rows("photos")) == ["a.jpg", "new.jpg"] and not rows("errors") and "Sam" in rows("faces", "COALESCE(person, '')")
        assert one("SELECT size FROM videos") == (2,)

        # damaged: not a picture, cut short, empty, a RAW that isn't one; and a photo that was fine before
        whole = a.read_bytes()
        (folder / "cut.jpg").write_bytes(whole[:len(whole) // 2])
        (folder / "text.jpg").write_bytes(b"hello")
        (folder / "empty.png").write_bytes(b"")
        (folder / "raw.cr2").write_bytes(b"hello")
        a.write_bytes(b"bad")
        video.write_bytes(b"bad")
        everything()
        assert names(rows("errors")) == ["a.jpg", "cut.jpg", "empty.png", "raw.cr2", "text.jpg"], rows("errors")
        assert names(rows("photos")) == ["new.jpg"] and one("SELECT frames FROM videos") == (0,) and not rows("video_frames")
        assert not [r for r in rows("faces") if r == str(a)]


def mac_leftovers():
    """macOS's "._" files are never read, and go from an index that has them, however many."""
    folder = fresh("leftovers")
    photo(folder / "a.jpg")
    for i in range(60):
        (folder / f"._{i}.jpg").write_bytes(b"\0\5\x16\7")
    (folder / "._v.mp4").write_bytes(b"\0")
    assert names(mi.find_photos([folder])) == ["a.jpg"] and not list(mi._walk_videos(str(folder)))
    db = mi.open_db()
    db.executemany("INSERT INTO errors (path, mtime, size, error) VALUES (?, 1, 4, 'damaged')", [(str(folder / f"._{i}.jpg"),) for i in range(60)])
    db.commit()
    mi.index([str(folder)])
    assert not rows("errors") and names(rows("photos")) == ["a.jpg"]


def face_models_any_path():
    """The face models load from a folder with accents and another alphabet, and find the same as OpenCV does by path."""
    if not MODELS:
        return "SKIPPED: no face models here"
    import cv2
    import matplotlib

    img = Image.open(Path(matplotlib.get_data_path()) / "sample_data" / "grace_hopper.jpg").convert("RGB")
    bgr = cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)
    assert str(MODELS).isascii(), "needs the face models in a plain folder to compare with"
    det = cv2.FaceDetectorYN.create(str(MODELS / "face_detection_yunet_2023mar.onnx"), "", (320, 320), 0.8, 0.3, 5000)
    rec = cv2.FaceRecognizerSF.create(str(MODELS / "face_recognition_sface_2021dec.onnx"), "")
    det.setInputSize(img.size)
    by_path = det.detect(bgr)[1]
    vector = rec.feature(rec.alignCrop(bgr, by_path[0])).ravel()
    found = {}
    for folder in (MODELS, SCRATCH / "José Łódź 写真"):
        if folder != MODELS:
            shutil.copytree(MODELS, folder)
        with swap(mi, MODELS=folder, _face_models=threading.local()):
            faces = mi.find_faces(img)
            box = faces[0][:4]
            found[folder] = (faces, mi.face_turn(img, box), mi.face_expressions(img, [box]))
            if (folder / mi.OBJECT_MODEL).is_file():  # the object detector loads from there too, and sees her
                assert any(n == "person" and sc > 0.5 for n, sc, _ in mi.find_objects(img)), mi.find_objects(img)
    for faces, turn, looks in found.values():
        assert len(faces) == len(by_path) == 1
        assert np.allclose([faces[0][0] * img.width, faces[0][1] * img.height, faces[0][2] * img.width, faces[0][3] * img.height], by_path[0][:4], atol=1e-3)
        assert np.array_equal(faces[0][5], vector / np.linalg.norm(vector))
        assert turn is not None and looks[0][0] == 1 and looks[0][2] is not None
    (a, ta, la), (b, tb, lb) = found.values()
    assert a[0][:5] == b[0][:5] and ta == tb and la == lb, (la, lb)


def unreadable_subfolder():
    """Photos, names and videos under a folder that can't be read just now are kept; really deleted ones go."""
    folder = fresh("refusedsub")
    kept, gone = photo(folder / "sub" / "deep" / "kept.jpg"), photo(folder / "gone.jpg", 1)
    photo(folder / "here.jpg", 2)
    for v in ("sub/kept.mp4", "gone.mp4"):
        (folder / v).write_bytes(b"1")
    with fake_videos():
        mi.index([str(folder)])
        mi.index_videos([str(folder)])
        db = mi.open_db()
        db.execute("INSERT INTO faces (path, x, y, w, h, person) VALUES (?, 0, 0, 1, 1, 'Sam')", (str(kept),))
        db.commit()
        gone.unlink()
        (folder / "gone.mp4").unlink()
        with refuse(folder / "sub"):
            mi.index([str(folder)])
            mi.index_videos([str(folder)])
        assert names(rows("photos")) == ["here.jpg", "kept.jpg"], rows("photos")
        assert rows("faces", "person") == ["Sam"] and names(rows("videos")) == ["kept.mp4"]
        shutil.rmtree(folder / "sub")  # deleted for real: forgotten
        mi.index([str(folder)])
        mi.index_videos([str(folder)])
    assert names(rows("photos")) == ["here.jpg"] and not rows("faces") and not rows("videos")


def photos_in_data_folder():
    """No location or shoot inside the data folder, and whoever deletes a folder can ask what photos are in it."""
    folder = fresh("guard")
    inside = photo(mi.DATA / "my shoot" / "a.jpg").parent
    raises(ValueError, lambda: mi.add_shoot(inside), "own data folder")
    raises(ValueError, lambda: mi.add_location(inside), "own data folder")
    assert not mi.shoots() and not mi.locations()
    loc, shoot = photo(folder / "old" / "loc" / "a.jpg").parent, photo(folder / "old" / "shoot" / "a.jpg").parent
    other = photo(folder / "older" / "a.jpg").parent
    mi.add_location(loc)
    mi.add_shoot(shoot)
    mi.add_shoot(other)
    assert mi.photos_inside(folder / "old") == [loc, shoot] and mi.photos_inside(str(shoot)) == [shoot]
    assert mi.photos_inside(loc / "deeper") == []
    shutil.rmtree(inside)


def own_previews():
    """GoodGlass's data folder is never read for photos, and previews indexed before are forgotten."""
    fresh("ownprev")
    thumb = photo(mi.DATA / "thumbs" / "t.jpg")
    (mi.DATA / "thumbs" / "video").mkdir()
    (mi.DATA / "thumbs" / "video" / "v.mp4").write_bytes(b"1")
    top = photo(SCRATCH / "ownprev" / "a.jpg").parent
    found = list(mi.find_photos([SCRATCH]))
    assert thumb not in found and top / "a.jpg" in found, "a preview was found"
    assert not list(mi.find_photos([mi.DATA])) and not [p for p, _ in mi._walk_videos(str(SCRATCH)) if "thumbs" in p]
    db, mine = mi.open_db(), str(mi.DATA / "put here by hand" / "x.jpg")
    db.executemany("INSERT INTO photos (path, mtime, size) VALUES (?, 1, 1)", [(str(thumb),), (mine,)])
    db.commit()
    mi.forget_vanished(db, [str(SCRATCH)], {str(p) for p in found}, 2, [str(mi.DATA)])
    assert rows("photos") == [mine]  # not a preview: left alone


def refused_top_folder():
    """A folder GoodGlass may not read says so, rather than looking empty. The others are still read."""
    folder = fresh("refusedtop")
    good, bad = photo(folder / "good" / "a.jpg").parent, photo(folder / "bad" / "b.jpg").parent
    with refuse(bad):
        for add in (mi.add_shoot, mi.add_location):
            raises(ValueError, lambda: add(bad), "isn't allowed to look in", str(bad))
        assert not mi.shoots() and not mi.locations()
        said = raises(mi.FolderRefused, lambda: mi.run_index(types.SimpleNamespace(folders=[str(bad)])), str(bad))
        assert mi.stop_reason(mi.FolderRefused(said)) == said  # in plain words, as the app shows it
        with swap(mi, add_details=lambda f: None):
            raises(mi.FolderRefused, lambda: mi.run_index(types.SimpleNamespace(folders=[str(bad), str(good)])), str(bad))
        assert names(rows("photos")) == ["a.jpg"]
    assert mi.folder_problem(bad) is None and mi.folder_problem(folder / "not there") is None
    return said


def similar_stays_home():
    """similar() never touches a path outside the index, locations and shoots: not even to see if it's there."""
    folder = fresh("similar")
    mi.add_location(folder)
    a, new = photo(folder / "a.jpg"), photo(folder / "new.jpg", 1)
    outside = photo(SCRATCH / "elsewhere" / "x.jpg")
    mi.index([str(folder)])
    touched = []

    def watch(fn):
        def watched(path, *args, **kw):
            if any(w in str(path) for w in ("evil", "elsewhere")):
                touched.append((fn.__name__, str(path)))
                raise OSError("touched")
            return fn(path, *args, **kw)
        return watched
    with swap(os, stat=watch(os.stat), lstat=watch(os.lstat), scandir=watch(os.scandir)), \
            swap(os.path, realpath=watch(os.path.realpath)), swap(mi, open_image=watch(mi.open_image)):
        for bad in (r"\\evil\s\x.jpg", "//evil/s/x.jpg", r"\\?\UNC\evil\s\x.jpg", r"\\evil", str(outside), "evil.jpg", "", None,
                    str(folder / ".." / "elsewhere" / "x.jpg")):
            try:
                mi.similar(bad)
            except ValueError:
                pass
            except OSError:
                pass  # caught below
            else:
                raise AssertionError(f"{bad} was accepted")
            assert not touched, touched
        assert mi.similar(str(a))  # indexed
        photo(folder / "later.jpg", 3)
        assert mi.similar(str(folder / "later.jpg"))  # not indexed yet, in a location
    db = mi.open_db()  # an indexed path is fine wherever it is: only its row is read
    db.execute("UPDATE photos SET path = ? WHERE path = ?", (r"\\evil\s\n.jpg", str(new)))
    db.commit()
    assert mi.similar(r"\\evil\s\n.jpg")


def download_words():
    """"It isn't there" and "you're offline" are different messages."""
    with swap(mi, DOWNLOAD_PATIENCE=0), swap(Host, status=404):
        gone = raises(mi.DownloadFailed, mi.download_model, "404", "internet connection is fine")
    with swap(mi, DOWNLOAD_PATIENCE=0), swap(Host, status=503):
        raises(mi.DownloadFailed, mi.download_model, "internet connection may have dropped")
    assert "dropped" not in gone
    return gone


def small_model_files():
    """The small files come the same way as the big one: the computer's own certificates, checked, plain words offline."""
    import truststore

    used, real = [], truststore.SSLContext
    sha = {"config.json": hashlib.sha1(b"blob %d\0" % len(SMALL["config.json"]) + SMALL["config.json"]).hexdigest(),
           "tokenizer.json": hashlib.sha256(SMALL["tokenizer.json"]).hexdigest()}
    folder = desktop.HF_HOME / "hub" / ("models--" + mi.MODEL_ID.replace("/", "--")) / "snapshots" / mi.MODEL_REVISION

    class Part:
        """AutoModel and AutoProcessor, as far as loading goes."""
        @classmethod
        def from_pretrained(cls, *a, local_files_only=False, **kw):
            if not local_files_only:
                raise AssertionError("left to Hugging Face's own downloader")
            if not (folder / "tokenizer.json").is_file():
                raise OSError("We couldn't connect to the Hub")
            return cls()

        to = eval = lambda self, *a: self

    def context(*a):
        used.append(a)
        return real(*a)

    fresh("smallfiles")
    fakes = {"torch": types.ModuleType("torch"), "transformers": types.SimpleNamespace(AutoModel=Part, AutoProcessor=Part)}
    kept = {k: sys.modules.get(k) for k in fakes}
    sys.modules.update(fakes)
    try:
        with swap(desktop, torch_device=lambda: ("cpu", None)), swap(truststore, SSLContext=context), \
                swap(mi, _model=None, model_missing=lambda: False, DOWNLOAD_PATIENCE=0):
            mi.MODEL_SMALL_FILES = {n: (len(b), sha[n]) for n, b in SMALL.items()}
            with swap(Host, status=503):
                raises(mi.DownloadFailed, mi.model, "internet connection may have dropped")
            real_small = SMALL["config.json"]
            SMALL["config.json"] = b"a sign-in page"
            raises(mi.DownloadFailed, mi.model, "something other than the image model answered")
            SMALL["config.json"] = real_small
            mi.model()
    finally:
        for k, v in kept.items():
            sys.modules.pop(k) if v is None else sys.modules.update({k: v})
    assert used and {p.name: p.read_bytes() for p in folder.iterdir()} == SMALL


def never_delete_the_library():
    """Another image model version: says so without telling anyone to delete names and stars."""
    fresh("revision")
    mi._check_model_revision()
    with swap(mi, MODEL_REVISION="f" * 40):
        said = raises(RuntimeError, mi._check_model_revision, "version")
    assert "delete media-index.db" not in said and "Nothing is lost" in said, said
    return said


def schema_version():
    """Newer libraries are left alone, old ones open with everything in them, and extra columns don't matter."""
    folder = fresh("schema")
    photo(folder / "a.jpg")
    (folder / "bad.jpg").write_bytes(b"no")
    (folder / "v.mp4").write_bytes(b"1")
    db = mi.open_db()
    assert db.execute("PRAGMA user_version").fetchone()[0] == mi.SCHEMA_V == 1
    db.execute("ALTER TABLE errors ADD COLUMN later TEXT")  # a later version's columns
    db.execute("ALTER TABLE videos ADD COLUMN later TEXT")
    db.execute("ALTER TABLE video_frames ADD COLUMN later TEXT")
    db.commit()
    with fake_videos():
        mi.index([str(folder)])
        mi.index_videos([str(folder)])
    assert names(rows("errors")) == ["bad.jpg"] and len(rows("video_frames")) == 2

    # from before versions: the column that's missing is added, nothing is read again
    mi.mark_shots(["shot"], rating=4)
    db.execute("ALTER TABLE photos DROP COLUMN blown")
    db.execute("PRAGMA user_version = 0")
    db.commit()
    was = db.execute("SELECT path, mtime, size, embedding FROM photos").fetchall()
    with swap(mi, embed_images=lambda images: (_ for _ in ()).throw(AssertionError("read again"))):
        mi.index([str(folder)])
    db = mi.open_db()
    assert db.execute("SELECT path, mtime, size, embedding FROM photos").fetchall() == was
    assert db.execute("SELECT blown FROM photos").fetchall() and db.execute("SELECT rating FROM marks").fetchone() == (4,)
    assert db.execute("PRAGMA user_version").fetchone()[0] == 1

    # several processes opening a new one at once
    mi.DB_PATH = SCRATCH / "db" / "together.db"
    problems = []

    def opens():
        try:
            mi.open_db().execute("SELECT blown FROM photos").fetchall()
        except Exception as e:
            problems.append(e)
    threads = [threading.Thread(target=opens) for _ in range(8)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert not problems, problems

    # from a newer version: not a byte changes
    newer = mi.DB_PATH = SCRATCH / "db" / "newer.db"
    db = sqlite3.connect(newer)
    db.execute("CREATE TABLE photos (path TEXT PRIMARY KEY, something_else BLOB)")
    db.execute("PRAGMA user_version = 99")
    db.commit()
    db.close()
    was = newer.read_bytes()
    said = raises(mi.LibraryProblem, mi.open_db, "newer version")
    assert newer.read_bytes() == was and not list(newer.parent.glob("newer.db-*"))
    assert mi.stop_reason(mi.LibraryProblem(said)) == said
    return said


def backup_only_when_changed():
    folder = fresh("backup")
    photo(folder / "a.jpg")
    mi.add_location(folder)
    copy = folder / "photoindex" / "media-index.db"
    run = lambda: mi.run_index(types.SimpleNamespace(folders=[]))
    age = lambda: os.utime(copy, (1, 1))  # so a new copy shows
    fresh_copy = lambda: copy.stat().st_mtime > 1
    with swap(mi, add_details=lambda f: None):
        run()
        assert fresh_copy()
        for _ in range(2):
            age()
            run()
            assert not fresh_copy(), "copied again though nothing changed"
        mi.mark_shots(["a"], rating=5)  # between runs: no new photos, but stars matter most
        run()
        with contextlib.closing(sqlite3.connect(copy)) as db:
            assert fresh_copy() and db.execute("SELECT rating FROM marks").fetchone() == (5,)
        age()
        run()
        assert not fresh_copy()
        mi.ignore_folder(folder / "x")  # settings on their own don't copy the whole index
        run()
        assert not fresh_copy() and (copy.parent / "ignored.json").read_bytes() == mi.IGNORED_PATH.read_bytes()
        photo(folder / "b.jpg", 1)
        run()
        assert fresh_copy()
        age()
        assert mi.backup_index() == copy.parent and fresh_copy()  # "Back up now" always does


def bare_checkout():
    """A source checkout with nothing set up starts like a fresh install: no library, no Drive mirror."""
    app = SCRATCH / "checkout"
    (app / ".git").mkdir(parents=True)
    for name in ("mediaindex.py", "desktop.py", "aesthetics.py", "migrate.py"):
        shutil.copy(APP / name, app)
    env = {k: v for k, v in os.environ.items() if not k.startswith("MEDIA_")}
    code = ("import json, mediaindex as mi; print(json.dumps([str(mi.DATA), [str(p) for p in mi.locations()], "
            "str(mi.drive_root()), mi.backup_dir() is None]))")
    out = subprocess.run([sys.executable, "-c", code], cwd=app, env=env, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout.splitlines()[-1]) == [str(app), [], "None", True], out.stdout


def marks_people_and_filters():
    """Marks and people come out right for just the shoot asked about, and % or _ in a lens name isn't a wildcard."""
    folder = fresh("marks")
    db = mi.open_db()
    vec = lambda i: np.eye(128, dtype=np.float16)[i].tobytes()
    for i, (name, lens) in enumerate([("a.jpg", "EF 55_250"), ("b.jpg", "EF 55X250"), ("c.jpg", None)]):
        db.execute("INSERT INTO photos (path, lens, camera) VALUES (?, ?, ?)", (str(folder / name), lens, "100%" if i == 2 else "X"))
    for name, i, person, cluster in (("a.jpg", 0, "Ann", 1), ("b.jpg", 0, None, None), ("c.jpg", 1, None, 1), ("c.jpg", 2, "Bob", 2)):
        db.execute("INSERT INTO faces (path, x, y, w, h, score, embedding, person, cluster) VALUES (?, 0, 0, 9, 9, 1, ?, ?, ?)",
                   (str(folder / name), vec(i), person, cluster))
    db.commit()
    find = lambda **kw: names(r["path"] for r in mi.filter_photos(10, None, **kw))
    assert find(lens="55_250") == ["a.jpg"] and find(camera="0%") == ["c.jpg"] and find(lens="ef 55") == ["a.jpg", "b.jpg"]
    assert [(p["name"], p["photos"], p["named"]) for p in mi.people()] == [("Ann", 3, 1), ("Bob", 1, 1)]
    assert {Path(p).name: how for p, how in mi.person_paths("ann").items()} == {"a.jpg": "named", "b.jpg": "likely", "c.jpg": "likely"}
    keys = [f"shot{i}" for i in range(1200)]
    mi.mark_shots(keys, rating=3)
    mi.mark_shots(keys[:600], flag="pick")  # the stars stay
    mi.mark_shots(["elsewhere"], flag="reject")
    got = mi._marks(mi.open_db(), keys + ["none"])
    assert len(got) == 1200 and got["shot0"] == (3, "pick") and got["shot1199"] == (3, "")
    mi.mark_shots(keys, rating=0)
    assert len(rows("marks", "shot")) == 601 and mi._marks(mi.open_db(), []) == {}


CASES = [first_run_bad_photo, first_run_videos_only, cant_open_just_now, mac_leftovers, face_models_any_path, unreadable_subfolder,
         photos_in_data_folder, own_previews, refused_top_folder, similar_stays_home, download_words, small_model_files,
         never_delete_the_library, schema_version, backup_only_when_changed, bare_checkout, marks_people_and_filters]

if __name__ == "__main__":
    failed, results = [], []
    try:
        for case in CASES:
            if sys.argv[1:] and case.__name__ not in sys.argv[1:]:
                continue
            start = time.time()
            try:
                with open(SCRATCH / "said.txt", "w", encoding="utf-8") as f, contextlib.redirect_stdout(f):
                    said = case()
                results.append(f"ok      {case.__name__} ({time.time() - start:.1f} s)" + (f"\n          {said}" if said else ""))
            except Exception:
                failed.append(case.__name__)
                results.append(f"FAILED  {case.__name__}\n" + "\n".join(traceback.format_exc().strip().splitlines()[-4:]))
            print(results[-1], flush=True)
    finally:
        shutil.rmtree(SCRATCH, ignore_errors=True)
    print(f"index: {', '.join(failed)} failed" if failed else "index: all good")
    sys.exit(bool(failed))
