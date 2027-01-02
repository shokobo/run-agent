"""What `scripts/prepare` promises, against stand-ins for Google and GitHub, with no real key.

Run all tests: python3 -m unittest discover -s tests
"""
import base64
import contextlib
import json
import os
import random
import shlex
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent.parent / "scripts/lib")]
sys.dont_write_bytecode = True
import definition  # noqa: E402
import identities  # noqa: E402
import settings  # noqa: E402
from common import Stop  # noqa: E402
from plugins import Marketplace  # noqa: E402
from standins import GIT_ENV, PROVIDER, ROOT, World, heard  # noqa: E402

HOSTILE = ["../../x", "a/b", "/etc/passwd", "$(touch canary)", "`touch canary`", "x; touch canary", "x\ntouch canary", "'\"; touch canary #",
           "", ".", "..", "-x", "a b", "a\\b", "${HOME}", "x" * 200]


class Case(unittest.TestCase):
    def setUp(self):
        self.world = World()
        self.addCleanup(self.world.close)

    def files(self, folder):
        return {str(p.relative_to(folder)): p.read_bytes() for p in sorted(folder.rglob("*")) if not p.is_dir()}

    def ok(self, ran):
        self.assertEqual((ran.returncode, ran.stderr), (0, ""), ran.stdout)
        return dict(line.split("=", 1) for line in ran.stdout.splitlines())

    def stopped(self, ran, reason, says=""):
        """One reason, both folders empty again, nothing run, and no secret said."""
        self.assertEqual((ran.returncode, ran.stdout), (1, f"reason={reason}\n"), ran.stderr)
        self.assertTrue(ran.stderr.startswith(f"prepare: {reason}: ") and ran.stderr.count("\n") == 1, ran.stderr)
        self.assertIn(says, ran.stderr)
        for folder in (self.world.container, self.world.outside):
            self.assertEqual(list(folder.iterdir()) if folder.exists() else [], [])
        self.assertFalse(self.world.canary.exists())
        self.nothing_said(ran)

    def nothing_said(self, ran):
        said = {"output": (ran.stdout + ran.stderr).encode(), "arguments": self.world.seen_by("arguments")}
        for secret in self.world.secrets():
            for place, text in said.items():
                self.assertNotIn(secret.encode(), text, f"a secret is in the {place}")


class TwoFolders(Case):
    def test_the_container_gets_its_keys_logins_plugins_values_and_task(self):
        w = self.world
        out = self.ok(w.prepare(task="Daily check"))
        self.assertEqual(out, {"image": "shokobo-agent", "result": "github_workflow_artifact", "marketplace": w.git("rev-parse", "main"),
                               "versions": "chat 1, claude 1, github-app 1, zulip 1"})
        files = self.files(w.container)
        self.assertEqual(sorted(files), [
            "keys/chat", "keys/claude", "keys/gcp_service_account", "keys/github_app", "keys/zulip_bot",
            "plugins/common/.claude-plugin/plugin.json", "plugins/common/agents/common.md",
            "plugins/helper/.claude-plugin/plugin.json", "plugins/helper/agent.json", "plugins/helper/agents/helper.md",
            "plugins/helper/skills/backlog/SKILL.md", "plugins/helper/skills/backlog/tools/count",
            "task", "values/PRODUCT_CHANNEL"])
        self.assertEqual(files["keys/claude"], w.keys["agent-helper-claude"])
        self.assertEqual(files["keys/chat"], w.keys["agent-helper-chat"])
        self.assertEqual(files["keys/zulip_bot"], w.keys["agent-helper-zulip"])
        self.assertEqual(w.logins[files["keys/gcp_service_account"].decode()], "agent-helper-run")
        self.assertEqual(w.github_logins[files["keys/github_app"].decode()],
                         {"repositories": ["product"], "permissions": {"issues": "write", "contents": "read"}})
        self.assertEqual((files["values/PRODUCT_CHANNEL"], files["task"]), (b"a, b", b"Daily check"))

    def test_nothing_that_fetched_the_keys_is_in_the_containers_folder(self):
        w = self.world
        w.marketplace_key = "marked-marketplace-key"
        w.keys["agent-helper-marketplace"] = b"marked-marketplace-key\n"
        self.ok(w.prepare("agents_key: marketplace\n" + w.CONFIG, task="t"))
        outside = self.files(w.outside)
        self.assertEqual(sorted(outside), ["github-app", "login", "renew"])
        self.assertEqual(w.logins[outside["login"].decode()], "agent-helper")
        own = [login for login, account in w.logins.items() if account == "agent-helper"]
        kept_back = [w.ask, *w.notes, *w.runs, *own, w.marketplace_key, w.basic(), "PRIVATE KEY",
                     *[line for line in w.app_file.read_text().splitlines() if line],
                     *[v.decode() for k, v in w.keys.items() if k.endswith("-unlisted") or k.startswith("agent-other")]]
        self.assertTrue(w.notes and w.runs and own)
        for path, content in self.files(w.container).items():
            for secret in kept_back:
                self.assertNotIn(secret.encode(), content, path)
        self.assertFalse([p for p in w.container.rglob("*") if p.is_symlink()])

    def test_only_the_caller_can_open_what_is_written(self):
        w = self.world
        self.ok(w.prepare(task="t"))
        for folder in (w.container, w.outside):
            for path in (folder, *folder.rglob("*")):
                self.assertEqual(path.stat().st_mode & 0o077, 0, path)

    def test_an_agent_that_asks_for_less_gets_less(self):
        w = self.world
        w.agent_json |= {"identities": {}, "secrets": ["claude"], "image": "tiny"}
        w.write_market()
        self.assertEqual(self.ok(w.prepare(w.CONFIG.split("settings:")[0]))["image"], "tiny")
        self.assertEqual([p for p in self.files(w.container) if not p.startswith("plugins/")], ["keys/claude"])
        self.assertEqual(list(self.files(w.outside)), ["login", "renew"])
        self.assertEqual(w.github_logins, {})
        self.assertNotIn("agent-helper-run", w.logins.values())

    def test_an_agent_that_hands_over_files_says_so(self):
        w = self.world
        for asks, says in ((True, "yes"), (False, None), (None, None)):
            with self.subTest(asks=asks):
                w.write_market(agent_json={} if asks is None else {"files": asks})
                self.assertEqual(self.ok(w.prepare(container=w.folder / f"c{asks}", outside=w.folder / f"o{asks}")).get("files"), says)

    def test_the_program_for_its_output_is_put_aside_as_it_was_read(self):
        w = self.world
        w.keys["agent-helper-posts"] = b"marked-posts"
        for keys in (["posts"], []):
            with self.subTest(keys=keys):
                w.write_market({"plugins/helper/after/main.py": "first\n", "plugins/helper/after/rules/one.py": "second\n"}, agent_json={"after": {"secrets": keys}})
                out = self.ok(w.prepare(container=w.folder / f"c{len(keys)}", outside=w.folder / f"o{len(keys)}"))
                self.assertEqual((out["after"], out["versions"]), ("yes", "chat 1, claude 1, github-app 1, zulip 1"))
                files = self.files(w.outside)
                plan = json.loads(files.pop("program/plan"))
                self.assertEqual(sorted(files), ["github-app", "login", "program/after/main.py", "program/after/rules/one.py", "renew"])
                self.assertEqual((files["program/after/main.py"], files["program/after/rules/one.py"]), (b"first\n", b"second\n"))
                self.assertEqual((plan["agent"], plan["secrets"], plan["values"]), ("helper", keys, {"PRODUCT_CHANNEL": "a, b"}))
                for path, content in (self.files(w.container) | files).items():
                    self.assertNotIn(b"marked-posts", content, path)
        self.assertFalse([p for _, p, _ in w.requests if "agent-helper-posts" in p])
        w.git("rm", "-r", "--quiet", "plugins/helper/after/main.py")
        w.commit()
        self.stopped(w.prepare(), "no plugin", "the plugin helper has no after/main.py")

    def test_another_agents_settings_are_not_used(self):
        w = self.world
        others = """  other:
    values: { PRODUCT_OTHERS: "marked-others", PRODUCT_CHANNEL: "marked-others" }
"""
        for config in (w.CONFIG + others, w.CONFIG.replace("settings:\n", "settings:\n" + others)):
            with self.subTest(config=config):
                n = len(list(w.folder.iterdir()))
                self.ok(w.prepare(config, container=w.folder / f"c{n}", outside=w.folder / f"o{n}"))
                values = {k: v for k, v in self.files(w.container).items() if k.startswith("values/")}
                self.assertEqual(values, {"values/PRODUCT_CHANNEL": b"a, b"})
        # And an agent without settings gets nothing from the one that has them.
        w.write_market(agent_json={"identities": {}, "secrets": ["claude"]})
        self.ok(w.prepare(w.CONFIG.split("  helper:")[0] + others, container=w.folder / "c", outside=w.folder / "o"))
        self.assertEqual([p for p in self.files(w.container) if not p.startswith("plugins/")], ["keys/claude"])

    def test_folders_that_are_not_two_empty_ones_are_refused(self):
        w = self.world
        for container, outside in (("a", "a"), ("a", "a/b"), ("a/b", "a")):
            with self.subTest(container=container, outside=outside):
                (w.folder / "a").mkdir(exist_ok=True)
                ran = w.prepare(container=w.folder / container, outside=w.folder / outside)
                self.assertEqual((ran.returncode, ran.stdout), (1, "reason=no key\n"))
                subprocess.run(["rm", "-r", str(w.folder / "a")], check=True)
        (w.folder / "real").mkdir()
        (w.folder / "link").symlink_to(w.folder / "real")
        self.assertEqual(w.prepare(container=w.folder / "real", outside=w.folder / "link").returncode, 1)
        (w.folder / "real/mine").write_text("keep")
        self.assertEqual(w.prepare(container=w.folder / "real").returncode, 1)
        self.assertEqual((w.folder / "real/mine").read_text(), "keep")
        self.assertEqual(w.requests, [])

    def test_a_folder_that_was_open_to_others_is_closed(self):
        w = self.world
        for name in ("in", "out"):
            (w.folder / name).mkdir()
            (w.folder / name).chmod(0o755)
        self.ok(w.prepare(container=w.folder / "in", outside=w.folder / "out"))
        self.assertEqual([(w.folder / name).stat().st_mode & 0o777 for name in ("in", "out")], [0o700, 0o700])


