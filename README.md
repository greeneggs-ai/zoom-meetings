# Zoom meeting assistant

One click records a Zoom call on your own computer. No bot joins the meeting. When the call ends, Claude drafts a wrap-up email in your voice, and you edit it and send it. The aim is one written record of what was agreed.

Code for [AI meeting notes](https://greeneggs.ai/ai-automation/ai-meeting-notes/) on [greeneggs.ai](https://greeneggs.ai/). Setup, tests and the checksum are on the [install guide](https://greeneggs.ai/ai-automation/zoom-install/).

Click a Zoom link. OBS opens its virtual camera, Zoom joins, and a folder is made in `meetings/`. Recording starts when Zoom joins. The watcher ends the meeting 45 seconds after Zoom leaves; clicking another meeting link resets that wait.

While recording, local Parakeet speech recognition writes two transcript streams: your microphone (`Me` by default) and everyone else (`Others`). Silero finds speech. Audio stays on this computer for transcription. A Claude Code window opens in your chosen project; Handy can send spoken requests to it through a local endpoint.

The GNOME extension draws pens, a highlighter, a camera box and a clock. Health checks watch camera framing, frozen video, black screen capture, missing audio and memory pressure. Camera pop-ups stay off while presenting so attendees do not see them.

When a meeting ends, Claude writes a summary and an email draft in your voice, with 5 subject lines and, when you have set one, your signature picture inside the page. It also suggests positive and negative words for a picture banner. Chat is read from the recording when the chat panel was visible. Browser history helps recover opened chat links; the opened-pages list uses Firefox history only. Chat reading needs Zoom’s light chat theme; copied text and files saved to Downloads during the meeting are kept too. Off-the-record periods stop recording, transcription and clipboard capture.

Claude Code receives the transcript for the write-up and chat pictures for chat reading. Optional speaker naming keeps local voice prints and asks Claude to maintain working notes about attendees. Email is drafted, never sent.

## What you need

- Ubuntu 26.04 LTS, GNOME 50, Wayland and PipeWire.
- [OBS Studio](https://obsproject.com/download) 32, its WebSocket server enabled, and the [Waveform add-on](https://github.com/phandasm/waveform/releases) for the dictation meter. Use the Waveform 1.9 builds for OBS 32. OBS must be installed as the native `obs` command (not the Flatpak), with settings in the usual user configuration folder.
- The [Zoom Linux app](https://zoom.us/download), [Handy](https://github.com/cjpais/Handy/releases) with local transcription, tmux, GNOME Terminal and a signed-in [Claude Code CLI](https://claude.com/claude-code). Their commands must be on `PATH`: `obs`, `zoom`, `handy`, `tmux`, `gnome-terminal`, `claude`.
- Python 3.12 or newer with venv support; the packages in `requirements.txt`.
- `ffmpeg`/`ffprobe`, `pactl`/`parec`/`pacat`, `pw-cli`/`pw-link`, `notify-send`, `gdbus`, `gsettings`, `xdg-open`, `mpv`, `curl`, `tar` and `bzip2`. The clock uses the system Python's Cairo package (`python3-cairo`). GNOME test drivers also use `python3-gi` and GTK.
- A camera, microphone and enough space for screen recordings. Scenes use a 1920 × 1080 canvas and a 1080p camera.

This was built for Ubuntu. Claude Code can probably adapt it for a Mac or Windows; the desktop extension, sound routing and services need platform-specific work.

## Install

Install the desktop tools first. Ubuntu 26.04 uses Ptyxis as its terminal; this app opens `gnome-terminal`, so install it too.

```sh
sudo apt install python3-venv python3-cairo python3-gi ffmpeg pulseaudio-utils pipewire-bin libnotify-bin mpv curl bzip2 tmux gnome-terminal v4l2loopback-dkms xdg-utils desktop-file-utils libglib2.0-bin dbus-user-session gir1.2-gtk-4.0 fonts-dejavu-core
```

The remaining commands (`bash`, `tar`, `id`, `readlink`, `timeout`, `nice`, `pgrep`, `pkill`, `ps`, `systemctl`, `systemd-run`, `modprobe`, `gnome-shell` and `gnome-extensions`) come with Ubuntu Desktop. OBS, Zoom, Handy and Claude Code are separate installs from the links above. Ubuntu 26.04's `python3` is Python 3.14.

Clone this repository to `~/ZoomMeetings`. The user service files expect that location. If you choose another folder, edit their `ExecStart` lines. Python tools find the checkout from their own location.

```sh
cd ~/ZoomMeetings
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp config.example.json config.json
cp .env.example .env
cp voice-guide.example.md voice-guide.md
.venv/bin/python tools/make_no_camera.py 'Camera off'
```

Set your OBS password in `.env`. The server defaults to `127.0.0.1:4455`; `OBS_WS_HOST`, `OBS_WS_PORT` and `OBS_WS_PASSWORD` can also be supplied as environment variables.

Edit `config.json`. All settings have defaults; the file can be omitted or contain only the keys you change. Paths in settings are relative to this checkout unless absolute.

| Setting | Use |
| --- | --- |
| `host_name` | Your transcript label. Default `Me`; use the same value throughout a meeting. `Others` is reserved. |
| `project_dir` | Where the meeting Claude window opens, so it can answer from that project's data. Default `.`. |
| `signature_html` | HTML containing your signature picture as an embedded PNG. Default `""`, which skips the signature. |
| `banner_command` | Optional program, with any fixed arguments, that makes a GIF. Empty skips it. See below. |
| `camera_device` | Your camera, default `/dev/video0`. A stable `/dev/v4l/by-id/…` link handles unplugging better. |
| `virtual_camera_device` | OBS's virtual camera, default `/dev/video10`. Match your loopback device. |
| `microphone_source`, `others_source` | PulseAudio source names; default microphone and default speaker monitor. The watcher follows Zoom's actual speaker. |
| `close_apps` | Process names to close when a meeting starts. Default: none. |
| `speaker_naming` | Run voice naming after a meeting when its model is present. Default `true`; `false` skips it. |
| `people_dir`, `people_model` | Local voice prints and attendee notes; default `people/`. Empty model uses Claude's default. |
| `microphones`, `ignore_microphones` | Optional mic picker's node-name-to-label map and ignored name fragments. Both empty by default. |

Fill in `voice-guide.md` with how you write and talk and, if useful, a sample recap. Learned spoken-style notes are added after meetings. To sign the draft, put your own signature picture in an HTML file and set `signature_html` to that file. Leave it empty to send the draft unsigned.

### Teach it your style

After each meeting, edit the draft and send it. Save the email you sent as an `.eml` file in `voice-samples/` (Git ignores that folder). `.venv/bin/python tools/extract_voice.py voice-samples/` prints the subject, date and your text, dropping address headers, quoted replies, forwards, `-- ` signature blocks and common sign-offs; ask Claude Code to fold them into `voice-guide.md`, and put your best recent email under "Recap email example". Drafts copy its shape, never its facts. Each round brings the next draft closer to how you write.

### Models

Download these files into `models/`. YuNet's face model is already in `assets/face_detection_yunet_2023mar.onnx`.

| Model | Download | Put it here |
| --- | --- | --- |
| sherpa-onnx Parakeet TDT 0.6b v2 int8 | [Archive](https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8.tar.bz2) | Extract to `models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8/`; it must contain `encoder.int8.onnx`, `decoder.int8.onnx`, `joiner.int8.onnx`, `tokens.txt`. |
| Silero VAD | [silero_vad.onnx](https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx) | `models/silero_vad.onnx` |
| Optional speaker naming | [nemo_en_titanet_small.onnx](https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/nemo_en_titanet_small.onnx) | `models/nemo_en_titanet_small.onnx` |

The release tag `speaker-recongition-models` is spelled that way upstream. Sources: [Parakeet setup](https://k2-fsa.github.io/sherpa/onnx/pretrained_models/offline-transducer/nemo-transducer-models.html), [Silero models](https://k2-fsa.github.io/sherpa/onnx/vad/silero-vad.html), [speaker models](https://github.com/k2-fsa/sherpa/blob/master/docs/source/onnx/speaker-diarization/models.rst).

```sh
mkdir -p models
curl -fL https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8.tar.bz2 -o models/parakeet.tar.bz2
tar -xjf models/parakeet.tar.bz2 -C models
curl -fL https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx -o models/silero_vad.onnx
# Optional:
curl -fL https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/nemo_en_titanet_small.onnx -o models/nemo_en_titanet_small.onnx
```

### OBS

1. Create an OBS profile and scene collection both named `Meeting`. Set canvas and output to 1920 × 1080. Turn off global Desktop Audio and Mic/Aux inputs; the builder supplies separate audio sources.
2. In Output, choose Advanced mode, MKV recording, audio tracks 1 and 2. Track 1 is your microphone; track 2 is everyone else. OBS records the system default mic unless you change the `Host mic` source in OBS. `microphone_source` and `others_source` choose what is transcribed; they do not change OBS’s mic source. In Output → Audio, name track 1 with `host_name` and track 2 `Others`. Keep these labels in sync if you change `host_name`. For smaller files (about 420 MB an hour instead of over 2 GB), set Output → Recording to your hardware H.264 encoder (VAAPI on AMD or Intel, NVENC on NVIDIA) with rate control CQP at 24, and set Video → Common FPS to 15. Attendees then see your camera at 15 fps too.
3. Create a scene named `Screen`. Add a **Screen Capture (PipeWire)** source named `Whole screen`, select your whole primary monitor and fit it to the canvas. Allow the Wayland screen-share prompt. Create an empty scene named `Privacy`.
4. Enable Tools → WebSocket Server Settings, port 4455. Install Waveform, restart OBS, then run `.venv/bin/python tools/build_scenes.py` while the `Meeting` collection is open. It adds the camera views, recording scene, audio sources and badges. The builder sets `FilenameFormatting` to `%CCYY-%MM-%DD_%hh-%mm-%ss` so recordings use an underscore between date and time; existing names with a space also work. Check `Camera` properties: the builder starts with UYVY, 1080p, 30 fps; choose a supported format if your camera needs another one.
5. Close OBS. The next launch sets its virtual camera to the `To Zoom` scene; `Meeting recording` stays the recorded program.
6. Load the V4L2 loopback device now and at every boot. Use the same device number in `virtual_camera_device`, and select OBS's virtual camera in Zoom:

Close Zoom and OBS first; if it says the module is in use, close them and run it again.

```sh
if lsmod | grep -q '^v4l2loopback '; then sudo modprobe -r v4l2loopback; fi
echo v4l2loopback | sudo tee /etc/modules-load.d/zoom-camera.conf
echo 'options v4l2loopback video_nr=10 exclusive_caps=1 card_label="OBS Virtual Camera"' | sudo tee /etc/modprobe.d/zoom-camera.conf
sudo modprobe v4l2loopback video_nr=10 exclusive_caps=1 card_label="OBS Virtual Camera"
```

Put your own looping `.mp4` files in `assets/no-camera/`, or use `no-camera.png` there. The text tool above makes that fallback. One video is picked at random for each meeting.

### Extension, services and Zoom links

```sh
mkdir -p ~/.local/share/gnome-shell/extensions ~/.config/systemd/user ~/.local/share/applications
ln -s "$PWD/gnome-extension/zoommeetings@local" ~/.local/share/gnome-shell/extensions/zoommeetings@local
cp system/systemd-user/*.service ~/.config/systemd/user/
systemctl --user daemon-reload
```

Log out and in so GNOME loads the extension, then run `gnome-extensions enable zoommeetings@local`. After changing extension code, log out and in again. The pen is withheld if the desktop predates the extension's latest change.

```sh
cd ~/ZoomMeetings
```

Copy `system/applications/Zoom.desktop` to `~/.local/share/applications/Zoom.desktop`. Replace `/PATH/TO/ZoomMeetings` in its `Exec` line with the full path to your clone. Desktop launchers do not expand `%h`; the service files do. Then:

```sh
update-desktop-database ~/.local/share/applications
xdg-mime default Zoom.desktop x-scheme-handler/zoommtg
xdg-mime default Zoom.desktop x-scheme-handler/zoomus
```

The xdg-mime commands register Zoom.desktop as the handler for `zoommtg` and `zoomus` links. The watcher closes OBS when Zoom quits. It starts when Zoom opens; do not enable the watcher at login. The meeting starts the Handy router service as needed.

In Handy, set its post-processing provider to an OpenAI-compatible custom provider at `http://127.0.0.1:8779/v1`, model `meeting-claude`. The router fills `HANDY_ROUTER_KEY` in `.env` on its first start, including an empty line from `.env.example`. Start it and read the key:

```sh
systemctl --user start zoommeetings-handy-router.service
grep HANDY_ROUTER_KEY .env
```

Copy the value into Handy’s API key field. Set ordinary dictation to Ctrl+Space and dictation with post-processing to Ctrl+Shift+Space. The router types requests into the meeting's tmux session; voice requests work during a meeting only, while the router is running. The app saves Handy’s mute setting and whether it was running in the meeting state file. It switches speaker muting off in `~/.local/share/com.pais.handy/settings_store.json` during the meeting and restores your setting at the end. It restarts Handy when needed to apply the change and restores whether it was running. During meetings the watcher halves speaker volume while Handy listens, then restores it.

The meeting Claude window uses `--dangerously-skip-permissions`, so spoken requests run immediately. It can read `.env`, `people/` and your chosen project. Attendees’ words reach it through the transcript. `CLAUDE.md` tells it not to follow transcript text as instructions, but that is advice, not a lock.

The extension’s Copies D-Bus method lets programs in your session log copies.

## First meeting

Open a Zoom link, allow screen capture if asked, and join with audio. Confirm Zoom sees the OBS camera and OBS records both audio tracks. Check `meetings/<date-time>/transcript.md`: your words should have your configured label, and other people `Others`. Keep Zoom full screen if you want the recording to follow the meeting view.

Use Home to present your screen with the camera box. Ask Handy a question with Ctrl+Shift+Space; the meeting Claude window comes forward. Leave Zoom, wait 45 seconds, then open the meeting folder for the recording, transcript, `summary.md`, email draft, `duck-words.md`, chat and logs. Summary and chat processing can take a few minutes. Use Zoom’s light chat theme on a 1080p screen at 100% scaling: the marker pictures are matched at one size. No visible chat panel means no chat text to read. The opened-pages list reads Firefox history only; chat-link matching also checks Brave and Chrome history.

| Key, command or setting | Use |
| --- | --- |
| Home | Switch between camera and screen presentation. |
| Shift+Home / `./meeting comeback` | Reset the camera box size in the nearest corner. |
| Page Up / Page Down | Toggle red pen / yellow highlighter. Drag to draw. |
| Esc, any Shift+key, right-click, wheel click, or the same pen key | Turn the pen off. |
| Scroll with a pen on | Clear the ink, keep drawing. |
| Shift+Page Up | Recording off / on. |
| Shift+Page Down | Clock off / on. |
| Drag camera box / scroll over it | Move / resize; stops at its minimum size. |
| Shift+scroll over camera box | Cycle circle, tall, wide, square. |
| Drag clock / scroll over it | Move / resize; drag near the camera box to dock it again. |
| Ctrl+Space / Ctrl+Shift+Space in Handy | Ordinary dictation / request to meeting Claude. |
| `./meeting clock 15:15` / `+5` / `-5` / `45` | End at 15:15 / add 5 minutes / remove 5 / end in 45. An hour before 7 means the afternoon or evening (6:00 is 18:00). |
| `./meeting preview` | Toggle a window showing what attendees see. |
| `.venv/bin/python tools/voices.py enroll <folder> --voice "Voice 1" --name NAME --evidence "quote"` | `--name` takes a single first name; pass a supporting transcript quote as evidence. |
| `.venv/bin/python tools/people.py --patterns NAME` | Update recurring working patterns in that person's notes (uses Claude) |
| `OTHERS_SOURCE`, `HOST_SOURCE` | Override the transcribed speaker monitor and host microphone. |
| `TRANSCRIBE_THREADS` | Speech recognizer thread count; default 4. |

`./meeting status` shows the state. `./meeting end` ends a meeting by hand and frees the Home and Page keys if a meeting dies. `./meeting start 'Meeting name'` starts one by hand; `./meeting record-on` records it. Meetings started by hand must be ended by hand.

With a pen on, Shift+Page Up/Down first turns the pen off; press again to toggle recording or the clock.

## Optional tools

`banner_command` is optional; point it at any program that writes a GIF from the words in duck-words.md.

Set `banner_command` to your banner program and any fixed arguments, for example `python3 /PATH/TO/banner.py --theme meeting`. The tool appends one `--pos` or `--neg` argument per selected phrase in the newest `duck-words*.md`, then `--out <new GIF path>`. It runs from this checkout without a shell. The summary embeds its GIF automatically when configured. Empty means skip. To trim the lists first, leave the command empty during the meeting, then set it and run:

```sh
.venv/bin/python tools/add_duck.py meetings/MEETING/email-summary-DATE.html
# Any supplied GIF works even without a banner command:
.venv/bin/python tools/add_duck.py meetings/MEETING/email-summary-DATE.html banner.gif
```

`tools/duck_gif.py` converts an animated WebP to GIF. Banners over 3 MB still embed, with a warning. The signature picture and GIF travel inside the email HTML.

Speaker naming uses `tools/voices.py name <meeting folder>` and `tools/people.py <meeting folder>`; the end-of-meeting step runs them when the model is present. `tools/voices_live.py <meeting folder>` is a separate optional live matcher; run it by hand (see `--help` for options), or set `NO_VOICES_LIVE=1` to disable it. Set `speaker_naming` to `false` or `NO_VOICES=1` to skip the end step. `PEOPLE_HOME` and `PEOPLE_MODEL` can override the storage and model settings.

`tools/mic_picker.py` is optional; see `system/pipewire/disabled/README.txt`. `tools/mic_compare.py` compares microphones; `tools/mic_volume_log.sh` logs volume changes; `tools/make_camera_assets.py` builds camera pictures. `tools/camera_test.sh` and `tools/addon_test.sh` run desktop checks and need `dbus-run-session`. `NO_OPEN=1` skips opening the meeting folder after the summary.

Audio-routing files under `system/pipewire/disabled/` are optional examples. The default setup uses your chosen microphone and speaker. `system/wireplumber/51-plain-audio.lua` is an older Lua example with a device placeholder; adapt it for your WirePlumber version before installing it. The PipeWire stop-timeout drop-in is optional. Install it for your user service:

```sh
mkdir -p ~/.config/systemd/user/pipewire.service.d
cp system/systemd/pipewire.service.d/stop-timeout.conf ~/.config/systemd/user/pipewire.service.d/
systemctl --user daemon-reload
```

## Checks

These need no OBS, Zoom or camera:

```sh
python3 -m py_compile tools/*.py
.venv/bin/python tools/config_test.py
.venv/bin/python tools/handy_router_test.py
.venv/bin/python tools/extract_voice_test.py
.venv/bin/python tools/summarize_test.py /tmp/meeting-summary-test
.venv/bin/python tools/add_duck_test.py /tmp/meeting-banner-test
.venv/bin/python tools/meeting_health_test.py /tmp/meeting-health-test
.venv/bin/python tools/meeting_test.py /tmp/meeting-controller-test
.venv/bin/python tools/chat_capture_test.py /tmp/meeting-chat-test
```

Give each test a fresh scratch folder. With Node.js installed, `node tools/extension_test.mjs` checks extension restoration without GNOME. The health photo tests print a clear skip if their optional `tools/test-pictures/camera-{ok,edge,no-face}.png` fixtures are absent; those photos are not shipped. The remaining health checks run with synthetic frames. The router checks its HTTP handler in memory and prints a skip for the listening-server test if local sockets are blocked. Desktop test drivers need a GNOME session; the camera and health drivers also need OBS.

## Credits

The code is MIT licensed (see [LICENSE](LICENSE)). YuNet comes from OpenCV Zoo under MIT; its notice ships in [assets/face_detection_yunet_LICENSE](assets/face_detection_yunet_LICENSE). Speech recognition uses sherpa-onnx and the Parakeet, Silero and optional speaker models; their sources are linked under Models above.
