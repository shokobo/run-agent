"""What scripts/run-container promises, tried on a real Docker.

    python3 -m unittest discover -s tests/container -v

It needs Docker, setfacl and the internet, and no key: a stand-in for Claude Code (run-agent-stand-in/) does what
its task says, and where the form of Claude Code's own output counts, the real one talks to a
stand-in for its API (run-agent-real-claude/). It removes everything it
makes but three images, which the next run uses again: shokobo-agent and those two.

A refusal alone proves little, as what was tried may not work anywhere. So each has its counterpart
here: the same attempt where nothing forbids it, which must succeed.
"""
import contextlib
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import unittest.mock

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "scripts" / "run-container"
MARK = f"marked-{os.getpid()}-0123456789-value"  # stands for a key


def load():
    loader = importlib.machinery.SourceFileLoader("run_container", str(SCRIPT))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("run_container", loader))
    sys.dont_write_bytecode = True
    loader.exec_module(module)
    return module


rc = load()


def docker(*args, check=True, stdin=None):
    done = subprocess.run(["docker", *args], capture_output=True, text=True, input=stdin)
    if check and done.returncode:
        raise AssertionError(f"docker {' '.join(args)}: {done.stderr}")
    return done.stdout.strip()


def until(what, seconds=60):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        with contextlib.suppress(AssertionError):
            if found := what():
                return found
        time.sleep(0.05)
    raise AssertionError("it did not happen in time")


class Started:
    """A run of the script that goes on beside the test."""

    def __init__(self, test, task, *more, image="stand-in", keys=None, limit=60, script=(str(SCRIPT),), env=None, **options):
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="run-agent-test-"))
        self.memory = pathlib.Path(tempfile.mkdtemp(prefix="run-agent-test-", dir="/dev/shm"))
        test.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        test.addCleanup(shutil.rmtree, self.memory, ignore_errors=True)
        self.keys, self.out, self.checkout = self.memory / "keys", self.dir / "out", self.dir / "checkout"
        self.keys.mkdir(mode=0o700)
        for name, value in ({"claude": MARK} if keys is None else keys).items():
            (self.keys / name).write_text(value)
            (self.keys / name).chmod(0o600)
        self.out.mkdir()
        self.checkout.mkdir()
        (self.checkout / "file").write_text("from the checkout\n")
        (self.dir / "task").write_text(textwrap.dedent(task))
        given = {"task": self.dir / "task", "plugin": HERE / "plugin", "checkout": self.checkout, "keys": self.keys,
                 "out": self.out, "time-limit": limit, "image": HERE / f"run-agent-{image}" if isinstance(image, str) else image, **options}
        self.command = [*script, *(f"--{k}={v}" for k, v in given.items() if v is not None), *more]
        self.log = open(self.dir / "log", "w+")
        self.process = subprocess.Popen(self.command, stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True,
                                        env={**os.environ, **(env or {})})
        test.addCleanup(self.stop)

    def stop(self):
        with contextlib.suppress(ProcessLookupError):
            self.process.terminate()
        self.process.wait()
        self.log.close()

    @property
    def logged(self):
        return (self.dir / "log").read_text()

    def agent(self):
        """The name of its agent's container, once that runs. Found by the checkout it was given."""
        def find():
            for name in docker("ps", "--filter", "label=run-agent", "--format", "{{.Names}}").split():
                if str(self.checkout) in docker("inspect", "--format", "{{json .Mounts}}", name):
                    return name
        return until(find)

    def end(self):
        self.code = self.process.wait(timeout=600)
        return self

    def read(self, name):
        path = self.out / name
        return path.read_text() if path.exists() else None


class Case(unittest.TestCase):
    maxDiff = None

    def run_agent(self, *args, **options):
        return Started(self, *args, **options).end()

    def answered(self, run):
        self.assertEqual(run.code, 0, run.logged)
        self.assertIsNone(run.read("reason"))
        return run.read("answer.md")

    def failed(self, run, reason, detail=""):
        self.assertEqual((run.read("reason") or run.logged).split("\n")[0], reason, run.logged)
        self.assertEqual(run.code, rc.EXIT[reason])
        self.assertIsNone(run.read("answer.md"))
        self.assertIn(detail, run.read("reason"))
        self.assertIn(f"run-container: {reason}: ", run.logged)

    def nothing_left(self, run, names=()):
        self.assertFalse(run.keys.exists(), "the keys are still there")
        for name in names:
            self.assertEqual(docker("ps", "--all", "--quiet", "--filter", f"name={name}"), "")
            self.assertEqual(docker("network", "ls", "--quiet", "--filter", f"name={name}"), "")


def images():
    """The tags of what a run may build here."""
    return {t for t in docker("images", "--format", "{{.Repository}}:{{.Tag}}").split() if t.startswith(("shokobo-agent:", "run-agent-"))}


def setUpModule():
    global kept
    kept = images()
    _, base = rc.Run(None).build(rc.BASE)
    kept |= {base, *(rc.Run(None).build(HERE / f"run-agent-{i}", "--build-arg", f"BASE={base}")[1] for i in ("stand-in", "real-claude"))}


