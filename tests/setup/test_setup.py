"""What `scripts/agent setup` promises, against a stand-in for GitHub and for the person who clicks.

Run all tests: python3 -m unittest discover -s tests
"""
import json
import signal
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from github_site import FULL, ORG, ORG_ID, OWNER_ID, RIGHTS, Site, account, answer  # noqa: E402

APPS = f"https://github.com/organizations/{ORG}/settings/apps/example-helper"
INSTALL = "https://github.com/apps/example-helper/installations/new/permissions?suggested_target_id=4242&repository_ids[]=5150"
PLACE = "https://github.com/settings/installations/77"
SEVEN = 7  # lines, one for each thing that is read back


class Case(unittest.TestCase):
    def setUp(self):
        self.site = Site()
        self.addCleanup(self.site.close)

    def files(self):
        return sorted(str(p.relative_to(self.site.home)) for p in self.site.home.rglob("*") if not p.is_dir())

    def ready(self, ran, opened=None):
        self.assertEqual(ran.code, 0, ran.text)
        last = ran.text.split("Reading all of it back:")[-1]
        self.assertEqual((last.count("\nok  "), "DIFFERS" in last, "NOT READ" in last), (SEVEN, False, False), ran.text)
        self.assertIn("GitHub is ready.\nhelper does not run yet", ran.text)
        self.assertIn("webhook", ran.text)
        self.clean(ran)
        if opened is not None:
            self.assertEqual([u for u in ran.opened if "127.0.0.1" not in u], opened)
            self.assertEqual(len([u for u in ran.opened if "127.0.0.1" in u]), len(ran.opened) - len(opened))

    def not_ready(self, ran, *says, code=1, opened=()):
        self.assertEqual(ran.code, code, ran.text)
        self.assertNotIn("GitHub is ready", ran.text)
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
                  "pages": "".join(site.pages_seen).encode(), "addresses": site.opened.read_bytes()}
        places |= {str(p): p.read_bytes() for p in site.home.rglob("*") if p.is_file() and p != site.key}
        for secret in site.secret_values():
            for place, text in places.items():
                self.assertNotIn(secret.encode(), text, f"a secret is in: {place}")
        self.assertEqual(site.github_logins, {}, "a login is still alive")
        self.assertEqual({m for m, path, _ in site.requests if path.startswith("/gh/")} - {"GET"}, set())


