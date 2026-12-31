"""Stand-ins for Google and GitHub on this machine, and a copy of the scripts that talks to them.

The scripts have no setting that changes where they send a key, so the copy has the addresses
replaced. Every value that must stay secret is made up here, at random, for one test.
"""
import base64
import http.server
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import tempfile
import threading
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
PROJECT, PROVIDER = "example-agents", "projects/123/locations/global/workloadIdentityPools/agents/providers/github"
ADDRESSES = {
    "lib/github.py": ["https://api.github.com"],
    "lib/plugins.py": ["https://github.com"],
    "stores/gcp": ["https://sts.googleapis.com", "https://iamcredentials.googleapis.com", "https://secretmanager.googleapis.com"],
}
GIT_ENV = {"PATH": os.environ["PATH"], "HOME": "/nonexistent", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           **{f"GIT_{who}_{what}": value for who in ("AUTHOR", "COMMITTER") for what, value in (("NAME", "t"), ("EMAIL", "t@example.com"))}}


def heard():
    """For a process that a test signals, before it begins. Tests that were started with nohup, or in the
    background of a shell, ignore some signals, and so would all that they start."""
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
        signal.signal(number, signal.SIG_DFL)


def mark(kind):
    return f"marked-{kind}-{secrets.token_hex(8)}"


