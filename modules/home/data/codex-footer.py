"""A Codex statusline provider using newline-delimited MCP over stdio."""

from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time


TRACKER = "https://codexresettracker.com/"
RESET_CACHE = Path.home() / ".cache" / "dots-footer" / "last-reset"
URI = "ui://dots-footer/footer"
TOOL = {
    "name": "statusline",
    "title": "Usage and resets",
    "description": "Show the usage counters and reset tracker in the Codex footer.",
    "inputSchema": {"type": "object", "properties": {}},
    "_meta": {
        "openai/ui": {"entrypoints": [{"type": "statusline", "resourceUri": URI}]}
    },
}


def duration(seconds):
    minutes = int(seconds // 60)
    if minutes < 1:
        return "<1m"
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days}d {hours}h"
    return f"{hours}h {minutes}m" if hours else f"{minutes}m"


def read_credits():
    # The footer snapshot omits banked credits. Ask the local CLI for its own
    # account summary, keeping stdin open until the asynchronous reply arrives.
    client = {"name": "dots-footer", "title": "Usage", "version": "1.0"}
    requests = [
        {"method": "initialize", "id": 1, "params": {"clientInfo": client}},
        {"method": "initialized", "params": {}},
        {"method": "account/rateLimits/read", "id": 2, "params": {}},
    ]
    with subprocess.Popen(
        [os.environ.get("DOTS_CODEX", "codex"), "app-server"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True,
    ) as proc:
        timer = threading.Timer(15, proc.kill)
        timer.start()
        try:
            for request in requests:
                print(json.dumps(request), file=proc.stdin, flush=True)
            for line in proc.stdout:
                reply = json.loads(line)
                if reply.get("id") == 2:
                    summary = reply.get("result", {}).get("rateLimitResetCredits")
                    return summary
        finally:
            proc.stdin.close()
            proc.wait()
            timer.cancel()


def read_global_reset():
    # MCP does not inherit the shell proxy. Scope it to the public tracker.
    proxy = os.environ.get("DOTS_TRACKER_PROXY")
    options = ["--proxy", proxy] if proxy else []
    # The tracker embeds its event history in escaped JSON alongside the HTML.
    page = subprocess.check_output(
        [os.environ.get("DOTS_CURL", "curl"), "-q", "-fsS", "--max-time", "8", *options, TRACKER],
        stderr=subprocess.DEVNULL, text=True,
    )
    timestamps = re.findall(
        r'"type":"automatic_reset","status":"confirmed","at":"([^"]+)"',
        page.replace('\\"', '"'),
    )
    return max((datetime.fromisoformat(t).timestamp() for t in timestamps), default=None)


def cached_reset():
    try:
        timestamp = float(RESET_CACHE.read_text())
        return timestamp if 0 < timestamp <= time.time() else None
    except (OSError, ValueError):
        return None


credits = None
last_reset = cached_reset()
next_refresh = 0


def refresh():
    global credits, last_reset
    try:
        credits = read_credits()
    except (OSError, ValueError):
        credits = None
    try:
        timestamp = read_global_reset()
        if timestamp and (last_reset or 0) < timestamp <= time.time():
            last_reset = timestamp
            RESET_CACHE.parent.mkdir(parents=True, exist_ok=True)
            temporary = RESET_CACHE.with_suffix(f".{os.getpid()}.tmp")
            temporary.write_text(str(timestamp))
            temporary.replace(RESET_CACHE)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass  # Keep the last confirmed reset during outages.


def render(state):
    """Return the UI tree for this resource read's thread."""
    global next_refresh
    context = state.get("thread", {}).get("usage", {}).get("context", {})
    limits = next(
        (item for item in state.get("account", {}).get("rate_limits", [])
         if item["limit_id"] == "codex"), {}
    )
    windows = {
        window["window_minutes"]: window
        for key in ("primary_limit", "secondary_limit")
        if (window := limits.get(key))
    }

    if windows and time.monotonic() >= next_refresh:
        next_refresh = time.monotonic() + 300
        threading.Thread(target=refresh, daemon=True).start()

    children = []

    def counter(label, color):
        children.append({"type": "text", "props": {"color": color}, "children": [label]})
        children.append(" · ")

    if account := os.environ.get("DOTS_AI_ACCOUNT"):
        counter(account, "status-usage")
    used = context.get("used_percentage", 0)
    counter(f"ctx {max(0, 100 - used)}%", "status-usage")
    if tokens := context.get("used_tokens"):
        counter(f"{tokens:,} tok", "status-usage")
    now = time.time()
    for minutes, label in ((300, "5h"), (10080, "7d")):
        window = windows.get(minutes)
        if not window:
            continue
        remaining = max(0, 100 - round(window["used_percent"]))
        text = f"{label} {remaining}%"
        reset = window.get("resets_at")
        if reset and 0 < reset - now <= minutes * 60:
            text += f" ↻ {duration(reset - now)}"
        counter(text, "status-limit")

    summary = credits or {}
    count = summary.get("availableCount")
    text = f"resets {count if count is not None else '—'}"
    if count:
        expiry = min(
            (c["expiresAt"] for c in (summary.get("credits") or [])
             if c["status"] == "available" and (c.get("expiresAt") or 0) > now),
            default=None,
        )
        if expiry:
            text += f" (exp. {duration(expiry - now)})"
    counter(text, "status-limit")

    label = "global"
    timestamp = last_reset
    if timestamp and timestamp <= now:
        days = int((now - timestamp) // 86400)
        age = f"{days}d" if days else "<1d"
        label += f" {age} ago"
    children.append({
        "type": "link",
        "props": {"href": TRACKER},
        "children": [label],
    })
    return {"type": "text", "children": children}


def respond(method, params):
    if method == "initialize":
        return {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}, "resources": {}},
            "serverInfo": {"name": "dots-footer", "version": "1.0"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [TOOL]}
    if method == "tools/call":
        if params.get("name") != TOOL["name"]:
            raise ValueError("Unknown tool name")
        return {
            "content": [{"type": "text", "text": f"The statusline resource is {URI}."}]
        }
    if method == "resources/list":
        return {
            "resources": [
                {"name": "footer", "uri": URI, "mimeType": "application/json"}
            ]
        }
    if method == "resources/templates/list":
        return {"resourceTemplates": []}
    if method == "resources/read":
        if params.get("uri") != URI:
            raise ValueError("Unknown resource URI")
        state = params.get("_meta", {}).get("com.openai/codex-statusline-state", {})
        return {
            "contents": [
                {
                    "uri": URI,
                    "mimeType": "application/json",
                    "text": json.dumps(render(state), ensure_ascii=False),
                }
            ]
        }
    raise KeyError(method)


def main():
    for line in sys.stdin.buffer:
        reply = {"jsonrpc": "2.0", "id": None}
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or not isinstance(
                request.get("method"), str
            ):
                reply["error"] = {"code": -32600, "message": "Invalid request"}
            elif "id" not in request:
                continue
            else:
                reply["id"] = request["id"]
                reply["result"] = respond(request["method"], request.get("params", {}))
        except json.JSONDecodeError:
            reply["error"] = {"code": -32700, "message": "Parse error"}
        except KeyError:
            reply["error"] = {"code": -32601, "message": "Method not found"}
        except (TypeError, ValueError, AttributeError):
            reply["error"] = {"code": -32602, "message": "Invalid parameters"}
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()
