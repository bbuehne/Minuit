#!/bin/sh
# Start Minuit at login on macOS (a launchd agent) or Linux (a systemd user unit).
# The Windows equivalent is scripts/install-startup.ps1. See docs/run-at-login.md.
#
#   sh scripts/install-startup.sh           install and start it
#   sh scripts/install-startup.sh --remove  stop it and remove it
#   sh scripts/install-startup.sh --print   print the file it would install, and change nothing
#
# It runs `uv run minuit` in this clone, under your own account, with the PATH you
# have now (so bd is found the same way), and starts Minuit again if it stops.
# No administrator rights are needed.
set -eu

action=install
case "${1:-}" in
  "") ;;
  --remove) action=remove ;;
  --print) action=print ;;
  *) echo "usage: sh scripts/install-startup.sh [--remove | --print]" >&2; exit 2 ;;
esac

repo=$(cd "$(dirname "$0")/.." && pwd)
uv=$(command -v uv || true)
if [ -z "$uv" ] && [ "$action" != remove ]; then
  echo "uv was not found on PATH; install it first (https://docs.astral.sh/uv/)" >&2
  exit 1
fi

# Text for an XML file: & < > must be escaped.
xml() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }

# A systemd path setting (WorkingDirectory=) is taken as written, quotes and all; only % is special.
unit_path() { printf '%s' "$1" | sed -e 's/%/%%/g'; }

# A systemd value that may be quoted (Environment=, ExecStart=): % doubled, " and \ escaped.
unit_quoted() { printf '"%s"' "$(printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' -e 's/%/%%/g')"; }

case "$(uname -s)" in
  Darwin)
    label=minuit
    file="$HOME/Library/LaunchAgents/$label.plist"
    log="$HOME/Library/Logs/minuit.log"
    plist() {
      cat <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$label</string>
  <key>ProgramArguments</key>
  <array>
    <string>$(xml "$uv")</string>
    <string>run</string>
    <string>minuit</string>
  </array>
  <key>WorkingDirectory</key><string>$(xml "$repo")</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>$(xml "$PATH")</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$(xml "$log")</string>
  <key>StandardErrorPath</key><string>$(xml "$log")</string>
</dict>
</plist>
EOF
    }
    case "$action" in
      print) plist ;;
      install)
        mkdir -p "$(dirname "$file")"
        launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
        plist > "$file"
        launchctl bootstrap "gui/$(id -u)" "$file"
        echo "Installed $file. Minuit is starting; its log is $log."
        ;;
      remove)
        launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
        rm -f "$file"
        echo "Removed $file."
        ;;
    esac
    ;;
  Linux)
    file="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/minuit.service"
    unit() {
      cat <<EOF
[Unit]
Description=Minuit, a live read-only view of beads issue trackers
After=network-online.target

[Service]
WorkingDirectory=$(unit_path "$repo")
Environment=$(unit_quoted "PATH=$PATH")
ExecStart=$(unit_quoted "$uv") run minuit
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
EOF
    }
    case "$action" in
      print) unit ;;
      install)
        mkdir -p "$(dirname "$file")"
        unit > "$file"
        systemctl --user daemon-reload
        systemctl --user enable --now minuit.service
        echo "Installed $file. Minuit is starting; see its log with: journalctl --user -u minuit"
        ;;
      remove)
        systemctl --user disable --now minuit.service 2>/dev/null || true
        rm -f "$file"
        systemctl --user daemon-reload
        echo "Removed $file."
        ;;
    esac
    ;;
  *)
    echo "This script is for macOS and Linux; on Windows use scripts/install-startup.ps1" >&2
    exit 1
    ;;
esac
