#!/bin/zsh
# Stop the background web UI started by launch.sh.
pkill -f "spotimeown serve --port 8765" && echo "spotimeown stopped" || echo "spotimeown wasn't running"
