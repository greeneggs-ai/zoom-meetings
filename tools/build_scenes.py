"""Adds the camera views to the OBS "Meeting" scene collection. Safe to run again.

Just Camera fills the view with the camera or its fallback. Presentation combines the screen
with a movable, resizable camera box. Helper scenes crop the camera to circle, tall, wide or
square shapes, with matching masks and outlines. Meeting recording, audio sources, badges
and the dictation meter are added too. To Zoom selects the view sent to the virtual camera.
"""
import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import obs
from config import get

ASSETS = Path(__file__).resolve().parent.parent / "assets"
DEVICE = get("camera_device")
CAM_SETTINGS = {
    "device_id": DEVICE,
    "input": 0,
    "pixelformat": 1498831189,                 # UYVY (uncompressed; light on the processor)
    "resolution": (1920 << 32) | 1080,
    "framerate": (1 << 32) | 30,               # 30 fps - plenty for a talking head, half the work of 60
    "auto_reset": False,
}
W, H = 1920, 1080
CROP_W = 810                                   # 3:4 portrait out of the 1080-high camera picture
CROP_SIDE = (W - CROP_W) // 2
BOX_SCALE = 1 / 3                              # 270x360 on screen
MARGIN = 24
BOX_W, BOX_H = round(CROP_W * BOX_SCALE), round(H * BOX_SCALE)
BOX_X, BOX_Y = W - MARGIN - BOX_W, H - MARGIN - BOX_H

c = obs.client()
c.set_profile_parameter("Output", "FilenameFormatting", "%CCYY-%MM-%DD_%hh-%mm-%ss")

def scenes():
    return [s["sceneName"] for s in c.get_scene_list().scenes]

def inputs():
    return [i["inputName"] for i in c.get_input_list().inputs]

def ensure_scene(name):
    if name not in scenes():
        c.create_scene(name)

def item_id(scene, source):
    for it in c.get_scene_item_list(scene).scene_items:
        if it["sourceName"] == source:
            return it["sceneItemId"]
    return None

def ensure_item(scene, source):
    i = item_id(scene, source)
    return i if i is not None else c.create_scene_item(scene, source, True).scene_item_id

def transform(scene, source, **t):
    base = {"positionX": 0, "positionY": 0, "scaleX": 1, "scaleY": 1, "rotation": 0,
            "cropLeft": 0, "cropRight": 0, "cropTop": 0, "cropBottom": 0,
            "boundsType": "OBS_BOUNDS_NONE", "alignment": 5}
    base.update(t)
    c.set_scene_item_transform(scene, ensure_item(scene, source), base)

# --- Just Camera ---------------------------------------------------------------
ensure_scene("Just Camera")
# Rename the input from earlier scene collections before updating its settings.
if "Facecam" in inputs() and "Camera" not in inputs():
    c.set_input_name("Facecam", "Camera")
if "Camera" not in inputs():
    c.create_input("Just Camera", "Camera", "v4l2_input", CAM_SETTINGS, True)
else:
    c.set_input_settings("Camera", CAM_SETTINGS, True)
time.sleep(1)
transform("Just Camera", "Camera")

# --- Camera (portrait) helper scene ------------------------------------------------
ensure_scene("Camera (portrait)")
transform("Camera (portrait)", "Camera", positionX=0, cropLeft=CROP_SIDE, cropRight=CROP_SIDE)
mask = {"type": "mask_alpha_filter.effect", "image_path": str(ASSETS / "cam-mask.png")}
existing = [f["filterName"] for f in c.get_source_filter_list("Camera (portrait)").filters]
if "Rounded corners" in existing:
    c.set_source_filter_settings("Camera (portrait)", "Rounded corners", mask, True)
else:
    c.create_source_filter("Camera (portrait)", "Rounded corners", "mask_filter_v2", mask)