class World:
    """All that one test needs, in one temporary folder: the services, their data, the scripts."""

    def __init__(self):
        self.folder = Path(tempfile.mkdtemp(prefix="prepare-test-"))
        self.workflow = "helper"  # the agent whose workflow GitHub's note names
        self.app_file = self.folder / "app.pem"
        subprocess.run(["openssl", "genrsa", "-out", str(self.app_file), "2048"], check=True, capture_output=True)
        self.public = self.folder / "app.pub"
        subprocess.run(["openssl", "rsa", "-in", str(self.app_file), "-pubout", "-out", str(self.public)], check=True, capture_output=True)
        self.keys = {  # the store's secrets
            "agent-helper-claude": mark("claude").encode(), "agent-helper-chat": mark("chat").encode() + b"\n[more]\n",
            "agent-helper-zulip": mark("zulip").encode(), "agent-helper-unlisted": mark("unlisted").encode(), "agent-helper-github-app": self.app_file.read_bytes(),
            "agent-other-claude": mark("others").encode(),
        }
        self.key_versions = {}  # which one `latest` is, where it is not the first
        self.ask = mark("ask")  # what a job asks GitHub for its note with
        self.notes, self.runs, self.logins = {}, set(), {}  # note -> audience; Google's first logins; login -> account
        self.github_logins, self.ended = {}, []  # login -> what it was made with
        self.job = mark("job")  # the job's own login at GitHub
        self.apps = {"example-helper": {"slug": "example-helper", "client_id": "Iv1.example", "owner": {"login": "shokobo"}}}
        self.commits = {}  # a branch or tag of this repository -> its commit
        self.owner = 4242  # whose installation GitHub names
        self.change = lambda made: made  # what GitHub answers instead
        self.marketplace_key = None  # what reading the marketplace needs
        self.requests, self.redirect = [], None
        self.market_moved = None  # where the marketplace sends its readers instead
        self.market_hangs = False  # it takes a request and never answers
        self.closing = threading.Event()
        self.canary = self.folder / "canary"
        self._serve()
        self._scripts()
        self._shims()
        self.market = self.folder / "served/shokobo/agents.git"
        self.market.mkdir(parents=True)
        self.git("init", "--quiet", "--initial-branch=main")
        self.agent_json = {
            "id": "helper", "identities": {"github_app": {"issues": "write", "contents": "read"}, "gcp_service_account": {}, "zulip_bot": {}},
            "secrets": ["claude", "chat"], "result": "github_workflow_artifact"}
        self.write_market()
        self.product = self.folder / "product"  # what a job has checked out
        self.product.mkdir()
        self.git("init", "--quiet", "--initial-branch=main", at=self.product)
        self.write_product({".agents/config.yml": self.CONFIG})

    def close(self):
        self.closing.set()
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.folder)

    # --- the marketplace

    def git(self, *args, at=None):
        return subprocess.run(["git", "-C", str(at or self.market), *args], env=GIT_ENV, check=True, capture_output=True, text=True).stdout.strip()

    def write_market(self, files=None, links=None, agent_json=None):
        for name in ("common", "helper", "other"):
            self.put(f"plugins/{name}/.claude-plugin/plugin.json", json.dumps({"name": name}))
            self.put(f"plugins/{name}/agents/{name}.md", f"You are {name}.\n")
        self.put("skills/backlog/SKILL.md", "How a backlog works.\n")
        self.put("skills/backlog/tools/count", "#!/bin/sh\n", 0o755)
        self.put("plugins/helper/agent.json", agent_json if isinstance(agent_json, str) else json.dumps(self.agent_json | (agent_json or {})))
        self.link("plugins/helper/skills/backlog", "../../../skills/backlog")
        for path, text in (files or {}).items():
            self.put(path, text)
        for path, target in (links or {}).items():
            self.link(path, target)
        return self.commit()

    def write_product(self, files=None, links=None):
        """Changes the product, and the next run starts on that commit."""
        for path, text in (files or {}).items():
            self.put(path, text, at=self.product)
        for path, target in (links or {}).items():
            self.link(path, target, at=self.product)
        self.started_on = self.commit(at=self.product)
        return self.started_on

    def commit(self, at=None):
        self.git("add", "--all", at=at)
        self.git("commit", "--quiet", "--allow-empty", "-m", "change", at=at)
        return self.git("rev-parse", "HEAD", at=at)

    def put(self, path, text, mode=0o644, at=None):
        at = (at or self.market) / path
        at.parent.mkdir(parents=True, exist_ok=True)
        at.write_text(text)
        at.chmod(mode)

    def link(self, path, target, at=None):
        at = (at or self.market) / path
        at.parent.mkdir(parents=True, exist_ok=True)
        at.unlink(missing_ok=True)
        at.symlink_to(target)

    # --- the scripts, as a copy

    def _scripts(self):
        self.scripts = self.folder / "scripts"
        shutil.copytree(ROOT / "scripts", self.scripts, ignore=shutil.ignore_patterns("__pycache__"))
        for file, addresses in ADDRESSES.items():
            text = (self.scripts / file).read_text()
            for address in addresses:
                assert text.count(address) == 1, f"{address} is not in {file} once"
                text = text.replace(address, self.address)
            (self.scripts / file).write_text(text)

    def _shims(self):
        """git, openssl and python3 that write down their arguments and environment first."""
        self.shims, self.seen = self.folder / "shims", self.folder / "seen"
        self.shims.mkdir()
        self.seen.mkdir()
        for name in ("git", "openssl", "python3"):
            shim = self.shims / name
            shim.write_text(f"#!/bin/sh\ncat /proc/$$/cmdline >{self.seen}/$$.{name}.arguments\n"
                            f"cat /proc/$$/limits >{self.seen}/$$.{name}.limits\n"
                            f"cat /proc/$$/environ >{self.seen}/$$.{name}.environment\nexec {shutil.which(name)} \"$@\"\n")
            shim.chmod(0o755)

    def seen_by(self, what, name="*"):
        return b"\0".join(p.read_bytes() for p in sorted(self.seen.glob(f"*.{name}.{what}")))

    CONFIG = f"""\
# What this product says.
product: example
agents: main
store: {{ kind: gcp, project: {PROJECT}, provider: "{PROVIDER}" }}
settings:
  helper:
    values:
      PRODUCT_CHANNEL: "a, b"   # two of them
"""

    def prepare(self, *args, **more):
        command, env = self.command(*args, **more)
        return subprocess.run(command, env=env, cwd=self.folder, capture_output=True, text=True, timeout=120)

    def command(self, config=CONFIG, agent="helper", task=None, container=None, outside=None, repository="example/product", environment=None, app="Iv1.example"):
        self.config = self.folder / "config.yml"
        self.config.write_bytes(config if isinstance(config, bytes) else config.encode())
        self.container, self.outside = Path(container or self.folder / "container"), Path(outside or self.folder / "outside")
        env = {"PATH": f"{self.shims}:{os.environ['PATH']}", "HOME": str(self.folder), "GITHUB_REPOSITORY": repository, "GITHUB_REPOSITORY_OWNER_ID": "4242",
               "GITHUB_WORKSPACE": str(self.product), "GITHUB_SHA": self.started_on,
               "ACTIONS_ID_TOKEN_REQUEST_URL": f"{self.address}/note?v=1", "ACTIONS_ID_TOKEN_REQUEST_TOKEN": self.ask,
               **({} if task is None else {"AGENT_TASK": task}), **(environment or {})}
        self.env = {k: v for k, v in env.items() if v is not None}
        return ([str(self.scripts / "prepare"), f"--agent={agent}", "--config", str(self.config), "--container", str(self.container),
                 "--outside", str(self.outside), f"--caller={os.getpid()}", *([] if app is None else [f"--github-app={app}"])], self.env)

    def secrets(self):
        """Every value that may not be in an argument or a log."""
        app = [line for line in self.app_file.read_text().splitlines() if "-----" not in line]
        keys = [v.decode().split("\n")[0].strip() for k, v in self.keys.items() if not k.endswith("github-app")]
        return [self.ask, self.job, *self.notes, *self.runs, *self.logins, *self.github_logins, *app, *filter(None, keys),
                *([self.marketplace_key, self.basic()] if self.marketplace_key else [])]

    def basic(self):
        return base64.b64encode(f"x-access-token:{self.marketplace_key}".encode()).decode()

    # --- the services

    def _serve(self):
        world = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do(self):
                url = urllib.parse.urlsplit(self.path)
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                login = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
                world.requests.append((self.command, url.path, login))
                if url.path.startswith("/shokobo/"):
                    return self.marketplace(url, body)
                if world.redirect and world.redirect in url.path:
                    self.send_response(307)
                    self.send_header("Location", f"{world.address}/elsewhere")
                    self.end_headers()
                    return None
                status, answer, *headers = world.answer(self.command, url, login, json.loads(body or b"null"))
                self.send_response(status)
                for name, value in (headers[0] if headers else {}).items():
                    self.send_header(name, value)
                self.end_headers()
                # A refusal repeats what was sent, as a real one may.
                self.wfile.write(json.dumps(answer if status < 300 else {"message": f"no: {login} {body.decode()}"}).encode())
                return None

            do_GET = do_POST = do_PATCH = do_DELETE = do

            def marketplace(self, url, body):
                if world.market_hangs:
                    world.closing.wait(60)
                    self.close_connection = True
                    return
                if world.market_moved:
                    self.send_response(302)
                    self.send_header("Location", world.market_moved + self.path)
                    self.end_headers()
                    return
                if world.marketplace_key and self.headers.get("Authorization") != "Basic " + world.basic():
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", "Basic")
                    self.end_headers()
                    return
                ran = subprocess.run(["git", "http-backend"], input=body, capture_output=True, check=True, env={
                    **GIT_ENV, "GIT_PROJECT_ROOT": str(world.folder / "served"), "GIT_HTTP_EXPORT_ALL": "1", "PATH_INFO": url.path,
                    "QUERY_STRING": url.query, "REQUEST_METHOD": self.command, "CONTENT_TYPE": self.headers.get("Content-Type") or "",
                    "CONTENT_LENGTH": str(len(body)), "GIT_PROTOCOL": self.headers.get("Git-Protocol") or ""}).stdout
                head, content = ran.split(b"\r\n\r\n", 1)
                fields = dict(line.split(": ", 1) for line in head.decode().split("\r\n"))
                self.send_response(int(fields.pop("Status", "200").split()[0]))
                for name, value in fields.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(content)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.address = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def answer(self, method, url, login, body):
        path, no = url.path, (403, None)
        if path == "/note" and login == self.ask:
            note = mark("note")
            self.notes[note] = urllib.parse.parse_qs(url.query)["audience"][0]
            return 200, {"value": note}
        if path == "/v1/token":
            if self.notes.get(body["subjectToken"]) != "https:" + body["audience"] or not body["audience"].endswith("/" + PROVIDER):
                return no
            run = mark("run")
            self.runs.add(run)
            return 200, {"access_token": run}
        if m := re.fullmatch(r"/v1/projects/-/serviceAccounts/(.+)@example-agents\.iam\.gserviceaccount\.com:generateAccessToken", path):
            # GitHub's note opens the account of the agent whose workflow it names. That one opens its -run.
            if not (login in self.runs and m[1] == f"agent-{self.workflow}" or login in self.logins and m[1] == self.logins[login] + "-run"):
                return no
            made = mark("own" if m[1].endswith("-run") else "outside-login")
            self.logins[made] = m[1]
            return 200, {"accessToken": made}
        if m := re.fullmatch(r"/v1/projects/example-agents/secrets/(.+)/versions/latest:access", path):
            if login not in self.logins or not m[1].startswith(self.logins[login] + "-") or m[1] not in self.keys:
                return no
            return 200, {"name": f"projects/123/secrets/{m[1]}/versions/{self.key_versions.get(m[1], 1)}", "payload": {"data": base64.b64encode(self.keys[m[1]]).decode()}}
        if path == "/repos/example/product/installation" and self.is_app(login):
            return 200, {"id": 77, "account": {"id": self.owner}}
        if path == "/app/installations/77/access_tokens" and self.is_app(login):
            token = mark("github")
            self.github_logins[token] = body
            return 201, self.change({"token": token, "repository_selection": "selected", "permissions": {**body["permissions"], "metadata": "read"},
                                     "repositories": [{"full_name": f"example/{name}"} for name in body["repositories"]]})
        if (method, path) == ("DELETE", "/installation/token") and login in self.github_logins:
            self.ended.append(login)
            return 200, {}
        if (m := re.fullmatch(r"/apps/([a-z0-9-]+)", path)) and m[1] in self.apps and login in ("", self.job):
            return 200, self.apps[m[1]]
        if (m := re.fullmatch(r"/repos/shokobo/run-agent/commits/(.+)", path)) and m[1] in self.commits and login == self.job:
            return 200, {"sha": self.commits[m[1]]}
        return 404, None

    def is_app(self, note):
        head, body, signature = note.split(".")

        def raw(part):
            return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
        (self.folder / "signature").write_bytes(raw(signature))
        good = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(self.public), "-signature", str(self.folder / "signature")],
                              input=f"{head}.{body}".encode(), capture_output=True)
        return good.returncode == 0 and json.loads(raw(body))["iss"] == "Iv1.example"
