"""What must hold for `scripts/agent setup` however it is used: a key is stored only for the product that its
app was made for, no memory with a key in it reaches a disk, nothing runs on, each call ends, and what it
says to do next helps. The stand-ins and the marked keys are those of the other tests here.
"""
import os
import re
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent)]
from test_keys_and_bot import APP, BOT, CLAUDE, Whole, adds  # noqa: E402

import programs  # noqa: E402
from github_site import MADE_FOR, REPO_ID  # noqa: E402

ALL = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT, signal.SIGKILL)
OTHER, SECOND = 6000, 6001


class ForOneProductOnly(Whole):
    """`product` is a word in a file of the product. Two can have the same."""

    def setUp(self):
        super().setUp()
        self.site.repositories |= {"third/app": OTHER, "example/second": SECOND}

    def refused(self, *says, agent_has_app=True):
        """Neither run asks for Enter, opens a page or stores a key, and nothing at GitHub or on Zulip is given up."""
        before = self.google.at.read_bytes(), self.files()
        for args in ((), ("--check",)):
            ran = self.site.setup(*args, person=lambda a: self.fail(a))
            self.not_ready(ran, "DIFFERS   ", *says)
            self.assertNotIn("Press Enter", ran.text)
            self.assertNotIn("What happens now", ran.text)
            self.assertNotRegex(ran.text, "(?i)uninstall|delete")
            self.assertEqual((self.google.at.read_bytes(), self.files()), before)
            self.assertEqual(adds(self.google.calls()), [])
        return ran

    def test_the_app_of_another_product_with_the_same_word(self):
        site, taken = self.site, "Next: Choose another `product` in example/product's .agents/config.yml: \"example\" is another product's."
        cases = [(installed, key, stored) for installed in ("there", "here", "both") for key in (True, False) for stored in (None, b"another")]
        for number, whose in ((OTHER, "third/app"), (SECOND, "example/second")):
            for installed, key, stored in cases if number == OTHER else cases[:3]:
                with self.subTest(whose=whose, installed=installed, key=key, stored=stored):
                    site = self.new_site()
                    site.repositories |= {"third/app": OTHER, "example/second": SECOND}
                    site.memberships.append(("third", 4343, "admin"))
                    site.make_app(description=f"An agent. {MADE_FOR.format(number)}")
                    if installed != "here":
                        site.install("third", 4343, repositories=[("third/app", OTHER)])
                    if installed != "there":
                        site.install()
                    if key:
                        site.keep_key()
                    if stored:
                        self.google.put(APP, stored)
                    self.zulip.has_role("administrator")  # also this waits
                    self.refused(f"the app example-helper was made for {whose}, and not for example/product", taken)

    def test_a_repository_that_github_does_not_show(self):
        """It was replaced by this one, or is somebody else's: the command cannot know, so it names both ways."""
        site = self.site
        for key in (True, False):
            with self.subTest(key=key):
                site = self.new_site()
                site.make_app(description=f"An agent. {MADE_FOR.format(7000)}")
                site.install()
                if key:
                    site.keep_key()
                self.google.put(APP, b"another")
                ran = self.refused("the app example-helper was made for the repository with the number 7000, which GitHub does not show you, and not for example/product",
                                   "Next: If the app was made for an earlier repository of the same product, which example/product has replaced, open "
                                   "https://github.com/organizations/shokobo/settings/apps/example-helper (",
                                   "If it was not, choose another `product` in example/product's .agents/config.yml.")
        # The first way, as it is printed, ends well.
        site.keep_key()
        site.app["description"] = re.search(r"^ +(An agent\. .*)$", ran.text, re.M)[1]
        self.right(site.setup())
        self.assertEqual(self.google.versions(APP)[-1][1], site.key.read_bytes())

    def test_from_the_other_repository_of_one_owner(self):
        self.finished()
        self.site.repository = "example/second"
        self.google.put(APP, b"another")
        self.refused("the app example-helper was made for example/product, and not for example/second")

    def test_before_the_sign_in_too(self):
        self.site.make_app(description=MADE_FOR.format(OTHER))
        self.site.keep_key()
        self.google.set(account="", sign_in={"account": "person@example.com"})
        self.refused("was made for third/app")

    def test_its_app_is_not_renamed(self):
        self.site.make_app(name="other-helper", description=MADE_FOR.format(OTHER))
        self.site.keep_key()
        self.refused("was made for third/app")

    def test_with_a_key_here_that_github_does_not_take(self):
        for key in ("not a key", subprocess.run(["openssl", "genrsa", "2048"], check=True, capture_output=True, text=True).stdout):
            self.new_site()
            self.site.repositories["third/app"] = OTHER
            self.site.make_app(description=MADE_FOR.format(OTHER))
            self.site.keep_key()
            self.site.key.write_text(key)
            self.google.put(APP, b"another")
            ran = self.refused("was made for third/app")
            self.assertNotIn("New key", ran.text)

    def test_an_agent_without_an_app(self):
        self.site.agent_json["identities"] = {}
        self.site.write_market()
        self.site.make_app(description=MADE_FOR.format(OTHER))
        self.refused("was made for third/app")

    def test_an_app_that_does_not_say_it(self):
        site = self.site
        self.finished()
        self.google.put(APP, b"another")
        for text in (None, "", "An agent.", MADE_FOR.format("x"), f"{MADE_FOR.format(REPO_ID)} {MADE_FOR.format(OTHER)}", f"Made for the repository with the number {REPO_ID}0"):
            with self.subTest(text=text):
                site.app["description"] = text
                ran = self.refused("the app does not say for which repository it was made")
        # What it says to do ends well.
        site.app["description"] = re.search(r"^ +(An agent\. .*)$", ran.text, re.M)[1]
        self.right(site.setup())
        self.assertEqual(self.google.versions(APP)[-1][1], site.key.read_bytes())

    def test_a_new_app_whose_description_github_did_not_take(self):
        site = self.site

        def person(address):
            if address.startswith("file:"):
                site.create(address)
            elif address.endswith("/settings/apps/example-helper"):
                self.assertEqual(self.google.versions(APP), [])
                site.app["description"] = site.manifest["description"]
            else:
                site.click(address)
        real = site.answer

        def answer(method, url, login, body):
            found = real(method, url, login, body)
            if url.path.startswith("/app-manifests/"):
                site.app["description"] = ""
            return found
        site.answer = answer
        ran = site.setup(person=person)
        self.right(ran)
        self.assertIn('Set "Description" to this text, then "Save changes" (if GitHub then speaks of a secret for the webhook: the app needs no webhook, so there is nothing to set): An agent. ', ran.text)

    def test_it_is_asked_again_right_before_the_storing(self):
        site = self.site
        self.finished()
        self.google.put(APP, b"another")
        real = site.answer

        def answer(method, url, login, body):
            if site.pressed:
                site.app["description"] = MADE_FOR.format(OTHER)
            return real(method, url, login, body)
        site.answer = answer
        self.not_ready(site.setup(), "GitHub did not confirm it just now", "was made for third/app")
        self.assertEqual(adds(self.google.calls()), [])

    def test_the_same_repository_under_another_name(self):
        self.site.repositories = {"example/renamed": REPO_ID}
        self.site.repository = "example/renamed"
        self.site.make_app()
        self.site.install(repositories=[("example/renamed", REPO_ID)])
        self.site.keep_key()
        ran = self.site.setup()
        self.assertIn("ok        the key signs in, as example-helper, owned by shokobo and made for example/renamed", ran.text)
        self.assertEqual(self.google.versions(APP), [("enabled", self.site.key.read_bytes())])


