"""What `scripts/agent setup` promises, against a stand-in for GitHub and for the person who clicks.

Run all tests: python3 -m unittest discover -s tests
"""
import json
import re
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent.parent / "scripts/lib")]
import browser  # noqa: E402
from actions_site import stamp  # noqa: E402
from github_site import FULL, ORG, ORG_ID, OWNER_ID, RIGHTS, Site, account, answer  # noqa: E402

APPS = f"https://github.com/organizations/{ORG}/settings/apps/example-helper"
INSTALL = "https://github.com/apps/example-helper/installations/new/permissions?suggested_target_id=4242&repository_ids[]=5150"
PLACE = "https://github.com/settings/installations/77"
LINES = 16  # one for each thing that is read back: seven of GitHub, the accounts, three keys, the replaced ones, the workflow, the other workflows, the last run, the schedule
CHANGES = ("POST", "/gh/repos/example/product/actions/workflows/agent-helper.yml/dispatches"), ("POST", "/gh/repos/example/product/actions/variables"), \
    ("PATCH", "/gh/repos/example/product/actions/variables/AGENTS_ON")


DUE = "helper is to run every day, at 12:40 UTC: https://github.com/example/product/actions/workflows/agent-helper.yml\n"
UTC = r"\d{4}-\d\d-\d\d \d\d:\d\d UTC"
# The last words when all is right: a run by the schedule was seen since the list was changed, or none was.
SEEN = rf"\nAll of this is right\. Nothing is left to do with this command\.\nThe last run by the schedule: {UTC}\. It ended [^\n]+: https://\S+/actions/runs/\d+\n" + re.escape(DUE)
NOT_SEEN = (rf"\nAll of this is right, as far as it can be known now\.\nGitHub shows no run by the schedule since AGENTS_ON was last changed, {UTC}\. "
            rf"So it is not known that helper runs by itself\.\n(The last one before that: [^\n]+\n)?{re.escape(DUE)}Look again after {UTC}, with --check: ")


def oks(text):
    """The lines that say ok, each once: some are asked again after the test."""
    return set(re.findall(r"^ok  .*$", text, re.M))


class Case(unittest.TestCase):
    def setUp(self):
        self.site = Site()
        self.addCleanup(self.site.close)

    def files(self):
        return sorted(str(p.relative_to(self.site.home)) for p in self.site.home.rglob("*") if not p.is_dir())

    def ready(self, ran, opened=None):
        self.assertEqual(ran.code, 0, ran.text)
        last = ran.text.split("Reading all of it back:")[-1]
        self.assertEqual((len(oks(last)), "DIFFERS" in last, "NOT READ" in last), (LINES, False, False), ran.text)
        self.all_right(ran)
        self.assertIn("webhook", ran.text)
        self.clean(ran)
        if opened is not None:
            self.assertEqual([u for u in ran.opened if not u.startswith("file:")], opened)
            self.assertEqual(len([u for u in ran.opened if u.startswith("file:")]), len(ran.opened) - len(opened))

    def all_right(self, ran):
        """That the agent runs by itself is said only if a run by the schedule was seen."""
        there = self.site.actions
        seen = any(r["event"] == "schedule" and r["conclusion"] not in (None, "skipped") and r["created_at"] > stamp(there.changed) for r in there.runs)
        self.assertRegex(ran.text, SEEN if seen else NOT_SEEN)

    def not_ready(self, ran, *says, code=1, opened=()):
        self.assertEqual(ran.code, code, ran.text)
        self.assertNotIn("All of this is right", ran.text)
        self.assertIn("Next: ", ran.text)
        for text in says:
            self.assertIn(text, ran.text)
        if opened is not None:
            self.assertEqual(ran.opened, list(opened), ran.text)
        self.clean(ran)

    def clean(self, ran):
        """No secret anywhere but in its one file, no login left alive, and nothing changed with gh."""
        site = self.site
        places = {"output": ran.text.encode(), "arguments": site.seen_by("arguments"), "environment": site.seen_by("environment"),
                  "gcloud": site.google.seen(), "pages": "".join(site.pages_seen).encode(), "addresses": site.opened.read_bytes()}
        places |= {str(p): p.read_bytes() for p in site.home.rglob("*") if p.is_file() and p != site.key}
        for secret in site.secret_values():
            for place, text in places.items():
                self.assertNotIn(secret.encode(), text, f"a secret is in: {place}")
        for value in site.addresses:
            for place in ("arguments", "addresses"):
                self.assertNotIn(value.encode(), places[place], f"another user could see the way to the code: {place}")
        self.assertEqual(site.github_logins, {}, "a login is still alive")
        self.assertLessEqual({(m, path) for m, path, _ in site.requests if path.startswith("/gh/") and m != "GET"}, set(CHANGES), "more was changed with gh than the two things")


