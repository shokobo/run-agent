"""What `scripts/renew` promises, against stand-ins for Google and GitHub, with no real key."""
import json
import os
import signal
import subprocess
import time
import unittest

from test_prepare import Case

from common import LIFETIME
from standins import heard


class Renew(Case):
    def setUp(self):
        super().setUp()
        w = self.world
        self.ok(w.prepare())
        self.first = {p.name: p.read_bytes() for p in (w.container / "keys").iterdir()}
        self.outside = self.files(w.outside)
        self.before = len(w.requests)

    def renew(self, *args, name=None, **more):
        args = args or ("--login", name, "--caller", str(os.getpid()))
        command = [str(self.world.scripts / "renew"), "--outside", str(self.world.outside), *args]
        ran = subprocess.run(command, env=self.world.env, capture_output=True, text=True, timeout=60, **more)
        return ran

    def renewed(self, name):
        ran = self.renew(name=name)
        self.assertEqual((ran.returncode, ran.stderr), (0, ""))
        said = json.loads(ran.stdout)
        self.assertAlmostEqual(said["ends"], time.time() + LIFETIME, delta=30)
        for secret in self.world.secrets():
            self.assertNotIn(secret.encode(), self.world.seen_by("arguments"))
        return said

    def refused(self, name, says=""):
        """One line that repeats no secret, and the folder outside is as it was."""
        ran = self.renew(name=name)
        self.assertEqual((ran.returncode, ran.stdout), (1, ""))
        self.assertRegex(ran.stderr, r"\Arenew: [^\n]+\n\Z")
        self.assertIn(says, ran.stderr)
        self.nothing_said(ran)
        self.assertEqual(self.files(self.world.outside), self.outside)

    def asked(self):
        return [path for _, path, _ in self.world.requests[self.before:]]

    def test_it_says_which_logins_there_are_and_when_they_end(self):
        w = self.world
        ran = self.renew("--list")
        said = json.loads(ran.stdout)
        self.assertLessEqual(said.pop("ends"), time.time() + LIFETIME)
        self.assertEqual(said, {"container": ["gcp_service_account", "github_app"], "outside": ["store"]})
        self.assertEqual(self.asked(), [])
        w.write_market(agent_json={"identities": {"zulip_bot": {}}})
        self.ok(w.prepare(container=w.folder / "c", outside=w.folder / "o"))
        said = json.loads(self.renew("--list").stdout)
        self.assertEqual((said["container"], said["outside"]), ([], ["store"]))

    def test_what_is_written_down_holds_no_secret_and_stays_outside(self):
        w = self.world
        for secret in w.secrets():
            self.assertNotIn(secret.encode(), self.outside["renew"])
        self.assertNotIn("renew", " ".join(self.files(w.container)))

    def test_a_github_login_is_as_narrow_as_the_first(self):
        w = self.world
        login = self.renewed("github_app")["login"]
        first = self.first["github_app"].decode()
        self.assertNotEqual(login, first)
        self.assertEqual(w.github_logins[login], w.github_logins[first])
        self.assertEqual(w.github_logins[login], {"repositories": ["product"], "permissions": {"issues": "write", "contents": "read"}})
        self.assertEqual(self.files(w.outside), self.outside)

    def test_a_google_login_is_of_the_same_account_with_a_new_note(self):
        w = self.world
        notes = len(w.notes)
        login = self.renewed("gcp_service_account")["login"]
        self.assertNotEqual(login, self.first["gcp_service_account"].decode())
        self.assertEqual(w.logins[login], "agent-helper-run")
        self.assertEqual(len(w.notes), notes + 1)

    def test_the_login_outside_is_renewed_and_not_told(self):
        w = self.world
        notes = len(w.notes)
        self.assertEqual(list(self.renewed("store")), ["ends"])
        now = self.files(w.outside)
        self.assertEqual(sorted(now), sorted(self.outside))
        self.assertNotEqual(now["login"], self.outside["login"])
        self.assertEqual(w.logins[now["login"].decode()], "agent-helper")
        self.assertEqual(len(w.notes), notes + 1)

    def test_the_login_outside_is_replaced_in_one_step(self):
        """Who has the old one open still reads it, whole: it is another file, not the same one written again."""
        w = self.world
        with open(w.outside / "login", "rb") as old:
            self.renewed("store")
            self.assertEqual(old.read(), self.outside["login"])
        self.assertNotEqual((w.outside / "login").read_bytes(), self.outside["login"])

    def test_no_key_file_or_definition_is_read_again(self):
        w = self.world
        w.config.unlink()
        w.write_market(agent_json={"identities": {"github_app": {"contents": "write"}}})
        for name in ("github_app", "gcp_service_account", "store"):
            self.renewed(name)
        self.assertEqual([p for p in self.asked() if "/secrets/" in p or p.startswith("/shokobo/")], [])
        self.assertEqual(list(w.github_logins.values())[-1]["permissions"], {"issues": "write", "contents": "read"})

    def test_a_login_other_than_the_first_is_refused_and_ended(self):
        w = self.world
        for change in ({"permissions": {"issues": "write", "contents": "write"}}, {"permissions": {"contents": "read"}},
                       {"repository_selection": "all"}, {"repositories": [{"full_name": "example/other"}]}):
            with self.subTest(change):
                w.change = lambda made, change=change: made | change
                ended = len(w.ended)
                self.refused("github_app", "other rights or repositories")
                self.assertEqual(w.ended[ended:], [list(w.github_logins)[-1]])
        w.change = lambda made: made
        w.owner = 1
        self.refused("github_app", "another owner")

    def test_what_stays_outside_is_never_given(self):
        w = self.world
        store = w.scripts / "stores/gcp"
        for what, says in ((f"cat {w.outside}/login", "only the action may use"), (f"cat {w.app_file}", "gcp_service_account"), ("true", "there is no login")):
            with self.subTest(what):
                store.write_text(f"#!/bin/sh\n{what}\n")
                self.refused("gcp_service_account", says)

    def test_a_refusal_changes_nothing(self):
        w = self.world
        answer = w.answer
        for part, names in (("/note", ("store", "gcp_service_account")), ("/v1/token", ("store",)), ("agent-helper@", ("store",)),
                            ("/installation", ("github_app",)), ("/access_tokens", ("github_app",))):
            w.answer = lambda method, url, *rest, part=part: (403, None) if part in url.path else answer(method, url, *rest)
            for name in names:
                with self.subTest(part=part, name=name):
                    self.refused(name, "refused with status 403")
        w.answer = answer
        self.refused("zulip_bot", "no such login")
        self.assertEqual(self.renew(name="x\ny").returncode, 1)

    def test_a_folder_that_prepare_did_not_fill(self):
        (self.world.outside / "renew").unlink()
        self.assertEqual(self.renew("--list").returncode, 1)
        self.outside.pop("renew")
        self.refused("github_app", "does not say how")

    def test_it_ends_with_its_caller_and_leaves_no_process(self):
        w = self.world
        store = w.scripts / "stores/gcp"
        mark = f"30.{os.getpid()}"
        store.write_text(f"#!/bin/sh\necho >{w.folder}/began\nsleep {mark}\n")

        def running():
            return subprocess.run(["pgrep", "-f", f"{w.scripts}/renew|sleep {mark}"], capture_output=True).returncode == 0

        def wait(true):
            until = time.monotonic() + 10
            while not true():
                self.assertLess(time.monotonic(), until)
                time.sleep(0.02)
        for number, whom in ((signal.SIGTERM, "renew"), (signal.SIGKILL, "renew"), (signal.SIGKILL, "caller")):
            with self.subTest(number=number, whom=whom):
                (w.folder / "began").unlink(missing_ok=True)
                script = f'"$0" --outside {w.outside} --login store --caller $$ & echo $!; wait'
                caller = subprocess.Popen(["bash", "-c", script, str(w.scripts / "renew")], env=w.env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                          preexec_fn=heard)
                self.addCleanup(caller.stdout.close)
                pid = int(caller.stdout.readline())
                wait((w.folder / "began").exists)
                self.assertTrue(running())
                os.kill(pid if whom == "renew" else caller.pid, number)
                caller.wait(10)
                wait(lambda: not running())
                self.assertEqual(self.files(w.outside), self.outside)


if __name__ == "__main__":
    unittest.main()
