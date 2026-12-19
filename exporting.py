"""Export what you've decided in GoodGlass, so nothing is locked in: stars, picks and rejects, and the names given to
faces, to one CSV and one JSON file, and to XMP sidecars that photo editors read.

Originals are never touched. Sidecars:
- photos only (a video's marks are in the CSV/JSON), named like Adobe's: <name>.xmp next to the photo, shared by a
  RAW and its JPEG twin;
- a sidecar that isn't there yet is written whole (marked as GoodGlass's own, so a later export may rewrite it, as
  long as no other app has added anything to it since);
- one written by another app (Lightroom, Bridge, Capture One, darktable...) is only filled in: a rating, label or
  people it already has are left exactly as they are, nothing else in it changes, and it's checked to still read as
  XMP before it's saved. One that can't be read is left alone.
Stars become xmp:Rating, a reject xmp:Rating -1 (Adobe's "rejected"), a pick xmp:Label "Pick", names
Iptc4xmpExt:PersonInImage.
"""
import csv
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape

import mediaindex as mi

NS = {"x": "adobe:ns:meta/", "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#", "xmp": "http://ns.adobe.com/xap/1.0/",
      "Iptc4xmpExt": "http://iptc.org/std/Iptc4xmpExt/2008-02-29/"}
OURS = ('x:xmptk="GoodGlass"', 'x:xmptk="media-index"')  # sidecars GoodGlass wrote (Selects copies too)


def decisions():
    """[{path, shot, rating, flag, people}] for every file in the index with stars, a pick/reject or named people.
    A RAW and its JPEG twin each get a row (they share their marks)."""
    db = mi.open_db()
    marks = {k: (r or 0, f or "") for k, r, f in db.execute("SELECT shot, rating, flag FROM marks")}
    people = {}
    for path, name in db.execute("SELECT DISTINCT path, person FROM faces WHERE person IS NOT NULL ORDER BY person"):
        people.setdefault(path, []).append(name)
    rows = []
    for (path,) in db.execute("SELECT path FROM photos ORDER BY path"):
        key = mi.shot_key(path)
        rating, flag = marks.get(key, (0, ""))
        if rating or flag or path in people:
            rows.append({"path": path, "shot": key, "media": "photo", "rating": rating, "flag": flag,
                         "people": people.get(path, [])})
    for (path,) in db.execute("SELECT path FROM videos ORDER BY path"):
        rating, flag = marks.get(os.path.normcase(path), (0, ""))
        if rating or flag:
            rows.append({"path": path, "shot": os.path.normcase(path), "media": "video", "rating": rating,
                         "flag": flag, "people": []})
    return rows


