"""Checks importing from a camera card (cardimport) on a made-up card in a temp folder: what's listed, what's new,
copying folders as they are or renamed, Sony video clips going with their day, and that the card is never changed.
No photos, index or real card needed:

  <venv python> tests/import_check.py
"""
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import cardimport as ci  # noqa: E402

SCRATCH = Path(tempfile.mkdtemp(prefix="goodglass-import-check-")).resolve()


def made(path, size, when):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(os.urandom(size))
    os.utime(path, (when, when))


def wait(imp):
    for _ in range(200):
        if not imp.state["running"]:
            return imp.state
        time.sleep(0.05)
    raise AssertionError("the import didn't finish")


def main():
    card, dest = SCRATCH / "card", SCRATCH / "Pictures" / "a7iii"
    dec4 = datetime(2026, 12, 4, 10, 30).timestamp()
    dec23 = datetime(2026, 12, 23, 19, 5).timestamp()
    for i in range(3):
        made(card / "DCIM" / "10061204" / f"DSC0{i}.ARW", 3000 + i, dec4 + i)
        made(card / "DCIM" / "10061204" / f"DSC0{i}.JPG", 1000 + i, dec4 + i)
    made(card / "DCIM" / "10161223" / "DSC10.JPG", 500, dec23)
    made(card / "DCIM" / "MISC" / "x.dat", 10, dec23)  # the camera's own: left out
    made(card / ci.SONY_VIDEO / "C0001.MP4", 4000, dec4 + 60)
    made(card / ci.SONY_VIDEO / "C0001M01.XML", 300, dec4 + 60)
    made(card / ci.SONY_VIDEO / "C0002.MP4", 4000, datetime(2026, 12, 10, 9).timestamp())  # a day with no photos
    before = sorted((p.relative_to(card), p.stat().st_size, p.stat().st_mtime) for p in card.rglob("*") if p.is_file())

    folders = ci.scan(card)
    names = [f["name"] for f in folders]
    assert names == ["10161223", "2026-12-10 videos", "10061204"], names
    dec4f = folders[2]
    assert dec4f["files"] == 8 and dec4f["videos"] == 1 and dec4f["date_name"] == "2026-12-04", dec4f
    assert folders[0]["date_name"] == "2026-12-23" and ci.date_name("100CANON", [("a", 1, dec23)]) == "2026-12-23"
    assert ci.safe_name('a/b:c*') == "a-b-c-" and ci.safe_name("  ..  ") is None

    hist = ci.History(SCRATCH / "imports.json")
    seen = ci.describe(str(card), "SONY", str(dest), hist)
    assert all(f["copied"] == 0 and not f["before"] for f in seen["folders"]), seen

    imp = ci.Importer(hist)
    imp.start(str(card), "SONY", dest, [{"name": "10061204"}, {"name": "10161223", "as": "2026-12-23 Evening"}])
    s = wait(imp)
    assert not s["error"] and s["done"] == s["total"] == 9 and s["skipped"] == 0, s
    got = sorted(p.name for p in (dest / "10061204").iterdir())
    assert got == ["C0001.MP4", "C0001M01.XML", "DSC00.ARW", "DSC00.JPG", "DSC01.ARW", "DSC01.JPG", "DSC02.ARW", "DSC02.JPG"], got
    assert (dest / "2026-12-23 Evening" / "DSC10.JPG").stat().st_mtime == dec23  # dates kept
    assert not list(dest.rglob("*" + ci.PART))

    # the renamed folder still counts as copied; the videos-only day is still new
    seen = {f["name"]: f for f in ci.describe(str(card), "SONY", str(dest), hist)["folders"]}
    assert seen["10161223"]["before"] and seen["10161223"]["copied"] == 1 and seen["10161223"]["to"].endswith("Evening")
    assert seen["10061204"]["copied"] == 8 and seen["2026-12-10 videos"]["copied"] == 0

    # again: nothing copied twice. A different file with a card file's name (another day's DSC00001, or a RAW of the
    # very same size, as uncompressed RAWs are) is never replaced or mistaken for the copy: the card's goes beside it.
    (dest / "10061204" / "DSC01.ARW").write_bytes(b"short")
    other = dest / "10061204" / "DSC02.JPG"
    made(other, 1002, dec4 - 86400)
    keep = other.read_bytes()
    imp.start(str(card), "SONY", dest, [{"name": "10061204"}])
    s = wait(imp)
    assert s["skipped"] == 6 and s["done"] == 8, s
    assert (dest / "10061204" / "DSC01.ARW").read_bytes() == b"short" and other.read_bytes() == keep
    assert (dest / "10061204" / "DSC01-2.ARW").stat().st_size == 3001
    assert (dest / "10061204" / "DSC02-2.JPG").read_bytes() == (card / "DCIM" / "10061204" / "DSC02.JPG").read_bytes()
    imp.start(str(card), "SONY", dest, [{"name": "10061204"}])
    s = wait(imp)
    assert s["skipped"] == 8, s  # the -2 copies count as copied
    assert ci.copied(ci.scan(card)[2], dest / "10061204") == 8

    for bad in ([], [{"name": "nope"}], [{"name": "10061204", "as": ".."}]):
        try:
            imp.start(str(card), "SONY", dest, bad)
            raise AssertionError(f"started with {bad}")
        except ValueError:
            pass

    after = sorted((p.relative_to(card), p.stat().st_size, p.stat().st_mtime) for p in card.rglob("*") if p.is_file())
    assert after == before, "the card was changed"
    print("import: all good")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(SCRATCH, ignore_errors=True)