def shown(process, what):
    return Path(f"/proc/{process}/{what}").read_bytes()


class NoMemoryReachesADisk(Whole):
    """Each run here is started without a limit on core dumps, see github_site.SHELL."""
    LIMITED = rb"Max core file size +1 +1 "

    def closed(self, number, own):
        """It cannot be dumped: `own` is a script of ours, which the kernel is told to pass over. The limit
        does it for the programs of others."""
        self.assertRegex(shown(number, "limits"), self.LIMITED)
        if own:
            self.assertEqual(Path(f"/proc/{number}/environ").stat().st_uid, 0, "it counts as not to be dumped")

    def test_no_program_can_be_dumped_from_the_first_to_the_last_moment(self):
        """The whole journey, with a new app and its key. Each program writes down its limit as it begins."""
        site = self.site

        def person(address):
            self.closed(site.run.pid, own=True)
            site.click(address)
        self.right(site.setup(person=person))
        begun = [at.with_suffix("") for at in site.seen.glob("*.limits")]
        for at in begun:
            command = at.with_suffix(at.suffix + ".arguments").read_bytes()
            if f"{site.scripts}/agent".encode() not in command:  # that one has no key yet
                self.assertRegex(at.with_suffix(at.suffix + ".limits").read_bytes(), self.LIMITED, command)
        self.assertEqual({at.suffix for at in begun}, {".git", ".openssl", ".python3"})
        for name in ("gcloud", "gh"):
            rows = [row for row in (site.folder / f"{name}.limits").read_text().splitlines() if row]
            self.assertEqual(set(rows), {"1 1"})

    def test_a_crash_while_it_holds_every_key(self):
        site = self.site
        self.finished()
        self.google.put(APP, b"another")
        self.google.set(hangs="versions add")
        at = self.google.at.with_name("google.hangs")

        def ready():
            if not at.exists():
                return False
            work = site.at_work()
            self.closed(site.run.pid, own=True)
            store = next(n for n, command in work.items() if "stores/gcp" in command)
            self.closed(store, own=True)
            gcloud = next(n for n, command in work.items() if "shims/gcloud" in command)
            self.closed(gcloud, own=False)
            self.assertIn(site.key.read_bytes(), memory(gcloud), "the look finds what is there")
            with self.assertRaises(OSError):
                memory(site.run.pid)
            return True
        ran = site.setup(stop_when=ready, sent=signal.SIGABRT)
        self.assertEqual((ran.code, site.run.dumped), (-signal.SIGABRT, 0))

    def test_ctrl_and_the_backslash_stop_it_like_ctrl_c(self):
        site = self.site
        self.finished()
        self.google.put(APP, b"another")
        for hangs in ("versions add", f"--secret {BOT}", "auth login"):
            for typed in (b"\x1c", b"\x03"):
                with self.subTest(hangs=hangs, typed=typed):
                    at = self.google.at.with_name("google.hangs")
                    at.unlink(missing_ok=True)
                    self.google.set(hangs=hangs, account="" if hangs == "auth login" else "person@example.com")
                    ran = site.setup(stop_when=at.exists, typed=typed)
                    self.not_ready(ran, "Stopped: by Ctrl-C or another signal.", code=2)
                    self.assertNotIn("Traceback", ran.text)
                    self.assertEqual(site.run.dumped, 0)

    def test_a_limit_of_nothing_that_the_machine_does_not_keep(self):
        """With 0 the kernel hands the memory to a program that takes crashes, where there is one."""
        env = self.site.environment()
        command = f"ulimit -c 0; exec {self.site.scripts}/agent setup helper --repository example/product --check"
        ran = subprocess.run(["bash", "-c", command], env=env, capture_output=True, text=True, timeout=60)
        if Path("/proc/sys/kernel/core_pattern").read_text().startswith(("|", "@")):
            self.assertEqual(ran.returncode, 2)
            self.assertIn("raise it to 1 (ulimit -c, LimitCORE)", ran.stderr)
        else:
            self.assertEqual(ran.returncode, 1, ran.stderr)


