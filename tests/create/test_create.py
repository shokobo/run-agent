"""What `scripts/agent create` promises: every kind of agent, from a file and from a person's answers.

Run all tests: python3 -m unittest discover -s tests
"""
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from desk import ACTION, ANSWERS, CONFIG, LIST, ROOT, TEXTS, Desk  # noqa: E402

import answers as known  # noqa: E402
import create  # noqa: E402
import definition  # noqa: E402
import pieces  # noqa: E402
import plugins  # noqa: E402
import settings  # noqa: E402

try:
    import yaml
except ImportError:
    yaml = None

README = (ROOT / "README.md").read_text()
CLAUDE = shutil.which("claude")
AGENT_FILE, START_FILE = ".github/workflows/agent-helper.yml", ".github/workflows/start-helper.yml"
ZULIP = {"channels": {"owner": "Issue desk"}, "reads": False}
SEND = "mcp__plugin_helper_zulip__send_message"


def given(**more):
    return {**ANSWERS, **TEXTS, **more}


class Case(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.desk = Desk()
        self.addCleanup(self.desk.close)

    def written(self, ran, code=0):
        said = ran.stdout.decode() + ran.stderr.decode()
        self.assertEqual(ran.returncode, code, said)
        return said

    def refused(self, answers, *says, args=(), name="helper", code=1, **how):
        """Nothing is written, and it says why."""
        before = self.desk.files()
        said = self.written(self.desk.run(answers, *args, name=name, **how), code)
        for text in says:
            self.assertIn(text, said)
        self.assertEqual(self.desk.files(), before)
        self.assertNotIn("Traceback", said)
        return said

    def new(self, before):
        """path -> text of what is new or changed since `before`."""
        now = self.desk.files()
        self.assertLessEqual(set(before), set(now))
        return {path: data.decode() for path, data in now.items() if before.get(path) != data}


@unittest.skipUnless(yaml, "needs PyYAML")
class EveryKind(unittest.TestCase):
    """Each way of starting, in the marketplace and in the product, with and without each identity. Read back by
    the code of a run from real commits, and with Claude Code's own check where it is installed."""
    STARTS = {"schedule": "40 12 * * 1-5", "asked": True, "events": {"issues": ["opened"]}}
    GITHUB, TOOLS = {"issues": "write"}, ["Read", "Grep", "Glob", "Skill"]

    def one(self, kinds, place, github, google, zulip):
        desk = Desk(real_claude=bool(CLAUDE))
        try:
            before = desk.files()
            answers = given(starts={k: self.STARTS[k] for k in kinds}, definition=place, github=self.GITHUB if github else {}, google=google, zulip=ZULIP if zulip else {})
            ran = desk.run(answers)
            self.assertEqual(ran.returncode, 0, ran.stderr)
            after = desk.files()
            self.assertEqual({p: after[p] for p in before if p not in ("market/.claude-plugin/marketplace.json", "product/.agents/config.yml")},
                             {p: d for p, d in before.items() if p not in ("market/.claude-plugin/marketplace.json", "product/.agents/config.yml")})
            new = {p: after[p].decode() for p in after if p not in before}

            # Exactly the files that the answers ask for.
            public, own = place == "public", "market/plugins/helper" if place == "public" else "product/.agents/helper"
            wanted = {f"{own}/.claude-plugin/plugin.json", f"{own}/agent.json", f"{own}/agents/helper.md", "product/.agents/helper.md", f"product/{AGENT_FILE}"}
            wanted |= ({f"{own}/.mcp.json"} if zulip else set()) | ({f"{own}/tests/test_helper.py"} if public else set()) | ({f"product/{START_FILE}"} if "events" in kinds else set())
            self.assertEqual(set(new), wanted)
            self.assertEqual(after["market/.claude-plugin/marketplace.json"] != before["market/.claude-plugin/marketplace.json"], public)
            self.assertEqual(after["product/.agents/config.yml"] != before["product/.agents/config.yml"], zulip)

            # Exactly the rights, keys and tools.
            identities = {**({"github_app": self.GITHUB} if github else {}), **({"gcp_service_account": {}} if google else {}), **({"zulip_bot": {}} if zulip else {})}
            self.assertEqual(json.loads(new[f"{own}/agent.json"]), {"id": "helper", "identities": identities, "secrets": ["claude"], "result": "github_workflow_artifact"})
            head = yaml.safe_load(new[f"{own}/agents/helper.md"].split("---\n")[1])
            self.assertEqual(head["tools"].split(", "), (["Bash"] if github or google else []) + self.TOOLS + (["ToolSearch", SEND] if zulip else []))
            self.assertEqual((head["name"], head["description"], head["model"]), ("helper", answers["purpose"], "sonnet"))
            self.assertTrue(new[f"{own}/agents/helper.md"].endswith("---\n\n" + TEXTS["instructions"]))
            self.assertEqual(new["product/.agents/helper.md"], TEXTS["page"])

            # As a run reads it.
            desk.commit(desk.market)
            commit = desk.commit(desk.product)
            with tempfile.TemporaryDirectory() as folder:
                for name in ("market", "product"):
                    Path(folder, name).mkdir()
                market, product = self.marketplace(desk, Path(folder, "market")), plugins.Product(desk.product, commit, Path(folder, "product"))
                wants = definition.read_plugin(plugins.only_one("helper", market, product), "helper", Path(folder, "plugin"), None)
                self.assertEqual((wants.identities, wants.secrets), (identities, ["claude"]))
                self.assertEqual(settings.read_config(after["product/.agents/config.yml"], "helper").values, {"PRODUCT_ZULIP_OWNER_CHANNEL": "Issue desk"} if zulip else {})

            self.workflow(yaml.load(new[f"product/{AGENT_FILE}"], yaml.BaseLoader), kinds)
            if "events" in kinds:
                self.start(yaml.load(new[f"product/{START_FILE}"], yaml.BaseLoader))
            return True
        finally:
            desk.close()

    @staticmethod
    def marketplace(desk, folder):
        """Like plugins.Marketplace, which reads only from GitHub: the same calls, from the folder."""
        found = plugins.Commit.__new__(plugins.Marketplace)
        plugins.Commit.__init__(found, folder)
        desk.git(folder, "fetch", "--quiet", str(desk.market), "main:refs/version")
        found.read_tree(desk.git(folder, "rev-parse", "refs/version"))
        return found

    def workflow(self, read, kinds):
        """All of it, so that a right, a step or a trigger that no answer asked for fails."""
        scheduled = "schedule" in kinds
        task = read["jobs"]["helper"]["steps"][0]["with"].pop("task")
        self.assertEqual(read, {
            "name": "Agent: helper",
            "on": {**({"schedule": [{"cron": "40 12 * * 1-5"}]} if scheduled else {}),
                   "workflow_dispatch": {"inputs": {"task": {"description": "What it is asked. The log shows it, so nothing secret.", "type": "string"}}}},
            "permissions": {"contents": "read", "id-token": "write"},
            "concurrency": {"group": "agent-helper", "cancel-in-progress": "false", **({"queue": "max"} if kinds != ("schedule",) else {})},
            "jobs": {"helper": {**({"if": "github.event_name != 'schedule' || contains(fromJSON(vars.AGENTS_ON || '[]'), 'helper')"} if scheduled else {}),
                                "runs-on": "ubuntu-latest", "timeout-minutes": "30",
                                "steps": [{"uses": f"shokobo/run-agent@{ACTION}", "with": {"agent": "helper"}}]}}})
        self.assertRegex(task, r"^\$\{\{ inputs\.task \|\| '[\w ]+' \}\}$")
        self.assertEqual("nothing" in task, not scheduled)  # the test of one without a regular run must do no harm

    def start(self, read):
        (step,) = read["jobs"]["start"].pop("steps")
        self.assertEqual(read, {
            "name": "Start: helper", "on": {"issues": {"types": ["opened"]}}, "permissions": {"actions": "write"},
            "jobs": {"start": {"if": "contains(fromJSON(vars.AGENTS_ON || '[]'), 'helper') && github.actor != 'example-helper[bot]'",
                               "runs-on": "ubuntu-latest", "timeout-minutes": "5"}}})
        self.assertEqual(step, {"run": "gh workflow run agent-helper.yml --ref main -f task=\"On GitHub, issue $ISSUE\"",
                                "env": {"GH_TOKEN": "${{ github.token }}", "GH_REPO": "${{ github.repository }}", "ISSUE": "${{ github.event.issue.number }}"}})

    def test_every_kind(self):
        ways = [kinds for n in (1, 2, 3) for kinds in itertools.combinations(self.STARTS, n)]
        every = list(itertools.product(ways, ("public", "product"), (False, True), (False, True), (False, True)))
        self.assertEqual(len(every), 7 * 2 * 8)
        with ThreadPoolExecutor(8) as pool:
            for kind, done in [(kind, pool.submit(self.one, *kind)) for kind in every]:
                with self.subTest(kind=kind):
                    self.assertTrue(done.result())


class TheFiles(Case):
    def test_an_agent_that_changes_the_repository_gets_what_it_needs_for_a_clone(self):
        self.written(self.desk.run(given(github={"contents": "write", "pull_requests": "write"}, zulip={"channels": {"owner": "a", "agents": "b"}, "reads": True}, keys=["search-api"])))
        text = (self.desk.product / ".agents/helper/agents/helper.md").read_text()
        zulip = "mcp__plugin_helper_zulip__"
        self.assertIn(f"\ntools: Bash, Read, Grep, Glob, Write, Edit, Skill, ToolSearch, {SEND}, {zulip}get_stream_topics, {zulip}get_messages, {zulip}verify_message\n", text)
        self.assertEqual(json.loads((self.desk.product / ".agents/helper/agent.json").read_text())["secrets"], ["claude", "search-api"])

    def test_the_bot_is_kept_to_its_channels_however_many_there_are(self):
        for n, channels in enumerate(({"owner": "a"}, {"owner": "a", "agents": "b", "release_news": "c"})):
            self.written(self.desk.run(given(zulip={"channels": channels, "reads": False}), name=f"helper{n}"))
            env = json.loads((self.desk.product / f".agents/helper{n}/.mcp.json").read_text())["mcpServers"]["zulip"]["env"]
            # Empty text would be every channel to zulipmcp, so there is always a comma.
            self.assertEqual(env["BOT_ALLOWED_WRITE_STREAMS"], "".join(f"${{PRODUCT_ZULIP_{role.upper()}_CHANNEL:-}}," for role in channels))
            self.assertEqual(env["BOT_ALLOWED_PRIVATE_STREAMS"], env["BOT_ALLOWED_WRITE_STREAMS"])

    @unittest.skipUnless(CLAUDE and shutil.which("zulipmcp"), "needs claude and zulipmcp")
    def test_the_plugins_own_test_passes_with_claude_code(self):
        loading = os.environ.get("MARKETPLACE")  # a checkout of shokobo/agents, for its plugins/common
        if not loading:
            self.skipTest("needs MARKETPLACE, a checkout of shokobo/agents")
        shutil.copytree(Path(loading, "plugins/common"), self.desk.market / "plugins/common", dirs_exist_ok=True)
        kinds = {"plain": {}, "one-channel": {"zulip": ZULIP}, "all-of-it": {"github": {"contents": "write"}, "google": True, "zulip": {"channels": {"owner": "a", "agents": "b"}, "reads": True}}}
        for name, more in kinds.items():
            with self.subTest(name):
                self.written(self.desk.run(given(definition="public", **more), name=name))
                ran = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", f"plugins/{name}/tests"], cwd=self.desk.market, capture_output=True, text=True,
                                     env={"PATH": os.environ["PATH"], "HOME": str(self.desk.home)}, timeout=120)
                self.assertEqual(ran.returncode, 0, ran.stderr)
                self.assertIn(f"Ran {1 + bool(more)} test", ran.stderr)

    def test_the_action_takes_every_input_that_the_workflow_gives(self):
        self.written(self.desk.run(given()))
        inputs = set(re.findall(r"(?m)^          ([a-z-]+): ", (self.desk.product / AGENT_FILE).read_text()))
        action = (ROOT / "action.yml").read_text().split("\noutputs:")[0]
        self.assertEqual(inputs, {"agent", "task"})
        for name in inputs:
            self.assertRegex(action, rf"(?m)^  {name}:")
        self.assertEqual(str(pieces.MINUTES), re.search(r'time-limit:\n(?:    .*\n)*?    default: "?(\d+)', action)[1])

    @unittest.skipUnless(yaml, "needs PyYAML")
    def test_an_event_starts_the_other_workflow_on_main_with_githubs_own_words_alone(self):
        every = {name: list(event.kinds[:1]) if event.kinds else ["Build: all"] for name, event in known.EVENTS.items()}
        self.written(self.desk.run(given(starts={"events": every})))
        text = (self.desk.product / START_FILE).read_text()
        self.assertEqual({e.strip() for m in re.findall(r"\$\{\{(.*?)\}\}", text) for e in m.split("||")},
                         {"github.token", "github.repository", *(n for event in known.EVENTS.values() for n in event.numbers.values())})
        for number in (n for event in known.EVENTS.values() for n in event.numbers.values()):
            self.assertRegex(number, r"^github\.event\.\w+\.(id|number)$")
        read = yaml.load(text, yaml.BaseLoader)
        self.assertEqual(read["on"]["workflow_run"], {"workflows": ["Build: all"], "types": ["completed"]})
        # The step itself, with what others could have written in the task, if anything of theirs came into it.
        self.desk.program("gh", '#!/bin/sh\nprintf "%s\\n" "$@" > "$OUT"\n')
        out = self.desk.folder / "out"
        subprocess.run(["bash", "-e", "-c", read["jobs"]["start"]["steps"][0]["run"]], check=True,
                       env={**self.desk.env, "OUT": str(out), "ISSUE": "12", "COMMENT": "5 $(touch /x) \"; x"})
        self.assertEqual(out.read_text().splitlines(), ["workflow", "run", "agent-helper.yml", "--ref", "main", "-f", "task=On GitHub, issue 12, comment 5 $(touch /x) \"; x, pull request , discussion , run "])

    def test_it_runs_where_the_products_other_agents_run(self):
        other = "jobs:\n  a:\n    runs-on: {} # theirs\n"
        self.desk.put(self.desk.product, {".github/workflows/agent-a.yml": other.format("${{ vars.AGENTS_RUNNER }}"), ".github/workflows/build.yml": other.format("windows-latest")})
        self.written(self.desk.run(given()))
        self.assertIn("\n    runs-on: ${{ vars.AGENTS_RUNNER }}\n", (self.desk.product / AGENT_FILE).read_text())
        self.desk.put(self.desk.product, {".github/workflows/agent-b.yml": other.format("ubuntu-latest")})
        self.refused(given(), "where this product's agents run is not clear", "agent-b.yml: ubuntu-latest", "runs_on", name="second")
        self.written(self.desk.run(given(runs_on="[self-hosted, ours]"), name="second"))
        self.assertIn("\n    runs-on: [self-hosted, ours]\n", (self.desk.product / ".github/workflows/agent-second.yml").read_text())

    def test_the_commit_of_the_action_is_the_newest_unless_one_is_given(self):
        self.refused(given(), "the newest commit of https://github.com/shokobo/run-agent could not be read", action=None)
        (self.desk.folder / "newest").write_text("f" * 40)
        self.written(self.desk.run(given(), action=None))
        self.assertIn(f"shokobo/run-agent@{'f' * 40}\n", (self.desk.product / AGENT_FILE).read_text())
        self.refused(given(), "--action must be the full name of a commit", action="main")

    def test_its_files_can_be_read_by_others_and_the_checkouts_git_is_untouched(self):
        self.written(self.desk.run(given(definition="public", zulip=ZULIP)))
        self.assertEqual({p.stat().st_mode & 0o777 for p in self.desk.market.glob("plugins/helper/**/*") if p.is_file()}, {0o644})
        for folder in (self.desk.market, self.desk.product):
            self.assertEqual(self.desk.git(folder, "diff", "--cached", "--name-only"), "")
            self.assertEqual(self.desk.git(folder, "rev-list", "--count", "HEAD"), "1")