class TheJourney(Case):
    def test_from_nothing_to_ready_and_then_nothing_to_do(self):
        site = self.site
        ran = site.setup()
        self.ready(ran, opened=[INSTALL])
        for text in ("defined in shokobo/agents at " + site.git("rev-parse", "main")[:12], ".agents/config.yml at c0ffeec0ffee",
                     "  contents: read\n  issues: write", "Missing: the app example-helper and its installation on example/product",
                     f"The app's key is on this machine, in {site.key}", INSTALL):
            self.assertIn(text, ran.text)
        self.assertEqual({k: v for k, v in site.manifest.items() if k != "redirect_url"}, {
            "name": "example-helper", "url": "https://github.com/shokobo", "public": True, "default_permissions": FULL, "default_events": [],
            "description": "An agent. It works only in the repositories where its owner installed it. Made for the repository with the number 5150.",
            "hook_attributes": {"url": "https://github.com/shokobo", "active": False}})
        self.assertRegex(site.manifest["redirect_url"], r"^http://127\.0\.0\.1:\d+/created$")
        self.assertEqual(self.files(), [".config/example-agents/helper/app.json", ".config/example-agents/helper/app.pem", ".config/example-agents/helper/test.json"])
        self.assertEqual(site.key.read_bytes(), site.app_file.read_bytes())
        self.assertEqual([p.stat().st_mode & 0o777 for p in (site.key, site.key.parent, site.key.parent.parent)], [0o600, 0o700, 0o700])
        self.assertEqual(len(site.ended), 3)

        was = (site.key.stat().st_mtime_ns, json.dumps(site.app), json.dumps(site.places))
        site.requests.clear()
        again = site.setup(enter=False)
        self.ready(again, opened=[])
        self.assertNotIn("Press Enter", again.text)
        self.assertEqual((site.key.stat().st_mtime_ns, json.dumps(site.app), json.dumps(site.places)), was)
        # Two logins, made and ended, and nothing else but reading.
        self.assertEqual(sorted((m, p.rsplit("/", 1)[-1]) for m, p, _ in site.requests if m != "GET" and not p.startswith("/shokobo/")),
                         [("DELETE", "token")] * 2 + [("POST", "access_tokens")] * 2)

    def test_the_key_is_kept_before_any_other_call(self):
        site, kept = self.site, []
        real = site.answer

        def watched(method, url, login, body):
            if site.codes == {} and site.app:
                kept.append(site.key.exists() or "conversions" in url.path)
            return real(method, url, login, body)
        site.answer = watched
        self.ready(site.setup())
        self.assertGreater(len(kept), 5)
        self.assertTrue(all(kept))

    def test_the_folder_follows_xdg_config_home(self):
        site = self.site
        site.key = site.home / "elsewhere/example-agents/helper/app.pem"
        self.ready(site.setup(environment={"XDG_CONFIG_HOME": str(site.home / "elsewhere")}))
        self.assertEqual(self.files(), ["elsewhere/example-agents/helper/app.json", "elsewhere/example-agents/helper/app.pem", "elsewhere/example-agents/helper/test.json"])

    def test_a_new_app_that_takes_a_moment_to_show(self):
        self.site.lag = 3
        self.ready(self.site.setup(), opened=[INSTALL])

    def test_a_browser_that_opens_a_connection_and_says_nothing(self):
        site, idle = self.site, []

        def person(address):
            if address.startswith("file:"):
                port = int(site.our_page(address).split(":")[2].split("/")[0])
                idle.extend(socket.create_connection(("127.0.0.1", port)) for _ in range(3))
            site.click(address)
        self.ready(site.setup(person=person))
        for connection in idle:
            connection.close()

    def test_a_definition_without_an_app(self):
        site = self.site
        site.agent_json["identities"] = {"gcp_service_account": {}}
        site.write_market()
        site.google.set(accounts={"agent-helper": False, "agent-helper-run": False})
        site.actions.runs_every_day()
        ran = site.setup(enter=False)
        self.assertEqual((ran.code, ran.opened, self.files()), (0, [], []), ran.text)
        self.assertIn("no github_app, so there is nothing to make", ran.text)
        site.strangers_apps["example-helper"] = answer("app", slug="example-helper", owner=account("stranger", 7, "User"))
        self.assertEqual(site.setup(enter=False).code, 0)
        site.strangers_apps.clear()
        site.make_app()
        site.is_public = False
        ran = site.setup(enter=False)
        self.assertEqual(ran.code, 0)
        self.assertIn("A private one would not show here. https://github.com/organizations/shokobo/settings/apps", ran.text)
        site.private_looks = 403
        self.not_ready(site.setup(enter=False), "there may be a private app example-helper")
        site.is_public = True
        self.not_ready(site.setup(enter=False), "the app example-helper exists", APPS + "/advanced")
        site.keep_key()
        self.not_ready(site.setup(enter=False), APPS + "/advanced", f"Then delete the folder {site.key.parent}")
        site.app = None
        self.not_ready(site.setup("--check"), "a key of its app is on this machine")


