"""A person's machine: the stand-ins of tests/prepare and tests/setup, with a `gh` and a `gcloud` that are
signed in as that person, and no job of GitHub anywhere."""
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / part) for part in ("prepare", "setup")] + [str(HERE.parent.parent / "scripts/lib")]
from google_store import Google  # noqa: E402
from standins import GIT_ENV, PROJECT, World, mark  # noqa: E402

GH = '''#!%(python)s
import base64, json, os, sys, urllib.error, urllib.request
from pathlib import Path
with open(%(seen)r, "a") as seen:
    seen.write(json.dumps(sys.argv[1:]) + "\\n")
assert sys.argv[1:7] == ["api", "--include", "--hostname", "github.com", "--method", "GET"], sys.argv
hosts = Path(os.environ["HOME"], ".config/gh/hosts.yml")
if not hosts.exists():
    sys.exit("To get started with GitHub CLI, please run:  gh auth login")
try:
    came = urllib.request.urlopen(urllib.request.Request("%(address)s/gh/" + sys.argv[-1], headers={"Authorization": "Bearer " + hosts.read_text()}))
except urllib.error.HTTPError as e:
    came = e
said = came.read()
if came.status == 200:
    said = json.loads(said)
    said = base64.b64decode(said["bytes"]) if "bytes" in said else json.dumps(said["json"]).encode()
sys.stdout.buffer.write(b"HTTP/2.0 %%d X\\r\\n\\r\\n" %% came.status + said)
sys.stdout.flush()
if came.status != 200:
    sys.exit("gh: " + said.decode())
'''


class Home(World):
    def __init__(self):
        super().__init__()
        self.home = self.folder / "home"
        (self.home / ".config/gh").mkdir(parents=True)
        self.person, self.google_login = mark("person-at-github"), mark("person-at-google")
        self.hosts = self.home / ".config/gh/hosts.yml"
        self.hosts.write_text(self.person)
        self.me = {"login": "example", "id": 4242, "type": "User"}
        gh = self.shims / "gh"
        gh.write_text(GH % {"python": sys.executable, "address": self.address, "seen": str(self.folder / "gh.calls")})
        gh.chmod(0o755)
        self.google = Google(self.folder / "google", self.shims, PROJECT)
        self.google.set(login=self.google_login, secrets={}, accounts={"agent-helper": False, "agent-helper-run": False}, may_act_as=["agent-helper-run"])
        for name, value in self.keys.items():
            self.google.put(name, value)
        self.memory = Path(tempfile.mkdtemp(prefix="person-test-", dir="/dev/shm"))
        self.inside, self.out = self.memory / "container", self.memory / "outside"

    def close(self):
        super().close()
        shutil.rmtree(self.memory, ignore_errors=True)

    def environment(self, **more):
        return {"PATH": f"{self.shims}:{os.environ['PATH']}", "HOME": str(self.home), **more}

    def command(self, *args, caller=None, **options):
        """As in a job, unless it is for the person."""
        if args[:1] != ("--person",):
            return super().command(*args, **options)
        return [str(self.scripts / "prepare"), "--person", "--agent", "helper", "--repository", "example/product", "--container", str(self.inside),
                "--outside", str(self.out), "--caller", str(caller or os.getpid()), *args[1:]], self.environment()

    def start(self, *args, environment=None):
        command, env = self.command("--person", *args)
        return subprocess.run(command, env=env | (environment or {}), cwd=self.folder, capture_output=True, text=True, timeout=120)

    def renew(self, *args, environment=None):
        args = args if args[0] == "--list" else ("--login", *args, "--caller", str(os.getpid()))
        return subprocess.run([str(self.scripts / "renew"), "--outside", str(self.out), *args], env=self.environment() | (environment or {}),
                              capture_output=True, text=True, timeout=60)

    def secrets(self):
        return [*super().secrets(), self.person, self.google_login, *self.google.state()["logins"]]

    def holders(self):
        """{process: its state} of what holds the folders of this test."""
        found = {}
        for at in Path("/proc").glob("[0-9]*"):
            try:
                command, state = (at / "cmdline").read_bytes().decode().split("\0"), (at / "status").read_text()
            except (OSError, UnicodeDecodeError):
                continue
            if str(self.inside) in command and any(part.endswith("/hold.py") for part in command) and "State:\tZ" not in state:
                found[int(at.name)] = state
        return found

    # --- What `gh` is told

    def answer(self, method, url, login, body):
        if not url.path.startswith("/gh/"):
            return super().answer(method, url, login, body)
        path, main = url.path[4:], self.git("rev-parse", "main", at=self.product)
        if login != self.person:
            return 401, None

        def found(value):
            return 200, {"json": value}
        if path == "user":
            return found(self.me)
        if (m := re.fullmatch(r"apps/([a-z0-9-]+)", path)) and m[1] in self.apps:
            return found(self.apps[m[1]])
        if path == "repos/example/product":
            return found({"id": 5150, "full_name": "example/product", "owner": {"login": "example", "id": 4242, "type": "User"}})
        if path == "repos/example/product/commits/main":
            return found({"sha": main})
        if path == "repos/example/product/contents/.agents/config.yml":
            return self.blob(urllib.parse.parse_qs(url.query)["ref"][0] + ":.agents/config.yml")
        if m := re.fullmatch(r"repos/example/product/git/blobs/([0-9a-f]{40})", path):
            return self.blob(m[1])
        if m := re.fullmatch(r"repos/example/product/git/trees/([0-9a-f]{40})", path):
            rows = self.of_product("ls-tree", "-z", *(["-r", "-t"] if url.query == "recursive=1" else []), m[1]).stdout.decode().split("\0")[:-1]
            rows = [(*head.split(), name) for head, name in (row.split("\t", 1) for row in rows)]
            return found({"sha": m[1], "truncated": False, "tree": [{"path": name, "mode": mode, "type": kind, "sha": oid} for mode, kind, oid, name in rows]})
        return 404, None

    def of_product(self, *args):
        return subprocess.run(["git", "-C", str(self.product), *args], env=GIT_ENV, capture_output=True)

    def blob(self, what):
        ran = self.of_product("cat-file", "blob", what)
        return (404, None) if ran.returncode else (200, {"bytes": base64.b64encode(ran.stdout).decode()})
