"""The logins of an agent in its container: that gh, git and gcloud use them, that they are renewed for
as long as the run lasts, and that an agent can do nothing about it.

Most tests replace the program `renew` by a few lines of shell, in a copy of the scripts. Those in
`Whole` run the real one, against the stand-ins for Google and GitHub of tests/prepare.
"""
import contextlib
import hashlib
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "prepare")]
import standins  # noqa: E402
import test_run_container as base  # noqa: E402
from test_run_container import MARK, docker, rc, until  # noqa: E402

SECONDS = "RENEW_AT, LEAST, ATTEMPT, RETRY = 30 * 60, 10 * 60, 240, 60"
STAND_IN = """#!/bin/bash
# renew --outside FOLDER --list, or --outside FOLDER --login NAME --caller PROCESS
if [ "$3" = --list ]; then exec cat "$2/list"; fi
echo "$4" >>"$2/asked"
name=$4 folder=$2 count=$(grep -c "^$4\\$" "$2/asked")
give() { printf '{"ends": %s, "login": "%s"}' "$(($(date +%s) + ${2:-3600}))" "$1"; }
. "$2/how"
"""


def setUpModule():
    base.setUpModule()


def tearDownModule():
    base.tearDownModule()


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()[:8]


def copy(folder):
    """The scripts and the image, to change something in the scripts."""
    for part in ("scripts", "images"):
        shutil.copytree(base.ROOT / part, folder / part, ignore=shutil.ignore_patterns("__pycache__"))
    return folder / "scripts"


def change_seconds(scripts, *seconds):
    text = (scripts / "run-container").read_text()
    assert text.count(SECONDS) == 1
    (scripts / "run-container").write_text(text.replace(SECONDS, f"RENEW_AT, LEAST, ATTEMPT, RETRY = {seconds}"))


class Case(base.Case):
    def setUp(self):
        self.folder = pathlib.Path(tempfile.mkdtemp(prefix="run-agent-test-", dir="/dev/shm"))
        self.addCleanup(shutil.rmtree, self.folder)
        self.outside = self.folder / "outside"
        self.outside.mkdir()
        self.scripts = copy(self.folder)
        (self.scripts / "renew").write_text(STAND_IN)

    def start(self, task, how, *args, left=1803, container=("github_app",), keys=None, **options):
        """A run whose logins have `left` seconds; `how` is what the stand-in does to renew one.
        They are renewed when 1800 are left."""
        (self.outside / "list").write_text(json.dumps({"ends": time.time() + left, "container": list(container), "outside": ["store"]}))
        (self.outside / "how").write_text(how)
        (self.outside / "asked").unlink(missing_ok=True)
        keys = {"claude": MARK, **{name: f"{name}-first-{MARK}" for name in container}, **(keys or {})}
        return base.Started(self, task, f"--renew={self.outside}", *args, keys=keys, script=(str(self.scripts / "run-container"),), **options)

    def asked(self):
        path = self.outside / "asked"
        return path.read_text().split() if path.exists() else []


# In a task: waits until the login differs from the first one.
CHANGED = """
now() { cat /run/agent/keys/${1:-github_app}; }
changed() { local n; for n in $(seq 400); do [[ $(now $1) != *-first-* ]] && return; sleep 0.1; done; echo never; }
"""

