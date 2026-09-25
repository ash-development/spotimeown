#!/bin/zsh
# Stop the background web UI started by launch.sh: whatever is listening on its port.
PORT=8765
pids=$(lsof -ti "tcp:$PORT" -sTCP:LISTEN)
if [[ -n "$pids" ]]; then
  kill $pids  # uv's wrapper process exits with the server
  msg="spotimeown stopped"
else
  msg="spotimeown wasn't running"
fi
echo "$msg"
osascript -e "display notification \"$msg\" with title \"spotimeown\"" 2>/dev/null
