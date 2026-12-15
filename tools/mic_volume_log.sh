#!/usr/bin/env bash
# Log microphone volume changes and the apps listening at that moment. Output: logs/mic-volume.log
out="$(dirname "$(readlink -f "$0")")/../logs/mic-volume.log"
mkdir -p "$(dirname "$out")"
last=""
snap() {
  local now
  now=$(pactl get-source-volume @DEFAULT_SOURCE@ 2>/dev/null)
  if [ "$now" != "$last" ]; then
    apps=$(pactl -f json list source-outputs 2>/dev/null | python3 -c "import json,sys;print(','.join(sorted({o['properties'].get('application.process.binary') or o['properties'].get('application.name','?') for o in json.load(sys.stdin)})))")
    echo "$(date '+%F %T') $now  listening: $apps" >> "$out"
    last="$now"
  fi
}
snap
pactl subscribe | while read -r line; do case "$line" in *"on source "*|*"on card "*) snap ;; esac; done
