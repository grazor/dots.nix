# Exercise the same mutable settings merges that run during activation, in a sandbox.
dev: let
  inherit (dev) pkgs;
  profile = dev.config.home-manager.users.cloud;
  activate = name:
    builtins.replaceStrings [profile.home.homeDirectory] ["$HOME"]
    profile.home.activation.${name}.data;
in
  pkgs.runCommand "dev-codex" {} ''
    export HOME="$PWD/home" TMPDIR="$PWD/tmp"
    export CODEX_HOME="$HOME/.codex"
    mkdir -p "$CODEX_HOME" "$TMPDIR"
    errorEcho() { echo "$@" >&2; }

    merge_antigravity() {
      ${activate "antigravitySettings"}
    }

    mcp="$HOME/.gemini/config/mcp_config.json"
    merge_antigravity
    ${pkgs.jq}/bin/jq -e '.mcpServers.playwright.command | length > 0' "$mcp"
    echo '{"mcpServers":{"other":{"command":"keep"},"playwright":{"url":"old"}}}' > "$mcp"
    merge_antigravity
    ${pkgs.jq}/bin/jq -e '
      .mcpServers.other.command == "keep" and
      .mcpServers.playwright.url == null and (.mcpServers.playwright.command | length > 0)
    ' "$mcp"

    printf '[tui]\nstatus_line = ["five-hour-limit"]\n' > "$CODEX_HOME/config.toml"
    ${activate "codexMutableSettings"}
    ${profile.programs.codex.package}/bin/codex app-server --strict-config --print-startup-config
    ${pkgs.python3}/bin/python3 - "$CODEX_HOME/config.toml" <<'PY'
    import json, os, subprocess, sys, tomllib

    with open(sys.argv[1], "rb") as f:
        config = tomllib.load(f)
    assert config["notice"]["hide_rate_limit_model_nudge"]
    assert config["tui"]["status_line"] == ["context-remaining", "used-tokens", "five-hour-limit", "weekly-limit"]
    provider = config["tui"]["status_line_provider"]
    server = config["mcp_servers"][provider["server"]]
    for key in ("DOTS_CODEX", "DOTS_CURL"):
        assert os.access(server["env"][key], os.X_OK), key

    # Discover the configured tool without making network or account requests.
    reply = subprocess.check_output(
        [server["command"], *server["args"]], env=server["env"],
        input=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n', timeout=10,
    )
    tools = json.loads(reply)["result"]["tools"]
    assert provider["tool"] in [tool["name"] for tool in tools]
    PY
    touch "$out"
  ''