# --- Presentation ------------------------------------------------------------------
ensure_scene("Presentation")
screen_t = {k: v for k, v in c.get_scene_item_transform("Screen", item_id("Screen", "Whole screen")).scene_item_transform.items()
            if k in ("positionX", "positionY", "scaleX", "scaleY", "rotation", "cropLeft", "cropRight", "cropTop",
                     "cropBottom", "boundsType", "boundsWidth", "boundsHeight", "boundsAlignment", "alignment")}
ensure_item("Presentation", "Whole screen")
c.set_scene_item_transform("Presentation", item_id("Presentation", "Whole screen"), screen_t)
transform("Presentation", "Camera (portrait)", positionX=BOX_X, positionY=BOX_Y,
          scaleX=BOX_SCALE, scaleY=BOX_SCALE, cropRight=W - CROP_W)
border = {"file": str(ASSETS / "cam-border.png")}
if "Camera border" not in inputs():
    c.create_input("Presentation", "Camera border", "image_source", border, True)
else:
    c.set_input_settings("Camera border", border, True)
transform("Presentation", "Camera border", positionX=BOX_X, positionY=BOX_Y)

# draw order bottom->top: screen, camera, border
for idx, src in enumerate(["Whole screen", "Camera (portrait)", "Camera border"]):
    c.set_scene_item_index("Presentation", item_id("Presentation", src), idx)

print("scenes:", scenes())

# --- Recording audio -----------------------------------------------------------------
# Two separate tracks so the transcript always knows who spoke: track 1 = the host's mic,
# track 2 = everything the computer plays (the other people in the meeting).
# Both start on Ubuntu's chosen input/output ("default"); during a meeting tools/record_check.py moves
# "Meeting sound" onto whichever speaker Zoom is really playing into.
# Audio sources only run while a scene containing them is live, so they go in every scene
# that can be on air.
ALL_TRACKS_OFF = {str(n): False for n in range(1, 7)}
for name, kind, track in [("Host mic", "pulse_input_capture", "1"), ("Meeting sound", "pulse_output_capture", "2")]:
    if name not in inputs():
        c.create_input("Just Camera", name, kind, {"device_id": "default"}, True)
    else:
        c.set_input_settings(name, {"device_id": "default"}, True)
    c.set_input_audio_tracks(name, {**ALL_TRACKS_OFF, track: True})
    for scene in ["Just Camera", "Presentation", "Privacy", "Screen"]:
        ensure_item(scene, name)
print("audio tracks: Host mic -> 1, Meeting sound -> 2")

# --- Recording badge ---------------------------------------------------------------------
# "Rec badge" helper scene holds the three states; meeting.py shows/hides them.
ensure_scene("Rec badge")
for name, file, x, y in [("Badge off", "badge-off.png", 24, 24), ("Badge on", "badge-on.png", 36, 14),
                         ("Badge dot", "badge-dot.png", 12, 12)]:
    settings = {"file": str(ASSETS / file)}
    if name not in inputs():
        c.create_input("Rec badge", name, "image_source", settings, True)
    else:
        c.set_input_settings(name, settings, True)
    transform("Rec badge", name, positionX=x, positionY=y)
# "Recording" fades out through this filter's opacity (meeting.py record_on)
if "Fade" not in [f["filterName"] for f in c.get_source_filter_list("Badge on").filters]:
    c.create_source_filter("Badge on", "Fade", "color_filter_v2", {"opacity": 1.0})

# "Taking a note": top centre, shown by watcher.py while the host dictates to Handy in a meeting
from PIL import Image
note_w = Image.open(ASSETS / "badge-note.png").width
settings = {"file": str(ASSETS / "badge-note.png")}
if "Badge note" not in inputs():
    c.create_input("Rec badge", "Badge note", "image_source", settings, True)
else:
    c.set_input_settings("Badge note", settings, True)
