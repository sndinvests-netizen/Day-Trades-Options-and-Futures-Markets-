#!/usr/bin/env python3
"""Ask Claude chat for the Option Tracker.

The page posts a message to /api/chat; it lands in claude_chat.json (kept out of git).
A Claude Code session on this Mac runs `python3 claude_chat.py watch` as a monitor: it
prints each new message, and the session answers with `claude_chat.py reply`.

  python3 claude_chat.py watch                      # print new messages as they arrive (one watcher at a time)
  python3 claude_chat.py reply <id> "text" [--working]   # answer a message (--working = still on it)
  python3 claude_chat.py pending                    # messages with no final answer yet
"""
import fcntl
import json
import os
import sys
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
STORE = os.path.join(HERE, "claude_chat.json")
LOCK = STORE + ".lock"
BEAT = os.path.join(HERE, "claude_chat.watch")   # pid + heartbeat time of the session that is listening
MAX_LEN = 4000
KEEP = 300


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class _Locked:
    def __enter__(self):
        self.f = open(LOCK, "a")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def _load():
    try:
        with open(STORE) as f:
            v = json.load(f)
        return v if isinstance(v, list) else []
    except (OSError, ValueError):
        return []


def _save(rows):
    tmp = STORE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(rows[-KEEP:], f, indent=1)
    os.replace(tmp, STORE)


def listening():
    """True if a Claude Code session's watcher has checked in within the last 90 seconds."""
    try:
        with open(BEAT) as f:
            pid, t = f.read().split()
        os.kill(int(pid), 0)
        return time.time() - float(t) < 90
    except (OSError, ValueError):
        return False


def messages():
    return {"messages": _load(), "listening": listening()}


def add(text):
    text = str(text or "").strip()
    if not text:
        raise ValueError("Type a message first.")
    if len(text) > MAX_LEN:
        raise ValueError(f"Keep it under {MAX_LEN:,} characters.")
    with _Locked():
        rows = _load()
        m = {"id": "c-%d" % int(time.time() * 1000), "text": text, "at": _now(), "status": "new"}
        rows.append(m)
        _save(rows)
    return m


def reply(mid, text, working=False):
    with _Locked():
        rows = _load()
        for m in rows:
            if m.get("id") == mid:
                m["reply"] = text
                m["replied_at"] = _now()
                m["status"] = "working" if working else "done"
                _save(rows)
                return m
    raise SystemExit(f"no message {mid}")


def _claim():
    """One watcher at a time: refuse if another live process holds the heartbeat."""
    try:
        with open(BEAT) as f:
            pid = int(f.read().split()[0])
        if pid != os.getpid():
            os.kill(pid, 0)
            print(f"NOT WATCHING: another session (pid {pid}) already watches the tracker chat", flush=True)
            sys.exit(0)
    except (OSError, ValueError, IndexError):
        pass


def watch():
    _claim()
    print("Watching the Option Tracker chat.", flush=True)
    while True:
        with open(BEAT, "w") as f:
            f.write(f"{os.getpid()} {time.time()}")
        with _Locked():
            rows = _load()
            new = [m for m in rows if m.get("status") == "new"]
            for m in new:
                m["status"] = "sent"
            if new:
                _save(rows)
        for m in new:
            print(f"TRACKER CHAT FROM USER ({m['id']}): {m['text']}", flush=True)
        time.sleep(3)


def main(argv):
    if not argv or argv[0] == "watch":
        return watch()
    if argv[0] == "reply" and len(argv) >= 3:
        m = reply(argv[1], argv[2], "--working" in argv[3:])
        return print(f"replied to {m['id']} ({m['status']})")
    if argv[0] == "pending":
        for m in _load():
            if m.get("status") != "done":
                print(json.dumps(m))
        return
    print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
