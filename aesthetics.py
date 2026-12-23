"""What makes one photo better than another, beyond focus and faces: colour, contrast, where the subject sits in
the frame, a level horizon, faces cut off at the edge. Then one overall score, a suggested star rating, and a
plain-English report the photographer can read ("subject on a third", "horizon tilted 3°").

The measures follow the computational-aesthetics literature, kept to ones a photographer can check by eye:
- colourfulness: Hasler & Süsstrunk, "Measuring colourfulness in natural images" (2003), opponent-colour statistics;
- contrast: the spread of brightness between the darkest and brightest 2% (Ke, Tang & Jing 2006 use the same idea);
- rule of thirds: distance from the subject to the nearest of the four "power points" (Datta et al. 2006);
- level horizon: the angle of long, nearly horizontal straight lines (Hough transform).
The subject is the people in the photo (their eye line), else where the camera focused, else what stands out
(spectral residual saliency, Hou & Zhang 2007). A frame where nothing stands out on its own (a landscape, a busy
scene) has no single subject and isn't judged on where it sits.

Everything is measured on a copy about 1000 px across and takes a few tens of milliseconds. Nothing leaves the
computer.
"""
import zipfile
import zlib
from pathlib import Path

import numpy as np

LOOKS_V = 5  # bump when a measure changes, so old results are measured again

# colourfulness bands from Hasler & Süsstrunk's table: 15 slightly, 33 moderately, 45 averagely, 59 quite, 82 highly
MUTED, MODERATE, GOOD_COLOUR = 15, 33, 59
GREY_SAT = 0.06  # mean HSV saturation below this: a black-and-white photo, judged as one
FLAT, A_LITTLE_FLAT = 0.35, 0.55  # brightness spread (2nd-98th percentile, 0-1)
POWER_POINT = 0.09  # subject this close to a thirds intersection (share of the frame) is "on a third"
CENTRED = 0.08
EDGE = 0.08  # subject closer than this to an edge: "at the very edge"
FILLS, FILLS_TALL, FILLS_AREA = 0.7, 0.85, 0.45  # a subject this wide, tall or big fills the frame: where it "sits" is moot
LEVEL, TILTED = 1.0, 2.5  # degrees
MAX_TILT = 8.0  # more than this is on purpose (a Dutch angle) or not a horizon: not judged
EDGE_CUT = 0.003  # a face box this close to the frame's edge is cut off
# headroom, for the main face of a close or medium shot (face box heights as a share of the frame's height)
MEDIUM_FACE = 0.08  # smaller: a wide shot, where headroom isn't judged (as shot_type)
CHIN_FACE = 0.2  # a face cut at the bottom edge is the subject's only when it's at least this big
TIGHT_FACE = 0.4  # a face this big cropped through the forehead is a tight portrait, on purpose
CROWN = 0.25  # less space than this many face heights above the face box: the top of the head is cut off
EYES = 0.4  # the eye line, as a share of the face box down from its top
LOW_EYES = 0.58  # eyes below this (share of the frame's height): lots of empty space above the head
SMALL_FACE = 0.05  # the only person in a people shoot, with a face smaller than this: small in the frame
LIGHT_FACE = 0.1  # light on the face is judged for a main face at least this big (share of the frame's height)
# Backlit: even the very brightest points of the face are dark, with something much brighter behind. Never judge by how
# dark the face is overall (its middle, or even its brightest tenth): that flags dark skin in good light, whose shine,
# eye whites and teeth are bright. On real photos those faces measured 100-130 here, so don't raise this towards 100.
SHADOW_FACE, BEHIND_BRIGHTER = 85, 70  # brightness 0-255
HOT_SKIN = 0.08  # this share of the cheeks, nose and chin burnt out to white: bright patches on the face
TURNED = 0.12  # nose this far to one side of the eyes and mouth (share of the face's width): facing that way
ROOM_AHEAD = 0.15  # less of the frame's width than this in front of a turned face, with 3 times as much behind: cramped
HALFWAY = 0.05  # a horizon this close to the middle of the frame (share of its height) cuts the photo in half
HEADROOM_FACE = 0.12  # ...judged only for a face at least this big: in looser shots the space above is the scene


def colourfulness(rgb):
    """Hasler & Süsstrunk's M3: about 0 (grey) to 110+ (extremely colourful)."""
    r, g, b = (rgb[..., i].astype(np.float32) for i in range(3))
    rg, yb = r - g, 0.5 * (r + g) - b
    return float(np.hypot(rg.std(), yb.std()) + 0.3 * np.hypot(rg.mean(), yb.mean()))


def _small(rgb, px):
    import cv2

    h, w = rgb.shape[:2]
    k = px / max(h, w)
    return cv2.resize(rgb, (max(1, round(w * k)), max(1, round(h * k))), interpolation=cv2.INTER_AREA) if k < 1 else rgb


def _median(values, weights):
    order = np.argsort(values)
    cum = np.cumsum(np.asarray(weights, float)[order])
    return float(np.asarray(values, float)[order][np.searchsorted(cum, cum[-1] / 2)])


def tilt(gray):
    """Degrees the camera was rolled (+ clockwise), or None if the photo gives no clear sign. Upright lines (walls,
    door frames, poles, tree trunks) are the surest sign; failing those, a long straight horizon across most of the
    frame (sea, lake). Shorter sloping lines are left alone: hillsides and roads really do slope."""
    import cv2

    h, w = gray.shape
    edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 50, 150)
    lines = cv2.HoughLinesP(edges, 1, np.pi / 720, threshold=60, minLineLength=int(0.15 * min(w, h)), maxLineGap=int(0.01 * w))
    if lines is None:
        return None
    up, up_len, flat, flat_len = [], [], [], []
    for x0, y0, x1, y1 in lines.reshape(-1, 4).astype(float):
        if min(x0, x1) < 3 or max(x0, x1) > w - 4 or min(y0, y1) < 3 or max(y0, y1) > h - 4:
            if x0 == x1 or y0 == y1:
                continue  # the photo's own border (a scan, a frame)
        length = np.hypot(x1 - x0, y1 - y0)
        a = (np.degrees(np.arctan2(y1 - y0, x1 - x0)) + 90) % 180 - 90  # -90..90, 0 = horizontal
        if abs(a) >= 80:  # nearly upright: how far it leans from vertical
            up.append(a - 90 if a > 0 else a + 90)
            up_len.append(length)
        elif abs(a) <= 10 and length >= 0.6 * w:
            flat.append(a)
            flat_len.append(length)
    if len(up) >= 2 and sum(up_len) >= 0.6 * h:
        a = _median(up, up_len)
    elif flat:
        a = _median(flat, flat_len)
    else:
        return None
    return None if abs(a) > MAX_TILT else round(a, 1)


def _spread(m):
    lo, hi = np.percentile(m, (1, 99.5))
    return np.clip((m - lo) / ((hi - lo) or 1), 0, 1).astype(np.float32)


