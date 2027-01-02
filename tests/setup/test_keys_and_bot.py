"""What `scripts/agent setup` promises about an agent's keys in the store and its bot on Zulip, against
stand-ins for both. No key here is a real one: each is marked, and looked for wherever it may not be.
"""
import json
import os
import re
import signal
import subprocess
import sys
import unittest
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent.parent / "scripts/lib")]
from common import Refused, whole  # noqa: E402
from github_site import Site  # noqa: E402
from standins import PROVIDER, mark  # noqa: E402
from test_setup import INSTALL, Case  # noqa: E402

APP, CLAUDE, BOT = "agent-helper-github-app", "agent-helper-claude", "agent-helper-zulip"
BACK = "Reading all of it back:"
SET_UP = "Apply the product's own set-up of the store first"


def adds(calls):
    return [args for args in calls if "add" in args]


class Whole(Case):
    """An agent with an app, an account, a bot and one more key."""

    def setUp(self):
        self.new_site()

    def new_site(self):
        self.site = Site()
        self.addCleanup(self.site.close)
        self.site.give_it_everything()
        self.google, self.zulip = self.site.google, self.site.zulip
        return self.site

    def finished(self):
        self.site.finished()

    def right(self, ran):
        self.assertEqual(ran.code, 0, ran.text)
        self.assertNotRegex(re.split(f"{BACK}|The state now:", ran.text)[-1], r"\n(DIFFERS|MISSING|NOT READ) ")
        self.all_right(ran)
        self.clean(ran)

    def clean(self, ran):
        super().clean(ran)
        self.assertLessEqual({m for m, _ in self.zulip.requests}, {"GET"}, "something was changed or sent on Zulip")
        self.assertFalse((self.site.home / ".config/gcloud").exists(), "gcloud wrote a log")

    def check(self, *says, code=1):
        """--check, which must not find all right."""
        self.google.calls()
        before = self.google.at.read_bytes()
        ran = self.site.setup("--check")
        self.not_ready(ran, *says, code=code)
        self.assertEqual(self.google.at.read_bytes(), before)
        return ran


class TheWholeJourney(Whole):
    def test_from_nothing_to_ready_and_then_nothing_to_do(self):
        site = self.site
        ran = site.setup()
        self.right(ran)
        self.assertEqual(ran.opened[1:], [INSTALL])
        first, _, last = ran.text.partition("Press Enter to begin. ")
        for text in ("On GitHub:\nMISSING ", f"MISSING   the key {APP}\n            nothing is stored yet as {APP}", f"ok        the key {CLAUDE} is stored, enabled and not empty",
                     "On Zulip:\nok        the Zulip bot's key works at https://127.0.0.1:", 'ok        the bot is subscribed to the channel that PRODUCT_ZULIP_AGENTS_CHANNEL names',
                     "to make the app example-helper (2 clicks), and to install it on example/product (1 click)", f"stored in Google's project example-agents, as the newest version of {APP}. Its older versions stay",
                     "Yours: 3 clicks on GitHub, which may ask for your passkey or password first, and one answer, which you type."):
            self.assertIn(text, first)
        self.assertLess(last.index("Install the app on"), last.index(f"The app's key is stored in Google's project example-agents, as the newest version of {APP}."))
        self.assertEqual(self.google.versions(APP), [("enabled", site.key.read_bytes())])
        self.assertEqual(site.key.read_bytes(), site.app_file.read_bytes())
        self.assertEqual(adds(self.google.calls()), [["secrets", "versions", "add", APP, "--project", "example-agents", "--data-file=-", "--quiet"]])

        before, zulip = self.google.at.read_bytes(), json.dumps(self.zulip.me)
        for args in ((), ("--check",)):
            again = site.setup(*args, enter=0)
            self.right(again)
            self.assertEqual((again.opened, "Press Enter" in again.text), ([], False))
            self.assertEqual((self.google.at.read_bytes(), json.dumps(self.zulip.me)), (before, zulip))
            self.assertEqual({a for args in self.google.calls() for a in args[:3]}, {"config", "list", "--format=json(core.account,auth)", "iam", "service-accounts",
                                                                                    "describe", "secrets", "versions", "access"})

    def test_the_key_of_another_app_is_replaced_and_destroyed_after_the_test(self):
        self.finished()
        other = mark("another-app").encode()
        self.google.marked.append(other.decode())
        self.google.put(APP, other)
        self.check(f"DIFFERS   the key {APP}\n            another key is stored as {APP}", "Next: Run the command without --check: it stores the app's key.")
        ran = self.site.setup()
        self.right(ran)
        self.assertEqual(ran.opened, [])
        self.assertIn("Yours: nothing more than Enter.", ran.text)
        self.assertIn("It takes the place of the key that is there now. If that place is not example/product's, press Ctrl-C.", ran.text)
        key = self.site.key.read_bytes()
        self.assertEqual(self.google.versions(APP), [("enabled", key), ("destroyed", b""), ("enabled", key)])

    def test_a_newest_version_that_is_switched_off_is_replaced(self):
        for state in ("disabled", "destroyed"):
            self.new_site()
            self.finished()
            self.google.put(APP, b"x", state)
            self.check(f"the newest version of {APP}, 2, is {state}")
            ran = self.site.setup()
            if state == "disabled":  # nobody can say what it holds, so it is the person who destroys it
                self.not_ready(ran, "One thing is left: a replaced key.", f"gcloud secrets versions destroy 2 --secret={APP}")
            else:
                self.right(ran)
            self.assertEqual([s for s, _ in self.google.versions(APP)], ["enabled", state, "enabled"])
            self.assertEqual(self.google.versions(APP)[2][1], self.site.key.read_bytes())

    def test_a_store_that_shows_the_new_version_late(self):
        self.finished()
        self.google.put(APP, b"another")
        self.google.set(late_after_add=2)
        self.right(self.site.setup())
        self.assertEqual(len(self.google.versions(APP)), 3)

    def test_what_the_definition_names_is_all_that_is_asked(self):
        self.finished()
        for identities, secrets, keys in (({"gcp_service_account": {}}, [], []), ({"zulip_bot": {}}, ["claude", "chat"], ["zulip", "claude", "chat"])):
            with self.subTest(identities=identities):
                site = self.new_site()
                site.agent_json |= {"identities": identities, "secrets": secrets}
                site.write_market()
                site.actions.runs_every_day()
                ran = site.setup(enter=0)
                self.right(ran)
                self.assertEqual("On Zulip:" in ran.text, "zulip_bot" in identities)
                calls = self.google.calls()
                self.assertEqual([a[3] for a in calls if a[2] == "list"], [f"agent-helper-{k}" for k in keys] * 2)  # again for when it was made
                self.assertEqual([a[3].split("@")[0] for a in calls if a[0] == "iam"], ["agent-helper", "agent-helper-run"][:1 + ("gcp_service_account" in identities)])
                self.assertNotIn("Look yourself", ran.text)


