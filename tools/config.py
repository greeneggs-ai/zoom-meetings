"""Local settings. Relative paths start at the checkout; config.json is optional."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SETTINGS = json.loads((ROOT / "config.example.json").read_text())
if (ROOT / "config.json").exists():
    overrides = json.loads((ROOT / "config.json").read_text())
    if not isinstance(overrides, dict):
        raise ValueError("config.json must hold a JSON object")
    SETTINGS.update(overrides)


def get(key):
    return SETTINGS[key]


def path(key):
    value = Path(get(key)).expanduser()
    return value if value.is_absolute() else ROOT / value


HOST_NAME = get("host_name")
if (not isinstance(HOST_NAME, str) or not HOST_NAME.strip() or
        HOST_NAME == "Others" or any(c in HOST_NAME for c in "\r\n:*")):
    raise ValueError("host_name must be a nonempty transcript label other than Others, without newlines, : or *")
