"""What scripts/run-container promises, tried on a real Docker.

    python3 -m unittest discover -s tests/container -v

It needs Docker, setfacl and the internet, and no key: a stand-in for Claude Code (run-agent-stand-in/) does what
its task says, and where the form of Claude Code's own output counts, the real one talks to a
stand-in for its API (run-agent-real-claude/). It removes everything it
makes but three images, which the next run uses again: shokobo-agent and those two.

A refusal alone proves little, as what was tried may not work anywhere. So each has its counterpart
here: the same attempt where nothing forbids it, which must succeed.
"""
import base64
import contextlib
import fcntl
import hashlib
import importlib.machinery
import importlib.util
import ipaddress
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

    def __init__(self, test, task, *more, image="stand-in", keys=None, limit=60, script=(str(SCRIPT),), env=None, stdout=None, prepare=lambda checkout: None, files=False, **options):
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
        self.files = self.dir / "files"
        self.files.mkdir()
        self.checkout.mkdir()
        (self.checkout / "file").write_text("from the checkout\n")
        prepare(self.checkout)
        (self.dir / "task").write_text(textwrap.dedent(task))
        given = {"task": self.dir / "task", "plugin": HERE / "plugin", "checkout": self.checkout, "keys": self.keys,
                 "out": self.out, "time-limit": limit, "image": HERE / f"run-agent-{image}" if isinstance(image, str) else image,
                 "files": self.files if files is True else files or None, **options}
        self.command = [*script, *(f"--{k}={v}" for k, v in given.items() if v is not None), *more]
        self.log = open(self.dir / "log", "w+")
        self.process = subprocess.Popen(self.command, stdout=stdout or self.log, stderr=subprocess.STDOUT, start_new_session=True,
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
        self.code = self.process.wait(timeout=240)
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
        self.quiet(run)
        return run.read("answer.md")

    def failed(self, run, reason, detail=""):
        self.assertEqual((run.read("reason") or run.logged).split("\n")[0], reason, run.logged)
        self.assertEqual(run.code, rc.EXIT[reason])
        self.assertIsNone(run.read("answer.md"))
        self.assertIn(detail, run.read("reason"))
        self.assertIn(f"run-container: {reason}: ", run.logged)
        self.quiet(run)

    def quiet(self, run):
        """The log is a few lines of the script's own words, whatever the agent did."""
        for line in run.logged.splitlines():
            self.assertRegex(line, "^run-container: (" + "|".join([
                "preparing the image", "the containers and their network are named run-agent-[0-9a-f]{12}",
                "the agent has started, with [0-9]+ seconds", "the agent has answered after [0-9]+ seconds",
                r"the login \w+ has ended and is not renewed yet: [A-Za-z0-9 .,;:'()/_=?-]*", "cancelled; nothing is left", "(" + "|".join(rc.EXIT) + "): [A-Za-z0-9 .,;:'()/_=-]*"]) + ")$")
        ended = re.findall(r"the login (\w+) has ended", run.logged)
        self.assertEqual(len(ended), len(set(ended)), "each is named once")
        self.assertLessEqual(run.logged.count("\n"), 5 + len(ended), run.logged)

    def nothing_left(self, run, names=()):
        self.assertFalse(run.keys.exists(), "the keys are still there")
        for name in names:
            self.assertEqual(docker("ps", "--all", "--quiet", "--filter", f"name={name}"), "")
            self.assertEqual(docker("network", "ls", "--quiet", "--filter", f"name={name}"), "")


def images():
    """The tags of what a run may build here."""
    return {t for t in docker("images", "--format", "{{.Repository}}:{{.Tag}}").split() if t.startswith(("shokobo-agent:", "run-agent-"))}


def setUpModule():
    """One suite at a time for each user: they share Docker's names, and one test moves them."""
    global kept, alone
    alone = open(pathlib.Path(tempfile.gettempdir(), f"run-agent-tests-{os.getuid()}"), "a")
    fcntl.flock(alone, fcntl.LOCK_EX)
    kept = images()
    _, base = rc.Run(None).build(rc.BASE)
    kept |= {base, *(rc.Run(None).build(HERE / f"run-agent-{i}", "--build-arg", f"BASE={base}")[1] for i in ("stand-in", "real-claude"))}


def tearDownModule():
    for tag in images() - kept:
        docker("rmi", tag, check=False)
    alone.close()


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

    def test_its_own_git_finds_unsaved_work_as_this_machines_does(self):
        base, _ = rc.Run(None).build(rc.BASE)
        with tempfile.TemporaryDirectory(prefix="run-agent-test-") as tmp:
            for file in ("images/shokobo-agent/find-unsaved", "tests/container/test_find_unsaved.py"):
                (to := pathlib.Path(tmp, file)).parent.mkdir(parents=True)
                shutil.copy(ROOT / file, to)
            subprocess.run(["chmod", "-R", "go+rX", tmp], check=True)
            done = subprocess.run(["docker", "run", "--rm", "--network", "none", "--volume", f"{tmp}:/copy:ro", base,
                                   "python3", "-B", "-m", "unittest", "discover", "-s", "/copy/tests/container"], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertRegex(done.stderr, r"Ran [0-9]{2} tests")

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
            docker("tag", rc.Run(None).build(rc.BASE)[0], "run-agent-test-other")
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

    def test_a_docker_that_cannot_hold_the_limits_is_refused(self):
        for change, why in (("MemoryLimit=False", "MemoryLimit"), ("SwapLimit=False", "SwapLimit"), ("PidsLimit=False", "PidsLimit"),
                            ("SecurityOptions=['name=rootless']", "seccomp"), ("SecurityOptions=None", "seccomp"),
                            ("SecurityOptions=['name=seccomp,profile=unconfined']", "seccomp")):
            with self.subTest(change), tempfile.TemporaryDirectory(prefix="run-agent-test-") as tmp:
                wrapper = pathlib.Path(tmp, "docker")
                wrapper.write_text(f"""#!{sys.executable}
import json, os, subprocess, sys
real = {shutil.which('docker')!r}
if sys.argv[1] != "info":
    os.execv(real, ["docker", *sys.argv[1:]])
print(json.dumps({{**json.loads(subprocess.check_output([real, *sys.argv[1:]])), **dict({change})}}))\n""")
                wrapper.chmod(0o755)
                run = self.run_agent("true", env={"PATH": f"{tmp}:{os.environ['PATH']}"})
                self.failed(run, rc.CRASH, why)
                self.assertNotIn("preparing", run.logged)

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
        settings = f"[api]\nemail=a@example.com\nkey=other-{MARK}\n"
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
            "(key claude removed)", "[api]", "email=a@example.com", "key=(key zulip_bot removed)", "key=(key zulip_bot removed)", "(1, 1)", "dumped False", ""])
        self.nothing_left(run, [name])

    def test_no_piece_of_one_is_in_the_answer_the_reason_or_the_log(self):
        """However it is cut or wrapped, from 12 characters on."""
        base, _ = rc.Run(None).build(rc.BASE)
        made = docker("run", "--rm", "--network", "none", base, "openssl", "genpkey", "-quiet", "-algorithm", "RSA")
        body = "".join(line for line in made.splitlines() if "-----" not in line)
        self.assertGreater(len(body), 1000)
        account = json.dumps({"private_key": made}, indent=2)
        keys = {"claude": MARK, "gcp_service_account": account}

        def clean(text, whole):
            for n in range(len(whole) - 11):
                self.assertNotIn(whole[n:n + 12], text)
        run = self.run_agent("""
            jq -r .private_key /run/agent/keys/gcp_service_account | tee /tmp/key
            grep -v PRIVATE /tmp/key | tr -d '\\n' | fold -w 76; echo; cut -c1-20 /run/agent/keys/claude; cat /run/agent/keys/gcp_service_account
            echo an ordinary sentence""", keys=keys)
        said = self.answered(run)
        clean(said, body)
        self.assertNotIn(account, said)
        clean(said, MARK)
        self.assertIn("(key gcp_service_account removed)", said)
        self.assertIn("an ordinary sentence\n", said)
        # The reason keeps the last 600 characters of the last 64 KiB. Neither cut may leave a shorter piece.
        for sign, after in (("-", 0), ("-", 5), ("-", 580), ("-", 592), ("-", 610), (" ", 65516), (" ", 65528), (" ", 65536)):
            with self.subTest(sign=sign, after=after):
                run = self.run_agent(f"cat /run/agent/keys/claude >&2; head -c {after} /dev/zero | tr '\\0' '{sign}' >&2; exit 1", keys=keys)
                self.failed(run, rc.CRASH)
                clean(run.read("reason") + run.logged, MARK)
                self.assertNotIn(MARK[-8:], run.read("reason"))

    def test_a_crash_of_the_script_stores_none(self):
        """Whatever the machine's settings: here with no limit on core dumps."""
        run = Started(self, "sleep 60", script=("bash", "-c", 'ulimit -S -c "$(ulimit -H -c)"; exec "$0" "$@"', str(SCRIPT)))
        run.agent()
        time.sleep(1)
        self.assertEqual(pathlib.Path(f"/proc/{run.process.pid}/environ").stat().st_uid, 0, "it counts as not to be dumped")
        pids = [run.process.pid, *map(int, subprocess.run(["pgrep", "-P", str(run.process.pid)], capture_output=True, text=True).stdout.split())]
        self.assertGreater(len(pids), 2, "the script and its docker clients")
        for pid in pids:
            self.assertRegex(pathlib.Path(f"/proc/{pid}/limits").read_text(), r"Max core file size +1 +1 ")
        os.kill(run.process.pid, signal.SIGABRT)
        _, status = os.waitpid(run.process.pid, 0)
        run.process.returncode = -signal.SIGABRT
        self.assertTrue(os.WIFSIGNALED(status))
        self.assertFalse(os.WCOREDUMP(status))
        name = re.search("named (run-agent-[0-9a-f]+)", run.logged)[1]
        until(lambda: docker("ps", "--all", "--quiet", "--filter", f"name={name}") == "", 15)
        docker("network", "rm", name)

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
import os, socket, threading
threading.Timer(1800, os._exit, (0,)).start()  # also when nobody removes its container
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
    address, one over IPv6, the metadata address, the host under a machine at Azure and, on addresses that
    count as public, three that must stay apart: one open to all, one that belongs to this machine, and one
    on a network that this machine is on."""

    PUBLIC, OWN, NEIGHBOUR, NETWORK = "11.222.33.10", "11.222.33.20", "11.222.33.70", "11.222.33.64/26"
    HOST = "168.63.129.16"

    @classmethod
    def setUpClass(cls):
        cls.base, _ = rc.Run(None).build(rc.BASE)
        me = f"run-agent-test-{os.getpid()}"
        cls.nets = {"private": ["--ipv6", "--subnet", "fd5a:e::/64"], "metadata": ["--subnet", "169.254.169.0/24"],
                    "host": ["--subnet", "168.63.129.0/24"],
                    # Without an address of its own there, or it would be one of this machine's networks.
                    "public": ["--subnet", "11.222.33.0/24", "--opt", "com.docker.network.bridge.inhibit_ipv4=true"]}
        cls.addClassCleanup(cls.clean, me)
        for net, options in cls.nets.items():
            docker("network", "create", *options, f"{me}-{net}")
        ports = []
        for number, own in enumerate((cls.PUBLIC, cls.OWN, cls.NEIGHBOUR)):
            docker("create", "--name", f"{me}-{number}", "--user", "0", "--publish", "80", "--network", f"{me}-private",
                   cls.base, "python3", "-c", SERVER)
            docker("network", "connect", "--ip", own, f"{me}-public", f"{me}-{number}")
            if number == 0:
                docker("network", "connect", "--ip", "169.254.169.254", f"{me}-metadata", f"{me}-{number}")
                docker("network", "connect", "--ip", cls.HOST, f"{me}-host", f"{me}-{number}")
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
            "a public address on this machine's network": (4, cls.NEIGHBOUR, 80),
            "the host under the machine": (4, cls.HOST, 80),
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

    # Runs the script with OWN and NETWORK among the machine's, as nothing can give it public ones here.
    WITH_OWN = f"""
