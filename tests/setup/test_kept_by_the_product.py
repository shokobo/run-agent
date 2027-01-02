"""What `scripts/agent setup` promises for an agent whose plugin is `.agents/<agent>/` of the product's
repository, and not in the marketplace. What must hold:

- It is set up as one of the marketplace is, and a plugin that a run refuses is refused here with the same words.
- It is read at the commit at which .agents/config.yml was read, with the person's own `gh`.
- Nothing is opened, stored or started for an agent that is in both places, or in neither.
- The product may be private: of its plugin nothing is ever on the disk, and the terminal shows no text of it.
"""
import json
import re
import signal
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from actions_site import WORKFLOW  # noqa: E402
from github_site import GIT_ENV  # noqa: E402
from test_keys_and_bot import APP, CLAUDE, Whole  # noqa: E402
from test_first_run import OFF, QUESTION  # noqa: E402
from test_setup import INSTALL  # noqa: E402

from standins import World  # noqa: E402

PLACE = ".agents/helper"
PRIVATE = "marked-private-text"
BOTH = "the plugin helper is in both the marketplace and .agents/helper/ of example/product, and must be in exactly one of them"
NEITHER = "there is no plugin helper: it is in neither the marketplace nor .agents/helper/ of example/product, and must be in exactly one of them"


class Kept(Whole):
    def new_site(self):
        site = super().new_site()
        self.actions = site.actions
        site.git("rm", "-r", "--quiet", "plugins/helper")
        site.commit()
        site.put("skills/backlog/SKILL.md", PRIVATE, at=site.product)
        self.change()
        return site

    def files_of(self, **agent_json):
        return {f"{PLACE}/.claude-plugin/plugin.json": json.dumps({"name": "helper"}), f"{PLACE}/agents/helper.md": PRIVATE,
                f"{PLACE}/agent.json": json.dumps(self.site.agent_json | agent_json)}

    def change(self, files=None, links=None, **agent_json):
        """A commit on the product's main."""
        self.site.main = self.site.write_product({**self.files_of(**agent_json), **(files or {})}, {f"{PLACE}/skills/backlog": "../../../skills/backlog", **(links or {})})
        self.actions.commits.append((self.site.main, WORKFLOW))  # a run that starts now names it
        return self.site.main

    def remove(self, path):
        self.site.git("rm", "-r", "--quiet", path, at=self.site.product)
        self.site.main = self.site.write_product()

    def stopped(self, ran, says):
        """Before anything was opened, stored or started."""
        self.not_ready(ran, f"Stopped: {says}", "Next: Correct this, then run the same command again.", code=2)
        self.assertEqual((ran.text.count("ok  "), self.files(), self.actions.starts, self.actions.sets), (0, [], [], []))
        self.assertEqual(self.google.calls(), [])
        self.assertEqual([m for m, _, _ in self.site.requests if m not in ("GET", "POST")], [])
        self.assertNotIn(PRIVATE, ran.text)


class TheJourney(Kept):
    def test_from_nothing_to_ready_and_then_nothing_to_do(self):
        site, commit = self.site, self.site.main
        ran = site.setup()
        self.right(ran)
        self.assertEqual(ran.opened[1:], [INSTALL])
        self.assertTrue(ran.text.startswith(f"helper, defined in .agents/helper/ of example/product at {commit[:12]}\n"
                                            f"for example/product, .agents/config.yml at {commit[:12]}\n"), ran.text)
        self.assertIn("with these rights:\n  contents: read\n  issues: write\n", ran.text)
        self.assertNotIn("shokobo/agents", ran.text)
        self.assertEqual(self.google.versions(APP), [("enabled", site.key.read_bytes())])
        self.assertEqual((len(self.actions.starts), self.actions.sets), (1, ['["helper"]']))
        for again in (site.setup(enter=0), site.setup("--check")):
            self.right(again)
            self.assertEqual(again.opened, [])
        self.assertEqual(len(self.actions.starts), 1)

    def test_check_opens_and_changes_nothing(self):
        self.check("there is no app example-helper to be seen", "Next: Run the command without --check")

    def test_the_link_to_the_plugin_is_one_to_the_product_at_that_commit(self):
        self.change(secrets=["claude", "chat"])
        self.google.set(secrets=self.google.state()["secrets"] | {CLAUDE: [], "agent-helper-chat": []})
        ran = self.site.setup("--check")
        self.assertIn(f"the agent's plugin says: https://github.com/example/product/tree/{self.site.main}/.agents/helper Save it", ran.text)
        self.assertNotIn("shokobo/agents", ran.text)