# Everything the tools ask the internet for goes through this, inside the container: a proxy that ends
# TLS itself, for any name. It answers whoever has a login, with a digest of that login.
INTERNET = r'''
import base64, hashlib, re, socket, ssl, threading
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain("/tmp/site.pem", "/tmp/site.key")
def serve(client):
    try:
        host = client.recv(65536).split()[1].decode().split(":")[0]
        client.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
        with context.wrap_socket(client, server_side=True) as s:
            while request := s.recv(65536):
                path = request.split()[1].decode()
                found = re.search(rb"(?im)^authorization: (\w+) (\S+)", request)
                login = None
                if found:
                    login = found[2].decode()
                    if found[1].lower() == b"basic":
                        user, login = base64.b64decode(login).decode().split(":", 1)
                        assert user == "x-access-token"
                saw = hashlib.sha256(login.encode()).hexdigest()[:8] if login else "nothing"
                with open("/tmp/saw", "a") as f: f.write(f"{host} {saw}\n")
                kind, status = "application/json", "200 OK"
                if host == "api.github.com": body = '{"total_count": 1, "saw": "%s"}' % saw
                elif host == "secretmanager.googleapis.com": body = '{"secrets": [{"name": "projects/1/secrets/%s"}]}' % saw
                elif not login: status, body = '401 No\r\nWWW-Authenticate: Basic realm="x"', ""
                else: kind, body = "text/plain", "%s\trefs/heads/%s\n" % ("1" * 40, saw)
                s.sendall(f"HTTP/1.1 {status}\r\nContent-Type: {kind}\r\nContent-Length: {len(body)}\r\n\r\n{body}".encode())
    except (OSError, IndexError): pass
server = socket.create_server(("127.0.0.1", 3128))
open("/tmp/ready", "w").close()
while True: threading.Thread(target=serve, args=(server.accept()[0],), daemon=True).start()
'''
TOOLS = CHANGED + f"""
exec 2>&1
cd /tmp
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=stand-in -keyout site.key -out site.pem \\
  -addext 'subjectAltName=DNS:api.github.com,DNS:github.com,DNS:example.com,DNS:secretmanager.googleapis.com' 2>/dev/null
export https_proxy=http://127.0.0.1:3128 HTTPS_PROXY=http://127.0.0.1:3128
export SSL_CERT_FILE=/tmp/site.pem GIT_SSL_CAINFO=/tmp/site.pem CLOUDSDK_CORE_CUSTOM_CA_CERTS_FILE=/tmp/site.pem
cat >internet.py <<'END'
{INTERNET}
END
python3 internet.py >/tmp/internet.log 2>&1 &
until [ -e ready ]; do sleep 0.1; done
all() {{
  echo "gh: $(gh api installation/repositories --jq .saw 2>&1 | head -1)"
  echo "git: $(git ls-remote https://github.com/example/product 2>&1 | cut -f2 | tr '\\n' ' ')"
  echo "gcloud: $(gcloud secrets list --project p --format 'value(name.basename())' 2>&1 | head -1)"
}}
"""


class Tools(Case):
    def test_each_uses_its_login_as_it_is_when_it_is_called(self):
        both = ("github_app", "gcp_service_account")
        run = self.start(TOOLS + """
            all; touch /tmp/used
            changed; changed gcp_service_account
            all
            git ls-remote https://example.com/x/y
            grep example.com saw""", 'until [ -e "$folder/used" ] || [ $SECONDS -gt 200 ]; do sleep 0.1; done; give "$name-renewed"', container=both, limit=120)
        name = run.agent()  # the first ones stay until they were used, however long it takes to start
        until(lambda: docker("exec", name, "ls", "/tmp/used"))
        (self.outside / "used").touch()
        said = self.answered(run.end())
        first = [digest(f"{name}-first-{MARK}") for name in both]
        second = [digest(f"{name}-renewed") for name in both]
        self.assertEqual(said.splitlines()[:6], [
            f"gh: {first[0]}", f"git: refs/heads/{first[0]} ", f"gcloud: {first[1]}",
            f"gh: {second[0]}", f"git: refs/heads/{second[0]} ", f"gcloud: {second[1]}"])
        # No other host gets it, from git at least.
        self.assertIn("could not read Username for 'https://example.com'", said)
        self.assertEqual(said.splitlines()[-1], "example.com nothing")

    def test_without_an_identity_the_tool_says_that_nobody_is_logged_in(self):
        said = self.answered(self.run_agent(TOOLS + "all; gh auth status; cat saw | sort -u"))
        self.assertIn("gh: To get started with GitHub CLI, please run:  gh auth login\n", said)
        self.assertIn("git: no login: this agent has none for GitHub fatal: could not read Username", said)
        self.assertIn("gcloud: ERROR: (gcloud.secrets.list) You do not currently have an active account selected.\n", said)
        self.assertIn("You are not logged into any GitHub hosts", said)
        self.assertEqual(said.splitlines()[-1], "github.com nothing")

    def test_a_login_is_used_also_when_nothing_renews_it(self):
        keys = {"claude": MARK, "github_app": "one", "gcp_service_account": "two"}
        said = self.answered(self.run_agent(TOOLS + "all", keys=keys))
        self.assertEqual(said, f"gh: {digest('one')}\ngit: refs/heads/{digest('one')} \ngcloud: {digest('two')}\n")