def standout(rgb):
    """{at: [x, y], box: [x, y, w, h]} (fractions) of the one thing that stands out in the photo, or None if nothing
    does on its own (a landscape, a busy scene). rgb: about 320 px across. Three signs, added up: how different its
    colour and brightness are from the frame's edges, which are usually background (Wei et al. 2012); what the
    spectral residual picks out (Hou & Zhang 2007); and, more so when the background is thrown out of focus, where the
    detail is sharpest. Bands right across the frame (sea, a tree line, the sky) are layers, not a subject."""
    import cv2

    h, w = rgb.shape[:2]
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    lab = cv2.cvtColor(cv2.GaussianBlur(rgb, (0, 0), 2), cv2.COLOR_RGB2LAB).astype(np.float32)
    b = max(2, round(0.06 * min(h, w)))
    sides = (lab[:b], lab[-b:], lab[:, :b], lab[:, -b:])
    dist = np.stack([np.linalg.norm(lab - np.median(s.reshape(-1, 3), axis=0), axis=2) for s in sides])
    differs = cv2.GaussianBlur(np.sort(dist, axis=0)[1], (0, 0), max(w, h) / 60)  # 2nd nearest: the subject may touch one side
    g64 = cv2.resize(gray, (64, 64), interpolation=cv2.INTER_AREA)
    f = np.fft.fft2(g64)
    log_amp = np.log(np.abs(f) + 1e-6)
    sr = np.abs(np.fft.ifft2(np.exp(log_amp - cv2.blur(log_amp, (3, 3)) + 1j * np.angle(f)))) ** 2
    sr = cv2.resize(cv2.GaussianBlur(sr.astype(np.float32), (0, 0), 2.5), (w, h))
    detail = cv2.GaussianBlur(np.abs(cv2.Laplacian(cv2.GaussianBlur(gray, (0, 0), 0.8), cv2.CV_32F)), (0, 0), max(w, h) / 40)
    shallow = np.percentile(detail, 95) / (np.percentile(detail, 50) + 1e-3)  # how much sharper the sharpest part is
    ws = 0.5 if shallow > 6 else 0.3 if shallow > 3 else 0.1
    sal = cv2.GaussianBlur((1 - ws) * (0.65 * _spread(differs) + 0.35 * _spread(sr)) + ws * _spread(detail), (0, 0), max(w, h) / 80)
    mask = (sal >= max(0.5 * sal.max(), np.percentile(sal, 80))).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    total = float(sal[mask > 0].sum()) or 1
    found = []
    for i in range(1, n):
        x, y, bw, bh, area = stats[i]
        m = 0.03 * min(w, h)
        edges = (x <= m) + (y <= m) + (x + bw >= w - m) + (y + bh >= h - m)
        if bw >= 0.9 * w or bh >= 0.9 * h or area > 0.4 * w * h or edges >= 2:
            continue  # a band right across the frame, or the corner of something (a branch, the foreground)
        found.append((float(sal[labels == i].sum()), i, x, y, bw, bh))
    if not found:
        return None
    mass, i, x, y, bw, bh = max(found)
    if mass < 0.45 * total:
        return None  # several things stand out about as much: no single subject
    ys, xs = np.nonzero(labels == i)
    wt = sal[ys, xs]
    return {"at": [round(float(np.average(xs + 0.5, weights=wt)) / w, 3), round(float(np.average(ys + 0.5, weights=wt)) / h, 3)],
            "box": [round(x / w, 3), round(y / h, 3), round(bw / w, 3), round(bh / h, 3)]}


def saliency_subject(rgb):
    """(x, y) fractions of what stands out in the photo, or None (standout's point)."""
    s = standout(rgb)
    return s and s["at"]


# What a photo is usually of, as the object detector (EfficientDet, COCO's names) calls it. The rest it knows (vases,
# bananas, potted plants...) were mostly wrong on real photos: flowers and leaves are left to standout().
SUBJECTS = {"person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat", "bird", "cat", "dog",
            "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "kite", "surfboard", "skis", "snowboard",
            "skateboard", "sports ball"}
RIDERS = {"surfboard": "surfer", "skis": "skier", "snowboard": "snowboarder", "skateboard": "skater", "bicycle": "cyclist",
          "motorcycle": "rider", "horse": "rider"}  # with a person on it: one subject
OBJECT_SCORE = 0.4
SAME_KIND = 0.4  # others of the same kind at least this share of the main one's size are in the photo with it (a couple)


def _union(boxes):
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1, y1 = max(b[0] + b[2] for b in boxes), max(b[1] + b[3] for b in boxes)
    return [round(x0, 3), round(y0, 3), round(x1 - x0, 3), round(y1 - y0, 3)]


def _inside(p, b, pad=0.05):
    return b[0] - pad <= p[0] <= b[0] + b[2] + pad and b[1] - pad <= p[1] <= b[1] + b[3] + pad


def _edges(b, pad=0.005):
    """How many of the frame's edges a box touches."""
    return (b[0] <= pad) + (b[1] <= pad) + (b[0] + b[2] >= 1 - pad) + (b[1] + b[3] >= 1 - pad)


ANIMALS = {"bird", "cat", "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe"}


def _overlap(a, b):
    return min(a[0] + a[2], b[0] + b[2]) > max(a[0], b[0]) and min(a[1] + a[3], b[1] + b[3]) > max(a[1], b[1])


def find_subject(rgb, faces=(), objects=(), focus=None):
    """{at: [x, y], box: [x, y, w, h] or None, by, label} (fractions) for what the photo is of, or None: the people's
    eye line when there are faces, else what the object detector found (the one the camera focused on, else the
    surest and biggest), else where the camera focused, else what stands out (standout). at is where the eye goes:
    the eye line, or the head of a person seen without a face. rgb: about 320 px across; objects: [(name, score,
    box)] from mediaindex.find_objects; focus: (x, y) from the camera, or None."""
    faces = [f for f in faces if f]
    if faces:
        weights = [f[2] * f[3] for f in faces]
        return {"at": [round(float(np.average([f[0] + f[2] / 2 for f in faces], weights=weights)), 3),
                       round(float(np.average([f[1] + 0.4 * f[3] for f in faces], weights=weights)), 3)],
                "box": _union(faces), "by": "faces", "label": "person" if len(faces) == 1 else "people"}
    things = [(n, s, list(b)) for n, s, b in objects or () if n in SUBJECTS and s >= OBJECT_SCORE and b[2] * b[3] >= 0.0003]
    people = [t for t in things if t[0] == "person"]
    cands = []
    for n, s, b in things:
        if n in RIDERS:
            rider = next((p for p in people if _overlap(p[2], b)), None)
            if rider:
                cands.append((RIDERS[n], max(s, rider[1]), _union([b, rider[2]]), rider[2]))
                continue
        if n == "person" and any(t[0] in RIDERS and _overlap(t[2], b) for t in things):
            continue  # counted with what they ride
        cands.append((n, s, b, b if n == "person" else None))
    if cands:
        pick = next((c for c in sorted(cands, key=lambda c: c[2][2] * c[2][3]) if focus and _inside(focus, c[2], 0.02)), None)
        # surest and biggest, but not something cut off by the frame's edges (often a blurred shape in the foreground)
        pick = pick or max(cands, key=lambda c: c[1] ** 2 * np.sqrt(c[2][2] * c[2][3]) * (1, 0.7, 0.3, 0.3, 1)[_edges(c[2])])
        size = pick[2][2] * pick[2][3]
        group = [c for c in cands if c[0] == pick[0] and c[1] >= 0.5 and c[2][2] * c[2][3] >= SAME_KIND * size] or [pick]
        points = []
        for name, _, box, person in group:
            if person and person[3] > person[2]:  # upright: the eye goes to the head
                points.append((person[0] + person[2] / 2, person[1] + 0.12 * person[3]))
            elif name in ANIMALS and box[3] >= 0.7 * box[2]:  # an animal facing the camera: its head, near the top
                points.append((box[0] + box[2] / 2, box[1] + 0.3 * box[3]))
            else:
                points.append((box[0] + box[2] / 2, box[1] + box[3] / 2))
        wts = [c[2][2] * c[2][3] for c in group]
        label = pick[0] if len(group) == 1 else {"person": "people"}.get(pick[0], pick[0] + "s")
        return {"at": [round(float(np.average([p[0] for p in points], weights=wts)), 3), round(float(np.average([p[1] for p in points], weights=wts)), 3)],
                "box": _union([c[2] for c in group]), "by": "object", "label": label}
    seen = standout(rgb)
    if focus and not seen:  # where the camera focused is only a guess at the subject: some cameras report the middle
        return {"at": [round(float(focus[0]), 3), round(float(focus[1]), 3)], "box": None, "by": "focus", "label": None}
    return seen and {**seen, "by": "stands out", "label": None}