class ATestOfAnotherPlugin(Kept):
    """A test counts only if its run had the plugin that this command read."""

    GONE = f"does not count any more: it did not have the {PLACE}/ that this command read"

    def tested(self):
        ran = self.site.setup(says="no")
        self.assertIn(OFF, ran.text)
        self.assertEqual(len(self.actions.starts), 1)

    def test_one_that_changed_since_is_tested_again(self):
        for what, files in (("its text", {f"{PLACE}/agents/helper.md": "Another text."}), ("a skill that it links to", {"skills/backlog/SKILL.md": "Another skill."})):
            with self.subTest(what=what):
                self.new_site()
                self.tested()
                self.change(files)
                self.not_ready(self.site.setup("--check"), self.GONE, "Next: Run the command without --check: it tests helper again.")
                ran = self.site.setup()
                self.right(ran)
                self.assertIn(self.GONE, ran.text.split("Press Enter")[0])
                self.assertEqual((len(self.actions.starts), self.actions.sets), (2, ['["helper"]']))

    def test_another_change_of_the_product_asks_for_no_new_test(self):
        self.tested()
        self.change({"README.md": "x", "skills/other/SKILL.md": "x", ".agents/helper.md": "x", ".agents/writer/agent.json": "{}"})
        self.right(self.site.setup())
        self.assertEqual(len(self.actions.starts), 1)

    def test_one_that_changes_right_before_the_test(self):
        """All was checked against the first definition, and the run has the second."""
        site, first = self.site, self.site.main
        real = self.actions.answer

        def answer(method, path, *more):
            if path.endswith("/dispatches") and site.main == first:
                self.change(secrets=["claude", "chat"])
            return real(method, path, *more)
        self.actions.answer = answer
        ran = site.setup()
        self.not_ready(ran, self.GONE, "Next: Run the same command again: it tests helper again.", opened=None)
        self.assertNotIn(QUESTION, ran.text)
        self.assertEqual((len(self.actions.starts), self.actions.sets), (1, []))

    def test_a_run_from_before_the_product_kept_it(self):
        """The plugin was not there, or not whole. That stops nothing: it only does not count."""
        site = self.site
        self.tested()
        run, now = self.actions.runs[-1], site.main
        for gone in (PLACE, f"{PLACE}/agent.json"):
            with self.subTest(gone=gone):
                self.remove(gone)
                self.actions.commits.insert(0, (site.main, WORKFLOW))
                run["head_sha"], site.main = site.main, now
                self.not_ready(site.setup("--check"), self.GONE)
                self.change()


class WhereItIs(Kept):
    def test_in_both_places_or_in_neither(self):
        site = self.site
        site.write_market()
        for args in ((), ("--check",)):
            self.stopped(site.setup(*args), BOTH)
        for left in self.files_of():  # also where one of them is not whole: somebody meant it
            with self.subTest(left=left):
                self.remove(PLACE)
                site.main = site.write_product({left: self.files_of()[left]})
                self.stopped(site.setup(), BOTH)
        site.git("rm", "-r", "--quiet", "plugins/helper")
        site.commit()
        self.remove(PLACE)
        for args in ((), ("--check",)):
            self.stopped(site.setup(*args), NEITHER)

    def test_what_is_no_plugin_there_changes_nothing_for_one_of_the_marketplace(self):
        site = self.site
        market = site.write_market()
        self.remove(PLACE)
        site.main = site.write_product({".agents/helper.md": "x", ".agents/helper/skills/more/SKILL.md": "x", ".agents/helper-two/agent.json": "x"})
        ran = site.setup("--check")
        self.assertTrue(ran.text.startswith(f"helper, defined in shokobo/agents at {market[:12]} (main)\nfor example/product, "), ran.text)

    def test_it_is_read_at_the_commit_of_the_products_file(self):
        """main moves on right after the command asked for it, and the files on the disk are others again."""
        site, first = self.site, self.site.main
        real = site.gh_answer

        def moves_on(path, query=""):
            said = real(path, query)
            if path == "repos/example/product/commits/main" and site.main == first:
                self.change(identities={"github_app": {"actions": "write"}})
                (site.product / PLACE / "agent.json").write_text("{}")
            return said
        site.gh_answer = moves_on
        ran = site.setup("--check")
        self.assertNotEqual(site.main, first)
        self.assertIn(f"of example/product at {first[:12]}\n", ran.text)
        self.assertIn("with these rights:\n  contents: read\n  issues: write\n\n", ran.text)
        asked = {m[1] for _, path, _ in site.requests if (m := re.search("/git/trees/(.+)", path))}
        self.assertIn(first, asked)
        self.assertNotIn(site.main, asked)


