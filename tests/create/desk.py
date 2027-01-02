"""One person's desk for a test: a marketplace, a product, and a folder of programs that stand in for Claude
Code and for the network. `scripts/agent create` runs as it is."""
import json
import os
import pty
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path[:0] = [str(ROOT / "scripts/lib"), str(ROOT / "tests/prepare")]
from standins import GIT_ENV, heard  # noqa: E402

ACTION = "0123456789" * 4  # a commit
CONFIG = """# What the agents' runs read.
product: example
agents: main
store: { kind: gcp, project: example-agents, provider: "projects/123/locations/global/workloadIdentityPools/agents/providers/github" }
"""
LIST = """{
  "name": "shokobo",
  "owner": { "name": "shokobo" },
  "plugins": [
    { "name": "common", "source": "./plugins/common", "description": "What every agent needs." }
  ]
}
"""
ANSWERS = {"purpose": "Sorts new issues: says what each is about.", "starts": {"asked": True}, "definition": "product", "github": {}, "google": False, "zulip": {},
           "keys": [], "model": "sonnet"}
TEXTS = {"instructions": "You sort issues.\n\nRead `.agents/helper.md` first.\n", "page": "# The desk\n\nIssues are in English.\n"}

# Checks a plugin well enough for the command, keeps what it was given, and drafts what the file `draft` says.
CLAUDE = """#!{python}
import json, os, pathlib, sys
desk = pathlib.Path({desk!r})
args = sys.argv[1:]
with open(desk / "claude.log", "a") as log:
    log.write(json.dumps({{"args": args, "env": dict(os.environ), "cwd": os.listdir(), "asked": "" if "plugin" in args else sys.stdin.read()}}) + "\\n")
if args[:2] == ["plugin", "validate"]:
    at = pathlib.Path(args[-1])
    for path, text in json.loads((desk / "meanwhile").read_text() if (desk / "meanwhile").exists() else "{{}}").items():
        path = desk / path  # somebody else writes too
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    if (desk / "invalid").exists():
        print(json.dumps({{"success": False, "manifest": {{"errors": [{{"message": "no good\\nOpen: http://elsewhere"}}]}}, "contents": []}}))
        sys.exit(1)
    name = at / ".claude-plugin/plugin.json"
    has = None
    if name.exists():
        name = json.loads(name.read_text())["name"]
        has = {{"agents": [f"{{name}}:{{p.stem}}" for p in (at / "agents").iterdir()], "mcpServers": ["zulip"] if (at / ".mcp.json").exists() else []}}
    print(json.dumps({{"success": True, "manifest": {{"errors": []}}, "contents": [], "provides": has}}))
    sys.exit()
drafts = sorted((desk / "drafts").iterdir())
if not drafts:
    sys.exit(1)
said = json.loads(drafts[0].read_text())
drafts[0].unlink()
if said == "wait":
    import time
    (desk / "waiting").touch()
    time.sleep(60)
print(json.dumps({{"type": "system", "subtype": "init", "tools": said.get("tools", []), "mcp_servers": []}}))
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "result": said["text"]}}))
"""
# No test reaches the network: only the marketplace's own git calls go on.
GIT = """#!/bin/sh
case " $* " in
  *" ls-remote "*) [ -e "{desk}/newest" ] && printf '%s\\trefs/heads/main\\n' "$(cat "{desk}/newest")" && exit; exit 128 ;;
esac
exec {git} "$@"
"""


