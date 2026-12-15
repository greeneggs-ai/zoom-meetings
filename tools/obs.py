"""Small helper for talking to OBS's remote control (obs-websocket) on this computer."""
import os
from pathlib import Path
import obsws_python as obs

HERE = Path(__file__).resolve().parent.parent

def _env():
    env = {}
    source = HERE / ".env"
    for line in source.read_text().splitlines() if source.exists() else []:
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return {**env, **{k: v for k, v in os.environ.items() if k.startswith("OBS_WS_")}}

def client(timeout=3):
    e = _env()
    return obs.ReqClient(host=e.get("OBS_WS_HOST", "127.0.0.1"), port=int(e.get("OBS_WS_PORT", 4455)),
                         password=e.get("OBS_WS_PASSWORD", ""), timeout=timeout)