class TheLists(Case):
    def both(self, config=CONFIG, listed=LIST):
        self.desk.put(self.desk.product, {".agents/config.yml": config})
        self.desk.put(self.desk.market, {".claude-plugin/marketplace.json": listed})
        self.written(self.desk.run(given(definition="public", zulip=ZULIP)))
        return (self.desk.product / ".agents/config.yml").read_text(), (self.desk.market / ".claude-plugin/marketplace.json").read_text()

    def test_an_entry_is_added_and_every_other_letter_stays(self):
        entry = '    values:\n      PRODUCT_ZULIP_OWNER_CHANNEL: "Issue desk"\n'
        other = "  other:\n    values:\n      PRODUCT_CHANNEL: news # theirs\n"
        cases = {
            "no settings yet": (CONFIG, f"{CONFIG}settings:\n  helper:\n{entry}"),
            "no line end": (CONFIG.rstrip("\n"), f"{CONFIG}settings:\n  helper:\n{entry}"),
            "others": (f"{CONFIG}settings:\n{other}", f"{CONFIG}settings:\n{other}  helper:\n{entry}"),
            "a field after it": (CONFIG.replace("product:", f"settings:\n{other}\n# Its name.\nproduct:"), CONFIG.replace("product:", f"settings:\n{other}  helper:\n{entry}\n# Its name.\nproduct:")),
            "set in by four": (f"{CONFIG}settings:\n    other:\n        values: {{}}\n", f"{CONFIG}settings:\n    other:\n        values: {{}}\n    helper:\n      values:\n        PRODUCT_ZULIP_OWNER_CHANNEL: \"Issue desk\"\n"),
        }
        for name, (before, after) in cases.items():
            with self.subTest(name):
                self.assertEqual(create.add_settings(before, "helper", {"PRODUCT_ZULIP_OWNER_CHANNEL": "Issue desk"}), after)
        config, listed = self.both(f"{CONFIG}settings:\n{other}")
        self.assertEqual(config, f"{CONFIG}settings:\n{other}  helper:\n{entry}")
        self.assertTrue(listed.startswith(LIST.split("\n  ]")[0]))
        self.assertEqual(json.loads(listed)["plugins"][1:], [{"name": "helper", "source": "./plugins/helper", "description": ANSWERS["purpose"]}])

    def test_a_file_in_a_form_it_cannot_add_to_is_left_alone(self):
        self.desk.put(self.desk.product, {".agents/config.yml": f"{CONFIG}settings: {{ other: {{ values: {{ PRODUCT_A: b }} }} }}\n"})
        self.refused(given(zulip=ZULIP), "is not written in a way that this command can add to")
        self.written(self.desk.run(given()))  # one without values adds nothing there

    def test_a_list_on_one_line_is_written_anew_with_the_same_content(self):
        listed = self.both(listed=json.dumps({**json.loads(LIST), "note": ["}]"]}))[1]
        self.assertEqual({k: v for k, v in json.loads(listed).items() if k != "plugins"}, {"name": "shokobo", "owner": {"name": "shokobo"}, "note": ["}]"]})
        self.assertEqual([p["name"] for p in json.loads(listed)["plugins"]], ["common", "helper"])