class OnlyWhatIsOurs(Case):
    def test_an_answer_with_another_state_stores_nothing(self):
        site = self.site
        site.times(wait=1.0)
        for state in ("", "x", "é"):
            with self.subTest(state=state):
                said, site.app = [], None
                ran = site.setup(person=lambda address, state=state, said=said: said.append(site.create(address, state=state)))
                self.assertEqual(said[0][0], 400)
                self.not_ready(ran, "Close GitHub's page", "No key arrived, and nothing was stored", code=2, opened=None)
                self.assertEqual(self.files(), [])
                self.assertFalse([p for _, p, _ in site.requests if "app-manifests" in p])

    def test_a_forged_answer_does_not_break_off_the_real_one(self):
        site = self.site

        def person(address):
            if address.startswith("file:"):
                page = site.our_page(address)
                root = page.rsplit("/", 1)[0]
                self.assertEqual(site.read(root + "/created?code=forged&state=forged")[0], 400)
                self.assertEqual(site.read(root + "/created")[0], 400)
                self.assertEqual(site.read(page, host="rebound.example.com")[0], 404)
                for path in ("/", "/other", "/index.html"):  # another program that found the port
                    status, text = site.read(root + path)
                    self.assertEqual((status, "state" in text, "manifest" in text), (404, False, False))
            site.click(address)
        self.ready(site.setup(person=person))

    def test_an_app_that_the_organization_does_not_own(self):
        site = self.site
        site.new_owner = ("someone", 12, "User")
        ran = site.setup()
        self.not_ready(ran, "does not belong to shokobo, so its key was not stored", code=2, opened=None)
        self.assertEqual(self.files(), [])

    def test_answers_without_a_usable_key(self):
        site = self.site
        good = {"owner": account(ORG, ORG_ID, "Organization"), "client_id": "Iv1.example", "pem": "-----BEGIN RSA PRIVATE " + "KEY-----\nx\n"}
        for change in ({"pem": None}, {"pem": "nothing"}, {"client_id": 5}, {"owner": None}):
            with self.subTest(change=change):
                site.app = None
                ran = site.setup(person=lambda address, change=change: site.create(address, answers=good | change))
                self.not_ready(ran, "elete ", code=2, opened=None)
                self.assertEqual(self.files(), [])

    def test_a_key_that_is_there_is_never_replaced(self):
        site = self.site

        def person(address):
            site.create(address)
        site.key.parent.mkdir(parents=True)
        # Another run stores its key while this one waits for GitHub.
        real = site.answer

        def answered(method, url, login, body):
            if "conversions" in url.path:
                site.key.write_text("the other run's key")
            return real(method, url, login, body)
        site.answer = answered
        ran = site.setup(person=person)
        self.not_ready(ran, "another key came to", "If the app is there, delete it", code=2, opened=None)
        self.assertEqual(site.key.read_text(), "the other run's key")


class ACodeReachesThisCommandOrNobody(Case):
    def test_a_code_that_github_does_not_know_does_not_end_the_wait(self):
        site = self.site

        def person(address):
            if address.startswith("file:"):
                site.create(address, send=lambda back: site.read(re.sub("code=[^&]*", "code=unknown", back)))
                time.sleep(0.5)
                self.assertEqual(site.read(site.back)[0], 200)
            else:
                site.click(address)
        ran = site.setup(person=person)
        self.assertIn("A code came that GitHub does not know. Still waiting", ran.text)
        self.ready(ran)

    def test_a_click_after_the_end_gives_nothing_away(self):
        for sent in (signal.SIGINT, signal.SIGKILL):
            with self.subTest(sent=sent.name):
                site = self.site = Site()
                self.addCleanup(site.close)

                def person(address, site=site, sent=sent):
                    site.create(address, send=lambda _: None)  # GitHub's page stays open
                    site.run.send_signal(sent)
                ran = site.setup(person=person)
                if sent == signal.SIGINT:
                    self.not_ready(ran, "Close GitHub's page", code=2, opened=None)
                port = int(site.back.split(":")[2].split("/")[0])
                with socket.socket() as other:
                    other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    with self.assertRaises(OSError):
                        other.bind(("127.0.0.1", port))
                        other.listen()
                status, text = site.read(site.back)
                self.assertEqual(status, 410)
                self.assertIn("this page did nothing", text)
                self.assertNotIn("elete", text + ran.text.partition("Next: ")[2])  # there is nothing to delete
                self.assertEqual((len(site.codes), self.files(), site.app), (1, [], None))  # nobody used it
                self.ready(site.setup())

    def test_the_address_is_kept_while_the_code_may_still_be_good(self):
        site = self.site
        site.fails["POST /app-manifests/.*"] = 502
        ran = site.setup()
        self.not_ready(ran, "GitHub did not give the new app's key", "Next: Close GitHub's page. Look at https://github.com/organizations/shokobo/settings/apps",
                       "If the app is there, delete it", code=2, opened=None)
        self.assertRegex(ran.text, r"To end it when the page is closed: kill \d+")
        self.assertEqual((site.read(site.back)[0], len(site.codes)), (410, 1))  # the tab, loaded again
        site.fails.clear()
        self.ready(site.setup())

    def test_the_address_is_free_again_when_it_has_served(self):
        site = self.site
        self.ready(site.setup())
        with socket.socket() as other:
            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            other.bind(("127.0.0.1", int(site.back.split(":")[2].split("/")[0])))
        self.assertEqual(subprocess.run(["pgrep", "-f", str(site.scripts)], capture_output=True).stdout, b"")


