"""The meeting clock: white hour ticks, a heavier end-time tick and a minute hand showing
real time, with a faint shadow. No seconds or time-left shading; the hand continues after the end.

The GNOME add-on draws the same face on the host's screen (keep the two in step); this copy renders PNGs for
OBS, which puts the clock on the host's camera picture in "Just Camera". Needs the system pycairo:
  /usr/bin/python3 -I tools/clock_face.py OUT.png SIZE NOW_EPOCH END_EPOCH
"""
import math
import sys
import time

FACE = (0, 0, 0, 0)                  # only ticks and the hand; the face stays transparent
TICK = (1, 1, 1, 0.9)                # white, slightly see-through so the clock stays quiet
HAND = (1, 1, 1, 0.9)
HALO = (0, 0, 0, 0.28)               # faint soft shadow so the white still reads over light pages and walls
HALO_W = 1.7                         # shadow width as a multiple of the line it sits behind
LEFT = None                          # only hour ticks and minute hand; no time-left shading


def angle(minute):
    """Cairo angle for a minute past the hour (0 = 12 o'clock, clockwise)."""
    return math.radians(minute * 6 - 90)


def draw(cr, size, now, end):
    """now / end: seconds since the epoch. Draws a face size x size at the origin."""
    r = size / 2
    cr.translate(r, r)
    now_m = time.localtime(now).tm_min + time.localtime(now).tm_sec / 60
    end_m = time.localtime(end).tm_min + time.localtime(end).tm_sec / 60
    left = (end - now) / 60

    if FACE[3]:
        cr.arc(0, 0, r, 0, 2 * math.pi)
        cr.set_source_rgba(*FACE)
        cr.fill()

    slice_r = r * 0.84
    if LEFT is None:
        pass
    elif left >= 60:                   # an hour or more to go: the whole face
        cr.arc(0, 0, slice_r, 0, 2 * math.pi)
        cr.set_source_rgba(*LEFT)
        cr.fill()
    elif left > 0:                   # from the hand clockwise to the end mark
        a1, a2 = angle(now_m), angle(end_m)
        if a2 <= a1:
            a2 += 2 * math.pi
        cr.move_to(0, 0)
        cr.arc(0, 0, slice_r, a1, a2)
        cr.close_path()
        cr.set_source_rgba(*LEFT)
        cr.fill()

    cr.set_line_cap(1)               # round
    strokes = []                     # (x1, y1, x2, y2, width, colour), drawn after their halos
    for q in range(12):              # five-minute ticks, the quarters longer
        a = angle(q * 5)
        inner = r * (0.72 if q % 3 == 0 else 0.80)
        strokes.append((math.cos(a) * inner, math.sin(a) * inner, math.cos(a) * r * 0.92, math.sin(a) * r * 0.92,
                        size * (0.05 if q % 3 == 0 else 0.03), TICK))
    a = angle(end_m)                 # the end mark: a heavier tick, kept short so it can't pass for a second hand
    strokes.append((math.cos(a) * r * 0.70, math.sin(a) * r * 0.70, math.cos(a) * r * 0.95, math.sin(a) * r * 0.95,
                    size * 0.075, TICK))
    a = angle(now_m)                 # the minute hand
    strokes.append((0, 0, math.cos(a) * r * 0.82, math.sin(a) * r * 0.82, size * 0.075, HAND))
    for halo in (True, False):
        for x1, y1, x2, y2, w, colour in strokes:
            cr.move_to(x1, y1)
            cr.line_to(x2, y2)
            cr.set_line_width(w * HALO_W if halo else w)
            cr.set_source_rgba(*(HALO if halo else colour))
            cr.stroke()
        cr.arc(0, 0, size * (0.07 * HALO_W if halo else 0.07) / 1.4, 0, 2 * math.pi)   # the hub
        cr.set_source_rgba(*(HALO if halo else HAND))
        cr.fill()


def render(path, size, now, end):
    import cairo
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    cr = cairo.Context(surface)
    cr.set_antialias(cairo.ANTIALIAS_BEST)
    draw(cr, size, now, end)
    surface.write_to_png(path)


if __name__ == "__main__":
    out, size, now, end = sys.argv[1], int(sys.argv[2]), float(sys.argv[3]), float(sys.argv[4])
    render(out, size, now, end)