class Renewed(Case):
    def test_a_new_login_is_there_and_every_one_is_taken_out_of_the_answer(self):
        """Also out of the reason, and those of a run with several renewals."""
        script = CHANGED + """
            : >/tmp/had
            until [ "$(sort -u /tmp/had | wc -l)" -ge 4 ]; do echo "$(now)" >>/tmp/had; sleep 0.1; done
            sort -u /tmp/had; echo "these were $(sort -u /tmp/had | wc -l)"
            ls /run/agent/keys; cat /run/agent/keys/zulip_bot; echo; readlink -f /run/agent/keys/github_app
            """
        change_seconds(self.scripts, 1800, 600, 240, 1)
        how = f'[ $name = store ] && give x || give "ghs-$count-{MARK}-tail" 1801'
        made = [f"github_app-first-{MARK}", *(f"ghs-{n}-{MARK}-tail" for n in range(1, 200))]  # how many come before the agent reads is up to the machine
        run = self.start(script, how, keys={"zulip_bot": "bot-" + MARK})
        name = run.agent()
        until(lambda: self.asked().count("github_app") >= 2)
        seen = docker("inspect", name) + docker("inspect", name + "-wall")
        said = self.answered(run.end())
        had = int(re.search("these were ([0-9])", said)[1])
        self.assertGreater(had, 3)
        self.assertEqual(said, "(key github_app removed)\n" * had + f"these were {had}\nclaude\ngithub_app\nzulip_bot\n(key zulip_bot removed)\n/run/logins/github_app\n")
        failed = self.start(script + "now >&2; exit 1", how, keys={"zulip_bot": "bot-" + MARK}).end()
        self.failed(failed, rc.CRASH, "(key github_app removed)")
        for text in (seen, run.logged, failed.logged, failed.read("reason")):
            for login in made:
                self.assertNotIn(login, text)
                self.assertNotIn(MARK, text)
        self.assertNotIn("claude", self.asked())
        self.nothing_left(run, [name])

    def test_a_new_login_is_in_no_file_on_disk_and_no_argument(self):
        run = self.start(CHANGED + "changed; sleep 2; echo done", f"sleep 2; give renewed-{MARK}")
        seen, places = 0, {}
        while run.process.poll() is None:
            for process in pathlib.Path("/proc").glob("[0-9]*/cmdline"):
                with contextlib.suppress(OSError):
                    line = process.read_text(errors="replace")
                    seen += f"{self.scripts}/renew" in line
                    self.assertNotIn(f"renewed-{MARK}", line)
            for file in self.folder.rglob("*"):
                with contextlib.suppress(OSError):
                    if file.is_file() and f"renewed-{MARK}".encode() in file.read_bytes() and file.name != "how":
                        places[file] = file
            for file in run.memory.rglob("*"):
                with contextlib.suppress(OSError):
                    if file.is_file() and f"renewed-{MARK}".encode() in file.read_bytes():
                        places[file] = subprocess.check_output(["stat", "-f", "-c", "%T", run.memory], text=True).strip()
            for file in run.dir.rglob("*"):
                with contextlib.suppress(OSError):
                    self.assertFalse(file.is_file() and f"renewed-{MARK}".encode() in file.read_bytes(), file)
        self.assertGreater(seen, 0)
        self.assertEqual({str(k.relative_to(run.memory)): v for k, v in places.items()} | {"keys/new": "tmpfs"},
                         {"keys/logins/github_app": "tmpfs", "keys/new": "tmpfs"})
        self.answered(run.end())

    def test_who_reads_at_that_moment_gets_a_whole_one(self):
        logins = rc.Logins(rc.Run(None), None)
        logins.run.keys, logins.inside = {"github_app": b"a" * 5000}, ["github_app"]
        logins.open(str(self.folder))
        seen, over = set(), threading.Event()

        def read():
            while not over.is_set():
                seen.add((self.folder / "logins/github_app").read_bytes())
        reader = threading.Thread(target=read)
        reader.start()
        wrote = [bytes([97 + n % 26]) * (3000 + n) for n in range(3000)]
        for login in wrote:
            logins.put("github_app", login)
        over.set()
        reader.join()
        self.assertGreater(len(seen), 5)
        self.assertLessEqual(seen, {b"a" * 5000, *wrote})

    def test_only_the_agent_of_this_run_can_open_them_and_only_to_read(self):
        run = self.start("sleep 3; echo done", "give x")
        mounts = json.loads(docker("inspect", "--format", "{{json .Mounts}}", run.agent()))
        self.assertEqual([m["RW"] for m in mounts if m["Destination"] == rc.LOGINS], [False], "also where the agent's user owns the files")
        self.assertEqual([str(p.relative_to(run.keys)) for p in sorted(run.keys.rglob("*"))], ["logins", "logins/github_app"])
        self.assertEqual(run.keys.stat().st_mode & 0o777, 0o700)
        self.answered(run.end())

    def test_an_agent_does_not_start_with_a_login_that_is_about_to_end(self):
        said = self.answered(self.start("cat /run/agent/keys/github_app | wc -c", "sleep 20; give 1234567", left=300).end())
        self.assertEqual(said, "7\n")
        # But if it cannot be renewed, the agent may not need it.
        run = self.start("echo done", "echo renew: no >&2; exit 1", left=-5).end()
        self.assertEqual(self.answered(run), "done\n")
        self.assertRegex(run.logged, "the login github_app has ended and is not renewed yet: ")

    def test_a_failed_renewal_is_tried_again_and_the_run_goes_on(self):
        change_seconds(self.scripts, 1800, 0, 2, 1)
        task = CHANGED + "changed; now | wc -c; sleep 6"
        for name, bad in {"refused": "echo 'renew: refused with status 503' >&2; exit 1", "no form": "echo '[1]'", "none": "give ''",
                          "no answer": "sleep 100", "too much": "head -c 9000000 /dev/zero", "silent": "exit 3"}.items():
            with self.subTest(name):
                run = self.start(task, f"if [ $count -lt 3 ]; then {bad}; else give 1234567; fi").end()
                self.assertEqual(self.answered(run), "7\n")
                self.assertNotIn("has ended", run.logged)
        run = self.start("sleep 12; echo done", "echo '##[x]renew: refused with status 503' >&2; exit 1", left=6).end()
        self.assertEqual(self.answered(run), "done\n")
        self.assertGreater(self.asked().count("github_app"), 3)
        said = [line for line in run.logged.splitlines() if "has ended" in line]
        self.assertEqual(sorted(said), [f"run-container: the login {n} has ended and is not renewed yet: ?x?renew: refused with status 503"
                                        for n in ("github_app", "store")])

    def test_called_wrongly_it_starts_nothing_and_leaves_the_keys(self):
        for listed in ("", "[]", '{"ends": 1}', json.dumps({"ends": 1, "container": ["not_there"], "outside": []})):
            with self.subTest(listed):
                (self.outside / "list").write_text(listed)
                run = base.Started(self, "true", f"--renew={self.outside}", script=(str(self.scripts / "run-container"),)).end()
                self.assertEqual(run.code, 2)
                self.assertIn("--renew: ", run.logged)
                self.assertTrue((run.keys / "claude").exists())
        disk = pathlib.Path(tempfile.mkdtemp(prefix="run-agent-test-", dir=base.ROOT if base.Keys.on_disk(base.ROOT) else pathlib.Path.home()))
        self.addCleanup(shutil.rmtree, disk)
        shutil.copytree(self.outside, disk, dirs_exist_ok=True)
        run = base.Started(self, "true", f"--renew={disk}", script=(str(self.scripts / "run-container"),)).end()
        self.assertEqual(run.code, 2)
        self.assertIn("in memory", run.logged)

    def test_folders_with_keys_are_apart_from_all_that_the_agent_gets(self):
        """Also by a link, and whichever is around the other. Nothing is started, opened or deleted."""
        given = self.folder / "given"
        shutil.copytree(HERE / "plugin", given / "in")
        (given / "in/task").write_text("true")
        (self.outside / "github-app").write_text(MARK)
        (self.outside / "github-app").chmod(0o600)
        (self.folder / "link").symlink_to(given)
        (self.folder / "deep").symlink_to(given / "in/deeper/k")
        for option in ("checkout", "plugin", "values", "image", "task"):
            for secret in ("renew", "keys"):
                for name, place, path in (("inside", given / "in/deeper/k", given / "in"), ("around", given / "in", given / "in/deeper"),
                                          ("the same", given / "in", given / "in"), ("by a link", given / "in/deeper/k", self.folder / "link/in"),
                                          ("itself a link", self.folder / "deep", given / "in")):
                    if option == "task":
                        if name not in ("around", "the same"):
                            continue  # a file has nothing in it
                        path = given / "in/task"
                    with self.subTest(option=option, secret=secret, name=name):
                        place.resolve().mkdir(parents=True, exist_ok=True)
                        place.chmod(0o700)
                        (self.outside / "list").write_text(json.dumps({"ends": time.time() + 3600, "container": [], "outside": ["store"]}))
                        run = base.Started(self, "true", f"--renew={self.outside}", f"--{secret}={place}", f"--{option}={path}",
                                           script=(str(self.scripts / "run-container"),)).end()
                        self.assertEqual(run.code, 2, run.logged)
                        self.assertIn("one is inside the other", run.logged)
                        self.assertNotIn("preparing", run.logged)
                        self.assertTrue((given / "in/task").exists() and place.exists())
                        self.assertEqual(subprocess.check_output(["getfacl", "--skip-base", "--absolute-names", place], text=True), "")
        for keys, renew in ((self.outside, self.outside), (self.outside / "keys", self.outside), (self.outside, self.outside / "keys")):
            with self.subTest(keys=keys.name, renew=renew.name):
                (self.outside / "keys").mkdir(exist_ok=True, mode=0o700)
                run = base.Started(self, "true", f"--renew={renew}", f"--keys={keys}", script=(str(self.scripts / "run-container"),)).end()
                self.assertEqual(run.code, 2)
                self.assertIn("--renew and --keys: one is inside the other", run.logged.replace("--keys and --renew", "--renew and --keys"))
                self.assertTrue((self.outside / "github-app").exists())


