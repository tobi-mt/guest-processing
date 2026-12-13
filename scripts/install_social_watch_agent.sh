#!/bin/bash
# Install a LaunchAgent that scans the clips folder every 15 minutes.
set -euo pipefail

REPO="/Users/tobi/PycharmProjects/pythonProject/guest-processing"
PYTHON="$REPO/.venv/bin/python"
SCRIPT="$REPO/scripts/social_watch.py"
PLIST="$HOME/Library/LaunchAgents/com.mirrortalk.socialwatch.plist"
LOG_DIR="$HOME/Library/Logs"

mkdir -p "$LOG_DIR"

cat > "$PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.mirrortalk.socialwatch</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PYTHON</string>
    <string>$SCRIPT</string>
    <string>--once</string>
  </array>
  <key>WorkingDirectory</key><string>$REPO</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>StartInterval</key><integer>900</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$LOG_DIR/mirrortalk-socialwatch.log</string>
  <key>StandardErrorPath</key><string>$LOG_DIR/mirrortalk-socialwatch.err</string>
</dict>
</plist>
PLISTEOF

launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"
echo "Installed $PLIST"
echo "Logs: $LOG_DIR/mirrortalk-socialwatch.log"
