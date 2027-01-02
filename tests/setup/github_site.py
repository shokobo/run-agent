"""A stand-in for GitHub's API and pages, and for the person who clicks in them. Those for the store of
keys and for Zulip are in google_store.py and zulip_site.py.

`answers.json` holds what the real GitHub answered to an app that asked for its own record, its
installations, a login, the repositories it reaches, and without a valid login; names and numbers are
replaced. What it answers to the one-time code of a new app, and what its pages do, is as it was seen
when an app was made, renamed, installed and changed there.
"""
import base64
import contextlib
import copy
import fcntl
import hashlib
import html.parser
import json
import os
import re
import secrets
import select
import signal
import struct
import subprocess
import sys
import termios
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "prepare"))
from actions_site import Actions  # noqa: E402
from google_store import DAY, Google  # noqa: E402
from standins import GIT_ENV, PROJECT, World, mark  # noqa: E402
from zulip_site import Zulip  # noqa: E402

ANSWERS = json.loads((Path(__file__).parent / "answers.json").read_text())
CLIENT = "Iv1.example"  # what World takes a signed note from
ORG, ORG_ID, OWNER_ID, REPO_ID = "shokobo", 900, 4242, 5150
RIGHTS = {"issues": "write", "contents": "read"}
MADE_FOR = "Made for the repository with the number {}."
FULL = {**RIGHTS, "metadata": "read"}


def answer(name, /, **values):
    return {**copy.deepcopy(ANSWERS[name]), **values}


def account(login, number, kind):
    return answer("app")["owner"] | {"login": login, "id": number, "type": kind}


# Starts a command as a shell in a terminal does: in the session of the shell, which stays when the command
# has ended, and in a process group of its own, in front. Tells its number, and how it ended.
SHELL = """
import fcntl, os, resource, signal, sys, termios
told = int(sys.argv[1])
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
signal.signal(signal.SIGTTOU, signal.SIG_IGN)
child = os.fork()
if not child:
    os.setpgid(0, 0)
    os.tcsetpgrp(0, os.getpid())
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT, signal.SIGTTOU):
        signal.signal(number, signal.SIG_DFL)
    resource.setrlimit(resource.RLIMIT_CORE, (resource.getrlimit(resource.RLIMIT_CORE)[1],) * 2)
    os.execv(sys.argv[2], sys.argv[2:])
os.write(told, b"%d\\n" % child)
status = os.waitpid(child, 0)[1]
os.write(told, b"%d %d\\n" % (os.waitstatus_to_exitcode(status), os.WCOREDUMP(status)))
signal.pause()
"""


class Result(NamedTuple):
    code: int
    text: str
    opened: list


class Command:
    """`scripts/agent` in that terminal. `dumped` is whether the kernel stored its memory."""

    def __init__(self, command, terminal, folder, env):
        self.told, told = os.pipe()
        self.shell = subprocess.Popen([sys.executable, "-I", "-c", SHELL, str(told), *command], cwd=folder, env=env, stdin=terminal, stdout=terminal, stderr=terminal,
                                      start_new_session=True, pass_fds=(told,))
        os.close(told)
        self.lines = os.fdopen(self.told, "rb", 0)
        self.pid, self.code = int(self.lines.readline()), None
        self.dumped = False

    def poll(self):
        if self.code is None and select.select([self.lines], [], [], 0)[0]:
            self.code, self.dumped = map(int, self.lines.readline().split())
        return self.code

    def send_signal(self, sent):
        with contextlib.suppress(ProcessLookupError):
            os.kill(self.pid, sent)

    def close(self):
        if self.poll() is None:
            self.send_signal(signal.SIGKILL)
        self.shell.kill()
        self.shell.wait()
        self.lines.close()