class TheAnswers(Case):
    def test_every_answer_that_is_missing_is_named_at_once(self):
        said = self.refused({}, "8 answers are missing or wrong:")
        for name in ANSWERS:
            self.assertIn(f"\n  {name} is missing: ", said)
        for name in ANSWERS:
            self.refused({k: v for k, v in given().items() if k != name}, "1 answer is missing or wrong:", f"  {name} is missing: ")

    def test_an_answer_that_cannot_be_is_named_with_the_reason(self):
        event = lambda **events: {"events": events}  # noqa: E731
        cases = [
            ("purpose", "", "must be text"), ("purpose", "a\nb", "one line"), ("purpose", "a" * 501, "longer than 500"), ("purpose", 3, "must be text"),
            ("starts", {}, "at least one"), ("starts", {"cron": "1"}, '"cron" is none of'), ("starts", {"asked": False}, "asked must be true"),
            ("starts", {"schedule": "24:00"}, "neither a time"), ("starts", {"schedule": "60 1 * * *"}, "the minute"), ("starts", {"schedule": "0 1 * * 7"}, "the day of the week"),
            ("starts", {"schedule": "0 1 * XYZ *"}, "the month"), ("starts", {"schedule": "*/4 * * * *"}, "every 5 minutes"), ("starts", {"schedule": "59,2 * * * *"}, "every 5 minutes"),
            ("starts", {"schedule": "0 5-1 * * *"}, "ends before it begins"), ("starts", {"schedule": "@daily"}, "neither a time"), ("starts", {"schedule": "*/0 1 * * *"}, "not in the form"),
            ("starts", event(), "events must be"), ("starts", event(pull_request=["opened"]), "own copy of the workflow would run"), ("starts", event(fork=["x"]), "Possible: issue_comment"),
            ("starts", event(issues=["open"]), 'issues has no type "open"'), ("starts", event(issues=[]), "must be a list of different types"), ("starts", event(push=["main"]), "own copy of the workflow would run"),
            ("starts", event(workflow_run=["Agent: helper"]), "start itself for ever"), ("starts", event(workflow_run=["Build*"]), "not a pattern"),
            ("definition", "private", "public or product"), ("github", ["issues"], "must be such as"), ("github", {"issue": "write"}, 'no right "issue"'), ("github", {"issues": "admin"}, "issues must be read or write"),
            ("github", {"workflows": "read"}, "workflows must be write"), ("google", "no", "true or false"), ("zulip", {"channels": {"owner": "a"}}, "must be such as"),
            ("zulip", {"channels": {}, "reads": True}, "at least one"), ("zulip", {"channels": {"Owner": "a"}, "reads": True}, "not a word for"), ("zulip", {"channels": {"owner": "a,b"}, "reads": True}, "without a comma"),
            ("zulip", {"channels": {"owner": "__all__"}, "reads": True}, "the name of one channel"), ("zulip", {"channels": {"owner": " "}, "reads": True}, "the channel for owner"),
            ("keys", "a", "a list of names"), ("keys", ["a", "a"], "listed twice"), ("keys", ["claude"], "every agent has it"), ("keys", ["A_KEY"], "not a name that a key can have"),
            ("keys", ["zulip"], "bot on Zulip"), ("keys", ["github-app"], "rights on GitHub"), ("model", "gpt", "must be opus"), ("model", "", "must be opus"),
            ("instructions", " ", "must be text"), ("instructions", "---\nname: x\n---\n", "must not begin with ---"), ("page", "a\u200bb", "U+200B"), ("runs_on", "a\nb", "what runs-on can hold"),
            ("colour", "red", "no such answer"),
        ]
        for name, value, says in cases:
            with self.subTest(name=name, value=value):
                with self.assertRaises(known.Unusable) as e:
                    known.check_all(given(**{name: value}), known.About("helper", None))
                (problem,) = e.exception.problems
                self.assertIn(name, problem)
                self.assertIn(says, problem)
        self.refused(given(model="gpt", google="no"), "2 answers are missing or wrong:", "  model: ", "  google: ")
        self.refused(b'{"model": "opus", "model": "opus"}', "given twice")
        self.refused(b"[]", "not a JSON object")
        self.refused(b"\xff", "not JSON")

    def test_a_time_of_day_and_every_form_of_a_schedule(self):
        for value, cron in {"6:05": "5 6 * * *", "40  12 * * MON-FRI": "40 12 * * MON-FRI", "*/5 * * * *": "*/5 * * * *", "20/20 1,13 1 */3 *": "20/20 1,13 1 */3 *"}.items():
            self.assertEqual(known.schedule(value), cron)

    def test_the_key_that_reads_the_marketplace_is_given_to_no_agent(self):
        self.desk.put(self.desk.product, {".agents/config.yml": CONFIG + "agents_key: market\n"})
        self.refused(given(keys=["market"]), "market reads the marketplace, and no agent gets it")

    def test_a_right_that_reaches_far_is_explained_in_one_line(self):
        said = self.written(self.desk.run(given(github={"actions": "write", "contents": "read", "issues": "write"})))
        self.assertIn("\n  actions: write lets it start every workflow of the repository, a deploy too,", said)
        self.assertNotIn("contents: ", said)
        self.assertNotIn("issues: ", said)

    def test_each_right_has_its_line_or_a_name_that_says_it_all(self):
        """A right that is in neither list, or is new, would be given without a word."""
        every = {(name, level) for name in known.RIGHTS for level in known.levels(name)}
        far = [(name, level) for name, lines in known.FAR.items() for level in lines]
        plain = [(name, level) for level, names in known.PLAIN.items() for name in names]
        self.assertEqual(sorted(far + plain), sorted(every))
        for name, level in every:
            with self.subTest(name=name, level=level):
                said = pieces.reach(known.check_all(given(github={name: level}), known.About("helper", None)))
                lines = [known.FAR[name][one] for one in ("read", level) if one in known.FAR.get(name, {})]  # who may write may read
                self.assertEqual(len(said), bool(lines))
                for line in lines:
                    self.assertIn(line, said[0])

    def test_no_other_key_is_not_the_name_of_one(self):
        for said in ("no", "none", "nothing", "null"):
            self.refused(given(keys=[said]), f"{said} would be the name of a key. For no other key")

    def test_a_key_of_another_agent_is_not_shared(self):
        self.desk.put(self.desk.product, {".github/workflows/agent-helper-x.yml": "a: b\n", ".agents/helper-x/agent.json": '{"secrets": ["claude", "search"]}',
                                          ".github/workflows/agent-other.yaml": "a: b\n"})
        self.desk.put(self.desk.market, {"plugins/other/agent.json": '{"secrets": ["claude", "x-search", "y-claude"]}'})
        for key in ("x-claude", "x-zulip", "x-github-app", "x-search"):
            self.refused(given(keys=[key]), f"{key} would be agent-helper-{key} in the store of keys, and that is the key of another agent")
        self.refused(given(keys=["search"]), "the name other-y is taken: agent-other-y-claude in the store of keys", name="other-y")
        self.refused(given(keys=["search"]), "search would be agent-other-x-search in the store", name="other-x")
        self.written(self.desk.run(given(keys=["x-other"])))