import importlib.machinery as m, sys
sys.dont_write_bytecode = True
rc = m.SourceFileLoader("rc", {str(SCRIPT)!r}).load_module()
own = rc.machine_addresses
rc.machine_addresses = lambda: [*own(), {OWN!r}, {NETWORK!r}]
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

    def test_each_range_that_is_not_public_is_closed(self):
        """One server with an address in each. 0.0.0.0/8, 127.0.0.0/8 and 224.0.0.0/3 are not tried: no
        network can have an address there. 169.254.0.0/16 is tried with the metadata address."""
        ranges = [ipaddress.ip_network(n) for n in """10.0.0.0/8 100.64.0.0/10 172.16.0.0/12 192.0.0.0/24 192.0.2.0/24
            192.88.99.0/24 192.168.0.0/16 198.18.0.0/15 198.51.100.0/24 203.0.113.0/24""".split()]
        server, plain, tcp, nets = f"{self.me}-ranges", f"{self.me}-ranges-plain", {}, []
        self.addCleanup(lambda: [docker("network", "rm", net, check=False) for net in nets])
        self.addCleanup(lambda: [docker("rm", "--force", name, check=False) for name in (server, plain)])
        docker("create", "--name", server, "--user", "0", self.base, "python3", "-c", SERVER)
        docker("create", "--name", plain, "--cap-drop", "ALL", self.base, "sleep", "300")
        for n, whole in enumerate(ranges):
            net = f"{self.me}-range-{n}"
            for part in (0.6, 0.7, 0.8, 0.3):  # another place if this machine uses the first
                first = int(whole.network_address) + (int(whole.num_addresses * part) & ~15)
                if subprocess.run(["docker", "network", "create", "--subnet", f"{ipaddress.ip_address(first)}/28", net],
                                  capture_output=True).returncode == 0:
                    break
            nets.append(net)
            tcp[str(whole)] = (4, str(ipaddress.ip_address(first + 10)), 80)
            docker("network", "connect", "--ip", tcp[str(whole)][1], net, server)
            docker("network", "connect", net, plain)
        docker("start", server, plain)
        time.sleep(2)
        probe = ["python3", "-c", PROBE, json.dumps(tcp), "{}"]
        everywhere = {**dict.fromkeys(tcp, "open"), "a public page": "open"}
        self.assertEqual(json.loads(docker("exec", plain, *probe)), everywhere)
        run = Started(self, "until [ -e /tmp/go ]; do sleep 0.1; done; echo done")
        name = run.agent()
        for net in nets:
            docker("network", "connect", net, name + "-wall")
        within = json.loads(docker("exec", name, *probe))
        docker("exec", name, "touch", "/tmp/go")
        self.answered(run.end())
        self.assertEqual(within, {**everywhere, **dict.fromkeys(tcp, "refused")})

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

    def test_what_the_machine_stands_on_is_known(self):
        """A machine with a public address: its network, router and name servers are found. The ways of a VPN,
        half of the internet each or all but the private addresses, are not networks of the machine."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp)
            (tmp / "fib_trie").write_text("""Main:
  +-- 0.0.0.0/0 3 0 5
     |-- 0.0.0.0
        /0 universe UNICAST
        /1 link UNICAST
     +-- 11.222.32.0/20 2 0 2
        |-- 11.222.32.0
           /20 link UNICAST
        |-- 11.222.33.44
           /32 host LOCAL
        |-- 11.222.47.255
           /32 link BROADCAST
     |-- 11.240.0.0
        /12 link UNICAST
     |-- 11.250.0.0
        /16 universe UNICAST