# ---------- more of what judges look for (docs: the photo critique notes): each only where it can be measured well ----------
STANDS_APART, BLENDS = 55, 10  # colour difference (OpenCV's 8-bit CIE Lab) between the subject and what's right around it
SHARPER = 3.0  # ...or the subject's detail this many times the surroundings': it stands apart by focus
BRIGHT_SPOT = (0.002, 0.03)  # a bright patch at the edge this share of the frame pulls the eye; bigger is the sky
BRIGHTER = 70  # ...and this much brighter (0-255) than what's around it: a hot spot, not white water in a bright scene
SPACE_SUBJECT, SPACE_CLEAN = 0.04, 0.55  # a small subject with this share of the frame plain around it: negative space
SCHEMES = {"opposites": "Complementary colours", "neighbours": "Harmonious, neighbouring colours", "one": "One colour family"}
COLOURED = 0.15  # share of pixels with real colour before colour harmony is judged
FAMILY = 0.12  # a hue family needs this share of the coloured pixels to count


def separation(rgb, box):
    """{tone, sharp}: how different the subject's colour and brightness are from what's right around it (CIE Lab
    difference) and how much sharper its detail is, or None when the box is too small or fills the frame. rgb: about
    320 px across; box: [x, y, w, h] fractions."""
    import cv2

    if not box or box[2] * box[3] < 0.004 or box[2] * box[3] > FILLS_AREA:
        return None
    h, w = rgb.shape[:2]
    x, y, bw, bh = box
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    detail = np.abs(cv2.Laplacian(cv2.GaussianBlur(gray, (0, 0), 0.8), cv2.CV_32F))
    cx, cy = (np.arange(w) + 0.5) / w, (np.arange(h) + 0.5) / h
    dx = np.abs(cx - (x + bw / 2))[None, :] / (bw / 2)  # 1 at the box's sides
    dy = np.abs(cy - (y + bh / 2))[:, None] / (bh / 2)
    core = (dx <= 0.6) & (dy <= 0.6)
    ring = (np.maximum(dx, dy) > 1.1) & (dx <= 1.8) & (dy <= 1.8)
    if core.sum() < 20 or ring.sum() < 40:
        return None
    tone = float(np.linalg.norm(np.median(lab[core], axis=0) - np.median(lab[ring], axis=0)))
    sharp = float(np.percentile(detail[core], 75) / (np.percentile(detail[ring], 75) + 1))
    return {"tone": round(tone, 1), "sharp": round(sharp, 2)}


def bright_edge(rgb, box):
    """Which edge ("top", "left"...) a small bright patch sits on, pulling the eye away from the subject, or None. A
    bright band along a whole edge is the sky, and patches on the subject don't count. rgb: about 320 px across."""
    import cv2

    h, w = rgb.shape[:2]
    gray = cv2.GaussianBlur(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), (0, 0), 1.5)
    if np.median(gray) > 150:
        return None  # a bright photo: one more bright patch doesn't stand out
    top = max(225, float(np.percentile(gray, 99.5)))
    if box:
        x, y, bw, bh = box
        inner = gray[int(y * h):int((y + bh) * h) + 1, int(x * w):int((x + bw) * w) + 1]
        if inner.size and np.percentile(inner, 95) >= top - 10:
            return None  # the subject is as bright: the eye goes there anyway
    n, labels, stats, _ = cv2.connectedComponentsWithStats((gray >= top).astype(np.uint8))
    m = 0.02 * min(w, h)
    for i in range(1, n):
        x0, y0, bw0, bh0, area = stats[i]
        share = area / (w * h)
        if not BRIGHT_SPOT[0] <= share <= BRIGHT_SPOT[1] or bw0 > 0.4 * w or bh0 > 0.4 * h:
            continue
        b = [x0 / w, y0 / h, bw0 / w, bh0 / h]
        if box and _overlap(b, box):
            continue
        near = gray[max(0, y0 - bh0):y0 + 2 * bh0, max(0, x0 - bw0):x0 + 2 * bw0]
        if float(np.median(near)) > top - BRIGHTER:
            continue  # bright surroundings too (surf, cloud): not a lone hot spot
        for side, touch in (("top", y0 <= m), ("bottom", y0 + bh0 >= h - m), ("left", x0 <= m), ("right", x0 + bw0 >= w - m)):
            if touch:
                return side
    return None


