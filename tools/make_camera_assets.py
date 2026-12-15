"""Draws the two pictures OBS uses for the corner camera box.

cam-mask.png   - full-canvas alpha mask: an opaque rounded rectangle where the cropped camera
                 sits (top-left 810x1080 of the nested "Camera (portrait)" scene). OBS's
                 Image Mask filter stretches the mask over the whole nested scene.
cam-border.png - the 1px #ccc rounded outline, drawn at the final on-screen size.
Both are drawn 4x larger and shrunk, so the curves are smooth rather than jagged.
"""
from PIL import Image, ImageDraw
import sys
from pathlib import Path

CANVAS = (1920, 1080)
CROP_W, CROP_H = 810, 1080          # 3:4 portrait cut from the 1920x1080 camera picture
SCALE = 1 / 3                        # shown at 270x360 on the 1920x1080 canvas
RADIUS = 16                          # corner radius as seen on screen
BORDER = "#cccccc"
SS = 4                               # supersampling factor

def mask(path):
    big = Image.new("RGBA", (CANVAS[0] * SS, CANVAS[1] * SS), (0, 0, 0, 0))
    r = int(RADIUS / SCALE) * SS
    ImageDraw.Draw(big).rounded_rectangle((0, 0, CROP_W * SS - 1, CROP_H * SS - 1), r, fill=(255, 255, 255, 255))
    big.resize(CANVAS, Image.LANCZOS).save(path)

def border(path, width=1):
    w, h = round(CROP_W * SCALE), round(CROP_H * SCALE)
    big = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
    ImageDraw.Draw(big).rounded_rectangle((0, 0, w * SS - 1, h * SS - 1), RADIUS * SS, outline=BORDER, width=width * SS)
    big.resize((w, h), Image.LANCZOS).save(path)

if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parent.parent / "assets")
    mask(f"{out}/cam-mask.png")
    border(f"{out}/cam-border.png")


# --- Recording badge (top-left of what attendees see) --------------------------------
FONT = "/usr/share/fonts/truetype/ubuntu/Ubuntu-B.ttf"
if not Path(FONT).is_file():
    FONT = "DejaVuSans-Bold.ttf"

def pill(path, text, bg, dot=False, h=44, size=22):
    from PIL import ImageFont
    pad = h * 18 // 44
    font = ImageFont.truetype(FONT, size * SS)
    tw = int(ImageDraw.Draw(Image.new("RGBA", (1, 1))).textlength(text, font=font) / SS)
    dot_w = h // 2 if dot else 0
    w = pad * 2 + dot_w + tw
    big = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    d.rounded_rectangle((0, 0, w * SS - 1, h * SS - 1), h * SS // 2, fill=bg)
    x = pad * SS
    if dot:
        r = h * 6 // 44 * SS
        cy = h * SS // 2
        d.ellipse((x, cy - r, x + 2 * r, cy + r), fill="white")
        x += dot_w * SS
    d.text((x, h * SS // 2), text, font=font, fill="white", anchor="lm")
    big.resize((w, h), Image.LANCZOS).save(path)

def rec_dot(path):
    s = 11
    big = Image.new("RGBA", (s * SS, s * SS), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    d.ellipse((0, 0, s * SS - 1, s * SS - 1), fill=(255, 255, 255, 200))
    d.ellipse((1 * SS, 1 * SS, (s - 1) * SS - 1, (s - 1) * SS - 1), fill="#d93025")
    big.resize((s, s), Image.LANCZOS).save(path)

# --- Voice meter: bouncing bars while the host talks to Handy ----------------
METER_W, METER_H = 528, 128

def meter_assets(out):
    big = Image.new("RGBA", (METER_W * SS, METER_H * SS), (0, 0, 0, 0))
    ImageDraw.Draw(big).rounded_rectangle((0, 0, METER_W * SS - 1, METER_H * SS - 1), METER_H * SS // 2,
                                          fill=(0xF2, 0xEB, 0xD8, 255))   # cream "paper" #F2EBD8, solid; bars are rust
    big.resize((METER_W, METER_H), Image.LANCZOS).save(f"{out}/meter-bg.png")


# --- Corner camera box shapes: Shift+scroll over the box cycles circle -> tall -> wide -> square ----
# Masks and outlines start at 216 px wide; OBS scales them as the host resizes the box. Corner radius = RADIUS/BOX_W of the width.
BOX_W = 216
SHAPES = {                  # name: (width, height cut from the 1920x1080 camera picture, circle?)
    "tall": (810, 1080, False),
    "wide": (1920, 1080, False),
    "circle": (1080, 1080, True),
    "square": (1080, 1080, False),
}

def box_size(name):
    cw, ch, _ = SHAPES[name]
    return BOX_W, round(ch * BOX_W / cw)

def shape_assets(out, names=None):
    """Per shape: a full-canvas mask (the shape at the top-left, where the cropped camera sits in
    its helper scene) and the 1px #ccc outline at the on-screen size."""
    for name, (cw, ch, circle) in SHAPES.items():
        if names and name not in names:
            continue
        scale = BOX_W / cw
        big = Image.new("RGBA", (CANVAS[0] * SS, CANVAS[1] * SS), (0, 0, 0, 0))
        d, box = ImageDraw.Draw(big), (0, 0, cw * SS - 1, ch * SS - 1)
        if circle:
            d.ellipse(box, fill=(255, 255, 255, 255))
        else:
            d.rounded_rectangle(box, int(RADIUS / scale) * SS, fill=(255, 255, 255, 255))
        big.resize(CANVAS, Image.LANCZOS).save(f"{out}/cam-mask-{name}.png")
        w, h = box_size(name)
        big = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
        d, box = ImageDraw.Draw(big), (0, 0, w * SS - 1, h * SS - 1)
        if circle:
            d.ellipse(box, outline=BORDER, width=SS)
        else:
            d.rounded_rectangle(box, RADIUS * SS, outline=BORDER, width=SS)
        big.resize((w, h), Image.LANCZOS).save(f"{out}/cam-border-{name}.png")

def letter(path, ch, size=26):
    """Small white letter with a dark edge, readable on any background (T / W / C shape hint)."""
    from PIL import ImageFont
    font = ImageFont.truetype(FONT, size * SS)
    w = h = size + 8
    big = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
    ImageDraw.Draw(big).text((w * SS // 2, h * SS // 2), ch, font=font, fill="white", anchor="mm",
                             stroke_width=2 * SS, stroke_fill=(0, 0, 0, 200))
    big.resize((w, h), Image.LANCZOS).save(path)

if __name__ == "__main__":
    shape_assets(out)
    for name in ("tall", "wide", "circle"):
        letter(f"{out}/letter-{name[0]}.png", name[0].upper())
    pill(f"{out}/badge-off.png", "Not recording", (95, 99, 104, 225))
    pill(f"{out}/badge-on.png", "Recording", "#d93025", h=84, size=46)   # big; fades out over 5 s
    rec_dot(f"{out}/badge-dot.png")
    pill(f"{out}/badge-note.png", "Taking a note", "#1a73e8", dot=True)   # old Handy sign (unused now)
    meter_assets(out)