class OnlyAKeyThatGitHubAccepts(Whole):
    def test_a_key_that_is_not_this_agents_app_is_not_stored(self):
        def refused(site):
            site.app = None

        def renamed(site):
            site.app |= {"slug": "my-helper", "name": "My Helper"}

        def foreign(site):
            site.app["owner"] |= {"login": "someone"}

        def silent(site):
            site.fails["GET /app"] = 500
        for change in (refused, renamed, foreign, silent):
            with self.subTest(change=change.__name__):
                site = self.new_site()
                site.times(wait=0.5)
                self.finished()
                self.google.put(APP, b"another")
                change(site)
                ran = site.setup(person=lambda _: None)
                self.not_ready(ran, opened=None)
                self.assertEqual(adds(self.google.calls()), [])

    def test_github_is_asked_right_before_the_storing(self):
        site = self.site
        self.finished()
        self.google.put(APP, b"another")
        real = site.answer

        def answered(method, url, login, body):
            # What GitHub said at the start does not count: from Enter on it refuses the key.
            return (401, None) if url.path == "/app" and site.pressed else real(method, url, login, body)
        site.answer = answered
        ran = site.setup()
        self.not_ready(ran, "GitHub did not confirm it just now")
        self.assertEqual(adds(self.google.calls()), [])


    def test_a_page_that_he_closes_does_not_keep_the_key_from_the_store(self):
        site = self.site
        site.times(wait=0.7)
        ran = site.setup(person=lambda a: site.click(a) if a.startswith("file:") else None)
        self.not_ready(ran, "it is not installed on example", opened=None)
        self.assertEqual(self.google.versions(APP), [("enabled", site.key.read_bytes())])


