#!/bin/bash
# Weekdays 6:10 AM PT: draw SPY/QQQ GEX levels (converted) on the MES/MNQ TradingView charts and text the owner.
# Scheduled by ~/Library/LaunchAgents/com.soundinvestmentsolutions.gexfutures.plist (owner request 2026-11-25).
cd "$(dirname "$0")"
LOG="$HOME/Library/Logs/gex-futures.log"
echo "===== $(date '+%Y-%m-%d %H:%M %Z') =====" >> "$LOG"
MSG=$(.venv/bin/python -W ignore gex_futures.py 2>> "$LOG")
[ -z "$MSG" ] && MSG="GEX levels on MES/MNQ failed; see ~/Library/Logs/gex-futures.log"
echo "$MSG" >> "$LOG"
MSG=$(echo "$MSG" | tr -d '"\\')
TO=$(head -1 text_to.txt 2>/dev/null)   # phone to text, kept out of git
[ -z "$TO" ] && { echo "no text_to.txt; not texting" >> "$LOG"; exit 0; }
osascript -e "tell application \"Messages\" to send \"$MSG\" to participant \"$TO\" of (1st account whose service type = iMessage)" >> "$LOG" 2>&1