class TheJourney(Case):
    def test_from_nothing_to_ready_and_then_nothing_to_do(self):
        site = self.site
        ran = site.setup()
        self.ready(ran, opened=[INSTALL])
        for text in ("defined in shokobo/agents at " + site.git("rev-parse", "main")[:12], ".agents/config.yml at c0ffeec0ffee",
                     "  contents: read\n  issues: write", "Missing: the app example-helper and its installation on example/product",
                     f"The key is stored in {site.key}", INSTALL):
            self.assertIn(text, ran.text)
        self.assertEqual({k: v for k, v in site.manifest.items() if k != "redirect_url"}, {
            "name": "example-helper", "url": "https://github.com/shokobo", "public": True, "default_permissions": FULL, "default_events": [],
            "description": "An agent. It works only in the repositories where its owner installed it.",
            "hook_attributes": {"url": "https://github.com/shokobo", "active": False}})
        self.assertRegex(site.manifest["redirect_url"], r"^http://127\.0\.0\.1:\d+/created$")
        self.assertEqual(self.files(), [".config/example-agents/helper/app.json", ".config/example-agents/helper/app.pem"])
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
        self.assertEqual(self.files(), ["elsewhere/example-agents/helper/app.json", "elsewhere/example-agents/helper/app.pem"])

    def test_a_new_app_that_takes_a_moment_to_show(self):
        self.site.lag = 3
        self.ready(self.site.setup(), opened=[INSTALL])

    def test_a_browser_that_opens_a_connection_and_says_nothing(self):
        import socket
        site, idle = self.site, []

        def person(address):
            if "127.0.0.1" in address:
                port = int(address.split(":")[2].strip("/"))
                idle.extend(socket.create_connection(("127.0.0.1", port)) for _ in range(3))
            site.click(address)
        self.ready(site.setup(person=person))
        for connection in idle:
            connection.close()

    def test_a_definition_without_an_app(self):
        site = self.site
        site.agent_json["identities"] = {"zulip_bot": {}}
        site.write_market()
        ran = site.setup(enter=False)
        self.assertEqual((ran.code, ran.opened, self.files()), (0, [], []), ran.text)
        self.assertIn("no github_app, so there is nothing to make", ran.text)
        site.strangers_apps["example-helper"] = answer("app", slug="example-helper", owner=account("stranger", 7, "User"))
        self.assertEqual(site.setup(enter=False).code, 0)
        site.strangers_apps.clear()
        site.make_app()
        self.not_ready(site.setup(enter=False), "the app example-helper exists", APPS + "/advanced")
        site.keep_key()
        self.not_ready(site.setup(enter=False), APPS + "/advanced", f"then the folder {site.key.parent}")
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
                self.not_ready(ran, "No key arrived, and nothing was stored", code=2, opened=None)
                self.assertEqual(self.files(), [])
                self.assertFalse([p for _, p, _ in site.requests if "app-manifests" in p])

    def test_a_forged_answer_does_not_break_off_the_real_one(self):
        site = self.site

        def person(address):
            if "127.0.0.1" in address:
                self.assertEqual(site.read(address + "created?code=forged&state=forged")[0], 400)
                self.assertEqual(site.read(address + "created")[0], 400)
                self.assertEqual(site.read(address, host="rebound.example.com")[0], 404)
                self.assertEqual(site.read(address + "other")[0], 404)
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
                self.not_ready(ran, code=2, opened=None)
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
        self.not_ready(ran, "could not be written", "delete it", code=2, opened=None)
        self.assertEqual(site.key.read_text(), "the other run's key")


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
                ran = site.setup(stop_at=point, enter=enter, person=person or (lambda a, site=site: site.click(a) if "127.0.0.1" in a else None))
                self.not_ready(ran, "Stopped: by Ctrl-C", code=2, opened=None)
                if creates:
                    self.assertEqual(self.files(), [])
                else:
                    self.assertIn("The key is stored. It is not installed on example.", ran.text)
                again = site.setup()
                self.ready(again, opened=opened)
                self.assertEqual(len([u for u in again.opened if "127.0.0.1" in u]), creates)

    def test_every_signal_stops_it_the_same_way(self):
        for sent in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(sent=sent.name):
                self.not_ready(self.site.setup(stop_at="Waiting", sent=sent, person=lambda _: None), "No key arrived", code=2, opened=None)
                self.assertEqual(list(self.site.home.rglob("*"))[1:], [])

    def test_signals_while_the_key_is_on_its_way_do_not_lose_it(self):
        site = self.site
        real, runs = site.answer, []

        def answered(method, url, login, body):
            if "conversions" in url.path:
                for pid in subprocess.run(["pgrep", "-f", str(site.scripts / "agent")], capture_output=True, text=True).stdout.split():
                    for sent in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                        subprocess.run(["kill", f"-{sent.value}", pid], check=False)
                    runs.append(pid)
            return real(method, url, login, body)
        site.answer = answered
        self.ready(site.setup())
        self.assertTrue(runs)

    def test_the_app_was_made_but_its_key_did_not_arrive(self):
        site = self.site
        site.fails["POST /app-manifests/.*"] = 500
        self.not_ready(site.setup(), "refused with status 500", "If GitHub made the app, delete it", code=2, opened=None)
        self.assertEqual(self.files(), [])
        site.fails.clear()
        for args in ((), ("--check",)):
            self.not_ready(site.setup(*args, enter=False), "its key is not on this machine", f"Copy the key from the machine that has it to {site.key}",
                           APPS + "/advanced")

    def test_the_key_alone_copied_from_the_other_machine(self):
        self.site.finished()
        (self.site.key.parent / "app.json").unlink()
        self.ready(self.site.setup(enter=False), opened=[])

    def test_he_changes_the_name(self):
        site = self.site
        site.times(wait=0.7)
        ran = site.setup(person=lambda a: site.create(a, name="My Helper") if "127.0.0.1" in a else None)
        self.not_ready(ran, "the app is called my-helper, and must be called example-helper", opened=None)
        renaming = f"https://github.com/organizations/{ORG}/settings/apps/my-helper"
        self.assertEqual(ran.opened[1:], [renaming])  # it does not go on
        self.assertEqual(site.key.read_bytes(), site.app_file.read_bytes())
        site.times()
        self.ready(site.setup(), opened=[renaming, INSTALL])

    def test_the_name_is_somebody_elses(self):
        site = self.site
        site.strangers_apps["example-helper"] = answer("app", slug="example-helper", owner=account("a-stranger", 7, "User"))
        self.not_ready(site.setup(enter=False), "belongs to somebody else's app", "Choose another `product`")
        site.make_app("other-name")
        site.keep_key()
        self.not_ready(site.setup(enter=False), "belongs to somebody else's app")

    def test_he_closes_the_install_page(self):
        site = self.site
        site.times(wait=0.7)
        ran = site.setup(person=lambda a: site.click(a) if "127.0.0.1" in a else None)
        self.not_ready(ran, "it is not installed on example", opened=None)
        site.times()
        self.ready(site.setup(), opened=[INSTALL])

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
                ({"contents": "read"}, ["issues: now no access, must be write"], [APPS + "/permissions", PLACE]),
                ({**RIGHTS, "issues": "read"}, ["issues: now read, must be write"], [APPS + "/permissions", PLACE]),
                # GitHub takes rights away without a yes, so the second page has nothing to ask.
                ({**RIGHTS, "actions": "write"}, ["actions: now write, must be no access"], [APPS + "/permissions"]),
                ({"contents": "write", "brand_new_right": "read"},
                 ["contents: now write, must be read", "issues: now no access", "brand_new_right: now read, must be no access"], [APPS + "/permissions", PLACE])):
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
        self.assertIn("DIFFERS   its installation on example has the same rights\n            issues: now no access, must be write", first)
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
        self.not_ready(site.setup(enter=False), "GitHub does not accept the key", "If the app was deleted, delete the folder")
        site.make_app()
        site.key.write_text("not a key")
        self.not_ready(site.setup(enter=False), "cannot sign")
        site.key.unlink()
        site.key.symlink_to("nowhere")
        self.not_ready(site.setup(enter=False), "cannot be read")

    def test_an_app_of_another_owner(self):
        site = self.site
        site.new_owner = ("someone", 12, "User")
        site.finished()
        self.not_ready(site.setup(enter=False), "belongs to another owner than shokobo")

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
        self.not_ready(ran, "there is no app example-helper", "Run the command without --check")
        self.assertEqual(self.files(), [])
        site.make_app(rights={"contents": "read"})
        site.keep_key()
        before = (json.dumps(site.app), self.files())
        ran = site.setup("--check")
        self.not_ready(ran, "issues: now no access", "it is not installed on example")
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