class TheOtherKeys(Whole):
    def test_each_that_cannot_be_used_is_named_with_the_line_that_stores_it(self):
        self.finished()
        good = self.google.state()
        for versions, says in (([], f"nothing is stored yet as {CLAUDE}"), ([["disabled", ""]], f"the newest version of {CLAUDE}, 1, is disabled"),
                               ([["enabled", "eA=="], ["destroyed", ""]], f"the newest version of {CLAUDE}, 2, is destroyed"),
                               ([["enabled", "IAo="]], f"the newest version of {CLAUDE}, 1, is empty")):
            with self.subTest(says=says):
                self.google.write(good | {"secrets": good["secrets"] | {CLAUDE: versions}})
                ran = self.site.setup(enter=0)
                self.not_ready(ran, f"MISSING   the key {CLAUDE}\n            ", says, "Next: To make a new one, run: claude setup-token.",
                               f"\n      gcloud secrets versions add {CLAUDE} --project example-agents --data-file=FILE\n")
                self.assertIn("ok        the bot is no administrator", ran.text)  # it hides nothing else
                self.assertEqual(adds(self.google.calls()), [])

    def test_the_line_that_it_gives_is_one_that_stores_the_key(self):
        self.finished()
        self.google.set(secrets=self.google.state()["secrets"] | {CLAUDE: []})
        line = re.search(r"^ +(gcloud .*)$", self.site.setup("--check").text, re.M)[1]
        self.assertEqual(line, f"gcloud secrets versions add {CLAUDE} --project example-agents --data-file=FILE")

    def test_several_are_each_explained_and_the_app_is_made_and_stored_all_the_same(self):
        site = self.site
        site.agent_json["secrets"] = ["claude", "chat"]
        site.write_market()
        self.google.set(secrets=self.google.state()["secrets"] | {CLAUDE: [], "agent-helper-chat": []})
        ran = site.setup()
        self.not_ready(ran, "Next: To make a new one, run: claude setup-token", "Also: What it is and where it is made, the agent's plugin says: "
                       f"https://github.com/shokobo/agents/tree/{site.git('rev-parse', 'main')}/plugins/helper", "versions add agent-helper-chat ", opened=None)
        self.assertEqual(self.google.versions(APP), [("enabled", site.key.read_bytes())])
        self.assertEqual(len(adds(self.google.calls())), 1)

    def test_a_missing_bot_key_says_where_zulip_gives_one(self):
        self.finished()
        self.google.set(secrets=self.google.state()["secrets"] | {BOT: []})
        ran = self.site.setup(enter=0)
        self.not_ready(ran, "Zuliprc configuration", f"versions add {BOT} ", "NOT READ  the bot is what the agent needs")
        self.assertEqual(self.zulip.requests, [])


class AStoreThatWasNeverSetUp(Whole):
    def test_nothing_is_stored_and_it_says_what_comes_first(self):
        good = self.google.state()
        secrets, accounts = good["secrets"], good["accounts"]
        for change, says in (({"secrets": {k: v for k, v in secrets.items() if k != APP}}, f"Google has no key {APP}"),
                             ({"secrets": {k: v for k, v in secrets.items() if k != CLAUDE}}, f"Google has no key {CLAUDE}"),
                             ({"accounts": {"agent-helper": False}}, "Google has no account agent-helper-run"), ({"accounts": {}}, "Google has no account agent-helper"),
                             ({"fails": {"secrets versions": "PERMISSION_DENIED: SERVICE_DISABLED"}}, "switched off")):
            with self.subTest(says=says):
                site = self.new_site()
                self.finished()
                mine = self.google.state()
                mine["secrets"][APP] = []
                if "secrets" in change:
                    mine["secrets"] = {k: v for k, v in mine["secrets"].items() if k in change["secrets"]}
                else:
                    mine |= change
                self.google.write(mine)
                ran = site.setup(enter=0)
                self.not_ready(ran, says, f"Next: {SET_UP}")
                self.assertEqual(adds(self.google.calls()), [])
                self.google.write(mine | {"accounts": accounts, "fails": {}, "secrets": {APP: [], CLAUDE: secrets[CLAUDE], BOT: self.new_bot()}})
                self.right(site.setup())

    def new_bot(self):
        self.google.put("x", self.zulip.zuliprc())
        return self.google.state()["secrets"]["x"]

    def test_the_app_is_made_all_the_same_and_its_key_waits(self):
        site = self.site
        accounts = self.google.state()["accounts"]
        self.google.set(accounts={})
        ran = site.setup()
        self.not_ready(ran, "The app's key is not stored in this run", f"Next: {SET_UP}", opened=None)
        self.assertEqual((adds(self.google.calls()), site.key.exists()), ([], True))
        self.google.set(accounts=accounts)
        ran = site.setup()
        self.right(ran)
        self.assertEqual(ran.opened, [])

    def test_an_account_that_is_switched_off(self):
        self.finished()
        self.google.set(accounts={"agent-helper": False, "agent-helper-run": True})
        self.check("DIFFERS   the accounts that helper signs in with", "gcloud iam service-accounts enable agent-helper-run@example-agents.iam.gserviceaccount.com --project example-agents")

    def test_a_store_that_this_command_does_not_know(self):
        self.site.product_config = self.site.product_config.replace("kind: gcp", "kind: other")
        self.not_ready(self.site.setup("--check"), "there is no store of this kind", code=2)