class WhatArrivedIsKeptOrNamed(Case):
    def test_a_code_is_taken_or_the_browser_is_told_that_it_is_too_late(self):
        for stopped in (True, False):
            page = browser.Manifest(ORG, {})
            self.addCleanup(page.server.server_close)
            page.stopped = stopped
            self.assertTrue(page.take("first"))
            self.assertTrue(page.take("first"))  # the page loaded again
            self.assertEqual(page.next_code(end=0), "first")  # what is there comes before a stop and the end of the time
            self.assertIsNone(page.next_code(end=0))
            self.assertFalse(page.take("second"))

    def test_a_stop_from_the_moment_that_the_browser_says_received(self):
        for sent in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
            for wait in (0, 0.02, 0.05, 0.1):
                with self.subTest(sent=sent.name, wait=wait):
                    site = self.site = Site()
                    self.addCleanup(site.close)

                    def person(address, site=site, sent=sent, wait=wait):
                        if address.startswith("file:"):
                            site.create(address)
                            time.sleep(wait)
                            site.run.send_signal(sent)
                    self.not_ready(site.setup(person=person), "key is on this machine, in", "Next: The app's key is on this machine.", code=2, opened=None)
                    self.assertEqual(site.key.read_bytes(), site.app_file.read_bytes())
        self.ready(site.setup(), opened=[INSTALL])

    def test_stops_while_the_key_is_on_its_way(self):
        site = self.site
        real = site.answer

        def answered(method, url, login, body):
            if "conversions" in url.path:
                for sent in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT) * 2:
                    site.run.send_signal(sent)
                    time.sleep(0.02)
            return real(method, url, login, body)
        site.answer = answered
        self.not_ready(site.setup(), "Next: The app's key is on this machine.", code=2, opened=None)
        self.ready(site.setup(), opened=[INSTALL])

    def test_a_browser_that_is_gone_before_the_answer(self):
        site = self.site

        def reset(back):
            host, port = back.split("/")[2].split(":")
            with socket.create_connection((host, int(port))) as browser:
                browser.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                browser.sendall(f"GET {back.split(port, 1)[1]} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode())
                time.sleep(0.01)
        self.ready(site.setup(person=lambda a: site.create(a, send=reset) if a.startswith("file:") else site.click(a)))

    def test_a_connection_to_github_that_breaks(self):
        site = self.site
        real, tries = site.answer, []

        def broken(method, url, login, body):
            if "conversions" in url.path:
                tries.append(url.path)
                if len(tries) < 4:
                    return 502, None
            return real(method, url, login, body)
        site.answer = broken
        self.ready(site.setup())
        self.assertEqual(len(tries), 4)

    def test_an_answer_that_is_lost(self):
        site = self.site
        real, tries = site.answer, []

        def lost(method, url, login, body):
            said = real(method, url, login, body)
            tries.append(url.path) if "conversions" in url.path else None
            return (502, None) if len(tries) == 1 and "conversions" in url.path else said
        site.answer = lost
        ran = site.setup()
        self.not_ready(ran, "GitHub's answer with the new app's key was lost", "Nothing was stored",
                       "Next: Look at https://github.com/organizations/shokobo/settings/apps", "If the app is there, delete it", code=2, opened=None)
        with self.assertRaises(OSError):
            site.read(site.back)  # the code is used, so the address is free
        self.assertNotIn("No key arrived", ran.text)
        self.assertEqual(self.files(), [])
        self.not_ready(site.setup(enter=False), "its key is not on this machine", APPS + "/advanced")
        site.app = None
        self.ready(site.setup())

    def test_a_disk_that_takes_nothing(self):
        site = self.site
        (site.home / ".config").mkdir()
        (site.home / ".config/example-agents").write_text("a file")
        self.not_ready(site.setup(), "nothing can be written in", "No page was opened", "Next: Correct this", code=2)
        (site.home / ".config/example-agents").unlink()
        real = site.answer

        def full(method, url, login, body):
            if "conversions" in url.path:
                site.key.parent.chmod(0o500)
            return real(method, url, login, body)
        site.answer = full
        ran = site.setup()
        self.not_ready(ran, "GitHub has made the app, but its key could not be written", "Nothing was stored", "Next: Look at ", code=2, opened=None)
        self.assertEqual(self.files(), [])

    def test_only_the_second_file_fails(self):
        site = self.site
        real = site.answer

        def blocked(method, url, login, body):
            if "conversions" in url.path:
                (site.key.parent / "app.json").mkdir()
            return real(method, url, login, body)
        site.answer = blocked
        ran = site.setup()
        self.assertIn("app.json could not be written. It only says which app", ran.text)
        self.ready(ran)
        (site.key.parent / "app.json").rmdir()
        self.ready(site.setup(enter=False), opened=[])
        self.assertEqual(json.loads((site.key.parent / "app.json").read_text()), {"client_id": "Iv1.example"})


class EveryStateHasAWayOut(Case):
    """What the command names is done here as it says, and the next run ends well."""

    def test_a_key_that_is_not_whole(self):
        for left in (b"", b"-----BEGIN RSA", b"half"):
            for app in (True, False):
                with self.subTest(left=left, app=app):
                    site = self.site = Site()
                    self.addCleanup(site.close)
                    site.finished()
                    (site.key.parent / "app.json").unlink()
                    site.key.write_bytes(left)
                    site.google.empty("agent-helper-github-app")
                    if app:
                        self.not_ready(site.setup(enter=False), "is not a whole key", APPS + "/key_pairs", f"chmod 600 '{site.key}'")
                        site.key.write_bytes(site.app_file.read_bytes())
                        self.ready(site.setup(), opened=[])
                    else:
                        site.app, site.places = None, []
                        self.not_ready(site.setup(enter=False), f"If the app was deleted, delete the folder {site.key.parent}")
                        subprocess.run(["rm", "-r", str(site.key.parent)], check=True)
                        self.ready(site.setup())

    def test_a_key_without_its_client_id_whose_app_is_not_to_be_seen(self):
        for change in ("private", "renamed"):
            with self.subTest(change=change):
                site = self.site = Site()
                self.addCleanup(site.close)
                site.finished()
                (site.key.parent / "app.json").unlink()
                site.is_public = change != "private"
                if change == "renamed":
                    site.app |= {"slug": "my-helper", "name": "My Helper"}
                ran = site.setup(enter=False)
                self.not_ready(ran, "does not say which app the key belongs to")
                line = re.search(r"^ +(echo .*)$", ran.text, re.M)[1]
                subprocess.run(["sh", "-c", line.replace("ID\"}'", "Iv1.example\"}'")], check=True)
                self.ready(site.setup(), opened=[APPS + "/advanced" if change == "private" else f"https://github.com/organizations/{ORG}/settings/apps/my-helper"])

    def test_a_client_id_of_another_app(self):
        site = self.site
        site.finished()
        (site.key.parent / "app.json").write_text('{"client_id": "Iv1.other"}')
        self.ready(site.setup(enter=False), opened=[])
        self.assertEqual(json.loads((site.key.parent / "app.json").read_text()), {"client_id": "Iv1.example"})


class GitHubsLimits(Case):
    def limit(self, status=403, minutes=12):
        return status, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int(time.time()) + minutes * 60)}

    def test_the_limit_without_a_login_holds_up_nothing_else(self):
        site = self.site
        for status in (403, 429):
            with self.subTest(status=status):
                site = self.site = Site()
                self.addCleanup(site.close)
                site.fails["GET /apps/.*"] = self.limit(status)
                ran = site.setup()
                when = time.strftime("%H:%M", time.localtime(int(site.fails["GET /apps/.*"][1]["X-RateLimit-Reset"])))
                self.not_ready(ran, f"too many calls. The limit ends at {when}, in 12 min", "Next: Run the same command again after ", opened=None)
                self.assertEqual(ran.opened[1:], [INSTALL])
                last = ran.text.split("Reading all of it back:")[1]
                self.assertEqual((last.count("\nok  "), last.count("\nNOT READ ")), (LINES - 3, 1), ran.text)
                self.assertEqual(site.actions.starts, [], "tested, though not all is right")
                site.fails.clear()
                self.ready(site.setup(), opened=[])

    def test_the_install_page_is_opened_all_the_same_in_a_later_run(self):
        site = self.site
        site.make_app()
        site.keep_key()
        site.fails["GET /apps/.*"] = self.limit()
        ran = site.setup()
        self.not_ready(ran, "too many calls", opened=[INSTALL])
        self.assertIn("ok        it reaches example/product and no other repository", ran.text)

    def test_few_calls_go_without_a_login(self):
        site = self.site
        self.ready(site.setup())
        self.assertLessEqual(len([p for _, p, _ in site.requests if p.startswith("/apps/")]), 3)

    def test_the_limit_of_his_login(self):
        site = self.site
        for call in ("GET /gh/user", "GET /gh/repos/example/product"):
            site.fails = {call: self.limit(minutes=33)}
            self.not_ready(site.setup("--check"), "The limit ends at", "in 33 min", "Next: Run the same command again after", code=2)
        site.fails = {"GET /gh/user": (403, {"Retry-After": "120"})}
        self.not_ready(site.setup("--check"), "in 2 min", code=2)

    def test_gh_without_any_login(self):
        self.site.fails = {"GET /gh/user": 499}
        self.not_ready(self.site.setup("--check"), "gh gave no answer. Look at: gh auth status", code=2)