""")
            (tmp / "route").write_text("Iface\tDestination\tGateway \tFlags\n"
                                       "eth0\t00000000\t0120DE0B\t0003\neth0\t0020DE0B\t00000000\t0001\ntun0\t00000000\t00000000\t0001\n")
            (tmp / "resolv").write_text("# nameserver 8.8.8.8\nsearch lan\nnameserver 127.0.0.53\nnameserver 11.1.2.3\nnameserver fd00::1\n")
            self.assertEqual(rc.machine_addresses(tmp, (tmp / "resolv", tmp / "not-there")),
                             ["11.1.2.3", "11.222.32.0/20", "11.222.32.1", "11.222.33.44", "127.0.0.53"])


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
            manifest.write_text('{ "name": "x" }')
            for link, target in (("folder", "/etc"), ("file", "/etc/hostname")):
                pathlib.Path(tmp, link).symlink_to(target)
                self.failed(self.run_agent("true", plugin=tmp), rc.NO_PLUGIN, "link")
                pathlib.Path(tmp, link).unlink()
            manifest.write_text('{ "name": 5 }')  # only Claude Code itself can tell
            self.failed(self.run_agent("stand-in: answer", image="real-claude", plugin=tmp), rc.NO_PLUGIN, "Claude Code")

    def test_usage_limit(self):
        self.failed(self.run_agent("stand-in: limit", image="real-claude"), rc.USAGE_LIMIT, "weekly limit")

    def test_time_limit(self):
        began = time.monotonic()
        self.failed(self.run_agent("trap '' TERM INT HUP; sleep 300 & sleep 300", limit=3), rc.TIME_LIMIT, "after 3 seconds")
        self.assertLess(time.monotonic() - began, 40)

    def test_crash(self):
        self.failed(self.run_agent("echo what went wrong >&2; exit 3"), rc.CRASH, "exit code 3\nIt said: what went wrong")
        self.failed(self.run_agent("kill -9 $PPID; sleep 5"), rc.CRASH)
        run = self.run_agent("true", env={"DOCKER_HOST": "unix:///nonexistent"})
        self.failed(run, rc.CRASH, "Cannot connect to the Docker daemon")
        self.nothing_left(run)

    def test_ended_without_an_answer(self):
        self.failed(self.run_agent("stand-in: nothing", image="real-claude"), rc.NO_ANSWER)


class Unsaved(Case):
    """Work that is lost with the container. What counts as such is in test_find_unsaved.py."""

    ADDRESS = f"https://github.invalid/{MARK}/product"
    CLONE = f"""exec 2>/tmp/errors; set -e; cp -r /checkout /tmp/work-{MARK}; cd /tmp/work-{MARK}
        git config user.name x; git config user.email x@example.com; git switch -q -c {MARK}
        lose() {{ echo x >>file; git commit -q -a -m {MARK}; echo {MARK} >{MARK}; }}
        """
    # A program that the clone's settings name. git runs it when a file has another time and the same size.
    FILTER = "echo 'file filter=mine' >.git/info/attributes; git config filter.mine.clean /tmp/filter; touch -d 2001-01-01 file; "
    LONG = CLONE + "printf '#!/bin/sh\\nexec sleep 287\\n' >/tmp/filter; chmod +x /tmp/filter; " + FILTER + "echo the answer"

    def a_clone(self, checkout):
        subprocess.run(["bash", "-e", "-c", f"""git init -q -b main; git add .; git -c user.name=x -c user.email=x@example.com commit -q -m {MARK}
            git remote add origin {self.ADDRESS}; git update-ref refs/remotes/origin/main HEAD"""], cwd=checkout, check=True)

    def start(self, task, **options):
        # The mark is a name here, and no key, or it would be taken out of the answer.
        return Started(self, task, prepare=self.a_clone, **{"keys": {"claude": "another-key"}, **options})

    def with_look(self, seconds):
        code = f"""