class ALoginOfTheirOwn(Whole):
    ME = {"account": "person@example.com", "auth": {}, "fails": {}}

    def test_without_a_usable_login_it_says_so_and_opens_the_sign_in_after_enter(self):
        ended = "There was a problem refreshing your current auth tokens: Reauthentication failed.\nPlease run:\n\n  $ gcloud auth login\n"
        for state, says in (({"account": ""}, "gcloud has no login of yours"), ({"account": "ci@example-agents.iam.gserviceaccount.com"}, "gcloud is signed in as a service account"),
                            ({"account": "1-compute@developer.gserviceaccount.com"}, "service account"), ({"account": "principal://iam.example/x"}, "service account"),
                            ({"fails": {"--project": ended}}, "Google does not accept the login that gcloud has"),
                            ({"account": "else@example.com", "fails": {"--project": "PERMISSION_DENIED: no"}}, "Google refuses it to else@example.com")):
            with self.subTest(says=says, state=state):
                site = self.new_site()
                self.finished()
                self.google.set(sign_in=self.ME, **state)
                self.google.calls()
                checked = site.setup("--check")
                self.not_ready(checked, says, "NOT READ  the key ", "Next: Have else@example.com given the role" if "refuses" in says else "Next: Run the command without --check: it asks you to sign in")
                self.assertIn("ok        it reaches example/product", checked.text)
                calls = self.google.calls()
                self.assertNotIn(["auth", "login"], calls)
                if "service account" in says or not state.get("account", "x"):  # nothing at all is asked with it
                    self.assertEqual({a[0] for a in calls}, {"config"})
                # Before Enter nothing is opened.
                self.not_ready(site.setup(enter=0, stop_at="Press Enter to sign in"), "Stopped: by Ctrl-C", code=2)
                self.assertNotIn(["auth", "login"], self.google.calls())
                ran = site.setup()
                self.right(ran)
                self.assertIn("The store of keys shows nothing to the account" if "refuses" in says else "You are not signed in to the store of keys: ", ran.text)
                self.assertLess(ran.text.index("You are now logged in as [person@example.com]"), ran.text.index("On GitHub:"))
                self.assertEqual(self.google.calls().count(["auth", "login"]), 1)

    def test_a_sign_in_that_does_not_help(self):
        for sign_in, says in ((None, "The sign-in did not finish"), ({"account": "else@example.com", "fails": {"--project": "PERMISSION_DENIED"}}, "Google refuses it to else@example.com")):
            with self.subTest(says=says):
                site = self.new_site()
                self.google.set(account="", sign_in=sign_in)
                ran = site.setup(enter=1, stop_at="Press Enter to begin")
                self.not_ready(ran, says, "The app's key is not stored in this run", code=2, opened=None)
                self.assertEqual(adds(self.google.calls()), [])

    def test_a_gcloud_that_works_as_somebody_else(self):
        self.finished()
        for name in ("impersonate_service_account", "access_token_file", "credential_file_override", "authorization_token_file"):
            self.google.set(auth={name: "x"})
            self.check(f"Next: Run: gcloud config unset auth/{name}")
            self.assertEqual({a[0] for a in self.google.calls()}, {"config"})

    def test_without_gcloud(self):
        self.finished()
        tools = self.site.folder / "tools"
        tools.mkdir()
        for tool in ("env", "sh", "cat"):
            (tools / tool).symlink_to(Path("/usr/bin") / tool)
        (self.site.shims / "gcloud").unlink()
        ran = self.site.setup("--check", environment={"PATH": f"{self.site.shims}:{tools}"})
        self.not_ready(ran, "gcloud is not installed, or not on the PATH", "Next: Install gcloud: https://cloud.google.com/sdk/docs/install. Then run the same command again.")
        self.assertIn("ok        it reaches example/product", ran.text)


