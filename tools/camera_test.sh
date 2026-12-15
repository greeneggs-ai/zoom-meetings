#!/usr/bin/env bash
# Tests meetings without a camera, in a hidden GNOME Shell with a copy of OBS's settings: OBS starts
# with no camera, then a pretend camera (a test pattern into /dev/video10) is plugged in, unplugged and plugged back
# in, and tools/box_sync.py must show it, hide its frozen last picture, and show it again. Never touches the real
# desktop or the real OBS settings, but borrows the virtual camera device, so never run it during a meeting.
# Run after any OBS upgrade. Usage: tools/camera_test.sh <empty scratch folder> [driver]
# driver: the test run inside the hidden GNOME, camera_test_drive.py unless named (health_test_drive.py: the meeting
# health check, tools/meeting_health.py, against OBS with a pretend camera showing the host's face).
here="$(dirname "$(readlink -f "$0")")"
out="$1"
driver="${2:-camera_test_drive.py}"
[ -f "$here/$driver" ] || { echo "no such test: $here/$driver"; exit 1; }
[ -n "$out" ] || { echo "Usage: tools/camera_test.sh <empty scratch folder>"; exit 1; }
mkdir -p "$out"; [ -z "$(ls -A "$out")" ] || { echo "$out is not empty"; exit 1; }
pgrep -x obs >/dev/null && { echo "OBS is running (a meeting?): not now"; exit 1; }
pgrep -x zoom >/dev/null && { echo "Zoom is open (a meeting soon?): not now"; exit 1; }
out="$(readlink -f "$out")"; mkdir -p "$out/config" "$out/before"
real=~/.config/obs-studio
cp -r "$real" "$out/config/"
# global.ini names the folders OBS saves its scenes and profile into ([Locations]); left alone, the copy still saves
# into the real ones.
if [ -f "$out/config/obs-studio/global.ini" ]; then
    sed -i "s|=$HOME/.config\$|=$out/config|" "$out/config/obs-studio/global.ini"
    grep -q "$HOME/.config" "$out/config/obs-studio/global.ini" && { echo "the copy still points at the real OBS settings"; exit 1; }
fi
# its own remote-control port (4466), so a meeting started meanwhile can never end up driving the test's OBS
ws="$out/config/obs-studio/plugin_config/obs-websocket/config.json"
python3 -c 'import json, sys; d = json.load(open(sys.argv[1])); d["server_port"] = 4466; json.dump(d, open(sys.argv[1], "w"))' "$ws"
saved=(user.ini basic/profiles/Meeting/basic.ini basic/scenes/Meeting.json)
for f in "${saved[@]}"; do cp "$real/$f" "$out/before/${f//\//_}"; done
rt=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/zmt; mkdir -p "$rt"; chmod 700 "$rt"
export XDG_CONFIG_HOME="$out/config" XDG_RUNTIME_DIR="$rt"
unset WAYLAND_DISPLAY DISPLAY
dbus-run-session -- bash -c '
  gnome-shell --headless --virtual-monitor 1920x1080 --wayland-display zmtest-0 > "$0/shell.log" 2>&1 &
  shell=$!; sleep 6
  cd "$1/.." && .venv/bin/python "tools/$2" "$0" 2> "$0/errors.log" || tail -5 "$0/errors.log"
  kill $shell; wait $shell 2>/dev/null
' "$out" "$here" "$driver" 2>/dev/null
for f in "${saved[@]}"; do
    cmp -s "$real/$f" "$out/before/${f//\//_}" || echo "WARNING: the real OBS $f changed during the test (before: $out/before)"
done
