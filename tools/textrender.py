"""Accurate preview: draws the frame with a real monospace font.

The block-based preview is misleading for glyph art (every '=' becomes a square),
so this renders each cell with Consolas and the true fg/bg colours — i.e. what the
terminal shows. Run with a Python that has Pillow (dev tool only; the package
itself stays stdlib + psutil).
"""
import pathlib
import sys

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))


FONT_PATH = r"C:\Windows\Fonts\consola.ttf"
CW, CH = 9, 18          # Consolas at 15px is roughly 9x18


def render(cells, path, title="city"):
    img = Image.new("RGB", (len(cells[0]) * CW, len(cells) * CH), (0, 0, 0))
    draw = ImageDraw.Draw(img)
    font = ImageFont.truetype(FONT_PATH, 15)
    for y, row in enumerate(cells):
        for x, (glyph, fg, bg) in enumerate(row):
            box = [x * CW, y * CH, (x + 1) * CW, (y + 1) * CH]
            draw.rectangle(box, fill=tuple(bg))
            if glyph != " ":
                draw.text((x * CW, y * CH - 2), glyph, font=font, fill=tuple(fg))
    img.save(path)
    print(f"{path}  {img.size[0]}x{img.size[1]}")
