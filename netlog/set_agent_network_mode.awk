# Set `network_mode` of the [agent] table of a task.toml to the value of
# `mode`, replacing the line when the table already sets it, even indented.
# Exits 1 when the file has no [agent] table. Used by run_tb.sh.
#
#   awk -v mode=allowlist -f set_agent_network_mode.awk task.toml > new.toml
BEGIN { line = "network_mode = \"" mode "\"" }
/^[ \t]*\[/ {
  if (in_agent && !written) { print line; written = 1 }
  in_agent = ($0 ~ /^[ \t]*\[agent\][ \t]*(#.*)?$/)
  seen_agent = seen_agent || in_agent
}
in_agent && /^[ \t]*network_mode[ \t]*=/ { print line; written = 1; next }
{ print }
END {
  if (in_agent && !written) print line
  if (!seen_agent) exit 1
}
