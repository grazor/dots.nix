"""A Codex statusline provider using newline-delimited MCP over stdio."""

import json
import subprocess
import sys
import threading
import time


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


def countdown(timestamp):
    minutes = int((timestamp - time.time()) // 60)
    if minutes < 1:
        return "<1m"
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days}d {hours}h"
    return f"{hours}h {minutes}m" if hours else f"{minutes}m"


def read_credits():
    # The footer snapshot omits banked credits. Ask the Mac CLI for its own
    # account summary, keeping stdin open until the asynchronous reply arrives.
    client = {"name": "dots-footer", "title": "Usage", "version": "1.0"}
    requests = [
        {"method": "initialize", "id": 1, "params": {"clientInfo": client}},
        {"method": "initialized", "params": {}},
        {"method": "account/rateLimits/read", "id": 2, "params": {}},
    ]
    with subprocess.Popen(
        ["/opt/homebrew/bin/codex", "app-server"],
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
                    return summary.get("availableCount") if summary else None
        finally:
            proc.stdin.close()
            proc.wait()
            timer.cancel()


credits = None
next_refresh = 0


def refresh_credits():
    global credits
    try:
        credits = read_credits()
    except (OSError, ValueError):
        credits = None


def render(state):
    global next_refresh
    """Return the UI tree for this resource read's thread."""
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
        threading.Thread(target=refresh_credits, daemon=True).start()

    children = []

    def counter(label, color):
        children.append({"type": "text", "props": {"color": color}, "children": [label]})
        children.append(" · ")

    used = context.get("used_percentage", 0)
    counter(f"Context {max(0, 100 - used)}% left", "status-usage")
    if tokens := context.get("used_tokens"):
        counter(f"{tokens:,} tokens", "status-usage")
    for minutes, label in [(300, "5h"), (10080, "weekly")]:
        if minutes in windows:
            window = windows[minutes]
            remaining = max(0, 100 - round(window["used_percent"]))
            text = f"{label} {remaining}% left"
            reset = window.get("resets_at")
            if label == "weekly" and reset and reset > time.time():
                text += f" ({countdown(reset)})"
            counter(text, "status-limit")

    children.append({
        "type": "link",
        "props": {"href": "https://codexresettracker.com/"},
        "children": ["resets" if credits is None else f"resets ({credits})"],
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
