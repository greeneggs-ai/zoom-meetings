#!/usr/bin/env bash
# Opens Zoom meeting links (zoommtg:// zoomus://), registered as their handler in ~/.config/mimeapps.list
# via the shipped ~/.local/share/applications/Zoom.desktop (system/applications/Zoom.desktop).
# The same launcher handles the app-grid Zoom Workplace icon.
# Clicking a Zoom link -> OBS opens with its virtual camera first (Zoom only looks for cameras when it
# starts), then Zoom opens the meeting, then the rest of the setup: camera views, keys, meeting Claude,
# and the helper that records by default and ends everything ~45 s after Zoom leaves.
# Nothing here runs at login.
# First a 2-second sound check (tools/sound_check.py): restarts the sound system if it has stalled, and
# pops up a warning if the microphone is silent, before OBS and Zoom open their devices.
here="$(dirname "$(readlink -f "$0")")"
touch "$here/.link-clicked"     # first, so a meeting's end countdown already running stands down (tools/watcher.py)
timeout 60 "$here/.venv/bin/python" "$here/tools/sound_check.py"
"$here/meeting" obs
if [ -n "$1" ]; then
    zoom "$1" >/dev/null 2>&1 &
else
    pgrep -x zoom >/dev/null || (zoom >/dev/null 2>&1 &)
fi
# A link starts the meeting now. Zoom opened from its icon gets one as soon as it joins a meeting: the watcher
# stays on while Zoom is open and starts (and records) every meeting Zoom joins.
[ -n "$1" ] && MEETING_AUTO=1 "$here/meeting" start
systemctl --user start zoommeetings-watcher.service