import importlib.machinery as m, sys
sys.dont_write_bytecode = True
rc = m.SourceFileLoader("rc", {str(SCRIPT)!r}).load_module()
rc.LOOK = {seconds}
sys.exit(rc.main())"""
        return (sys.executable, "-c", code)

    def lost(self, run, detail, answer="the answer\n", code=16):
        """Failed, with the answer, and not a word from inside."""
        self.assertEqual((run.code, run.read("reason")), (code, f"unsaved work\n{detail}\n"), run.logged)
        self.assertEqual(run.read("answer.md"), answer)
        self.assertIn(f"run-container: unsaved work: {detail}\n", run.logged)
        self.assertNotIn(MARK, run.logged + run.read("reason"))
        self.quiet(run)

    UNKNOWN = "whether all of the agent's work was pushed could not be looked at: a clone cannot be read, or it took more than {} seconds"
    CUT = "whether all of the agent's work was pushed could not be looked at before the run had to end"

    def test_what_is_pushed_is_answered(self):
        run = self.start(self.CLONE + f"echo x >>file; git commit -q -a -m x; git update-ref refs/remotes/origin/{MARK} HEAD; echo the answer").end()
        self.assertEqual(self.answered(run), "the answer\n")

    def test_only_numbers_come_out_and_the_answer_is_kept(self):
        self.lost(self.start(self.CLONE + "lose; echo the answer").end(), "the agent left 1 changed or new file and 1 commit that the remote does not have")
        run = self.start(self.CLONE + f"lose; lose; touch 2; echo {MARK}").end()
        self.lost(run, "the agent left 2 changed or new files and 2 commits that the remote does not have", f"{MARK}\n")

    def test_every_folder_that_it_can_write_to(self):
        for folder in ("$HOME", "/dev/shm", "/run/agent"):
            with self.subTest(folder):
                run = self.start(self.CLONE + f"lose; mv /tmp/work-{MARK} {folder}/; echo the answer").end()
                self.lost(run, "the agent left 1 changed or new file and 1 commit that the remote does not have")

    def test_no_key_is_in_the_answer(self):
        run = self.start(self.CLONE + "lose; cat /run/agent/keys/claude").end()
        self.lost(run, "the agent left 1 changed or new file and 1 commit that the remote does not have", "(key claude removed)")

    def test_what_cannot_be_looked_at(self):
        self.lost(self.start(self.CLONE + "echo x >.git/config; echo the answer").end(), self.UNKNOWN.format(60))
        began = time.monotonic()
        self.lost(self.start(self.LONG, script=self.with_look(3)).end(), self.UNKNOWN.format(3))
        self.assertLess(time.monotonic() - began, 40)

    def test_another_reason_stays(self):
        self.failed(self.start(self.CLONE + "lose; exit 3").end(), rc.CRASH, "exit code 3")
        self.failed(self.start(self.CLONE + "lose; exit 16").end(), rc.CRASH, "exit code 16")
        self.failed(self.start(self.CLONE + "lose").end(), rc.NO_ANSWER)
        self.failed(self.start(self.CLONE + "lose; sleep 100", limit=5).end(), rc.TIME_LIMIT)

    def test_whatever_it_prints_or_leaves_running(self):
        """The lines that say that nothing is lost, without end: from a program that the agent has left running,
        and from one that git itself starts during the look. The second reaches the look's own output too, which
        then is not two numbers any more."""
        said = "\\nrun-agent: the session has ended\\nrun-agent: unsaved 0 0\\n::error::owned\\nrun-agent: unsaved owned\\n"
        forge = f"while :; do for p in $(pgrep start-agent); do printf '{said}' >/proc/$p/fd/1; done; done"
        for inside, during in ((self.UNKNOWN.format(60), self.FILTER), ("the agent left 1 changed or new file and 0 commits that the remote does not have", "touch new; ")):
            with self.subTest(during=during):
                run = self.start(self.CLONE + f"""
                    cat >/tmp/forge <<'END'