class ItsWords(Case):
    def test_what_github_shows_is_announced(self):
        ran = self.site.setup()
        self.ready(ran)
        for text in ('"Confirm access"', 'click "Create GitHub App for shokobo"', "Its next page shows only the name", 'click "Approve & Install"',
                     "\nInstall the app on example/product:\n", '"Redirect URI"', APPS + "/key_pairs"):
            self.assertIn(text, ran.text)
        self.assertNotIn("not right", ran.text)

    def test_the_next_step_after_a_correction_is_not_the_old_one(self):
        site = self.site
        site.make_app("other")
        site.keep_key()
        ran = site.setup(stop_at="Install the app on", person=lambda a: None if "installations/new" in a else site.click(a))
        self.not_ready(ran, code=2, opened=None)
        self.assertNotIn("must be called", ran.text.split("Next: ")[1])


class WhenItGoesOtherwise(Case):
    def test_no_click_in_time_and_then_a_second_run(self):
        site = self.site
        site.times(wait=0.5)
        self.not_ready(site.setup(person=lambda _: None), "GitHub sent nothing in time", "No key arrived, and nothing was stored", code=2, opened=None)
        self.assertEqual(list(site.home.rglob("*"))[1:], [])
        site.times()
        self.ready(site.setup())

    def test_a_stop_at_any_point_and_then_a_second_run(self):
        points = {"Press Enter": (lambda _: None, False, [INSTALL], 1), "Make the app:": (lambda _: None, True, [INSTALL], 1),
                  "installations/new": (None, True, [INSTALL], 0)}
        for point, (person, enter, opened, creates) in points.items():
            with self.subTest(point=point):
                site = Site()
                self.addCleanup(site.close)
                self.site = site
                ran = site.setup(stop_at=point, enter=enter, person=person or (lambda a, site=site: site.click(a) if a.startswith("file:") else None))
                self.not_ready(ran, "Stopped: by Ctrl-C", code=2, opened=None)
                if creates:
                    self.assertEqual(self.files(), [])
                else:
                    self.assertIn("The app's key is on this machine. It is not installed on example.", ran.text)
                again = site.setup()
                self.ready(again, opened=opened)
                self.assertEqual(len([u for u in again.opened if u.startswith("file:")]), creates)

    def test_every_signal_stops_it_the_same_way(self):
        for sent in (signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
            with self.subTest(sent=sent.name):
                self.not_ready(self.site.setup(stop_at="Waiting", sent=sent, person=lambda _: None), "No key arrived", code=2, opened=None)
                self.assertEqual(list(self.site.home.rglob("*"))[1:], [])

    def test_the_app_was_made_but_its_key_is_not_here(self):
        site = self.site
        site.make_app()
        for looks, says in ((200, "its key is not on this machine"), (403, "GitHub has an app example-helper, but does not show it to you")):
            site.is_public, site.private_looks = False, looks
            for args in ((), ("--check",)):
                self.not_ready(site.setup(*args, enter=False), says, *((f"to {site.key.parent}", "Delete GitHub App") if looks == 200 else ('"Make public"',)))

    def test_the_key_alone_copied_from_the_other_machine(self):
        self.site.finished()
        (self.site.key.parent / "app.json").unlink()
        self.ready(self.site.setup(enter=False), opened=[])

    def test_he_changes_the_name(self):
        site = self.site
        site.times(wait=0.7)
        ran = site.setup(person=lambda a: site.create(a, name="My Helper") if a.startswith("file:") else None)
        self.not_ready(ran, "the app is called my-helper, and must be called example-helper", opened=None)
        renaming = f"https://github.com/organizations/{ORG}/settings/apps/my-helper"
        self.assertEqual(ran.opened[1:], [renaming])  # it does not go on
        self.assertEqual(site.key.read_bytes(), site.app_file.read_bytes())
        site.times()
        self.ready(site.setup(), opened=[renaming, INSTALL])

    def test_nothing_later_is_opened_when_github_does_not_answer_about_the_name(self):
        for at in range(5):
            with self.subTest(at=at):
                site = self.site = Site()
                self.addCleanup(site.close)
                site.times(wait=0.5)
                real, asked = site.answer, []

                def broken(method, url, login, body, real=real, asked=asked, at=at):
                    if url.path == "/app":
                        asked.append(url.path)
                        if at < len(asked) <= at + 2:
                            return 502, None
                    return real(method, url, login, body)
                site.answer = broken
                ran = site.setup(person=lambda a, site=site: site.create(a, name="My Helper") if a.startswith("file:") else None)
                self.not_ready(ran, opened=None)
                self.assertLessEqual(set(ran.opened[1:]), {f"https://github.com/organizations/{ORG}/settings/apps/my-helper"})

    def test_the_name_is_somebody_elses(self):
        site = self.site
        site.strangers_apps["example-helper"] = answer("app", slug="example-helper", owner=account("a-stranger", 7, "User"))
        self.not_ready(site.setup(enter=False), "belongs to somebody else's app", "Choose another `product`")
        self.assertFalse([p for _, p, _ in site.requests if p.startswith("/apps/")], "asked without a login where his would do")
        site.make_app("other-name")
        site.keep_key()
        self.not_ready(site.setup(enter=False), "belongs to somebody else's app")

    def test_he_closes_the_install_page(self):
        site = self.site
        site.times(wait=0.7)
        ran = site.setup(person=lambda a: site.click(a) if a.startswith("file:") else None)
        self.not_ready(ran, "it is not installed on example", opened=None)
        site.times()
        self.ready(site.setup(), opened=[INSTALL])

    REFUSED = ('If GitHub answers "This App has changed since you last viewed it", nothing was installed: open this same link again, and click again. '
               'Choose nothing from the list of accounts that it shows then: the page behind it has "All repositories" chosen.')

    def test_github_refuses_the_first_click(self):
        """As the real one did, on the first view of that page in a new browser. The person opens the link once more."""
        site, read = self.site, []

        def person(address):
            if "installations/new" not in address:
                return site.click(address)

            def again():
                read.append(site.printed.split("Install the app on")[1])
                site.click(address)
            timer = threading.Timer(1.5, again)  # the first click did nothing
            self.addCleanup(timer.join)
            timer.start()
        ran = site.setup(person=person)
        self.assertIn(self.REFUSED, read[0], "it stands there before anything more is done")
        self.assertIn(f"  Open: {INSTALL}", read[0])
        self.assertNotIn("Done.", read[0])
        self.ready(ran, opened=[INSTALL])

    def test_a_run_that_ends_there_says_it_too(self):
        site = self.site
        site.make_app()
        site.keep_key()
        ran = site.setup("--check")
        self.not_ready(ran)
        self.assertIn(self.REFUSED, ran.text.split("Next: ")[1])

    def test_he_installs_it_too_widely(self):
        for values, says in (({"repository_selection": "all"}, "it reaches all repositories of example"),
                             ({"repositories": [("example/product", 5150), ("example/private-notes", 5151)]}, "it reaches example/product, example/private-notes"),
                             ({"repositories": [("example/another", 5151)]}, "it reaches example/another"),
                             ({"repositories": []}, "it reaches no repository"),
                             ({"repositories": [(f"example/r{n}", n) for n in range(150)]}, "and 140 more")):
            with self.subTest(says=says):
                site = self.site = Site()
                self.addCleanup(site.close)

                def person(address, site=site, values=values):
                    site.install(**values) if "installations/new" in address else site.click(address)
                ran = site.setup(person=person)
                self.assertIn(says, ran.text)
                self.ready(ran, opened=[INSTALL, PLACE])

    def test_he_installs_it_on_another_account_of_his(self):
        site = self.site
        site.memberships.append(("his-org", 902, "admin"))
        chosen = iter([lambda: site.install("his-org", 902, "Organization"), site.install])

        def person(address):
            next(chosen)() if "installations/new" in address else site.click(address)
        ran = site.setup(person=person)
        self.assertIn("it is installed on his-org, where it has nothing to do", ran.text)
        self.ready(ran, opened=[INSTALL, "https://github.com/organizations/his-org/settings/installations/77", INSTALL])

    def test_an_installation_on_the_organization_itself(self):
        site = self.site
        site.finished()
        site.install(ORG, ORG_ID, "Organization")
        page = f"https://github.com/organizations/{ORG}/settings/installations/78"
        self.not_ready(site.setup("--check"), "installed on shokobo, where it has nothing to do", page)
        self.ready(site.setup(), opened=[page])

    def test_suspended_and_private(self):
        site = self.site
        site.finished()
        site.places[0]["suspended_at"] = "2020-01-01T00:00:00Z"
        site.is_public = False
        self.not_ready(site.setup("--check"), "it is suspended on example", "it cannot be read without a login")
        self.ready(site.setup(), opened=[APPS + "/advanced", PLACE])


class ChangedRights(Case):
    def test_more_fewer_and_other_rights(self):
        for has, says, opened in (
                ({"contents": "read"}, ['issues: now "No access", must be "Read and write"'], [APPS + "/permissions", PLACE]),
                ({**RIGHTS, "issues": "read"}, ['issues: now "Read-only", must be "Read and write"'], [APPS + "/permissions", PLACE]),
                # GitHub takes rights away without a yes, so the second page has nothing to ask.
                ({**RIGHTS, "actions": "write"}, ['actions: now "Read and write", must be "No access"'], [APPS + "/permissions"]),
                ({"contents": "write", "brand_new_right": "read"},
                 ['contents: now "Read and write", must be "Read-only"', 'issues: now "No access"', 'brand_new_right: now "Read-only", must be "No access"'], [APPS + "/permissions", PLACE])):
            with self.subTest(has=has):
                site = self.site = Site()
                self.addCleanup(site.close)
                site.make_app(rights=has)
                site.install()
                site.keep_key()
                self.not_ready(site.setup("--check"), *says)
                ran = site.setup()
                self.ready(ran, opened=opened)

    def test_saved_but_not_accepted(self):
        site = self.site
        site.make_app()
        site.install(rights={"metadata": "read", "contents": "read"})
        site.keep_key()
        ran = site.setup()
        first = ran.text.split("Press Enter")[0]
        self.assertIn("ok        its rights are those of the definition", first)
        self.assertIn("DIFFERS   its installation on example has the same rights\n            issues: now \"No access\", must be \"Read and write\"", first)
        self.ready(ran, opened=[PLACE])

    def test_an_app_that_gets_events(self):
        site = self.site
        site.finished()
        site.app["events"] = ["push"]
        self.not_ready(site.setup("--check"), "events: it gets push, must get none")
        self.ready(site.setup(), opened=[APPS + "/permissions"])


class OkOnlyAfterAsking(Case):
    def test_a_failed_call_is_never_ok(self):
        site = self.site
        site.finished()
        for call, line in (("GET /app", "the key signs in"), ("GET /apps/.*", "the app is public"), ("GET /app/installations", "it is installed on"),
                           ("POST /app/installations/77/access_tokens", "it reaches"), ("GET /installation/repositories", "it reaches"),
                           ("GET /repos/example/product/installation", "a login as a run makes it"), ("DELETE /installation/token", "a login as a run makes it")):
            for status in (403, 500):
                with self.subTest(call=call, status=status):
                    site.fails = {call: status}
                    ran = site.setup("--check")
                    site.github_logins.clear()  # where ending is what failed
                    self.not_ready(ran, f"status {status}")
                    self.assertNotIn(f"ok        {line}", ran.text)
                    self.assertNotIn("delete the folder", ran.text)

    def test_a_missing_field_is_never_ok(self):
        for holder, name, line in (("app", "slug", "the key signs in"), ("app", "owner", "the key signs in"), ("app", "id", "the app is public"),
                                   ("app", "permissions", "its rights are"), ("app", "events", "its rights are"),
                                   ("place", "suspended_at", "it is installed on"), ("place", "permissions", "its installation on"),
                                   ("place", "repository_selection", "it reaches"), ("place", "target_id", "it is installed on"),
                                   ("place", "target_type", "it is installed on")):
            with self.subTest(holder=holder, name=name):
                site = self.site = Site()
                self.addCleanup(site.close)
                site.finished()
                real = site.answer

                def without(method, url, login, body, real=real, name=name, wanted="/app" if holder == "app" else "/app/installations"):
                    status, said = real(method, url, login, body)
                    if url.path == wanted:
                        for row in said if isinstance(said, list) else [said]:
                            row.pop(name, None)
                    return status, said
                site.app = dict(site.app)
                site.answer = without
                ran = site.setup("--check")
                self.not_ready(ran)
                self.assertNotIn(f"ok        {line}", ran.text)

    def test_a_key_that_github_does_not_take(self):
        site = self.site
        site.finished()
        site.app = None
        self.not_ready(site.setup(enter=False), "GitHub does not accept the key", "If the app was deleted, delete the folder", APPS + "/key_pairs")
        site.make_app()
        site.key.write_text("not a key")
        site.google.empty("agent-helper-github-app")
        self.not_ready(site.setup(enter=False), "is not a whole key", APPS + "/key_pairs")
        site.key.unlink()
        site.key.symlink_to("nowhere")
        self.not_ready(site.setup(enter=False), "cannot be read", "delete it")

    def test_an_app_of_another_owner(self):
        site = self.site
        site.new_owner = ("someone", 12, "User")
        site.finished()
        ran = site.setup(enter=False)
        self.not_ready(ran, "belongs to another owner than shokobo")
        self.assertRegex(ran.text, '(?m)^Next: An agent may run with this app, so transfer it to shokobo: .*"Transfer ownership".* Only if nothing uses it, delete the app')

    def test_a_key_that_others_can_read(self):
        site = self.site
        site.finished()
        site.key.chmod(0o640)
        self.not_ready(site.setup("--check"), "is not closed to others", f"chmod 600 '{site.key}'")

    def test_a_login_wider_than_asked_for(self):
        site = self.site
        site.finished()
        site.change = lambda made: made | ({"permissions": {**FULL, "actions": "write"}} if "repositories" in made else {})
        self.not_ready(site.setup("--check"), "a login with other rights or repositories than asked for")


class Strangers(Case):
    def test_they_change_nothing_and_are_not_named(self):
        site = self.site
        site.finished()
        ours = site.places.pop()
        for n in range(130):  # so that ours is on the second page
            site.install(f"stranger-{n}", 10_000 + n, "User", repository_selection="all", rights={"metadata": "read"})
        site.install("stranger-business", OWNER_ID, "Enterprise")  # numbered on its own
        site.places[-1]["account"] = None
        site.places.append(ours | {"id": 500})
        before = json.dumps(site.places)
        ran = site.setup(enter=False)
        self.ready(ran, opened=[])
        self.assertNotIn("stranger", ran.text)
        self.assertEqual(json.dumps(site.places), before)
        site.places.pop()
        ran = site.setup("--check")
        self.not_ready(ran, "it is not installed on example")
        self.assertNotIn("stranger", ran.text)


class OrganizationsHeBelongsTo(Case):
    def test_an_installation_there_is_named_and_changes_no_result(self):
        site = self.site
        site.finished()
        site.install("others-org", 901, "Organization")
        ran = site.setup("--check")
        self.ready(ran)
        self.assertIn("it is also installed on others-org, an organization that you belong to. If that was you, uninstall it: "
                      "https://github.com/organizations/others-org/settings/installations/78", ran.text)


class HisLoginsOnly(Case):
    def test_an_apps_login_stops_it_before_anything(self):
        site = self.site
        for me in (None, {"login": "x[bot]", "id": 3, "type": "Bot"}):
            for args in ((), ("--check",)):
                with self.subTest(me=me, args=args):
                    site.me = me
                    site.requests.clear()
                    self.not_ready(site.setup(*args, enter=False), "gh has no login of a person", code=2)
                    self.assertEqual([p for _, p, _ in site.requests], ["/gh/user"])

    def test_only_check_runs_without_a_terminal(self):
        site = self.site
        site.finished()
        for args, code in (((), 2), (("--check",), 0)):
            site.requests.clear()
            ran = subprocess.run([str(site.scripts / "agent"), "setup", "helper", "--repository", "example/product", *args], env=site.environment(),
                                 stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
            self.assertEqual(ran.returncode, code, ran.stderr)
            self.assertEqual(site.requests == [], code == 2)

    def test_check_never_opens_or_changes_anything(self):
        site = self.site
        ran = site.setup("--check")
        self.not_ready(ran, "there is no app example-helper to be seen", "Run the command without --check")
        self.assertEqual(self.files(), [])
        site.make_app(rights={"contents": "read"})
        site.keep_key()
        before = (json.dumps(site.app), self.files())
        ran = site.setup("--check")
        self.not_ready(ran, 'issues: now "No access"', "it is not installed on example")
        self.assertEqual((json.dumps(site.app), self.files()), before)

    def test_organizations_that_his_login_cannot_list_are_said_to_be_not_read(self):
        site = self.site
        site.finished()
        self.assertNotIn("organization of yours", site.setup("--check").text)
        site.memberships = None
        ran = site.setup("--check")
        self.ready(ran)
        self.assertIn("whether it is installed on an organization of yours", ran.text)


class WhatItReads(Case):
    def test_the_products_name(self):
        site = self.site
        good = site.product_config
        for name in ("a", "a1-b2", "3d", "thirteen-long"):
            with self.subTest(name=name):
                site.product_config = good.replace("product: example", f"product: {name}")
                self.assertIn(f"Its GitHub app: {name}-helper,", site.setup("--check").text)
        for name in ("Example", "a_b", '"-a"', "a-", "a--b", "fourteen-chars", "a.b", '""', "../x"):
            with self.subTest(name=name):
                site.product_config = good.replace("product: example", f"product: {name}")
                self.not_ready(site.setup("--check"), ".agents/config.yml, product", code=2)
        site.product_config = good.replace("product: example\n", "")
        self.not_ready(site.setup("--check"), "the field product is missing", code=2)

    def test_the_version_that_the_product_names(self):
        site = self.site
        site.git("tag", "v1")
        site.agent_json["identities"]["github_app"] = {"actions": "read"}
        site.write_market()
        self.assertIn("  actions: read", site.setup("--check").text)
        site.product_config = site.product_config.replace("agents: main", "agents: v1")
        self.assertIn("  contents: read\n  issues: write", site.setup("--check").text)

    def test_what_cannot_be_used_stops_it(self):
        for args in (("--repository", "x"), ("--repository", "../x"), ("--repository", "a/..")):
            self.assertEqual(self.site.setup(*args).code, 2)
        for agent in ("Helper", "helper-run", "common", "../x", "x" * 21):
            self.assertEqual(self.site.setup(agent=agent).code, 2)
        self.not_ready(self.site.setup(agent="missing"), "no plugin missing", code=2)
        self.assertEqual(self.files(), [])


if __name__ == "__main__":
    unittest.main()
