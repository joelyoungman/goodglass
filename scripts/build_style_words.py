"""Make style_words.npz: the phrases behind "What made it work"'s style notes (silhouette, golden hour, long exposure),
already turned into vectors by the image model, so the app never loads the 4.3 GB model just for them. Run it again
only when the phrases or MODEL_REVISION change, then check the limits in aesthetics.py on real photos:

  <venv python> scripts/build_style_words.py
"""
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import mediaindex as mi  # noqa: E402

PHRASES = {
    "silhouette": ["a silhouette photo", "the dark silhouette of a person against a bright sky",
                   "dark shapes outlined against the light", "a silhouette at sunset"],
    # what gets mistaken for one: a photo has to be more like a silhouette than like any of these
    "not_silhouette": ["a textured surface", "patterned fabric", "a shadow on the ground", "rock or tree bark",
                       "a studio portrait", "a person's face", "plants and leaves", "a wide view of the sea"],
    "golden": ["a photo in golden hour light", "warm low sunlight at sunset", "golden evening light"],
    "long": ["a long exposure photo", "light trails from a long exposure", "silky smooth water from a long exposure"],
    "plain": ["a photo", "a snapshot", "an ordinary photo", "a picture of something", "a photo of a place",
              "a photo of people", "a photo of an object"],
}

if __name__ == "__main__":
    words = {k: np.stack([mi.embed_text(p) for p in v]).astype(np.float16) for k, v in PHRASES.items()}
    np.savez_compressed(ROOT / "style_words.npz", revision=np.array(mi.MODEL_REVISION), **words)
    print("style_words.npz:", {k: v.shape for k, v in words.items()})