def memory(process):
    """All that it can write to, and so all that it was given or has read."""
    found = b""
    with open(f"/proc/{process}/mem", "rb", 0) as at:
        for row in shown(process, "maps").decode().splitlines():
            m = re.match(r"([0-9a-f]+)-([0-9a-f]+) rw", row)
            if m:
                start, end = (int(x, 16) for x in m.groups())
                at.seek(start)
                try:
                    found += at.read(end - start)
                except OSError:
                    pass
    return found


class NothingRunsOn(Whole):
    """`setup` looks after each run, while the shell that started the command still runs. Here a program
    is at work that would take half a minute, with one more that it started."""

    def test_whatever_ends_it_and_whatever_is_at_work(self):
        waits = self.google.at.with_name("google.hangs")
        for hangs in ("versions add", f"--secret {APP}", f"--secret {BOT}", "service-accounts", "auth login"):
            for sent in ALL:
                with self.subTest(hangs=hangs, sent=sent.name):
                    site = self.new_site()
                    waits = self.google.at.with_name("google.hangs")
                    self.finished()
                    self.google.put(APP, b"another")
                    self.google.set(hangs=hangs, account="" if hangs == "auth login" else "person@example.com")
                    began = []

                    def at_work(waits=waits, began=began, site=site):
                        if waits.exists():
                            self.assertGreaterEqual(len(site.at_work()), 3, "the watcher, the store's script, gcloud, and what that started")
                            began.append(time.monotonic())
                        return bool(began)
                    ran = site.setup(stop_when=at_work, sent=sent)
                    self.assertLess(time.monotonic() - began[0], 5)
                    self.assertEqual(ran.code, -9 if sent == signal.SIGKILL else 2)
                    self.clean(ran)
                    self.assertEqual([v for _, v in self.google.versions(APP)][1:], [b"another"], "a key was stored after the end")

    def stops_itself(self, where, call='"add"'):
        """The command sends itself a signal at one instant: `where` is "started", inside Popen, when the program
        runs and the command does not know its number yet, or "ending", while it is being ended."""
        at = self.site.scripts / "lib/programs.py"
        at.write_text(at.read_text() + f"""

class Popen(subprocess.Popen):
    def __init__(self, command, *args, **more):
        super().__init__(command, *args, **more)
        self.meant = {call} in command
        if self.meant:
            time.sleep(0.3)
            if {where!r} == "started":
                os.kill(os.getpid(), signal.SIGTERM)
            else:
                signal.setitimer(signal.ITIMER_REAL, 0.2)

    def kill(self):
        super().kill()
        if self.meant and {where!r} == "ending":
            os.kill(os.getpid(), signal.SIGTERM)


subprocess.Popen = Popen
signal.signal(signal.SIGALRM, signal.default_int_handler)  # the first stop, while it is at work
""")

    def test_a_stop_at_the_worst_instant(self):
        for where in ("started", "ending"):
            for hangs in ("versions add", ""):
                if where == "ending" and not hangs:
                    continue  # it would have ended by itself
                with self.subTest(where=where, hangs=hangs):
                    site = self.new_site()
                    self.finished()
                    self.google.put(APP, b"another")
                    if hangs:
                        self.google.set(hangs=hangs)
                    self.stops_itself(where)
                    ran = site.setup()
                    self.not_ready(ran, "Stopped: by Ctrl-C or another signal.", code=2)
                    self.assertNotIn("Traceback", ran.text)
                    if hangs:
                        self.assertEqual([v for _, v in self.google.versions(APP)][1:], [b"another"], "a key was stored after the end")

    def test_in_the_terminal_too(self):
        self.finished()
        self.google.set(hangs="auth login", account="")
        self.stops_itself("started", call='"login"')
        self.not_ready(self.site.setup(), "Stopped: by Ctrl-C or another signal.", code=2)

    def test_it_says_stopped_when_nothing_runs_any_more(self):
        site = self.site
        self.finished()
        self.google.put(APP, b"another")
        self.google.set(hangs="versions add")
        self.stops_itself("started")
        at = site.scripts / "lib/programs.py"
        text = at.read_text()
        self.assertEqual(text.count("        if at_work:\n"), 1)
        at.write_text(text.replace("        if at_work:\n", "        time.sleep(1)\n        if at_work:\n"))
        early, late = [], []

        def look():
            (late if "Stopped" in site.printed else early).append([c for c in site.at_work().values() if "gcp" in c or "gcloud" in c])
            return False
        ran = site.setup(stop_when=look)
        self.assertEqual(ran.code, 2)
        self.assertTrue(any(early), "it was at work until then")
        self.assertFalse(any(late), late)

    def test_a_stop_that_python_drops(self):
        """As it does in __del__: here while the program is at work, and right before it is started."""
        for when in ("super().__init__(command, *args, **more)\n        dropped(command)", "dropped(command)\n        super().__init__(command, *args, **more)"):
            with self.subTest(when=when):
                site = self.new_site()
                self.finished()
                self.google.put(APP, b"another")
                self.google.set(hangs="versions add")
                at = site.scripts / "lib/programs.py"
                at.write_text(at.read_text() + f"""

class Dropped:
    def __del__(self):
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(0.01)


def dropped(command):
    if "add" in command:
        Dropped()


class Popen(subprocess.Popen):
    def __init__(self, command, *args, **more):
        {when}


subprocess.Popen = Popen
""")
                ran = site.setup(seconds=20)
                self.assertIn("Stopped: by Ctrl-C or another signal.", ran.text)
                self.assertEqual(ran.code, 2)
                self.assertEqual(len(self.google.versions(APP)), 2)

    def test_a_stop_while_the_one_that_watches_is_made(self):
        at = self.site.scripts / "lib/programs.py"
        text = at.read_text()
        for line in ("        reading, line = os.pipe()\n", "        watcher = os.fork()\n"):
            with self.subTest(line=line.strip()):
                self.assertEqual(text.count(line), 1)
                at.write_text(text.replace(line, line + "        os.kill(os.getpid(), signal.SIGTERM)\n"))
                ran = self.site.setup()
                self.assertEqual((ran.code, ran.text.count("Stopped: by Ctrl-C or another signal.")), (2, 1), ran.text)

    def test_while_gh_or_git_is_at_work(self):
        for name in ("gh", "git"):
            for sent in ALL:
                with self.subTest(name=name, sent=sent.name):
                    site = self.new_site()
                    began = site.folder / "began"
                    (site.shims / name).write_text(f"#!/bin/sh\nsleep 30 &\ntouch {began}\nwait\n")
                    (site.shims / name).chmod(0o755)
                    ran = site.setup(stop_when=began.exists, sent=sent)
                    self.assertEqual(ran.code, -9 if sent == signal.SIGKILL else 2)

    def test_without_the_one_that_watches_nothing_is_started(self):
        site = self.site
        self.finished()
        self.google.put(APP, b"another")

        def without():
            if site.pressed:
                return True
            for number, command in site.at_work().items():
                if number != site.run.pid and f"{site.scripts}/agent" in command:
                    os.kill(number, signal.SIGKILL)
            return False
        ran = site.setup(stop_when=without, seconds=60)
        self.assertEqual(ran.code, 2)
        self.assertEqual(adds(self.google.calls()), [])


