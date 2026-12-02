"""Draw each camera candidate's projected skeletons over a screenshot, one tile per candidate."""
import json
import sys

from PIL import Image, ImageDraw

shot, proj, out = sys.argv[1], sys.argv[2], sys.argv[3]
base = Image.open(shot).convert("RGB").resize((1920, 1080))
cands = json.load(open(proj, encoding="utf-8"))
colours = [(255, 0, 255), (0, 255, 255), (0, 255, 0), (255, 128, 0), (255, 255, 0), (255, 255, 255)]
tiles = []
for i, c in enumerate(cands):
    im = base.copy()
    d = ImageDraw.Draw(im)
    for slot, x0, y0, x1, y1 in c["lines"]:
        d.line([(x0, y0), (x1, y1)], fill=colours[slot % len(colours)], width=4)
    d.rectangle([0, 0, 1920, 60], fill=(0, 0, 0))
    d.text((10, 10), c["label"], fill=(255, 255, 255), font_size=40)
    tiles.append(im.resize((960, 540)))
cols = 2
rows = (len(tiles) + cols - 1) // cols
sheet = Image.new("RGB", (960 * cols, 540 * max(rows, 1)))
for i, t in enumerate(tiles):
    sheet.paste(t, ((i % cols) * 960, (i // cols) * 540))
sheet.save(out)
print(f"{len(cands)} candidates -> {out}")