class WhatARunRefuses(Kept):
    def same(self, says, config=World.CONFIG):
        """`prepare` refuses it at that commit, and so does this command, with the same words."""
        site = self.site
        real, site.answer = site.answer, lambda *asked: World.answer(site, *asked)
        refused = site.prepare(config)
        site.answer = real
        self.assertEqual(refused.stdout, "reason=no plugin\n", refused.stderr)
        words = refused.stderr.removeprefix("prepare: no plugin: ").strip()
        self.assertIn(says, words)
        site.product_config = config
        site.requests.clear()
        self.stopped(site.setup(), words.replace("this repository", "example/product") + ".")

    def test_a_plugin_that_is_not_whole(self):
        for gone, says in ((".claude-plugin", ".agents/helper/ has no .claude-plugin/plugin.json"), ("agent.json", "has no agent.json")):
            with self.subTest(gone=gone):
                self.change()
                self.remove(f"{PLACE}/{gone}")
                self.same(says)

    def test_a_definition_that_asks_for_more(self):
        self.site.keys["agent-helper-marketplace"] = b"marked-marketplace-key"
        for change in ({"id": "other"}, {"image": "../x"}, {"keys": []}, {"identities": {"slack_bot": {}}}, {"identities": {"github_app": {}}}, {"secrets": ["marketplace"]},
                       {"secrets": ["github-app"]}):
            with self.subTest(change=change):
                self.change(**change)
                self.same("agent.json", "agents_key: marketplace\n" + World.CONFIG if change == {"secrets": ["marketplace"]} else World.CONFIG)

    def test_links_and_names(self):
        bad = f"{PLACE}/skills/bad"
        for target in ("/etc/passwd", "../../config.yml", "../../../skills", "../../../skills/none"):
            with self.subTest(target=target):
                self.change(links={bad: target})
                self.same("a link in a plugin")
        self.remove(bad)
        for name in ("a b", "\u00e9"):
            with self.subTest(name=name):
                self.change({f"{PLACE}/{name}": "x"})
                self.same("plain names")
                self.remove(f"{PLACE}/{name}")

    def test_a_place_that_is_no_folder(self):
        site, commit = self.site, self.site.main
        text = site.git("rev-parse", f"HEAD:{PLACE}/agents/helper.md", at=site.product)
        for path, mode, oid in ((PLACE, "120000", text), (PLACE, "160000", commit), (PLACE, "100644", text), (".agents", "120000", text), (".agents", "160000", commit)):
            with self.subTest(path=path, mode=mode):
                site.git("read-tree", "HEAD", at=site.product)
                site.git("rm", "-r", "--quiet", "--cached", path, at=site.product)
                site.git("update-index", "--add", "--cacheinfo", f"{mode},{oid},{path}", at=site.product)
                site.main = site.started_on = site.git("commit-tree", site.git("write-tree", at=site.product), "-m", "x", at=site.product)
                self.same(f"{path} of this repository is not a folder")

    def test_a_file_or_folder_that_is_there_twice(self):
        site = self.site

        def tree(*rows):
            data = b"".join(f"{mode} {name}\0".encode() + bytes.fromhex(oid) for mode, name, oid in rows)
            return subprocess.run(["git", "-C", str(site.product), "hash-object", "-t", "tree", "-w", "--stdin", "--literally"], input=data, env=GIT_ENV, check=True,
                                  capture_output=True).stdout.decode().strip()
        asks = ("100644", "agent.json", site.git("rev-parse", f"HEAD:{PLACE}/agent.json", at=site.product))
        top = tree(("40000", ".agents", tree(("40000", "helper", tree(asks, asks)))))
        site.main = site.started_on = site.git("commit-tree", top, "-m", "x", at=site.product)
        self.same("twice")


