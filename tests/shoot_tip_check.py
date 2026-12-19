"""Checks the one-tip-per-shoot rules (mediaindex.shoot_tip) on made-up shoots. No photos or index needed:

  <venv python> tests/shoot_tip_check.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import mediaindex as mi  # noqa: E402


def shot(i, exp="1/250", f=5.6, focal=50, faces=1, problems=(), flag="", video=False):
    return {"key": f"k{i}", "source": f"no-such-file-{i}.jpg", "camera": "Test", "exposure": exp, "fnumber": f, "focal": focal, "main_faces": faces,
            "problems": list(problems), "flag": flag, **({"video": True} if video else {})}


def rule(shots):
    tip = mi.shoot_tip(shots)
    return tip and tip["rule"]


def main():
    tip = mi.shoot_tip([shot(i, "1/30", problems=["blurry"]) for i in range(12)] + [shot(100 + i) for i in range(20)])
    assert tip["text"].startswith("12 shots at 1/30s came out soft; use 1/125s or faster at this zoom"), tip
    assert tip["count"] == 12 and len(tip["keys"]) == 12
    tip = mi.shoot_tip([shot(i, e, faces=0, problems=["softer than the others"]) for i, e in enumerate(["1/15", "1/30", "1/60"])])
    assert tip["text"].startswith("3 shots at 1/15 to 1/60s came out soft"), tip
    # held steady (1/250s at 50 mm) but people moved: the Why? card's "freeze people" advice
    tip = mi.shoot_tip([shot(i, "1/125", focal=24, problems=["blurry"]) for i in range(4)] + [shot(9 + i, "1/500") for i in range(9)])
    assert tip and "1/250s or faster to freeze people" in tip["text"], tip
    # never a tip from a choice: shots you picked, long exposures, exposure alone, a phone wide open
    assert rule([shot(i, "1/30", problems=["blurry"], flag="pick" if i < 3 else "") for i in range(5)]) is None
    assert rule([shot(i, "1/2", problems=["blurry"]) for i in range(10)]) is None
    assert rule([shot(i, problems=["too dark", "too bright"]) for i in range(10)]) is None
    assert rule([shot(i, f=1.8, focal=4.3, problems=["faces out of focus"]) for i in range(5)]) is None
    # slow shots no softer than fast ones: shutter speed isn't the cause
    assert rule([shot(i, "1/30", problems=["blurry"]) for i in range(3)] + [shot(10 + i, "1/30") for i in range(3)]
                + [shot(20 + i, "1/500", problems=["blurry"]) for i in range(6)]) is None
    tip = mi.shoot_tip([shot(i, f=1.8, focal=85, faces=3, problems=["faces out of focus"]) for i in range(5)]
                       + [shot(50 + i, f=1.8, focal=85, faces=3) for i in range(5)])
    assert tip["rule"] == "wide-aperture" and "f/1.8" in tip["text"] and "everyone" in tip["text"], tip
    assert rule([shot(i, problems=["eyes closed (1 of 4)"]) for i in range(4)] + [shot(50 + i) for i in range(10)]) == "eyes-closed"
    assert rule([shot(i, "1/30", problems=["blurry"]) for i in range(2)]) is None  # too few to be a pattern
    assert mi.shoot_tip([]) is None and mi.shoot_tip([shot(1, video=True)]) is None
    print("shoot tips: all good")


if __name__ == "__main__":
    main()
