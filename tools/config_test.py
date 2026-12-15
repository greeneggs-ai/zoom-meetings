"""Check default and custom host labels across transcript writers and readers without audio hardware."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
CHECK = r'''
import json, sys, types
from collections import Counter
from datetime import datetime
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "tools"))
# Only the recognizer constructor runs at import time; no model or audio is needed for writing a line.
sys.modules["sherpa_onnx"] = types.SimpleNamespace(
    OfflineRecognizer=types.SimpleNamespace(from_transducer=lambda **kw: object()))
import config, live_transcribe, voices, people, summarize
expected = sys.argv[1]
assert all(m.HOST_NAME == expected for m in (config, live_transcribe, voices, people, summarize))
assert config.path("project_dir") == config.ROOT / "project data"
assert config.get("signature_html") == ""
assert voices.people_path() == config.ROOT / "people"
folder = config.ROOT / "meeting"
folder.mkdir()
now = datetime.now()
live_transcribe.heard(folder, expected, now, "A host sentence.")
live_transcribe.flush_host(folder, force=True)
row = json.loads((folder / "transcript.jsonl").read_text())
assert row["speaker"] == expected
assert f" {expected}:**" in (folder / "transcript.md").read_text()
voices.write_failure(folder, "test")
assert json.loads((folder / "transcript.named.jsonl").read_text())["who"] == expected
assert f" {expected}:**" in (folder / "transcript.named.md").read_text()
store = voices.VoiceStore(config.ROOT / "people")
store.replace_host(__import__("numpy").array([1.0, 0.0]), 3.0, "test")
assert store.names == [expected] and store.own_microphone()
assert people.filter_people({expected: {}}, [], set(), Counter()) == {}
prompt = summarize.PROMPT.format(host_name=expected, voice="", files="", folder="test", transcript="")
assert f'"{expected}" is the host' in prompt
config.SETTINGS['signature_html'] = ''
__import__('importlib').reload(summarize)
assert summarize.SIGNATURES is None
assert summarize.with_signatures('<p>Recap</p>') == ('<p>Recap</p>', None)
'''


def main():
    for host in (None, "Presenter"):
        with tempfile.TemporaryDirectory(prefix="meeting-config-") as tmp:
            checkout = Path(tmp)
            (checkout / "tools").mkdir()
            for name in ("config", "live_transcribe", "voices", "people", "summarize", "claude_output"):
                shutil.copy2(ROOT / "tools" / f"{name}.py", checkout / "tools")
            settings = json.loads((ROOT / "config.example.json").read_text())
            settings["project_dir"] = "project data"
            (checkout / "config.example.json").write_text(json.dumps(settings))
            if host:
                (checkout / "config.json").write_text(json.dumps({"host_name": host}))
            subprocess.run([sys.executable, "-B", "-c", CHECK, host or "Me"], cwd=checkout, check=True)
            print(f"PASS: {'custom' if host else 'default'} host label in live and named transcripts, voice store and prompts")


if __name__ == "__main__":
    main()