class HoweverItEnds(Case):
    """Nothing more is fetched, nothing fetched stays, and nothing that was started runs on."""

    def setUp(self):
        super().setUp()
        self.token = f"30.{random.randrange(10**9)}"  # marks the store's own process
        store = self.world.scripts / "stores/slow"
        store.write_text(f"""#!/bin/sh
echo "$2" >>{self.world.folder}/asked
case "$1 $2" in
"login ") echo x >"$STORE_FOLDER/login" ;;
"read agent-helper-chat") sleep {self.token}; echo late ;;
*) echo marked ;;
esac
""")
        store.chmod(0o755)
        self.config = "product: example\nagents: main\nstore: { kind: slow }\n"

    def start(self, wrap=None, until="keys/claude", config=None):
        """`prepare`, as a step's own command or under a shell, when it is in the middle of its work."""
        w = self.world
        command, env = w.command(config or self.config)
        if wrap:
            script = w.folder / "step.sh"
            script.write_text(wrap.replace("PREPARE", shlex.join(command).replace(f"--caller={os.getpid()}", "--caller=$$")) + "\necho went on\n")
            command = ["bash", "-e", str(script)]
        run = subprocess.Popen(command, env=env, cwd=w.folder, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, preexec_fn=heard)
        self.addCleanup(lambda: (run.kill(), run.communicate()))
        self.wait(lambda: (w.container / until).exists() if isinstance(until, str) else until())
        return run

    def wait(self, true, seconds=20):
        end = time.monotonic() + seconds
        while not true():
            self.assertLess(time.monotonic(), end, "it did not come")
            time.sleep(0.01)

    def processes(self, *words):
        """{process: its command} of those that name this test's folder, services or store."""
        found = {}
        for at in Path("/proc").glob("[0-9]*/cmdline"):
            try:
                line = at.read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
            except OSError:
                continue
            if any(word in line for word in words or (str(self.world.folder), self.world.address, self.token)):
                found[int(at.parent.name)] = line
        return found

    def nothing_stays(self, seconds=2.0):
        w = self.world
        folders = (w.container, w.outside)
        self.wait(lambda: not self.processes(), seconds)
        self.assertEqual([str(p) for folder in folders for p in folder.iterdir()], [])
        asked = (w.folder / "asked").read_text()
        time.sleep(0.3)
        self.assertEqual([str(p) for folder in folders for p in folder.iterdir()], [])
        self.assertEqual((w.folder / "asked").read_text(), asked)

    def test_as_github_cancels_a_step(self):
        # https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-cancellation
        # SIGINT to the step's shell, SIGTERM 7.5 seconds later. The slow key takes 30.
        run = self.start("PREPARE")
        run.send_signal(signal.SIGINT)
        time.sleep(7.5)
        run.send_signal(signal.SIGTERM)
        self.nothing_stays()
        self.assertNotIn("went on", run.communicate(timeout=10)[0])

    def test_whichever_process_gets_the_signal(self):
        for wrap in ("PREPARE", "exec PREPARE", "bash -c 'PREPARE; true'", "(PREPARE; true); true", "timeout 60 PREPARE"):
            for sent in (signal.SIGTERM, signal.SIGKILL, signal.SIGHUP):
                with self.subTest(wrap=wrap, sent=sent.name):
                    run = self.start(wrap)
                    run.send_signal(sent)
                    self.nothing_stays()
                    run.communicate(timeout=10)

    def test_a_signal_to_prepare_itself(self):
        for sent in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
            with self.subTest(sent=sent.name):
                run = self.start()
                run.send_signal(sent)
                out, said = run.communicate(timeout=10)
                self.assertEqual((run.returncode, out, said), (128 + sent, "", "prepare: cancelled, and both folders are empty\n"))
                self.nothing_stays(0.5)

    def test_any_of_its_processes_is_killed(self):
        w = self.world
        for n in range(3):
            with self.subTest(process=n):
                run = self.start()
                own = sorted(self.processes(str(w.scripts / "prepare")))
                self.assertEqual(len(own), 3, "the keeper, the watcher and the worker")
                os.kill(own[n], signal.SIGKILL)
                out, said = run.communicate(timeout=10)
                self.nothing_stays()
                self.assertNotEqual(run.returncode, 0)
                if own[n] != run.pid:
                    self.assertEqual((out, said.count("\n")), ("reason=no key\n", 1))
                    self.assertIn("that watches over the run has ended" if own[n] == own[1] else "ended from outside", said)

    def test_one_outcome_whenever_the_watcher_is_killed(self):
        w = self.world
        (w.scripts / "stores/slow").write_text("#!/bin/sh\n[ $1 = login ] || echo marked\n")
        w.write_market(agent_json={"identities": {}})
        outcomes = set()
        for n in range(30):
            command, env = w.command(self.config, container=w.folder / f"c{n}", outside=w.folder / f"o{n}")
            run = subprocess.Popen(command, env=env, cwd=w.folder, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.wait(lambda: (w.container / "plugins").exists() or run.poll() is not None)
            own = sorted(set(self.processes(str(w.scripts / "prepare"))) - {run.pid})
            time.sleep(n * 0.01)
            if own:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(own[0], signal.SIGKILL)
            out, _ = run.communicate(timeout=20)
            left = bool([*w.container.iterdir(), *w.outside.iterdir()])
            outcomes.add((run.returncode, out.split("=")[0], "reason" in out, left))
        self.assertLessEqual(outcomes, {(0, "image", False, True), (1, "reason", True, False)})
        self.assertIn((1, "reason", True, False), outcomes)

    def test_a_caller_that_is_gone_before_it_begins(self):
        w = self.world
        for wrap in ("(sleep 0.4; exec PREPARE); true", "(sleep 0.4; PREPARE; true); true"):
            with self.subTest(wrap=wrap):
                run = self.start(wrap, until=lambda: self.processes("sleep 0.4"))
                run.kill()
                out, said = run.communicate(timeout=20)
                self.assertEqual(out, "reason=no key\n")
                self.assertIn("--caller", said)
                self.assertFalse((w.folder / "asked").exists())
                self.assertEqual([*w.container.iterdir(), *w.outside.iterdir()], [])

    def test_a_caller_killed_at_any_moment_of_the_start(self):
        w = self.world
        (w.folder / "asked").touch()
        for n in range(12):
            with self.subTest(after=n * 0.01):
                run = self.start("PREPARE", until=lambda: True)
                time.sleep(n * 0.01)
                run.kill()
                run.communicate(timeout=20)
                for folder in (w.container, w.outside):  # it may have ended before it made them
                    folder.mkdir(exist_ok=True)
                self.nothing_stays()

    def test_a_caller_that_is_none(self):
        w = self.world
        command, env = w.command()
        for caller, says in (("999999999", "not above this one"), ("0", "not above this one"), ("$$", "number of a process"), ("-1", "number of a process")):
            with self.subTest(caller=caller):
                ran = subprocess.run([f"--caller={caller}" if a.startswith("--caller") else a for a in command], env=env, cwd=w.folder,
                                     capture_output=True, text=True, timeout=60)
                self.stopped(ran, "no key", says)
        self.assertEqual(w.requests, [])

    def test_more_signals_do_not_break_off_the_clean_up(self):
        w = self.world
        for sent in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            with self.subTest(sent=sent.name):
                run = self.start()
                for n in range(3000):  # so that emptying the folder takes a while
                    (w.outside / f"f{n}").write_text("x")
                count = 0
                while run.poll() is None:
                    run.send_signal(sent)
                    count += 1
                    time.sleep(0.001)
                self.assertGreater(count, 3)
                run.communicate()
                self.nothing_stays(0.5)

    def test_git_leaves_no_process_with_the_marketplaces_key(self):
        w = self.world
        w.market_hangs = True
        config = "agents_key: marketplace\n" + self.config

        def asking():
            return self.processes(w.address)
        for sent in (signal.SIGTERM, signal.SIGINT, signal.SIGKILL):
            with self.subTest(sent=sent.name):
                run = self.start(until=asking, config=config)
                run.send_signal(sent)
                run.communicate(timeout=10)
                self.nothing_stays()
        with self.subTest("git takes too long"):
            file = w.scripts / "lib/plugins.py"
            text = file.read_text()
            self.assertEqual(text.count("*args], 300,"), 1)
            file.write_text(text.replace("*args], 300,", "*args], 1,"))
            self.stopped(w.prepare(config), "no plugin")
            self.nothing_stays(0.5)

    def test_nobody_is_there_to_hear_that_it_worked(self):
        w = self.world
        command, env = w.command()
        read, write = os.pipe()
        os.close(read)
        run = subprocess.run(command, env=env, cwd=w.folder, stdout=write, stderr=subprocess.PIPE, timeout=60)
        os.close(write)
        self.assertNotEqual(run.returncode, 0)
        self.assertEqual([*w.container.iterdir(), *w.outside.iterdir()], [])


class OnlyItsOwn(Case):
    def test_another_agents_name_opens_nothing(self):
        # The workflow is helper's, and names another agent.
        self.stopped(self.world.prepare(agent="other"), "no key", "a login as agent-other: refused with status 403")

    def test_a_key_the_store_refuses_or_does_not_have(self):
        w = self.world
        for value in (None, b"", b" \n"):
            with self.subTest(value=value):
                w.keys.pop("agent-helper-chat", None)
                if value is not None:
                    w.keys["agent-helper-chat"] = value
                self.stopped(w.prepare(), "no key", "the key agent-helper-chat")

    def test_a_job_that_may_not_ask_for_the_note(self):
        self.stopped(self.world.prepare(environment={"ACTIONS_ID_TOKEN_REQUEST_URL": None}), "no key", "id-token: write")

    def test_each_refusal_on_the_way_stops_the_run_without_a_word_of_the_answer(self):
        w = self.world
        real = w.answer
        for part, reason in (("/note", "no key"), ("/v1/token", "no key"), ("agent-helper@", "no key"), ("agent-helper-run@", "no key"),
                             ("github-app/", "no key"), ("/installation", "no key"), ("access_tokens", "no key")):
            for status, answer in ((500, None), (200, {}), (200, ["x"])):
                with self.subTest(part=part, status=status, answer=answer):
                    w.answer = lambda m, url, login, body, p=part, s=status, a=answer: (s, a) if p in url.path else real(m, url, login, body)
                    self.stopped(w.prepare(), reason)

    def test_no_login_follows_a_redirect(self):
        w = self.world
        for part in ("/note", "/v1/token", "generateAccessToken", "secrets/", "/installation", "access_tokens"):
            with self.subTest(part=part):
                w.redirect = part
                self.stopped(w.prepare(), "no key", "status 307")
        self.assertNotIn("/elsewhere", [path for _, path, _ in w.requests])


class GitHubLogin(Case):
    def test_a_login_other_than_asked_for_is_refused_and_ended(self):
        w = self.world
        rights = {"issues": "write", "contents": "read", "metadata": "read"}
        product = {"full_name": "example/product"}
        for change in ({"permissions": rights | {"actions": "read"}}, {"permissions": rights | {"contents": "write"}},
                       {"permissions": rights | {"metadata": "write"}}, {"permissions": {"metadata": "read"}}, {"permissions": None},
                       {"repositories": [product, {"full_name": "example/second"}]}, {"repositories": [{"full_name": "example/second"}]},
                       {"repositories": []}, {"repositories": None}, {"repositories": [product, "x"]}, {"repository_selection": "all"}):
            with self.subTest(change=change):
                w.change = lambda made, c=change: made | c
                w.ended.clear()
                self.stopped(w.prepare(), "no key", "other rights or repositories")
                self.assertEqual(w.ended, [list(w.github_logins)[-1]])

    def test_no_repository_no_login(self):
        for repository in ("", "product", "example/product/x", "example/..", "example/$(touch canary)", "../x"):
            with self.subTest(repository=repository):
                self.stopped(self.world.prepare(repository=repository), "no key", "OWNER/NAME")

    def test_an_app_key_that_cannot_sign(self):
        self.world.keys["agent-helper-github-app"] = b"marked-not-a-key"
        self.stopped(self.world.prepare(), "no key", "cannot sign")

    def test_without_the_apps_id_or_the_owners(self):
        w = self.world
        self.stopped(w.prepare(app=None), "no key", "GITHUB_TOKEN is needed to look it up, or --github-app")
        self.stopped(w.prepare(environment={"GITHUB_REPOSITORY_OWNER_ID": None}), "no key", "--owner-id is needed")
        for app in HOSTILE:
            with self.subTest(app=app):
                self.stopped(w.prepare(app=app), "no key", "not a client id")
        for owner in ("x", "-1", "4242\n", "1e3", "\u0664"):
            with self.subTest(owner=owner):
                self.stopped(w.prepare(environment={"GITHUB_REPOSITORY_OWNER_ID": owner}), "no key", "must be a number")
        # An agent without that identity needs neither.
        w.write_market(agent_json={"identities": {}})
        self.ok(w.prepare(app=None, environment={"GITHUB_REPOSITORY_OWNER_ID": None}))

    def test_the_app_is_found_by_its_name_with_the_jobs_own_login(self):
        w = self.world
        job = {"GITHUB_TOKEN": w.job}
        ran = w.prepare(app=None, environment=job)
        self.ok(ran)
        self.nothing_said(ran)
        self.assertEqual([(path, login) for _, path, login in w.requests if path.startswith("/apps/")], [("/apps/example-helper", w.job)])
        self.assertEqual(json.loads((w.outside / "renew").read_text())["github_app"], "Iv1.example")
        for name in ("git", "openssl"):
            self.assertNotIn(w.job.encode(), w.seen_by("environment", name))
        for folder in (w.container, w.outside):
            for path, content in self.files(folder).items():
                self.assertNotIn(w.job.encode(), content, path)

    def test_no_app_is_looked_up_for_an_agent_without_one(self):
        w = self.world
        w.write_market(agent_json={"identities": {"zulip_bot": {}}})
        self.ok(w.prepare(app=None, environment={"GITHUB_TOKEN": w.job}))
        self.assertEqual([path for _, path, _ in w.requests if path.startswith("/apps/")], [])

    def test_an_app_that_is_not_ours_is_not_used(self):
        w = self.world
        good = w.apps["example-helper"]
        for change, says in (({"owner": {"login": "somebody"}}, "does not belong to shokobo"), ({"owner": None}, "does not belong to shokobo"),
                             ({"slug": "example-other"}, "does not belong to shokobo"), ({"client_id": None}, "no usable answer"),
                             ({"client_id": "$(touch canary)"}, "no usable answer"), (None, "there is none that everybody can see")):
            with self.subTest(change=change):
                w.apps = {} if change is None else {"example-helper": good | change}
                before = len(w.requests)
                self.stopped(w.prepare(app=None, environment={"GITHUB_TOKEN": w.job}), "no key", says)
                self.assertFalse([p for _, p, _ in w.requests[before:] if "secrets/" in p], "a key was read before it was known")

    def test_an_installation_of_another_owner_is_not_used(self):
        w = self.world
        for owner in (4243, "4242", None, True):
            with self.subTest(owner=owner):
                w.owner = owner
                self.stopped(w.prepare(), "no key", "another owner")
        self.assertEqual(w.github_logins, {})


class TheMarketplace(Case):
    def test_a_tag_is_read_as_it_was(self):
        w = self.world
        old = w.git("rev-parse", "main")
        w.git("tag", "v3")
        w.git("tag", "-a", "v3.1", "-m", "with a note")
        w.write_market({"plugins/helper/agents/helper.md": "You are new.\n"})
        for version, text, commit in (("v3", "You are helper.\n", old), ("v3.1", "You are helper.\n", old), ("main", "You are new.\n", None)):
            with self.subTest(version=version):
                out = self.ok(w.prepare(w.CONFIG.replace("agents: main", f"agents: {version}"), container=w.folder / f"c-{version}",
                                        outside=w.folder / f"o-{version}"))
                self.assertEqual((w.container / "plugins/helper/agents/helper.md").read_text(), text)
                self.assertEqual(out["marketplace"], commit or w.git("rev-parse", "main"))

    def test_nothing_but_main_or_a_tag(self):
        w = self.world
        w.git("branch", "work")
        for version in ("work", w.git("rev-parse", "main"), "refs/heads/work", "HEAD", "v9", "heads/work", "+main", "'main:x'", "v..1"):
            with self.subTest(version=version):
                self.stopped(w.prepare(w.CONFIG.replace("agents: main", f"agents: {version}")), "no plugin", "must be main or a tag")

    def test_a_private_marketplace(self):
        w = self.world
        w.marketplace_key = "marked-marketplace-key"
        self.stopped(w.prepare(), "no plugin", "the key, if it needs one")
        with_key = "agents_key: marketplace\n" + w.CONFIG
        self.stopped(w.prepare(with_key), "no key", "agent-helper-marketplace")
        w.keys["agent-helper-marketplace"] = b"marked-wrong-one"
        self.stopped(w.prepare(with_key), "no plugin", "the key, if it needs one")
        w.keys["agent-helper-marketplace"] = b"marked-marketplace-key"
        ran = w.prepare(with_key)
        self.ok(ran)
        self.nothing_said(ran)

    def test_the_marketplaces_key_follows_no_redirect(self):
        w, other = self.world, World()
        self.addCleanup(other.close)
        w.marketplace_key = "marked-marketplace-key"
        w.keys["agent-helper-marketplace"] = b"marked-marketplace-key"
        w.market_moved = other.address
        self.stopped(w.prepare("agents_key: marketplace\n" + w.CONFIG), "no plugin", "could not be read at main")
        self.assertEqual(other.requests, [])

    def test_a_plugin_that_is_not_there_or_not_whole(self):
        w = self.world
        for gone in ("plugins/helper/.claude-plugin", "plugins/helper/agent.json", "plugins/common"):
            with self.subTest(gone=gone):
                w.git("rm", "-r", "--quiet", gone)
                w.commit()
                self.stopped(w.prepare(), "no plugin", "common" if "common" in gone else "helper")
                w.write_market()

    def test_a_link_leads_to_a_skill_and_nowhere_else(self):
        w = self.world
        w.put("skills/one.md", "One.\n")
        w.link("skills/again", "backlog")
        targets = ("/etc/passwd", "../../../../../etc/passwd", "../../other", "../../../README.md", "../../../skills", "../../../skills/none",
                   "../../../skills/again", str(w.outside if hasattr(w, "outside") else w.folder / "outside/login"), "$(touch canary)")
        for target in targets:
            with self.subTest(target=target):
                w.write_market(links={"plugins/helper/skills/bad": target})
                self.stopped(w.prepare(), "no plugin", "a link in a plugin")
        w.write_market(links={"plugins/helper/skills/bad": "../../../skills/one.md"})
        self.ok(w.prepare())
        self.assertEqual((w.container / "plugins/helper/skills/bad").read_text(), "One.\n")

    def test_names_of_files(self):
        w = self.world
        for name in ("$(touch canary)", "a b", "a\nb", "-;touch canary", "\u00e9"):
            with self.subTest(name=name):
                w.write_market({f"plugins/helper/{name}": "x"})
                self.stopped(w.prepare(), "no plugin", "plain names")
                (w.market / "plugins/helper" / name).unlink()

    def test_a_tree_that_climbs_out(self):
        # git itself makes no such tree, so it is written by hand.
        w = self.world

        def store(kind, data):
            return subprocess.run(["git", "-C", str(w.market), "hash-object", "-t", kind, "-w", "--stdin", "--literally"], input=data,
                                  env=GIT_ENV, check=True, capture_output=True).stdout.decode().strip()

        def tree(*entries):
            return store("tree", b"".join(f"{m} {n}\0".encode() + bytes.fromhex(oid) for m, n, oid in entries))
        blob, asks = store("blob", b"{}"), store("blob", json.dumps(w.agent_json).encode())
        manifest = ("40000", ".claude-plugin", tree(("100644", "plugin.json", blob)))
        for name, inside in (("..", tree(("40000", "..", tree(("100644", "escaped", blob))))), (".", tree(("100644", "escaped", blob)))):
            with self.subTest(name=name):
                helper = tree(("40000", name, inside), manifest, ("100644", "agent.json", asks))
                top = tree(("40000", "plugins", tree(("40000", "common", tree(manifest)), ("40000", "helper", helper))))
                w.git("update-ref", "refs/tags/climb", w.git("commit-tree", top, "-m", "x"))
                # A plugin that is whole but for this. git refuses the tree when it is fetched...
                self.stopped(w.prepare(w.CONFIG.replace("agents: main", "agents: climb")), "no plugin", "could not be read at climb")
                # ...and if it did not, the file's name is refused.
                market = Marketplace.__new__(Marketplace)
                market.folder = w.market
                market.tree = {"plugins/helper/.claude-plugin/plugin.json": ("100644", blob), f"plugins/helper/{name}/escaped": ("100644", blob)}
                with self.assertRaises(Stop) as stop:
                    market.write_plugin("helper", w.folder / f"plugin{len(name)}")
                self.assertIn("plain names", str(stop.exception))
        self.assertEqual(list(w.folder.rglob("escaped")), [])


class TheProductsOwn(Case):
    """An agent whose plugin is `.agents/<agent>/` of the product's repository."""

    PLACE = ".agents/helper"

    def files_of(self, agent="helper", agent_json=None):
        return {f".agents/{agent}/.claude-plugin/plugin.json": json.dumps({"name": agent}), f".agents/{agent}/agents/{agent}.md": f"You are {agent}.\n",
                f".agents/{agent}/agent.json": agent_json if isinstance(agent_json, str) else json.dumps(self.world.agent_json | {"id": agent} | (agent_json or {}))}

    def move(self, agent_json=None):
        """helper is no longer in the marketplace, but the same plugin is in the product."""
        w = self.world
        if (w.market / "plugins/helper").exists():
            w.git("rm", "-r", "--quiet", "plugins/helper")
            w.commit()
        w.put("skills/backlog/SKILL.md", "How a backlog works.\n", at=w.product)
        w.put("skills/backlog/tools/count", "#!/bin/sh\n", 0o755, at=w.product)
        return w.write_product(self.files_of(agent_json=agent_json), {f"{self.PLACE}/skills/backlog": "../../../skills/backlog"})

    def again(self, *args, **more):
        """`prepare` with folders of its own."""
        n = len(list(self.world.folder.iterdir()))
        return self.world.prepare(*args, container=self.world.folder / f"c{n}", outside=self.world.folder / f"o{n}", **more)

    def test_it_gets_exactly_what_it_would_get_from_the_marketplace(self):
        w = self.world

        def given(out):
            files = self.files(w.container)
            logins = {name: files.pop(f"keys/{name}").decode() for name in ("github_app", "gcp_service_account")}
            modes = {str(p.relative_to(w.container)): p.stat().st_mode for p in w.container.rglob("*")}
            return files, modes, w.github_logins[logins["github_app"]], w.logins[logins["gcp_service_account"]], sorted(self.files(w.outside)), out
        *before, out = given(self.ok(self.again(task="t")))
        self.assertNotIn("product", out)
        commit = self.move()
        *after, own = given(self.ok(self.again(task="t")))
        self.assertEqual(after, before)
        self.assertEqual(own, out | {"marketplace": w.git("rev-parse", "main"), "product": commit})
        self.assertFalse([p for p in w.container.rglob("*") if p.is_symlink()])

    def test_in_both_places_or_in_neither(self):
        w = self.world
        both, neither = "is in both the marketplace and .agents/helper/", "is in neither the marketplace nor .agents/helper/"
        w.write_product(self.files_of())
        self.stopped(w.prepare(), "no plugin", both)
        # Also where one of them is not whole: somebody meant it.
        manifest, asks, text = self.files_of()
        for left in (manifest, asks, text):
            with self.subTest(left_in_the_product=left):
                w.git("rm", "-r", "--quiet", self.PLACE, at=w.product)
                w.write_product({left: self.files_of()[left]})
                self.stopped(w.prepare(), "no plugin", both)
        self.move()
        w.put("plugins/helper/agent.json", "{}")
        w.commit()
        self.stopped(w.prepare(), "no plugin", both)
        w.git("rm", "-r", "--quiet", "plugins/helper")
        w.commit()
        self.ok(self.again())
        w.git("rm", "-r", "--quiet", self.PLACE, at=w.product)
        w.write_product()
        self.stopped(w.prepare(), "no plugin", neither)

    def test_what_is_no_plugin_there_changes_nothing_for_one_of_the_marketplace(self):
        w = self.world
        self.ok(self.again())
        before = {p: c for p, c in self.files(w.container).items() if p.startswith("plugins/")}
        w.write_product({".agents/helper.md": "x", ".agents/helper-two/agent.json": "x", ".agents/helper/skills/more/SKILL.md": "x", "helper/agent.json": "x",
                         "plugins/helper/agent.json": "x", ".agents/common/.claude-plugin/plugin.json": "{}", ".agents/common/agents/common.md": "marked-own-common"})
        out = self.ok(self.again())
        self.assertNotIn("product", out)
        self.assertEqual({p: c for p, c in self.files(w.container).items() if p.startswith("plugins/")}, before)

    def test_common_comes_from_the_marketplace(self):
        w = self.world
        self.move()
        w.write_product(self.files_of("common"))
        self.ok(self.again())
        self.assertEqual((w.container / "plugins/common/agents/common.md").read_text(), "You are common.\n")
        self.assertNotIn("plugins/common/agent.json", self.files(w.container))
        w.git("rm", "-r", "--quiet", "plugins/common")
        w.commit()
        self.stopped(w.prepare(), "no plugin", "the marketplace has no plugin common")

    def test_a_place_that_is_no_folder(self):
        w = self.world
        (w.folder / "target").write_text("other")
        text = w.git("hash-object", "-w", str(w.folder / "target"), at=w.product)
        commit = w.write_product(self.files_of("other"))
        for path, mode, oid in ((self.PLACE, "120000", text), (self.PLACE, "160000", commit), (self.PLACE, "100644", text), (".agents", "120000", text), (".agents", "160000", commit)):
            with self.subTest(path=path, mode=mode):
                w.git("read-tree", "HEAD", at=w.product)
                w.git("rm", "-r", "--quiet", "--cached", "--ignore-unmatch", path, at=w.product)
                w.git("update-index", "--add", "--cacheinfo", f"{mode},{oid},{path}", at=w.product)
                w.started_on = w.git("commit-tree", w.git("write-tree", at=w.product), "-m", "x", at=w.product)
                self.stopped(w.prepare(), "no plugin", f"{path} of this repository is not a folder")
        self.move()
        w.link("plugins/helper", "other")
        w.commit()
        self.stopped(w.prepare(), "no plugin", "plugins/helper of the marketplace is not a folder")

    def test_it_is_read_from_the_commit_the_run_started_on(self):
        w = self.world
        commit = self.move()
        text = w.product / self.PLACE / "agents/helper.md"
        text.write_text("Changed, and not committed.\n")
        w.git("add", "--all", at=w.product)
        text.write_text("Changed again.\n")
        (text.parent / "new.md").write_text("new")
        self.assertEqual(self.ok(self.again())["product"], commit)
        self.assertEqual((w.container / "plugins/helper/agents/helper.md").read_text(), "You are helper.\n")
        self.assertFalse((w.container / "plugins/helper/agents/new.md").exists())
        w.write_product()  # a later commit, and the run still names the first
        w.started_on = commit
        self.assertEqual(self.ok(self.again())["product"], commit)
        self.assertEqual((w.container / "plugins/helper/agents/helper.md").read_text(), "You are helper.\n")

    def test_nothing_in_the_clone_changes_what_is_read(self):
        w = self.world
        commit = self.move()
        w.write_product({".gitattributes": "* filter=x text eol=crlf\n"})
        mine, others = w.started_on, w.write_product({f"{self.PLACE}/agents/helper.md": "marked-other"})
        blob = w.git("rev-parse", f"{mine}:{self.PLACE}/agents/helper.md", at=w.product)
        w.git("replace", mine, others, at=w.product)
        w.git("replace", blob, w.git("rev-parse", f"{others}:{self.PLACE}/agents/helper.md", at=w.product), at=w.product)
        for name in ("filter.x.smudge", "core.fsmonitor", "core.sshCommand", "alias.ls-tree", "alias.cat-file", "core.pager"):
            w.git("config", name, f"touch {w.canary}", at=w.product)
        for hook in ("post-checkout", "reference-transaction"):
            (w.product / ".git/hooks" / hook).parent.mkdir(exist_ok=True)
            (w.product / ".git/hooks" / hook).write_text(f"#!/bin/sh\ntouch {w.canary}\n")
            (w.product / ".git/hooks" / hook).chmod(0o755)
        w.started_on = mine
        self.assertEqual(self.ok(self.again())["product"], mine)
        self.assertNotEqual(mine, commit)
        self.assertEqual((w.container / "plugins/helper/agents/helper.md").read_bytes(), b"You are helper.\n")
        self.assertFalse(w.canary.exists())

    def test_a_clone_as_githubs_checkout_makes_it(self):
        w = self.world
        commit = self.move()
        w.write_product({"later": "x"})
        clone = w.folder / "clone"
        subprocess.run(["git", "init", "--quiet", str(clone)], env=GIT_ENV, check=True)
        w.git("fetch", "--quiet", "--no-tags", "--depth=1", f"file://{w.product}", commit, at=clone)
        w.git("checkout", "--quiet", "--detach", "FETCH_HEAD", at=clone)
        w.started_on = commit
        self.assertEqual(self.ok(self.again(environment={"GITHUB_WORKSPACE": str(clone)}))["product"], commit)

    def test_a_commit_that_cannot_be_read(self):
        """Then nobody knows whether the product has the agent too, so one of the marketplace does not run either."""
        w = self.world
        (w.folder / "empty").mkdir()
        tree = w.git("rev-parse", "HEAD^{tree}", at=w.product)
        inside = w.product / ".agents"
        for change in ({"GITHUB_SHA": None}, {"GITHUB_SHA": ""}, {"GITHUB_SHA": "HEAD"}, {"GITHUB_SHA": "main"}, {"GITHUB_SHA": "a" * 40}, {"GITHUB_SHA": tree},
                       {"GITHUB_SHA": "--output=canary"}, {"GITHUB_WORKSPACE": None}, {"GITHUB_WORKSPACE": ""}, {"GITHUB_WORKSPACE": str(w.folder / "empty")},
                       {"GITHUB_WORKSPACE": str(inside)}, {"GITHUB_WORKSPACE": str(w.folder / "none")}):
            with self.subTest(change):
                self.stopped(w.prepare(environment=change), "no plugin", "the commit that the run started on")

    def test_a_plugin_that_is_not_whole(self):
        w = self.world
        for gone, says in ((".claude-plugin", ".agents/helper/ has no .claude-plugin/plugin.json"), ("agent.json", "has no agent.json")):
            with self.subTest(gone=gone):
                self.move()
                w.git("rm", "-r", "--quiet", f"{self.PLACE}/{gone}", at=w.product)
                w.write_product()
                self.stopped(w.prepare(), "no plugin", says)

    def test_a_link_leads_to_a_skill_and_nowhere_else(self):
        w = self.world
        self.move()
        w.write_product({"skills/one.md": "One.\n", "elsewhere/x.md": "x", ".agents/helper/own/x.md": "x", ".claude/skills/x/SKILL.md": "x"}, {"skills/again": "backlog"})
        for target in ("/etc/passwd", "../../../../../etc/passwd", "../../../elsewhere", "../own", "../../../.claude/skills/x", "../../config.yml", "../../../skills",
                       "../../../skills/none", "../../../skills/again", str(w.product / "skills/one.md"), "$(touch canary)"):
            with self.subTest(target=target):
                w.write_product(links={f"{self.PLACE}/skills/bad": target})
                self.stopped(w.prepare(), "no plugin", "a link in a plugin")
        w.write_product(links={f"{self.PLACE}/skills/bad": "../../../skills/one.md"})
        self.ok(self.again())
        self.assertEqual((w.container / "plugins/helper/skills/bad").read_text(), "One.\n")

    def test_names_of_files(self):
        w = self.world
        self.move()
        for name in ("$(touch canary)", "a b", "a\nb", "-;touch canary", "\u00e9"):
            with self.subTest(name=name):
                w.write_product({f"{self.PLACE}/{name}": "x"})
                self.stopped(w.prepare(), "no plugin", "plain names")
                (w.product / self.PLACE / name).unlink()

    def test_a_tree_that_git_itself_does_not_make(self):
        """The marketplace's git refuses these when it fetches. This commit was fetched by another program."""
        w = self.world

        def store(kind, data):
            return subprocess.run(["git", "-C", str(w.product), "hash-object", "-t", kind, "-w", "--stdin", "--literally"], input=data,
                                  env=GIT_ENV, check=True, capture_output=True).stdout.decode().strip()

        def tree(*entries):
            return store("tree", b"".join(f"{m} {n}\0".encode() + bytes.fromhex(oid) for m, n, oid in entries))
        self.move()
        blob, asks = store("blob", b"{}"), store("blob", json.dumps(w.agent_json).encode())
        inside, asks = tree(("100644", "escaped", blob)), ("100644", "agent.json", asks)
        manifest = ("40000", ".claude-plugin", tree(("100644", "plugin.json", blob)))
        for more, says in (([], None), ([("40000", "..", tree(("40000", "..", inside)))], "plain names"), ([("40000", ".", inside)], "plain names"), ([("40000", ".git", inside)], "plain names"),
                           ([("40000", ".GIT", inside)], "plain names"), ([("160000", "part", w.started_on)], "plain files"), *((twice, "twice") for twice in (
                               [asks], [("40000", "agents", inside), ("40000", "agents", manifest[2])], [("120000", "part", blob), ("40000", "part", inside)],
                               [("100644", "part", blob), ("40000", "part", inside)], [("40000", "skills", tree(("40000", "x", inside), ("40000", "x", manifest[2])))]))):
            with self.subTest(more=str(more)):
                top = tree(("40000", ".agents", tree(("40000", "helper", tree(*more, manifest, asks)))))
                w.started_on = w.git("commit-tree", top, "-m", "x", at=w.product)
                if says:
                    self.stopped(w.prepare(), "no plugin", says)
                else:
                    self.ok(self.again())
        self.assertEqual(list(w.folder.rglob("escaped")), [])

    def test_its_definition_can_ask_for_no_more(self):
        w = self.world
        w.keys["agent-helper-marketplace"] = b"marked-marketplace-key"
        with_key = "agents_key: marketplace\n" + w.CONFIG
        for change in ("{", {"id": "other"}, {"id": "common"}, {"image": "../x"}, {"result": "artifact"}, {"keys": []}, {"identities": {"slack_bot": {}}},
                       {"identities": {"github_app": {}}}, {"identities": {"gcp_service_account": {"as": "agent-other-run"}}}, {"secrets": ["marketplace"]},
                       {"secrets": ["github-app"]}, {"secrets": ["zulip"]}, {"secrets": ["../agent-other-claude"]}):
            with self.subTest(change=str(change)):
                self.move(change)
                self.stopped(w.prepare(with_key), "no plugin", "agent.json")
        for secret in ("app-copy", "missing"):  # the store has the one, under another name, and not the other
            w.keys["agent-helper-app-copy"] = w.app_file.read_bytes()
            self.move({"secrets": [secret]})
            self.stopped(w.prepare(), *(("no plugin", "app-copy") if secret == "app-copy" else ("no key", "agent-helper-missing")))

    def test_another_agents_name_opens_nothing(self):
        # The workflow is helper's, and names an agent that only the product has.
        w = self.world
        w.write_product(self.files_of("writer"))
        w.keys["agent-writer-claude"] = b"marked-writers"
        self.stopped(w.prepare(agent="writer"), "no key", "a login as agent-writer: refused with status 403")


class FilesAreData(Case):
    def test_an_agents_name(self):
        for name in [*HOSTILE, "Helper", "a--b", "a-", "common", "helper-run", "a" * 21, "helper\n"]:
            with self.subTest(name=name):
                self.stopped(self.world.prepare(agent=name), "no plugin", "not a name an agent can have")
        self.assertEqual(self.world.requests, [])

    def test_a_command_line_that_is_wrong(self):
        w = self.world
        command, env = w.command()
        for wrong in ([command[0], "--agent", "-x", *command[2:]], [command[0], "--agent", *command[2:]], command[:-4], [*command, "$(touch canary)"],
                      [*command, "--marked"], command[:1]):
            with self.subTest(arguments=wrong[1:]):
                ran = subprocess.run(wrong, env=env, cwd=w.folder, capture_output=True, text=True, timeout=60)
                self.stopped(ran, "no plugin", "the command line")
                self.assertNotIn("marked", ran.stderr)

    def test_a_task_and_a_value_arrive_as_they_were_written(self):
        w = self.world
        for n, text in enumerate(HOSTILE):
            with self.subTest(text=text):
                self.ok(w.prepare(w.CONFIG.replace('"a, b"', json.dumps(text)), task=text, container=w.folder / f"c{n}", outside=w.folder / f"o{n}"))
                self.assertEqual((w.container / "values/PRODUCT_CHANNEL").read_text(), text)
                self.assertEqual((w.container / "task").read_text() if text else "", text)
                self.assertFalse(w.canary.exists())

    def test_every_other_config_value(self):
        w = self.world
        for field in ("product: example", "agents: main", "kind: gcp", "project: example-agents", f'provider: "{PROVIDER}"'):
            for text in HOSTILE:
                with self.subTest(field=field, text=text):
                    self.stopped(w.prepare(w.CONFIG.replace(field, f"{field.split(':')[0]}: {json.dumps(text)}")),
                                 "no key" if field.split(":")[0] in ("project", "provider") else "no plugin")
        for text in HOSTILE:
            self.stopped(w.prepare(f"agents_key: {json.dumps(text)}\n" + w.CONFIG), "no plugin", "agents_key")

    def test_a_values_name_cannot_steer_a_program(self):
        for name in ("LD_PRELOAD", "PATH", "ANTHROPIC_BASE_URL", "PRODUCT", "PRODUCT_", "product_x", "PRODUCT_a"):
            with self.subTest(name=name):
                self.stopped(self.world.prepare(self.world.CONFIG.replace("PRODUCT_CHANNEL", name)), "no plugin", "values")
        self.stopped(self.world.prepare(self.world.CONFIG.replace("a, b", "a\\u0000b")), "no plugin", "values")

    def test_the_definition(self):
        w = self.world
        # Whole runs for what could reach a path or a program, and one for each way to be refused.
        bad = [{"secrets": [text]} for text in HOSTILE] + [{"$(touch canary)": 1}, {"keys": []}, "{", {"result": "artifact"}, {"id": "other"},
                                                             {"identities": {"slack_bot": {}}}]
        for change in bad:
            with self.subTest(change=str(change)[:80]):
                w.write_market(agent_json=change)
                self.stopped(w.prepare(), "no plugin", "agent.json")

    def test_every_field_of_the_definition(self):
        good = {"id": "helper", "identities": {"github_app": {"issues": "write"}, "gcp_service_account": {}, "zulip_bot": {}},
                "secrets": ["claude"], "result": "github_workflow_artifact"}

        def read(text):
            return definition.read(text.encode("utf-8", "surrogateescape"), "helper", "market")
        self.assertEqual(read(json.dumps(good)), (good["identities"], ["claude"], "github_workflow_artifact", "shokobo-agent", False, None))
        self.assertEqual(read(json.dumps(good | {"identities": {}, "secrets": [], "image": "web"})), ({}, [], "github_workflow_artifact", "web", False, None))
        for files in (True, False):
            self.assertIs(read(json.dumps(good | {"files": files})).files, files)
        for keys in ([], ["posts"], ["posts", "mail"]):
            self.assertEqual(read(json.dumps(good | {"after": {"secrets": keys}})).after, keys)
        bad = [{"image": x} for x in (*HOSTILE, 1, None)]
        bad += [{"after": x} for x in (*HOSTILE, True, None, [], {}, ["posts"], {"secrets": [], "program": "x"}, {"secrets": None}, {"secrets": "posts"})]
        bad += [{"after": {"secrets": x}} for x in (*[[text] for text in HOSTILE], [1], ["posts", "posts"], ["claude"], ["github-app"], ["zulip"], ["market"])]
        bad += [{"files": x} for x in (*HOSTILE, "true", "yes", 1, 0, None, [], {}, ["report.md"])]
        bad += [{"result": x} for x in (*HOSTILE, "artifact", "github_pull_request_review", None, ["github_workflow_artifact"], {})]
        bad += [{"id": x} for x in (*HOSTILE, "other", "Helper", "helper ", None, 1)]
        bad += [{"secrets": x} for x in (*[[text] for text in HOSTILE], "claude", None, [1], [["claude"]], ["claude", "claude"])]
        bad += [{"secrets": ["claude", x]} for x in ("github-app", "zulip", "market")]
        bad += [{"identities": x} for x in ([], None, "github_app", ["github_app"], {"google": {}}, {"$(touch canary)": {}}, {"": {}})]
        bad += [{"identities": {"github_app": x}} for x in (
            {}, None, [], {"issues": "admin"}, {"issues": True}, {"issues": ["read"]}, {"$(x)": "read"}, {"../x": "read"})]
        bad += [{"identities": {kind: x}} for kind in ("gcp_service_account", "zulip_bot") for x in (None, [], True, {"role": "owner"}, "")]
        bad += [{"keys": []}, {"$(touch canary)": 1}, {"": 1}]
        bad = [json.dumps(good | change) for change in bad]
        bad += ["", "[]", "{", "null", "[" * 100_000, json.dumps(good)[:-1] + ', "id": "helper"}', "\udcff",
                *[json.dumps({k: v for k, v in good.items() if k != gone}) for gone in good]]
        for text in bad:
            with self.subTest(text=text[:80]), self.assertRaises(Stop) as stop:
                read(text)
            self.assertEqual(stop.exception.reason, "no plugin")

    def test_a_key_is_used_outside_or_given_and_never_both(self):
        w = self.world
        for key in ("zulip", "github-app"):
            with self.subTest(key=key):
                self.stopped(w.prepare(f"agents_key: {key}\n" + w.CONFIG), "no plugin", f"{key} is the key of an identity")
        # The same value under another name in the store.
        for given in ("claude", "zulip"):
            with self.subTest(given=given):
                w.keys["agent-helper-marketplace"] = b"marked-marketplace-key\n"
                before, w.keys[f"agent-helper-{given}"] = w.keys[f"agent-helper-{given}"], b"key: marked-marketplace-key"
                self.stopped(w.prepare("agents_key: marketplace\n" + w.CONFIG), "no plugin", "what only the action may use")
                w.keys[f"agent-helper-{given}"] = before

    def kinds(self, entry):
        """The scripts with one more entry in KINDS, `entry`, and a definition that uses it."""
        file = self.world.scripts / "lib/identities.py"
        file.write_text((ROOT / "scripts/lib/identities.py").read_text().replace("KINDS = {\n", "KINDS = {\n    " + entry + ",\n"))
        self.world.write_market(agent_json={"identities": {entry.split('"')[1]: {}}, "secrets": ["claude", "chat"]})

    def test_a_new_kind_of_identity_cannot_break_the_rules(self):
        w = self.world
        returns_key = "lambda run, holds, key: key"
        for entry, says in (
                (f'"chat": Kind(nothing, "", {returns_key}, secret="unlisted", given=True)', "joined by underscores"),
                (f'"Chat_bot": Kind(nothing, "", {returns_key}, secret="unlisted", given=True)', "joined by underscores"),
                (f'"chat_bot": Kind(nothing, "", {returns_key}, secret="zulip", given=True)', "a key of its own"),
                (f'"chat_bot": Kind(nothing, "", {returns_key}, secret="../x", given=True)', "a key of its own"),
                (f'"chat_bot": Kind(nothing, "", {returns_key}, given=True)', "does not declare"),
                (f'"chat_bot": Kind(nothing, "", {returns_key}, secret="chat", given=True)', "chat is not given this way"),
                (f'"chat_bot": Kind(nothing, "", {returns_key}, secret="unlisted")', "what only the action may use"),
                ('"chat_bot": Kind(nothing, "", lambda run, holds, key: (run.outside / "login").read_bytes())', "what only the action may use")):
            with self.subTest(entry=entry):
                self.kinds(entry)
                self.stopped(w.prepare(), "no plugin", says)
        self.kinds(f'"chat_bot": Kind(nothing, "", {returns_key}, secret="unlisted", given=True)')
        self.ok(w.prepare())
        self.assertEqual((w.container / "keys/chat_bot").read_bytes(), w.keys["agent-helper-unlisted"])
        self.assertEqual((w.container / "keys/chat").read_bytes(), w.keys["agent-helper-chat"])

    def test_a_key_read_later_for_use_outside_is_not_given_before(self):
        w = self.world
        self.kinds('"chat_bot": Kind(nothing, "", lambda run, holds, key: b"another login", secret="unlisted")')
        w.keys["agent-helper-claude"] = w.keys["agent-helper-unlisted"]
        self.stopped(w.prepare(), "no plugin", "claude would give the container")

    def test_the_kinds_there_are(self):
        identities.check(identities.KINDS)

    def test_the_key_that_reads_the_marketplace_is_never_given(self):
        w = self.world
        w.keys["agent-helper-marketplace"] = b"marked-marketplace-key"
        w.write_market(agent_json={"secrets": ["marketplace"]})
        self.stopped(w.prepare("agents_key: marketplace\n" + w.CONFIG), "no plugin", "marketplace is not given this way")


    def test_no_private_key_is_given_whatever_its_name(self):
        w = self.world
        key = w.app_file.read_bytes()
        for value in (key, b"\n  " + key, json.dumps({"key": key.decode()}).encode(), base64.b64encode(key), base64.encodebytes(key)):
            for name in ("github-app-reviewer", "reviewer", "chat"):
                with self.subTest(name=name, value=value[:12]):
                    w.keys[f"agent-helper-{name}"] = value
                    w.write_market(agent_json={"secrets": ["claude", name]})
                    self.stopped(w.prepare(), "no plugin", f"{name} is a private key")
        w.keys["agent-helper-chat"], w.keys["agent-helper-zulip"] = b"marked-chat", key
        w.write_market()
        self.stopped(w.prepare(), "no plugin", "zulip_bot is a private key")


class NothingIsSaid(Case):
    def test_no_secret_is_in_an_argument_or_the_output(self):
        w = self.world
        w.marketplace_key = "marked-marketplace-key"
        w.keys["agent-helper-marketplace"] = b"marked-marketplace-key"
        ran = w.prepare("agents_key: marketplace\n" + w.CONFIG)
        self.ok(ran)
        self.nothing_said(ran)
        # The net holds something: the programs were seen, and so were their arguments.
        for name in ("git", "openssl", "python3"):
            self.assertIn(name.encode(), w.seen_by("arguments", name))
        self.assertIn(b"agent-helper-claude", w.seen_by("arguments", "python3"))

    def test_git_and_openssl_get_no_login_they_do_not_need(self):
        w = self.world
        self.ok(w.prepare(environment={"SOMETHING_ELSE": "marked-something-else"}))
        for name in ("git", "openssl"):
            self.assertIn(b"PATH=", w.seen_by("environment", name))
            for secret in (*w.secrets(), "marked-something-else"):
                self.assertNotIn(secret.encode(), w.seen_by("environment", name), name)

    def test_a_key_that_breaks_a_header_is_not_repeated(self):
        w = self.world
        w.marketplace_key = "never"
        w.keys["agent-helper-marketplace"] = b"marked-one\nmarked-two\0marked-three"
        ran = w.prepare("agents_key: marketplace\n" + w.CONFIG)
        self.stopped(ran, "no plugin")
        self.assertNotIn("marked", ran.stderr)
        w.answer = lambda *_: (200, {"value": "marked\nnote", "access_token": "marked\nlogin"})
        ran = w.prepare()
        self.stopped(ran, "no key")
        self.assertNotIn("marked", ran.stderr)


class AnotherStore(Case):
    def put(self, script):
        store = self.world.scripts / "stores/folder"
        store.write_text("#!/bin/sh\n" + script)
        store.chmod(0o755)

    def test_gets_only_what_it_needs_of_the_jobs_environment(self):
        w = self.world
        self.put(f"env >{w.folder}/env; exit 1\n")
        self.stopped(w.prepare("product: example\nagents: main\nstore: { kind: folder, at: here }\n", environment={"SOMETHING_ELSE": "marked-something-else"}), "no key")
        names = {line.split("=")[0] for line in (w.folder / "env").read_text().splitlines()} - {"PWD", "SHLVL", "_", "OLDPWD"}
        self.assertEqual(names, {"PATH", "ACTIONS_ID_TOKEN_REQUEST_URL", "ACTIONS_ID_TOKEN_REQUEST_TOKEN", "STORE_FOLDER", "STORE_AGENT", "STORE_SETTINGS"})

    def test_that_gives_no_login_for_the_agents_work(self):
        self.put("[ $1 = login ] || echo x\n")
        self.stopped(self.world.prepare("product: example\nagents: main\nstore: { kind: folder }\n"),
                     "no key", "no login for gcp_service_account")

    def test_takes_googles_place_without_a_change_elsewhere(self):
        w = self.world
        store = w.scripts / "stores/folder"
        store.write_text("#!/bin/sh\nif [ $1 = login ]; then [ -z \"$2\" ] || printf own; else printf \"value of $2\"; fi\n")
        store.chmod(0o755)
        w.write_market(agent_json={"identities": {"zulip_bot": {}, "gcp_service_account": {}}, "secrets": ["claude"]})
        self.ok(w.prepare("product: example\nagents: main\nstore: { kind: folder, at: anywhere }\n"))
        self.assertEqual({k: v for k, v in self.files(w.container).items() if k.startswith("keys/")}, {
            "keys/claude": b"value of agent-helper-claude", "keys/zulip_bot": b"value of agent-helper-zulip", "keys/gcp_service_account": b"own"})
        self.assertFalse([path for _, path, _ in w.requests if not path.startswith("/shokobo/")])

    def test_google_is_called_in_one_file(self):
        named = [str(p.relative_to(ROOT)) for folder in ("lib", "stores") for p in (ROOT / "scripts" / folder).rglob("*")
                 if p.is_file() and p.suffix != ".pyc" and "googleapis" in p.read_text().lower()]
        self.assertEqual((named, "googleapis" in (ROOT / "scripts/prepare").read_text().lower()), (["scripts/stores/gcp"], False))

    def test_a_kind_that_is_not_there(self):
        self.stopped(self.world.prepare(self.world.CONFIG.replace("kind: gcp", "kind: aws")), "no plugin", "no store of this kind")


class TheConfig(unittest.TestCase):
    """The reader of the small part of YAML."""

    GOOD = {
        "a: b": {"a": "b"}, "a: b c # d": {"a": "b c"}, "a: b#c": {"a": "b#c"}, "a: 'it''s # x' ": {"a": "it's # x"}, 'a: "x\\n\\u00e9\\""': {"a": 'x\n\u00e9"'},
        "a: http://x:1/y": {"a": "http://x:1/y"}, "a: true\nb: 010": {"a": "true", "b": "010"}, "a: {}": {"a": {}}, "\n# x\na: b\n\n": {"a": "b"}, "": {},
        "a: { b: c:1, d: { e: 'f, g' } , } # h": {"a": {"b": "c:1", "d": {"e": "f, g"}}},
        "a:\n    b:\n      c: d\n    e: f\ng: h": {"a": {"b": {"c": "d"}, "e": "f"}, "g": "h"},
    }
    BAD = ["a", "a:", "a:\nb: c", "a:b", " a: b", "a: b\n c: d", "a:\n  b: c\n d: e", "a: b\na: c", "a: {b: c, b: d}", "a: [b]", "a: - b", "- a: b",
           "a: &x b", "a: *x", "a: !x b", "a: |\n  b", "a: >\n  b", "a: b: c", "a: b:", 'a: "b" c', 'a: "b', 'a: "b\n  c"', 'a: "\\x41"', 'a: "\\ud800"',
           "a: {b: c", "a: {b: c}}", "a: {b}", "a: {b: }", "a: {b: c d: e}", "a: {, }", "a:\tb", "a: b\r\nc: d", "a: b\0", "a: \u2028", "? a", "--- \na: b", "...",
           "'a': b", "<<: {a: b}", "a: % b", "a: @b", "a: " + "{a: " * 5000, "\n".join(" " * n + "a:" for n in range(5000)), "a: {b: c}#d", 'a: "b"#c']

    def test_what_it_takes(self):
        for text, means in self.GOOD.items():
            with self.subTest(text=text):
                self.assertEqual(settings.read_yaml(text), means)

    def test_what_it_refuses(self):
        for text in self.BAD:
            with self.subTest(text=text[:60]), self.assertRaises(Stop) as stop:
                settings.read_yaml(text)
            self.assertEqual(stop.exception.reason, "no plugin")

    def test_a_refusal_does_not_repeat_the_file(self):
        with self.assertRaises(Stop) as stop:
            settings.read_yaml("a: b\nsecret-word secret-word")
        self.assertEqual(str(stop.exception), ".agents/config.yml, line 2: not a field at the place of the ones above it")

    def test_it_never_reads_a_file_otherwise_than_yaml_does(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is not here to compare with")
        dice, taken = random.Random(1), 0
        parts = ["a", "b", "c: ", "d:", "a: ", "\n", "\n", "\n  ", "\n    ", " ", "{", "}", ", ", ",", ": ", ":", "#", " # ", "'", '"', "''", "\\n", "\\\"", "-", "- ", "?", "1", "/", "$", "~", "|", "&", "*", "!", "%", "[", "]", "<<"]
        texts = [*self.GOOD, *("".join(dice.choices(parts, k=dice.randint(1, 14))) for _ in range(150_000))]
        for text in texts:
            try:
                ours = settings.read_yaml(text)
            except Stop:
                continue
            taken += 1
            try:
                theirs = yaml.load(text, Loader=yaml.BaseLoader)
            except yaml.YAMLError as e:
                self.fail(f"YAML refuses {text!r}: {e}")
            self.assertEqual(ours, theirs or {}, repr(text))
        self.assertGreater(taken, 1000)


if __name__ == "__main__":
    unittest.main()
