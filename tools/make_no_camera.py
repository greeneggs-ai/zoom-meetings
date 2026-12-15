"""Make a plain no-camera picture from text in assets/no-camera/.
Usage: python tools/make_no_camera.py [text]
"""
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
from config import ROOT


def main():
    text = " ".join(sys.argv[1:]) or "Camera off"
    image = Image.new("RGB", (1920, 1080), "black")
    draw = ImageDraw.Draw(image)
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 72)
    except OSError:
        font = ImageFont.load_default(size=72)
    draw.text((960, 540), text, font=font, fill="white", anchor="mm")
    output = ROOT / "assets" / "no-camera" / "no-camera.png"
    output.parent.mkdir(parents=True, exist_ok=True)
    image.save(output)
    print("Wrote", output)


if __name__ == "__main__":
    main()
