# GoodGlass local API

While GoodGlass is open, it answers on this computer at `http://localhost:8000` (`MEDIA_INDEX_PORT` changes the port).
A script or an AI agent can use the same endpoints the app's own page uses. For AI apps, the MCP server (Settings →
MCP server for AI apps) is usually the easier way in; this API is for scripts, and for tools that speak HTTP but not
MCP.

- **Local only.** It listens on 127.0.0.1, and only answers requests whose `Host` is `localhost:<port>` or
  `127.0.0.1:<port>` (so a web page elsewhere can't use it). Nothing is sent off this computer.
- **Read freely.** Everything below is a `GET` and only reads. The few endpoints that change something are `POST` and
  need the header `X-Media-Index: 1`, which a web page from another site can't send.
- **Paths are full paths** on this computer, exactly as they're stored in the index. URL-encode them.
- **Errors** come back as `{"error": "..."}` with a 4xx status.

The index itself is a SQLite file you can also read directly: see [INDEX-FORMAT.md](INDEX-FORMAT.md).

## Search and browse

### `GET /api/search`: describe a photo

| Parameter | Meaning |
|---|---|
| `q` | What's in the photo, in plain English: `band on stage with purple lights` |
| `k` | How many results (default 60) |
| `media` | `all` (default), `photos` or `videos` |
| `folder` | Only inside this folder (a full path, or a name inside the first location such as `Sports\Soccer`) |
| `person` | Only photos of this named person |
| `lens` | Only photos taken with a lens whose name contains this: `70-300`, `Viltrox 85mm` |
| `iso_min`, `iso_max` | ISO range |
| `focal_min`, `focal_max` | Focal length range, in mm |
| `aperture_min`, `aperture_max` | f-number range: `aperture_max=2.8` is f/2.8 and wider |
| `shutter_min`, `shutter_max` | Exposure time range, in seconds: `shutter_max=0.002` is 1/500 s and faster |

The lens and settings filters leave videos out (they don't have them).

The first search after start-up loads the search model, which takes up to a minute; later ones take about a second.

```
curl "http://localhost:8000/api/search?q=dog%20on%20the%20beach&k=10"
```

Returns a list, best match first. A photo:

```json
{"path": "E:\\Pictures\\2024\\IMG_0412.JPG", "name": "IMG_0412.JPG", "folder": "E:\\Pictures\\2024",
 "w": 4032, "h": 3024, "sharpness": 812.4, "size": 3145728, "raw": false, "in_review": false, "renamed": false,
 "twins": [{"path": "E:\\Pictures\\2024\\IMG_0412.CR3", "ext": "CR3", "size": 25165824}], "score": 0.142}
```

Photos also carry `shot`: `{"camera", "lens", "iso", "focal", "fnumber", "exposure", "taken"}` (each may be null),
for sorting or showing the settings. `score` only compares results within one search. `twins` are the same shot's other files (a RAW and its JPEG).
A video has `"video": true`, `seconds` (its length), `t` (the second that matched best), `frames` (the seconds
that were indexed) and `plays` (whether a browser can play the file as it is).

### `GET /api/similar`: more like this photo

`path` (required), `k`, `media`, `folder`, the lens and settings filters above, and for a video `t` (the moment to
match). Same result shape as search.

```
curl "http://localhost:8000/api/similar?path=E%3A%5CPictures%5C2024%5CIMG_0412.JPG&k=12"
```

### `GET /api/lenses`: every lens in the index

`[{"lens": "E 28-75mm F2.8-2.8", "photos": 3086}, ...]`, most used first.

### `GET /api/info`: one photo's details

`path`. Date taken, camera, lens, GPS, exposure, main colours, number of faces, size, and the people named in it.
For a video: length, frame size, date and the frame times.

```
curl "http://localhost:8000/api/info?path=E%3A%5CPictures%5C2024%5CIMG_0412.JPG"
```

```json
{"taken": "2024-03-02T14:11:09", "camera": "Canon EOS R6", "lens": "RF24-105mm F4 L IS USM", "lat": -36.85,
 "lon": 174.76, "iso": 200, "focal": 50.0, "fnumber": 5.6, "exposure": "1/250", "colors": ["blue", "white"],
 "faces": 2, "width": 4032, "height": 3024, "people": ["Sam"]}
```

### `GET /api/composition`: what made a photo work

`path` of an indexed photo. The composition it hits, as the Tips overlay draws it: `subject` ([x, y] shares of the
frame), `subject_box` ([x, y, w, h] shares), `subject_by` (how it was found: `faces`, `object` (a person, animal,
vehicle, board or ball the object detector saw), `focus` (the camera's focus point) or `stands out`) and
`subject_label` (`person`, `surfer`, `dog`...), `horizon` ({y, angle} of a clear line across the frame), `symmetry` (0-1,
left against right), `lines` (leading lines, [x0, y0, x1, y1] shares) and `lines_to` (where they meet), `hits`, the
plain-words list of what it does (`[{"k": "thirds", "text": "The surfer on a thirds point"}, ...]`; other `k`s:
`thirds_line`, `centre`, `fills`, `level`, `line_third`, `upright`, `symmetry`, `lines`, `triangle`, `clean`, `soft`,
`apart`, `space`, `high_key`, `low_key`, `colours`), and `tries`, the few things worth trying (`blends`, `busy`,
`bright_edge`). Measured from the large preview the first time it's asked for. 404 for a path that isn't an indexed
photo.

### `GET /api/focal35`: focal length as on full frame

`path` of an indexed photo. `{"focal35": 38}`, read from the file (its 35 mm equivalent, or worked out from the sensor
size), or `null` when the camera doesn't record either.

### People

- `GET /api/names`: every name given to a face, as a list of strings.
- `GET /api/people`: `{"people": [{"name", "photos", "named", "face"}], "groups": [...]}`. `photos` counts the photos
  named that person plus the "likely" ones (an unnamed face that closely matches them); `face` is a face id for
  `/face`. `groups` are the unnamed face groups.
- `GET /api/person?name=Sam`: the photos of that person (same shape as search results), with `likely: true` on the
  ones matched rather than named.

### Tidying up

- `GET /api/blurry?k=200&folder=...`: likely blurry photos, worst first.
- `GET /api/duplicates?kind=exact|copies|bursts|videos&folder=...`: `{"groups": [[...]], "redundant": n,
  "redundant_bytes": n}`; items with `best: true` are the ones GoodGlass would keep.
- `GET /api/unreadable`: files that couldn't be read, with `error`.

### The index

- `GET /api/status`: counts (photos, videos, unreadable), whether an index run is going and its progress line.
- `GET /api/activity`: how busy the computer is: `{"cpu": 12.5, "gpu": 3 (null without an NVIDIA card), "disk",
  "down", "up" (bytes a second since the last call), "tasks": [{"what": "Indexing", "detail": "..."}]}`.
- `GET /api/config`: the indexed locations, counts, and the export folder.

## Pictures and video

- `GET /thumb?path=...&size=s|l`: a JPEG preview, 400 px (`s`) or 1600 px (`l`) on the long side. For a video,
  `&t=12.5` picks the moment (default: a second in).
- `GET /video?path=...`: the video file itself, with Range support, so a `<video>` element can seek.
- `GET /face?id=123`: a face's crop, as JPEG.

```
curl -o preview.jpg "http://localhost:8000/thumb?size=l&path=E%3A%5CPictures%5C2024%5CIMG_0412.JPG"
```

Only files that are in the index are served.

## Camera cards

- `GET /api/cards` (`?quick=1`: only each card's `root` and `label`, cheap to ask often): `{"cards": [{"root": "F:\\", "label", "folders": [{"name", "files", "bytes", "first", "last",
  "date_name", "videos", "copied", "to", "before"}]}], "dest": where imports go, "ask": offer when a card goes in,
  "import": the copy's progress}`. A card is a removable drive with a DCIM folder.
- `POST /api/cards` with `{"ask": false}`, `{"dest": "E:\\Photos"}` or `{"choose": true}` (a folder picker).
- `POST /api/import` with `{"root": "F:\\", "folders": [{"name": "10061204", "as": "2026-12-04"}]}` copies those
  folders in the background (only copies: the card isn't changed); `{"stop": true}` stops it. `GET /api/import`:
  `{"running", "done", "total", "bytes_done", "bytes_total", "current", "folders", "error", "stopped"}`.

## Culling (for scripts that help with a shoot)

- `GET /api/shoot?folder=...`: every shot in a shoot folder that's indexed, in time order, with its group, the
  suggested best of each group and why, sharpness 0-100, problems (blurry, eyes closed, exposure), suggested stars
  and your marks (`rating` 0-5, `flag` `pick` / `reject` / empty). A RAW and its JPEG are one shot (`key`).
  `tip` is the shoot's one coaching tip, or null when nothing fits, Tips is off in Settings, or the shoot is still
  being read: `{"rule": "slow-shutter" | "wide-aperture" | "eyes-closed", "text": "12 shots at 1/30s came out soft;
  use 1/125s or faster at this zoom, or brace yourself against something (or use a tripod).", "count": 12, "keys": [the shots it's about]}`.
- `POST /api/mark` with `{"keys": [...], "rating": 0-5, "flag": "pick" | "reject" | ""}` sets marks (the one
  change a script is likely to want). Needs the header:

```
curl -X POST "http://localhost:8000/api/mark" -H "X-Media-Index: 1" -H "Content-Type: application/json" \
     -d "{\"keys\": [\"e:\\\\pictures\\\\2024\\\\img_0412\"], \"rating\": 4}"
```

Everything else the page does (moving files to Deletes or _review, the Recycle Bin, naming faces) is there too,
but it changes your files or your names: use the app for those.
