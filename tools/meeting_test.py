"""Check Handy restoration, router order and stored pid handling without desktop apps.
Usage: python tools/meeting_test.py <empty scratch folder>
"""
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import meeting as m


def main():
    out = Path(sys.argv[1]).resolve()
    if out.exists() and any(out.iterdir()):
        sys.exit("Give this test an empty scratch folder.")
    out.mkdir(parents=True, exist_ok=True)
    running, events = False, []
    settings = out / "handy.json"

    def run(args, **kwargs):
        nonlocal running
        events.append(args)
        code = 0
        if args[0] == "pgrep":
            code = 0 if running else 1
        elif args[0] == "pkill" and args[-1] == "handy":
            running = False
        return subprocess.CompletedProcess(args, code, "", "")

    def launch(args, **kwargs):
        nonlocal running
        events.append(args)
        if args[0] == "handy":
            running = True
        return SimpleNamespace(pid=99999999, poll=lambda: None)

    with patch.object(m, "HANDY_SETTINGS", settings), patch.object(m.subprocess, "run", run), \
            patch.object(m.subprocess, "Popen", launch):
        for mute in (False, True):
            for was_running in (False, True):
                settings.write_text(json.dumps({"settings": {"mute_while_recording": mute, "other": 17}, "version": 1}))
                settings.chmod(0o640)
                running = was_running
                original = m.handy_state()
                m.handy_mutes_speakers(False, original["running"])
                assert json.loads(settings.read_text()) == {"settings": {"mute_while_recording": False, "other": 17}, "version": 1}
                assert stat.S_IMODE(settings.stat().st_mode) == 0o640
                m.handy_mutes_speakers(original["mute_while_recording"], original["running"])
                assert m.handy_state() == original
        print("PASS: Handy restores both mute values and both running states")

        settings.write_text('{"settings": {"mute_while_recording": true}}')
        replace = os.replace

        def atomic_replace(src, dest):
            sync.assert_called_once()
            assert Path(src).parent == settings.parent and dest == settings
            assert stat.S_IMODE(Path(src).stat().st_mode) == 0o640
            assert json.loads(settings.read_text())["settings"]["mute_while_recording"] is True
            replace(src, dest)

        running = True
        with patch.object(m.os, "fsync", wraps=os.fsync) as sync, \
                patch.object(m.os, "replace", atomic_replace):
            m.handy_mutes_speakers(False, True)
        assert running and m.handy_state()["mute_while_recording"] is False
        print("PASS: Handy settings are synced before atomic replacement in the same folder with their original mode")

        before = settings.read_bytes()
        with patch.object(m.os, "replace", side_effect=OSError("test write failure")):
            m.handy_mutes_speakers(True, True)
        assert running and settings.read_bytes() == before
        assert set(out.iterdir()) == {settings}
        print("PASS: Handy reopens after a write failure and preserves its settings")
        for contents in ("not JSON", "{}", '{"settings": null}', '{"settings": {}}',
                         '{"settings": {"mute_while_recording": null}}',
                         '{"settings": {"mute_while_recording": 0}}',
                         '{"settings": {"mute_while_recording": 1}}',
                         '{"settings": {"mute_while_recording": "true"}}'):
            settings.write_text(contents)
            running = True
            events.clear()
            m.handy_mutes_speakers(False, True)
            assert running and settings.read_text() == contents
            assert all(a[0] == "pgrep" for a in events)
        with patch.object(m, "HANDY_SETTINGS", settings / "missing"):
            events.clear()
            m.handy_mutes_speakers(False, True)
            assert running
            assert all(a[0] == "pgrep" for a in events)
        print("PASS: missing, invalid and non-boolean Handy settings do not edit settings or restart Handy")
        running = False
        m.handy_mutes_speakers(None, True)
        assert running
        print("PASS: Handy reopens when requested even if the saved mute setting is unknown")

        # Exercise the real controller start/end paths with desktop operations replaced.
        settings.write_text('{"settings": {"mute_while_recording": true}}')
        running = True
        with patch.multiple(m, STATE=out / "state.json", ROOT=out, MEETINGS=out / "meetings",
                            CLOSE_APPS=[]), \
                patch.multiple(m, ensure_obs=lambda: None, notify=lambda *a, **k: None,
                               keep_in_ram=lambda on: {}, keys_on=lambda: False, keys_off=lambda: None,
                               box_to_shell=lambda *a, **k: None, timer_to_shell=lambda *a, **k: None,
                               clock_to_shell=lambda *a: None, open_claude=lambda *a: None,
                               quit_obs=lambda: None, copy_downloads=lambda s: 0):
            events.clear()
            m.start("Test")
            state = m.load()
            assert state["handy"] == {"running": True, "mute_while_recording": True}
            router = next(i for i, a in enumerate(events) if a[:3] == ["systemctl", "--user", "start"])
            handy = next(i for i, a in enumerate(events) if a == ["handy"])
            assert router < handy
            m.end()
            assert not m.STATE.exists()
            assert m.handy_state() == state["handy"]
            m.start("Legacy")
            state = m.load()
            del state["handy"]
            m.save(state)
            running = False
            m.end()
            assert running and not m.STATE.exists()
        print("PASS: start saves Handy state, starts router first; end restores Handy and removes state")
        print("PASS: ending a legacy meeting without saved Handy state reopens Handy")

    folder = str(out / "meeting")
    with patch.object(m, "load", return_value={"folder": folder}), patch.object(m.subprocess, "run") as send:
        m.box_to_shell(dict(m.BOX_DEFAULT), visible=True)
    cfg = json.loads(send.call_args.args[0][-1])
    assert cfg["state_file"] == str(m.STATE) and cfg["folder"] == folder
    print("PASS: shell box configuration identifies the meeting state file and folder for unlock")

    c = SimpleNamespace(set_profile_parameter=lambda *a: None, start_record=lambda: None,
                        get_scene_item_list=lambda *a: SimpleNamespace(scene_items=[
                            {"sourceName": "Badge dot", "sceneItemId": 1}]),
                        set_scene_item_enabled=lambda *a: None)
    for presenting in (False, True):
        for plugged in (False, True):
            with patch.multiple(m, load=lambda: {"folder": str(out), "recording": False},
                                save=lambda s: None, ensure_obs=lambda: c,
                                copies_to_shell=lambda f: None, log=lambda *a: None, notify=lambda *a: None,
                                load_box=lambda: dict(m.BOX_DEFAULT), presenting=lambda c: presenting,
                                camera_plugged=lambda c: plugged), \
                    patch.object(m.subprocess, "Popen", return_value=SimpleNamespace(pid=99999999)), \
                    patch.object(m, "box_to_shell") as box:
                m.record_on()
                box.assert_called_once_with(dict(m.BOX_DEFAULT), visible=presenting and plugged)
    print("PASS: record-on resends the camera box, visible only when presenting with a camera plugged in")

    preview = out / "preview.pid"
    preview.write_text(str(os.getpid()))
    killed = []
    with patch.object(m, "PREVIEW_PID", preview), patch.object(m.os, "kill", lambda *a: killed.append(a)):
        m.preview(False)
        assert not killed
        preview.write_text(str(os.getpid()))
        with patch.object(m, "process_args", lambda pid: [b"/usr/bin/mpv"]):
            m.preview(False)
        assert not killed
        preview.write_text(str(os.getpid()))
        with patch.object(m, "process_args", lambda pid: [b"/usr/bin/other", f"--title={m.PREVIEW_TITLE}".encode()]):
            m.preview(False)
        assert not killed
        preview.write_text(str(os.getpid()))
        with patch.object(m, "process_args", lambda pid: [b"/usr/bin/mpv", f"--title={m.PREVIEW_TITLE}".encode()]):
            m.preview(False)
        assert killed == [(os.getpid(), signal.SIGTERM)]
    print("PASS: preview ignores unrelated processes and mpv windows; signals only mpv with the preview title")

    state = {"recording": True, "transcriber_pid": os.getpid()}
    c = SimpleNamespace(stop_record=lambda: None, get_record_status=lambda: SimpleNamespace(output_active=False))
    killed.clear()
    with patch.multiple(m, load=lambda: dict(state), save=lambda s: None, obs_client=lambda **k: c,
                        badge=lambda *a: None, copies_to_shell=lambda f: None, log=lambda *a: None,
                        notify=lambda *a: None), patch.object(m.os, "kill", lambda *a: killed.append(a)):
        assert m.record_off()["recording"] is False and not killed
        with patch.object(m, "process_args", lambda pid: [str(m.ROOT / "tools/live_transcribe.py").encode()]):
            m.record_off()
        assert killed == [(os.getpid(), signal.SIGTERM)]
    assert m.process_args(-1) == [] and m.process_args(None) == []
    print("PASS: record-off ignores a reused pid and signals the matching transcriber")
    result = subprocess.run([sys.executable, str(Path(m.__file__)), "unknown"], capture_output=True, text=True)
    assert result.returncode == 1 and "usage: meeting " in result.stderr and "Traceback" not in result.stderr
    assert "|brief|" in result.stderr
    print("PASS: unknown commands show usage")


if __name__ == "__main__":
    main()