def colour_scheme(rgb):
    """"one" (one colour family), "neighbours" (analogous), "opposites" (complementary), "busy" (four or more strong
    colours) or None, from the hues of the pixels with real colour (PHLEARN's colour harmonies). rgb: about 320 px."""
    import cv2

    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    hue, sat, val = hsv[..., 0].astype(np.float32) * 2, hsv[..., 1] / 255, hsv[..., 2] / 255
    keep = (sat > 0.25) & (val > 0.2)
    if keep.mean() < COLOURED:
        return None
    hist = np.bincount((hue[keep] // 30).astype(int) % 12, weights=sat[keep], minlength=12)
    hist /= hist.sum() or 1
    fam, seen = [], set()  # families: runs of neighbouring 30° bins that each hold a real share
    for i in np.argsort(-hist):
        if hist[i] < 0.05 or i in seen:
            continue
        run = [i]
        for step in (1, -1):
            j = (i + step) % 12
            while hist[j] >= 0.05 and j not in seen and j not in run and len(run) < 3:
                run.append(j)
                j = (j + step) % 12
        seen.update(run)
        share = float(hist[run].sum())
        if share >= FAMILY:
            fam.append((share, float(np.average([30 * k + 15 for k in run], weights=hist[run]))))
    if not fam:
        return None
    if len(fam) >= 4:
        return "busy"
    if len(fam) == 1 and fam[0][0] >= 0.8:
        return "one" if keep.mean() >= 0.5 else None  # a little colour in a grey scene isn't a colour scheme
    apart = lambda a, b: min(abs(a - b), 360 - abs(a - b))
    big = sorted(fam, reverse=True)[:2]
    if len(big) == 2 and 150 <= apart(big[0][1], big[1][1]) <= 210 and big[1][0] >= 0.15:
        return "opposites"
    if all(apart(f[1], fam[0][1]) <= 60 for f in fam) and sum(f[0] for f in fam) >= 0.85:
        return "neighbours"
    return None


def tonal_key(gray):
    """"high" (bright and airy on purpose: almost no dark tones), "low" (dark and moody, with some bright light) or
    None. gray: any size, 0-255."""
    p5, mid, p99 = np.percentile(gray, (5, 50, 99))
    if mid >= 175 and p5 >= 90:
        return "high"
    if mid <= 55 and p99 >= 170:
        return "low"
    return None


def plain_share(gray):
    """The share of the frame in plain, empty areas (little detail): sky, still water, a blank wall."""
    import cv2

    g = cv2.GaussianBlur(gray.astype(np.float32), (0, 0), 1.2)
    busy = cv2.dilate((np.hypot(cv2.Sobel(g, cv2.CV_32F, 1, 0), cv2.Sobel(g, cv2.CV_32F, 0, 1)) > 22).astype(np.uint8), np.ones((5, 5), np.uint8))
    return float(1 - busy.mean())


def face_light(gray, faces):
    """{hi, mid, behind, hot} for the biggest main face, or None if it's too small: brightness (0-255) of its brightest
    hundredth, its middle and what's beside and above the head, and the share of the lower face burnt out to white (the
    lower face only, as white hats aren't skin). gray: about 1000 px across."""
    x, y, w, h = max(faces, key=lambda f: f[3], default=(0, 0, 0, 0))
    if h < LIGHT_FACE or w <= 0:
        return None
    H, W = gray.shape
    dx = ((np.arange(W) + 0.5) / W - (x + w / 2))[None, :] / w  # in face widths and heights from the face's middle
    dy = ((np.arange(H) + 0.5) / H - (y + h / 2))[:, None] / h
    oval = (dx / 0.38) ** 2 + (dy / 0.42) ** 2 <= 1
    skin, lower = gray[oval], gray[oval & (dy > -0.1)]
    behind = gray[(abs(dx) < 1.5) & (dy > -1.2) & (dy < 0.5) & ~((abs(dx) < 0.75) & (dy > -0.9))]
    if min(len(skin), len(lower), len(behind)) < 100:
        return None
    return {"hi": round(float(np.percentile(skin, 99))), "mid": round(float(np.median(skin))),
            "behind": round(float(np.median(behind))), "hot": round(float((lower >= 250).mean()), 3)}


def measure(rgb, faces=(), focus=None, turn=None, objects=()):
    """{colour, grey, contrast, tilt, subject, subject_box, subject_by, subject_label, cut, horizon, symmetry,
    face_light, turn, apart, bright_edge, scheme, key, plain} for a photo (RGB uint8 array, about 1000 px). horizon:
    how far down the frame a long level line sits (0-1), or None. faces: [x, y, w, h] fractions of the main faces;
    focus: (x, y) fractions where the camera focused, or None; turn: which way the only face looks
    (mediaindex.face_turn), kept as it is; objects: what the object detector found (mediaindex.find_objects)."""
    import cv2

    small = _small(np.ascontiguousarray(rgb), 320)
    hsv = cv2.cvtColor(small, cv2.COLOR_RGB2HSV)
    grey = float(hsv[..., 1].mean()) / 255 < GREY_SAT
    lum = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    lo, hi = np.percentile(lum, (2, 98))
    gray = cv2.cvtColor(_small(rgb, 640), cv2.COLOR_RGB2GRAY)
    faces = [f for f in faces if f]
    found = find_subject(small, faces, objects, focus) or {}
    box = found.get("box")
    hz = horizon(_segments(gray), gray.shape[1], gray.shape[0])
    cut = sum(1 for x, y, w, h in faces if x <= EDGE_CUT or y <= EDGE_CUT or x + w >= 1 - EDGE_CUT or y + h >= 1 - EDGE_CUT)
    return {"v": LOOKS_V, "colour": round(colourfulness(small), 1), "grey": grey, "contrast": round(float(hi - lo) / 255, 3),
            "tilt": tilt(gray), "subject": found.get("at"), "subject_box": box, "subject_by": found.get("by"),
            "subject_label": found.get("label"), "cut": cut,
            "horizon": hz["y"] if hz and abs(hz["angle"]) < TILTED else None, "symmetry": round(symmetry(gray), 2),
            "face_light": face_light(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), faces), "turn": turn,
            "apart": separation(small, box), "bright_edge": bright_edge(small, box) if found else None,
            "scheme": None if grey else colour_scheme(small), "key": tonal_key(lum), "plain": round(plain_share(lum), 2)}


def placement(subject, box=None):
    """(0-1, note) for where the subject sits: on a third is best, on a thirds line or filling the frame nearly as
    good, centred is fine, jammed at an edge is weak. subject: (x, y) where the eye goes; box: its [x, y, w, h]."""
    if not subject:
        return None, "no single subject"
    x, y = subject
    if box and (box[2] >= FILLS or box[3] >= FILLS_TALL or box[2] * box[3] >= FILLS_AREA):
        return 0.9, "subject fills the frame"
    third = min(np.hypot(x - a, y - b) for a in (1 / 3, 2 / 3) for b in (1 / 3, 2 / 3))
    if min(x, 1 - x, y, 1 - y) < EDGE:
        return 0.35, "subject at the very edge"
    if third <= POWER_POINT:
        return 1.0, "subject on a third"
    if np.hypot(x - 0.5, y - 0.5) <= CENTRED:
        return 0.8, "subject centred"
    if min(abs(x - 1 / 3), abs(x - 2 / 3)) <= THIRD_LINE or min(abs(y - 1 / 3), abs(y - 2 / 3)) <= THIRD_LINE:
        return 0.85, "subject on a thirds line"
    return 0.65, "subject off-centre"


# What kind of cull this is changes what matters most. Weights are shares of the score; checks that don't apply to a
# photo (no faces, no horizon) are left out and the rest scaled up.
KINDS = {
    "general":   {"label": "Mixed / not sure", "focus": 38, "eyes": 14, "smile": 7, "exposure": 12, "contrast": 8, "colour": 8, "framing": 8, "level": 5},
    "people":    {"label": "People and events", "focus": 33, "eyes": 18, "smile": 12, "exposure": 10, "contrast": 5, "colour": 6, "framing": 10, "level": 6},
    "portraits": {"label": "Portraits", "focus": 35, "eyes": 20, "smile": 10, "exposure": 10, "contrast": 5, "colour": 5, "framing": 12, "level": 3},
    "action":    {"label": "Sport and action", "focus": 50, "eyes": 6, "smile": 0, "exposure": 14, "contrast": 8, "colour": 6, "framing": 12, "level": 4},
    "scenery":   {"label": "Landscape and travel", "focus": 25, "eyes": 4, "smile": 2, "exposure": 16, "contrast": 15, "colour": 18, "framing": 8, "level": 12},
}


def shot_type(face_boxes):
    """closeup / medium / wide / group / scene from the main faces' boxes ([x, y, w, h] fractions)."""
    if not face_boxes:
        return "scene"
    if len(face_boxes) >= 3:
        return "group"
    tallest = max(b[3] for b in face_boxes)
    return "closeup" if tallest >= 0.22 else "medium" if tallest >= 0.08 else "wide"


def _tone(v):
    return "good" if v >= 0.8 else "ok" if v >= 0.5 else "bad"


SPEEDS = (1 / 15, 1 / 30, 1 / 60, 1 / 125, 1 / 250, 1 / 500, 1 / 1000, 1 / 2000, 1 / 4000)  # the usual shutter steps


def speed(t):
    """Seconds as a camera shows them: 1/250s, 0.5s, 2s."""
    return f"1/{round(1 / t)}s" if t < 0.4 else f"{round(t, 1):g}s"


def why_soft(shutter, f35, focal, people, kind):
    """(cause, tip) for a soft photo from its shutter speed: camera shake (slower than the handheld rule, 1 over twice
    the full-frame focal length), a subject that moved (too slow to freeze people or action), else focus that missed.
    None when the shutter speed isn't known."""
    if not shutter:
        return None
    if shutter >= 1:  # a long exposure is a choice: the camera was meant to be still
        return (f"a {speed(shutter)} exposure, so anything that moved (or the camera) blurs",
                "For long exposures use a tripod and the 2-second self-timer, so pressing the button doesn't shake it.")
    lens = f35 or focal  # without the full-frame focal length the real one is a cautious stand-in
    steady = 1 / (2 * lens) if lens else 1 / 60
    if shutter > steady:
        need = next((s for s in SPEEDS if s <= steady), SPEEDS[-1])
        return (f"probably camera shake at {speed(shutter)}",
                f"Use {speed(need)} or faster at this zoom, or brace yourself against something (or use a tripod).")
    freeze = 1 / 1000 if kind == "action" else 1 / 250 if people else None
    if freeze and shutter > freeze:
        return (f"{'they' if people else 'the subject'} may have moved at {speed(shutter)}",
                f"Use {speed(freeze)} or faster to freeze {'people moving' if people and kind != 'action' else 'the action'}.")
    return (f"focus probably missed ({speed(shutter)} rules out shake)",
            "Put the focus point on the nearest eye." if people else
            "Put the focus point right on the subject, and use continuous focus (AF-C) if it moves.")


def headroom(boxes):
    """(value 0-1 or None, note) for the space around the main face in a close or medium shot, or None if there's
    nothing to say (no faces, a group or a wide shot, or framed fine). A face box runs from the brows to the chin, so
    the top of the head is about half a face above it. Value None: a tight crop through the forehead, on purpose."""
    boxes = [b for b in boxes or [] if b]
    if not boxes or len(boxes) >= 3:
        return None
    x, y, w, h = max(boxes, key=lambda b: b[3])
    if h < MEDIUM_FACE:
        return None
    if y + h >= 1 - EDGE_CUT:  # only a big face near the middle: one at the bottom edge is usually someone passing
        return (0.3, "the chin is cut off") if h >= CHIN_FACE and 0.15 < x + w / 2 < 0.85 else None
    if y <= EDGE_CUT:
        return (None, "tight crop through the forehead") if h >= TIGHT_FACE else (0.3, "the top of the face is cut off")
    if y < CROWN * h and h < TIGHT_FACE:
        return 0.45, "the top of the head is cut off"
    if x <= EDGE_CUT or x + w >= 1 - EDGE_CUT:
        return None  # cut at the side: the plain "cut off at the edge" says it
    if h >= HEADROOM_FACE and y + EYES * h > LOW_EYES:
        return 0.55, "lots of empty space above the head"
    return None


def judge(looks, *, problems=(), sharp_score=None, soft=False, faces=0, judged=0, eyes_open=0, smiling=0, kind="general",
          shutter=None, f35=None, focal=None, face_boxes=None, all_faces=0):
    """{score 0-100, stars 1-5, report: [{k, label, v 0-1, note, tone}], coach} for one photo. problems are the
    plain-English problems already found (blurry, eyes closed, too dark...); sharp_score is focus compared with
    the shoot (0-100); soft means softer than the best frame of its moment; kind is one of KINDS. shutter (seconds),
    f35 and focal (mm) say why a soft photo is soft. face_boxes: the main faces; all_faces: how many there are with
    the background ones."""
    problems = list(problems)
    looks = looks or {}
    W = KINDS.get(kind, KINDS["general"])
    rows = []  # (key, label, weight, value 0-1 or None to leave out, note)

    if any(p in problems for p in ("blurry", "faces out of focus")):
        focus, note = 0.05, next(p for p in problems if p in ("blurry", "faces out of focus"))
    else:
        focus = 0.6 if sharp_score is None else 0.35 + 0.65 * sharp_score / 100
        note = "sharp" if focus >= 0.8 else "fairly sharp" if focus >= 0.6 else "soft for this shoot"
        if sharp_score is not None:
            note += f" (sharper than {sharp_score}% of the shoot)"
        if soft:
            focus, note = focus * 0.5, "softer than another frame of this moment"
    people = faces > 0
    tips = {}
    # Say why only when it really is soft. sharp_score ranks a photo within its shoot, so half of a perfectly sharp
    # shoot scores low: that's no reason to blame shake or the focus point.
    if focus <= 0.05:
        why = why_soft(shutter, f35, focal, people, kind)
        if why:
            note, tips["focus"] = f"{note}, {why[0]}", why[1]
    rows.append(("focus", "Focus", W["focus"], focus, note))

    if people:
        if judged:
            closed = judged - eyes_open
            rows.append(("eyes", "Eyes", W["eyes"], eyes_open / judged,
                         "eyes open" if not closed and judged == 1 else "everyone's eyes open" if not closed
                         else f"eyes closed ({closed} of {judged})" if judged > 1 else "eyes closed"))
            rows.append(("smile", "Smiles", W["smile"], 0.5 + 0.5 * smiling / judged,
                         "smiling" if judged == 1 and smiling else "not smiling" if judged == 1
                         else f"{smiling} of {judged} smiling"))
        else:
            rows.append(("eyes", "Eyes", W["eyes"], None, "faces too small or turned away to judge"))

    expo = next((p for p in problems if p in ("blown highlights", "too bright", "too dark")), None)
    note = expo or "well exposed"
    # Light on the face: a tip, never points (a silhouette or hard sun can be the idea, and so often is in sport and
    # landscapes). It gives way to focus, eyes and framing tips.
    light = looks.get("face_light") if people and kind not in ("scenery", "action") else None
    join = ", and " if expo else " overall, but "
    if light and light["hi"] < SHADOW_FACE and light["behind"] - light["mid"] > BEHIND_BRIGHTER:
        note += join + "the face is in shadow against a bright background"
        tips["exposure"] = "The background is much brighter than the face. To show the face, turn them towards the light, add a little flash, or try exposure compensation +1."
    elif light and light["hot"] > HOT_SKIN and not looks.get("grey"):
        note += join + "there are bright patches on the face"
        tips["exposure"] = "The light is harsh on the face. Move them into open shade, or turn them so the sun isn't straight on them."
    if "exposure" in tips:
        tips["smile"] = tips["contrast"] = tips["colour"] = tips["gentle"] = tips["exposure"]
    rows.append(("exposure", "Exposure", W["exposure"], 0.25 if expo else 1.0, note))

    c = looks.get("contrast")
    if c is not None:
        v, n = (0.3, "flat, low contrast") if c < FLAT else (0.65, "a little flat") if c < A_LITTLE_FLAT else (1.0, "good contrast")
        rows.append(("contrast", "Contrast", W["contrast"], v, n))

    col = looks.get("colour")
    if col is not None:
        if looks.get("grey"):
            v, n = 0.8, "black and white"
        else:
            v, n = ((0.45, "muted colour") if col < MUTED else (0.7, "moderate colour") if col < MODERATE
                    else (0.9, "good colour") if col < GOOD_COLOUR else (1.0, "vivid colour"))
        scheme = looks.get("scheme")
        if scheme == "busy":
            v, n = min(v, 0.7), n + ", many strong colours compete"
            tips.setdefault("colour", "Several strong colours compete for attention. Try a tighter crop, or a viewpoint with a simpler background.")
        elif scheme in SCHEMES:
            n += ", " + SCHEMES[scheme].lower()
        rows.append(("colour", "Colour", W["colour"], v, n))

    if looks:
        v, n = placement(looks.get("subject"), looks.get("subject_box"))
        head = headroom(face_boxes) if people else None
        if people and looks.get("cut") and not (head and head[0] is None):
            v, n = min(v if v is not None else 1, 0.2), "a face is cut off at the edge" if looks["cut"] == 1 else f"{looks['cut']} faces cut off at the edge"
        if head:  # which edge, or too much space above: says more than "cut off" (a tight crop only gets named)
            v, n = (v if head[0] is None else min(v if v is not None else 1, head[0])), head[1]
        # Small in the frame is often the point (a figure in a landscape) or someone passing, so it never costs points:
        # only a tip, for one person alone in a shoot that's about people. It gives way to focus, light and framing
        # tips, but not to ones about eyes or a smile too small to see.
        if kind in ("people", "portraits") and all_faces == 1 and len(face_boxes or []) == 1 and face_boxes[0][3] < SMALL_FACE:
            n += ", small in the frame"
            tips["eyes"] = tips["smile"] = tips["contrast"] = tips["colour"] = tips["gentle"] = "If they're the subject, step closer or zoom in: they're small in the frame."
        # Looking out of the frame with hardly any room in front: a tip, never points (it can be the idea). Only for one
        # person alone, as people together look at each other; a cut-off face or poor light comes first.
        turn = looks.get("turn")
        if turn is not None and abs(turn) >= TURNED and all_faces == 1 and len(face_boxes or []) == 1 and not head and not looks.get("cut"):
            left, right = face_boxes[0][0], 1 - face_boxes[0][0] - face_boxes[0][2]
            ahead, behind = (right, left) if turn > 0 else (left, right)
            if ahead < ROOM_AHEAD and behind > 3 * ahead:
                n += ", looking out of the frame"
                for k in ("framing", "smile", "contrast", "colour", "gentle"):
                    tips.setdefault(k, "They're looking out of the frame. Leave more space on the side they're facing, or crop some off behind them.")
        # A horizon through the middle: a tip, never points (halves can be the idea). Only in a landscape shoot with nobody
        # in the photo, as elsewhere the long line is a bench or a building; a reflection belongs in the middle.
        hz = looks.get("horizon")
        if kind == "scenery" and not all_faces and not people and hz is not None and abs(hz - 0.5) <= HALFWAY and looks.get("symmetry", 0) < SYMMETRY:
            n += ", horizon across the middle"
            tips["contrast"] = tips["colour"] = tips["gentle"] = (
                "The horizon cuts the photo in half. Try it a third of the way up or down, giving more room to the sky or the land, whichever is better.")
        # Figure and ground: a subject the same tone as what's behind it, and not sharper either, dissolves into it.
        apart = looks.get("apart")
        framed = not head and not (people and looks.get("cut"))  # a cut-off head says more
        if framed and apart and v is not None and apart["tone"] < BLENDS and apart["sharp"] < 1.3:
            n += ", subject blends into the background"
            v = min(v, 0.6)
            tips.setdefault("framing", "Your subject blends into what's behind it. Find a plainer or contrasting background, "
                                       "move so it's against sky or shade, or use a wider aperture (smaller f-number) to blur it.")
        # The brightest thing in the frame pulls the eye first: at an edge, away from the subject, it leads the eye out.
        side = looks.get("bright_edge")
        if framed and side and v is not None:
            n += f", a bright spot at the {side} edge pulls the eye"
            v = min(v, 0.75)
            tips.setdefault("framing", f"The brightest thing in the frame is at the {side} edge, not on your subject, so the eye "
                                       "goes there first. Crop it out, change your angle, or darken it when you edit.")
        rows.append(("framing", "Framing", W["framing"], v, n))
        t = looks.get("tilt")
        if t is not None:
            a = abs(t)
            v, n = (1.0, "level") if a < LEVEL else (0.6, f"looks tilted {a:.1f}°") if a < TILTED else (0.3, f"looks tilted {a:.0f}°")
            rows.append(("level", "Level", W["level"], v, n))

    rows = [r for r in rows if r[2] > 0]
    used = [r for r in rows if r[3] is not None]
    total = sum(r[2] for r in used) or 1
    score = round(100 * sum(r[2] * r[3] for r in used) / total)
    cap = 5  # problems no ranking can make up for
    if focus <= 0.05:
        cap = 1
    elif soft or any(p.startswith("eyes closed") for p in problems):
        cap = 2
    elif expo:
        cap = 3
    # an absolute floor too, so a weak shoot's best frames don't get 5 stars just for being its best
    cap = min(cap, 5 if score >= 70 else 4 if score >= 60 else 3 if score >= 48 else 2)
    report = [{"k": k, "label": label, "v": None if v is None else round(v, 2), "note": note,
               "tone": "ok" if v is None else _tone(v)} for k, label, _, v, note in rows]
    return {"score": score, "stars": cap, "cap": cap, "report": report, "coach": coach(used, kind, tips)}


# The coaching line on the Why? card: what worked best and the one thing to try next time, kind and short, for
# someone learning. One fix at most: a list of faults teaches less than one clear next step.
NAILED = {"focus": "sharp focus", "eyes": "eyes open", "smile": "a real smile", "exposure": "well exposed",
          "contrast": "good contrast", "colour": "lovely colour", "framing": "well placed subject", "level": "level horizon"}
NAILED_SPOT_ON = 0.9  # a row this good can be the "nailed it"
NEEDS_WORK = 0.8  # a row under this can be the "try next time"


def _tip(key, note, kind):
    """The "try next time" for a weak row, or None when there's no fair tip (smiles in a landscape, say)."""
    if key == "focus":
        if note.startswith("softer than another frame"):
            return "Take a few frames of each moment: one is usually crisper. This one isn't the sharpest."
        if note == "faces out of focus":
            return "Put the focus point on the nearest eye."
        if note == "blurry":  # no shutter speed in the file to say why
            return "Use a faster shutter speed (1/250s or quicker for people) and hold the camera steady."
        return None  # only less sharp than the rest of the shoot: not a fault
    if key == "eyes":
        return "Take two or three frames in a row: one usually catches everyone's eyes open."
    if key == "smile":
        return "Chat or joke just before you press: smiles come when people forget the camera." if kind in ("people", "portraits") else None
    if key == "exposure":
        if note == "too dark":
            return "Add light, or brighten with exposure compensation (try +1)."
        return "Bright parts lost their detail: try exposure compensation −1, or step out of harsh sun."
    if key == "contrast":
        return "Flat light: try light from the side, or add contrast when you edit."
    if key == "colour":
        return "Look for colourful light (early morning, evening), or add a little saturation when you edit."
    if key == "framing":
        if "chin" in note:
            return "Don't crop the chin: step back a little, or aim a touch lower."
        if "top of the" in note:
            return "Leave room above the head, or crop in on purpose, through the forehead rather than the hairline."
        if "space above" in note:
            return "Aim a little lower or crop the top, so the eyes sit near the top third line."
        if "cut off" in note:
            return "Give heads room: step back or zoom out so no face touches the edge."
        if "edge" in note:
            return "Move the subject in from the edge, or crop to give it room."
        return None  # centred or off-centre can be a choice
    if key == "level":
        return "Straighten the horizon in the camera, or when you edit."
    return None


def coach(rows, kind="general", tips=None):
    """{"nailed": "sharp focus" or None, "next": tip or None} from judge()'s rows (key, label, weight, value, note).
    Nailed: the most important row that's spot on. Next: the weak row that cost the most points, if it has a tip;
    tips: {key: tip} worked out from more than the note (why it's soft); "gentle" is used when no weak row has one."""
    tips = tips or {}
    good = [r for r in rows if r[3] >= NAILED_SPOT_ON and not (r[0] == "exposure" and "exposure" in tips)]  # not with a face badly lit
    nailed = NAILED.get(max(good, key=lambda r: r[2])[0]) if good else None
    weak = sorted((r for r in rows if r[3] < NEEDS_WORK), key=lambda r: -r[2] * (1 - r[3]))
    tip = next((t for t in (tips.get(r[0]) or _tip(r[0], r[4], kind) for r in weak) if t), tips.get("gentle"))
    return {"nailed": nailed, "next": tip}


# Stars are shared out across the shoot, so they rank: about the top 10% get 5, the next 20% 4, the next 30% 3,
# the next 25% 2 and the rest 1, never above a photo's own cap (problems, or a low score).
STAR_SHARES = ((5, 0.10), (4, 0.30), (3, 0.60), (2, 0.85))


def share_stars(judged):
    """Set "stars" on every judge() result in a shoot by its rank, within its cap."""
    order = sorted(judged, key=lambda j: -j["score"])
    n = len(order)
    for i, j in enumerate(order):
        rank = i / max(1, n)
        stars = next((s for s, share in STAR_SHARES if rank < share), 1)
        j["stars"] = min(stars, j["cap"])


def rank_group(judged, best=None):
    """Within one moment only its best frame keeps the top stars: the others get at most one star fewer, so ten
    near-identical frames don't all show 4 stars. judged: {key: judge() result}; best: the suggested key, if any."""
    if len(judged) < 2:
        return
    top = best if best in judged else max(judged, key=lambda k: judged[k]["score"])
    limit = max(1, judged[top]["stars"] - 1)
    for k, j in judged.items():
        if k != top:
            j["stars"] = min(j["stars"], limit)


# ---------- what made it work: the composition a photo hits, for the overlay ----------
# Only what can be measured well is named, and only as what the photo does ("subject on a thirds point"). A photo
# that doesn't hit a guide isn't told so: a centred subject or a tilted frame may well be on purpose.
THIRD_LINE = 0.05  # a horizon this close to a thirds line (share of the height) is "on" it
SYMMETRY = 0.55  # mirror match of the detail (left against right) above this: a symmetrical frame
LEAD_MIN = 0.3  # a leading line is at least this long (share of the shorter side)
LEAD_AIM = 0.05  # and points this close to the subject (share of the longer side)

CLEAN = 0.5  # one joined-up area with no detail, this share of the frame: a clean background
# Single diagonal lines were tried as well, and left out: on real photos most were car windows, wires and fences.


def _segments(gray):
    """Straight, clear lines in the photo: [(x0, y0, x1, y1, length, angle)], angle -90..90 with 0 horizontal. Faint
    edges (a hazy horizon) are left out on purpose: looking for them finds hair, waves and cake edges too."""
    import cv2

    h, w = gray.shape
    edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 50, 150)
    lines = cv2.HoughLinesP(edges, 1, np.pi / 720, threshold=60, minLineLength=int(0.15 * min(w, h)), maxLineGap=int(0.01 * w))
    out = []
    for x0, y0, x1, y1 in ([] if lines is None else lines.reshape(-1, 4).astype(float)):
        if (x0 == x1 or y0 == y1) and (min(x0, x1) < 3 or max(x0, x1) > w - 4 or min(y0, y1) < 3 or max(y0, y1) > h - 4):
            continue  # the photo's own border
        out.append((x0, y0, x1, y1, float(np.hypot(x1 - x0, y1 - y0)), float((np.degrees(np.arctan2(y1 - y0, x1 - x0)) + 90) % 180 - 90)))
    return out


