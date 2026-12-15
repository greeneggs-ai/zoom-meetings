"""Convert an animated WebP banner into a GIF that email programs can play.
Use one 256-colour palette for the whole film and store only changed parts to keep it small.
The GIF is 824 px wide, shown 600 px wide in the email so it stays sharp on dense screens.
Usage: python tools/duck_gif.py <banner.webp> <out.gif>"""
import sys
from pathlib import Path
from PIL import Image, ImageChops

WIDTH = 824          # shown about 600 wide in the email, so still sharp on a dense screen
NOISE = 12           # a pixel changes when a channel moves by more than this (the WebP's own grain is below it)


def frames(src):
    """Every frame as RGB at WIDTH, with how long it shows (ms). A frame's time is only known once it is decoded."""
    im, out = Image.open(src), []
    h = round(im.height * WIDTH / im.width)
    for i in range(im.n_frames):
        im.seek(i)
        im.load()
        out.append((im.convert("RGB").resize((WIDTH, h), Image.Resampling.LANCZOS), im.info.get("duration", 0)))
    return [(f, d) for f, d in out if d > 0]                    # a frame shown for 0 ms is never seen


def changed(a, b):
    """The box that differs between 2 frames, or None."""
    diff = ImageChops.difference(a, b).convert("L").point(lambda v: 255 if v > NOISE else 0)
    return diff.getbbox()


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__.split("Usage: ")[1])
    src, dst = Path(sys.argv[1]), Path(sys.argv[2])
    if dst.exists():
        sys.exit(f"{dst} exists already; this tool overwrites nothing. Give it a new name.")
    film = frames(src)
    w, h = film[0][0].size
    # 1 palette for the whole film: the 1st frame plus the sign end of 12 frames spread across it
    step = max(1, len(film) // 12)
    picks = [f for f, _ in film[::step]][:12]
    mosaic = Image.new("RGB", (w, h * (1 + len(picks))))
    mosaic.paste(film[0][0], (0, 0))
    for n, f in enumerate(picks):
        mosaic.paste(f, (0, h * (n + 1)))
    palette = mosaic.quantize(256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)

    def to_p(rgb):
        return rgb.quantize(palette=palette, dither=Image.Dither.FLOYDSTEINBERG)

    out, times, prev_rgb = [to_p(film[0][0])], [film[0][1]], film[0][0]
    for rgb, ms in film[1:]:
        box = changed(prev_rgb, rgb)
        if box is None:                                             # the same picture: it just stays up longer
            times[-1] += ms
            continue
        box = (max(0, box[0] - 2), max(0, box[1] - 2), min(w, box[2] + 2), min(h, box[3] + 2))
        frame = out[-1].copy()
        frame.paste(to_p(rgb.crop(box)), box[:2])                   # everything outside the box stays byte for byte
        out.append(frame)
        times.append(ms)
        prev_rgb = rgb
    out[0].save(dst, save_all=True, append_images=out[1:], duration=times, loop=0, disposal=1, optimize=False)
    print(f"{dst.name}: {w}x{h}, {len(out)} frames, {sum(times) / 1000:.1f} s a loop, {dst.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
