Optional audio-routing examples. They are inactive here.
50-zoommix.conf: an app-mixing bus whose monitor can be used as Zoom's microphone.
60-mic-to-zoommix.conf: feed the chosen microphone into that bus.
61-echo-cancel.conf: microphone and speaker echo filter; tools/mic_picker.py feeds its capture input.
To use: copy the chosen files into ~/.config/pipewire/pipewire.conf.d and restart PipeWire.
For the echo filter, run tools/mic_picker.py separately; no mic-picker service is shipped.
Remove the copied files and restart PipeWire to undo. Zoom also has its own echo cancellation.