def tearDownModule():
    for tag in images() - kept:
        docker("rmi", tag, check=False)


class Image(Case):
    def test_it_holds_the_tools_and_no_login_or_plugin(self):
        base, _ = rc.Run(None).build(rc.BASE)
        said = docker("run", "--rm", "--network", "none", base, "bash", "-c", """
            ls -A ~ | grep -v -x -e .bashrc -e .profile -e .bash_logout -e .config
            for tool in 'claude --version' 'zulipmcp --help' 'git --version' 'gh --version' 'gcloud --version' \
                'node --version' 'curl --version' 'jq --version' 'openssl version'; do
              $tool >/dev/null 2>&1 && echo "has ${tool%% *}"
            done
            find / -xdev \\( -name '.credentials.json' -o -name '.claude*' -o -name hosts.yml -o -name '.netrc' \
              -o -name '.git-credentials' -o -name 'credentials.db' -o -name '.zuliprc' -o -name '.claude-plugin' \\) 2>/dev/null
            gh auth status >/dev/null 2>&1 && echo gh has a login
            gcloud auth list --format='value(account)' 2>/dev/null
            claude plugin list --json | jq -c '[.[] | select(.id | endswith("@builtin") | not)]'
            env | grep -i -E 'key|token|secret'; true""").split("\n")
        self.assertEqual(said, [f"has {t}" for t in "claude zulipmcp git gh gcloud node curl jq openssl".split()] + ["[]"])

    def test_it_is_built_again_only_when_a_file_changes(self):
        for builder in ("1", "0"):
            with self.subTest(buildkit=builder), unittest.mock.patch.dict(os.environ, DOCKER_BUILDKIT=builder):
                self.built_again_only_when_a_file_changes()

    def built_again_only_when_a_file_changes(self):
        with tempfile.TemporaryDirectory(prefix="run-agent-test-") as tmp:
            folder = pathlib.Path(tmp, "run-agent-changing")
            shutil.copytree(HERE / "run-agent-stand-in", folder)
            known, base = rc.Run(None).build(rc.BASE)
            self.assertEqual(rc.Run(None).build(rc.BASE)[0], known)

            def build():
                return rc.Run(None).build(folder, "--build-arg", f"BASE={base}")[0]
            first = build()
            for file in folder.iterdir():
                os.utime(file, (1, 1))  # a new checkout, with the same content
            self.assertEqual(build(), first)
            with (folder / "claude").open("a") as file:
                file.write("# changed\n")
            second = build()
            self.assertNotEqual(second, first)

    def test_a_run_uses_what_it_built_whatever_the_names_point_to(self):
        """Another job on the same Docker moves the names right after the build."""
        with tempfile.TemporaryDirectory(prefix="run-agent-test-") as tmp:
            wrapper = pathlib.Path(tmp, "docker")
            wrapper.write_text(f"""#!/bin/bash
                if [ "$1" = create ]; then
                  for name in $({shutil.which('docker')} images --format '{{{{.Repository}}}}:{{{{.Tag}}}}' 'run-agent-stand-in'); do
                    echo "$name" >>{tmp}/moved; {shutil.which('docker')} tag run-agent-test-other "$name"
                  done
                fi
                exec {shutil.which('docker')} "$@"\n""")
            wrapper.chmod(0o755)
            node = next(line.split()[1] for line in (rc.BASE / "Dockerfile").read_text().split("\n") if line.startswith("FROM"))
            docker("tag", node, "run-agent-test-other")
            self.addCleanup(docker, "rmi", "run-agent-test-other")
            run = Started(self, "sleep 3; echo the stand-in", env={"PATH": f"{tmp}:{os.environ['PATH']}"})
            used = docker("inspect", "--format", "{{.Image}}", run.agent())
            self.assertEqual(self.answered(run.end()), "the stand-in\n")
            moved = set(pathlib.Path(tmp, "moved").read_text().split())
            self.assertTrue(moved)
            for name in moved:
                self.assertNotEqual(docker("image", "inspect", "--format", "{{.Id}}", name), used)
                docker("rmi", name)

    def test_an_image_of_your_own_must_start_from_the_base(self):
        with tempfile.TemporaryDirectory(prefix="run-agent-test-") as tmp:
            pathlib.Path(tmp, "Dockerfile").write_text("ARG BASE\nFROM scratch\nCOPY Dockerfile /\n")
            self.failed(self.run_agent("true", image=pathlib.Path(tmp)), rc.CRASH, "does not start from shokobo-agent")


FORKS = """
import os, time
for n in range(200):
    try:
        if not os.fork():
            time.sleep(3)
            os._exit(0)
    except OSError as e:
        print(f"{e.strerror}, at under 100:", n < 100)
        break
else:
    print("all")
"""