class Schedule(unittest.TestCase):
    """The times, on a clock of the test's own: a day in a moment."""

    def lowest(self, attempt, works, days=1):
        """The least that any login ever had left, and how many lines were logged. `attempt`: seconds one
        renewal takes; `works`: which do, by their number and the time since the start."""
        clock = start = 1_000_000.0
        with unittest.mock.patch.object(rc, "time") as fake, unittest.mock.patch.object(rc, "log") as log:
            fake.time.side_effect = fake.monotonic.side_effect = lambda: clock
            run = rc.Run(None)
            logins, asked, least, began = run.logins, 0, float("inf"), None
            logins.inside = ["a", "b"]
            logins.ends, logins.next = dict.fromkeys("abc", clock + 3600), dict.fromkeys("abc", 0.0)

            def ask(name):
                nonlocal began
                logins.name, logins.child, logins.until, began = name, "one", clock + rc.ATTEMPT, clock
            logins.ask, logins.stop = ask, lambda: setattr(logins, "child", None)
            run.ended = lambda child: clock - began >= attempt

            taken = logins.take

            def take():
                nonlocal asked
                asked += 1
                logins.child = unittest.mock.Mock(returncode=0 if works(asked, clock - start) else 1)
                logins.out, logins.errors = rc.Tail(), rc.Tail()
                logins.out.take(json.dumps({"ends": began + 3600, "login": "x"}).encode())
                taken()
            logins.take, logins.put = take, lambda name, data: None
            for _ in range(days * 24 * 3600):
                logins.step()
                least = min(least, *(ends - clock for ends in logins.ends.values()))
                clock += 1
        return least, log.call_count

    def test_each_login_has_ten_minutes_left_at_any_moment(self):
        for attempt, works in ((1, lambda n, t: True), (rc.ATTEMPT - 1, lambda n, t: True), (5, lambda n, t: n % 5 == 0), (60, lambda n, t: n % 3 == 0)):
            least, said = self.lowest(attempt, works)
            self.assertGreaterEqual(least, 600)
            self.assertEqual(said, 0)

    def test_the_log_says_once_each_time_that_one_has_ended(self):
        least, said = self.lowest(1, lambda n, t: False)
        self.assertLess(least, 0)
        self.assertEqual(said, 3)
        # Each of the three ends, is renewed late, and ends again.
        self.assertEqual(self.lowest(1, lambda n, t: 5400 < t < 6000)[1], 6)
        # However long it goes on, the log stays small.
        self.assertEqual(self.lowest(1, lambda n, t: t % 10800 < 600, days=2)[1], rc.MAX_ENDED)


