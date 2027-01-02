# dots

NixOS + nix-darwin + home-manager config, organized with the **dendritic pattern**
([flake-parts](https://flake.parts) + [import-tree](https://github.com/vic/import-tree)).

Every `*.nix` under `modules/` is a flake-parts module and is auto-imported. Reusable
behaviour is exposed as *aspects* under `flake.modules.{nixos,darwin,homeManager}.<name>`;
each host is built by **composing** aspects (no per-feature enable flags).

## Hosts

| Host | Device | Type | Role |
|------|--------|------|------|
| `dell` | Dell laptop | NixOS | homelab k3s **server** + WireGuard server (headless, user `cloud`) |
| `asus` | Asus node | NixOS | homelab k3s **agent**/worker + shared HP USB printer/scanner (headless, user `cloud`) |
| `nas` | Homebuilt NAS | NixOS | homelab k3s **agent**/storage worker with ZFS + Incus dev containers (headless, user `cloud`) |
| `rpi4b` | Raspberry Pi 4B | NixOS | native Zigbee2MQTT bridge to the k3s MQTT broker (headless, user `pi`) |
| `lxc` | Incus container | NixOS | dev container guest on `nas`: shell, tmux, nvf, dev tools (user `cloud`) |
| `surfr` | Incus container | NixOS | live surfr host on `nas` (user `cloud`) |
| `dev` | Incus container | NixOS | persistent multi-repo AI/tmux workspace (user `cloud`) |
| `desktop` | Desktop PC | NixOS | gaming workstation — GNOME + NVIDIA + Steam (user `g`) |
| `mac` | Work MacBook | nix-darwin | dev machine (user `smporyvaev`) |

After applying the desktop configuration, `c922-stream` starts at boot and
retries if the publisher exits. View the stream at `https://fg.porivaev.ru`.
FFmpeg publishes to Frigate's authenticated RTSP ingest at `192.168.2.200:30554`.
The stream includes the C922 microphone, and the service switches off its
recording indicator LEDs before capture. To pause the stream until the next boot,
run `sudo systemctl stop c922-stream`. To resume it, run
`sudo systemctl start c922-stream`.

## Candle dataset service on dev

The `dev` host runs `surfr-candles.service` at boot as `cloud`. It serves a
Unix socket at `/var/lib/surfr-candles/store/candles.sock` and advances warmed
minute and native daily series hourly using public delayed MOEX ISS data. The Surfr client
endpoint is exported as `SURFR_CANDLES_ENDPOINT` in new login shells.
Configuration is `/etc/surfr/candles.toml`; data stays outside the checkout.
The checkout on `dev` has ignored symlinks from `data/candles` and
`config/candles.toml` to these shared paths, so its default CLI paths work too.
The daemon and CLI use `source.moex.extra_ca_pem` to trust the
[Russian Trusted Root CA](https://gu-st.ru/content/lending/russian_trusted_root_ca_pem.crt)
for MOEX requests only. Nix stores the certificate from
`modules/hosts/dev/russian-trusted-root-ca.pem` with the configuration.
If the root changes, verify the replacement, update that file and rebuild
`dev`. The system trust store stays unchanged.

The deployed Surfr ISS client paces HTTP requests to one per second; concurrency
is one, automatic read-triggered fetching is disabled, and failures restart
after five minutes.

Build and install the daemon from the Surfr checkout, then apply this host:

```sh
cd ~/src/surfr
nix develop -c cargo build --release -p candles
sudo install -d -o cloud -g users -m 0750 /var/lib/surfr-candles/bin
sudo systemctl stop surfr-candles.service
sudo install -o cloud -g users -m 0755 target/release/candles /var/lib/surfr-candles/bin/candles
sudo nixos-rebuild switch --flake ~/src/configs/dots.nix#dev
sudo systemctl start surfr-candles.service
```

A one-shot boot timer starts `surfr-candles-backfill.service`, which also starts
the daemon. Subsequent NixOS switches leave the completed backfill idle and
allow an in-progress scan to finish before the daemon resumes.

`surfr-candles-backfill.service` downloads full committed research windows
through the daemon's RPC API while it continues serving. The reproducible plan
and runner come from Surfr's `config/candles-backfill.json` and
`scripts/candles_backfill.py`, installed under `/var/lib/surfr-candles/backfill/`
alongside `crates/candles-proto/proto/candles.proto` (named `candles.proto`).
Refresh these files when changing the research universe, then restart the
backfill service. It resumes from stored coverage and retries failures after
an hour. Downloads may take days at the request cap.

Check `backfill/status.json` for actual completion, empty series, and failures;
a planned ticker is not necessarily covered yet. After successful downloads,
`surfr-candles-scan.service` briefly stops the daemon, scans/repairs cash-market
corporate actions and restarts it. Final status is `complete` or `needs_review`
with details in `backfill/scan.log`. Futures use the native `1dn` settlement
lane, and polling stops once a contract's expiry has been covered. Newly
warmed series join the hourly polling roster without a restart.

For a manual CLI warm, stop the backfill worker and daemon first because the
daemon holds the exclusive writer lock, and restart them even if warming fails.

```sh
sudo systemctl stop surfr-candles-backfill
sudo systemctl stop surfr-candles
/var/lib/surfr-candles/bin/candles warm --config /etc/surfr/candles.toml \
  --tickers SBER GAZP LKOH --interval 1m --from 2026-11-02 --to 2026-11-03
sudo systemctl start surfr-candles
sudo systemctl start surfr-candles-backfill
journalctl -u surfr-candles -n 50
```

The expanded plan covers 1,583 stored series (1,249 futures/perpetual contracts,
228 native daily cash-market series, and 106 minute series). These are targets,
not a claim that backfilling has finished. Consult `status.json` and query the
daemon's coverage before a backtest or ML run.

The service is managed by the declarative `dev` host configuration. Keep the
`/var/lib/surfr-candles/nix-runtime-*` GC roots: they retain the deployed
binary's glibc and libgcc. Refresh those roots from
`ldd /var/lib/surfr-candles/bin/candles` whenever rebuilding with a new toolchain.

## Repository push destinations

On `dev`, both `~/src/configs/dots.nix` and `~/src/surfr` fetch from GitHub
through `origin`. Their default push remote is `origin`, with two push URLs:
GitHub first, then `ssh://git@git.porivaev.ru/porivaev/<repository>.git`.
A normal `git push` therefore sends commits to both destinations. A separate
`secondary` remote allows fetching and inspecting the secondary repository.
These are local Git settings; commits alone do not trigger a network push.

## Layout

```
flake.nix                 # flake-parts + import-tree entrypoint (minimal)
modules/                  # every *.nix is a flake-parts module (auto-imported)
  flake/                  # option declaration, host builders, devShells, perSystem args
  devshells/              # per-language `nix develop` shells + shared pre-commit wiring
  nixos/                  # flake.modules.nixos.<aspect>
  darwin/                 # flake.modules.darwin.<aspect>
  home/                   # flake.modules.homeManager.<aspect>
  shared/                 # aspects for both NixOS and darwin (tools/devtools/fonts)
  hosts/<name>/           # one host each: default.nix composes aspects; facter.json = hardware
bin/                      # small helper scripts on PATH (project, proxy, …)
secrets/                  # sops-encrypted secrets
.sops.yaml                # sops recipients / creation rules
```

Everything lives under `modules/` — there is no separate `hosts/` tree. Each
host is just another flake-parts module (`modules/hosts/<name>/default.nix`) that
declares its configuration via the `mkNixos` / `mkDarwin` helpers and composes
named aspects.

## Hardware (nixos-facter)

Hardware is detected by [nixos-facter](https://github.com/numtide/nixos-facter)
instead of a hand-written `hardware-configuration.nix`. The committed
`modules/hosts/<name>/facter.json` files are **empty placeholders (`{}`)** — you
must regenerate a real report on each device before switching, otherwise the
build will be missing kernel modules and won't boot:

```sh
sudo nixos-facter -o modules/hosts/<name>/facter.json
```

Filesystems, LUKS and the boot loader are *not* covered by facter and are
declared inline in each host's `default.nix`.

## Bootstrap

First-time setup has two separate phases: get enough Nix running to evaluate the
flake, then switch the host to its composed configuration.

### NixOS

1. Boot the NixOS installer or an existing NixOS system.
2. Prepare disks and mounts for the target host. The UUIDs in
   `modules/hosts/<name>/default.nix` must match the real root, boot and swap
   devices before install/switch.
3. Clone this repository on the target system:
   ```sh
   git clone <repo-url> /mnt/etc/nixos/dots
   cd /mnt/etc/nixos/dots
   ```
   On an already running system, use any local checkout path instead of
   `/mnt/etc/nixos/dots`.
4. Generate the host hardware report on that device:
   ```sh
   sudo nix run nixpkgs#nixos-facter -- -o modules/hosts/<name>/facter.json
   ```
5. For k3s nodes (`dell`, `asus`, `nas`), the secrets in `secrets/k3s.yaml` are already
   encrypted, but only the admin age key can decrypt them. Before the first real
   switch, add this host's age recipient and re-key so the host can decrypt at
   activation (see the "Secrets" section for the `ssh-to-age` + `updatekeys`
   steps). Skip this and activation will fail to decrypt.
   For `rpi4b`, do the same with `secrets/zigbee2mqtt.yaml`.
6. Install or switch:
   ```sh
   sudo nixos-install --flake .#dell      # fresh install from /mnt
   sudo nixos-rebuild switch --flake .#dell
   ```

Bootstrap order for the homelab cluster is `dell` first, then `asus` / `nas`:
`dell` is the k3s server and both agents join its configured API endpoint.
The coturn relay runs on Dell's host network, which accepts UDP ports 49160–49175
for the router's TURN media forward.
The `nas` node registers with `storage=nas` and the `storage=nas:NoSchedule`
taint, so only workloads with the matching selector and toleration are scheduled
there.

`nas` also runs Incus for throwaway dev containers (Rust apps, Telegram bots).
Instances are ZFS datasets under `rpool/incus`; the `share` profile mounts the
SMB `shared` folder at `/share` inside the container. The `lxc` configuration
is the guest: the usual shell, tmux, nvf and dev tools for user `cloud`, no
toolchains (a project's own flake, or `nix develop github:grazor/dots.nix#rust`,
provides those).

For a persistent workspace with Codex, the agent sidebar/review tools and
Playwright, use `nixosConfigurations.dev` instead. Language toolchains come
from project dev shells.

All Home Manager profiles (Mac, desktop, and `cloud` hosts including dev) import
the shared `codex` aspect in `modules/home/codex.nix`. It installs the selected,
flake-pinned skills and sets full-access defaults (`danger-full-access`,
`approval_policy = "never"`), enables `code_mode`, and configures the TUI usage
indicators. The Mac keeps its separately installed Codex binary; NixOS profiles
install the upstream Codex 0.180.0 Linux bundle through Nix for status line
provider support. All profiles provide `codex-acp` on PATH for Agent
Client Protocol clients. The adapter defaults to the Nixpkgs Codex binary,
including on the Mac. Set `CODEX_PATH` to use a different binary.

On hosts with Xray, the `codex` command, all `ai` profiles, usage checks,
and `codex-acp` use the local HTTP proxy on `127.0.0.1:9998`. This includes
login and token refresh. Loopback (including the OAuth callback), the home
LAN and `.porivaev.ru` stay direct. Proxy variables apply to these commands
and their children. Your browser keeps its own network settings.
On macOS, keep `~/.bin` before Homebrew on PATH. Calling
`/opt/homebrew/bin/codex` directly skips the wrapper. Hosts without Xray,
including dev, keep their existing network settings.

The configuration hides the low-quota model switch prompt. Codex CLI 0.180.0
still prints percentage warnings.

On macOS and NixOS, the Python status line shows context remaining, tokens
used, and the allowance left and time until reset for each five-hour or
weekly window Codex reports. For example, `5h 75% ↻ 4h 37m` means 75% remains
and the window resets in 4 hours and 37 minutes. The footer shows the banked reset count and the
earliest expiry reported by the local Codex CLI. The provider
also fetches the public [reset tracker](https://codexresettracker.com/)
to show the age of the latest confirmed global reset, excluding banked grants.
Cmd-click the `global` label in Ghostty to open the tracker. Hosts with Xray use the local
proxy for the tracker. On `dev`, both requests inherit the proxy settings
from the Codex launcher. Both sources refresh every five minutes
while limits are shown. The footer keeps the last confirmed timestamp in
`~/.cache/dots-footer/last-reset` across sessions and failed requests.

Start a new session after rebuilding to pick up the defaults; an explicit CLI
flag or session permission selection can override them.

**Multiple Codex accounts**

After switching the host configuration, register the account you already
use with `codex` and sign in to each extra account once.

```sh
ai add --primary main
ai add secondary
ai secondary login
ai add work
ai work login
```

`ai` and `ai main` launch the original Codex home. Registration records
`CODEX_HOME` if set, otherwise `~/.codex`. The wrapper leaves the `codex`
command and the parent shell alone. Run `ai work` in another terminal for
a simultaneous session. Arguments pass through, for example `ai work resume`
or `ai -- exec "summarize the diff"` for the primary account.

- `ai list` shows names and paths. `ai stats` asks each Codex app server for
  its account and available quota windows. Times in parentheses count down
  to reset. Some accounts only report a weekly window.
- `ai tui` shows the same usage. Move with arrows or j/k, press Enter to
  launch, l to log in, r to refresh, or q to quit.
- `ai remove work` unregisters the name and keeps the home. Adding the same
  name reconnects it. Run `ai work logout` before removal to sign out.

The local registry at `~/.local/share/ai/accounts.db` stores names, agent
types, home paths and the primary marker. Extra accounts keep credentials,
sessions, hooks and MCP settings under `~/.local/share/ai/codex/<name>/`.
Each gets an editable copy of `~/.config/ai/codex.toml` on creation,
including the full-access defaults and the dots footer. Rebuilds update
the template and footer executable while preserving existing profile edits.
The low-quota setting hides the model switch prompt. Usage limits still apply.

All accounts share `~/.agents/skills` and the original Codex skills directory.
The status line starts with the account name when launched through `ai`.
Without a registered primary, the default launch shows `default`.
For every account, `ai` sets `developer_instructions` at launch to keep the
Codex preview sidebar closed and share file links in chat. This overrides
the account's value for that setting and leaves manual previews available.
Project settings still apply in trusted repositories. Profiles run as the
same OS user and can read each other's files.

**Antigravity**

The same profiles install Antigravity CLI. After switching the host, run
`agy` in Zsh and sign in with Google. On hosts with Xray, the `agy` shell
alias starts a loopback proxy on a temporary port for the CLI and its
children. It forwards each connection unchanged to local Xray on port 9998
and exits with the CLI. Loopback and home LAN destinations bypass it. Scripts
that launch the binary directly need to supply their own proxy environment. The dev
container uses its existing network configuration.

Antigravity discovers the shared skills through a manifest (`/skills`) and
loads the global Codex instructions. On dev it also uses the configured
Playwright MCP server. The restored settings auto-accept edits and tool calls
and run terminal commands without sandboxing.

Skills are installed into `~/.agents/skills/dots` as **copies**, using
`programs.agent-skills.targets.agents.structure = "copy-tree"`. Keep this on
every platform: symlinked `SKILL.md` files caused discovery failures on dev.
Skill selections and command-path transformations live in the shared aspect;
rebuild the host to refresh the managed copies. Manually installed skills are
kept alongside the `dots` directory. Activation migrates the previous root-level
managed bundle into `dots`, moving only entries listed in that bundle. The
`codex-dev` aspect supplies the container's context, Playwright MCP, and Chromium
wrapper with its inner sandbox disabled.

Run `$deep-research <question>` in a project to start
[HyperResearch](https://github.com/jordan-gibbs/hyperresearch). The CLI uses
`uvx` to install Python dependencies on first use and needs network access.
The first run sets up a local research vault, adds instructions to `AGENTS.md`,
and installs a project skill, custom agents, and a Codex Stop hook. Use a
dedicated research directory to keep those files separate from a codebase.
Later sessions in that directory can use `$hyperresearch <question>` directly.

Codex includes the `rea-static-inspection` skill and `rea-inspect`
command for local iOS IPA, JavaScript, Electron, and .NET artifacts.
Run `rea-inspect ipa /absolute/path/to/App.ipa` to inventory an iOS package.
Use `rea-inspect ipa-graph /absolute/path/to/App.ipa` for the structured bundle,
extension, and framework report. Nix fetches the hash-pinned REA release and
its bundled dependencies when building the profile. On macOS, JavaScript
analysis also uses Swift from Xcode or Apple's Command Line Tools.

The selected [Anthropic skills](https://github.com/anthropics/skills) are
`skill-creator`, `frontend-design`, `theme-factory` (theme creation), and
`mcp-builder`, installed under `dots/anthropic`.

[Material 3 Expressive](https://github.com/asimawdah/material-expressive-skill)
is available as `$material-expressive-skill` for designing and reviewing
Material 3 interfaces.

[Unparalleled](https://github.com/Phantom-Con-Artist/unparalleled-skillset)
provides `$unparalleled` for design reviews and creative direction,
`$unparalleled-website` for public sites, and `$unparalleled-ui` for application
interfaces. The three skills share scripts and references under
`dots/unparalleled`.

[Antialgorithm](https://github.com/mankidev/antialgorithm) is installed under
`dots/antialgorithm` for creative choices in writing, naming and visual design.
Its script commands use pinned paths and Python with NumPy, Pillow and CairoSVG
so they also work from project directories in Codex.

[Hallmark](https://github.com/nutlope/hallmark) is available as `$hallmark` for
designing, redesigning, and auditing web pages. The shared profile includes
Node.js for its scripts. Its rendered checks also require Chrome and
`puppeteer-core`.

[Agent Browser](https://github.com/vercel-labs/agent-browser) is available as
`agent-browser` and the `$agent-browser` skill. The skill loads guidance from
the installed CLI. Linux profiles use Nix-managed Chromium. On macOS, the CLI
can use an existing Google Chrome installation or download Chrome for Testing
with `agent-browser install`.

When using Mac tmux → SSH → dev tmux, interactive `ssh` commands automatically
forward tmux keys and mouse input, hiding the outer status bar. Disconnecting
or a failed connection restores the previous local tmux settings, including
session overrides. `C-]` still switches between local and remote control during
SSH; disconnect restores the saved settings regardless of manual toggles.
`command ssh` bypasses this helper, and calls without terminal input/output
leave tmux untouched. On dev,
copy-mode `y`, mouse selection, and Neovim visual yanks send text to the Mac
clipboard through OSC 52. Both tmux servers need the updated configuration;
reload each after switching its host.
The dev status bar uses a blue background and an orange `SSH:dev` session label
to distinguish it from the Mac's status bar, including after reattaching.

To use a clipboard image in a remote Codex session, run `imgsend dev` on the Mac
or the GNOME Wayland desktop. The argument is an SSH alias. The command uploads
the image to a private `/tmp/imgsend.*` directory on that host, then replaces
the local clipboard with the remote image path. Paste the path into Codex. It
leaves the clipboard unchanged if capture or upload fails. Apply the Mac or
desktop configuration before using it. On the Mac, the Karabiner `Working`
profile binds `Ctrl+Shift+V` in Ghostty to `imgsend --paste dev`. After the upload
finishes, it inserts the remote image path into the originating Ghostty terminal
without pressing Enter, and keeps the path on the clipboard. Plain `imgsend dev`
still only copies and prints the path. The `--paste` option requires Ghostty on
macOS with AppleScript support; allow macOS Automation access to Ghostty if
prompted. The shortcut sets the Nix/Homebrew PATH explicitly because Karabiner
runs outside the interactive shell.

`rpi4b` is intentionally not a k3s node. It runs native Zigbee2MQTT against the
USB coordinator and publishes to the k3s Mosquitto LoadBalancer. Its frontend
listens on port 8080; reserve its configured address for `rpi4b` or update the
homelab EndpointSlice. The homelab k3s repo keeps only the `z2m.porivaev.ru`
Traefik route to that frontend. After
moving the dongle, keep the in-cluster Zigbee2MQTT workload disabled so only one
instance owns the coordinator.

Flux is bootstrapped from outside this repo: run `flux bootstrap` (or the
homelab repo's `scripts/setup.sh`) against the cluster by hand. The Flux deploy
key and the Sealed Secrets controller key are no longer kept here either — the
nodes only carry the k3s join token.

### macOS

1. Install Nix and clone this repository.
2. Run the darwin configuration:
   ```sh
   nix run github:nix-darwin/nix-darwin/master#darwin-rebuild -- switch --flake .#mac
   ```
3. After the first activation, use the installed `darwin-rebuild` command for
   subsequent switches. `darwin-rebuild switch` allows Homebrew to refresh its
   metadata and upgrade packages in the generated Brewfile, following
   Homebrew's normal formula and cask upgrade rules.

Karabiner-Elements is installed by the Mac configuration. Its complete profiles,
keyboard mappings and mouse settings live in
`modules/darwin/data/karabiner.json`, captured from the Mac's current configuration.
Each rebuild restores that file to `~/.config/karabiner/karabiner.json` as a
writable, user-owned file. If it replaces a different configuration, the first
replacement saves `karabiner.json.before-dots` alongside it. GUI edits work
immediately but are reset on rebuild; to keep them, copy the live file back into
the repo before rebuilding:

```sh
cp ~/.config/karabiner/karabiner.json modules/darwin/data/karabiner.json
```

In the `Working` profile, `Cmd+Ctrl+V` turns a copied
HTTP(S) URL with a path ending in `/browse/PROJ-123` into a Markdown link
labeled `PROJ-123`, then pastes it. The helper leaves
the Markdown link on the clipboard. Other clipboard contents paste normally,
including images and formatted text. Allow Accessibility access for the
Karabiner shortcut if macOS asks. Running `pbtask` on its own only formats
the clipboard.

## Shell

Zsh is the login shell on every host. Home Manager configures it directly,
without Oh My Zsh or a plugin manager, in `modules/home/zsh.nix`:

| Feature | Implementation / keys |
|---------|-----------------------|
| Inline suggestions | `zsh-autosuggestions`: dim gray text, history first, completion fallback; Right accepts at the end of the line |
| History search | `zsh-history-substring-search`: type any part of a command, then Up/Down to cycle matches |
| Component deletion | Ctrl-W deletes a component in paths, URLs, and `user@host`; keeps dots, hyphens, and underscores within names |
| Command colouring | `zsh-syntax-highlighting` |
| Abbreviations | `zsh-abbr`: Space/Enter expands shortcuts into editable command text |
| Prompt | Starship with Stylix theme: full context while editing; submitted prompts collapse to `❯` via `zsh-transient-prompt` |
| Tab completion | `fzf-tab`: searchable native completions, case-insensitive substring matching, and directory previews; `zsh-completions` adds command definitions |
| Quotes and brackets | `zsh-autopair`: auto-close, skip closing delimiters, and delete empty pairs together |
| Interactive Git | `forgit`: `ga` stages selected files, `gd` browses diffs, `glo` searches commits, `gcb` picks a branch |
| Fuzzy search | fzf: Ctrl-R for history, Ctrl-T for files, Alt-C for directories |
| Directory navigation | zoxide (`z` / `zi`), bare directory names, and the yazi `y` wrapper |

Tab can complete several abbreviated path components at once. From the repo
root, `ls mo/ho/da/tmux.zsh` followed by Tab completes to
`ls modules/home/data/tmux-ssh.zsh`. Use directory prefixes such as `da` for
`data`. When several paths match, choose one in `fzf-tab`.

Successful `z` and `zi` jumps also rename the invoking tmux window to the
destination directory's name (for example, `z dots` → `dots.nix`). Plain `cd`,
failed jumps, and jumps to the current directory leave the name alone. Renaming
is silent outside tmux; tmux errors do not affect the jump. Existing direnv
project naming still applies when an environment loads.

The old fish abbreviations (`gst`, `gaa`, `gcm`, `gco`, `gpu`, `grm`, `gpf`,
`gmt`, `t`, `k`) expand through `zsh-abbr`. For example, type `gcm` then Space
on branch `PROJ-1111` or `PROJ-1111-some-branch` to insert
`git commit -m '[PROJ-1111] '` with the cursor just before the closing quote.
The ticket must have 2–6 uppercase letters and 1–10 digits. On other branches
or with a detached HEAD, the cursor starts between empty quotes.
Ctrl-Space inserts a space without expanding. Add abbreviations declaratively
in `programs.zsh.zsh-abbr.abbreviations` in `modules/home/zsh.nix`.
Complete abbreviation names are highlighted green before expansion; incomplete
names stay red. The highlighter reads abbreviation names when the shell starts.

`gcom` switches to the primary branch recorded in the local `origin/HEAD`
reference. If it is missing, it looks for `main`, then `master`, among local
branches and `origin` remote-tracking branches. Detection uses local Git metadata
without contacting the remote. `gco-` expands to `git checkout -` to return to
the previously checked-out branch.

Autopair leaves Space to abbreviations. Tab opens the fzf completion picker;
inside the picker, Ctrl-Space selects multiple results. Forgit's commit checkout
picker is `gcoi`, keeping `gco` as the `git checkout` abbreviation. The full
forgit interface is also available as `git forgit`.

Completion matches inside each path component: `cd toggles<Tab>` offers
`service-toggles`, `my-toggles`, and `toggles-local` when those directories
exist. Matching ignores case. Type more in the fzf picker to narrow the list.
Shell functions beginning with `_` or `.` require an explicit prefix when
completing command names.
For `git checkout`, each ref spelling appears once in the picker. A local
branch such as `master` and its remote-tracking ref `origin/master` remain
separate choices.

Starship, zoxide, and direnv initialization scripts are generated by Nix at
build time and sourced on startup, keeping their hooks without regenerating
shell code in each pane. Completion initialization still checks permissions
and refreshes its cache when installed completions change.

Tmux uses `tmux-256color` so shells and applications see the full palette.
After applying this change, reload each tmux server's configuration and open a
new pane; existing panes retain their original `TERM`.

Press `C-b`, then `Shift-f` to highlight URLs in the current pane. Press a hint
letter to open that URL with the system's default browser (for example, Zen
when configured as the default). Hold Ctrl while pressing the hint letter to
copy the URL instead. Lowercase `C-b, f` still toggles pane zoom.

Atuin is no longer installed or initialized;
history uses a local file at `~/.local/share/zsh/history` (100,000 entries,
shared between sessions). A leading space keeps a command out of history.
The old fish/Atuin history files are left on disk.

Before the first rebuild away from fish, optionally copy its saved history:

```sh
./bin/import-fish-history
```

This preserves command text and order, including multiline commands, using
zsh's own history writer; imported entries receive the import time. It refuses
to overwrite an existing destination (an alternate output path can be passed
as its first argument). Commands keep their original fish syntax.

Managed zsh files live in `~/.config/zsh`, with `~/.zshenv` pointing there.
An existing `~/.zprofile` is still sourced on login. Machine-local interactive
settings go in `~/.zsh.user.rc`, using zsh syntax; port any custom settings from
`~/.fish.user.rc` there before switching. direnv, project tmux window naming,
and tmux autostart remain enabled. The transient prompt removes the path, Git,
and environment lines from submitted commands, keeping the full Starship
prompt on the active command line.

After rebuilding, reload an existing tmux server so new panes use zsh, then
open a new pane (existing fish panes keep running):

```sh
tmux source-file ~/.config/tmux/tmux.conf
```

## Rebuild

```sh
# NixOS hosts
sudo nixos-rebuild switch --flake .#dell      # or asus / nas / rpi4b / desktop

# macOS
darwin-rebuild switch --flake .#mac

# dev shells
nix develop .#rust        # or nix / python3 / node / go / lua / qmk
```

For per-directory use, `bin/project` points direnv at one of these shells:

```sh
project                   # detect language/version from $PWD, pick a shell
project init rust         # or: use / detect / list / checks / clean
```

Entering a shell installs its pre-commit hooks in the current repo — alejandra
for nix everywhere, plus `rustfmt` / `prettier` / `ruff` / `stylua` per language
and `statix` + `deadnix` in the `nix` shell (wired in
`modules/devshells/hooks.nix`). The direnv hook also names the current tmux
window after the project directory.

`project` also reads shells from other roots (`SHELLS_BASE_PATH`, e.g.
`~/Avito/shells`). Such a root can ship an executable `.project-hook` to register
its own suggestions + checks — `project` calls it with `suggest` (print
`<shell>\t<reason>\t<version>` for `$PWD`) and `checks <shell>`. The Avito hook,
for example, reads `go.mod`'s `go X.Y` and resolves it to `avito.go.X.Y` (or the
nearest available). Hook suggestions win over the built-in detection above.

## Secrets (sops-nix)

SOPS recipients are per *file*, not per key: everyone listed on a file can
decrypt every value in it. So the k3s material is split by who must read it.

`secrets/k3s.yaml` — every node is a recipient, so it holds exactly one value:

| Key | Purpose | Consumed by |
|-----|---------|-------------|
| `k3s-token` | k3s server/agent join token | `services.k3s.tokenFile` on `dell` + `asus` + `nas` (`k3s-base`) |

`secrets/server.yaml` — admin + the control-plane node only:

| Key | Purpose | Consumed by |
|-----|---------|-------------|
| `code-ssh-key` | `cloud@hl-dell-node1` git push key for the homelab repo | symlinked to `/home/cloud/.ssh/k3s-flux` on the server (`k3s-server`) |
| `k3s-sealed-secrets-private` | Sealed Secrets controller key (RSA 4096) | `/run/secrets/k3s-sealed-secrets-private` on the server (`k3s-server`) |

The matching **cert is public** and deliberately unencrypted, at
`modules/nixos/data/sealed-secrets.crt` — `k3s-server` puts it at
`/etc/sealed-secrets.crt`, and `kubeseal --cert` needs no age key to seal
against it. RSA rather than ed25519 because sealed-secrets wraps its AES
session key with RSA-OAEP and kubeseal rejects any other key type.

Installing the key into the cluster is manual, since nothing bootstraps Flux
from here any more:

```sh
kubectl -n sealed-secrets create secret tls graz-sealed-key \
  --cert=/etc/sealed-secrets.crt \
  --key=/run/secrets/k3s-sealed-secrets-private
kubectl -n sealed-secrets label secret graz-sealed-key \
  sealedsecrets.bitnami.com/sealed-secrets-key=active
kubectl -n sealed-secrets delete pod -l name=sealed-secrets-controller
```

`secrets/zigbee2mqtt.yaml` holds the native Raspberry Pi Zigbee2MQTT MQTT
password:

| Key | Purpose | Consumed by |
|-----|---------|-------------|
| `zigbee2mqtt-mqtt-password` | Mosquitto password for MQTT user `z2m` | `services.zigbee2mqtt` on `rpi4b` |

`secrets/users.yaml` holds login password hashes for declarative accounts:

| Key | Purpose | Consumed by |
|-----|---------|-------------|
| `pi-password` | yescrypt/sha-512 hash for the `pi` account | `users.users.pi.hashedPasswordFile` via `user-pi` |

These are declared with `neededForUsers = true` so sops-nix decrypts them to
`/run/secrets-for-users` *before* the user activation script runs; a plain
`sops.secrets` entry lands too late and the account would be created locked.

Recipients live in `.sops.yaml`. Currently only the **admin** age key
(`~/.config/sops/age/keys.txt` on this machine) can decrypt. Each NixOS host
decrypts at activation using an age key derived from its SSH host key, so before
the first real switch on `dell`/`asus`/`nas`/`rpi4b` you must add the host
recipients and re-key:

```sh
# On each host, derive its age recipient from the SSH host key:
nix run nixpkgs#ssh-to-age -- -i /etc/ssh/ssh_host_ed25519_key.pub
```

1. Uncomment the relevant `dell` / `asus` / `nas` / `rpi4b` anchors in
   `.sops.yaml` and paste the recipients from above.
2. Re-encrypt the data key for the new recipients:
   ```sh
   nix run nixpkgs#sops -- updatekeys secrets/k3s.yaml
   nix run nixpkgs#sops -- updatekeys secrets/zigbee2mqtt.yaml
   ```

> **macOS:** the admin key is at `~/.config/sops/age/keys.txt`, which is *not*
> the default location sops checks on macOS. Export
> `SOPS_AGE_KEY_FILE=~/.config/sops/age/keys.txt` before running `sops` to
> decrypt / `updatekeys`.

To edit a value (e.g. swap the generated `k3s-token` for an existing one):

```sh
SOPS_AGE_KEY_FILE=~/.config/sops/age/keys.txt nix run nixpkgs#sops -- secrets/k3s.yaml
```

### Private SSH aliases

The `ssh-client` aspect is enabled on `mac`, `desktop`, `dell`, `nas`, `asus`,
and `dev`. Its encrypted
`secrets/ssh-config.bin` contains the complete host mappings so their addresses
stay out of Git and the Nix store. The admin age key and those five NixOS
hosts' SSH host keys are recipients.

| Alias | User | Connection |
|-------|------|------------|
| `vru` | `root` | RU gateway |
| `vde` | `root` | German exit, with `ProxyJump vru` |
| `dell`, `asus`, `nas` | `cloud` | Direct LAN connection |
| `desktop` | `g` | Direct LAN connection |
| `dev`, `surfr` | `cloud` | Direct LAN connection |

Rebuilding any enabled host decrypts the file for its primary user and adds an
`Include` for the runtime secret to `~/.ssh/config`. Existing entries are kept;
the first edit saves `~/.ssh/config.before-dots-ssh`, and the config is kept at
mode `0600`. An existing symlink is left untouched and must get the Include
in its source configuration. These mappings contain no passwords or private
keys; SSH uses each host's existing keys and agent.

To edit the private mappings with the admin key:

```sh
SOPS_AGE_KEY_FILE=~/.config/sops/age/keys.txt nix run nixpkgs#sops -- \
  --input-type binary --output-type binary secrets/ssh-config.bin
```

On the Mac, add or verify all listed aliases in that file, then rekey it for
the newly configured NixOS hosts:

```sshconfig
Host dev
  HostName 192.168.2.64
  User cloud

Host surfr
  HostName 192.168.2.32
  User cloud
```

```sh
SOPS_AGE_KEY_FILE=~/.config/sops/age/keys.txt nix run nixpkgs#sops -- \
  updatekeys secrets/ssh-config.bin
```

Commit the rekeyed file before rebuilding `dell`, `asus`, `nas`, or `dev`.

### Adding new in-cluster secrets

The homelab cluster uses **Sealed Secrets**, not Flux SOPS. To add a Kubernetes
secret to the manifests repo, seal it against the controller cert and commit the
`SealedSecret` (see the homelab repo's `scripts/secret.sh`):

```sh
kubectl -n <ns> create secret generic <name> --dry-run=client \
  --from-file=<field>=/dev/stdin -o yaml | kubeseal --cert sealed.crt -o yaml
```