class TheName(Case):
    def test_one_that_no_agent_can_have_is_refused_at_once(self):
        for name, why in {"a" * 21: "longer than 20", "my-run": "ends in -run", "common": "every agent loads", "My": "lower-case", "a_b": "lower-case", "1a": "begin with a letter", "a--b": "single hyphens", "../x": "lower-case"}.items():
            with self.subTest(name):
                self.refused(b"not even read", "is not a name that an agent can have", why, name=name)
        self.written(self.desk.run(given(), name="a" * 20))

    @unittest.skipUnless(yaml, "needs PyYAML")
    def test_what_stands_without_quotes_in_yaml_is_read_as_text(self):
        """Each name that passes, and each runner's label, is the text itself to a reader of YAML."""
        text = lambda word: yaml.SafeLoader("").resolve(yaml.ScalarNode, word, (True, False)) == "tag:yaml.org,2002:str"  # noqa: E731
        words = ["null", "true", "false", "yes", "no", "on", "off", "y", "n"]  # the last two only to some readers
        every = ["".join(w) for n in (1, 2, 3, 4) for w in itertools.product("abcdefghijklmnopqrstuvwxyz", repeat=n)]
        self.assertEqual({w for w in every if not text(w)} - set(words), set())
        others = ["12", "1.5", "1_0", "0x1F", "0o17", "1e3", "1:30", "2026-01-31", "NULL", "True", "Off"]
        self.assertEqual([w for w in others if text(w) and w not in ("0o17", "1e3")], [])
        for word in words:
            self.refused(b"not even read", "is not a name that an agent can have", "something other than text", name=word)
        for word in (*others, "~"):
            self.refused(b"not even read", "is not a name that an agent can have", name=word)
        for word in (*words, *others, "[self-hosted, null]", "[1, a]"):
            self.refused(given(runs_on=word), "something other than text" if ":" not in word else "what runs-on can hold")
        for word in ("nulls", "on-call", "yes-man", "noon"):
            create.refuse_name(word)
        for label in ("2core-ubuntu", "[self-hosted, agents]", "ubuntu-24.04"):
            self.assertEqual(known.runner(label, None), label)

    def test_one_that_is_taken_in_either_place_is_refused_and_says_where(self):
        places = {
            "market": ["plugins/helper/x", "plugins/helper/.claude-plugin/plugin.json"],
            "product": [".agents/helper/skills/x", ".agents/helper.md", AGENT_FILE, START_FILE, AGENT_FILE.replace("yml", "yaml"), START_FILE.replace("yml", "yaml"),
                        ".github/workflows/Agent-Helper.YML"],
        }
        for top, paths in places.items():
            for path in paths:
                for place in ("public", "product"):
                    with self.subTest(path=path, place=place):
                        at = self.desk.folder / top / path
                        self.desk.put(at.parent, {at.name: "x"})
                        self.refused(given(definition=place), "the name helper is taken", str(at))
                        at.unlink()
                        if "helper/" in path:
                            shutil.rmtree(self.desk.folder / top / path.split("helper/")[0] / "helper")
        (self.desk.market / "plugins/helper").mkdir()
        self.refused(given(), "the name helper is taken", "plugins/helper")
        (self.desk.market / "plugins/helper").rmdir()
        self.desk.put(self.desk.product, {".agents/config.yml": CONFIG + "settings:\n  helper:\n    values: { PRODUCT_A: b }\n"})
        self.refused(given(), "the name helper is taken", "an entry in")
        self.desk.put(self.desk.product, {".agents/config.yml": CONFIG})
        self.desk.put(self.desk.market, {".claude-plugin/marketplace.json": LIST.replace("}\n  ]", '}, { "name": "helper", "source": "./x" }\n  ]')})
        self.refused(given(), "the name helper is taken", "a line in")

    def test_in_a_terminal_it_is_refused_before_the_first_question(self):
        self.desk.put(self.desk.product, {".agents/helper.md": "x"})
        code, seen = self.desk.talk()
        self.assertEqual(code, 1, seen)
        self.assertIn("the name helper is taken:", seen)
        self.assertNotIn("What is it for?", seen)