def horizon(segments, w, h):
    """{y (share of the height, at the middle), angle} of a straight line across most of the frame, or None. A sea
    horizon often comes in pieces (waves, haze): pieces at the same height and angle count as one line."""
    flat = [s for s in segments if abs(s[5]) <= MAX_TILT and s[4] >= 0.1 * w]
    mid = lambda s: (s[1] + (s[3] - s[1]) * ((w / 2 - s[0]) / ((s[2] - s[0]) or 1))) / h
    best = None
    for seed in sorted(flat, key=lambda s: -s[4]):
        group = [s for s in flat if abs(mid(s) - mid(seed)) <= 0.02 and abs(s[5] - seed[5]) <= 2]
        spans = sorted((min(s[0], s[2]), max(s[0], s[2])) for s in group)
        covered, end = 0.0, -1.0
        for a, b in spans:  # how much of the width the pieces cover together
            covered += max(0.0, b - max(a, end))
            end = max(end, b)
        if covered >= 0.6 * w and (best is None or covered > best[0]):
            best = (covered, group)
    if not best:
        return None
    group = best[1]
    angle = _median([s[5] for s in group], [s[4] for s in group])
    y = _median([mid(s) for s in group], [s[4] for s in group])
    if not 0.05 < y < 0.95:
        return None
    return {"y": round(y, 3), "angle": round(angle, 1)}


