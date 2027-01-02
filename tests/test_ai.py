"""Run the launcher against isolated homes and a local Codex protocol stub."""

import json
import os
import pty
import select
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

AI = Path(__file__).resolve().parents[1] / "bin/ai"
CODEX = """#!/usr/bin/env python3
import json, os, sys, time
home = os.environ["CODEX_HOME"]
if sys.argv[1:] != ["app-server"]:
    print(json.dumps([home, sys.argv[1:], os.getenv("OPENAI_API_KEY")]))
    sys.exit(0)
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    result = {}
    if msg["method"] == "account/read":
        result["account"] = None if home.endswith("/work") else {"email": "me@example.org"}
    if msg["method"] == "account/rateLimits/read":
        result["rateLimitsByLimitId"] = {"codex": {
            "primary": {"usedPercent": 90, "windowDurationMins": 300, "resetsAt": time.time()+7830},
            "secondary": {"usedPercent": 40, "windowDurationMins": 10080, "resetsAt": time.time()+375000},
        }}
    print(json.dumps({"id": msg["id"], "result": result}), flush=True)
"""


class LauncherTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.native = self.home / ".codex"
        self.work = self.home / ".local/share/ai/codex/work"
        self.env = {
            "HOME": str(self.home),
            "PATH": f"{self.home}:{os.environ['PATH']}",
            "OPENAI_API_KEY": "test",
            "TERM": "xterm",
        }
        stub = self.home / "codex"
        stub.write_text(CODEX)
        stub.chmod(0o700)
        template = self.home / ".config/ai/codex.toml"
        template.parent.mkdir(parents=True)
        template.write_text('approval_policy = "never"\n')
        self.native.mkdir()
        for name in ("config.toml", "auth.json", "hooks.json"):
            (self.native / name).write_text("private")
        self.ai("add", "--primary", "main")
        self.ai("add", "work")

    def ai(self, *args, ok=True):
        result = subprocess.run(
            [AI, *args],
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
            timeout=6,
        )
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result.stdout

    def test_launch(self):
        home, flags, key = json.loads(self.ai())
        self.assertEqual((home, key), (str(self.native), "test"))
        self.assertEqual(flags[0], "-c")
        setting, value = flags[1].split("=", 1)
        self.assertEqual(setting, "developer_instructions")
        self.assertIn("Never open the built-in Codex preview sidebar", json.loads(value))
        self.assertIn("open_in_codex", value)
        account = "mcp_servers.dots-footer.env.DOTS_AI_ACCOUNT"
        self.assertEqual(flags[2:], ["-c", f'{account}="main"'])
        args = ["exec", "two words", "--json"]
        self.assertEqual(self.ai("--", *args), self.ai("main", *args))
        self.assertEqual(
            json.loads(self.ai("work", *args)),
            [str(self.work), flags[:2] + ["-c", f'{account}="work"', *args], None],
        )

    def test_isolation_and_reconnect(self):
        self.assertEqual((self.work / "skills").resolve(), self.native / "skills")
        self.assertEqual(
            (self.work / "config.toml").read_text(), 'approval_policy = "never"\n'
        )
        for name in ("auth.json", "hooks.json"):
            self.assertFalse((self.work / name).exists())
        (self.work / "config.toml").write_text("edited")
        self.ai("remove", "work")
        self.ai("work", ok=False)
        self.ai("add", "work")
        self.assertEqual((self.work / "config.toml").read_text(), "edited")
        self.assertEqual((self.native / "config.toml").read_text(), "private")

    def test_reject_collisions(self):
        for name in ("../escape", "stats", "work", "main"):
            self.ai("add", name, ok=False)
        self.ai("add", "--primary", "other", ok=False)

    def test_stats(self):
        output = self.ai("stats")
        self.assertIn(
            "main · me@example.org · 10% 5h left (2h 10m) · 60% weekly left (4d 8h)",
            output,
        )
        self.assertIn("work · signed out", output)

    def test_picker(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        os.set_blocking(master, False)
        with subprocess.Popen(
            [AI, "tui"], env=self.env, stdin=slave, stdout=slave, stderr=slave
        ) as proc:
            try:
                output = b""
                deadline = time.monotonic() + 6
                while time.monotonic() < deadline:
                    if select.select([master], [], [], 0.1)[0]:
                        output += os.read(master, 8192)
                    if b"signed out" in output:
                        break
                self.assertIn(b"signed out", output)
                os.write(master, b"jl")
                while time.monotonic() < deadline:
                    if select.select([master], [], [], 0.1)[0]:
                        output += os.read(master, 8192)
                    elif proc.poll() is not None:
                        break
                self.assertIn(b'DOTS_AI_ACCOUNT', output[-1024:])
                self.assertIn(b', "login"], null]', output[-1024:])
                self.assertEqual(proc.wait(timeout=2), 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