class TheStoresScript(Whole):
    """As README.md, "Another store", says that this command calls one."""

    def call(self, *args, key=b"", **more):
        env = self.site.environment(STORE_AGENT="helper", STORE_SETTINGS=json.dumps({"project": "example-agents", "provider": PROVIDER}), **more)
        ran = subprocess.run([str(self.site.scripts / "stores/gcp"), "person", *args], env=env, input=key, capture_output=True, timeout=60)
        self.assertLessEqual(ran.stderr.count(b"\n"), 2)
        for secret in (*self.site.secret_values(), *([key.decode("latin-1")] if len(key) > 8 else [])):
            self.assertNotIn(secret, ran.stderr.decode())
        return ran.returncode, ran.stdout

    def test_how_each_call_ends(self):
        self.google.put("agent-helper-new", None)
        key = bytes(range(256)) * 20
        self.assertEqual(self.call("read", "agent-helper-new"), (5, b""))
        self.assertEqual(self.call("add", "agent-helper-new", key=key), (0, b""))
        self.assertEqual(self.call("read", "agent-helper-new"), (0, key))
        self.assertEqual(self.call("read", "agent-helper-none"), (4, b""))
        self.assertEqual(self.call("add", "agent-helper-none", key=key), (4, b""))
        self.assertEqual((self.call("place"), self.call("place", "gcp_service_account")), ((0, b""), (0, b"")))
        self.google.set(accounts={"agent-helper": False})
        self.assertEqual((self.call("place"), self.call("place", "gcp_service_account")), ((0, b""), (4, b"")))
        self.google.set(accounts={"agent-helper": True})
        self.assertEqual(self.call("place"), (5, b""))
        for args in ((), ("place", "other"), ("read",), ("read", "../x"), ("read", "a", "b"), ("destroy", "agent-helper-new"), ("read", "--format")):
            self.assertEqual(self.call(*args), (1, b""), args)
        self.google.set(accounts={"agent-helper": False}, fails={"--project": "PERMISSION_DENIED"})
        for args in (("place",), ("read", "agent-helper-new"), ("add", "agent-helper-new")):
            self.assertEqual(self.call(*args, key=key), (6, b""))
        self.assertEqual(self.call("where"), (0, b"Google's project example-agents\n"))
        self.assertEqual(self.call("copy", "agent-helper-new")[0], 0)
        self.google.set(account="", fails={})
        for args in (("place",), ("read", "agent-helper-new"), ("add", "agent-helper-new")):
            self.assertEqual(self.call(*args, key=key), (3, b""))
        self.assertEqual(self.call("line", "agent-helper-new")[0], 0)
        self.google.set(account="person@example.com", says={"versions list": "odd"})
        for args in (("versions", "agent-helper-new"), ("read", "agent-helper-new"), ("destroy", "agent-helper-new", "1")):
            self.assertEqual(self.call(*args), (7, b""))

    def test_each_form_that_an_answer_may_not_have(self):
        name = "agent-helper-new"
        self.google.put(name, b"a key")
        row = {"name": f"projects/1/secrets/{name}/versions/1", "state": "ENABLED", "createTime": "2026-01-31T12:00:00Z"}
        self.google.set(says={"versions list": json.dumps([row])})
        self.assertEqual(self.call("versions", name), (0, b"1 enabled 2026-01-31T12:00:00Z\n"))
        bad = [row | change for change in ({"createTime": "2026-01-31T12:00:00"}, {"createTime": None}, {"state": "enabled"}, {"state": None}, {"state": []},
                                           {"name": "projects/1/secrets/agent-helper-other/versions/1"}, {"name": f"{row['name']}0/x"}, {"name": 1})]
        for form, args, answers in (("versions list", ("versions", name), ("", "odd", "null", "{}", '""', "1", '["odd"]', "[null]", "[{}]", *(json.dumps([one]) for one in bad), json.dumps([row, bad[0]]))),
                                    ("versions access", ("read", name), ("odd!", "a")),
                                    ("iam service-accounts", ("place",), ("", "odd", "agent-helper@example-agents.iam.gserviceaccount.com\todd")),
                                    ("config list", ("place",), ("", "odd", "[1]", '{"core": 1}', '{"auth": 1}'))):
            for answer in answers:
                with self.subTest(form=form, answer=answer):
                    self.google.set(says={form: answer})
                    self.assertEqual(self.call(*args), (7, b""))

    def test_the_versions_are_printed_with_their_whole_time(self):
        for n, state in enumerate(("enabled", "destroyed", "disabled", "enabled")):
            self.google.put("agent-helper-new", b"key %d" % n, state=state, ago=1000 - n)
        code, said = self.call("versions", "agent-helper-new")
        rows = [row.split(" ") for row in said.decode().splitlines()]
        self.assertEqual((code, [row[:2] for row in rows]), (0, [["4", "enabled"], ["3", "disabled"], ["2", "destroyed"], ["1", "enabled"]]))
        for row in rows:
            self.assertRegex(row[2], r"^[0-9-]{10}T[0-9:]{8}\.[0-9]{6}Z$")
        self.assertEqual([self.call("read", "agent-helper-new"), self.call("read", "agent-helper-new", "1")], [(0, b"key 3"), (0, b"key 0")])

    def test_nothing_is_stored_without_a_whole_key(self):
        for key in (b"", b" \n", b"x" * 70_000):
            self.assertEqual(self.call("add", APP, key=key)[0], 1)
        self.assertEqual(self.google.versions(APP), [])
        with self.assertRaises(Refused), whole(b"x" * 70_000):
            pass
        with whole(b"all of it") as end:
            self.assertEqual(os.read(end.fileno(), 100), b"all of it")
            self.assertEqual(os.read(end.fileno(), 100), b"")


