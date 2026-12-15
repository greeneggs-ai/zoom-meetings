#!/usr/bin/env bash
# Tests the zoommeetings@local add-on in a hidden GNOME Shell (own settings, own copy of the add-on), driven by
# a virtual mouse and keyboard. Never touches the real desktop. Run after any change to the add-on and after any
# GNOME upgrade; a broken input grab can lock the desktop.
# Usage: tools/addon_test.sh pen|clock|copies <empty scratch folder>
here="$(dirname "$(readlink -f "$0")")"
what="$1"; out="$2"
[ -n "$what" ] && [ -n "$out" ] || { echo "Usage: tools/addon_test.sh pen|clock|copies <empty scratch folder>"; exit 2; }
if [ -e "$out" ] && { [ ! -d "$out" ] || [ -n "$(ls -A "$out")" ]; }; then    # never delete anything: an empty or new folder only
    echo "$out is not an empty folder. Give this test a new or empty scratch folder; it deletes nothing."; exit 2
fi
mkdir -p "$out/config" "$out/data/gnome-shell/extensions"; rt=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/zmt; mkdir -p "$rt"; chmod 700 "$rt"
cp -r "$here/../gnome-extension/zoommeetings@local" "$out/data/gnome-shell/extensions/zoommeetings@local"
args=()
if [ "$what" = clock ]; then           # the clock docks to the camera box, so the test needs a box setting
    "$here/../.venv/bin/python" - "$here" > "$out/box.json" <<'PY'
import sys, json; sys.path.insert(0, sys.argv[1])
import meeting as m
from make_camera_assets import BOX_W, RADIUS
box = {"shape": "circle", "h": 142, "x": 1754, "y": 855, "on": True}
print(json.dumps({"box": box, "visible": True, "shapes": m.box_aspects(), "order": m.BOX_ORDER, "radius": RADIUS / BOX_W,
                  "canvas": [m.CANVAS_W, m.CANVAS_H], "margin": m.BOX_MARGIN, "min_h": m.BOX_MIN_H}))
PY
    args=("$out/box.json")
fi
export XDG_CONFIG_HOME="$out/config" XDG_DATA_HOME="$out/data" XDG_RUNTIME_DIR="$rt"
unset WAYLAND_DISPLAY DISPLAY
dbus-run-session -- bash -c '
  out="$0"; driver="$1"; shift 2
  gsettings set org.gnome.shell enabled-extensions "[\"zoommeetings@local\"]"
  gnome-shell --headless --virtual-monitor 1920x1080 --wayland-display zmtest-0 > "$out/shell.log" 2>&1 &
  shell=$!
  for i in $(seq 1 40); do gdbus introspect --session --dest org.gnome.Shell --object-path /org/local/ZoomMeetings >/dev/null 2>&1 && break; sleep 0.5; done
  sleep 2
  /usr/bin/python3 -I "$driver" "$@"
  kill $shell; wait $shell 2>/dev/null
' "$out" "$here/${what}_test_drive.py" -- "${args[@]}"
echo "--- shell errors"
grep -i -E 'zoommeetings|TypeError|ReferenceError|exception|CRITICAL' "$out/shell.log" | grep -v -i -E 'calendar|evolution|tracker|a11y' | head -12