def symmetry(gray):
    """How closely the left half mirrors the right, 0-1, on the photo's detail (each row's own average taken off, so
    a sky above and ground below don't count as symmetry)."""
    import cv2

    g = cv2.resize(gray, (96, 96), interpolation=cv2.INTER_AREA).astype(np.float32)
    g = cv2.GaussianBlur(g, (0, 0), 1.5)
    g -= g.mean(axis=1, keepdims=True)
    if g.std() < 6:  # too little detail to say
        return 0.0
    a, b = g[:, :48].ravel(), g[:, 48:][:, ::-1].ravel()
    return float(max(0.0, np.corrcoef(a, b)[0, 1]))


def _meeting_point(lines, w, h):
    """Where long lines sloping both ways meet inside the frame (a road or rails narrowing into the distance): (x, y)
    in pixels, or None when they don't agree on one point."""
    left = [s for s in lines if s[5] < 0]
    right = [s for s in lines if s[5] > 0]
    points = []
    for a in left:
        for b in right:
            (x0, y0, x1, y1), (x2, y2, x3, y3) = a[:4], b[:4]
            d = (x0 - x1) * (y2 - y3) - (y0 - y1) * (x2 - x3)
            if abs(d) < 1e-6:
                continue
            t = ((x0 - x2) * (y2 - y3) - (y0 - y2) * (x2 - x3)) / d
            px, py = x0 + t * (x1 - x0), y0 + t * (y1 - y0)
            if 0.15 * w < px < 0.85 * w and 0.15 * h < py < 0.85 * h:
                points.append((px, py, a[4] + b[4]))
    if not points:
        return None
    px = _median([p[0] for p in points], [p[2] for p in points])
    py = _median([p[1] for p in points], [p[2] for p in points])
    near = [p for p in points if np.hypot(p[0] - px, p[1] - py) <= LEAD_AIM * max(w, h)]
    return (px, py) if sum(p[2] for p in near) >= 0.6 * sum(p[2] for p in points) else None


