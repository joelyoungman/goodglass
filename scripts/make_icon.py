"""Renders the GoodGlass mark (docs/brand/goodglass-mark.svg, the same shapes) into webui.ico and installer/mac/icon.png:

  <venv python> scripts/make_icon.py . preview.png
"""
import sys
import numpy as np
from PIL import Image, ImageDraw
root = sys.argv[1]
S = 2048; k = S / 64
def hexc(h): h = h.lstrip("#"); return np.array([int(h[i:i+2], 16) for i in (0, 2, 4)], np.float32)
def bez(p0, p1, p2, p3, n=60):
    t = np.linspace(0, 1, n)[:, None]
    return ((1-t)**3)*p0 + 3*((1-t)**2)*t*p1 + 3*(1-t)*t**2*p2 + t**3*p3
def path(segs):
    pts = []
    for s in segs: pts += [tuple(p) for p in bez(*[np.array(x, float) for x in s])]
    return [(x*k, y*k) for x, y in pts]
yy, xx = np.mgrid[0:S, 0:S].astype(np.float32) + 0.5
r = np.hypot(xx - 32*k, yy - 32*k)
img = np.zeros((S, S, 4), np.float32)
def paint(mask, rgb, a=1.0):
    m = mask[..., None] * a
    img[..., :3] = img[..., :3] * (1 - m) + rgb * m
    img[..., 3:] = img[..., 3:] * (1 - m) + m
def soft(d):  # anti-aliased edge from signed distance in px (inside negative)
    return np.clip(0.5 - d, 0, 1)
paint(soft(r - 31*k), hexc("#0B1215"))
lens = soft(r - 27*k)
t = np.clip(yy / (23.5*k), 0, 1)[..., None]
sky = hexc("#1B4C57") * (1 - t) + hexc("#3E9AA0") * t
t2 = np.clip((yy - 23*k) / (41*k), 0, 1)[..., None]
sea = hexc("#14606A") * (1 - t2) + hexc("#062027") * t2
m = lens[..., None]
col = np.where((yy < 23.5*k)[..., None], sky, sea)
img[..., :3] = img[..., :3] * (1 - m) + col * m
def poly_mask(points):
    im = Image.new("L", (S, S), 0); ImageDraw.Draw(im).polygon(points, fill=255); return np.asarray(im, np.float32) / 255
wave = [((3, 44), (13, 37), (21, 36), (28, 41)), ((28, 41), (34, 45.5), (42, 46), (50, 40)), ((50, 40), (54, 37), (58, 36.5), (62, 37.5))]
wp = path(wave)
paint(poly_mask(wp + [(62*k, 64*k), (3*k, 64*k)]) * lens, hexc("#0A2E36"))
line = Image.new("L", (S, S), 0); ImageDraw.Draw(line).line(wp, fill=255, width=int(1.7*k), joint="curve")
paint(np.asarray(line, np.float32) / 255 * lens, hexc("#A8E6DD"))
sand = path([((3, 57), (20, 51.5), (44, 51.5), (62, 57))])
paint(poly_mask(sand + [(62*k, 64*k), (3*k, 64*k)]) * lens, hexc("#D9C49F"))
paint(soft(np.abs(r - 27.6*k) - 0.7*k), hexc("#CFE9E5"), 0.85)
arc = Image.new("L", (S, S), 0)
ImageDraw.Draw(arc).arc([11*k, 11*k, 53*k, 53*k], start=208, end=262, fill=255, width=int(2.2*k))
paint(np.asarray(arc, np.float32) / 255, hexc("#FFFFFF"), 0.6)
out = Image.fromarray(np.clip(img * [1, 1, 1, 255], 0, 255).astype(np.uint8), "RGBA")
big = out.resize((1024, 1024), Image.LANCZOS)
big.save(f"{root}/installer/mac/icon.png")
out.resize((256, 256), Image.LANCZOS).save(f"{root}/webui.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
if len(sys.argv) > 2:
    big.resize((256, 256), Image.LANCZOS).save(sys.argv[2])
print("ok")