class Desk:
    def __init__(self, real_claude=False):
        self.folder = Path(tempfile.mkdtemp(prefix="create-test-"))
        self.market, self.product, self.home, self.bin, self.drafts = (self.folder / n for n in ("market", "product", "home", "bin", "drafts"))
        for folder in (self.home, self.bin, self.drafts):
            folder.mkdir()
        if not real_claude:
            self.program("claude", CLAUDE.format(python=sys.executable, desk=str(self.folder)))
        self.program("git", GIT.format(desk=self.folder, git=shutil.which("git")))
        self.put(self.market, {".claude-plugin/marketplace.json": LIST, "plugins/common/.claude-plugin/plugin.json": '{ "name": "common", "description": "For all." }\n'})
        self.put(self.product, {".agents/config.yml": CONFIG, "README.md": "The product.\n"})
        for folder in (self.market, self.product):
            self.git(folder, "init", "--quiet", "--initial-branch=main")
            self.commit(folder)
        self.git(self.product, "remote", "add", "origin", "https://{}@github.com/example/product.git".format("someone:hidden"))
        self.env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.home), "TERM": "dumb", "GH_TOKEN": "marked-github", "ZULIP_KEY": "marked-zulip",
                    "ANTHROPIC_API_KEY": "marked-claude"}

    def close(self):
        shutil.rmtree(self.folder)

    def program(self, name, text):
        (self.bin / name).write_text(text)
        (self.bin / name).chmod(0o755)

    @staticmethod
    def put(root, files):
        for path, text in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text)

    @staticmethod
    def git(folder, *args):
        return subprocess.run(["git", "-C", str(folder), *args], env=GIT_ENV, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, folder):
        self.git(folder, "add", "--all")
        self.git(folder, "commit", "--quiet", "--allow-empty", "--message", "more")
        return self.git(folder, "rev-parse", "HEAD")

    def draft(self, text, **more):
        """What Claude says next: both texts, or anything else."""
        n = len(list(self.drafts.iterdir()))
        said = text if text == "wait" else {"text": text if isinstance(text, str) else json.dumps(text), **more}
        (self.drafts / f"{time.monotonic_ns()}-{n}").write_text(json.dumps(said))

    @property
    def claude(self):
        """Each call of Claude Code."""
        log = self.folder / "claude.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def files(self):
        """Every file of the two checkouts and the home, git's own too."""
        return {str(p.relative_to(self.folder)): os.readlink(p) if p.is_symlink() else p.read_bytes()
                for top in (self.market, self.product, self.home) for p in top.rglob("*") if p.is_symlink() or p.is_file()}

    def command(self, *args, name="helper"):
        return [sys.executable, "-I", str(ROOT / "scripts/agent"), "create", name, "--marketplace", str(self.market), "--product", str(self.product), *args]

    def run(self, given, *args, name="helper", action=ACTION, env=()):
        """With the answers from the standard input, and no terminal."""
        data = given if isinstance(given, bytes) else json.dumps(given).encode()
        return subprocess.run(self.command("--answers", "-", *(["--action", action] if action else []), *args, name=name), input=data, env={**self.env, **dict(env)},
                              capture_output=True, timeout=120, preexec_fn=heard, cwd=self.folder)

    def talk(self, *typed, args=("--action", ACTION), name="helper", env=()):
        """In a terminal. Each text of `typed` is typed once the command waits. A text in a tuple is waited for first."""
        here, there = pty.openpty()
        child = subprocess.Popen(self.command(*args, name=name), stdin=there, stdout=there, stderr=there, env={**self.env, **dict(env)}, cwd=self.folder,
                                 start_new_session=True, preexec_fn=lambda: (heard(), __import__("fcntl").ioctl(0, __import__("termios").TIOCSCTTY, 0)))
        os.close(there)
        seen, at, left, until = "", 0, list(typed), time.monotonic() + 60
        try:
            while time.monotonic() < until:
                if select.select([here], [], [], 0.05)[0]:
                    try:
                        data = os.read(here, 65536)
                    except OSError:
                        break
                    if not data:
                        break
                    seen += data.decode("utf-8", "replace").replace("\r\n", "\n")
                if left:
                    wait, text = left[0] if isinstance(left[0], tuple) else (r"(?:: ?|\(yes or no\) |empty line for none: )", left[0])
                    if m := re.search(wait + r"$" if isinstance(left[0], str) else wait, seen[at:]):
                        at += m.end()
                        os.write(here, text.encode() if text == "\x03" else text.encode() + b"\n")
                        left.pop(0)
            else:
                raise AssertionError(f"it did not end, and waits for more after:\n{seen}")
            return child.wait(10), seen
        finally:
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait()
            os.close(here)
