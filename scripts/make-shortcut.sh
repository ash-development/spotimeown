#!/bin/zsh
# Build spotimeown.app on the Desktop: double-click to start the web UI and open it in Chrome.
set -e
REPO="$(cd "$(dirname "$0")/.." && pwd)"
APP="$HOME/Desktop/spotimeown.app"

rm -rf "$APP"
osacompile -o "$APP" -e "do shell script quoted form of \"$REPO/scripts/launch.sh\""
echo "created $APP"