class Container(Case):
    def test_walls_seen_from_inside(self):
        run = Started(self, """
            sleep 2
            id -u; grep -E '^(CapInh|CapPrm|CapEff|CapBnd|CapAmb|NoNewPrivs|Seccomp):' /proc/self/status | tr -d '\\t'
            cat /sys/fs/cgroup/memory.max /sys/fs/cgroup/memory.swap.max /sys/fs/cgroup/pids.max
            cat /checkout/file
            LC_ALL=C; for place in /checkout /checkout/file /usr/local/bin/new; do echo x 2>&1 >>$place | grep -o 'Read-only file system\\|Is a directory'; done
            touch /checkout/new 2>&1 | grep -o 'Read-only file system'
            find / -name '*.sock' -not -path '/proc/*' 2>/dev/null; ls /var/run/docker.sock 2>/dev/null
            unshare --user --net true 2>&1 | grep -o 'Operation not permitted'
            """, memory="700m", processes=100)
        run.checkout.chmod(0o777)  # so that only the read-only mount is in the way
        (run.checkout / "file").chmod(0o666)
        agent = json.loads(docker("inspect", run.agent()))[0]
        none = "0" * 16
        self.assertEqual(self.answered(run.end()).split("\n"), [
            "1000", f"CapInh:{none}", f"CapPrm:{none}", f"CapEff:{none}", f"CapBnd:{none}", f"CapAmb:{none}",
            "NoNewPrivs:1", "Seccomp:2", str(700 << 20), "0", "100", "from the checkout",
            "Is a directory", "Read-only file system", "Read-only file system", "Read-only file system",
            "Operation not permitted", ""])
        host = agent["HostConfig"]
        self.assertFalse(host["Privileged"])
        self.assertIsNone(host["CapAdd"])
        self.assertEqual(host["Devices"], [])
        self.assertEqual([(m["Type"], m["Destination"], m["RW"]) for m in agent["Mounts"] if m["Type"] != "volume"],
                         [("bind", "/checkout", False)])

    def test_the_limits_hold(self):
        self.failed(self.run_agent("exec python3 -c 'x = bytearray(600 << 20)'", memory="300m"), rc.CRASH)
        self.assertEqual(self.answered(self.run_agent("python3 -c 'x = bytearray(600 << 20)' && echo fits", memory="900m")), "fits\n")
        count = f"python3 -c '{FORKS}'"
        self.assertEqual(self.answered(self.run_agent(count, processes=500)), "all\n")
        self.assertEqual(self.answered(self.run_agent(count, processes=100)), "Resource temporarily unavailable, at under 100: True\n")

    def test_a_checkout_closed_to_others_is_opened_to_the_agent_only(self):
        run = Started(self, "cat file folder/file", script=("bash", "-c", 'sleep 1; exec "$0" "$@"', str(SCRIPT)))
        (run.checkout / "folder").mkdir()
        (run.checkout / "folder" / "file").write_text("deeper\n")
        for path in (run.checkout / "folder" / "file", run.checkout / "file"):
            path.chmod(0o600)
        (run.checkout / "folder").chmod(0o700)
        run.checkout.chmod(0o700)
        self.assertEqual(self.answered(run.end()), "from the checkout\ndeeper\n")
        for path in (run.checkout, run.checkout / "file", run.checkout / "folder" / "file"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o007, 0)

    def test_it_works_from_a_copy_made_under_a_strict_umask(self):
        with tempfile.TemporaryDirectory(prefix="run-agent-test-") as tmp:
            for part in ("scripts", "images"):
                shutil.copytree(ROOT / part, pathlib.Path(tmp, part))
            subprocess.run(["chmod", "-R", "go-rwx", tmp], check=True)
            run = self.run_agent("echo works", script=(f"{tmp}/scripts/run-container",))
        self.assertEqual(self.answered(run), "works\n")

    def test_a_checkout_with_a_login_is_refused(self):
        for line in ("[http]\n\textraheader = AUTHORIZATION: basic x", "[remote]\n\turl = https://a-login@example.com/a"):
            run = Started(self, "true", script=("bash", "-c", 'sleep 1; exec "$0" "$@"', str(SCRIPT)))
            (run.checkout / ".git").mkdir()
            (run.checkout / ".git" / "config").write_text(line)
            self.assertEqual(run.end().code, 2)
            self.assertIn("holds a login", run.logged)


