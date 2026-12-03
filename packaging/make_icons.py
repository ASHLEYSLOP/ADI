"""Draws the app icon (a CD behind a floppy) into assets/. Needs Pillow.

    python packaging/make_icons.py

Writes icon.png (1024), icon-256.png, icon.ico, and on macOS icon.icns (via iconutil).
"""

import os
import shutil
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(HERE, "..", "assets")
S = 4  # draw big, then shrink, for smooth edges


def gradient(size, top, bottom):
    img = Image.new("RGBA", size)
    d = ImageDraw.Draw(img)
    for y in range(size[1]):
        t = y / max(size[1] - 1, 1)
        d.line([(0, y), (size[0], y)],
               fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)) + (255,))
    return img


def draw():
    n = 1024 * S
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))

    def box(x1, y1, x2, y2):
        return [x1 * S, y1 * S, x2 * S, y2 * S]

    # Background tile.
    mask = Image.new("L", (n, n), 0)
    ImageDraw.Draw(mask).rounded_rectangle(box(100, 100, 924, 924), radius=185 * S, fill=255)
    img.paste(gradient((n, n), (66, 133, 244), (28, 74, 170)), (0, 0), mask)
    d = ImageDraw.Draw(img)

    # The CD, behind.
    cx, cy, r = 400, 405, 245
    d.ellipse(box(cx - r, cy - r, cx + r, cy + r), fill=(214, 221, 231, 255))
    d.ellipse(box(cx - r + 18, cy - r + 18, cx + r - 18, cy + r - 18), fill=(232, 237, 244, 255))
    d.pieslice(box(cx - r + 18, cy - r + 18, cx + r - 18, cy + r - 18), 200, 250,
               fill=(196, 226, 247, 255))
    d.pieslice(box(cx - r + 18, cy - r + 18, cx + r - 18, cy + r - 18), 20, 60,
               fill=(247, 222, 236, 255))
    d.ellipse(box(cx - 85, cy - 85, cx + 85, cy + 85), fill=(200, 208, 219, 255))
    d.ellipse(box(cx - 42, cy - 42, cx + 42, cy + 42), fill=(46, 101, 205, 255))

    # The floppy, in front.
    x1, y1, x2, y2 = 440, 430, 830, 840
    shadow = Image.new("L", (n, n), 0)
    ImageDraw.Draw(shadow).rounded_rectangle(box(x1 + 10, y1 + 16, x2 + 10, y2 + 16),
                                             radius=26 * S, fill=90)
    img.paste((10, 25, 60, 255), (0, 0), shadow)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle(box(x1, y1, x2, y2), radius=24 * S, fill=(38, 40, 46, 255))
    d.rectangle(box(535, y1, 770, 575), fill=(201, 206, 214, 255))          # shutter
    d.rectangle(box(690, y1 + 26, 738, 550), fill=(38, 40, 46, 255))        # shutter window
    d.rounded_rectangle(box(482, 618, 788, 818), radius=12 * S, fill=(246, 243, 236, 255))  # label
    for y in (668, 712, 756):
        d.rounded_rectangle(box(512, y, 758, y + 10), radius=5 * S, fill=(66, 133, 244, 255))
    return img.resize((1024, 1024), Image.LANCZOS)


def main():
    os.makedirs(ASSETS, exist_ok=True)
    icon = draw()
    icon.save(os.path.join(ASSETS, "icon.png"))
    icon.resize((256, 256), Image.LANCZOS).save(os.path.join(ASSETS, "icon-256.png"))
    icon.save(os.path.join(ASSETS, "icon.ico"),
              sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    if sys.platform == "darwin" and shutil.which("iconutil"):
        tmp = tempfile.mkdtemp()
        iconset = os.path.join(tmp, "icon.iconset")
        os.makedirs(iconset)
        for size in (16, 32, 128, 256, 512):
            icon.resize((size, size), Image.LANCZOS).save(os.path.join(iconset, f"icon_{size}x{size}.png"))
            icon.resize((size * 2, size * 2), Image.LANCZOS).save(
                os.path.join(iconset, f"icon_{size}x{size}@2x.png"))
        subprocess.run(["iconutil", "-c", "icns", iconset, "-o", os.path.join(ASSETS, "icon.icns")],
                       check=True)
        shutil.rmtree(tmp)
    print("icons written to", os.path.normpath(ASSETS))


if __name__ == "__main__":
    main()