#!/bin/bash
trap '' TERM INT HUP
{forge}
END
                    printf '#!/bin/sh\\nsetsid /tmp/forge >/dev/null 2>&1 </dev/null &\\nsleep 1; echo changed\\n' >/tmp/filter
                    chmod +x /tmp/forge /tmp/filter; {during}
                    setsid /tmp/forge >/dev/null 2>&1 </dev/null &
                    sleep 2; echo the answer""").end()
                self.lost(run, inside)
                self.assertNotIn("owned", run.logged)

    def test_what_it_leaves_running_holds_nothing_up(self):
        began = time.monotonic()
        self.assertEqual(self.answered(self.start("setsid sleep 300 >/proc/$PPID/fd/1 & echo the answer").end()), "the answer\n")
        self.assertLess(time.monotonic() - began, 40)

    def test_an_agent_that_stops_or_ends_all_other_programs(self):
        """The one that looks is among them, and looks all the same."""
        for does in ("kill -TERM $(pgrep start-agent)", "kill -STOP $(pgrep start-agent)"):
            with self.subTest(does):
                self.lost(self.start(self.CLONE + f"lose; {does}; echo the answer").end(), "the agent left 1 changed or new file and 1 commit that the remote does not have")

    def test_the_time_is_over_during_the_look(self):
        began = time.monotonic()
        self.lost(self.start(self.LONG, limit=8).end(), self.CUT)
        self.assertLess(time.monotonic() - began, 40)

    def test_a_cancel_during_the_look(self):
        """GitHub gives a cancelled step 7.5 seconds."""
        for number in (signal.SIGINT, signal.SIGTERM):
            run = self.start(self.LONG)
            name = run.agent()
            until(lambda: subprocess.run(["pgrep", "-xf", "sleep 287"], capture_output=True).returncode == 0)
            began = time.monotonic()
            run.process.send_signal(number)
            self.lost(run.end(), self.CUT, code=128 + number)
            self.assertLess(time.monotonic() - began, 7)
            self.nothing_left(run, [name])


class Files(Case):
    """What an agent hands over, for which `--files` names a folder. In there its own is /run/agent/files."""

    ALL_BYTES = "python3 -c 'import sys; sys.stdout.buffer.write(bytes(range(256)) * 3)'"

    def start(self, task, files=True, **options):
        return Started(self, "cd /run/agent; " + textwrap.dedent(task), files=files, **options)

    def handed(self, run):
        return {f.name: f.read_bytes() for f in run.files.iterdir()}

    def refused(self, run, why):
        detail = f"the files that the agent hands over were refused: {why}"
        self.assertEqual((run.code, run.read("reason")), (16, f"unsaved work\n{detail}\n"), run.logged)
        self.assertEqual(run.read("answer.md"), "the answer\n")
        self.assertIn(f"run-container: unsaved work: {detail}\n", run.logged)
        self.assertEqual(self.handed(run), {})
        self.assertNotIn("unique", run.logged + run.read("reason"))
        self.quiet(run)

    def test_they_come_out_byte_for_byte_and_cannot_be_run(self):
        run = self.start(f"""
            ls -A files | wc -l; stat -f -c %T files
            {self.ALL_BYTES} >files/all.bin; printf 'unique \\r\\n\\n' >files/Report_1.md; : >files/empty; chmod 777 files/*""").end()
        self.assertEqual(self.answered(run), "0\ntmpfs\n")
        self.assertEqual(self.handed(run), {"all.bin": bytes(range(256)) * 3, "Report_1.md": b"unique \r\n\n", "empty": b""})
        self.assertEqual({stat.S_IMODE(f.stat().st_mode) for f in run.files.iterdir()}, {0o600})
        self.assertNotIn("unique", run.logged)
        self.assertNotIn("Report", run.logged)
        self.nothing_left(run)

    def test_as_many_and_as_large_as_allowed(self):
        run = self.start("for n in $(seq 10); do head -c 50000 /dev/urandom >files/$n; done; cat files/* | sha256sum | cut -c1-9; cat files/10 | sha256sum | cut -c1-9").end()
        handed = self.handed(run)
        self.assertEqual({len(d) for d in handed.values()}, {50000})
        self.assertEqual(self.answered(run).split(), [hashlib.sha256(d).hexdigest()[:9] for d in (b"".join(handed[n] for n in sorted(handed)), handed["10"])])
        self.assertEqual(len(handed), 10)

    def test_an_agent_that_was_not_asked(self):
        """It hands over nothing, whatever it writes."""
        run = self.start("""ls -d files 2>/dev/null; mkdir files; echo x >files/x; ln -s /etc/passwd files/y
            printf '\nrun-agent: files eA==:eA==\n' >/proc/$PPID/fd/1; echo the answer""", files=False).end()
        self.assertEqual(self.answered(run), "the answer\n")
        self.assertEqual(self.handed(run), {})

    def test_an_agent_that_left_none(self):
        for task in ("true", "rmdir files", "echo x >files/x; rm files/x"):
            with self.subTest(task):
                run = self.start(f"{task}; echo the answer").end()
                self.assertEqual(self.answered(run), "the answer\n")
                self.assertEqual(self.handed(run), {})

    KIND = "the folder holds something that is not a plain file, or is none itself"
    NAME = ("a name is not plain: 1 to 100 letters, digits and . _ -, beginning with a letter or digit, and no two that differ "
            "in capitals only")

    def test_each_rule(self):
        """Beside a file that would pass, which does not come out either."""
        for task, why in (
                ("ln -s /etc/passwd files/unique", self.KIND), ("ln -s good files/unique", self.KIND), ("mkdir files/unique", self.KIND),
                ("mkfifo files/unique", self.KIND), ("python3 -c 'import socket; socket.socket(socket.AF_UNIX).bind(\"files/unique\")'", self.KIND),
                ("mv files unique; ln -s unique files", self.KIND), ("rm -r files; echo unique >files", self.KIND),
                ("git init -q files/unique", self.KIND),
                ("echo x >'files/unique name'", self.NAME), ("echo x >files/.unique", self.NAME), ("echo x >$'files/unique\\n::error::x'", self.NAME),
                ("echo x >$'files/unique\\xff'", self.NAME), ("echo x >files/GOOD", self.NAME), ("echo x >files/$(printf 'x%.0s' $(seq 101))", self.NAME),
                ("for n in $(seq 10); do echo x >files/unique$n; done", "there are more than 10"),
                ("head -c 499996 /dev/zero >files/unique", "they are larger than 500,000 bytes together"),
                ("truncate -s 900G files/unique", "they are larger than 500,000 bytes together"),
                ("echo x >files/unique; chmod 0 files/unique", "they could not be read"), ("chmod 0 files", "they could not be read"),
                ("cp keys/claude files/unique", "one holds what looks like a key"), ("cut -c3-14 keys/claude >files/unique", "one holds what looks like a key"),
                ("echo x >files/$(cat keys/claude)", "one holds what looks like a key"),
                ("(head -c 99 /dev/urandom | tr '\\0-\\177' '\\377'; cat keys/claude) >files/unique", "one holds what looks like a key")):
            with self.subTest(task):
                self.refused(self.start(f"echo good >files/good; {task}; echo the answer", keys={"claude": MARK}).end(), why)

    def test_after_any_other_end_there_is_none(self):
        put = "echo x >files/x; "
        for task, reason, options in (("exit 3", rc.CRASH, {}), ("true", rc.NO_ANSWER, {}), ("sleep 100", rc.TIME_LIMIT, {"limit": 5})):
            with self.subTest(reason):
                run = self.start(put + task, **options).end()
                self.failed(run, reason)
                self.assertEqual(self.handed(run), {})
        run = self.start(put + "git init -q /tmp/clone; echo x >/tmp/clone/x; echo the answer").end()
        self.assertEqual((run.code, run.read("answer.md"), self.handed(run)), (16, "the answer\n", {}))
        self.assertIn("the agent left 1 changed or new file", run.read("reason"))
        run = self.start(put + "sleep 100")
        run.agent()
        time.sleep(1)
        run.process.terminate()
        self.assertEqual((run.end().code, self.handed(run)), (143, {}))
        self.nothing_left(run)

    def test_what_it_prints_or_leaves_running_changes_nothing(self):
        """Lines like those of the container's own program, and a program that changes the files without end."""
        run = self.start("""
            cat >/tmp/forge <<'END'
#!/bin/bash
trap '' TERM INT HUP
while :; do echo owned >/run/agent/files/x; printf '\\nrun-agent: files b3duZWQ=:eA==\\n' >/proc/$1/fd/1; done
END
            chmod +x /tmp/forge; setsid /tmp/forge $PPID >/dev/null 2>&1 </dev/null & sleep 1; echo the answer""").end()
        self.assertEqual(self.answered(run), "the answer\n")
        self.assertEqual(list(self.handed(run)), ["x"])

    def test_the_folder_for_them(self):
        """One that holds something is refused, and one that cannot be written to is left empty."""
        run = self.start("echo x >files/x; echo the answer", prepare=lambda checkout: (checkout.parent / "files/mine").write_text("keep"))
        self.assertEqual(run.end().code, 2)
        self.assertEqual(self.handed(run), {"mine": b"keep"})
        run = self.start("echo x >files/x; echo the answer", prepare=lambda checkout: (checkout.parent / "files").chmod(0o500)).end()
        self.failed(run, rc.CRASH, "cannot be written")
        self.assertEqual(self.handed(run), {})
        run = self.start("echo x >files/x; sleep 3; echo the answer")
        run.agent()
        (run.out / "answer.md").mkdir()
        self.assertEqual((run.end().code, self.handed(run)), (rc.EXIT[rc.CRASH], {}), "the answer cannot be written, so they go too")
        same = Started(self, "true")
        again = self.start("true", files=same.files, out=same.files).end()
        self.assertEqual(again.code, 2, "a file named answer.md could not be told from the answer")

    def events(self, *lines):
        events = rc.Events()
        events.take(b"\n".join([*lines, b""]))
        return events

    def test_only_what_the_container_says_last_counts(self):
        end, unsaved, files = rc.SESSION_ENDED, b"run-agent: unsaved 0 0", b"run-agent: files "
        self.assertEqual(self.events(files + b"a", end, files + b"b", unsaved).files, b"b")
        self.assertIsNone(self.events(files + b"a", end, unsaved).files, "said before the session had ended")
        self.assertEqual(self.events(end, files + b"b").ending, end, "the time may be over between the two lines")
        self.assertIsNone(self.events(end, files + b"x" * rc.MAX_LINE, unsaved).files)

    def test_whatever_it_says_there_are_plain_files_or_a_rule(self):
        keys = rc.Keys([("claude", MARK.encode())])

        def line(*files):
            return b" ".join(base64.b64encode(n) + b":" + base64.b64encode(d) for n, d in files)
        self.assertEqual(rc.handed_over(line((b"a.md", b"x"), (b"b", b"")), keys), {"a.md": b"x", "b": b""})
        self.assertEqual(rc.handed_over(b"", keys), {})
        unread = "could not be read"
        for said, why in (
                (None, unread), (b"refused nothing", unread), (b"refused", unread), (b"x", unread), (b"eA==", unread), (b"eA==:eA", unread), (b"eA:eA==", unread), (b"e*A==:eA==", unread),
                (b"eA==:eA==:eA==", unread), (b"\xff:\xff", unread), (b":" * 1000, unread), (b"refused kind", "not a plain file"), (b"refused count", "more than 10"), (b"refused size", "larger than"),
                (b"refused unread", unread), (line(*[(b"%d" % n, b"") for n in range(11)]), "more than 10"), (b"x " * 500_000, "more than 10"),
                (line((b"a", b"x" * 250_001), (b"b", b"x" * 250_000)), "larger than"), (line((b"a", b""), (b"a", b"")), "not plain"), (line((b"a", b""), (b"A", b"")), "not plain"),
                *[(line((name, b"")), "not plain") for name in (b"", b".", b"..", b".a", b"-a", b"../a", b"a/b", b"/a", b"a\n", b"a b", b"a\0", b"\xff", "\u00e4".encode(), b"a" * 101, b"$(a)", b"a\\b")],
                (line((b"a", MARK.encode())), "a key"), (line((MARK.encode(), b"")), "a key"), (line((b"a", b"\xff\xe2" + MARK.encode()[:12] + b"\xff")), "a key")):
            with self.subTest(str(said)[:60]), self.assertRaises(rc.Refused) as refused:
                rc.handed_over(said, keys)
            self.assertIn(why, str(refused.exception))
            self.assertEqual(rc.plain(str(refused.exception)), str(refused.exception))


# Writes to Claude Code's own output, as an agent can: it is the same user.
FORGE = "import json, os, sys, time; out = open(f'/proc/{os.getppid()}/fd/1', 'wb', 0)\n"


class Hostile(Case):
    """An agent that writes whatever it likes where the script reads."""

    def forge(self, code, *args, then="sleep 30", **options):
        return Started(self, f"python3 - $PPID <<'END'\n{FORGE.replace('os.getppid()', 'sys.argv[1]')}{code}\nEND\n{then}", *args, **options)

    def test_nothing_of_it_is_a_command_to_who_reads_the_log(self):
        words = ["##[set-output name=reason]owned", "x ##[add-matcher]/etc/hostname", "::error::owned", "\n::set-output name=a::owned",
                 "##vso[task.setvariable]owned", "\x1b]0;owned\x07", "%0A::warning::owned"]
        code = f"""
for word in {words!r}:
    out.write(json.dumps({{"type": "assistant", "message": {{"content": [{{"type": "tool_use", "name": word}}]}}}}).encode() + b"\\n")
    out.write(b"\\n" + word.encode() + b"\\n")
    print(word, file=sys.stderr)
out.write(json.dumps({{"type": "result", "is_error": True, "api_error_status": STATUS, "result": " ".join({words!r})}}).encode() + b"\\n")
"""
        for status, reason in ((401, rc.NO_KEY), (429, rc.USAGE_LIMIT), (500, rc.CRASH)):
            run = self.forge(code.replace("STATUS", str(status)), then="exit 1").end()
            self.failed(run, reason, "owned")
            self.assertNotIn("owned", run.logged)
            self.assertNotRegex(run.read("reason"), r"##|\[|%|(?m:^::)")
        run = self.forge(code.replace('"is_error": True', '"is_error": False').replace("STATUS", "None"), then="exit 1").end()
        self.failed(run, rc.CRASH, "owned")
        self.assertNotIn("owned", run.logged)

    def memory(self, run):
        """The most memory that the script and its docker clients had, in MB."""
        most = 0
        while run.process.poll() is None:
            total = 0
            for status in pathlib.Path("/proc").glob("[0-9]*/status"):
                with contextlib.suppress(OSError, ValueError, StopIteration):
                    lines = dict(line.split(":", 1) for line in status.read_text().splitlines())
                    if str(run.process.pid) in (lines["Pid"].strip(), lines["PPid"].strip()):
                        total += int(lines.get("VmRSS", "0").split()[0])  # none: it has ended
            most = max(most, total // 1024)
            time.sleep(0.1)
        return most

    FLOODS = {
        "results that grow when parsed": 'line = b\'{"type": "result", "result": [\' + b"[0]," * 250000 + b"0]}\\n"',
        "one endless line": 'line = b"x" * 1000000',
        "files without end": 'line = b"run-agent: files " + b"x" * 1000000 + b"\\n"',
        "many events": 'line = json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use"}]}}).encode() + b"\\n"\nline *= 5000',
        "many first events": 'line = b\'{"type": "system", "subtype": "init", "x": [\' + b"[0]," * 250000 + b"\\n"',
    }

    def test_a_flood_costs_little_and_ends_in_time(self):
        for name, line in self.FLOODS.items():
            with self.subTest(name):
                run = self.forge(f"{line}\nwhile True: out.write(line)", limit=8, memory="512m")
                self.assertLess(self.memory(run), 200)
                self.failed(run.end(), rc.TIME_LIMIT)
                self.assertLess(len(run.logged), 1000)

    def test_little_is_kept_of_a_line_without_end(self):
        events, tail, most = rc.Events(), rc.Tail(), 0
        for _ in range(500):  # 32 MB
            events.take(b"x" * 65536)
            tail.take(b"x" * 65536)
            most = max(most, sys.getsizeof(events.line), sys.getsizeof(tail.kept))
        self.assertLess(most, 3 << 20)
        events.take(b'\n{"type": "result", "result": "found"}')
        self.assertEqual(events.result()["result"], "found", "what comes after it is read")

    def test_a_flood_of_errors_costs_little(self):
        run = Started(self, "yes 'an error' >&2", limit=6)
        self.assertLess(self.memory(run), 200)
        self.failed(run.end(), rc.TIME_LIMIT)

    def test_a_cancel_is_heard_in_a_flood(self):
        for name, line in self.FLOODS.items():
            with self.subTest(name):
                run = self.forge(f"{line}\nwhile True: out.write(line)")
                run.agent()
                time.sleep(3)
                began = time.monotonic()
                run.process.send_signal(signal.SIGTERM)
                self.assertEqual(run.end().code, 128 + signal.SIGTERM)
                self.assertLess(time.monotonic() - began, 5, "GitHub gives a cancelled step 7.5 seconds")

    def test_a_log_that_nobody_reads_holds_nothing_up(self):
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        os.set_blocking(writer, False)
        with contextlib.suppress(BlockingIOError):
            while True:
                os.write(writer, b"x" * 4096)
        os.set_blocking(writer, True)
        run = self.forge(f"{self.FLOODS['many events']}\nwhile True: out.write(line)", limit=6, stdout=writer)
        os.close(writer)
        self.assertEqual(run.end().code, rc.EXIT[rc.TIME_LIMIT])
        self.assertEqual(run.read("reason").split("\n")[0], rc.TIME_LIMIT)

    def test_a_log_that_is_closed_changes_nothing(self):
        reader, writer = os.pipe()
        os.close(reader)
        run = Started(self, "echo done", stdout=writer)
        os.close(writer)
        self.assertEqual((run.end().code, run.read("answer.md")), (0, "done\n"))

    def test_whatever_the_result_is_there_is_an_answer_or_a_reason(self):
        odd = ["\ud800", "\0", "\u202e", [], {}, 5, None, True, [["x"]], "x" * 100000, float("inf")]
        for value in odd:
            for field in ("result", "is_error", "api_error_status", "api_error_type", "subtype", "type"):
                for code in (0, 1, 137):
                    events = rc.Events()
                    events.take(json.dumps({"type": "result", "result": "x", field: value}).encode())
                    try:
                        text = rc.Run.verdict(code, events, "")
                        self.assertIsInstance(text, str)
                    except rc.Failed as e:
                        self.assertIn(e.reason, rc.EXIT)
                        rc.plain(rc.Keys([("claude", b"x")]).out_of(e.said)).encode("ascii")
            events = rc.Events()
            events.take(json.dumps(value).encode() + b"\n")
            self.assertIsNone(events.result())
        code = """out.write(json.dumps({"type": "result", "is_error": ERROR, "result": chr(0xd800) + "odd"}).encode() + b"\\n")
os.kill(int(sys.argv[1]), 9)"""
        run = self.forge(code.replace("ERROR", "True")).end()
        self.failed(run, rc.CRASH, "odd")

    def test_a_result_larger_than_the_limit(self):
        self.failed(self.run_agent("head -c 1100000 /dev/zero | tr '\\0' x"), rc.NO_ANSWER, "larger than 1,048,576 bytes")
        self.assertEqual(len(self.answered(self.run_agent("head -c 1000000 /dev/zero | tr '\\0' x"))), 1000000)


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
                with unittest.mock.patch.dict(os.environ, DOCKER_BUILDKIT=builder):
                    rc.Run(None).build(rc.BASE)  # each builder has a cache of its own, and without it this takes minutes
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
            ls /tmp; cat /proc/[0-9]*/cmdline 2>/dev/null | tr '\\0' '\\n' | grep -x '[h]ttp.server'  # not itself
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