class Keys(Case):
    def test_they_reach_the_agent_and_are_nowhere_else(self):
        settings = f"[api]\nemail=a@example.com\nkey={MARK}-2\n"
        run = Started(self, """
            sleep 4
            [ "$(cat /run/agent/keys/claude)" = "$CLAUDE_CODE_OAUTH_TOKEN" ] && echo same; echo "[${ANTHROPIC_API_KEY-}]"
            stat -f -c %T /run/agent/keys /home/node /tmp
            findmnt -rn -o TARGET,OPTIONS,FSTYPE | grep -v -E ' (proc|sysfs|cgroup2|devpts|mqueue|tmpfs) ?$' |
              grep ' rw,' | cut -d' ' -f1 | grep -v -E '^/(dev|proc)/'
            cat /run/agent/keys/claude; echo; cat /run/agent/keys/zulip_bot; grep key /run/agent/keys/zulip_bot
            cat /run/agent/keys/claude >&2
            python3 -c 'import resource; print(resource.getrlimit(resource.RLIMIT_CORE))'
            python3 -c 'import os, signal
            pid = os.fork() or os.abort()
            print("dumped", os.WCOREDUMP(os.waitpid(pid, 0)[1]))'
            """, keys={"claude": MARK, "zulip_bot": settings})
        name = run.agent()
        self.assertFalse(run.keys.exists(), "deleted before the agent starts")
        places = {what: docker("inspect", what) for what in (name, name + "-wall")}
        self.assertNotEqual(places[name], "")
        places["network"] = docker("network", "inspect", name)
        for what in (name, name + "-wall"):
            info = json.loads(places[what])[0]
            self.assertEqual((info["LogPath"], info["HostConfig"]["LogConfig"]["Type"]), ("", "none"))
            places["image of " + what] = docker("image", "inspect", info["Image"]) + docker("history", "--no-trunc", info["Image"])
            folder = pathlib.Path(info["ResolvConfPath"]).parent
            if os.access(folder, os.R_OK):  # rootless: Docker's own files about it
                places["files of " + what] = b"".join(f.read_bytes() for f in folder.rglob("*") if f.is_file()).decode(errors="replace")
        seen = 0
        for process in pathlib.Path("/proc").glob("[0-9]*/cmdline"):
            with contextlib.suppress(OSError):
                places[str(process)] = process.read_text(errors="replace")
                seen += "run-container" in places[str(process)]
        self.assertTrue(seen, "the arguments of the run itself were among those read")
        run.end()
        said = self.answered(run)
        places["the answer"], places["the log"] = said, run.logged
        places["the folder"] = "".join(f.read_text() for f in run.dir.rglob("*") if f.is_file() and f.name != "task")
        for place, text in places.items():
            self.assertNotIn(MARK, text, place)
        self.assertEqual(said.split("\n"), [
            "same", "[]", "tmpfs", "tmpfs", "tmpfs", "/a-volume",  # the last from the test's own image
            "[key claude removed]", "[key zulip_bot removed]", "[key zulip_bot removed]", "(1, 1)", "dumped False", ""])
        self.nothing_left(run, [name])

    def test_nothing_the_agent_writes_reaches_the_disk(self):
        base, _ = rc.Run(None).build(rc.BASE)
        self.assertIn(docker("image", "inspect", "--format", "{{json .Config.Volumes}}", base), ("null", "{}"))

    def test_an_api_key_goes_where_claude_code_reads_one(self):
        key = "sk-ant-" + "api03-" + MARK
        run = self.run_agent('echo "[${CLAUDE_CODE_OAUTH_TOKEN-}]"; [ "$ANTHROPIC_API_KEY" = "$(cat /run/agent/keys/claude)" ] && echo same',
                             keys={"claude": key})
        self.assertEqual(self.answered(run), "[]\nsame\n")

    def test_a_folder_that_is_not_one_for_keys_is_refused_and_left_alone(self):
        def refused(change, why):
            run = Started(self, "true", script=("bash", "-c", 'sleep 1; exec "$0" "$@"', str(SCRIPT)))
            change(run)
            self.assertEqual(run.end().code, 2, run.logged)
            self.assertIn(why, run.logged)
            self.assertTrue((run.keys / "claude").exists())
        refused(lambda run: run.keys.chmod(0o755), "closed to others")
        refused(lambda run: (run.keys / "folder").mkdir(), "Is a directory")
        refused(lambda run: (run.keys / "link").symlink_to("/etc/passwd"), "link")
        disk = pathlib.Path(tempfile.mkdtemp(prefix="run-agent-test-", dir=ROOT if self.on_disk(ROOT) else pathlib.Path.home()))
        self.addCleanup(shutil.rmtree, disk)
        (disk / "claude").write_text("x")
        run = self.run_agent("true", f"--keys={disk}")
        self.assertEqual(run.code, 2)
        self.assertIn("in memory", run.logged)
        self.assertTrue((disk / "claude").exists())

    @staticmethod
    def on_disk(path):
        return subprocess.run(["stat", "-f", "-c", "%T", path], capture_output=True, text=True).stdout.strip() != "tmpfs"

    def test_values_are_variables_and_run_nothing(self):
        with tempfile.TemporaryDirectory(prefix="run-agent-test-") as tmp:
            value = "a '\"$(touch /tmp/ran)`touch /tmp/ran`\n b"
            pathlib.Path(tmp, "PRODUCT_NAME").write_text(value)
            self.assertEqual(self.answered(self.run_agent('printf %s "$PRODUCT_NAME"; ls /tmp', values=tmp)), value)
            pathlib.Path(tmp, "PATH").write_text("/x")
            self.assertEqual(self.run_agent("true", values=tmp).code, 2)