def leading_lines(segments, subject, w, h):
    """Long sloping lines that lead the eye to one place, the subject or where they meet: ([[x0, y0, x1, y1]
    shares], "subject" or "point", [x, y] shares of that place), or ([], None, None). At least two lines from
    different directions; one line on its own, or lines that miss, aren't counted."""
    long_ = [s for s in segments if 20 <= abs(s[5]) <= 70 and s[4] >= LEAD_MIN * min(w, h)]
    target, to = ((subject[0] * w, subject[1] * h) if subject else None), "subject"
    found = _aimed(long_, target, w, h) if target else []
    if len(found) < 2:
        p = _meeting_point(long_, w, h)
        target, to, found = p, "point", _aimed(long_, p, w, h) if p else []
    if len(found) < 2:
        return [], None, None
    return ([[round(x0 / w, 3), round(y0 / h, 3), round(x1 / w, 3), round(y1 / h, 3)] for x0, y0, x1, y1, _, _ in found[:4]],
            to, [round(target[0] / w, 3), round(target[1] / h, 3)])


def _aimed(lines, target, w, h):
    """The lines (one per direction) that run towards target, (x, y) pixels."""
    sx, sy, big = target[0], target[1], max(w, h)
    found = []
    for x0, y0, x1, y1, length, a in sorted(lines, key=lambda s: -s[4]):
        dx, dy = (x1 - x0) / length, (y1 - y0) / length
        if abs((sx - x0) * dy - (sy - y0) * dx) > LEAD_AIM * big:
            continue  # its line misses the subject
        t = (sx - x0) * dx + (sy - y0) * dy  # where the subject falls along it
        if 0.15 * length < t < 0.85 * length:
            continue  # the line runs through the subject, not towards it
        if any(abs(a - f[5]) < 8 for f in found):
            continue  # same direction as one already found
        found.append((x0, y0, x1, y1, length, a))
    return found


def face_triangle(faces, w, h):
    """The middles of three faces [[x, y]] (shares) when they make a clear triangle: close together, about the same
    size and not in a row. None otherwise."""
    if len(faces) != 3:
        return None
    (ax, ay), (bx, by), (cx, cy) = p = [((f[0] + f[2] / 2) * w, (f[1] + f[3] / 2) * h) for f in faces]
    tall = [f[3] * h for f in faces]
    side = max(np.hypot(ax - bx, ay - by), np.hypot(bx - cx, by - cy), np.hypot(ax - cx, ay - cy))
    if side <= 0 or side > 5 * np.mean(tall) or max(tall) > 1.8 * min(tall):
        return None
    height = abs((bx - ax) * (cy - ay) - (by - ay) * (cx - ax)) / side  # how far the third face is from the longest side
    return [[round(x / w, 3), round(y / h, 3)] for x, y in p] if height > 0.7 * np.mean(tall) and height > 0.25 * side else None