class NoAnswerIsNeverRight(Whole):
    def test_what_gcloud_says_in_another_form(self):
        self.finished()
        good = self.google.state()
        for form, line in (("config list", "the accounts that helper"), ("iam service-accounts", "the accounts that helper"), (f"list {CLAUDE}", f"the key {CLAUDE}"),
                           (f"access 1 --secret {CLAUDE}", f"the key {CLAUDE}"), (f"list {APP}", f"the key {APP}"), (f"access 1 --secret {APP}", f"the key {APP}")):
            for answer in ("", "[]", "3", "what?", "1 enabled extra", "1 ENABLING", "\N{SNOWMAN}!"):
                with self.subTest(form=form, answer=answer):
                    self.google.write(good | {"says": {form: answer}})
                    ran = self.site.setup("--check")
                    self.not_ready(ran)
                    self.assertNotIn(f"ok        {line}", ran.text)

    def test_what_gcloud_refuses(self):
        self.finished()
        for form, line in (("iam service-accounts", "the accounts that helper"), (f"list {CLAUDE}", f"the key {CLAUDE}"), (f"--secret {CLAUDE}", f"the key {CLAUDE}"),
                           (f"--secret {APP}", f"the key {APP}")):
            with self.subTest(form=form):
                self.google.set(fails={form: "INTERNAL: something"})
                ran = self.check(f"NOT READ  {line}", "gcloud gave no usable answer")
                # Without the time at which each key was made nobody knows whether the last run counts.
                self.assertEqual(ran.text.count("\nNOT READ "), 2 if "list" in form else 1)

    def test_an_answer_that_is_not_understood_is_a_fault_to_report_and_never_shown(self):
        """gcloud did not fail, so the same command would end the same way."""
        self.finished()
        for form, line in ((f"list {CLAUDE}", f"the key {CLAUDE}"), (f"--secret {CLAUDE}", f"the key {CLAUDE}"), (f"list {APP}", f"the key {APP}"),
                           ("iam service-accounts", "the accounts that helper"), ("config list", "the accounts that helper")):
            with self.subTest(form=form):
                self.google.set(says={form: "odd-words!"})
                ran = self.check(f"NOT READ  {line}", "gcloud gave an answer that this command does not understand",
                                 "Next: This is a fault of this command, and nothing that you can correct. Running it again ends the same way. Report it ")
                for words in ("odd-words", "in a few minutes", "run the same command again"):
                    self.assertNotIn(words, ran.text)

    def test_nothing_is_stored_after_an_answer_that_is_not_understood(self):
        self.finished()
        self.google.empty(APP)
        for form in (f"list {APP}", "config list"):
            self.google.set(says={form: "odd"})
            self.google.calls()
            self.not_ready(self.site.setup(enter=0), "This is a fault of this command")
            self.assertEqual(adds(self.google.calls()), [])

    def test_a_key_that_could_not_be_read_is_not_written_over(self):
        self.finished()
        for form in (f"list {APP}", f"--secret {APP}", f"list {CLAUDE}"):
            with self.subTest(form=form):
                self.google.set(secrets=self.google.state()["secrets"] | {APP: [["enabled", "eA=="]]}, fails={form: "INTERNAL"})
                self.google.calls()
                self.not_ready(self.site.setup(enter=0))
                self.assertEqual(adds(self.google.calls()), [])

    def test_an_adding_that_fails(self):
        self.finished()
        self.google.set(secrets=self.google.state()["secrets"] | {APP: []}, fails={"versions add": "INTERNAL"})
        ran = self.site.setup()
        self.not_ready(ran, f"The app's key could not be stored as {APP}: key {APP}: gcloud gave no usable answer.")
        self.assertNotIn("The app's key is stored", ran.text.split("Press Enter")[1])
        self.google.set(fails={})
        self.right(self.site.setup())


class NoKeyLeavesItsPlace(Whole):
    def test_also_when_gcloud_is_set_to_log_everything(self):
        self.google.put(APP, b"another")
        self.right(self.site.setup(environment={"CLOUDSDK_CORE_LOG_HTTP": "true", "CLOUDSDK_CORE_DISABLE_FILE_LOGGING": "false", "CLOUDSDK_CORE_VERBOSITY": "debug",
                                                "CLOUDSDK_CORE_USER_OUTPUT_ENABLED": "false"}))

    def test_a_stop_in_the_middle_leaves_no_key_and_no_half_of_one_and_a_second_run_finishes(self):
        for slow in ("versions add", f"--secret {APP}", f"--secret {BOT}", "iam service-accounts"):
            for sent in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT, signal.SIGKILL):
                with self.subTest(slow=slow, sent=sent.name):
                    site = self.new_site()
                    self.finished()
                    self.google.put(APP, b"another key")
                    self.google.set(slow=slow)
                    waiting = self.google.at.with_name("google.slow")
                    ran = site.setup(stop_when=waiting.exists, sent=sent)
                    self.assertNotEqual(ran.code, 0)
                    self.clean(ran)
                    if sent != signal.SIGKILL:
                        self.assertIn("Next: ", ran.text)
                    key = site.key.read_bytes()
                    self.assertIn([v for _, v in self.google.versions(APP)][2:], ([], [key]))
                    self.google.set(slow="")
                    self.right(site.setup())
                    self.assertEqual([v for _, v in self.google.versions(APP)], [key, b"", key])

    def test_a_stop_between_the_app_and_the_store(self):
        site = self.site
        ran = site.setup(stop_at="installations/new", person=lambda a: site.click(a) if a.startswith("file:") else None)
        self.not_ready(ran, "Next: The app's key is on this machine. It is not installed on example. Run the same command again", code=2, opened=None)
        self.assertEqual((site.key.exists(), self.google.versions(APP)), (True, []))
        ran = site.setup()
        self.right(ran)
        self.assertEqual(ran.opened, [INSTALL])
        self.assertEqual(self.google.versions(APP), [("enabled", site.key.read_bytes())])


