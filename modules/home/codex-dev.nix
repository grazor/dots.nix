# Container-specific Codex context and a per-process browser for UI tasks.
{
  config,
  inputs,
  lib,
  ...
}: {
  perSystem = {system, ...}: {
    checks = lib.optionalAttrs (system == "x86_64-linux") {
      dev-codex = import ../../tests/dev-codex.nix config.flake.nixosConfigurations.dev;
    };
  };

  flake-file.inputs.mcp-servers-nix = {
    url = "github:natsukium/mcp-servers-nix";
    inputs.nixpkgs.follows = "nixpkgs";
  };

  flake.modules.homeManager.codex-dev = {
    lib,
    pkgs,
    ...
  }: let
    # The pinned Nixpkgs CLI predates tui.status_line_provider. Keep the
    # upstream package layout for code mode, voice and the bundled helpers.
    version = "0.180.0";
    release = pkgs.fetchurl {
      url = "https://registry.npmjs.org/@openai/codex/-/codex-${version}-linux-x64.tgz";
      hash = "sha512-J4NDVus5omTCK+onN+a8KFUcXmP2ddc3FB/FPikrGQfIU5eJyMZ/5gu5bvp49+9pbbvx2YwO6VDMqmT+arcyQg==";
    };
    codex =
      pkgs.runCommand "codex-${version}" {
        inherit version;
        nativeBuildInputs = [pkgs.installShellFiles];
        meta = {
          mainProgram = "codex";
          platforms = ["x86_64-linux"];
        };
      } ''
        export HOME="$PWD/home" TMPDIR="$PWD/tmp"
        mkdir -p "$out" "$HOME/.codex" "$TMPDIR"
        tar -xzf ${release} -C "$out" --strip-components=3 package/vendor/x86_64-unknown-linux-musl
        for shell in bash fish zsh; do
          "$out/bin/codex" completion "$shell" > "codex.$shell"
          installShellCompletion --cmd codex --"$shell" "codex.$shell"
        done
      '';

    # Browsers launched inside this container need the inner sandbox disabled.
    chromium = pkgs.writeShellScriptBin "codex-chromium" ''
      exec ${pkgs.chromium}/bin/chromium --no-sandbox "$@"
    '';
  in {
    imports = [
      config.flake.modules.homeManager.codex-footer
      inputs.mcp-servers-nix.homeManagerModules.default
    ];

    mcp-servers.programs.playwright = {
      enable = true;
      package = pkgs.playwright-mcp;
      # Separate profiles per agent; disable Chromium's inner sandbox for LXC.
      args = ["--headless" "--isolated" "--no-sandbox"];
    };
    programs.mcp.enable = true;

    programs.codex = {
      package = codex;
      # Preserve the Nixpkgs default for local, independent CLI sessions.
      settings.features.daemon_auto_start = false;
      # Inherit the launcher's proxy at runtime, including for the nested
      # account lookup. Never put its machine-local settings in the store.
      settings.mcp_servers.dots-footer.env_vars = [
        "HTTP_PROXY"
        "HTTPS_PROXY"
        "ALL_PROXY"
        "NO_PROXY"
        "http_proxy"
        "https_proxy"
        "all_proxy"
        "no_proxy"
      ];
      enableMcpIntegration = true;
      context = ''
        This is a persistent NixOS development container, accessed over SSH.
        Projects live under ~/src, with separate tmux windows/sessions.
        Check each repo's AGENTS.md and .envrc, including parent directories.
        For direnv-managed repos run environment-dependent commands through
        direnv exec <project-root> <command> from the appropriate directory.
        Use each project's flake/toolchain when present.
        Playwright MCP provides a local browser for UI checks and screenshots.
        Dev servers bound to 127.0.0.1 can be viewed from the laptop using SSH
        local port forwarding; no firewall changes are needed for that.
      '';
    };

    home = {
      packages = with pkgs; [playwright-test playwright-mcp python3];
      sessionPath = ["$HOME/.local/bin"];
      sessionVariables = {
        CHROME_PATH = lib.getExe chromium;
        AGENT_BROWSER_EXECUTABLE_PATH = lib.getExe chromium;
      };
      file."src/.keep".text = "";
    };
  };
}