class Hostile(Case):
    """An agent that does what it can to its logins. The property: what is put there, and when, does not
    depend on the agent, and the script outside pays nothing for what it does."""

    DOES = {
        "deletes, replaces, links, locks and closes them": """
            for at in /run/logins /run/agent/keys; do
              ( rm -rf $at/* $at; mv $at /tmp/x; ln -sfn /etc $at; ln -sf /etc/passwd $at/github_app; echo x >$at/github_app
                echo x >$at/new; chmod -R 0 $at; mkdir -p $at/github_app; mkfifo $at/github_app; mount -o remount,rw $at; umount -l $at )
            done >/dev/null 2>&1
            python3 -c '
import fcntl, time
f = open("/run/logins/github_app"); fcntl.flock(f, fcntl.LOCK_EX); time.sleep(100)' >/dev/null &""",
        "fills its memory": """
            head -c 180M /dev/zero >/run/agent/full""",
        "starts all the processes it may": """
            for n in $(seq 90); do sleep 60 >/dev/null & done 2>/dev/null""",
        "stops and kills all it can": """
            for n in $(seq 100); do kill -STOP $(pgrep -u 1000 -v -f claude) ; kill -9 $(pgrep -x cat); sleep 0.02; done >/dev/null 2>&1 &
            """,
    }

    def test_the_new_login_comes_whatever_it_does(self):
        for name, does in self.DOES.items():
            with self.subTest(name):
                self.untouched = {p: p.read_bytes() for p in self.scripts.rglob("*") if p.is_file()}
                task = "mkfifo /tmp/none; exec 8<>/tmp/none\n" + does + """
                    while read -r now </run/logins/github_app; [ "$now" != 1234567 ]; do read -t 0.2 <&8; done  # starts no process
                    echo ${#now}"""
                run = self.start(task, "give 1234567", left=1812, limit=60, memory="300m", processes=100)
                most = base.Hostile.memory(self, run)
                run.end()
                self.assertEqual(self.answered(run), "7\n")
                self.assertLess(most, 200)
                self.assertEqual({p: p.read_bytes() for p in self.scripts.rglob("*") if p.is_file()}, self.untouched)
                self.assertEqual(sorted(p.name for p in self.outside.iterdir()), ["asked", "how", "list"])
                self.nothing_left(run)

    def test_it_ends_in_time_while_a_renewal_hangs_and_the_agent_floods(self):
        run = self.start("while :; do echo ::error::x; done >&2", "sleep 100", limit=8)
        self.assertLess(base.Hostile.memory(self, run), 200)
        self.failed(run.end(), rc.TIME_LIMIT)
        self.nothing_left(run)