class Again(Case):
    FULL = {"definition": "public", "github": {"issues": "write"}, "zulip": ZULIP, "starts": {"asked": True, "events": {"issues": ["opened"]}}}

    def test_the_same_answers_add_nothing_twice(self):
        self.written(self.desk.run(given(**self.FULL)))
        before = self.desk.files()
        (self.desk.folder / "newest").write_text("f" * 40)  # the action moved on meanwhile
        said = self.written(self.desk.run(given(**self.FULL), action=None))
        self.assertIn("All of it was there already", said)
        self.assertIn(f"The action stays at the commit that {AGENT_FILE} names already: {ACTION}", said)
        self.assertEqual(self.desk.files(), before)
        self.refused(given(**{**self.FULL, "github": {"issues": "read"}}), "the name helper is taken, and what is there is not what these answers give")
        self.refused(given(**{**self.FULL, "page": "# Other\n"}), "is taken")
        self.refused(given(**{**self.FULL, "definition": "product"}), "is taken")
        self.refused(given(**{**self.FULL, "starts": {"asked": True}}), "is taken")

    def test_what_a_run_that_was_killed_left_out_is_added(self):
        self.written(self.desk.run(given(**self.FULL)))
        whole = self.desk.files()
        for path in ("market/plugins/helper/agents/helper.md", "product/.agents/helper.md", f"product/{START_FILE}"):
            (self.desk.folder / path).unlink()
        self.desk.put(self.desk.market, {".claude-plugin/marketplace.json": LIST})
        self.desk.put(self.desk.product, {".agents/config.yml": CONFIG})
        self.written(self.desk.run(given(**self.FULL)))
        self.assertEqual(self.desk.files(), whole)


class WhatWasApproved(Case):
    """After exit 0 every file holds what was approved or given, and a file that neither names is a taken name."""
    FULL = Again.FULL

    def places(self, place):
        """Every file that the command writes for an agent, with its text: path -> text. And a fresh desk."""
        before = self.desk.files()
        self.written(self.desk.run(given(**{**self.FULL, "definition": place})))
        new = self.new(before)
        self.setUp()
        return new

    def test_a_file_that_is_there_is_never_taken_over(self):
        for place in ("public", "product"):
            answers = given(**{**self.FULL, "definition": place})
            for path, text in self.places(place).items():
                with self.subTest(place=place, path=path):
                    if path not in self.desk.files():  # there before the command
                        self.desk.put(self.desk.folder, {path: text + " "})
                        self.refused(answers, "the name helper is taken", str(self.desk.folder / path))
                    self.setUp()  # and written while it was at work
                    (self.desk.folder / "meanwhile").write_text(json.dumps({path: text + " "}))
                    before = self.desk.files()
                    said = self.written(self.desk.run(answers), 1)
                    self.assertIn("something else wrote here meanwhile:", said)
                    self.assertIn(str(self.desk.folder / path), said)
                    self.assertEqual(self.new(before), {path: text + " "})
                self.setUp()

    def test_a_text_that_is_there_and_not_given_is_a_taken_name(self):
        for place in ("public", "product"):
            new = self.places(place)
            for name in TEXTS:
                path = next(p for p in new if p.endswith("/agents/helper.md" if name == "instructions" else ".agents/helper.md"))
                for text in (new[path], new[path] + "More.\n", "", "\x1b[2J"):
                    with self.subTest(place=place, name=name, text=text):
                        self.desk.put(self.desk.folder, {path: text})
                        answers = {k: v for k, v in given(**{**self.FULL, "definition": place}).items() if k != name}
                        for args in ((), ("--draft",)):
                            self.refused(answers, "the name helper is taken", str(self.desk.folder / path), f"give its texts too: {name}.", args=args)
                        (self.desk.folder / "answers.json").write_text(json.dumps(answers))
                        code, seen = self.desk.talk(args=("--action", ACTION, "--answers", "answers.json"))
                        self.assertEqual((code, self.desk.claude), (1, []), seen)  # before a draft is made
                    self.setUp()

    def test_what_the_person_said_yes_to_is_on_disk(self):
        (self.desk.folder / "answers.json").write_text(json.dumps({**ANSWERS, "page": "# Given\n"}))
        self.desk.draft({"instructions": "New rules.\n", "page": "# Given\n\nAnd more.\n"})
        code, seen = self.desk.talk(("shall change:", "yes"), args=("--action", ACTION, "--answers", "answers.json"))
        self.assertEqual(code, 0, seen)
        self.assertEqual((self.desk.product / ".agents/helper.md").read_text(), "# Given\n\nAnd more.\n")
        self.assertTrue((self.desk.product / ".agents/helper/agents/helper.md").read_text().endswith("---\n\nNew rules.\n"))


