#!/bin/zsh
# Start the spotimeown web UI in the background (if it isn't already running) and open it in Chrome.
# Used by the Desktop shortcut; safe to double-click repeatedly.

cd "$(dirname "$0")/.." || exit 1
# Apps launched from Finder get a bare PATH; uv, ffmpeg, fpcalc and deno (YouTube challenges) live in these.
export PATH="$HOME/.local/bin:$HOME/.deno/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

PORT=8765
URL="http://127.0.0.1:$PORT"

if ! curl -s -o /dev/null "$URL"; then
  mkdir -p data
  nohup uv run spotimeown serve --port "$PORT" >> data/serve.log 2>&1 &
  for _ in {1..60}; do
    curl -s -o /dev/null "$URL" && break
    sleep 0.5
  done
fi

if curl -s -o /dev/null "$URL"; then
  open -a "Google Chrome" "$URL"
else
  osascript -e 'display alert "spotimeown didn’t start" message "See data/serve.log in the spotimeown folder."'
fi