class Whole(Case):
    """`prepare`, `run-container` and `renew` as they are, against stand-ins for Google and GitHub."""

    def setUp(self):
        super().setUp()
        self.world = w = standins.World()
        self.addCleanup(w.close)
        shutil.copytree(base.ROOT / "images", w.folder / "images")
        environment = {"GITHUB_TOKEN": standins.mark("run"), "ACTIONS_RUNTIME_TOKEN": standins.mark("runtime")}
        ran = w.prepare(container=self.folder / "container", outside=self.folder / "o", environment=environment)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.environment = w.env

    def go(self, task, left, slow=None, **options):
        """A run with what `prepare` left, as if its logins were older."""
        w = self.world
        plan = json.loads((w.outside / "renew").read_text())
        (w.outside / "renew").write_text(json.dumps(plan | {"ends": time.time() + left}))
        if slow:
            (w.scripts / "stores/gcp").write_text(f"#!/bin/sh\n{slow}\n")
        return base.Started(self, task, f"--renew={w.outside}", f"--keys={w.container}/keys", script=(str(w.scripts / "run-container"),),
                            env={**self.environment, "HOME": os.environ["HOME"], "PATH": os.environ["PATH"]}, **options)

    def test_what_renews_cannot_be_seen_from_inside(self):
        w = self.world
        first = [hashlib.sha256((w.container / "keys" / name).read_bytes()).hexdigest() for name in ("github_app", "gcp_service_account")]
        task = f"""
            while sha256sum /run/logins/* | grep -q -e {first[0]} -e {first[1]}; do sleep 0.1; done
            sleep 3  # for the third, outside
            {{ env; cat /proc/[0-9]*/environ /proc/[0-9]*/cmdline /proc/self/mountinfo; }} 2>/dev/null >/tmp/all
            find / -xdev -type f -size -200k -not -path '/proc/*' -not -path '/sys/*' -not -path '/usr/*' -not -path '/opt/*' -print0 2>/dev/null | xargs -0 cat 2>/dev/null >>/tmp/all
            find /run /tmp /home /checkout -type f -not -path /tmp/all -print0 2>/dev/null | xargs -0 cat 2>/dev/null >>/tmp/all
            find / -name github-app 2>/dev/null
            touch /tmp/look; until [ -e /tmp/go ]; do sleep 0.1; done; echo looked"""
        run = self.go(task, left=1815)
        name = run.agent()
        until(lambda: docker("exec", name, "ls", "/tmp/look"))
        all_of_it = subprocess.run(["docker", "exec", name, "cat", "/tmp/all"], capture_output=True, check=True).stdout
        docker("exec", name, "touch", "/tmp/go")
        self.assertEqual(self.answered(run.end()), "looked\n")
        inside = [list(w.github_logins)[-1], [k for k, v in w.logins.items() if v.endswith("-run")][-1]]
        self.assertEqual((len(w.github_logins), len(inside)), (2, 2))
        for login in inside:
            self.assertIn(login.encode(), all_of_it, "the look finds what is there")
        outside = [w.ask, w.address, "ACTIONS_ID_TOKEN", *w.notes, *w.runs, *(k for k, v in w.logins.items() if v == "agent-helper"),
                   "PRIVATE KEY", *(line for line in w.app_file.read_text().splitlines() if "-----" not in line),
                   self.environment["GITHUB_TOKEN"], self.environment["ACTIONS_RUNTIME_TOKEN"]]
        self.assertGreater(len(w.notes), 2)
        for secret in outside:
            self.assertNotIn(secret.encode(), all_of_it)
        self.assertNotEqual((w.outside / "login").read_text(), next(iter(w.logins)), "the login outside is a new one too")
        self.assertEqual(list(w.github_logins.values())[0], list(w.github_logins.values())[1])

    def test_nothing_is_left_when_it_ends_in_the_middle_of_a_renewal(self):
        w = self.world
        mark = f"40.{os.getpid()}"
        ends = {"success": ("sleep 2; echo done", None, 0), "failure": ("sleep 2; exit 1", None, 14), "time limit": ("sleep 99", None, 13),
                "SIGINT": ("sleep 99", signal.SIGINT, 130), "SIGTERM": ("sleep 99", signal.SIGTERM, 143), "SIGKILL": ("sleep 99", signal.SIGKILL, -9)}
        saved = {p.name: p.read_bytes() for p in (w.container / "keys").iterdir()}
        for name, (task, number, code) in ends.items():
            with self.subTest(name):
                keys = w.container / "keys"
                keys.mkdir(mode=0o700, exist_ok=True)
                for file, data in saved.items():
                    (keys / file).write_bytes(data)
                run = self.go(task, left=1500, slow=f"sleep {mark}", limit=5 if name == "time limit" else 60)
                container = run.agent()

                def running():
                    return subprocess.run(["pgrep", "-f", f"sleep {mark}|{w.scripts}/renew"], capture_output=True).returncode == 0
                until(running)
                began = time.monotonic()
                if number:
                    run.process.send_signal(number)
                self.assertEqual(run.end().code, code, run.logged)
                if number:
                    self.assertLess(time.monotonic() - began, 30, "it waits for the renewal, or for the agent")
                if number == signal.SIGKILL:  # nobody waited for them
                    until(lambda: not running(), 5)
                    until(lambda: docker("ps", "--all", "--quiet", "--filter", f"name={container}") == "", 15)
                    docker("network", "rm", container)
                else:
                    self.assertFalse(running())
                    self.assertFalse(keys.exists())
                    self.assertEqual(docker("ps", "--all", "--quiet", "--filter", f"name={container}"), "")
                    self.assertEqual(docker("network", "ls", "--quiet", "--filter", f"name={container}"), "")
                self.assertEqual(sorted(p.name for p in w.outside.iterdir()), ["github-app", "login", "renew"])


if __name__ == "__main__":
    unittest.main()