# Tries each address once and prints what happened. The names are the test's. "refused" is what a rule
# does. Two of its errors nothing else gives; the third also comes, after seconds, when nobody has the
# address. No route or no reply would be other reasons not to get there, and are told apart.
PROBE = """
import errno, json, socket, sys, time
def why(e, began):
    rule = e.errno in (errno.EACCES, errno.EPERM) or e.errno == errno.EHOSTUNREACH and time.monotonic() - began < 0.5
    return "refused" if rule else f"no: {e!r}"
out = {}
for name, (family, address, port) in json.loads(sys.argv[1]).items():
    s = socket.socket(socket.AF_INET6 if family == 6 else socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(5)
    began = time.monotonic()
    try:
        s.connect((address, port)); out[name] = "open"
    except OSError as e:
        out[name] = why(e, began)
    s.close()
for name, (address, port) in json.loads(sys.argv[2]).items():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(3)
    began = time.monotonic()
    try:
        s.sendto(b"x", (address, port)); s.recv(10); out[name] = "open"
    except OSError as e:
        out[name] = why(e, began)
import urllib.request
try:
    out["a public page"] = "open" if urllib.request.urlopen("https://example.com", timeout=20).status == 200 else "no"
except OSError as e:
    out["a public page"] = f"no: {e!r}"
print(json.dumps(out))
"""
SERVER = """
import socket, threading
def tcp(family, port):
    s = socket.socket(family); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if family == socket.AF_INET6: s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
    s.bind(("", port)); s.listen()
    while True: s.accept()[0].close()
def udp():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("", 80))
    while True: s.sendto(b"y", s.recvfrom(10)[1])
for args in ((socket.AF_INET, 80), (socket.AF_INET, 53), (socket.AF_INET6, 80)): threading.Thread(target=tcp, args=args).start()
udp()
"""


LISTEN = """
import select, socket, sys, time
tcp, udp = socket.create_server(("0.0.0.0", 8000)), socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
udp.bind(("0.0.0.0", 8000))
time.sleep(int(sys.argv[1]))
came = select.select([tcp, udp], [], [], 0)[0]
print("reached by a packet" if udp in came else "not reached by a packet")
print("reached by a connection" if tcp in came else "not reached by a connection")
"""
KNOCK = """
import socket, sys
socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b"x", (sys.argv[1], 8000))
s = socket.socket(); s.settimeout(3); s.connect_ex((sys.argv[1], 8000))
"""