# Runs the command and has the signal, or an output that fails, come at one line of what it does from the write on.
STOPPED_AT = """
import argparse, os, signal, sys
sys.path.insert(0, {lib!r})
import create
what, at, seen = sys.argv.pop(1), int(sys.argv.pop(1)), 0
def line(frame, event, _):
    global seen
    if event == "line":
        seen += 1
        if seen == at:
            if what == "signal":
                os.kill(os.getpid(), signal.SIGINT)
            else:
                os.dup2(os.open("/dev/full", os.O_WRONLY), 1)
    return line
def calls(frame, event, _):
    return line if frame.f_code.co_filename == create.__file__ and (seen or frame.f_code.co_name == "write") else None
commands = argparse.ArgumentParser()
create.add_to(commands.add_subparsers())
args = commands.parse_args(sys.argv[1:])
sys.settrace(calls)
was = create.finish
def finish(*a):
    sys._getframe().f_trace = line if seen else None
    return was(*a)
create.finish = finish
code = create.main(args)
sys.settrace(None)
print(f"lines: {{seen}}", file=sys.stderr)
sys.exit(code)
"""


class HoweverItEnds(Case):
    def one(self, what, at):
        """(the lines there are, the exit code, what it said, whether all was written, or None for a part of it)"""
        desk = Desk()
        try:
            before = desk.files()
            script = STOPPED_AT.format(lib=str(ROOT / "scripts/lib"))
            (desk.folder / "answers.json").write_text(json.dumps(given(definition="public", zulip=ZULIP)))
            args = desk.command("--action", ACTION, "--answers", "answers.json", *(["--json"] if what == "json" else []))[3:]
            ran = subprocess.run([sys.executable, "-I", "-c", script, what, str(at), *args], env=desk.env, cwd=desk.folder, capture_output=True, timeout=100)
            now, said = desk.files(), ran.stderr.decode()
            count = len([p for p in now if now[p] != before.get(p)])
            lines = re.search(r"lines: (\d+)", said)
            return int(lines[1]) if lines else 0, ran.returncode, said + ran.stdout.decode(), {0: False, 9: True}.get(count)
        finally:
            desk.close()

    def test_it_says_that_nothing_was_written_only_if_that_is_true(self):
        for what in ("signal", "output", "json"):
            lines, code, said, wrote = self.one(what, 0)
            self.assertEqual((code, wrote), (0, True), said)
            self.assertGreater(lines, 50)
            codes = set()
            with ThreadPoolExecutor(8) as pool:
                # An output that fails is seen only where something is said, so not every line is tried.
                tried = range(1, lines + 1, 1 if what == "signal" else 4)
                for at, (_, code, said, wrote) in zip(tried, pool.map(lambda at: self.one(what, at), tried)):
                    with self.subTest(what=what, at=at):
                        self.assertIs(wrote, code in (0, 3), said)
                        self.assertIn(code, (0, 2, 3) if what == "signal" else (0, 3), said)
                        self.assertEqual("Stopped by you. Nothing was written." in said, code == 2, said)
                        self.assertEqual("All files were written, but this ended before" in said, code == 3, said)
                        self.assertNotIn("Traceback", said)
                        if code == 3:  # with what it takes to hear the rest
                            self.assertEqual(json.loads(re.search(r"give it with --answers\.\n(\{.*?\n\})\n", said, re.S)[1]), {**given(definition="public", zulip=ZULIP), "runs_on": "ubuntu-latest"})
                        codes.add(code)
            self.assertLessEqual({2, 3} if what == "signal" else {3}, codes)

    def test_an_output_that_fails_before_the_write(self):
        before = self.desk.files()
        (self.desk.folder / "answers.json").write_text(json.dumps(given()))
        with open("/dev/full", "w") as full:
            ran = subprocess.run(self.desk.command("--action", ACTION, "--answers", "answers.json"), env=self.desk.env, cwd=self.desk.folder, stdout=full, stderr=subprocess.PIPE, timeout=60)
        self.assertEqual((ran.returncode, self.desk.files()), (1, before), ran.stderr)
        self.assertIn(b"Nothing was written: No space left on device.", ran.stderr)
        self.assertNotIn(b"Traceback", ran.stderr)


class NothingElse(Case):
    def test_it_fails_and_writes_nothing_if_claude_codes_check_does(self):
        (self.desk.folder / "invalid").touch()
        said = self.refused(given(), "Claude Code's check of the plugin failed", "  | no good")
        self.assertNotIn("\nOpen: http", said)  # what others say is set apart
        (self.desk.bin / "claude").unlink()
        self.refused(given(), "claude is not installed", env={"PATH": self.without_claude()})

    def without_claude(self):
        for name in ("git", "python3", "sh"):
            if not (self.desk.bin / name).exists():
                (self.desk.bin / name).symlink_to(shutil.which(name))
        return str(self.desk.bin)

    def test_it_fails_and_writes_nothing_if_a_run_would_stop(self):
        shutil.rmtree(self.desk.market / "plugins/common")
        self.refused(given(), "a run would stop: the marketplace has no plugin common")

    def test_what_was_written_is_removed_again_if_the_rest_cannot_be(self):
        folder = self.desk.product / ".github"
        folder.mkdir(0o555)
        try:
            self.refused(given(definition="public", zulip=ZULIP), "what had been was removed again")
            self.assertFalse((self.desk.market / "plugins/helper").exists())
        finally:
            folder.chmod(0o755)

    def test_it_writes_through_no_link(self):
        elsewhere = self.desk.folder / "elsewhere"
        elsewhere.mkdir()
        (self.desk.product / ".github").symlink_to(elsewhere)
        self.refused(given(), "is a link, so nothing is read or written there")
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_folders_that_are_not_the_two_checkouts_are_refused(self):
        (self.desk.product / ".agents/config.yml").unlink()
        self.refused(given(), "has no .agents/config.yml")
        self.desk.put(self.desk.product, {".agents/config.yml": "product: x\n"})
        self.refused(given(), "--product: .agents/config.yml: the field agents is missing")
        self.desk.put(self.desk.market, {".claude-plugin/marketplace.json": '{"plugins": []}'})
        self.refused(given(), "is no checkout of the marketplace")
        shutil.rmtree(self.desk.market)
        self.refused(given(), "--marketplace: there is no folder")

    def test_it_reads_what_is_in_the_folders_and_needs_no_git_there(self):
        for folder in (self.desk.market, self.desk.product):
            shutil.rmtree(folder / ".git")
        self.assertIn("https://github.com/OWNER/NAME/pulls", self.written(self.desk.run(given())))