class TheBot(Whole):
    def corrected(self, *says, opened):
        """--check says it, and a run waits for the person and sees by itself that it is right."""
        self.check(*says)
        ran = self.site.setup()
        for text in (*says, "Done."):
            self.assertIn(text, ran.text)
        self.assertEqual(ran.opened, [f"{self.zulip.site}/{page}" for page in opened])
        self.right(ran)

    def test_a_bot_that_is_an_administrator(self):
        self.finished()
        for role in ("administrator", "owner"):
            self.zulip.has_role(role)
            self.corrected(f'helper-bot@chat.example.com is an {role} of the organization', 'set "User role" to "Member"', opened=["#organization/bot-list-admin"])
        for role in ("moderator", "guest"):
            self.zulip.has_role(role)
            self.right(self.site.setup("--check"))

    def test_channels_that_it_is_not_in(self):
        self.finished()
        self.zulip.channels = ["another"]
        self.corrected('DIFFERS   the bot is subscribed to the channel that PRODUCT_ZULIP_AGENTS_CHANNEL names\n            helper-bot@chat.example.com is not subscribed to the channel that PRODUCT_ZULIP_AGENTS_CHANNEL names',
                       'with exactly this name:\n  | "helpers"\n        Under "Subscribers", add helper-bot@chat.example.com.', opened=["#channels/all"])

    def test_names_are_compared_exactly(self):
        self.finished()
        for name in ("Helpers", "helpers "):
            self.zulip.channels = ["team updates", name]
            ran = self.site.setup(enter=0)
            self.not_ready(ran, f'the channel that PRODUCT_ZULIP_AGENTS_CHANNEL names is not written like the one that the bot is in:\n  | "{name}"\n', "Make the two names the same")
        self.zulip.channels = ["team updates", "helpers2", "helper"]
        self.check("is not subscribed to the channel that PRODUCT_ZULIP_AGENTS_CHANNEL names")

    def test_only_values_of_that_name_are_channels(self):
        self.finished()
        self.site.product_config = self.site.product_config.replace("PRODUCT_ZULIP_OWNER_CHANNEL", "PRODUCT_CHANNEL")
        self.zulip.channels = ["helpers"]
        ran = self.site.setup("--check")
        self.right(ran)
        self.assertNotIn("team updates", ran.text)
        self.site.product_config = self.site.product_config.replace("CHANNEL: helpers", 'CHANNEL: " "')
        self.check("PRODUCT_ZULIP_AGENTS_CHANNEL names no channel")

    def test_a_key_that_zulip_does_not_take(self):
        self.finished()
        right, self.zulip.key = self.zulip.key, "changed"
        ran = self.site.setup(enter=0)
        self.not_ready(ran, f"{self.zulip.site} does not accept the key", f"{self.zulip.site}/#settings/your-bots", "reactivate it", f"versions add {BOT} --project")
        self.assertNotIn("the bot is no administrator", ran.text)
        self.zulip.key = right
        self.right(self.site.setup())

    def test_the_key_of_a_person(self):
        self.finished()
        self.zulip.me |= {"is_bot": False}
        ran = self.site.setup(enter=0)
        self.not_ready(ran, "DIFFERS   it is a bot's key, and not a person's\n            it is the key of a person, helper-bot@chat.example.com", f"versions add {BOT} ")

    def test_a_stored_text_that_is_no_zuliprc(self):
        self.finished()
        key = self.zulip.key
        for text, says in ((key.encode(), "is not a zuliprc"), (b"\xff\xfe" + key.encode(), "is not a zuliprc"), (self.zulip.zuliprc(key=None), "is not a zuliprc"),
                           (self.zulip.zuliprc(site=None), "is not a zuliprc"), (self.zulip.zuliprc(key=""), "is empty"), (self.zulip.zuliprc(key=f"{key} {key}"), "a character"),
                           (self.zulip.zuliprc() * 2, "is not a zuliprc")):
            with self.subTest(text=text):
                self.google.put(BOT, text)
                self.check(says, f"versions add {BOT} ")
        self.assertEqual(self.zulip.requests, [])


class TheBotsKeyGoesToOneAddress(Whole):
    def test_only_over_https(self):
        self.finished()
        host = self.zulip.site.removeprefix("https://")
        for site in (f"http://{host}", host, f"https://x@{host}", f"https://{host}/other", f"https://{host}?a=b", f"https://{host}#x", "ftp://x", "https://", f"https://{self.zulip.key}@{host}"):
            with self.subTest(site=site):
                self.google.put(BOT, self.zulip.zuliprc(site=site))
                self.check("is not an https address, so the key was not sent there")
        self.assertEqual(self.zulip.requests, [])

    def test_a_certificate_that_nobody_vouches_for(self):
        self.finished()
        ran = self.site.setup("--check", environment={"SSL_CERT_FILE": "/dev/null"})
        self.not_ready(ran, "NOT READ  the Zulip bot's key works", "no usable answer")
        self.assertEqual(self.zulip.requests, [])

    def test_no_redirect_is_followed(self):
        self.finished()
        for status in (301, 302, 303, 307, 308):
            for path in ("users/me", "users/me/subscriptions"):
                with self.subTest(status=status, path=path):
                    self.zulip.requests.clear()
                    self.zulip.answers = {f"/api/v1/{path}": (status, {}, {"Location": f"{self.zulip.site}/elsewhere"})}
                    self.check("NOT READ  ", f"refused with status {status}")
                    self.assertNotIn(("GET", "/elsewhere"), self.zulip.requests)