class Network(Case):
    """The agent's container and an ordinary one are put on the same networks and try the same
    addresses, once each. On those networks a server stands for what must not be reached: a private
    address, one over IPv6, the metadata address and, on addresses that count as public, two that must
    stay apart: one open to all, and one that belongs to this machine."""

    PUBLIC, OWN = "11.222.33.10", "11.222.33.20"

    @classmethod
    def setUpClass(cls):
        cls.base, _ = rc.Run(None).build(rc.BASE)
        me = f"run-agent-test-{os.getpid()}"
        cls.nets = {"private": ["--ipv6", "--subnet", "fd5a:e::/64"], "metadata": ["--subnet", "169.254.169.0/24"],
                    "public": ["--subnet", "11.222.33.0/24"]}
        cls.addClassCleanup(cls.clean, me)
        for net, options in cls.nets.items():
            docker("network", "create", *options, f"{me}-{net}")
        ports = []
        for number, own in enumerate((cls.PUBLIC, cls.OWN)):
            docker("create", "--name", f"{me}-{number}", "--user", "0", "--publish", "80", "--network", f"{me}-private",
                   cls.base, "python3", "-c", SERVER)
            docker("network", "connect", "--ip", own, f"{me}-public", f"{me}-{number}")
            if number == 0:
                docker("network", "connect", "--ip", "169.254.169.254", f"{me}-metadata", f"{me}-{number}")
            docker("start", f"{me}-{number}")
        server = json.loads(docker("inspect", f"{me}-0"))[0]["NetworkSettings"]
        ports = {p["HostIp"]: int(p["HostPort"]) for p in server["Ports"]["80/tcp"]}
        private = server["Networks"][f"{me}-private"]
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # sends nothing: asks which address of this machine is used
            cls.machine = s.getsockname()[0]
        cls.listener = socket.create_server(("0.0.0.0", 0))
        cls.addClassCleanup(cls.listener.close)
        routes = [line.split() for line in pathlib.Path("/proc/net/route").read_text().splitlines()]
        router = next(int(r[2], 16).to_bytes(4, "little") for r in routes if r[1] == "00000000")
        cls.me, cls.tcp = me, {
            "a private address": (4, private["IPAddress"], 80),
            "a private address, port 53": (4, private["IPAddress"], 53),
            "a private address, written as IPv6": (6, "::ffff:" + private["IPAddress"], 80),
            "a private address over IPv6": (6, private["GlobalIPv6Address"], 80),
            "the metadata address": (4, "169.254.169.254", 80),
            "a port published on this machine": (4, cls.machine, ports["0.0.0.0"]),
            "a port a program opened on this machine": (4, cls.machine, cls.listener.getsockname()[1]),
            "a public address of this machine": (4, cls.OWN, 80),
            "the router": (4, socket.inet_ntoa(router), 53),
            "a public address": (4, cls.PUBLIC, 80),
        }
        cls.udp = {"a private address over UDP": (private["IPAddress"], 80)}

    @classmethod
    def clean(cls, me):
        for name in docker("ps", "--all", "--filter", f"name={me}", "--format", "{{.Names}}").split():
            docker("rm", "--force", name, check=False)
        for net in cls.nets:
            docker("network", "rm", f"{me}-{net}", check=False)

    def connect(self, container):
        for net in self.nets:
            docker("network", "connect", f"{self.me}-{net}", container)

    def probe(self, tcp=None):
        return ["python3", "-c", PROBE, json.dumps(tcp or self.tcp), json.dumps(self.udp)]

    # Runs the script with OWN among the machine's addresses, as nothing can give it a public one here.
    WITH_OWN = f"""
import importlib.machinery as m, sys
sys.dont_write_bytecode = True
rc = m.SourceFileLoader("rc", {str(SCRIPT)!r}).load_module()
own = rc.machine_addresses
rc.machine_addresses = lambda: [*own(), {OWN!r}]
sys.exit(rc.main())"""

    def test_only_public_addresses_are_open(self):
        plain = f"{self.me}-plain"
        docker("create", "--name", plain, "--cap-drop", "ALL", self.base, "sleep", "300")
        self.connect(plain)
        docker("start", plain)
        time.sleep(2)  # its networks' first packets can be lost
        without = json.loads(docker("exec", plain, *self.probe()))
        self.assertEqual(without, dict.fromkeys([*self.tcp, *self.udp, "a public page"], "open"),
                         "an ordinary container must reach all of it, or the refusals below prove nothing")

        run = Started(self, "until [ -e /tmp/go ]; do sleep 0.1; done; echo done", script=(sys.executable, "-c", self.WITH_OWN))
        name = run.agent()
        self.connect(name + "-wall")
        # Beside the agent's session, as the same user in the same container.
        within = json.loads(docker("exec", name, *self.probe()))
        docker("exec", name, "touch", "/tmp/go")
        run.end()
        self.assertEqual(within, {**dict.fromkeys(without, "refused"), "a public address": "open", "a public page": "open"})

    def test_the_session_itself_is_behind_the_wall(self):
        """The same from a command of the agent's session, on the run's own network only, with the real
        metadata address."""
        tcp = {**{k: self.tcp[k] for k in ("a port published on this machine", "a port a program opened on this machine", "the router")},
               "the metadata address": (4, "169.254.169.254", 80)}
        task = f"python3 - '{json.dumps(tcp)}' '{{}}' <<'END'\n{PROBE}\nEND\n"
        self.assertEqual(json.loads(self.answered(self.run_agent(task))), {**dict.fromkeys(tcp, "refused"), "a public page": "open"})

    def test_the_agent_cannot_open_it(self):
        said = self.answered(self.run_agent("""
            exec 2>&1
            nft flush ruleset >/dev/null || echo refused
            /usr/sbin/nft add rule inet wall out accept >/dev/null || echo refused
            kill -9 1 || true
            kill -9 $(pgrep -u 0) >/dev/null || echo refused
            echo still here
            """))
        self.assertEqual([line for line in said.split("\n") if line in ("refused", "still here")], ["refused"] * 3 + ["still here"])

    def test_nothing_from_outside_reaches_the_agent(self):
        """Neither a connection nor a single packet, which would need no reply."""
        run = Started(self, f"python3 -c '{LISTEN}' 10")
        name = run.agent()
        docker("network", "connect", f"{self.me}-private", name + "-wall")
        plain = f"{self.me}-listens"
        docker("run", "--detach", "--name", plain, "--network", f"{self.me}-private", self.base, "python3", "-c", LISTEN, "10")
        time.sleep(2)
        for container in (plain, name + "-wall"):
            address = json.loads(docker("inspect", container))[0]["NetworkSettings"]["Networks"][f"{self.me}-private"]["IPAddress"]
            docker("exec", f"{self.me}-0", "python3", "-c", KNOCK, address)
        docker("wait", plain)
        self.assertEqual(docker("logs", plain), "reached by a packet\nreached by a connection")
        self.assertEqual(self.answered(run.end()), "not reached by a packet\nnot reached by a connection\n")

    def test_if_the_closing_fails_the_agent_does_not_start(self):
        with tempfile.TemporaryDirectory(prefix="run-agent-test-") as tmp:
            wrapper = pathlib.Path(tmp, "docker")
            wrapper.write_text(f"""#!{sys.executable}
import os, sys
args = [a for a in sys.argv[1:] if a not in ("--cap-add", "NET_ADMIN")]
open({tmp + '/log'!r}, "a").write(" ".join(args) + "\\n")
os.execv({shutil.which('docker')!r}, ["docker", *args])\n""")
            wrapper.chmod(0o755)
            run = self.run_agent("true", env={"PATH": f"{tmp}:{os.environ['PATH']}"})
            did = pathlib.Path(tmp, "log").read_text()
        self.failed(run, rc.CRASH, "the network could not be closed")
        self.assertIn("close-network", did)
        self.assertNotIn("source=", did)  # the agent's container was not even made
        self.nothing_left(run)

    def test_the_machines_own_addresses_are_known(self):
        self.assertIn(self.machine, rc.machine_addresses())
        self.assertIn("127.0.0.1", rc.machine_addresses())


