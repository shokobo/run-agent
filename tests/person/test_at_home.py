"""What `prepare --person` and the renewal after it promise a person who starts an agent on their own machine,
against stand-ins for Google and GitHub, with no real key and no real login."""
import contextlib
import json
import os
import pty
import resource
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True
from at_home import Home  # noqa: E402

import hold  # noqa: E402
from common import LIFETIME  # noqa: E402
from standins import heard  # noqa: E402

SETUP = "scripts/agent setup helper --repository example/product"
LOGINS = ("github_app", "gcp_service_account")
KEPT = {".agents/helper/.claude-plugin/plugin.json": '{"name": "helper"}', ".agents/helper/agents/helper.md": "You are the product's helper.\n",
        "skills/count/SKILL.md": "How to count.\n"}


class Case(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.addCleanup(self.end_holders)

    def end_holders(self):
        for process in self.home.holders():
            with contextlib.suppress(ProcessLookupError):
                os.kill(process, signal.SIGKILL)

    def wait(self, true, seconds=15):
        end = time.monotonic() + seconds
        while not true():
            self.assertLess(time.monotonic(), end, "it did not come")
            time.sleep(0.02)

    def ok(self, ran):
        self.assertEqual((ran.returncode, ran.stderr), (0, ""), ran.stdout)
        self.nothing_said(ran)
        return dict(line.split("=", 1) for line in ran.stdout.splitlines())

    def refused(self, *says, args=(), reason="no key", **more):
        """Nothing stays, and nothing secret is said."""
        ran = self.home.start(*args, **more)
        self.assertEqual((ran.returncode, ran.stdout), (1, f"reason={reason}\n"), ran.stderr)
        for text in says:
            self.assertIn(text, ran.stderr)
        self.nothing_said(ran)
        self.nothing_stays()
        return ran.stderr

    def nothing_stays(self):
        for folder in (self.home.inside, self.home.out):
            self.assertEqual(list(folder.iterdir()) if folder.exists() else [], [])
        self.assertEqual(self.home.holders(), {})

    def gone(self):
        self.wait(lambda: not self.home.inside.exists() and not self.home.out.exists() and not self.home.holders())

    def nothing_said(self, ran):
        w = self.home
        places = {"output": (ran.stdout + ran.stderr).encode(), "arguments": w.seen_by("arguments"), "gcloud": b"\n".join(map(str.encode, self.gcloud_arguments())),
                  "gh": (w.folder / "gh.calls").read_bytes() if (w.folder / "gh.calls").exists() else b""}
        for secret in w.secrets():
            for place, text in places.items():
                self.assertNotIn(secret.encode(), text, f"a secret is in the {place}")

    def gcloud_arguments(self):
        file = self.home.google.at.with_name("google.calls")
        return file.read_text().splitlines() if file.exists() else []

    def tree(self, folder):
        """{path: (rights, content)}, with None for a folder's content."""
        return {str(p.relative_to(folder)): (oct(p.stat().st_mode), None if p.is_dir() else p.read_bytes()) for p in (folder, *folder.rglob("*"))}


class TheSameAsInAJob(Case):
    def compare(self):
        """One agent, prepared both ways. Gives what the person's run printed."""
        w = self.home
        job = w.prepare(task="Daily check", app=None, environment={"GITHUB_TOKEN": w.job}, config=(w.product / ".agents/config.yml").read_text(),
                        container=w.folder / "job", outside=w.folder / "job-outside")
        self.assertEqual(job.returncode, 0, job.stderr)
        before = len(w.github_logins)
        said = self.ok(w.start(environment={"AGENT_TASK": "Daily check"}))
        of_job, mine = self.tree(w.folder / "job"), self.tree(w.inside)
        self.assertEqual({path: mode for path, (mode, _) in mine.items()}, {path: mode for path, (mode, _) in of_job.items()})
        logins = {f"keys/{name}" for name in LOGINS}
        self.assertEqual({p: v for p, v in mine.items() if p not in logins}, {p: v for p, v in of_job.items() if p not in logins})
        one, other = ({name: tree[f"keys/{name}"][1].decode() for name in LOGINS} for tree in (of_job, mine))
        self.assertNotEqual(one, other)
        self.assertEqual(len(w.github_logins), before + 1)
        self.assertEqual(w.github_logins[other["github_app"]], w.github_logins[one["github_app"]])
        self.assertEqual(w.github_logins[other["github_app"]], {"repositories": ["product"], "permissions": {"issues": "write", "contents": "read"}})
        self.assertEqual((w.google.state()["logins"][other["gcp_service_account"]], w.logins[one["gcp_service_account"]]), ("agent-helper-run",) * 2)
        printed = dict(line.split("=", 1) for line in job.stdout.splitlines())
        self.assertEqual({**said, "versions": ""}, {**printed, "versions": ""})
        return said

    def test_an_agent_of_the_marketplace(self):
        self.assertNotIn("product", self.compare())

    def test_an_agent_that_the_product_keeps(self):
        w = self.home
        w.git("rm", "-r", "--quiet", "plugins/helper")
        w.commit()
        w.write_product({**KEPT, ".agents/helper/agent.json": json.dumps(w.agent_json)}, links={".agents/helper/skills/count": "../../../skills/count"})
        self.assertEqual(self.compare()["product"], w.started_on)
        self.assertEqual((w.inside / "plugins/helper/skills/count/SKILL.md").read_text(), "How to count.\n")

    def test_the_persons_logins_are_in_neither_folder(self):
        w = self.home
        self.ok(w.start())
        self.assertEqual(sorted(p.name for p in w.out.iterdir()), ["github-app", "renew"])
        self.assertEqual((w.out / "github-app").read_bytes(), w.app_file.read_bytes())
        for folder in (w.inside, w.out):
            for path, (_, content) in self.tree(folder).items():
                for secret in (w.person, w.google_login):
                    self.assertNotIn(secret.encode(), content or b"", path)
        for path, (_, content) in self.tree(w.inside).items():
            self.assertNotIn(b"PRIVATE KEY", content or b"", path)
        for secret in w.secrets():
            self.assertNotIn(secret.encode(), (w.out / "renew").read_bytes())
        self.assertEqual(w.notes, {}, "nothing was asked for with a note of GitHub")
        self.assertFalse((w.home / ".config/gcloud").exists(), "gcloud wrote a log")

    def test_it_reads_the_tip_of_main_and_no_file_here(self):
        w = self.home
        old = w.started_on
        tip = w.write_product({".agents/config.yml": w.CONFIG.replace("a, b", "of main")})
        w.put(".agents/config.yml", "not even a file of this form", at=w.product)
        w.put(".agents/config.yml", "nor this", at=w.folder)
        self.ok(w.start(environment={"GITHUB_SHA": old, "GITHUB_WORKSPACE": str(w.product), "GITHUB_REPOSITORY": "other/one", "GITHUB_REPOSITORY_OWNER_ID": "1", "GITHUB_TOKEN": w.job}))
        self.assertEqual((w.inside / "values/PRODUCT_CHANNEL").read_text(), "of main")
        calls = (w.folder / "gh.calls").read_text()
        self.assertIn(f"config.yml?ref={tip}", calls)
        self.assertIn(f"git/trees/{tip}", calls)

    def test_what_a_run_refuses_is_refused_here_with_the_same_words(self):
        w = self.home
        for change, files in (({"identities": {"github_app": {"issues": "admin"}}}, {}), ({"secrets": ["github-app"]}, {}), ({}, {".agents/helper/agent.json": "{}"}),
                              ({}, {".agents/config.yml": w.CONFIG + "more: 1\n"})):
            with self.subTest(change=change, files=list(files)):
                w.write_market(agent_json=change)
                w.write_product({".agents/config.yml": w.CONFIG, **files})
                job = w.prepare(config=(w.product / ".agents/config.yml").read_text(), container=w.folder / "job", outside=w.folder / "job-outside")
                said = self.refused(reason="no plugin")
                self.assertEqual(said.replace("example/product", "this repository"), job.stderr)
                (w.product / ".agents/helper/agent.json").unlink(missing_ok=True)

    def test_what_is_for_a_job_is_not_taken(self):
        for args in (("--config", "x"), ("--commit", "a" * 40), ("--checkout", "."), ("--owner-id", "1"), ("--github-app", "Iv1.example")):
            self.refused("with --person, the product is read on GitHub", args=args, reason="no plugin")


class WhatIsMissing(Case):
    """Each is named, with what to do, as `agent setup` names it."""

    def test_no_login_at_github(self):
        self.home.hosts.unlink()
        self.refused("gh gave no answer. Look at: gh auth status")
        self.home.hosts.write_text(self.home.person)
        self.home.me = {"login": "helper[bot]", "id": 1, "type": "Bot"}
        self.refused("gh has no login of a person here. Look at: gh auth status")

    def test_no_login_at_the_store(self):
        self.home.google.set(account=None)
        self.refused("You are not signed in to the store of keys: gcloud has no login of yours.\n", f"This opens its sign-in: {SETUP}\n")
        self.home.google.set(account="robot@example-agents.iam.gserviceaccount.com")
        self.refused("gcloud is signed in as a service account, and this needs a login of yours")

    def test_a_login_that_has_ended(self):
        self.home.google.set(fails={"describe": "There was a problem refreshing your current auth tokens: Reauthentication failed."})
        self.refused("You are not signed in to the store of keys: Google does not accept the login that gcloud has", f"This opens its sign-in: {SETUP}\n")

    def test_no_right_to_a_key(self):
        self.home.google.set(fails={"access 1 --secret agent-helper-claude": "PERMISSION_DENIED: no"})
        self.refused("key agent-helper-claude: Google refuses it to person@example.com", "given the role Secret Manager Admin")

    def test_no_key(self):
        w = self.home
        for name, says in (("claude", "To make a new one, run: claude setup-token."), ("zulip", "Zulip gives it out"), ("chat", "the agent's plugin says: plugins/helper/ of the marketplace")):
            with self.subTest(name):
                before = w.google.state()
                w.google.empty(f"agent-helper-{name}")
                self.refused(f"nothing is stored yet as agent-helper-{name}.\n", says, f"gcloud secrets versions add agent-helper-{name} --project example-agents --data-file=FILE")
                w.google.write(before)
        w.google.empty("agent-helper-github-app")
        self.refused("nothing is stored yet as agent-helper-github-app.\n", f"This makes the agent's GitHub app and stores its key: {SETUP}\n")

    def test_no_place_in_the_store(self):
        w = self.home
        state = w.google.state()
        w.google.set(accounts={"agent-helper": False})
        self.refused("Google has no account agent-helper-run.\n", "Apply the product's own set-up of the store first")
        del state["secrets"]["agent-helper-claude"]
        w.google.write(state)
        self.refused("Google has no key agent-helper-claude.\n", "Apply the product's own set-up of the store first")

    def test_an_agent_that_was_stopped_stays_stopped(self):
        for name in ("agent-helper", "agent-helper-run"):
            self.home.google.set(accounts={"agent-helper": False, "agent-helper-run": False, name: True})
            self.refused(f"the account {name} is disabled, which stops the agent", "To let it work again, run: gcloud iam service-accounts enable")
        self.assertNotIn("access", " ".join(self.gcloud_arguments()), "no key was read")

    def test_no_app(self):
        self.home.apps = {}
        self.refused("the GitHub app example-helper: there is none that you can see.\n", f"This makes it: {SETUP}\n")
        self.home.apps = {"example-helper": {"slug": "example-helper", "client_id": "Iv1.example", "owner": {"login": "somebody"}}}
        self.refused("it does not belong to shokobo, so it is not used")

    def test_an_app_that_github_refuses(self):
        self.home.owner = 1
        self.refused("it belongs to another owner than the repository of this run.\n", f"This says what is not right: {SETUP} --check\n")

    def test_no_repository(self):
        self.refused("the repository example/nothing: refused with status 404", args=("--repository", "example/nothing"))

    def test_an_owner_without_the_right_to_the_agents_google_account(self):
        w = self.home
        w.google.set(may_act_as=[])
        self.refused("a login as agent-helper-run: Google refuses it to person@example.com.\n",
                     "given the role Service Account Token Creator (roles/iam.serviceAccountTokenCreator) on the account agent-helper-run@example-agents.iam.gserviceaccount.com, and on no other",
                     "does not have this right by being its owner")
        self.assertEqual(w.github_logins, {})
        w.write_market(agent_json={"identities": {"github_app": {"contents": "read"}}})
        self.ok(w.start())  # who has no such account needs no such right
        self.assertEqual(sorted(p.name for p in (w.inside / "keys").iterdir()), ["chat", "claude", "github_app"])


class AsLongAsItLasts(Case):
    def setUp(self):
        super().setUp()
        self.ok(self.home.start())
        plan = json.loads((self.home.out / "renew").read_text())
        (self.home.out / "renew").write_text(json.dumps(plan | {"ends": time.time() - 24 * LIFETIME}))

    def renewed(self, name, **more):
        ran = self.home.renew(name, **more)
        self.assertEqual((ran.returncode, ran.stderr), (0, ""))
        for secret in self.home.secrets():
            self.assertNotIn(secret.encode(), self.home.seen_by("arguments"))
        said = json.loads(ran.stdout)
        self.assertAlmostEqual(said["ends"], time.time() + LIFETIME, delta=30)
        return said["login"]

    def test_github_for_more_than_a_day_without_the_person(self):
        """Each half an hour, with neither of their programs and neither of their logins on the machine."""
        w = self.home
        w.hosts.unlink()
        w.google.set(account=None, login="")
        for name in ("gh", "gcloud"):
            (w.shims / name).write_text(f"#!/bin/sh\necho {name} >>{w.folder}/asked\nexit 1\n")
        before, outside = len(w.github_logins), self.tree(w.out)
        logins = [self.renewed("github_app") for _ in range(50)]
        self.assertEqual((len(set(logins)), len(w.github_logins) - before), (50, 50))
        self.assertEqual({json.dumps(w.github_logins[login]) for login in logins}, {json.dumps({"repositories": ["product"], "permissions": {"issues": "write", "contents": "read"}})})
        self.assertFalse((w.folder / "asked").exists())
        self.assertEqual(self.tree(w.out), outside)

    def test_google_with_the_login_that_gcloud_has_then(self):
        w = self.home
        login = self.renewed("gcp_service_account")
        self.assertEqual(w.google.state()["logins"][login], "agent-helper-run")
        for state, says in (({"account": None}, "You are not signed in to the store of keys"), ({"may_act_as": []}, "Google refuses it to person@example.com")):
            before = w.google.state()
            w.google.set(**state)
            ran = w.renew("gcp_service_account")
            self.assertEqual((ran.returncode, ran.stdout), (1, ""))
            self.assertRegex(ran.stderr, r"\Arenew: [^\n]+\n\Z")
            self.assertIn(says, ran.stderr)
            self.nothing_said(ran)
            w.google.write(before)
            self.renewed("gcp_service_account")  # the next try, once it is right again

    def test_no_login_that_reads_the_keys_is_kept_or_renewed(self):
        said = json.loads(self.home.renew("--list").stdout)
        self.assertEqual((said["container"], said["outside"]), (["gcp_service_account", "github_app"], []))
        ran = self.home.renew("store")
        self.assertEqual((ran.returncode, ran.stderr), (1, "renew: this run has no such login to renew\n"))

    def test_a_crash_while_it_renews_stores_nothing(self):
        for file in self.home.seen.iterdir():
            file.unlink()
        self.renewed("github_app")
        self.assertRegex(self.home.seen_by("limits", "openssl").decode(), r"Max core file size +[01] +[01] ")


class NothingIsLeft(Case):
    def shell(self, then="sleep 60"):
        """A person's shell in a terminal of its own, which starts the agent and goes on. Gives it and the terminal."""
        w = self.home
        command, env = w.command("--person")
        command[command.index("--caller") + 1] = "$$"
        script = w.folder / "start.sh"
        script.write_text(" ".join(command) + f" >{w.folder}/said 2>&1 || exit 1\necho >{w.folder}/filled\n{then}\n")
        (w.folder / "filled").unlink(missing_ok=True)
        pid, terminal = pty.fork()
        if not pid:
            heard()
            os.execve("/bin/bash", ["bash", str(script)], env)
        return pid, terminal

    def test_however_the_run_ends(self):
        w = self.home

        def by(number):
            return lambda pid, terminal: os.kill(pid, number)
        ways = {"Ctrl-C": lambda pid, terminal: os.write(terminal, b"\x03"), "a closed terminal": lambda pid, terminal: os.close(terminal),
                "SIGTERM": by(signal.SIGTERM), "SIGKILL": by(signal.SIGKILL)}
        for name, end in ways.items():
            with self.subTest(name):
                pid, terminal = self.shell()
                self.wait((w.folder / "filled").exists)
                self.assertTrue((w.out / "github-app").exists() and (w.inside / "keys/claude").exists())
                self.assertEqual(len(w.holders()), 1)
                end(pid, terminal)
                os.waitpid(pid, 0)
                self.gone()
                with contextlib.suppress(OSError):
                    os.close(terminal)

    def test_a_run_that_ends_by_itself(self):
        pid, terminal = self.shell(then="true")
        os.waitpid(pid, 0)
        self.gone()
        os.close(terminal)

    def test_a_stop_while_keys_are_read(self):
        w = self.home
        for number, whom in ((signal.SIGINT, "prepare"), (signal.SIGKILL, "prepare"), (signal.SIGHUP, "shell"), (signal.SIGKILL, "shell")):
            with self.subTest(number=number.name, whom=whom):
                hangs = w.google.at.with_name("google.hangs")
                hangs.unlink(missing_ok=True)
                w.google.set(hangs="access 1 --secret agent-helper-github-app")
                pid, terminal = self.shell()
                self.wait(hangs.exists)
                self.assertTrue((w.inside / "keys/claude").exists())
                at = pid if whom == "shell" else int(subprocess.run(["pgrep", "-P", str(pid), "-f", "prepare"], capture_output=True, text=True).stdout.split()[0])
                os.kill(at, number)
                os.waitpid(pid, 0)
                self.wait(lambda: not self.home.holders())
                self.wait(lambda: not [p for f in (w.inside, w.out) if f.exists() for p in f.iterdir()])
                self.assertFalse((w.folder / "filled").exists())
                os.close(terminal)

    def test_who_removes_the_keys_is_there_before_any_is_read(self):
        w = self.home
        w.google.set(hangs="access 1 --secret agent-helper-claude")
        command, env = w.command("--person")
        ran = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.wait(w.google.at.with_name("google.hangs").exists)
        (holder,) = w.holders()
        os.kill(holder, signal.SIGKILL)
        w.google.set(hangs="")
        subprocess.run(["pkill", "-f", "^sleep 30$", "-s", str(os.getsid(ran.pid))])
        out, said = ran.communicate(timeout=60)
        self.assertEqual((ran.returncode, out), (1, "reason=no key\n"), said)
        self.nothing_stays()

    def test_it_ends_when_the_caller_has_emptied_both(self):
        w = self.home
        self.ok(w.start())
        self.assertEqual(len(w.holders()), 1)
        for folder in (w.inside, w.out):
            subprocess.run(["rm", "-r", str(folder)], check=True)
        self.wait(lambda: not w.holders())


class NoKeyOnADisk(Case):
    def test_folders_on_a_disk_are_refused_before_anything_is_asked(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as disk:
            if subprocess.run(["stat", "-f", "-c", "%T", disk], capture_output=True, text=True).stdout.strip() in ("tmpfs", "ramfs"):
                self.skipTest("/var/tmp is in memory here")
            for option in ("--container", "--outside"):
                self.refused(f"{disk}/x is not in memory, so no key is put there", args=(option, f"{disk}/x"))
        self.assertEqual((self.home.requests, self.gcloud_arguments()), ([], []))

    def test_what_stays_outside_is_kept_out_of_the_swap_space(self):
        self.ok(self.home.start())
        (state,) = self.home.holders().values()
        pages = len(list(self.home.out.iterdir())) * resource.getpagesize() // 1024
        self.assertIn(f"VmLck:\t{pages:8} kB", state)

    def test_a_key_is_locked_before_it_is_written(self):
        def now():
            return int(Path("/proc/self/status").read_text().split("VmLck:")[1].split()[0])
        before, file = now(), self.home.memory / "key"
        hold.write(file, b"k" * 1700)
        self.assertEqual((file.read_bytes(), file.stat().st_mode & 0o777), (b"k" * 1700, 0o600))
        self.assertGreater(now(), before)

    @unittest.skipIf(os.geteuid() == 0, "root may lock whatever the limit is")
    def test_a_machine_that_lets_nothing_be_locked(self):
        command, env = self.home.command("--person")
        ran = subprocess.run(command, env=env, capture_output=True, text=True, preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_MEMLOCK, (0, 0)))
        self.assertEqual((ran.returncode, ran.stdout), (1, "reason=no key\n"))
        self.assertIn("a key cannot be kept out of this machine's swap space", ran.stderr)
        self.nothing_stays()

    def test_a_crash_stores_nothing(self):
        self.ok(self.home.start())
        for name in ("git", "openssl"):
            self.assertRegex(self.home.seen_by("limits", name).decode(), r"Max core file size +[01] +[01] ")


if __name__ == "__main__":
    unittest.main()
