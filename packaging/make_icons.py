"""Draws the app icon (a CD behind a floppy) into assets/. Needs Pillow.

    python packaging/make_icons.py

Writes icon.png (1024), icon-256.png, icon.ico, and on macOS icon.icns (via iconutil), plus
social-preview.png (1280x640), the picture GitHub shows when the repo's link is shared. Upload it
under the repo's Settings › General › Social preview.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import textwrap

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(HERE, "..", "assets")
S = 4  # draw big, then shrink, for smooth edges


def gradient(size, top, bottom):
    img = Image.new("RGBA", size)
    d = ImageDraw.Draw(img)
    for y in range(size[1]):
        t = y / max(size[1] - 1, 1)
        d.line(
            [(0, y), (size[0], y)],
            fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bottom, strict=True)) + (255,),
        )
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
    d.pieslice(
        box(cx - r + 18, cy - r + 18, cx + r - 18, cy + r - 18), 200, 250, fill=(196, 226, 247, 255)
    )
    d.pieslice(
        box(cx - r + 18, cy - r + 18, cx + r - 18, cy + r - 18), 20, 60, fill=(247, 222, 236, 255)
    )
    d.ellipse(box(cx - 85, cy - 85, cx + 85, cy + 85), fill=(200, 208, 219, 255))
    d.ellipse(box(cx - 42, cy - 42, cx + 42, cy + 42), fill=(46, 101, 205, 255))

    # The floppy, in front.
    x1, y1, x2, y2 = 440, 430, 830, 840
    shadow = Image.new("L", (n, n), 0)
    ImageDraw.Draw(shadow).rounded_rectangle(
        box(x1 + 10, y1 + 16, x2 + 10, y2 + 16), radius=26 * S, fill=90
    )
    img.paste((10, 25, 60, 255), (0, 0), shadow)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle(box(x1, y1, x2, y2), radius=24 * S, fill=(38, 40, 46, 255))
    d.rectangle(box(535, y1, 770, 575), fill=(201, 206, 214, 255))  # shutter
    d.rectangle(box(690, y1 + 26, 738, 550), fill=(38, 40, 46, 255))  # shutter window
    d.rounded_rectangle(box(482, 618, 788, 818), radius=12 * S, fill=(246, 243, 236, 255))  # label
    for y in (668, 712, 756):
        d.rounded_rectangle(box(512, y, 758, y + 10), radius=5 * S, fill=(66, 133, 244, 255))
    return img.resize((1024, 1024), Image.Resampling.LANCZOS)


def font(style, size):
    """Avenir Next on a Mac, else Pillow's built-in font."""
    path = "/System/Library/Fonts/Avenir Next.ttc"
    for i in range(12):
        try:
            f = ImageFont.truetype(path, size * S, index=i)
        except OSError:
            break
        if f.getname()[1] == style:
            return f
    return ImageFont.load_default(size * S)


def social_preview(icon):
    w, h = 1280, 640
    img = gradient((w * S, h * S), (250, 251, 254), (226, 235, 250))
    img.alpha_composite(
        icon.resize((440 * S, 440 * S), Image.Resampling.LANCZOS), (60 * S, 100 * S)
    )
    d = ImageDraw.Draw(img)

    x, width = 530, 680
    title = font("Bold", 96), ["Ashley’s", "Disk Imager"], (22, 34, 64), 104
    words = "One button makes a full image of a floppy, CD, DVD, Zip disk or memory card."
    blurb = font("Medium", 34), textwrap.wrap(words, 34), (70, 82, 105), 46
    footer = font("Demi Bold", 30), ["Free for Mac, Windows and Linux"], (46, 101, 205), 40
    blocks = [(title, 18), (blurb, 26), (footer, 0)]
    height = sum(len(lines) * step + gap for (_, lines, _, step), gap in blocks)
    y = (h - height) / 2
    for (f, lines, colour, step), gap in blocks:
        for line in lines:
            assert d.textlength(line, font=f) <= width * S, line
            d.text((x * S, y * S), line, font=f, fill=colour + (255,))
            y += step
        y += gap
    return img.resize((w, h), Image.Resampling.LANCZOS).convert("RGB")


def main():
    os.makedirs(ASSETS, exist_ok=True)
    icon = draw()
    social_preview(icon).save(os.path.join(ASSETS, "social-preview.png"), optimize=True)
    icon.save(os.path.join(ASSETS, "icon.png"))
    icon.resize((256, 256), Image.Resampling.LANCZOS).save(os.path.join(ASSETS, "icon-256.png"))
    icon.save(
        os.path.join(ASSETS, "icon.ico"),
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    if sys.platform == "darwin" and shutil.which("iconutil"):
        tmp = tempfile.mkdtemp()
        iconset = os.path.join(tmp, "icon.iconset")
        os.makedirs(iconset)
        for size in (16, 32, 128, 256, 512):
            icon.resize((size, size), Image.Resampling.LANCZOS).save(
                os.path.join(iconset, f"icon_{size}x{size}.png")
            )
            icon.resize((size * 2, size * 2), Image.Resampling.LANCZOS).save(
                os.path.join(iconset, f"icon_{size}x{size}@2x.png")
            )
        subprocess.run(
            ["iconutil", "-c", "icns", iconset, "-o", os.path.join(ASSETS, "icon.icns")],  # ruff: ignore[S607] baseline: review in the cleanup
            check=True,
        )
        shutil.rmtree(tmp)
    print("icons written to", os.path.normpath(ASSETS))


if __name__ == "__main__":
    main()