class Form(html.parser.HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.fields = {}
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.method, self.action = attrs["method"], attrs["action"]
        if tag == "input":
            self.fields[attrs["name"]] = attrs["value"]


class Site(World):
    def __init__(self):
        self.app, self.is_public, self.places, self.codes = None, True, [], {}
        self.strangers_apps, self.fails, self.lag = {}, {}, 0
        self.private_looks = 404  # what a person's login is told of a private app: 404, 403 or 200
        self.run = self.manifest = None
        self.printed = ""  # by the run that goes on
        self.addresses = []  # of our own page, and its states: for nobody else on the machine
        self.other_secrets, self.pages_seen, self.new_owner = [], [], (ORG, ORG_ID, "Organization")
        self.repository, self.repositories = "example/product", {"example/product": REPO_ID}
        self.me = {"login": "example", "id": OWNER_ID, "type": "User"}
        self.owner_kind = "User"
        self.memberships = [(ORG, ORG_ID, "admin"), ("others-org", 901, "member")]
        self.product_config = World.CONFIG
        self.main = "c0ffee" * 6 + "c0ff"  # the commit that GitHub names as the product's main
        super().__init__()
        self.google = Google(self.folder / "google", self.shims, PROJECT)
        for name in ("claude", "chat"):
            self.google.put(f"agent-helper-{name}", self.keys[f"agent-helper-{name}"], ago=DAY)
        self.actions = Actions("example/product")
        self.old_configs = {}  # commit -> the product's file there, where it is not the one of now
        self.actions.newest = lambda: {name.removeprefix("agent-helper-"): len(rows) for name, rows in self.google.state()["secrets"].items() if rows}
        self.google.marked = [v.decode().split("\n")[0] for name, v in self.keys.items() if not name.endswith("github-app")]
        self.home = self.folder / "home"
        self.home.mkdir()
        self.temporary = self.folder / "tmp"  # a run that is killed leaves its files here
        self.temporary.mkdir()
        self.key = self.home / ".config/example-agents/helper/app.pem"
        self.agent_json["identities"] = {"github_app": dict(RIGHTS)}
        self.write_market()

    zulip = None

    def give_it_everything(self):
        """An agent with an identity in every system. All is there but its GitHub app."""
        self.zulip = Zulip(self.folder, mark("zulip-bot"))
        self.google.marked += [self.zulip.key, self.zulip.login()]
        self.google.set(accounts={"agent-helper": False, "agent-helper-run": False})
        self.google.put("agent-helper-zulip", self.zulip.zuliprc(), ago=DAY)
        self.agent_json |= {"identities": {"github_app": dict(RIGHTS), "gcp_service_account": {}, "zulip_bot": {}}, "secrets": ["claude"]}
        self.write_market()
        self.product_config = self.product_config.replace('PRODUCT_CHANNEL: "a, b"   # two of them',
                                                          'PRODUCT_ZULIP_OWNER_CHANNEL: "team updates"\n      PRODUCT_ZULIP_AGENTS_CHANNEL: helpers')

    def close(self):
        if self.zulip:
            self.zulip.close()
        super().close()

    def _scripts(self):
        super()._scripts()
        self.times()

    def times(self, wait=20.0):
        at = self.scripts / "agent"
        text = at.read_text()
        for name, value in (("WAIT", wait), ("EVERY", 0.05), ("EVERY_PUBLIC", 0.05), ("SOON, SOON_PUBLIC", "(0.05,) * 5, (0.05,) * 5")):
            text, n = re.subn(rf"^{name} = .*$", f"{name} = {value}", text, flags=re.M)
            assert n == 1, name
        at.write_text(text)
        for file, values in (("runs", {"EVERY": 0.05, "FOUND_WITHIN": 3}), ("schedule", {"SHOWS": (0.05,) * 4})):
            at = self.scripts / f"lib/{file}.py"
            text = at.read_text()
            for name, value in values.items():
                text, n = re.subn(rf"^{name} = [^#\n]*", f"{name} = {value}  ", text, flags=re.M)
                assert n == 1, name
            at.write_text(text)
        at = self.scripts / "lib/too_late.py"
        text, n = re.subn(r"^GUARD = .*$", "GUARD = 4", at.read_text(), flags=re.M)
        assert n == 1
        at.write_text(text)

    def _shims(self):
        super()._shims()
        self.opened = self.folder / "opened"
        self.opened.touch()
        self.browser = self.folder / "browser"
        self.browser.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$1\" >>{self.opened}\n")
        gh = self.shims / "gh"
        gh.write_text(f"""#!{sys.executable}
import base64, json, resource, sys, urllib.error, urllib.request
print(*resource.getrlimit(resource.RLIMIT_CORE), file=open("{self.folder}/gh.limits", "a"))
assert sys.argv[1:6] == ["api", "--include", "--hostname", "github.com", "--method"], sys.argv
method, body = sys.argv[6], None
if method != "GET":
    assert sys.argv[-5:-1] == ["-H", "X-GitHub-Api-Version: 2026-03-10", "--input", "-"], sys.argv
    body = sys.stdin.buffer.read()
try:
    came = urllib.request.urlopen(urllib.request.Request("{self.address}/gh/" + sys.argv[-1], method=method, data=body))
except urllib.error.HTTPError as e:
    came = e
said = json.loads(came.read() or b'{{"raw": ""}}')
if came.status == 499:
    sys.exit("To get started with GitHub CLI, please run:  gh auth login")
head = f"HTTP/2.0 {{came.status}} X\\n" + "".join(f"{{k}}: {{v}}\\r\\n" for k, v in came.headers.items()) + "\\r\\n"
said = json.dumps(said) if came.status > 299 else base64.b64decode(said["bytes"]) if "bytes" in said else said["raw"] if "raw" in said and ("json" not in said or "vnd.github.raw" in " ".join(sys.argv)) else json.dumps(said["json"])
sys.stdout.buffer.write(head.encode() + (said if isinstance(said, bytes) else said.encode()))
sys.stdout.flush()
if came.status > 299:
    sys.exit(f"gh: no (HTTP {{came.status}})")
""")
        for shim in (self.browser, gh):
            shim.chmod(0o755)

    # --- What is there

    def make_app(self, *args, **values):
        self.app = self.new_app(*args, **values)
        return self.app

    def new_app(self, name="example-helper", rights=None, **values):
        owner = account(*self.new_owner)
        values = {"description": f"An agent. {MADE_FOR.format(REPO_ID)}"} | values
        return answer("app", id=31, client_id=CLIENT, slug=name.lower().replace(" ", "-"), name=name, owner=owner,
                          permissions={"metadata": "read", **(RIGHTS if rights is None else rights)}, **values)

    def install(self, login="example", number=OWNER_ID, kind="User", rights=None, repositories=(("example/product", REPO_ID),), **values):
        self.places.append(answer("installation", id=77 + len(self.places), account=account(login, number, kind), target_id=number, target_type=kind,
                                  permissions=dict(self.app["permissions"] if rights is None else rights), **values) | {"reaches": list(repositories)})
        return self.places[-1]

    def keep_key(self):
        self.key.parent.mkdir(parents=True, mode=0o700)
        self.key.parent.chmod(0o700)
        self.key.write_bytes(self.app_file.read_bytes())
        self.key.chmod(0o600)
        (self.key.parent / "app.json").write_text(json.dumps({"client_id": CLIENT}))

    def finished(self):
        """All as it should be, and the agent runs every day."""
        self.make_app()
        self.install()
        self.keep_key()
        self.google.put("agent-helper-github-app", self.app_file.read_bytes(), ago=DAY)
        self.actions.runs_every_day()

    # --- What the API answers

    def answer(self, method, url, login, body):
        path = url.path
        for form, fails in self.fails.items():
            if re.fullmatch(form, f"{method} {path}"):
                return (fails, None) if isinstance(fails, int) else (fails[0], None, fails[1])
        if path.startswith("/gh/"):
            return self.actions.answer(method, path[4:], urllib.parse.parse_qs(url.query), body, self.me) or self.gh_answer(path[4:], url.query)
        if m := re.fullmatch(r"/apps/([^/]+)", path):
            if login:
                return 400, None
            if m[1] in self.strangers_apps:
                return 200, self.strangers_apps[m[1]]
            if self.app and self.is_public and m[1] == self.app["slug"]:
                if self.lag:
                    self.lag -= 1
                    return 404, None
                return 200, {k: v for k, v in self.app.items() if k != "installations_count"}
            return 404, None
        if m := re.fullmatch(r"/app-manifests/([^/]+)/conversions", path):
            if m[1] not in self.codes:
                return 404, None
            # GitHub makes the app now, not at the click.
            self.app, self.is_public, made = self.codes.pop(m[1])
            return 201, made
        if path == "/installation/repositories":
            if login not in self.github_logins:
                return 401, None
            place = self.github_logins[login]
            rows = [{**answer("repositories")["repositories"][0], "full_name": n, "id": i} for n, i in place["reaches"]]
            return 200, answer("repositories", total_count=len(rows), repositories=rows[:100])
        if (method, path) == ("DELETE", "/installation/token"):
            if self.github_logins.pop(login, None) is None:
                return 401, None
            self.ended.append(login)
            return 204, None
        if not self.app or not login or not self.is_app(login):
            return 401, None
        if path == "/app":
            return 200, self.app
        places = [{k: v for k, v in p.items() if k != "reaches"} for p in self.places]
        if path == "/app/installations":
            query = urllib.parse.parse_qs(url.query)
            size, page = int(query["per_page"][0]), int(query["page"][0])
            return 200, places[(page - 1) * size:page * size]
        if path == "/repos/example/product/installation":
            return next(((200, p) for p in places if p["account"] and p["account"]["id"] == OWNER_ID), (404, None))
        if m := re.fullmatch(r"/app/installations/(\d+)/access_tokens", path):
            place = next(p for p in self.places if p["id"] == int(m[1]))
            wants = body["permissions"]
            if place["suspended_at"] or any(place["permissions"].get(k) not in (v, "write") for k, v in wants.items()):
                return 403 if place["suspended_at"] else 422, None
            token = mark("github")
            self.other_secrets.append(token)
            self.github_logins[token] = place
            made = answer("made", token=token, permissions={**wants, "metadata": "read"}, repository_selection=place["repository_selection"])
            if "repositories" in body:
                made |= {"repository_selection": "selected", "repositories": [{"full_name": n} for n, _ in place["reaches"] if n.split("/")[1] in body["repositories"]]}
            return 201, self.change(made)
        return 404, None

    def gh_answer(self, path, query=""):
        def found(value):
            return 200, {"json": value}
        if m := re.fullmatch(r"apps/([^/]+)", path):
            if m[1] in self.strangers_apps:
                return found(self.strangers_apps[m[1]])
            if self.app and m[1] == self.app["slug"]:
                return found(self.app) if self.is_public or self.private_looks == 200 else (self.private_looks, None)
            return 404, None
        if path == "user" and self.me:
            return found(self.me)
        if path == "user/memberships/orgs" and self.memberships is not None:
            return found([{"role": r, "state": "active", "organization": {"login": n, "id": i}} for n, i, r in self.memberships])
        name = re.sub(r"^repos/([^/]+/[^/]+).*", r"\1", path)
        if m := re.fullmatch(r"repositories/(\d+)", path):
            name = next((n for n, i in self.repositories.items() if i == int(m[1])), None)
            return found({"full_name": name}) if name else (404, None)
        if name not in self.repositories:
            return 403, None
        owner = name.split("/")[0]
        if path == f"repos/{name}":
            return found({"id": self.repositories[name], "full_name": name, "owner": {
                "login": owner, "id": OWNER_ID if owner == "example" else 4343, "type": self.owner_kind}})
        if path == f"repos/{name}/commits/main":
            return found({"sha": self.main})
        if m := re.fullmatch(rf"repos/{name}/git/(trees|blobs)/([0-9a-f]{{40}})", path):
            return self.product_git(m[1], m[2], query)
        if path == f"repos/{name}/contents/.agents/config.yml":
            text = self.old_configs.get(query.removeprefix("ref="), self.product_config)
            return 200, {"raw": text, "json": {"sha": hashlib.sha1(text.encode()).hexdigest(), "encoding": "base64", "content": ""}}
        return 403, None

    def product_git(self, kind, number, query):
        """A folder or a file of the product, as GitHub gives them. A commit stands for its top folder."""
        def git(*args):
            return subprocess.run(["git", "-C", str(self.product), *args], env=GIT_ENV, capture_output=True)
        number = self.started_on if number == "c0ffee" * 6 + "c0ff" else number
        ran = git("ls-tree", "-z", *(["-r", "-t"] if query == "recursive=1" else []), number) if kind == "trees" else git("cat-file", "blob", number)
        if ran.returncode:
            return 404, None
        if kind == "blobs":
            return 200, {"bytes": base64.b64encode(ran.stdout).decode()}
        rows = [(*head.split(), path) for head, path in (row.split("\t", 1) for row in ran.stdout.decode("utf-8", "replace").split("\0")[:-1])]
        return 200, {"json": {"sha": number, "truncated": False, "tree": [{"path": path, "mode": mode, "type": of, "sha": oid} for mode, of, oid, path in rows]}}

    # --- What the person does on a page

    def click(self, address):
        """Does what the terminal asks for on that page."""
        if address.startswith("file:"):
            return self.create(address)
        if self.zulip and address.startswith(self.zulip.site):
            return self.zulip.click(address)
        url = urllib.parse.urlsplit(address)
        assert (url.scheme, url.netloc) == ("https", "github.com"), address
        if m := re.fullmatch(r"/apps/(.+)/installations/new/permissions", url.path):
            query = urllib.parse.parse_qs(url.query)
            assert m[1] == self.app["slug"]
            assert query == {"suggested_target_id": [str(OWNER_ID)], "repository_ids[]": [str(REPO_ID)]}, query
            return self.install()
        if m := re.fullmatch(rf"/organizations/{ORG}/settings/apps/([^/]+)(/permissions|/advanced|)", url.path):
            assert m[1] == self.app["slug"]
            if m[2] == "/permissions":
                self.app["permissions"], self.app["events"] = dict(FULL), []
                for place in self.places:  # GitHub narrows it at once, unless a new right waits for a yes: then all stays
                    if all(place["permissions"].get(k) in (v, "write") for k, v in FULL.items()):
                        place["permissions"] = dict(FULL)
            elif m[2]:
                self.is_public = True
            else:
                self.app |= {"name": "example-helper", "slug": "example-helper"}
            return None
        m = re.fullmatch(r"(?:/organizations/([^/]+))?/settings/installations/(\d+)", url.path)
        place = next(p for p in self.places if p["id"] == int(m[2]))
        assert (m[1] or "") == (place["account"]["login"] if place["target_type"] == "Organization" else "")
        if place["account"]["id"] != OWNER_ID:
            self.places.remove(place)
        else:
            place |= {"permissions": dict(self.app["permissions"]), "suspended_at": None, "repository_selection": "selected",
                      "reaches": [("example/product", REPO_ID)]}
        return None

    def read(self, address, host=None):
        request = urllib.request.Request(address, headers={"Host": host} if host else {})
        try:
            with urllib.request.urlopen(request, timeout=10) as page:
                status, text = page.status, page.read().decode()
        except urllib.error.HTTPError as e:
            status, text = e.code, e.read().decode()
        self.pages_seen.append(text)
        return status, text

    def our_page(self, start):
        """Where the file that the browser was given leads. Nobody else may be able to read it."""
        file = Path(urllib.parse.unquote(urllib.parse.urlsplit(start).path))
        assert [p.stat().st_mode & 0o777 for p in (file, file.parent)] == [0o600, 0o700]
        address = re.search(r'content="0;url=(http://127\.0\.0\.1:\d+/[\w-]{32})"', file.read_text())[1]
        self.addresses.append(address)
        return address

    def create(self, start, name=None, state=None, answers=None, send=None):
        """Our page, GitHub's page, and back again with the one-time code."""
        status, page = self.read(self.our_page(start))
        assert status == 200
        form = Form(page)
        target = urllib.parse.urlsplit(form.action)
        assert (form.method, target.netloc, target.path) == ("post", "github.com", f"/organizations/{ORG}/settings/apps/new"), form.action
        self.manifest = json.loads(form.fields["manifest"])
        made = self.new_app(name or self.manifest["name"], self.manifest["default_permissions"], description=self.manifest["description"],
                             external_url=self.manifest["url"], events=self.manifest["default_events"])
        code = secrets.token_hex(20)
        others = {"client_secret": mark("client-secret"), "webhook_secret": mark("webhook-secret")}
        self.other_secrets += [code, *others.values()]
        said = {k: v for k, v in made.items() if k != "installations_count"}
        self.codes[code] = made, self.manifest["public"], answers if answers is not None else {**said, **others, "pem": self.app_file.read_text()}
        right = urllib.parse.parse_qs(target.query)["state"][0]
        self.addresses.append(right)
        state = right if state is None else state
        self.back = self.manifest["redirect_url"] + "?" + urllib.parse.urlencode({"code": code, "state": state})
        return (send or self.read)(self.back)

    # --- The command, in a terminal

    def environment(self, **more):
        return {"PATH": f"{self.shims}:{os.environ['PATH']}", "HOME": str(self.home), "BROWSER": str(self.browser),
                "TMPDIR": str(self.temporary), **({"SSL_CERT_FILE": str(self.zulip.certificate)} if self.zulip else {}), **more}

    def setup(self, *args, person=None, stop_at=None, stop_when=None, sent=signal.SIGINT, typed=None, enter=1, says="yes", environment=None, agent="helper", seconds=60, columns=500):
        """Runs it to its end in a terminal of its own. `person` gets each address that the browser is
        given; `stop_at` is the text after which the run gets a signal, or `stop_when` says when; `enter` is how often they press it.
        To the question about the schedule they answer what `says` says, or nothing.
        With `typed` the person types that in place of the signal, and all programs in front get it."""
        person = person or self.click
        master, slave = os.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, columns, 0, 0))
        before = len(self.opened.read_text().splitlines())
        run = self.run = Command([str(self.scripts / "agent"), "setup", agent, "--repository", self.repository, *args], slave, self.folder,
                                 self.environment(**(environment or {})))
        os.close(slave)
        text, done, end, self.pressed, asked = "", 0, time.monotonic() + seconds, 0, False
        try:
            while True:
                assert time.monotonic() < end, f"it did not end:\n{text}"
                ended = run.poll() is not None
                if select.select([master], [], [], 0 if ended else 0.02)[0]:
                    text += os.read(master, 65536).decode()
                    self.printed = text
                elif ended:
                    break
                if self.pressed < min(enter, text.count("Press Enter")):
                    self.pressed += 1
                    os.write(master, b"\n")
                if says is not None and not asked and "Type yes" in text:
                    asked = True
                    os.write(master, says.encode() + b"\n")
                if stop_at and re.search(stop_at, text) or stop_when and stop_when():
                    os.write(master, typed) if typed else run.send_signal(sent)
                    stop_at = stop_when = None
                opened = self.opened.read_text().splitlines()[before:]
                while done < len(opened):
                    done += 1
                    person(opened[done - 1])
            self.nothing_runs(1 if run.code == -signal.SIGKILL else 0)
        finally:
            run.close()
            os.close(master)
        return Result(run.code, text.replace("\r\n", "\n"), self.opened.read_text().splitlines()[before:])

    def at_work(self):
        """{number: command} of what the last command started: its own scripts, and all that has its environment.
        The one that answers a late click stays."""
        found = {}
        for at in Path("/proc").glob("[0-9]*"):
            with contextlib.suppress(OSError):
                command = (at / "cmdline").read_bytes().replace(b"\0", b" ").decode()
                if int(at.name) == self.run.shell.pid or "too_late.py" in command:
                    continue
                if str(self.folder) in command or f"HOME={self.home}\0".encode() in (at / "environ").read_bytes():
                    found[int(at.name)] = command
        return found

    def nothing_runs(self, seconds):
        """The command has ended, and the shell that started it has not. A command that was killed has a moment."""
        end = time.monotonic() + seconds
        while found := self.at_work():
            assert time.monotonic() < end, f"it runs on: {found}"
            time.sleep(0.01)

    def secret_values(self):
        return [line for line in self.app_file.read_text().splitlines() if line] + self.other_secrets + self.google.marked