class ZulipsAnswersAreNeverGuessed(Whole):
    LINES = {"key": "the Zulip bot's key works", "bot": "it is a bot's key", "admin": "the bot is no administrator", "channel": "the bot is subscribed to"}

    def never_ok(self, path, said, *lines, status=200, headers=None):
        self.zulip.answers = {f"/api/v1/{path}": (status, said, headers or {})}
        ran = self.site.setup("--check")
        self.not_ready(ran)
        for line in lines:
            self.assertNotIn(f"ok        {self.LINES[line]}", ran.text)
            self.assertIn(f"NOT READ  {self.LINES[line]}", ran.text)
        return ran

    def test_another_form(self):
        self.finished()
        me = self.zulip.me
        for said, lines in ((b"", ("key",)), (b"<html>", ("key",)), ([], ("key", "bot", "admin")), ({}, ("key",)), (me | {"result": "error"}, ("key", "bot", "admin")),
                            (me | {"is_bot": None}, ("key", "bot")), (me | {"is_bot": "true"}, ("bot",)), (me | {"is_bot": 1}, ("bot",)), (me | {"user_id": "5"}, ("key",)),
                            (me | {"is_admin": None}, ("admin",)), (me | {"is_owner": 0}, ("admin",)), (me | {"role": None}, ("admin",)), (me | {"role": 250}, ("admin",)),
                            ({k: v for k, v in me.items() if k != "role"}, ("admin",)), ({k: v for k, v in me.items() if k != "is_admin"}, ("admin",))):
            with self.subTest(said=said):
                self.never_ok("users/me", said, *lines)
        for said in (b"", {}, {"result": "success"}, {"result": "success", "subscriptions": None}, {"result": "success", "subscriptions": ["helpers", "team updates"]},
                     {"result": "success", "subscriptions": [{"stream": "helpers"}]}, {"result": "error", "subscriptions": [{"name": "helpers"}, {"name": "team updates"}]}):
            with self.subTest(said=said):
                ran = self.never_ok("users/me/subscriptions", said, "channel")
                self.assertIn("ok        the bot is no administrator", ran.text)

    def test_a_refusal(self):
        self.finished()
        for status in (400, 403, 404, 500, 502):
            self.never_ok("users/me", {}, "key", "bot", "admin", status=status)
        ran = self.never_ok("users/me/subscriptions", {"code": "RATE_LIMIT_HIT"}, "channel", status=429, headers={"Retry-After": "600"})
        self.assertRegex(ran.text, r"too many calls\. The limit ends at \d\d:\d\d, in 10 min")

    def test_nothing_that_zulip_says_can_steer_the_terminal(self):
        self.finished()
        self.zulip.me["full_name"] = "Bot\x1b[2J\nok        all"
        self.zulip.channels = ["HELPERS" + " " * 40 + "NOT READY: x".ljust(20), "team updates"]
        self.site.product_config = self.site.product_config.replace("CHANNEL: helpers", f'CHANNEL: "helpers{" " * 40}not ready: x"')
        ran = self.site.setup("--check", columns=60)
        self.assertRegex(ran.text, r'  \| "HELPERS(\n  \|.*)*\n  \| +NOT READY: x')
        self.assertNotRegex(ran.text, "\x1b|ok        all")


class ThePartsAreApart(Whole):
    def test_one_that_cannot_be_read_does_not_hide_the_others(self):
        self.finished()
        self.google.set(fails={"--project": "INTERNAL"})
        ran = self.check("NOT READ  the accounts", f"NOT READ  the key {CLAUDE}")
        self.assertIn("ok        it reaches example/product", ran.text)
        self.google.set(fails={})
        self.site.fails["GET /app"] = 500
        self.check("NOT READ  the key signs in", f"ok        the key {CLAUDE}", "ok        the bot is no administrator")

    def test_zulip_is_corrected_also_when_github_waits(self):
        self.finished()
        self.site.fails["GET /app"] = 500
        self.zulip.has_role("administrator")
        ran = self.site.setup()
        self.not_ready(ran, "NOT READ  the key signs in", "Done.", opened=None)
        self.assertEqual(ran.opened, [f"{self.zulip.site}/#organization/bot-list-admin"])

    def test_a_stop_while_it_waits_for_zulip(self):
        site = self.site
        self.zulip.has_role("administrator")
        ran = site.setup(stop_at="bot-list-admin", person=lambda a: site.click(a) if "github.com" in a or a.startswith("file:") else None)
        self.not_ready(ran, 'Next: The app\'s key is stored. Helper-bot@chat.example.com is an administrator of the organization. Run the same command again', code=2, opened=None)
        self.right(site.setup())
        self.assertEqual(len(self.google.versions(APP)), 1)


if __name__ == "__main__":
    unittest.main()