class WhatStaysNeverHadAKey(Whole):
    def test_the_one_that_answers_a_late_click(self):
        site, looked = self.site, []

        def person(address):
            number = next(int(at.name) for at in Path("/proc").glob("[0-9]*") if f"{site.scripts}/lib/too_late.py".encode() in read(at / "cmdline"))
            looked.append(memory(number))
            self.assertEqual(shown(number, "environ"), b"")
            opened = {os.readlink(at) for at in Path(f"/proc/{number}/fd").iterdir()}
            self.assertEqual({re.sub(r":.*", "", name) for name in opened}, {"/dev/null", "socket", "pipe"})
            site.run.send_signal(signal.SIGINT)
        ran = site.setup(person=person)
        self.not_ready(ran, "answers that page for a day", code=2, opened=None)
        number = int(re.search(r"kill (\d+)", ran.text)[1])
        self.assertIn(b"too_late.py", shown(number, "cmdline"))
        self.assertIn(b"so this page did nothing", looked[0], "the look finds what is there")
        for secret in (*site.secret_values(), *site.addresses):
            self.assertNotIn(secret.encode(), looked[0])
        os.kill(number, signal.SIGTERM)  # as it says


def read(path):
    try:
        return path.read_bytes()
    except OSError:
        return b""


class EachCallEnds(Whole):
    def setUp(self):
        super().setUp()
        self.finished()
        for file, name, value in (("lib/common.py", "CALL_LIMIT, CALL_MOST", "1, 20_000_000"), ("lib/person.py", "LIMIT", "1"), ("stores/gcp", "LIMIT", "1"), ("lib/stored.py", "LIMIT", "2")):
            at = self.site.scripts / file
            text, n = re.subn(rf"^{name} = [0-9_, ]+", f"{name} = {value} ", at.read_text(), flags=re.M)
            assert n == 1, file
            at.write_text(text)

    @staticmethod
    def slowly(*parts):
        """A byte of the last part now and then, for ever."""
        def answer(handler):
            for part in parts[:-1]:
                handler.wfile.write(part)
            for _ in range(200):  # not for ever: a stand-in ends by itself
                handler.wfile.write(parts[-1])
                handler.wfile.flush()
                time.sleep(0.2)
        return answer

    @staticmethod
    def endless(handler):
        handler.wfile.write(b"HTTP/1.0 200 OK\r\n\r\n")
        for _ in range(2000):
            handler.wfile.write(b" " * 1_000_000)

    def test_a_server_that_answers_slowly_or_without_end(self):
        head = b"HTTP/1.0 200 OK\r\n"
        for name, answer in {"slow line": self.slowly(b"H"), "slow head": self.slowly(head, b"X-A: b\r\n"), "slow body": self.slowly(head + b"\r\n", b" "),
                             "slow with a length": self.slowly(head + b"Content-Length: 100000\r\n\r\n", b" "), "endless": self.endless,
                             "nothing": self.slowly(b"", b"")}.items():
            for path in ("users/me", "users/me/subscriptions"):
                with self.subTest(name=name, path=path):
                    self.zulip.answers = {f"/api/v1/{path}": (200, answer, {})}
                    began = time.monotonic()
                    ran = self.check("NOT READ  ", "no whole answer within 1 seconds" if name != "endless" else "")
                    self.assertLess(time.monotonic() - began, 25)
                    self.assertEqual(ran.text.count("\nNOT READ  "), 3 if path == "users/me" else 2)
                    self.assertIn("Next: Run the same command again in a few minutes.", ran.text)

    def test_the_most_that_is_kept_of_an_answer(self):
        self.zulip.answers = {"/api/v1/users/me/subscriptions": (200, self.endless, {})}
        env = self.site.environment()
        code = ("import resource, subprocess, sys; subprocess.run(sys.argv[1:]); print(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)")
        ran = subprocess.run(["python3", "-c", code, str(self.site.scripts / "agent"), "setup", "helper", "--repository", "example/product", "--check"],
                             env=env, capture_output=True, text=True, timeout=60)
        self.assertLess(int(ran.stdout.splitlines()[-1]), 200_000, "kB at most")

    def test_what_a_program_prints_has_a_limit_of_its_own(self):
        for what in ("cat /dev/zero", "cat /dev/zero >&2"):
            began = time.monotonic()
            with self.assertRaises(subprocess.TimeoutExpired):
                programs.run(["sh", "-c", what], 60, most=1_000_000)
            self.assertLess(time.monotonic() - began, 5)
        self.assertEqual(programs.run(["sh", "-c", "printf a; printf b >&2; exit 3"], 60).stdout, b"a")

    def test_a_program_that_does_not_end_or_prints_without_end(self):
        for tool, how, says in (("gcloud", "sleep 30", "NOT READ  the key"), ("gcloud", "cat /dev/zero", "NOT READ  the key"), ("gh", "sleep 30", "gh gave no answer"),
                                ("gh", "cat /dev/zero", "gh gave no answer"), ("gcloud", "sleep 30 & echo x", "NOT READ  the key")):
            with self.subTest(tool=tool, how=how):
                shim = self.site.shims / tool
                before = shim.read_bytes()
                shim.write_text(f"#!/bin/sh\n{how}\n")
                began = time.monotonic()
                ran = self.site.setup("--check")
                self.assertLess(time.monotonic() - began, 25)
                self.not_ready(ran, says, code=2 if tool == "gh" else 1)
                shim.write_bytes(before)