def background(rgb, gray, faces):
    """"clean" (a plain, empty background), "soft" (a real scene behind, thrown out of focus, with a sharp face) or
    None, for a photo of one or two people. rgb: about 1000 px across; gray: the 640 px copy."""
    import cv2

    if not 1 <= len(faces) <= 2:
        return None
    g = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    H, W = g.shape
    face, behind = np.zeros((H, W), bool), np.ones((H, W), bool)
    for x, y, w, h in faces:
        face[max(0, int((y + 0.15 * h) * H)):int((y + 0.85 * h) * H), max(0, int((x + 0.15 * w) * W)):int((x + 0.85 * w) * W)] = True
        behind[max(0, int((y - 0.8 * h) * H)):, max(0, int((x - 1.5 * w) * W)):max(0, int((x + 2.5 * w) * W))] = False  # not their body
    if face.sum() < 200:
        return None
    blur = lambda img, s: cv2.GaussianBlur(img, (0, 0), s)
    sm = blur(gray.astype(np.float32), 1.2)
    busy = cv2.dilate((np.hypot(cv2.Sobel(sm, cv2.CV_32F, 1, 0), cv2.Sobel(sm, cv2.CV_32F, 0, 1)) > 22).astype(np.uint8), np.ones((9, 9), np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(1 - busy)
    if n > 1 and stats[1:, 4].max() > CLEAN * busy.size:
        return "clean" if np.percentile(g[face], 99) >= 100 else None  # not a photo that's just dark
    if max(f[3] for f in faces) < 0.1 or behind.mean() < 0.12:
        return None
    fine, coarse = np.abs(g - blur(g, 1.5)), np.abs(blur(g, 4) - blur(g, 14))  # sharp detail, and shapes that survive a blur
    crisp, left = np.percentile(fine[face], 90), np.percentile(fine[behind], 95)
    return "soft" if crisp >= 4 and left < 3.5 and crisp > 2 * left and np.percentile(coarse[behind], 75) >= 6 else None


# Style notes compare the photo's own vector (from the image model, made when it was indexed) with a few phrases, and
# each needs a second sign in the picture or the camera's settings. Tried and left out: candid, street and action (often
# wrong), and concert, landscape, night, food and the like (right, but they only name what anyone can see).
STYLE_WORDS = Path(__file__).with_name("style_words.npz")  # made by scripts/build_style_words.py
SILHOUETTE, GOLDEN, LONG = 0.04, 0.042, 0.025  # how much closer to the style's phrases than to the others
LONG_SECONDS = 0.5
_words = None


def style_words():
    """{name: vectors} and "revision" from style_words.npz, or {} if the file is missing or damaged."""
    global _words
    if _words is None:
        try:
            with np.load(STYLE_WORDS) as z:
                _words = {k: str(z[k]) if k == "revision" else z[k].astype(np.float32) for k in z.files}
        except (OSError, EOFError, KeyError, ValueError, zipfile.BadZipFile, zlib.error):
            _words = {}
    return _words


def style_scores(vec):
    """{silhouette, golden, long}: how much closer the photo's vector is to the style's phrases than to the others."""
    w = style_words()
    if vec is None or not w or len(vec) != w["plain"].shape[1]:
        return {}
    near = {k: w[k] @ vec for k in w if k != "revision"}
    plain = float(near["plain"].mean())
    return {"silhouette": float(near["silhouette"].max() - near["not_silhouette"].max()),
            "golden": float(near["golden"].max()) - plain, "long": float(near["long"].max()) - plain}


def style_hits(small, vec, shutter=None):
    """Hits for a silhouette, golden light and a long exposure. small: about 320 px across; shutter: seconds."""
    import cv2

    score = style_scores(vec)
    if not score:
        return []
    g = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    hits = []
    if score["silhouette"] > SILHOUETTE and 0.05 < (g < 45).mean() < 0.8 and (g > 110).mean() > 0.12:
        hits.append({"k": "silhouette", "text": "Silhouette: dark shapes against the light"})
    bright = small[g >= np.percentile(g, 60)].astype(np.float32).mean(axis=0)  # the colour of the light: red against blue
    if score["golden"] > GOLDEN and bright[0] + 1 > 1.3 * (bright[2] + 1) and g.mean() > 45:
        hits.append({"k": "golden", "text": "Warm, low sunlight"})
    if shutter and shutter >= LONG_SECONDS and score["long"] > LONG:
        hits.append({"k": "long", "text": f"Long exposure ({speed(shutter)}): light and movement build up"})
    return hits


NAMES = {"person": "the person", "people": "the people", "surfer": "the surfer", "skier": "the skier", "snowboarder":
         "the snowboarder", "skater": "the skater", "cyclist": "the cyclist", "rider": "the rider"}


def composition(rgb, faces=(), vec=None, shutter=None, objects=(), focus=None):
    """What made it work, for the overlay: {subject, subject_box, subject_by, subject_label, horizon, symmetry, lines,
    triangle, hits: [{k, text}], tries: [{k, text}]}. hits are guides the photo follows; tries the few things a judge
    would point out (a subject lost in its background, a bright spot at the edge). faces: [x, y, w, h] fractions of the
    main faces. rgb: about 1000 px across. vec: the photo's vector from the image model, and shutter: seconds, for the
    style notes. objects, focus: as find_subject."""
    import cv2

    small = _small(np.ascontiguousarray(rgb), 320)
    gray = cv2.cvtColor(_small(rgb, 640), cv2.COLOR_RGB2GRAY)
    lum = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    h, w = gray.shape
    faces = [f for f in faces if f]
    found = find_subject(small, faces, objects, focus) or {}
    subject, box, label = found.get("at"), found.get("box"), found.get("label")
    what = NAMES.get(label) or (f"the {label}" if label else "the subject")
    segs = _segments(gray)
    hits, tries = [], []
    _, where = placement(subject, box)
    if where == "subject on a third":
        hits.append({"k": "thirds", "text": f"{what.capitalize()} on a thirds point"})
    elif where == "subject on a thirds line":
        hits.append({"k": "thirds_line", "text": f"{what.capitalize()} on a thirds line"})
    elif where == "subject centred":
        hits.append({"k": "centre", "text": f"{what.capitalize()} centred"})
    elif where == "subject fills the frame":
        hits.append({"k": "fills", "text": f"{what.capitalize()} fills the frame: nothing else to look at"})
    hz = horizon(segs, w, h)
    if hz:
        if abs(hz["angle"]) < LEVEL:
            hits.append({"k": "level", "text": "The long line across the frame is level"})
        for line, name in ((1 / 3, "upper"), (2 / 3, "lower")):
            if abs(hz["y"] - line) <= THIRD_LINE:
                hits.append({"k": "line_third", "text": f"The long line across the frame sits on the {name} thirds line"})
    else:
        up = [(s[5] - 90 if s[5] > 0 else s[5] + 90, s[4]) for s in segs if abs(s[5]) >= 80]
        if len(up) >= 2 and sum(l for _, l in up) >= 0.6 * h and abs(_median(*zip(*up))) < LEVEL:
            hits.append({"k": "upright", "text": "Upright lines straight"})
    sym = round(symmetry(gray), 2)
    if sym >= SYMMETRY:
        hits.append({"k": "symmetry", "text": "Symmetrical, left to right"})
    lines, to, point = leading_lines(segs, subject, w, h)
    if lines:
        hits.append({"k": "lines", "text": f"Lines lead the eye to {what}" if to == "subject" else "Lines lead the eye into the frame"})
    triangle = face_triangle(faces, w, h)
    if triangle:
        hits.append({"k": "triangle", "text": "The three faces make a triangle"})
    behind = background(np.ascontiguousarray(rgb), gray, faces)
    if behind:
        hits.append({"k": behind, "text": "Clean background: nothing competes with the subject" if behind == "clean"
                     else "Soft background makes the subject stand out"})
    apart = separation(small, box)
    if apart and not behind:
        if apart["tone"] >= STANDS_APART or apart["sharp"] >= SHARPER:
            hits.append({"k": "apart", "text": f"{what.capitalize()} stands apart from the background"
                         + (" by focus" if apart["tone"] < STANDS_APART else "")})
        elif apart["tone"] < BLENDS and apart["sharp"] < 1.3:
            tries.append({"k": "blends", "text": f"{what.capitalize()} blends into the background: look for a plainer or contrasting one"})
    if box and box[2] * box[3] <= SPACE_SUBJECT and plain_share(lum) >= SPACE_CLEAN:
        hits.append({"k": "space", "text": f"Open space around {what} gives it room and scale"})
    key = tonal_key(lum)
    if key:
        hits.append({"k": key + "_key", "text": "High key: bright and airy" if key == "high" else "Low key: dark and moody, lit where it matters"})
    grey = float(cv2.cvtColor(small, cv2.COLOR_RGB2HSV)[..., 1].mean()) / 255 < GREY_SAT
    scheme = None if grey else colour_scheme(small)
    if scheme in SCHEMES:
        hits.append({"k": "colours", "text": SCHEMES[scheme]})
    elif scheme == "busy":
        tries.append({"k": "busy", "text": "Many strong colours compete: a tighter crop would simplify it"})
    side = bright_edge(small, box) if found else None
    if side:
        tries.append({"k": "bright_edge", "text": f"A bright spot at the {side} edge pulls the eye away from {what}"})
    hits += style_hits(small, vec, shutter)
    return {"subject": subject, "subject_box": box, "subject_by": found.get("by"), "subject_label": label, "horizon": hz,
            "symmetry": sym, "lines": lines, "lines_to": point, "triangle": triangle, "hits": hits, "tries": tries}