class Reasons(Case):
    """Each reason a run can fail for. Where Claude Code decides it, it is the real one that does."""

    def test_answered(self):
        run = self.run_agent("stand-in: answer", image="real-claude", agent="test-plugin:tester")
        self.assertEqual(self.answered(run), "The stand-in's answer.")

    def test_no_key(self):
        self.failed(self.run_agent("true", keys={"other": MARK}), rc.NO_KEY, "no key named claude")
        self.failed(self.run_agent("true", keys={"claude": "\n"}), rc.NO_KEY, "empty")
        self.failed(self.run_agent("stand-in: refused", image="real-claude"), rc.NO_KEY, "refused")

    def test_no_plugin(self):
        self.failed(self.run_agent("true", plugin=None), rc.NO_PLUGIN, "none was given")
        self.failed(self.run_agent("true", plugin=HERE / "not-there"), rc.NO_PLUGIN, "No such file")
        self.failed(self.run_agent("true", plugin=HERE / "run-agent-stand-in"), rc.NO_PLUGIN, "it has no")
        self.failed(self.run_agent("stand-in: answer", image="real-claude", agent="other"), rc.NO_PLUGIN, "no plugin has the agent")
        with tempfile.TemporaryDirectory(prefix="run-agent-test-") as tmp:
            manifest = pathlib.Path(tmp, ".claude-plugin", "plugin.json")
            manifest.parent.mkdir()
            manifest.write_text('{ "name": "x", ')
            self.failed(self.run_agent("true", plugin=tmp), rc.NO_PLUGIN, "not a JSON object")
            manifest.write_text('{ "name": 5 }')  # only Claude Code itself can tell
            self.failed(self.run_agent("stand-in: answer", image="real-claude", plugin=tmp), rc.NO_PLUGIN, "Claude Code")

    def test_usage_limit(self):
        self.failed(self.run_agent("stand-in: limit", image="real-claude"), rc.USAGE_LIMIT, "weekly limit")

    def test_time_limit(self):
        began = time.monotonic()
        self.failed(self.run_agent("trap '' TERM INT HUP; sleep 300 & sleep 300", limit=3), rc.TIME_LIMIT, "after 3 seconds")
        self.assertLess(time.monotonic() - began, 40)

    def test_crash(self):
        self.failed(self.run_agent("echo what went wrong >&2; exit 3"), rc.CRASH, "exit code 3: what went wrong")
        self.failed(self.run_agent("kill -9 $PPID; sleep 5"), rc.CRASH)
        run = self.run_agent("true", env={"DOCKER_HOST": "unix:///nonexistent"})
        self.failed(run, rc.CRASH, "Cannot connect to the Docker daemon")
        self.nothing_left(run)

    def test_ended_without_an_answer(self):
        self.failed(self.run_agent("stand-in: nothing", image="real-claude"), rc.NO_ANSWER)

    def test_what_the_agent_prints_is_no_command_to_the_log(self):
        run = self.run_agent("printf '\\n::error::x\\r\\n::set-output name=a::b\\n' >&2; exit 1")
        self.failed(run, rc.CRASH, "::error::x")
        self.assertFalse([line for line in run.logged.split("\n") if line and not line.startswith("run-container: ")])