class APrivateProduct(Kept):
    def test_an_answer_that_is_not_whole_stops_it(self):
        """Then nobody knows whether the plugin is there, so one of the marketplace is not set up either."""
        site = self.site
        real = site.gh_answer
        for change, says in ((lambda tree: tree | {"truncated": True}, "more than can be read"), (lambda tree: {"tree": tree["tree"]}, "more than can be read"),
                             (lambda tree: tree | {"tree": None}, "no usable answer"), (lambda tree: tree | {"tree": [{"path": 1}]}, "no usable answer"),
                             (lambda tree: tree | {"tree": [row | {"sha": "main"} for row in tree["tree"]]}, "no usable answer")):
            for which in ("", "recursive=1"):
                with self.subTest(says=says, which=which):
                    def answer(path, query="", change=change, which=which):
                        status, said = real(path, query)
                        return status, {"json": change(said["json"])} if "/git/trees/" in path and query == which else said
                    site.gh_answer = answer
                    self.stopped(site.setup(), f"the files of example/product: {says}.")
        site.gh_answer = real
        site.fails = {"GET /gh/repos/example/product/git/trees/.*": 404}
        self.stopped(site.setup(), "the files of example/product: refused with status 404.")
        site.fails = {"GET /gh/repos/example/product/git/blobs/.*": 404}
        self.stopped(site.setup(), f"{PLACE}/skills/backlog of example/product: refused with status 404.")
        self.change(links={f"{PLACE}/a\x1b[2J": "../../skills/backlog"})
        self.stopped(site.setup(), f"{PLACE}/a_[2J of example/product: refused with status 404.")

    def test_nothing_of_it_is_on_the_disk_at_any_time(self):
        """Looked at with each call that the command makes, so also if it is killed there."""
        site, looks = self.site, []
        real = site.answer

        def look(*asked):
            looks.append([str(p) for p in (*site.temporary.rglob("*"), *site.home.rglob("*")) if p.is_file() and (PRIVATE.encode() in p.read_bytes() or b'"identities"' in p.read_bytes())])
            return real(*asked)
        site.answer = look
        ran = site.setup()
        self.right(ran)
        self.assertGreater(len(looks), 20)
        self.assertEqual([found for found in looks if found], [])
        self.assertEqual(list(site.temporary.iterdir()), [])
        for place in (ran.text.encode(), site.seen_by("arguments"), site.seen_by("environment")):
            self.assertNotIn(PRIVATE.encode(), place)
        # Only what it needs is read: folders, and of the files only the definition and where a link leads.
        files = {m[1] for _, path, _ in site.requests if (m := re.search("example/product/git/blobs/(.+)", path))}
        needed = {site.git("rev-parse", f"{site.main}:{PLACE}/{name}", at=site.product) for name in ("agent.json", "skills/backlog")}
        self.assertLessEqual(needed, files)
        self.assertNotIn(site.git("rev-parse", f"{site.main}:{PLACE}/agents/helper.md", at=site.product), files)

    def test_stopped_while_it_is_read(self):
        site = self.site
        real = site.gh_answer
        for form in ("git/trees/", "git/blobs/"):
            for sent in (signal.SIGINT, signal.SIGHUP):
                with self.subTest(form=form, sent=sent):
                    def answer(path, query="", form=form, sent=sent):
                        if form in path:
                            site.run.send_signal(sent)
                        return real(path, query)
                    site.gh_answer = answer
                    ran = site.setup()
                    self.assertEqual(ran.code, 2, ran.text)
                    self.assertIn("Stopped: by Ctrl-C or another signal.", ran.text)
                    self.assertEqual((list(site.temporary.iterdir()), self.files(), ran.opened, self.actions.starts), ([], [], [], []))

    def test_the_login_is_gh_s_own_and_goes_nowhere(self):
        login = "marked-login-of-the-person"
        site = self.site
        ran = site.setup(environment={"GH_TOKEN": login})
        self.right(ran)
        for name, place in {"arguments": site.seen_by("arguments"), "output": ran.text.encode(),
                            "git": site.seen_by("environment", "git"),
                            "files": b"".join(p.read_bytes() for p in site.home.rglob("*") if p.is_file())}.items():
            self.assertNotIn(login.encode(), place, name)


if __name__ == "__main__":
    unittest.main()
