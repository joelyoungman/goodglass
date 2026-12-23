"""Checks the Why? card's coaching (aesthetics.judge) on made-up photos. No photos or index needed:

  <venv python> tests/coach_check.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import cv2  # noqa: E402
import numpy as np  # noqa: E402

import aesthetics as a  # noqa: E402

LOOKS = {"contrast": 0.6, "colour": 65, "grey": False, "tilt": 0.2, "subject": [0.5, 0.5], "cut": 0}
FINE, SMALL = [0.4, 0.3, 0.2, 0.25], [0.48, 0.48, 0.03, 0.04]


def photo(box=FINE, kind="people", looks=None, all_faces=1, **kw):
    args = {"sharp_score": 95, "faces": 1, "judged": 1, "eyes_open": 1, "smiling": 1, **kw}
    j = a.judge({**LOOKS, **(looks or {})}, kind=kind, face_boxes=[box], all_faces=all_faces, **args)
    return j, next(r["note"] for r in j["report"] if r["k"] == "framing"), j["coach"]["next"] or ""


def main():
    good, note, tip = photo()
    assert good["coach"]["nailed"] == "sharp focus" and not tip, (good["coach"], note)
    # small in the frame: a tip only, never points, and only for one person in a people shoot
    small, note, tip = photo(SMALL)
    assert "small in the frame" in note and tip.startswith("If they're the subject"), (note, tip)
    assert small["score"] == good["score"] and small["stars"] == good["stars"]
    for kw in ({"kind": "general"}, {"kind": "scenery"}, {"kind": "action"}, {"all_faces": 4}):
        _, note, tip = photo(SMALL, **kw)
        assert "small" not in note + tip, (kw, note, tip)
    _, _, tip = photo(SMALL, problems=["eyes closed"], eyes_open=0, smiling=0)
    assert tip.startswith("If they're"), tip  # not about a smile too small to see
    _, _, tip = photo(SMALL, problems=["too dark"])
    assert tip.startswith("Add light"), tip  # a real problem comes first
    # a horizon through the middle: a tip only, in a landscape shoot with nobody in it, and not for a reflection
    def view(hz, kind="scenery", sym=0.1, faces=0):
        return a.judge({**LOOKS, "horizon": hz, "symmetry": sym}, kind=kind, sharp_score=95, faces=faces, all_faces=faces,
                       face_boxes=[FINE] * faces)
    half, third = view(0.5), view(0.34)
    assert half["coach"]["next"].startswith("The horizon cuts") and half["score"] == third["score"], half
    assert not any(j["coach"]["next"] for j in (third, view(None), view(0.5, "general"), view(0.5, sym=0.8), view(0.5, faces=1)))
    # light on the face: a tip only, never points, and never for a dark face on its own
    def lit(kind="people", grey=False, problems=(), **light):
        j, _, tip = photo(kind=kind, looks={"grey": grey, "face_light": {"hi": 170, "mid": 130, "behind": 120, "hot": 0, **light}}, problems=problems)
        return j, tip
    plain, backlit, patchy = lit(), lit(hi=70, mid=50, behind=200), lit(hot=0.2)
    assert not plain[1] and "much brighter than the face" in backlit[1] and "harsh" in patchy[1], (plain[1], backlit[1], patchy[1])
    assert plain[0]["score"] == backlit[0]["score"] == patchy[0]["score"]
    assert not lit(hi=70, mid=50, behind=60)[1] and not lit(hi=100, mid=40, behind=200)[1]  # an evenly dim photo; dark skin in good light
    assert any(r["note"] == "well exposed overall, but the face is in shadow against a bright background" for r in backlit[0]["report"])
    assert not lit(hot=0.2, grey=True)[1]
    for kind in ("scenery", "action"):
        assert not lit(kind, hi=70, mid=50, behind=200)[1]
    assert "much brighter than the face" in lit(problems=["too dark"], hi=70, mid=50, behind=200)[1]  # says more than "add light"
    assert "too dark" in next(r["note"] for r in lit(problems=["too dark"])[0]["report"] if r["k"] == "exposure")
    assert a.coach([("exposure", "", 10, 1.0, "")], tips={"exposure": "x"})["nailed"] is None
    # looking room: a tip only, for one person facing out of the frame with no room ahead
    right = [0.7, 0.3, 0.2, 0.25]  # a tenth of the frame in front of someone facing right
    def facing(turn, box=right, **kw):
        j, note, tip = photo(box, looks={"turn": turn}, **kw)
        return j["score"], "looking out" in note, tip
    out, into = facing(0.2), facing(-0.2)
    assert out[1] and out[2].startswith("They're looking out") and not into[1] and out[0] == into[0], (out, into)
    assert facing(-0.2, [0.1, 0.3, 0.2, 0.25])[1]  # the mirror image
    assert not facing(0.05)[1] and not facing(None)[1] and not facing(0.2, FINE)[1] and not facing(0.2, all_faces=2)[1]
    assert not photo(right, looks={"turn": 0.2, "cut": 1})[1].count("looking out")
    assert facing(0.2, problems=["too dark"])[2].startswith("Add light")
    # headroom
    assert "space above" in photo([0.4, 0.6, 0.15, 0.2])[1]
    assert "top of the head" in photo([0.4, 0.03, 0.2, 0.25])[1]
    assert "chin" in photo([0.4, 0.75, 0.2, 0.25], looks={"cut": 1})[1]
    tight, note, _ = photo([0.25, 0.0, 0.5, 0.6], looks={"cut": 1})
    assert "tight crop" in note and tight["score"] == good["score"], note
    # why it's soft: only when it is, never for being less sharp than the rest of a sharp shoot
    for score in (0, 10, 60):
        j, _, tip = photo(sharp_score=score, shutter=1 / 1000, f35=85, focal=85)
        assert not tip and "missed" not in j["report"][0]["note"], (score, j["report"][0], tip)
    j, _, tip = photo(problems=["blurry"], shutter=1 / 20, f35=50, focal=50)
    assert "shake at 1/20s" in j["report"][0]["note"] and "1/125s" in tip, (j["report"][0], tip)
    assert photo(problems=["blurry"])[2].startswith("Use a faster shutter")
    assert "shake at 1/20s" in a.why_soft(1 / 20, 50, 50, True, "general")[0]
    assert "moved at 1/125s" in a.why_soft(1 / 125, 35, 35, True, "general")[0]
    assert "focus probably missed" in a.why_soft(1 / 1000, 85, 85, True, "general")[0]
    assert "30s exposure" in a.why_soft(30, 24, 24, False, "scenery")[0]
    # what made it work: faces in a triangle, soft and clean backgrounds
    tri = [[0.3, 0.4, 0.1, 0.15], [0.5, 0.4, 0.1, 0.15], [0.4, 0.6, 0.1, 0.15]]
    assert len(a.face_triangle(tri, 900, 600)) == 3
    assert not a.face_triangle([[x, 0.4, 0.1, 0.15] for x in (0.2, 0.4, 0.6)], 900, 600)  # in a row
    assert not a.face_triangle(tri[:2], 900, 600) and not a.face_triangle([*tri[:2], [0.4, 0.6, 0.2, 0.4]], 900, 600)
    rng, face = np.random.default_rng(1), [0.4, 0.3, 0.2, 0.3]

    def behind(scene, level=150):
        img = np.clip(scene, 0, 255).astype(np.uint8)
        img[180:360, 360:540] = np.clip(level + rng.normal(0, 30, (180, 180)), 0, 255)  # a detailed, sharp face
        return [h["k"] for h in a.composition(np.repeat(img[..., None], 3, 2), [face])["hits"]]
    noise = rng.normal(0, 1, (600, 900)).astype(np.float32)
    blurred = cv2.GaussianBlur(noise, (0, 0), 12)
    assert "clean" in behind(np.full((600, 900), 200.0)) and "clean" not in behind(np.full((600, 900), 5.0), level=10)
    soft = behind(128 + blurred / blurred.std() * 45)
    assert "soft" in soft and "clean" not in soft, soft
    assert not {"soft", "clean"} & set(behind(128 + noise * 45))  # a busy, sharp background
    # the subject: faces first, then what the detector found (a surfer is the person and the board), then what stands out
    blank = np.full((200, 300, 3), 120, np.uint8)
    surfer = a.find_subject(blank, (), [("person", 0.9, [0.6, 0.3, 0.05, 0.12]), ("surfboard", 0.6, [0.58, 0.4, 0.1, 0.03]),
                                        ("person", 0.55, [0.8, 0.6, 0.2, 0.4]), ("vase", 0.9, [0.1, 0.1, 0.3, 0.3])])
    assert surfer["label"] == "surfer" and surfer["by"] == "object" and abs(surfer["at"][0] - 0.625) < 0.01, surfer
    pair = a.find_subject(blank, (), [("dog", 0.8, [0.1, 0.3, 0.2, 0.3]), ("dog", 0.7, [0.5, 0.3, 0.2, 0.3])])
    assert pair["label"] == "dogs" and pair["box"] == [0.1, 0.3, 0.6, 0.3], pair
    assert a.find_subject(blank, [[0.4, 0.3, 0.2, 0.3]], [("dog", 0.9, [0, 0, 1, 1])])["by"] == "faces"
    assert a.find_subject(blank, (), [("banana", 0.9, [0.4, 0.4, 0.2, 0.2])]) is None  # nothing stands out on grey
    assert a.find_subject(blank, (), (), (0.3, 0.6))["by"] == "focus"
    spot = blank.copy()
    cv2.circle(spot, (200, 70), 18, (220, 40, 40), -1)  # a red ball off-centre on grey
    seen = a.find_subject(spot)
    assert seen["by"] == "stands out" and abs(seen["at"][0] - 0.667) < 0.03 and abs(seen["at"][1] - 0.35) < 0.03, seen
    assert a.placement([0.34, 0.66])[1] == "subject on a third" and a.placement([0.34, 0.5])[1] == "subject on a thirds line"
    assert a.placement([0.5, 0.5], [0.1, 0.05, 0.8, 0.9])[1] == "subject fills the frame"
    # more of what judges look for
    assert a.separation(spot, seen["box"])["tone"] >= a.STANDS_APART
    dull = blank.copy()
    dull[60:100, 120:170] = 124
    assert a.separation(dull, [0.4, 0.3, 0.17, 0.2])["tone"] < a.BLENDS
    hot = np.full((200, 300, 3), 60, np.uint8)
    hot[0:12, 280:300] = 255  # a small bright patch in the top corner, far from the subject
    assert a.bright_edge(hot, [0.3, 0.4, 0.2, 0.2]) in ("top", "right") and a.bright_edge(hot, [0.85, 0, 0.15, 0.2]) is None
    two = np.zeros((100, 200, 3), np.uint8)
    two[:, :100], two[:, 100:] = (230, 120, 30), (30, 90, 220)  # orange and blue
    assert a.colour_scheme(two) == "opposites" and a.colour_scheme(np.full((50, 50, 3), 128, np.uint8)) is None
    assert a.tonal_key(np.full((50, 50), 220)) == "high" and a.tonal_key(np.r_[np.full(95, 20), np.full(5, 230)]) == "low"
    looks = {**LOOKS, "subject_box": [0.4, 0.3, 0.17, 0.2], "apart": {"tone": 3, "sharp": 1.0}}
    j = a.judge(looks, sharp_score=95, kind="scenery")
    framing = next(r for r in j["report"] if r["k"] == "framing")
    assert "blends" in framing["note"] and framing["v"] <= 0.6 and "blends" in j["coach"]["next"], (framing, j["coach"])
    # style notes: the vector has to match, and so does the picture or the shutter speed
    w, root = a.style_words(), Path(a.__file__).parent
    assert w["revision"] in (root / "mediaindex.py").read_text(encoding="utf-8"), "style_words.npz is for another model: run scripts/build_style_words.py"
    assert "style_words.npz" in (root / "scripts" / "build_installer.py").read_text(encoding="utf-8")
    dusk = np.zeros((200, 320, 3), np.uint8)
    dusk[:120] = (230, 150, 70)  # a warm sky over dark ground
    noon = np.full((200, 320, 3), (120, 150, 200), np.uint8)
    ks = lambda img, k, **kw: {h["k"] for h in a.style_hits(img, w[k][0], **kw)}
    assert "silhouette" in ks(dusk, "silhouette") and "silhouette" not in ks(noon, "silhouette")
    assert "golden" in ks(dusk, "golden") and "golden" not in ks(noon, "golden")
    assert "long" in ks(noon, "long", shutter=20) and "long" not in ks(noon, "long", shutter=1 / 60) | ks(noon, "long")
    assert not ks(dusk, "plain", shutter=20) and not a.style_hits(dusk, None, 20) and not a.style_hits(dusk, np.ones(8, np.float32))
    print("coaching: all good")


if __name__ == "__main__":
    main()