class TheDraft(Case):
    def test_claude_gets_no_tool_no_folder_and_no_login_but_its_own(self):
        self.desk.draft(TEXTS)
        ran = self.desk.run(ANSWERS, "--draft")
        self.written(ran)
        (call,) = self.desk.claude
        self.assertEqual(call["args"][:13], ["-p", "--safe-mode", "--setting-sources", "", "--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence",
                                             "--tools", "", "--output-format", "stream-json", "--verbose", "--system-prompt"])
        self.assertEqual(set(call["env"]) - {"LC_CTYPE"}, {"PATH", "HOME", "LC_ALL", "DISABLE_AUTOUPDATER", "ANTHROPIC_API_KEY"})
        self.assertEqual(call["cwd"], [])
        asked = json.loads(call["asked"])
        self.assertEqual(asked["answers"], {**ANSWERS, "runs_on": "ubuntu-latest"})
        self.assertEqual(asked["tools"], ["Read", "Grep", "Glob", "Skill"])

    def test_it_is_printed_to_be_read_and_given_back(self):
        before = self.desk.files()
        self.desk.draft("```json\n" + json.dumps(TEXTS) + "\n```")
        ran = self.desk.run(ANSWERS, "--draft")
        self.written(ran)
        self.assertEqual(self.desk.files(), before)
        self.assertEqual({k: v for k, v in json.loads(ran.stdout).items() if k in TEXTS}, TEXTS)
        self.written(self.desk.run(ran.stdout))
        self.assertEqual((self.desk.product / ".agents/helper.md").read_text(), TEXTS["page"])

    def test_without_a_person_a_text_that_is_missing_is_named(self):
        self.refused(ANSWERS, "instructions and page are missing, and nobody is here to read a draft", "--draft")
        self.refused({**ANSWERS, "page": "x"}, "instructions is missing")
        self.assertEqual(self.desk.claude, [])

    def test_a_text_that_is_given_is_not_replaced(self):
        self.desk.draft(TEXTS)
        ran = self.desk.run({**ANSWERS, "page": "# Mine\n"}, "--draft")
        self.assertEqual((json.loads(ran.stdout)["page"], json.loads(ran.stdout)["instructions"]), ("# Mine\n", TEXTS["instructions"]))

    def test_a_draft_that_is_not_as_asked_is_not_used(self):
        for text, more, why in (("no", {}, "not in the form"), ({"page": "x"}, {}, "not in the form"), ({**TEXTS, "page": "---\nx"}, {}, "not in the form"), (TEXTS, {"tools": ["Bash"]}, "did not say that it has no tools")):
            with self.subTest(text=text, more=more):
                self.desk.draft(text, **more)
                self.refused(ANSWERS, why, "there is no draft", args=["--draft"])
        self.refused(ANSWERS, "Claude did not say", "there is no draft", args=["--draft"])


