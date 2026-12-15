-- Optional WirePlumber Lua example for older setups that support alsa_monitor.rules.
-- Replace the node name using `wpctl status` / `pw-cli info` before installing.
-- Only display names change; node.name stays stable so audio links keep working.
-- Remove this file and restart WirePlumber to undo it.
table.insert(alsa_monitor.rules, {
  matches = { { { "node.name", "equals", "REPLACE_WITH_YOUR_USB_MIC_NODE" } } },
  apply_properties = { ["node.description"] = "USB microphone", ["node.nick"] = "USB microphone" },
})