transform("Rec badge", "Badge note", positionX=(1920 - note_w) // 2, positionY=24)
for name in ["Badge off", "Badge on", "Badge dot", "Badge note"]:   # only the dot is ever used now
    c.set_scene_item_enabled("Rec badge", item_id("Rec badge", name), False)
for scene in ["Just Camera", "Presentation", "Screen", "Privacy"]:
    i = ensure_item(scene, "Rec badge")
    c.set_scene_item_index(scene, i, len(c.get_scene_item_list(scene).scene_items) - 1)   # always on top
print("recording badge added")

# --- Voice meter ---------------------------------------------------------------------------
# Bottom-centre cream pill (colour #F2EBD8) with 49 fine rust bars (colour #A63E1A) that bounce with
# the host's voice while Handy listens in a meeting. The bars are drawn by the "Waveform" OBS add-on
# (github.com/phandasm/waveform; use the 1.9 builds for OBS 32),
# straight from the "Host mic" audio, so there is no delay.
#   "Meter wave"    - stereo mode mirrors the bars, so they grow up AND down from the middle
#   "Meter wave up" - mono mode: a traditional equaliser, bars grow up only
# COMPARE = True shows both pills side by side; the single pill uses mono mode for upward bars.
# Lives in its own scene, nested in "Rec badge" (which every view shows); watcher.py shows/hides it.
COMPARE = False
METER_W, METER_H = 528, 128
BARS, BAR_W, BAR_GAP = 49, 3, 5                # 3 px so the rust stays solid after Zoom shrinks the picture
WAVE_W, WAVE_H = BARS * BAR_W + (BARS - 1) * BAR_GAP, 104
RUST = 0xFF1A3EA6                              # rust #A63E1A on the cream pill (OBS writes colours blue-green-red)
MY = H - METER_H - 40
ensure_scene("Voice meter")
wave = {"audio_source": "Host mic", "display_mode": "bars", "channel_mode": "mono", "channel_spacing": 0,
        "width": WAVE_W, "height": WAVE_H, "bar_width": BAR_W, "bar_gap": BAR_GAP, "rounded_caps": False,
        "min_bar_height": 3, "cutoff_low": 120, "cutoff_high": 4000, "log_scale": True,
        # fixed scale (no automatic boost) so the quiet room stays low and speech fills the bars;
        # short window + light smoothing so the bars follow the voice closely
        "normalize_volume": False, "floor": -62, "ceiling": -18, "fft_size": 2048,
        "temporal_smoothing": "exp_moving_avg", "fast_peaks": True, "gravity": 0.5,   # gravity = how gently bars fall back
        "color_base": RUST, "color_middle": RUST, "color_crest": RUST, "render_mode": "solid"}

def pill(bg_name, wave_name, wave_settings, left, show):
    """One cream pill with its bars, its left edge at x=left."""
    settings = {"file": str(ASSETS / "meter-bg.png")}
    for name, kind, st in [(bg_name, "image_source", settings), (wave_name, "phandasm_waveform_source", wave_settings)]:
        if name not in inputs():
            c.create_input("Voice meter", name, kind, st, True)
        else:
            c.set_input_settings(name, st, True)
    transform("Voice meter", bg_name, positionX=left, positionY=MY)
    transform("Voice meter", wave_name, positionX=left + (METER_W - WAVE_W) // 2, positionY=MY + (METER_H - WAVE_H) // 2)
    for name in (bg_name, wave_name):
        c.set_scene_item_enabled("Voice meter", item_id("Voice meter", name), show)

if COMPARE:
    pill("Meter bg", "Meter wave", {**wave, "channel_mode": "stereo"}, W // 2 - METER_W - 12, True)
    pill("Meter bg 2", "Meter wave up", wave, W // 2 + 12, True)
else:
    pill("Meter bg", "Meter wave", wave, (W - METER_W) // 2, True)
    if "Meter wave up" in inputs():
        pill("Meter bg 2", "Meter wave up", wave, W // 2 + 12, False)
for k in range(7):                             # the old hand-driven bars (kept, hidden)
    i = item_id("Voice meter", f"Meter bar {k + 1}")
    if i is not None:
        c.set_scene_item_enabled("Voice meter", i, False)
i = ensure_item("Rec badge", "Voice meter")
c.set_scene_item_enabled("Rec badge", i, False)
print("voice meter added" + (" (two pills to compare)" if COMPARE else ""))

# --- What gets recorded vs what attendees see ------------------------------------------------
# OBS records its Program, "Meeting recording": the whole screen (Zoom full screen, so whoever is
# talking or sharing, like Zoom's own recordings) plus both audio tracks.
# The virtual camera sends only the "To Zoom" scene to attendees: Just Camera, or Presentation
# after Home (meeting.py view swaps which one is shown). The virtual camera's "Scene" output can't
# be set over the websocket; meeting.py ensure_obs() writes it into Meeting.json before OBS starts.
ensure_scene("Meeting recording")
ensure_item("Meeting recording", "Whole screen")
c.set_scene_item_transform("Meeting recording", item_id("Meeting recording", "Whole screen"), screen_t)
for name in ("Host mic", "Meeting sound"):
    ensure_item("Meeting recording", name)
ensure_scene("To Zoom")
for name, show in (("Just Camera", True), ("Presentation", False)):
    c.set_scene_item_enabled("To Zoom", ensure_item("To Zoom", name), show)
c.set_current_program_scene("Meeting recording")
print("recording: Meeting recording (whole screen); attendees: To Zoom (Just Camera / Presentation)")

# --- Corner camera box shapes (circle / tall / wide / square) ------------------------------------
# Each shape is its own helper scene: the camera cut to that shape's proportions at the top-left,
# with that shape's mask. Presentation holds them all; meeting.py shows one, where the host dragged it.
# The 1px #ccc outline attendees see is drawn on the host's real screen by the
# zoommeetings@local GNOME extension (so it's crisp at any size); the "Camera border (...)" items stay hidden.
# The old single "Camera (portrait)" box is kept but hidden.
from make_camera_assets import SHAPES, box_size
for old in ("Camera (portrait)", "Camera border"):
    c.set_scene_item_enabled("Presentation", item_id("Presentation", old), False)
for name, (cw, ch, _) in SHAPES.items():
    helper, outline = f"Camera ({name})", f"Camera border ({name})"
    ensure_scene(helper)
    transform(helper, "Camera", cropLeft=(W - cw) // 2, cropRight=W - cw - (W - cw) // 2)
    m = {"type": "mask_alpha_filter.effect", "image_path": str(ASSETS / f"cam-mask-{name}.png")}
    if "Shape" in [f["filterName"] for f in c.get_source_filter_list(helper).filters]:
        c.set_source_filter_settings(helper, "Shape", m, True)
    else:
        c.create_source_filter(helper, "Shape", "mask_filter_v2", m)
    bw, bh = box_size(name)
    x, y = W - MARGIN - bw, H - MARGIN - bh
    transform("Presentation", helper, positionX=x, positionY=y, scaleX=bw / cw, scaleY=bw / cw, cropRight=W - cw)
    if outline not in inputs():
        c.create_input("Presentation", outline, "image_source", {"file": str(ASSETS / f"cam-border-{name}.png")}, True)
    else:
        c.set_input_settings(outline, {"file": str(ASSETS / f"cam-border-{name}.png")}, True)
    transform("Presentation", outline, positionX=x, positionY=y)
    for src in (helper, outline):
        c.set_scene_item_enabled("Presentation", item_id("Presentation", src), name == "tall")
# draw order: camera boxes and outlines above the screen, recording badge on top
top = len(c.get_scene_item_list("Presentation").scene_items) - 1
for src in [f"Camera ({n})" for n in SHAPES] + [f"Camera border ({n})" for n in SHAPES] + ["Rec badge"]:
    c.set_scene_item_index("Presentation", item_id("Presentation", src), top)

# T / W / C shape hints are unused and kept hidden.
for name in ("tall", "wide", "circle"):
    src = f"Letter {name[0].upper()}"
    if src not in inputs():
        c.create_input("Rec badge", src, "image_source", {"file": str(ASSETS / f"letter-{name[0]}.png")}, True)
    transform("Rec badge", src, positionX=28, positionY=2)
    c.set_scene_item_enabled("Rec badge", item_id("Rec badge", src), False)
print("corner box shapes: circle / tall / wide / square (tall shown)")