def write_lists(folder):
    """The decisions as goodglass-export.csv and .json in folder (made if needed). Returns their paths."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    rows = decisions()
    stamp = time.strftime("%Y-%m-%d %H%M")
    out_csv, out_json = folder / f"goodglass-export {stamp}.csv", folder / f"goodglass-export {stamp}.json"
    with open(out_csv, "w", newline="", encoding="utf-8-sig") as f:  # -sig: Excel reads the accents right
        w = csv.writer(f)
        w.writerow(["path", "media", "stars", "pick_or_reject", "people"])
        for r in rows:
            w.writerow([r["path"], r["media"], r["rating"], r["flag"], "; ".join(r["people"])])
    out_json.write_text(json.dumps({"exported": time.strftime("%Y-%m-%dT%H:%M:%S"), "app": "GoodGlass",
                                    "files": rows}, indent=1, ensure_ascii=False), "utf-8")
    return {"csv": str(out_csv), "json": str(out_json), "rows": len(rows)}


# ---------- XMP sidecars ----------

def sidecar_of(path):
    return Path(path).with_suffix(".xmp")


def _fields(rating, flag, people):
    """{field: value} to export for one photo: rating (stars, or -1 for a reject), label "Pick", people."""
    out = {}
    if flag == "reject":
        out["Rating"] = -1
    elif rating:
        out["Rating"] = int(rating)
    if flag == "pick":
        out["Label"] = "Pick"
    if people:
        out["PersonInImage"] = list(people)
    return out


def new_sidecar(fields):
    attrs = "".join(f'\n   xmp:{k}="{escape(str(v))}"' for k, v in fields.items() if k in ("Rating", "Label"))
    names = ""
    if fields.get("PersonInImage"):
        items = "".join(f"\n      <rdf:li>{escape(n)}</rdf:li>" for n in fields["PersonInImage"])
        names = f"\n   <Iptc4xmpExt:PersonInImage>\n    <rdf:Bag>{items}\n    </rdf:Bag>\n   </Iptc4xmpExt:PersonInImage>"
    return (f'<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>\n<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="GoodGlass">\n'
            f' <rdf:RDF xmlns:rdf="{NS["rdf"]}">\n  <rdf:Description rdf:about=""\n   xmlns:xmp="{NS["xmp"]}"\n'
            f'   xmlns:Iptc4xmpExt="{NS["Iptc4xmpExt"]}"{attrs}>{names}\n  </rdf:Description>\n </rdf:RDF>\n'
            f'</x:xmpmeta>\n<?xpacket end="w"?>\n')


def _has(root, ns, name):
    """Does any rdf:Description in this XMP already have this field (as an attribute or an element)?"""
    for d in root.iter(f"{{{NS['rdf']}}}Description"):
        if d.get(f"{{{ns}}}{name}") is not None or d.find(f"{{{ns}}}{name}") is not None:
            return True
    return False


def only_ours(text):
    """Is this a sidecar GoodGlass wrote that still holds nothing but GoodGlass's own fields? Only then may an export
    rewrite it whole; if another app has added anything since, it's filled in like any other app's sidecar."""
    if not any(o in text for o in OURS):
        return False
    try:
        root = ET.fromstring(re.sub(r"<\?xml[^>]*\?>|<\?xpacket[^>]*\?>", "", text).strip())
    except ET.ParseError:
        return False
    rdf, xmp, iptc = NS["rdf"], NS["xmp"], NS["Iptc4xmpExt"]
    allowed = {f"{{{rdf}}}about", f"{{{xmp}}}Rating", f"{{{xmp}}}Label"}
    for el in root.iter():
        if el.tag == f"{{{rdf}}}Description":
            if set(el.attrib) - allowed or any(c.tag != f"{{{iptc}}}PersonInImage" for c in el):
                return False
        elif el.tag not in (f"{{{NS['x']}}}xmpmeta", f"{{{rdf}}}RDF", f"{{{iptc}}}PersonInImage", f"{{{rdf}}}Bag",
                            f"{{{rdf}}}li"):
            return False
    return True


def fill_in(text, fields):
    """(new text, [fields added]) for another app's sidecar: only fields it doesn't have yet are added, by inserting
    text into its first rdf:Description, so everything else stays byte for byte. None if it can't be read as XMP."""
    try:
        root = ET.fromstring(re.sub(r"<\?xpacket[^>]*\?>", "", text).strip())
    except ET.ParseError:
        return None
    todo = {k: v for k, v in fields.items()
            if not _has(root, NS["Iptc4xmpExt"] if k == "PersonInImage" else NS["xmp"], k)}
    if not todo:
        return text, []
    m = re.search(r"<rdf:Description\b[^>]*?(/?)>", text)
    if not m:
        return None  # not the usual prefix: left alone rather than guessed at
    start_tag, closed = m.group(0), m.group(1) == "/"
    head = ""  # added to the start tag
    for prefix in ("xmp", "Iptc4xmpExt"):
        uses = any((k == "PersonInImage") == (prefix == "Iptc4xmpExt") for k in todo)
        if uses and f"xmlns:{prefix}=" not in text:
            head += f'\n   xmlns:{prefix}="{NS[prefix]}"'
        elif uses and not re.search(rf'xmlns:{prefix}="{re.escape(NS[prefix])}"', text):
            return None  # the prefix means something else in this file
    for k in ("Rating", "Label"):
        if k in todo:
            head += f'\n   xmp:{k}="{escape(str(todo[k]))}"'
    body = ""
    if "PersonInImage" in todo:
        items = "".join(f"<rdf:li>{escape(n)}</rdf:li>" for n in todo["PersonInImage"])
        body = f"\n   <Iptc4xmpExt:PersonInImage><rdf:Bag>{items}</rdf:Bag></Iptc4xmpExt:PersonInImage>"
    nl = "\r\n" if "\r\n" in text else "\n"  # added lines end like the file's own
    added = (head + ">" + body + ("\n  </rdf:Description>" if closed else "")).replace("\n", nl)
    new_tag = start_tag[: -2 if closed else -1] + added
    out = text[: m.start()] + new_tag + text[m.end():]
    try:
        ET.fromstring(re.sub(r"<\?xpacket[^>]*\?>", "", out).strip())
    except ET.ParseError:
        return None
    return out, list(todo)


def _read(path):
    with open(path, encoding="utf-8", newline="") as f:  # newline="": "\r\n" stays "\r\n", so a fill-in changes nothing else
        return f.read()


def sidecar_plan():
    """[(sidecar path, fields, "new" | "ours" | "fill" | "same" | "unreadable")] for the photos with decisions: one sidecar per
    shot (a RAW and its JPEG share <name>.xmp). Photos no longer on disk are left out."""
    shots = {}
    for r in decisions():
        if r["media"] != "photo" or not os.path.exists(r["path"]):
            continue
        s = shots.setdefault(str(sidecar_of(r["path"])), {"rating": r["rating"], "flag": r["flag"], "people": []})
        s["people"] += [p for p in r["people"] if p not in s["people"]]
    plan = []
    for side, s in sorted(shots.items()):
        fields = _fields(s["rating"], s["flag"], s["people"])
        if not fields:
            continue
        p = Path(side)
        if not p.exists():
            plan.append((side, fields, "new"))
            continue
        try:
            text = _read(p)
        except (OSError, UnicodeDecodeError):
            plan.append((side, fields, "unreadable"))
            continue
        if only_ours(text):
            plan.append((side, fields, "ours"))
        else:
            filled = fill_in(text, fields)
            plan.append((side, fields, "unreadable" if filled is None else "fill" if filled[1] else "same"))
    return plan


def write_sidecars(dry_run=True):
    """Counts of what an export to sidecars does (dry_run), or does it. Never touches a photo itself."""
    plan = sidecar_plan()
    counts = {k: sum(1 for *_, how in plan if how == k) for k in ("new", "ours", "fill", "same", "unreadable")}
    drive = sorted({str(mi.drive_root_of(Path(side).parent)) for side, _, how in plan
                    if how in ("new", "ours", "fill") and mi.in_drive(Path(side).parent)})
    if dry_run:
        return {**counts, "drive": drive}
    written, failed = 0, []
    for side, fields, how in plan:
        if how in ("same", "unreadable"):
            continue
        p = Path(side)
        try:
            if how == "fill":
                filled = fill_in(_read(p), fields)
                if filled is None or not filled[1]:
                    continue
                text = filled[0]
            else:
                text = new_sidecar(fields)
            tmp = p.with_name(p.name + ".goodglass-tmp")
            with open(tmp, "w", encoding="utf-8", newline="") as f:  # newline="": line endings kept as they were
                f.write(text)
            tmp.replace(p)
            written += 1
        except OSError as e:
            failed.append(f"{p.name}: {e}")
    return {**counts, "drive": drive, "written": written, "failed": failed}