class WhatItSaysHelps(Whole):
    """Each ending gives one step. It is done here as it says, and the next run is further on."""

    def do(self, ran):
        """Runs the line that `Next` gives."""
        line = re.search(r"^Next: .*\n +(.*)$", ran.text, re.M)[1]
        subprocess.run(["bash", "-c", line], env=self.site.environment(), check=True, capture_output=True)

    def next(self, ran):
        return re.search(r"^Next: (.*)$", ran.text, re.M)[1]

    def test_a_right_that_is_missing_for_a_part(self):
        accounts, keys = "View Service Accounts (roles/iam.serviceAccountViewer)", "Secret Manager Admin (roles/secretmanager.admin)"
        for part, says, role in (("service-accounts", "NOT READ  the accounts", accounts), (f"list {CLAUDE}", f"NOT READ  the key {CLAUDE}", keys),
                                 (f"--secret {BOT}", f"NOT READ  the key {BOT}", keys), (f"list {APP}", f"NOT READ  the key {APP}", keys), ("secrets versions", "NOT READ  the key", keys)):
            for args in ((), ("--check",)):
                with self.subTest(part=part, args=args):
                    site = self.new_site()
                    self.finished()
                    self.google.set(fails={part: "PERMISSION_DENIED: no"})
                    ran = site.setup(*args, enter=0)
                    self.not_ready(ran, says)
                    self.assertEqual(self.next(ran), f"Have person@example.com given the role {role} in the project example-agents, or sign in with an account "
                                     "that has it: gcloud auth login. Then run the same command again.")
                    self.assertNotIn("Press Enter", ran.text)

    def test_a_right_that_is_missing_for_the_storing_only(self):
        self.finished()
        self.google.put(APP, b"another")
        self.google.set(fails={"versions add": "PERMISSION_DENIED: no"})
        ran = self.site.setup()
        self.not_ready(ran, "The app's key could not be stored")
        self.assertRegex(self.next(ran), "^Have person@example.com given the role Secret Manager Admin")

    def test_what_this_command_would_do_is_no_step_while_something_else_stops_it(self):
        self.finished()
        self.google.put(APP, b"another")
        for fails in ({f"list {CLAUDE}": "PERMISSION_DENIED"}, {f"list {CLAUDE}": "INTERNAL"}):
            self.google.set(fails=fails)
            for args in ((), ("--check",)):
                ran = self.site.setup(*args, enter=0)
                self.not_ready(ran, f"another key is stored as {APP}")
                self.assertNotIn("it stores the app's key", ran.text)
        self.google.set(fails={})
        self.assertEqual(self.next(self.site.setup("--check")), "Run the command without --check: it stores the app's key.")
        self.right(self.site.setup())

    def test_a_sign_in_that_he_breaks_off(self):
        self.finished()
        self.google.set(account="", sign_in=None)
        ran = self.site.setup(enter=1)
        self.not_ready(ran, "The sign-in did not finish")
        self.assertEqual(self.next(ran), "Run the same command again: it asks you to sign in to the store of keys.")

    def second_machine(self, app_file=True):
        """All is right, and this machine has no key of the app, or an old one."""
        self.finished()
        if app_file:
            self.site.key.write_text(subprocess.run(["openssl", "genrsa", "2048"], check=True, capture_output=True, text=True).stdout)
        else:
            subprocess.run(["rm", "-r", str(self.site.key.parent.parent)], check=True)

    def test_a_second_machine(self):
        for old in (False, True):
            for args in ((), ("--check",)):
                for looks in (None, 403, 200) if not old else (None,):
                    with self.subTest(old=old, args=args, looks=looks):
                        site = self.new_site()
                        self.second_machine(app_file=old)
                        if looks:
                            site.is_public, site.private_looks = False, looks
                        ran = site.setup(*args, enter=0)
                        self.not_ready(ran)
                        if looks == 403:
                            self.assertIn('click its name, "Advanced", "Make public"', self.next(ran))
                            self.assertNotIn("Delete GitHub App", ran.text)
                            site.is_public = True
                            ran = site.setup(*args, enter=0)
                        self.assertRegex(self.next(ran), "^The store has a key for this app, .* Do not delete the app.")
                        self.assertNotIn("Delete GitHub App", ran.text)
                        self.assertNotIn("Also: ", ran.text)
                        self.do(ran)
                        site.is_public = True
                        self.assertEqual((site.key.read_bytes(), oct(site.key.stat().st_mode & 0o777), oct(site.key.parent.stat().st_mode & 0o777)),
                                         (site.app_file.read_bytes(), "0o600", "0o700"))
                        self.right(site.setup(enter=0))

    def test_a_second_machine_that_cannot_ask_the_store(self):
        for change, step in (({"account": ""}, "Run the command without --check: it asks you to sign in"), ({"fails": {f"list {APP}": "PERMISSION_DENIED"}}, "Have person@example.com given"),
                             ({"fails": {f"list {APP}": "INTERNAL"}}, "Run the same command again in a few minutes.")):
            for old in (False, True):
                with self.subTest(step=step, old=old):
                    self.new_site()
                    self.second_machine(app_file=old)
                    self.google.set(**change)
                    ran = self.site.setup("--check")
                    self.not_ready(ran)
                    self.assertTrue(self.next(ran).startswith(step), ran.text)
                    self.assertNotRegex(ran.text, "Delete GitHub App|New key")

    def test_a_second_machine_and_nothing_stored(self):
        self.second_machine(app_file=False)
        self.google.empty(APP)
        ran = self.site.setup(enter=0)
        self.not_ready(ran, "its key is not on this machine", "If no machine has them, delete the app")
        self.assertNotIn("it stores the app's key", ran.text)


if __name__ == "__main__":
    unittest.main()
