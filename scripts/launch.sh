#!/bin/zsh
# Start the spotimeown web UI in the background (if it isn't already running) and open it in Chrome.
# Used by the Desktop shortcut; safe to double-click repeatedly.

cd "$(dirname "$0")/.." || exit 1
# Apps launched from Finder get a bare PATH; uv, ffmpeg, fpcalc and deno (YouTube challenges) live in these.
export PATH="$HOME/.local/bin:$HOME/.deno/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

PORT=8765
URL="http://127.0.0.1:$PORT"

mkdir -p data
stamp=data/.ytdlp-updated

# YouTube changes often and old yt-dlp versions break ("The page needs to be reloaded",
# "Requested format is not available"). Pull the newest yt-dlp + challenge solver.
# Offline or failing is fine: the installed version is used.
update_ytdlp() {
  uv sync -q >> data/serve.log 2>&1
  uv pip install -q -U "yt-dlp[default]" yt-dlp-ejs >> data/serve.log 2>&1 && touch "$stamp"
}

if curl -s -o /dev/null "$URL"; then
  # Already running: just open it. If it has been up over a day, update and restart it first
  # (a running server can't pick up a new yt-dlp; interrupted songs resume after the restart).
  if [[ ! -f $stamp || -n $(find "$stamp" -mtime +0) ]]; then
    update_ytdlp
    lsof -ti tcp:$PORT -sTCP:LISTEN | xargs kill 2>/dev/null
    for _ in {1..20}; do curl -s -o /dev/null "$URL" || break; sleep 0.5; done
  fi
fi

if ! curl -s -o /dev/null "$URL"; then
  update_ytdlp  # every start
  # --no-sync keeps the updated yt-dlp instead of resetting it to the version in uv.lock
  nohup uv run --no-sync spotimeown serve --port "$PORT" >> data/serve.log 2>&1 &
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
