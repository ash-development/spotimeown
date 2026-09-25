#!/bin/zsh
# Build Desktop apps: "spotimeown" starts the web UI and opens Chrome, "Stop spotimeown" shuts it down.
set -e
REPO="$(cd "$(dirname "$0")/.." && pwd)"

make_app() {  # make_app <app name> <script>
  local app="$HOME/Desktop/$1.app"
  rm -rf "$app"
  osacompile -o "$app" -e "do shell script quoted form of \"$REPO/scripts/$2\""
  echo "created $app"
}

make_app "spotimeown" launch.sh
make_app "Stop spotimeown" stop.sh
