# The GoodGlass index: format

Everything GoodGlass works out about your photos and videos is in one SQLite file, `media-index.db`. Settings shows
where it is (in a source checkout it's next to the code; an installed copy keeps it in the app's data folder). Any
tool or AI can read it: it's an ordinary SQLite 3 database, nothing about it is secret or encoded, and it never holds
the photos themselves, only what was measured from them and the paths to the files.

- **Read it while GoodGlass runs:** it's in WAL mode, so readers don't block the app. Open it read-only
  (`file:...media-index.db?mode=ro` with `uri=True` in Python) and you can't damage it.
- **Writing:** don't, unless you mean to. GoodGlass rebuilds what it measured, but your marks and the names you gave
  faces live only here (and in an Export).
- **Paths** are full paths on this computer, spelled as the file system spells them, with the OS's separator.
- **Version:** `PRAGMA user_version` is the format's number (1 since GoodGlass 2.0.1). An older GoodGlass leaves a library with a
  higher one alone.
- **Dates** are ISO 8601 text in the camera's local time, without a time zone: `2024-03-02T14:11:09`.
- Columns marked "not yet" stay NULL until the indexer has done that step for the file.

## Vectors

Photos and video frames have a **SigLIP 2** image embedding (`google/siglip2-so400m-patch14-384`, the revision in
`meta`): 1152 numbers, stored as little-endian `float16` (2304 bytes), already scaled to length 1. The cosine
similarity of two of them is their dot product. To search by text you need the same model's text encoder: embed the
text, normalise it, and take dot products (the higher, the closer).

Faces have an **SFace** embedding (OpenCV Zoo `face_recognition_sface_2021dec`): 128 `float16` numbers (256 bytes),
scaled to length 1. A cosine of about 0.36 or more usually means the same person.

```python
import sqlite3
import numpy as np

db = sqlite3.connect("file:/path/to/media-index.db?mode=ro", uri=True)
paths, blobs = zip(*db.execute("SELECT path, embedding FROM photos WHERE embedding IS NOT NULL"))
vectors = np.stack([np.frombuffer(b, dtype=np.float16) for b in blobs]).astype(np.float32)  # (n, 1152)

# the 10 photos most like the first one
scores = vectors @ vectors[0]
for i in np.argsort(-scores)[:10]:
    print(f"{scores[i]:.3f}  {paths[i]}")

# everyone named, and how many photos each is in
for name, n in db.execute("SELECT person, COUNT(DISTINCT path) FROM faces WHERE person IS NOT NULL GROUP BY person"):
    print(name, n)
```

## Tables

### `photos`: one row per photo that could be read

| Column | |
|---|---|
| `path` | Full path (primary key) |
| `mtime`, `size` | The file's modified time (seconds since 1970) and size in bytes when it was indexed. A file that changes is indexed again |
| `embedding` | SigLIP 2 vector (see above) |
| `sharpness` | Detail in the sharpest of a 4×4 grid of squares (variance of the Laplacian on a 768 px copy). Higher is sharper; under about 60 is usually blurry |
| `phash` | 64-bit perceptual hash, as 16 hex digits (`imagehash.phash`); a few bits apart means near-identical |
| `width`, `height` | Pixels, as shown (after EXIF rotation) |
| `sha256` | Hash of the file's bytes, filled in only when it was needed to compare exact copies |
| `taken` | Date taken (EXIF) |
| `camera`, `lens` | From EXIF; the lens from the camera's maker notes when EXIF doesn't name it (older Canon DSLRs). NULL for cameras with a fixed lens, which don't record one |
| `lat`, `lon` | GPS position in decimal degrees, if the photo has one |
| `iso`, `focal`, `fnumber`, `exposure` | Exposure settings; `focal` in mm, `exposure` as text like `1/250` |
| `colors` | JSON list of the main colours, biggest share first: `[{"name": "blue", "share": 0.42, "hex": "#3b6aa0"}, ...]` |
| `faces` | How many faces were found |
| `details_v` | Version of the EXIF/colours/faces step it has had (not yet: NULL) |
| `face_sharpness` | Sharpness of its sharpest recognisable face; 0 = no face |
| `expressions_v` | Version of the eyes-and-smiles step it has had |
| `lens_v` | 1 once the maker notes were read for a lens (found or not); NULL = not yet |
| `brightness`, `dark`, `blown` | Mean brightness 0-255, and the share (0-1) of near-black and of blown-out pixels |

### `faces`: one row per face found in a photo

| Column | |
|---|---|
| `id` | Face id (the API's `/face?id=` shows it) |
| `path` | The photo |
| `x`, `y`, `w`, `h` | The face's box, as fractions (0-1) of the photo's width and height, top-left origin |
| `score` | How sure the face detector (YuNet) was, 0-1 |
| `embedding` | SFace vector (see above); NULL when the face is too small to recognise |
| `cluster` | The face group it was put in (faces that look like one person); NULL if it fits no group |
| `person` | The name you gave it |
| `not_person` | A name you said it isn't |
| `main` | 1 if it's one of the people the photo is of (not a small face in the background) |
| `sharp`, `closed`, `smile` | For main faces: focus on the eyes, how closed the eyes are (0-1, over 0.5 is closed) and how much it smiles (0-1) |

### `errors`: files that couldn't be read

`path`, `mtime`, `size`, `error` (why, in plain words).

### `videos` and `video_frames`

`videos`: `path`, `mtime`, `size`, `duration` (seconds), `width`, `height` (as shown), `taken`, `frames` (how many
were embedded) and `error` (set when no frame could be read).

`video_frames`: `path`, `t` (seconds in) and `embedding`, a SigLIP 2 vector for that frame, about one every 10 seconds
(at most 12 per video). A video matches a search as well as its best frame.

### Your decisions

| Table | |
|---|---|
| `marks` | Cull's stars and picks: `shot`, `rating` (0-5), `flag` (`pick`, `reject` or empty). `shot` is the photo's path without its extension, lower-cased on Windows, so a RAW and its JPEG share it; for a video it's the whole path |
| `cull_moves` | Files Cull moved to a shoot's Deletes folder: `dst` (where it is now), `src` (where it came from), `shot`, `at` (time) |
| `cull_kind` | The kind of shoot you said a folder is (`folder`, `kind`), which weighs the suggested stars |
| `cull_people`, `cull_excluded`, `cull_checked` | People who asked to be left out of a shoot: one face of theirs (`vec`, an SFace vector), and the shots they were found in or checked against |

### Worked out for Cull

`cull_looks`: `path`, `mtime`, `looks`: JSON with colourfulness, contrast, tilt of the horizon and where the subject
sits, measured from the large preview.

### `meta`

Key/value: `siglip_model` and `siglip_revision` (the exact model the vectors came from), `grouped_faces` (how many
faces were there when they were last grouped).

## Beside the database

In the same folder, all plain JSON: `locations.json` (the folders and drives indexed, and `drive_root`, a Google
Drive mirror folder if there is one), `shoots.json` (folders culled outside them), `ignored.json` (folders and duplicate sets left out of Duplicates, Blurry and Unreadable),
`videos.json` (video lengths and hashes for finding copies), `webui-settings.json` (the app's settings). `thumbs/`
holds previews and playable copies of videos; it can be deleted at any time and is made again as needed.