class NothingLeft(Case):
    def volumes(self, name):
        return [m["Name"] for m in json.loads(docker("inspect", "--format", "{{json .Mounts}}", name)) if m["Type"] == "volume"]

    def ends(self, task, end, **options):
        run = Started(self, task, **options)
        name = run.agent()
        volumes = self.volumes(name)
        self.assertEqual(len(volumes), 1, "the stand-in's image has one, to see it removed")
        self.assertTrue(docker("network", "ls", "--quiet", "--filter", f"name={name}"))
        end(run)
        run.end()
        self.nothing_left(run, [name])
        for volume in volumes:
            self.assertEqual(docker("volume", "ls", "--quiet", "--filter", f"name={volume}"), "")
        return run

    def test_after_success(self):
        self.answered(self.ends("sleep 2; echo done", lambda run: None))

    def test_after_failure(self):
        self.failed(self.ends("sleep 2; exit 1", lambda run: None), rc.CRASH)

    def test_after_the_time_limit(self):
        self.failed(self.ends("sleep 100", lambda run: None, limit=4), rc.TIME_LIMIT)

    def test_after_a_cancel(self):
        for number in (signal.SIGINT, signal.SIGTERM):
            began = []

            def cancel(run, number=number, began=began):
                began.append(time.monotonic())
                run.process.send_signal(number)
            run = self.ends("sleep 100", cancel)
            self.assertEqual((run.code, run.read("answer.md"), run.read("reason")), (128 + number, None, None))
            self.assertLess(time.monotonic() - began[0], 7, "GitHub gives a cancelled step 7.5 seconds")

    def test_after_a_cancel_at_any_moment(self):
        """From before Docker is asked for anything to after the answer."""
        began = time.monotonic()
        self.answered(self.run_agent("sleep 0.3; echo done"))
        whole, codes, made = time.monotonic() - began, [], 0
        for step in range(24):
            run = Started(self, "sleep 0.3; echo done")
            time.sleep(whole * step / 23)
            run.process.send_signal(signal.SIGTERM)
            run.end()
            codes.append(run.code)
            if name := re.search("named (run-agent-[0-9a-f]+)", run.logged):
                made += 1
                self.nothing_left(run, [name[1]])
            elif "run-container" in run.logged:
                self.assertFalse(run.keys.exists())
        self.assertGreater(made, 5)
        self.assertIn(128 + signal.SIGTERM, codes)

    def test_after_a_cancel_during_the_build(self):
        with tempfile.TemporaryDirectory(prefix="run-agent-test-") as tmp:
            pathlib.Path(tmp, "Dockerfile").write_text(f"ARG BASE\nFROM $BASE\nRUN sleep 31 && echo {MARK}\n")
            for builder in ("0", "1"):
                run = Started(self, "true", image=pathlib.Path(tmp), env={"DOCKER_BUILDKIT": builder})
                until(lambda: subprocess.run(["pgrep", "-f", f"sleep 31 && echo {MARK}"], capture_output=True).returncode == 0)
                run.process.send_signal(signal.SIGTERM)
                self.assertEqual(run.end().code, 128 + signal.SIGTERM)
                self.nothing_left(run)
                until(lambda: subprocess.run(["pgrep", "-f", f"sleep 31 && echo {MARK}"], capture_output=True).returncode == 1, 10)
                until(lambda: MARK not in docker("ps", "--all", "--no-trunc", "--format", "{{.Command}}"), 10)

    def test_when_the_script_is_killed_outright(self):
        """Nobody is left to clean up. The containers, and the keys with them, go all the same; the
        empty network stays."""
        run = Started(self, "trap '' TERM INT HUP; sleep 300")
        name = run.agent()
        os.killpg(run.process.pid, signal.SIGKILL)
        until(lambda: docker("ps", "--all", "--quiet", "--filter", f"name={name}") == "", 15)
        self.assertFalse(run.keys.exists())
        self.assertEqual(docker("network", "inspect", "--format", "{{len .Containers}}", name), "0")
        docker("network", "rm", name)


class Two(Case):
    def test_two_at_once_do_not_see_or_stop_each_other(self):
        first = Started(self, """
            echo first > /tmp/note
            timeout 30 python3 -m http.server 8000 >/dev/null 2>&1 & sleep 1
            curl -s -o /dev/null http://$(hostname -i):8000/ && echo open to itself
            until [ -e /tmp/go ]; do sleep 0.1; done
            cat /tmp/note; echo end of the first""", keys={"claude": MARK})
        one = first.agent()
        network = json.loads(docker("inspect", "--format", "{{json .NetworkSettings.Networks}}", one + "-wall"))
        address = network[one]["IPAddress"]
        until(lambda: docker("exec", one, "curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "http://localhost:8000/") == "200")
        second = self.run_agent(f"""
            curl -s -m 5 -o /dev/null http://{address}:8000/ || echo closed
            getent hosts {one} {one}-wall || echo unknown
            ls /tmp; grep -l http.server /proc/[0-9]*/cmdline 2>/dev/null
            kill -9 -1""")
        self.failed(second, rc.CRASH)
        third = self.run_agent(f"""
            curl -s -m 5 -o /dev/null http://{address}:8000/ || echo closed
            getent hosts {one} {one}-wall || echo unknown
            ls /tmp; cat /proc/[0-9]*/cmdline 2>/dev/null | tr '\\0' '\\n' | grep -x http.server
            echo end of the other""")
        self.assertEqual(self.answered(third), "closed\nunknown\nend of the other\n")
        self.nothing_left(third)
        self.assertEqual(docker("inspect", "--format", "{{.State.Running}}", one), "true")
        docker("exec", one, "touch", "/tmp/go")
        self.assertEqual(self.answered(first.end()), "open to itself\nfirst\nend of the first\n")

    def test_two_that_start_together_both_answer(self):
        runs = [Started(self, f"sleep 1; echo {n}") for n in range(3)]
        self.assertEqual([self.answered(run.end()) for run in runs], ["0\n", "1\n", "2\n"])


if __name__ == "__main__":
    unittest.main()