class APerson(Case):
    """In a terminal, as a person uses it."""
    TYPED = ("Sorts new issues.", "schedule event", "6:15", "issues opened", "", "no", "issues write, contents read", "no", "yes", "owner Issue desk", "", "no", "", "sonnet")

    def test_a_whole_session(self):
        self.desk.draft(TEXTS)
        self.desk.draft({**TEXTS, "page": "# The desk\n\nIssues are in Dutch.\n"})
        before = self.desk.files()
        code, seen = self.desk.talk(*self.TYPED, "The issues are in Dutch", "yes")
        self.assertEqual(code, 0, seen)
        new = self.new(before)
        self.assertEqual(set(new), {"product/.agents/config.yml", "product/.agents/helper.md", "product/.agents/helper/.claude-plugin/plugin.json", "product/.agents/helper/.mcp.json",
                                    "product/.agents/helper/agent.json", "product/.agents/helper/agents/helper.md", f"product/{AGENT_FILE}", f"product/{START_FILE}"})
        self.assertIn("Dutch", new["product/.agents/helper.md"])
        self.assertIn('cron: "15 6 * * *"', new[f"product/{AGENT_FILE}"])
        self.assertEqual(json.loads(new["product/.agents/helper/agent.json"])["identities"], {"github_app": {"issues": "write", "contents": "read"}, "zulip_bot": {}})
        second = json.loads([c for c in self.desk.claude if "-p" in c["args"]][1]["asked"])
        self.assertEqual((second["correction"], second["page"]), ("The issues are in Dutch", TEXTS["page"]))
        self.assertLess(seen.index("  | Issues are in English."), seen.index("Write the files with these texts?"))  # seen before the yes
        self.assertIn("these lines changed, - before and + now.\n  | - Issues are in English.\n  | + Issues are in Dutch.\n", seen)
        self.assertIn("What is left, in this order:\n  1. ", seen)

    def test_where_it_runs_is_asked_only_if_the_products_agents_differ(self):
        self.desk.put(self.desk.product, {f".github/workflows/agent-{n}.yml": f"jobs:\n  a:\n    runs-on: {n}\n" for n in ("one", "two")})
        self.desk.draft(TEXTS)
        code, seen = self.desk.talk("not a label!", "two", *self.TYPED, ("shall change:", "show"), ("shall change:", "yes"))
        self.assertEqual(code, 0, seen)
        self.assertIn("    runs-on: two\n", (self.desk.product / AGENT_FILE).read_text())
        self.assertEqual(seen.count("  | Issues are in English."), 2)

    def test_answers_from_a_file_and_a_draft_that_the_person_reads(self):
        (self.desk.folder / "answers.json").write_text(json.dumps(ANSWERS))
        self.desk.draft(TEXTS)
        code, seen = self.desk.talk(("shall change:", "yes"), args=("--action", ACTION, "--answers", "answers.json"))
        self.assertEqual(code, 0, seen)
        self.assertNotIn("What is it for?", seen)
        self.assertEqual((self.desk.product / ".agents/helper.md").read_text(), TEXTS["page"])

    def test_an_answer_that_cannot_be_is_asked_again(self):
        code, seen = self.desk.talk("Sorts.", "sometimes", "asked", "maybe", "no", "issue write", "contents write", "no", "no", "Not_A_Key", "", "gpt", "opus", ("or say what Claude shall change:", "no"))
        self.assertEqual(code, 2, seen)
        for says in ("sometimes is none of the three", "Type yes or no.", 'GitHub has no right "issue"', '"Not_A_Key" is not a name', "model"):
            self.assertIn(says, seen)
        self.assertIn("Know this: contents: write lets it push to every branch", seen)

    def test_nothing_is_written_without_a_yes(self):
        before = self.desk.files()
        for last, code in ((("shall change:", "no"), 2), (("shall change:", "\x03"), 2)):
            self.desk.draft(TEXTS)
            ended, seen = self.desk.talk(*self.TYPED, last)
            self.assertEqual(ended, code, seen)
            self.assertIn("Stopped by you. Nothing was written.", seen)
            self.assertEqual(self.desk.files(), before)
        ended, seen = self.desk.talk("Sorts.", "\x03")
        self.assertEqual((ended, self.desk.files()), (2, before), seen)
        self.desk.draft("wait")
        ended, seen = self.desk.talk(*self.TYPED, ("some minutes", "\x03"))
        self.assertEqual((ended, self.desk.files()), (2, before), seen)
        self.assertNotIn("Traceback", seen)

    def test_without_a_draft_the_person_writes_the_texts(self):
        self.desk.program("my-editor", '#!/bin/sh\nfor f in "$@"; do sed -i "s/TO DO:/Done:/" "$f"; done\n')
        code, seen = self.desk.talk(*self.TYPED, ("shall change:", "edit"), ("shall change:", "yes"), env={"EDITOR": "my-editor"})
        self.assertEqual(code, 0, seen)
        self.assertIn("Claude did not say that it has no tools", seen)
        for path in ("helper/agents/helper.md", "helper.md"):
            text = (self.desk.product / ".agents" / path).read_text()
            self.assertIn("Done:", text)
            self.assertNotIn("TO DO:", text)

    def test_the_answers_are_not_lost_if_the_check_fails(self):
        self.desk.draft(TEXTS)
        (self.desk.folder / "invalid").touch()
        code, seen = self.desk.talk(*self.TYPED, ("shall change:", "yes"))
        self.assertEqual(code, 1, seen)
        answers = json.loads(re.search(r"give it with --answers\.\n(\{.*?\n\})\n", seen, re.S)[1])
        (self.desk.folder / "invalid").unlink()
        self.written(self.desk.run(answers))

    def test_an_approved_draft_is_not_lost_if_something_else_wrote_there(self):
        (self.desk.folder / "answers.json").write_text(json.dumps(ANSWERS))
        (self.desk.folder / "meanwhile").write_text(json.dumps({"product/.agents/helper.md": "x"}))
        self.desk.draft(TEXTS)
        code, seen = self.desk.talk(("shall change:", "yes"), args=("--action", ACTION, "--answers", "answers.json"))
        self.assertEqual(code, 1, seen)
        self.assertIn("something else wrote here meanwhile:", seen)
        self.assertEqual(json.loads(re.search(r"give it with --answers\.\n(\{.*?\n\})\n", seen, re.S)[1]), {**given(), "runs_on": "ubuntu-latest"})

    def test_it_needs_a_terminal_or_a_file(self):
        ran = subprocess.run(self.desk.command(), env=self.desk.env, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        self.assertEqual(ran.returncode, 1)
        self.assertIn(b"this needs a terminal and a person", ran.stderr)


class WhatIsLeft(Case):
    def steps(self, **more):
        ran = self.desk.run(given(**more), "--json")
        self.written(ran)
        return json.loads(ran.stdout)

    def test_a_program_reads_the_answers_and_what_was_written(self):
        said = self.steps(definition="public", zulip=ZULIP, google=True, github={"issues": "write"}, keys=["search-api"], starts={"schedule": "12:40"})
        self.assertEqual(said["answers"], {**given(definition="public", zulip=ZULIP, google=True, github={"issues": "write"}, keys=["search-api"], starts={"schedule": "40 12 * * *"}), "runs_on": "ubuntu-latest"})
        self.assertEqual(said["files"], {"marketplace": ["plugins/helper/.claude-plugin/plugin.json", "plugins/helper/agent.json", "plugins/helper/agents/helper.md", "plugins/helper/.mcp.json",
                                                         "plugins/helper/tests/test_helper.py", ".claude-plugin/marketplace.json"],
                                         "product": [".agents/helper.md", AGENT_FILE, ".agents/config.yml"]})
        self.assertEqual((said["accounts"], said["workflow"]), (["agent-helper", "agent-helper-run"], "Agent: helper"))
        self.assertEqual(sorted(said["keys"]), ["agent-helper-claude", "agent-helper-github-app", "agent-helper-search-api", "agent-helper-zulip"])

    def test_the_steps_are_those_of_this_agent_each_with_its_command_or_address(self):
        least = self.steps()["left"]
        self.assertEqual([re.match(r"(\w+ ){2}", s["step"] + " ")[0] for s in least], ["Read what ", "Propose to ", "Make a ", "Make a ", "Check all ", "Ask it "])
        for name in ("Zulip", "Google", "AGENTS_ON", "marketplace"):
            self.assertNotIn(name, json.dumps(least).replace(str(self.desk.folder), ""))
        self.setUp()
        most = self.steps(definition="public", zulip=ZULIP, google=True, github={"issues": "write"}, keys=["search-api"], starts={"schedule": "12:40", "asked": True}, page="TO DO: x\n")["left"]
        words = [s["step"] for s in most]
        order = ["1 places say", "Test the plugin", "README.md what helper takes", "Propose to the product", "Make a place for each key", "its rights at Google", "generic bot example-helper", "login of Claude", "agent-helper-search-api",
                 "Make its app", "AGENTS_ON", "Ask it"]
        self.assertEqual(len(words), len(order))
        for word, says in zip(words, order):
            self.assertIn(says, word)
        self.assertIn("It needs claude and zulipmcp, ", words[1])
        self.setUp()
        self.assertIn("It needs claude installed, and no login", self.steps(definition="public")["left"][1]["step"])
        for step in (*least, *most):
            self.assertRegex(step["how"], r"^(https://|/|python3 |scripts/agent setup helper --repository example/product$|claude setup-token$|gh workflow run agent-helper\.yml --repo example/product )")
        self.assertNotIn("hidden", json.dumps(most))  # a login in the clone's address

    def test_a_circle_of_runs_is_warned_of(self):
        said = self.steps(starts={"events": {"workflow_run": ["Agent: other", "CI"]}})["reach"]
        self.assertIn('Each run of "Agent: other", "CI" that ends starts it, whatever its instructions say.', "\n".join(said))
        self.setUp()
        self.assertNotIn("instructions", "\n".join(self.steps(starts={"events": {"issues": ["opened"]}})["reach"]))

    def test_it_says_what_setup_cannot_do_yet(self):
        self.assertIn("It does not yet take an agent without a schedule\"", json.dumps(self.steps()["left"]).replace("\\", ""))
        self.setUp()
        self.assertNotIn("does not yet take", json.dumps(self.steps(starts={"schedule": "40 12 * * *"})["left"]))  # the product keeps it


class TheReadme(Case):
    PART = README.split("\n## Making an agent\n")[1].split("\n## ")[0]

    def test_its_example_is_an_answer_file(self):
        example = json.loads(re.search(r"```json\n(.*?)```", self.PART, re.S)[1])
        self.assertEqual(set(example), set(ANSWERS))
        self.written(self.desk.run({**example, **TEXTS}))

    def test_it_says_what_each_answer_and_each_file_is(self):
        for name in (*known.QUESTIONS, *known.OPTIONAL, *known.EVENTS):
            self.assertIn(f"`{name}`", self.PART)
        self.written(self.desk.run(given(definition="public", zulip=ZULIP, starts={"events": {"issues": ["opened"]}})))
        for path in json.loads(self.desk.run(given(definition="public", zulip=ZULIP, starts={"events": {"issues": ["opened"]}}), "--json").stdout)["files"].values():
            for name in path:
                self.assertIn(re.sub(r"helper", "NAME", name.removeprefix("plugins/helper/").removeprefix(".github/workflows/")).replace("test_NAME", "test_NAME"), self.PART)


if __name__ == "__main__":
    unittest.main()
