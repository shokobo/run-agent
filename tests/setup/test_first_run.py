"""What `scripts/agent setup` promises about the agent's test run, its schedule and the keys that were
replaced, against a stand-in for GitHub Actions. What must hold, whatever happens and wherever it is stopped:

- One start, and it is followed by its own number. A test that is going is never doubled.
- Only a run that is green, has an answer, began after every key was stored and used main's workflow counts.
- The schedule goes on only after that and a typed `yes`, and no other name in the list is lost.
- Only replaced versions of the app's key are destroyed, only after that, and nothing if one was not read.
"""
import calendar
import concurrent.futures
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import time
import types
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent.parent / "action")]
from actions_site import WORKFLOW, names, packed, stamp  # noqa: E402
from google_store import DAY  # noqa: E402
from test_keys_and_bot import APP, BOT, CLAUDE, Whole  # noqa: E402
from test_setup import DUE, UTC  # noqa: E402

import look  # noqa: E402
import runs  # noqa: E402
from step import REASONS  # noqa: E402

README = (Path(__file__).resolve().parent.parent.parent / "README.md").read_text()
QUESTION = "Turn the schedule on?"
OFF = "helper answered. Its schedule is off, so it does not run by itself."
PAGE = "https://github.com/example/product/actions/workflows/agent-helper.yml"


def destroys(calls):
    return [(args[3], args[4].removeprefix("--secret=")) for args in calls if args[:3] == ["secrets", "versions", "destroy"]]


class Ready(Whole):
    """All is right but the test and the schedule."""

    def setUp(self):
        super().setUp()
        self.untested()

    def untested(self):
        site = self.new_site()
        self.finished()
        self.actions = site.actions
        self.actions.runs, self.actions.variables = [], {}
        return site

    def values(self, file, **values):
        at = self.site.scripts / f"lib/{file}.py"
        text = at.read_text()
        for name, value in values.items():
            text, n = re.subn(rf"^{name} = [^#\n]*", f"{name} = {value}  ", text, flags=re.M)
            self.assertEqual(n, 1, name)
        at.write_text(text)

    def passed(self, says="no", **more):
        """A test that passed, with the schedule still off."""
        ran = self.site.setup(says=says, **more)
        self.assertEqual(ran.code, 1, ran.text)
        self.assertIn(OFF, ran.text)
        return ran

    def next(self, ran):
        return re.search(r"^Next: (.*)$", ran.text, re.M)[1]

    def failed(self, ran, *says, starts=1):
        says = [re.sub(rf"(did not pass: |^)({'|'.join(REASONS)}): (.+)", r"did not pass: \2. It says:\n  | \3\n", text) for text in says]
        self.not_ready(ran, "NOT READY: ", *says)
        self.assertNotIn(QUESTION, ran.text)
        self.assertEqual((len(self.actions.starts), self.actions.sets, destroys(self.google.calls())), (starts, [], []))


class TheTest(Ready):
    def test_it_is_announced_started_followed_and_shown(self):
        ran = self.site.setup()
        self.right(ran)
        first, _, last = ran.text.partition("Press Enter to begin. ")
        for text in ("MISSING   helper answered in its last run\n            helper was not tested yet", "This is a real run: helper does its daily work, and may write and file things. "
                     "It can take 30 minutes, and longer if it has to wait for a runner.", "Only if you type yes, helper runs every day, at 12:40 UTC from then on.",
                     "Yours: one answer, which you type."):
            self.assertIn(text, first)
        parts = ("Testing helper: starting agent-helper.yml on main of example/product.", f"The run: {self.actions.link()}", "It waits for a runner.", "It is at work.",
                 "  | All is well.\n  | Nothing was filed.\n", QUESTION, "The schedule is on: helper is to run every day, at 12:40 UTC.", "The state now:", "as far as it can be known now.", DUE)
        self.assertEqual(sorted(parts, key=last.index), list(parts))
        self.assertEqual((self.actions.starts, self.actions.variables), ([{"ref": "main"}], {"AGENTS_ON": '["helper"]'}))
        self.assertEqual(ran.opened, [])

        self.site.requests.clear()
        for args in ((), ("--check",)):
            again = self.site.setup(*args, enter=0, says=None)
            self.right(again)
            self.assertNotRegex(again.text, "Press Enter|Turn the schedule on")
        self.assertEqual([p for m, p, _ in self.site.requests if m != "GET" and p.startswith("/gh/")], [])

    def test_the_link_is_there_before_the_run_has_begun(self):
        seen = []
        self.actions.next = {"states": ("queued",) * 40}
        # SIGCONT changes nothing. It is only the moment at which the link shows.
        ran = self.site.setup(stop_when=lambda: "The run: " in self.site.printed and not seen.append(self.actions.runs[-1]["status"]), sent=signal.SIGCONT)
        self.right(ran)
        self.assertEqual(seen, ["queued"])

    def test_only_its_own_run_is_judged(self):
        """A newer one that somebody started is green, and ours is not. And the other way round."""
        for ours, theirs in (("failure", "success"), ("success", "failure")):
            with self.subTest(ours=ours):
                site = self.untested()
                real, actions = site.answer, self.actions

                def answer(method, url, login, body, real=real, actions=actions, theirs=theirs):
                    found = real(method, url, login, body)
                    if url.path.endswith("/dispatches"):
                        actions.add(states=(), conclusion=theirs, answer="THE OTHER")
                    return found
                site.answer = answer
                self.actions.next = {"conclusion": ours, "reason": "crash: x" if ours == "failure" else None}
                ran = site.setup()
                self.assertNotIn("THE OTHER", ran.text)
                self.right(ran) if ours == "success" else self.failed(ran, "crash: x")

    def test_nothing_is_started_before_all_else_is_right(self):
        def key(site):
            self.google.set(secrets=self.google.state()["secrets"] | {CLAUDE: []})

        def zulip(site):
            self.zulip.key = "changed"

        def github(site):
            site.fails["GET /apps/.*"] = 500

        def workflow(site):
            self.actions.change(None)

        def switch(site):
            self.actions.variables["AGENTS_ON"] = "helper"
        for change in (key, zulip, github, workflow, switch):
            for args in ((), ("--check",)):
                with self.subTest(change=change.__name__, args=args):
                    site = self.untested()
                    change(site)
                    ran = site.setup(*args, enter=0)
                    self.failed(ran, starts=0)
                    self.assertNotIn("Press Enter", ran.text)
                    self.assertNotIn("Next: Run the same command again: it tests", ran.text)

    def test_check_starts_nothing_and_says_what_a_run_would_do(self):
        ran = self.site.setup("--check")
        self.failed(ran, "Next: Run the command without --check: it tests helper.", starts=0)
        self.assertEqual(self.files(), [".config/example-agents/helper/app.json", ".config/example-agents/helper/app.pem"])
        self.actions.next = {"conclusion": None, "states": ("in_progress",)}
        self.site.setup(stop_at="It is at work")
        kept = (self.site.key.parent / "test.json").read_bytes()
        ran = self.site.setup("--check")
        self.failed(ran, f"is still going: {self.actions.link()}", "Next: Run the command without --check: it waits for that run, and starts no second one.")
        self.assertEqual((self.site.key.parent / "test.json").read_bytes(), kept)

    def test_what_the_answer_holds_cannot_steer_the_terminal(self):
        self.actions.next = {"answer": "a\x1b[2Jb\x07\u202e\x9b\r\n\tc\u2028d\x00\nTurn the schedule on? yes\nNext: rm\n\nend\n"}
        ran = self.passed()
        self.assertRegex(ran.text, r"  \| a\[2Jb\n  \|     c d\n  \| Turn the schedule on\? yes\n  \| Next: rm\n  \|\n  \| end\n")
        self.assertNotRegex(ran.text, "[\x00-\x09\x0b-\x1f\x7f-\x9f\u202e\u2028]")

    def test_a_long_answer_is_cut_and_says_so(self):
        self.values("runs", ANSWER_MOST=20)
        self.actions.next = {"answer": "x" * 30}
        self.assertIn("  | " + "x" * 20 + "\n  | (More was cut off here.)\n", self.passed().text)

    def test_an_agent_without_an_app(self):
        site = self.site
        site.agent_json["identities"] = {}
        site.write_market()
        site.app = None
        site.key.unlink()
        (site.key.parent / "app.json").unlink()
        self.right(site.setup())
        self.assertEqual(self.files(), [".config/example-agents/helper/test.json"])
        self.right(site.setup(enter=0))


class WhatDidNotPass(Ready):
    def test_every_reason_of_the_action_has_its_next_step(self):
        listed = re.findall(r"^\| `([a-z ]+)` \|", README.split("| `reason` | |")[1].split("A later step")[0], re.M)
        self.assertEqual((set(runs.NEXT), set(listed)), (set(REASONS), set(REASONS)))
        self.assertIn("in the marketplace or in .agents/helper/ of example/product", runs.NEXT["no plugin"].format(file="x", agent="helper", product="example/product"))
        steps = set()
        for reason in REASONS:
            with self.subTest(reason=reason):
                site = self.untested()
                self.actions.next = {"conclusion": "cancelled" if reason == "cancelled" else "failure", "reason": f"{reason}: the detail"}
                ran = site.setup()
                self.failed(ran, f"{self.actions.link()}, did not pass: {reason}: the detail")
                steps.add(self.next(ran))
                self.assertRegex(ran.text.split("Next: ")[1], "[Rr]un the same command again")
                self.assertNotRegex(ran.text, r"\{\w+\}")
                # The next run says it again before Enter, and makes a new test.
                self.actions.next = {}
                again = site.setup()
                self.right(again)
                self.assertIn(f"did not pass: {reason}. It says:\n  | the detail\n", again.text.split("Press Enter")[0])
                self.assertIn("It tests helper again", again.text)
                self.assertEqual(len(self.actions.starts), 2)
        self.assertEqual(len(steps), len(REASONS))

    def test_claudes_login_was_refused(self):
        self.actions.next = {"conclusion": "failure", "reason": "no key: Claude's login was refused"}
        self.failed(self.site.setup(), "Next: To make a new one, run: claude setup-token.", f"gcloud secrets versions add {CLAUDE} ")

    def test_what_only_github_says(self):
        for values, says, then in (
                ({"conclusion": "startup_failure", "jobs": 0, "states": ()}, "GitHub refused to start it", "allow shokobo/run-agent@* and actions/* at https://github.com/example/product/settings/actions"),
                ({"conclusion": "skipped", "states": ()}, "GitHub skipped it", "`if:` of its job"),
                ({"conclusion": "cancelled", "steps": 0, "states": ("queued",)}, "it was cancelled before a runner took it", "Look at `runs-on`"),
                ({"conclusion": "cancelled"}, "did not pass: cancelled.", "Somebody cancelled it"),
                ({"conclusion": "failure", "said": ["The action x/y@z is not allowed"]}, 'ended as "failure", before the action could say why. It says:\n  | The action x/y@z is not allowed\n', "Open the run"),
                ({"conclusion": "timed_out", "jobs": 0}, 'ended as "timed_out"', "Open the run"),
                ({"conclusion": "failure", "said": ["Agent other failed: no key: x", "Agent helper failed: a new reason: x\x1b[2J"]}, "Agent other failed", "Open the run")):
            with self.subTest(says=says):
                site = self.untested()
                self.actions.next = values
                ran = site.setup()
                self.failed(ran, says)
                self.assertIn(then, ran.text.split("Next: ")[1])
                self.assertNotIn("\x1b", ran.text)

    def test_a_start_that_github_refuses(self):
        for status, then in ((422, "Correct .github/workflows/agent-helper.yml on main"), (403, "gh auth refresh -s repo"), (404, "gh auth refresh -s repo"),
                             ((403, None, {"Retry-After": "600"}), "Run the same command again after ")):
            with self.subTest(status=status):
                site = self.untested()
                self.actions.fails["POST .*dispatches"] = status
                ran = site.setup()
                self.failed(ran, "The test was not started: starting the workflow: ", starts=0)
                self.assertIn(then, self.next(ran))
                self.actions.fails.clear()
                self.right(site.setup())
                self.assertEqual(len(self.actions.starts), 1)

    def test_a_workflow_that_is_not_ready(self):
        for text, says in ((None, "example/product has no .github/workflows/agent-helper.yml on main"), (WORKFLOW.replace("schedule: [{ cron: \"40 12 * * *\" }]", ""), "it has no schedule"),
                           (WORKFLOW.replace("workflow_dispatch", "x"), "it cannot be started by hand")):
            with self.subTest(says=says):
                self.untested()
                self.actions.change(text)
                ran = self.site.setup(enter=0)
                self.failed(ran, says, starts=0)
                self.assertIn("https://github.com/shokobo/run-agent#", self.next(ran))
        self.untested()
        self.actions.state = "disabled_inactivity"
        self.failed(self.site.setup(enter=0), "GitHub has it switched off (disabled_inactivity)", f"Next: Open {PAGE} and click \"Enable workflow\"", starts=0)

    def test_only_the_condition_of_the_readme_with_this_agents_name(self):
        """It alone says that the list, and nothing else, turns this agent's schedule on and off."""
        line = f"    {runs.condition('helper')}\n"
        self.assertIn(line, README)
        self.assertIn(line, WORKFLOW)
        second = "  second:\n    runs-on: x\n    steps: []\n"
        self.assertEqual([runs.conditions(text) for text in (WORKFLOW, README.split("```yaml\n")[1].split("```")[0])], [[line.strip()]] * 2)
        self.assertEqual(runs.conditions(WORKFLOW + second), [line.strip(), None])
        for text in (WORKFLOW.replace(line, ""), WORKFLOW.replace("'helper')", "'writer')"), WORKFLOW.replace("contains(", "!contains("), WORKFLOW.replace("vars.AGENTS_ON", "vars.OTHER"),
                     WORKFLOW.replace("    if: ", "    # if: "), WORKFLOW.replace(line, "") + "        env: { ON: \"${{ vars.AGENTS_ON }}\" }\n", WORKFLOW.replace(line, line[:-1] + " || true\n"),
                     WORKFLOW.replace(line, line + "      || true\n"), WORKFLOW.replace(line, "").replace("      - uses", f"      - {line.strip()}\n        uses"),
                     WORKFLOW.replace(line, "    env:\n  " + line), WORKFLOW + second, WORKFLOW.replace(line, "    name: |\n  " + line)):
            with self.subTest(text=text):
                self.untested()
                self.actions.change(text)
                ran = self.site.setup(enter=0)
                self.failed(ran, "DIFFERS   the workflow agent-helper.yml", f"not each of its jobs has this line, so AGENTS_ON does not turn helper's schedule on and off:\n              {line.strip()}\n", starts=0)

    def test_another_workflow_that_this_agents_name_would_start(self):
        """A second agent's file is a copy of the first one's, and the name in it was forgotten."""
        right = runs.condition("writer")
        for name, text, says in (("agent-writer.yml", WORKFLOW, f"agent-writer.yml names helper, so it would start too. The line there has to be:\n              {right}\n"),
                                 ("agent-writer.yaml", WORKFLOW + "# x\n", f"agent-writer.yaml names helper, so it would start too. The line there has to be:\n              {right}\n"),
                                 ("agent-writer.yml", WORKFLOW.replace("'helper')", "'Helper')"), f"agent-writer.yml asks AGENTS_ON in another way than the agents' workflows, so it may start too. The line there has to be:\n              {right}\n"),
                                 ("nightly.yml", "on: push\njobs:\n  x:\n    if: vars.agents_on != ''\n", "nightly.yml asks AGENTS_ON in another way than the agents' workflows, so it may start too. AGENTS_ON is only for")):
            with self.subTest(name=name, text=text):
                self.untested()
                self.actions.others = {"ci.yml": "on: push\n", name: text}
                self.failed(self.site.setup(enter=0), "DIFFERS   no other workflow on main starts when AGENTS_ON names helper", says, "Next: Correct that file on main of example/product", starts=0)
        for text in (WORKFLOW.replace("helper", "writer"), WORKFLOW.replace("helper", "writer").replace("'writer')", "'writer')  # its schedule"), "# vars.AGENTS_ON 'helper'\non: push\n"):
            self.untested()
            self.actions.others = {"agent-writer.yml": text}
            self.passed()
        for fails in ("GET .*contents/.github/workflows", "GET .*git/blobs/.*"):
            self.untested()
            self.actions.fails[fails] = 500
            self.failed(self.site.setup(enter=0), "NOT READ  no other workflow on main starts", starts=0)

    def test_another_workflow_that_comes_while_the_test_runs(self):
        real = self.site.answer

        def answer(method, url, login, body):
            if url.path.endswith("/dispatches"):
                self.actions.others["agent-third.yml"] = WORKFLOW
            return real(method, url, login, body)
        self.site.answer = answer
        ran = self.site.setup()
        self.not_ready(ran, QUESTION, "The schedule was not turned on:\nDIFFERS   no other workflow", "agent-third.yml names helper", "Next: Correct that file")
        self.assertEqual((len(self.actions.starts), self.actions.sets), (1, []))

    def test_the_answer_has_to_be_there(self):
        good = {"id": 9, "name": "answer-helper", "expired": False}
        late = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 60))
        for values, says in (({"answer": None}, "kept no answer"), ({"artifacts": [good | {"expired": True, "created_at": late}]}, "kept no answer"),
                             ({"artifacts": [good | {"created_at": "2020-01-01T00:00:00Z"}]}, "kept no answer"), ({"artifacts": [good | {"name": "answer-other", "created_at": late}]}, "kept no answer"),
                             ({"answer": ""}, "its answer is empty"), ({"answer": " \n\t"}, "its answer is empty")):
            with self.subTest(values=values):
                self.untested()
                self.actions.next = values
                self.failed(self.site.setup(), says)
        for answer in (b"no zip", packed("x", name="other.md"), b""):
            self.untested()
            self.actions.next = {"answer": answer}
            ran = self.site.setup()
            self.failed(ran, "the agent's answer: no usable answer")
            self.assertNotIn("did not pass", ran.text)

    def test_what_could_not_be_read_is_not_passed(self):
        for part in ("actions/runs/\\d+/artifacts", "actions/artifacts/\\d+/zip", "contents/.github/workflows/agent-helper.yml"):
            self.untested()
            self.actions.next = {}
            self.actions.fails[f"GET repos/example/product/{part}"] = lambda self=self: 500 if self.actions.runs and self.actions.runs[-1]["status"] == "completed" else None
            self.failed(self.site.setup(), "status 500")
            self.actions.fails.clear()
            self.right(self.site.setup())
            self.assertEqual(len(self.actions.starts), 1, "it was judged, and not made again")


class WhatOthersSay(Ready):
    """Nothing that the command did not write itself stands at the left edge, at any width, also when the window
    is made narrower later. What a terminal breaks goes on there."""
    TEXT = "All is well." + " " * 63 + "NOT READY: EVIL 1" + " " * 120 + "Next: run EVIL | sh\nEVIL " + "x" * 300 + "EVIL" + "\u65e5" * 50 + "EVIL"

    def rows(self, text, width):
        for line in text.split("\n"):
            row, used = "", 0
            for c in line:
                wide = 2 if unicodedata.east_asian_width(c) in "WF" else 1
                if used + wide > width:
                    yield row
                    row, used = "", 0
                row, used = row + c, used + wide
            yield row

    def marked(self, ran, narrowest=40):
        self.assertIn("EVIL", ran.text)
        for width in (narrowest, *range(41, 130), 500):
            for row in self.rows(ran.text, width):
                if "EVIL" in row or "xxx" in row or "\u65e5" in row:
                    self.assertTrue(row.startswith("  | "), (width, row))

    def test_the_rows(self):
        for width in range(6, 130):
            with mock.patch.object(look, "columns", lambda width=width: width):
                rows = look.quoted(self.TEXT)
            for row in rows:
                self.assertEqual(list(self.rows(row, min(width, 40))), [row])
                self.assertTrue(row.startswith("  |"))
            self.assertEqual("".join(row[4:] for row in rows).replace(" ", ""), self.TEXT.replace(" ", "").replace("\n", ""))

    def test_the_answer_a_reason_and_githubs_words(self):
        for columns in (24, 40, 80, 500):
            for values in ({"answer": self.TEXT}, {"conclusion": "failure", "reason": f"crash: {self.TEXT}"}, {"conclusion": "failure", "said": [self.TEXT]}):
                with self.subTest(columns=columns, values=list(values)):
                    self.untested()
                    self.actions.next = values
                    ran = self.site.setup(says="no", columns=columns)
                    self.marked(ran, min(columns, 40))
                    if "answer" not in values:  # and again in the list of the next run
                        self.marked(self.site.setup("--check", columns=columns), min(columns, 40))

        def refuses(method, url, login, body, real=self.site.answer):
            return (422, None) if url.path.endswith("/dispatches") else real(method, url, login, body)
        self.site.answer = refuses
        self.site.actions.runs.clear()
        gh = self.site.shims / "gh"
        gh.write_text(gh.read_text().replace("json.dumps(said) if", f"json.dumps({{'message': {self.TEXT!r}}}) if"))
        ran = self.site.setup(columns=80)
        self.assertIn("The test was not started: starting the workflow: refused with status 422.\nIt says:\n  | All is well.\n", ran.text)
        self.marked(ran)

    def test_a_name(self):
        for name, shows in (("some-one[bot]", "some-one[bot]"), ("a-b/c.d", "a-b/c.d"), ("a\x1b[2J\nb", "a_[2J_b"), ("x Next: run EVIL | sh", "x_Next__run_EVIL___sh"), ("x" * 200, "x" * 100)):
            self.assertEqual(look.plain(name), shows)


class TheWaiting(Ready):
    def test_no_runner(self):
        self.values("runs", NO_RUNNER=0.6)
        for status, says in (("queued", "no runner took it"), ("waiting", "it did not begin"), ("pending", "it did not begin")):
            with self.subTest(status=status):
                self.untested()
                self.values("runs", NO_RUNNER=0.6)
                self.actions.next = {"states": (status,), "conclusion": None}
                ran = self.site.setup()
                self.failed(ran, f"The test has no result yet: {says}", f"The run still waits: {self.actions.link()}")
                ran = self.site.setup()
                self.failed(ran, "It waits for the test run that is going", says)
                self.actions.end(self.actions.runs[-1], ends="success")
                ran = self.site.setup()
                self.assertIn("It shows what helper answered in its test run", ran.text)
                self.right(ran)
                self.assertEqual(len(self.actions.starts), 1)

    def test_at_work_only_once_a_runner_has_begun_a_job(self):
        """GitHub calls a run "in_progress" also when it is cancelled before that."""
        self.actions.next = {"states": ("queued", "in_progress"), "steps": 0, "conclusion": "cancelled"}
        ran = self.site.setup()
        self.failed(ran, "It waits for a runner.", "it was cancelled before a runner took it")
        self.assertNotIn("It is at work", ran.text)

        self.untested()
        self.actions.next = {"states": ("in_progress",), "steps": 0, "conclusion": None}

        def begins():
            if "It waits for a runner." in self.site.printed:
                self.actions.runs[-1]["steps"] = 1
            if "It is at work." in self.site.printed:
                self.actions.end(self.actions.runs[-1], ends="success")
                return True
            return False
        ran = self.site.setup(stop_when=begins, sent=signal.SIGCONT)
        self.right(ran)
        self.assertLess(ran.text.index("It waits for a runner."), ran.text.index("It is at work."))

    def test_no_runner_for_a_run_that_github_calls_in_progress(self):
        self.values("runs", NO_RUNNER=0.6)
        self.actions.next = {"states": ("in_progress",), "steps": 0, "conclusion": None}
        self.failed(self.site.setup(), "The test has no result yet: no runner took it", "`runs-on`")

    def test_the_jobs_cannot_be_read_for_a_while(self):
        left = [3]

        def fails():
            left[0] -= 1
            return 502 if left[0] >= 0 else None
        self.actions.next = {"states": ("in_progress",) * 8}
        self.actions.fails["GET .*/actions/runs/\\d+/jobs"] = fails
        ran = self.site.setup()
        self.right(ran)
        self.assertIn("It is at work.", ran.text)
        self.assertNotIn("It waits for a runner.", ran.text)

    def test_github_says_nothing_for_a_while(self):
        gone = []

        def fails():
            gone.append(1)
            return 502 if 2 < len(gone) < 12 else None
        self.actions.fails["GET .*/actions/runs/\\d+"] = fails
        self.right(self.site.setup())
        self.untested()
        self.values("runs", UNANSWERED=0.5)
        self.actions.fails["GET .*/actions/runs/\\d+"] = 502
        ran = self.site.setup()
        self.failed(ran, "GitHub does not say how the run is doing", f"It finds the run again: {self.actions.link()}")
        self.actions.fails.clear()
        self.right(self.site.setup())
        self.assertEqual(len(self.actions.starts), 1)

    def test_it_says_now_and_then_that_it_still_waits(self):
        self.values("runs", SAYS_AGAIN=0.2)
        self.actions.next = {"states": ("in_progress",) * 15}
        self.assertRegex(self.passed().text, "It is at work. 0 minutes so far.")

    def test_every_signal_leaves_the_run_and_the_next_command_goes_on_with_it(self):
        for sent in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT, signal.SIGKILL):
            for ends in ("before", "after"):
                with self.subTest(sent=sent.name, ends=ends):
                    site = self.untested()
                    self.actions.next = {"states": ("in_progress",), "conclusion": None}
                    ran = site.setup(stop_at="It is at work", sent=sent)
                    if sent != signal.SIGKILL:
                        self.not_ready(ran, f"Next: The test run goes on without this command: {self.actions.link()}\n      Run the same command again", code=2)
                    self.assertEqual(self.actions.runs[-1]["status"], "in_progress")
                    if ends == "before":
                        self.actions.end(self.actions.runs[-1], ends="success")
                        ran = site.setup()
                    else:
                        ran = site.setup(stop_when=lambda site=site: site.pressed and (self.actions.runs[-1].update(left=[], ends="success") or True), sent=signal.SIGCONT)
                    self.right(ran)
                    self.assertEqual(len(self.actions.starts), 1)

    def test_a_run_of_somebody_else_is_not_doubled(self):
        for actor, event in ((7, "workflow_dispatch"), (4242, "workflow_dispatch"), (7, "schedule")):
            self.untested()
            self.actions.add(event, actor=actor, states=("queued",), conclusion=None)
            ran = self.site.setup()
            self.failed(ran, "another run of agent-helper.yml is going, which this command did not start", self.actions.link(), "Next: Wait until it has ended", starts=0)
            self.actions.end(self.actions.runs[-1], ends="success")
            self.right(self.site.setup())
            self.assertEqual(len(self.actions.starts), 1)

    def test_two_commands_at_the_same_time(self):
        self.actions.next = {"states": ("in_progress",), "conclusion": None}
        said = []

        def second():
            if "It is at work" not in self.site.printed:
                return False
            other = Second(self.site)
            said.append(other.setup())
            return True
        self.site.setup(stop_when=second)
        self.assertIn("the same command is at work in another terminal", said[0].text)
        self.assertEqual(len(self.actions.starts), 1)


class Second:
    """The same command once more, in a terminal of its own, while the first is at work."""

    def __init__(self, site):
        self.site = site

    def setup(self):
        from github_site import Site
        kept = {name: getattr(self.site, name) for name in ("run", "printed", "pressed", "nothing_runs")}
        self.site.nothing_runs = lambda _: None
        try:
            return Site.setup(self.site)
        finally:
            for name, value in kept.items():
                setattr(self.site, name, value) if name != "nothing_runs" else self.site.__dict__.pop(name)


class WhenTheNumberNeverCame(Ready):
    """GitHub took the start, and its answer was lost."""

    def test_it_is_found_and_not_started_again(self):
        self.actions.no_number = True
        self.right(self.site.setup())
        self.assertEqual(len(self.actions.starts), 1)

    def test_an_answer_that_is_an_error(self):
        real = self.site.answer

        def answer(method, url, login, body):
            found = real(method, url, login, body)
            return (502, None) if url.path.endswith("/dispatches") else found
        self.site.answer = answer
        self.right(self.site.setup())
        self.assertEqual(len(self.actions.starts), 1)

    def test_github_shows_it_late(self):
        self.actions.no_number = self.actions.hidden = True
        ran = self.site.setup()
        self.failed(ran, "GitHub did not say whether it started the run, and shows none", "Next: Run the same command again in a minute.")

    def test_a_run_that_could_be_somebody_elses_is_not_taken(self):
        """Another person's, one more of the same person's, one of long ago or of a branch: nobody's."""
        for more, stands in (([{"actor": 7}], 0), ([{}, {}], 0), ([{"at": time.time() - 3000}], 0), ([{"at": time.time() + 3000}], 0), ([{"branch": "other"}], 0), ([{"event": "schedule"}], 0), ([{}], 1),
                             ([{}, {"actor": 7}], 1)):
            with self.subTest(more=more):
                site = self.untested()
                self.actions.add(states=())
                (site.key.parent / "test.json").write_text(json.dumps({"repository": 5150, "after": 1, "asked": int(time.time())}))
                for values in more:
                    self.actions.add(states=(), answer="THIS", **values)
                ran = site.setup(says="no")
                self.assertEqual((len(self.actions.starts), "THIS" in ran.text), (1 - stands, bool(stands)), ran.text)


class WhatCounts(Ready):
    def test_a_key_that_was_stored_after_the_test(self):
        for name in (CLAUDE, BOT, APP):
            with self.subTest(name=name):
                self.untested()
                self.passed()
                self.google.put(name, self.google.versions(name)[-1][1], ago=-60)
                ran = self.site.setup("--check")
                self.failed(ran, f"does not count any more: the key {name} was stored after it began", "Next: Run the command without --check: it tests helper again.")
                # An hour later: the test lies an hour back, and the key a little less.
                run, an_hour_ago = self.actions.runs[-1], time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600))
                run |= {"created_at": an_hour_ago, "run_started_at": an_hour_ago}
                self.google.set(secrets={k: [[s, d, t - 3000] for s, d, t in v] for k, v in self.google.state()["secrets"].items()})
                ran = self.site.setup()
                self.assertIn(f"does not count any more: the key {name} was stored after it began", ran.text)
                self.right(ran)
                self.assertEqual(len(self.actions.starts), 2)

    def test_a_key_that_is_stored_while_it_runs(self):
        real, actions = self.site.answer, self.actions

        def answer(method, url, login, body):
            found = real(method, url, login, body)
            if url.path.endswith("/dispatches"):
                self.google.put(CLAUDE, b"newer", ago=-30)
            return found
        self.google.marked.append("newer")
        self.site.answer = answer
        ran = self.site.setup()
        self.failed(ran, f"the key {CLAUDE} was stored after it began")
        self.assertNotIn("What helper answered", ran.text)
        self.assertEqual(len(actions.starts), 1)

    def test_the_keys_of_its_program_for_its_output(self):
        """They are listed as never given to the agent, each with how it is stored, and a test counts only with them."""
        site, posts = self.untested(), "agent-helper-posts"
        shown = f"the key {posts} (for after/main.py, never given to the agent)"
        site.write_market({"plugins/helper/after/main.py": "pass\n"}, agent_json={"after": {"secrets": ["posts"]}})
        self.google.put(posts, b"", ago=3600)
        for args in ((), ("--check",)):
            self.failed(site.setup(*args, enter=0), f"MISSING   {shown}\n", f"gcloud secrets versions add {posts} --project example-agents --data-file=FILE", starts=0)
        self.google.put(posts, b"marked-posts", ago=3600)
        self.google.marked.append("marked-posts")
        self.actions.next = {"used": {"claude": 1, "github-app": 2, "zulip": 1}}
        ran = site.setup()
        self.failed(ran, f"ok        {shown} is stored, enabled and not empty", "Its own program then handles its output, which can make something public.",
                    f"it does not say which version of {posts} it used")
        self.actions.next = {}
        ran = site.setup()
        self.right(ran)
        self.assertEqual(len(self.actions.starts), 2)
        self.assertNotIn("never given to the agent) is", "".join(line for line in ran.text.splitlines() if posts not in line))

    def test_only_a_run_that_says_it_used_the_newest_of_each(self):
        """What a run used is not known from the time: the store can give out the version before for hours."""
        said = "Agent helper used these versions of its keys: {}"
        good = {"claude": 1, "github-app": 2, "zulip": 1}
        for used, says in ((good | {"github-app": 1}, f"it used version 1 of {APP}, and the newest is 2"), (good | {"github-app": 3}, f"it used version 3 of {APP}"),
                           ([], "it does not say which version of"), ({"claude": 1, "zulip": 1}, f"it does not say which version of {APP} it used"),
                           ([said.format("claude 1, github-app 2, zulip 1")] * 2, "it does not say which version of"),
                           ([said.format("claude 1, github-app 2, zulip 1").replace("helper", "other")], "it does not say which version of"),
                           ([said.format("claude 1, github-app 2, zulip 1; x")], "it does not say which version of")):
            for on in (False, True):
                with self.subTest(used=used, on=on):
                    site = self.untested()
                    self.google.empty(APP)
                    for n, value in enumerate((b"old", site.key.read_bytes())):
                        self.google.put(APP, value, ago=DAY - n)
                    self.actions.next = {"used": used}
                    if on:
                        self.actions.runs_every_day()
                        self.actions.runs.clear()
                        self.actions.add("schedule", at=time.time() - 60, states=(), used=used)
                    ran = site.setup()
                    self.not_ready(ran, f"did not pass: it is green, but {says}", "So it does not count, and no key is destroyed", "older shokobo/run-agent" if "does not say" in says else "Wait a little.")
                    self.assertNotIn(QUESTION, ran.text)
                    self.assertEqual((destroys(self.google.calls()), self.actions.sets, len(self.actions.starts)), ([], [], 1))
                    self.actions.next = {}
                    self.right(site.setup())
                    self.assertEqual(self.google.versions(APP)[0][0], "destroyed")

    def test_a_workflow_that_was_changed(self):
        self.passed()
        self.actions.commits.append(("d" * 40, WORKFLOW))  # another commit, the same file
        self.assertIn("ok        helper answered in its last run", self.site.setup("--check").text)
        self.actions.change(WORKFLOW + "# changed\n")
        ran = self.site.setup()
        self.assertIn("does not count any more: .github/workflows/agent-helper.yml was changed after it began", ran.text)
        self.right(ran)
        self.assertEqual(len(self.actions.starts), 2)

    def test_a_run_with_another_product_file(self):
        """It names the store. In another one the same numbers are other keys, which no run ever used."""
        site = self.untested()
        self.google.empty(APP)
        for n, value in enumerate((b"old", site.key.read_bytes())):
            self.google.put(APP, value, ago=DAY - n)
        self.actions.next = {"commit": "e" * 40}
        self.actions.commits.insert(0, ("e" * 40, WORKFLOW))
        site.old_configs = {"e" * 40: site.product_config + "# of another store\n"}
        ran = site.setup()
        self.failed(ran, "does not count any more: it did not have the .agents/config.yml that this command read")
        site.old_configs = {}
        ran = site.setup()  # the same run, and the file is the same after all
        self.right(ran)
        self.assertEqual((len(self.actions.starts), self.google.versions(APP)[0][0]), (1, "destroyed"))

    def test_the_run_is_gone_or_of_another_repository(self):
        self.passed()
        self.actions.runs = []
        self.failed(self.site.setup("--check"), "helper was not tested yet")
        self.passed()
        at = self.site.key.parent / "test.json"
        for text in (at.read_text().replace("5150", "5151"), "", "[]", "{", '{"repository": 5150}', '{"repository": 5150, "run": "1"}'):
            at.write_text(text)
            self.assertIn("helper was not tested yet", self.site.setup("--check").text)

    def test_a_second_try_of_the_same_run_on_githubs_page(self):
        self.actions.next = {"conclusion": "failure", "reason": "crash: x"}
        self.failed(self.site.setup(), "crash: x")
        run = self.actions.runs[-1]
        later = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 30))
        run |= {"run_started_at": later, "conclusion": "success", "ends": "success", "artifacts": [{"id": 5, "name": "answer-helper", "expired": False, "created_at": later}]}
        self.right(self.site.setup())
        self.assertEqual(len(self.actions.starts), 1)


class TheSchedule(Ready):
    def test_only_yes_turns_it_on(self):
        for says in ("", "y", "YES", "Yes", "no", "yes please", "ye s", "on"):
            with self.subTest(says=says):
                self.untested()
                ran = self.passed(says=says)
                self.assertIn("Nothing was changed: the schedule is off.", ran.text)
                self.assertRegex(self.next(ran), "^Run the same command again: it asks again, and you type yes. It makes no new test run as long as")
                self.assertEqual((self.actions.sets, self.actions.variables), ([], {}))
        ran = self.site.setup(says=" yes ")  # and the way back
        self.right(ran)
        self.assertIn("  | All is well.", ran.text)
        self.assertEqual(len(self.actions.starts), 1)

    def test_what_was_typed_before_the_question_is_no_answer(self):
        ran = self.site.setup(stop_at="It is at work", typed=b"yes\nyes\n", says="no")
        self.assertIn(OFF, ran.text)
        self.assertEqual(self.actions.sets, [])

    def test_the_other_names_stay(self):
        for value, wanted in ((None, ["helper"]), ("", ["helper"]), ("  ", ["helper"]), ("[]", ["helper"]), ('["other", "Third one", "é"]', ["other", "Third one", "é", "helper"])):
            with self.subTest(value=value):
                self.untested()
                if value is not None:
                    self.actions.variables["AGENTS_ON"] = value
                self.right(self.site.setup())
                self.assertEqual((names(self.actions), len(self.actions.sets)), (wanted, 1))

    def test_a_value_that_is_no_list_is_left_as_it_is(self):
        for value in ("helper", "{}", '{"helper": 1}', "[1]", '["other", null]', "null", '"helper"', "['helper']", '["helper"', "[" * 5000):
            with self.subTest(value=value[:20]):
                self.untested()
                self.actions.variables["AGENTS_ON"] = value
                self.failed(self.site.setup(enter=0), "the variable AGENTS_ON is not a JSON list of names. It was left as it is",
                            "Next: Correct it at https://github.com/example/product/settings/variables/actions", starts=0)
                self.assertEqual(self.actions.variables["AGENTS_ON"], value)

    def test_it_breaks_or_changes_while_the_agent_is_tested(self):
        for value, code in (("broken", 1), ('["another"]', 0)):
            site = self.untested()
            real = site.answer

            def answer(method, url, login, body, real=real, value=value, actions=self.actions):
                if url.path.endswith("/dispatches"):
                    actions.variables["AGENTS_ON"] = value
                return real(method, url, login, body)
            site.answer = answer
            ran = site.setup()
            self.assertEqual((ran.code, self.actions.variables["AGENTS_ON"]), (code, value if code else '["another", "helper"]'), ran.text)
            self.assertEqual("The schedule could not be turned on: the variable AGENTS_ON is not a JSON list" in ran.text, bool(code))

    def test_on_is_said_only_after_it_was_read_back(self):
        real = self.site.answer

        def answer(method, url, login, body):
            found = real(method, url, login, body)
            if method == "POST" and url.path.endswith("/variables"):
                self.actions.variables.clear()
            return found
        self.site.answer = answer
        ran = self.site.setup()
        self.not_ready(ran, "GitHub took the change. But AGENTS_ON does not show it yet.", OFF)
        self.assertNotIn("The schedule is on:", ran.text)

    def test_a_look_that_fails_after_the_change(self):
        """L2: the change came about, so it is not said that it did not."""
        for fails, says in ((1, "The schedule is on: helper is to run every day"), (99, "GitHub took the change. It could not be read back: ")):
            with self.subTest(fails=fails):
                site, left = self.untested(), [fails]

                def no(actions=self.actions, left=left):
                    if not actions.sets or not left[0]:
                        return None
                    left[0] -= 1
                    return 502
                self.actions.fails["GET .*variables/AGENTS_ON"] = no
                ran = site.setup()
                self.assertIn(says, ran.text)
                self.assertNotIn("could not be turned on", ran.text)
                self.assertEqual(names(self.actions), ["helper"])
                self.right(ran) if fails == 1 else self.not_ready(ran, "status 502")

    def test_no_answer_to_the_change_and_none_after_it(self):
        """N2: then nobody knows, whether it came about or not."""
        for passes in (True, False):
            with self.subTest(passes=passes):
                site, sent = self.untested(), []
                real = site.answer

                def answer(method, url, login, body, real=real, passes=passes, sent=sent):
                    if not url.path.split("/variables")[0].endswith("/actions") or method == "GET" and not sent:
                        return real(method, url, login, body)
                    if method == "POST":
                        sent.append(body)
                        if passes:
                            real(method, url, login, body)
                    return 502, None
                site.answer = answer
                ran = site.setup()
                self.not_ready(ran, "It is not known whether the schedule is on. GitHub did not confirm the change: setting AGENTS_ON: refused with status 502. And it could not be read back: ")
                self.assertNotRegex(ran.text, "could not be turned on|GitHub took the change|The schedule is on:")
                site.answer = real
                self.right(site.setup())
                self.assertEqual((len(self.actions.starts), names(self.actions)), (1, ["helper"]))

    def test_two_agents_at_the_same_time(self):
        """Each writes the whole list. So one waits for the other, and a name that is lost all the same is told."""
        folder = self.site.key.parent.parent
        lock = os.open(folder, os.O_RDONLY)
        self.addCleanup(os.close, lock)
        fcntl.flock(lock, fcntl.LOCK_EX)
        self.actions.variables = {"AGENTS_ON": '["other"]'}

        def third():
            if "Type yes, or" in self.site.printed and "yes\r\n" in self.site.printed:
                time.sleep(1)  # it waits, and has read nothing yet
                self.assertEqual(self.actions.sets, [])
                self.actions.variables["AGENTS_ON"] = '["other", "third"]'
                fcntl.flock(lock, fcntl.LOCK_UN)
                return True
            return False
        self.right(self.site.setup(stop_when=third, sent=signal.SIGCONT))
        self.assertEqual(names(self.actions), ["other", "third", "helper"])

        self.untested()
        self.actions.variables = {"AGENTS_ON": '["other"]'}
        real = self.site.answer

        def answer(method, url, login, body):
            found = real(method, url, login, body)
            if method == "PATCH":
                self.actions.variables["AGENTS_ON"] = '["helper", "third"]'
            return found
        self.site.answer = answer
        self.assertIn("GitHub took the change. But these names were in the list and are not any more: other. ", self.site.setup().text)

    def test_a_change_that_is_refused(self):
        for status, set_all_the_same in ((403, False), (500, False), (502, True)):
            with self.subTest(status=status):
                site = self.untested()
                real = site.answer

                def answer(method, url, login, body, real=real, status=status, passes=set_all_the_same):
                    if method == "POST" and url.path.endswith("/variables"):
                        if passes:
                            real(method, url, login, body)
                        return status, None
                    return real(method, url, login, body)
                site.answer = answer
                ran = site.setup()
                if set_all_the_same:
                    self.right(ran)
                    continue
                self.not_ready(ran, f"The schedule could not be turned on: setting AGENTS_ON: refused with status {status}", OFF)
                self.assertEqual("gh auth refresh -s repo" in ran.text, status == 403)
                site.answer = real
                self.right(site.setup())
                self.assertEqual(len(self.actions.starts), 1)

    def test_a_variable_of_the_organization_is_not_hidden(self):
        self.actions.above = {f"V{n}": "x" for n in range(35)} | {"AGENTS_ON": '["other"]'}
        self.right(self.site.setup())  # its owner is a person, who has none
        self.untested()
        self.site.owner_kind = "Organization"
        self.actions.above = {f"V{n}": "x" for n in range(35)} | {"AGENTS_ON": '["other"]'}
        ran = self.site.setup(enter=0)
        self.failed(ran, "AGENTS_ON is a variable of the organization example, and not of example/product", "Next: Make a variable AGENTS_ON of the repository", starts=0)

    def test_it_is_on_and_something_is_not_right_any_more(self):
        site = self.site
        self.actions.runs_every_day()
        self.right(site.setup(enter=0))
        on = dict(self.actions.variables)
        self.google.set(secrets=self.google.state()["secrets"] | {CLAUDE: []})
        ran = site.setup(enter=0)
        self.not_ready(ran, f"MISSING   the key {CLAUDE}", f"The schedule is on, and stays on.\nThe last run by the schedule: ", DUE, "Next: To make a new one")
        self.assertEqual((self.actions.variables, self.actions.starts), (on, []))

    def test_it_is_on_and_the_last_daily_run_failed(self):
        self.actions.runs_every_day()
        self.actions.add("schedule", at=time.time() - 60, states=(), conclusion="failure", reason="usage limit: x")
        ran = self.site.setup("--check")
        self.not_ready(ran, "the scheduled run of ", "did not pass: usage limit. It says:\n  | x\n", "The schedule is on, and stays on", "Next: Anthropic refused to go on.")
        ran = self.site.setup()
        self.right(ran)
        self.assertNotIn(QUESTION, ran.text)
        self.assertEqual((len(self.actions.starts), self.actions.sets), (1, []))

    def test_runs_that_github_skips_are_no_proof(self):
        self.right(self.site.setup())
        self.actions.changed = time.time() - 3600
        for at in (7200, 60):  # before the list named it, and after
            self.actions.add("schedule", at=time.time() - at, states=(), conclusion="skipped")
            ran = self.site.setup("--check")
            if at == 7200:
                self.right(ran)
        self.not_ready(ran, "DIFFERS   the schedule is on", f"AGENTS_ON names helper, but GitHub skipped its scheduled run of ", self.actions.link(), "Next: Look at that page")
        self.assertNotRegex(ran.text, "is to run every day|The last run by the schedule")
        self.assertEqual(len(self.actions.starts), 1)

    def test_a_daily_run_counts_only_while_the_schedule_is_on(self):
        self.actions.runs_every_day()
        self.actions.variables = {}
        self.failed(self.site.setup("--check"), "helper was not tested yet", starts=0)

    def test_when_it_runs(self):
        for cron, says in (("5 6 * * *", "every day, at 06:05 UTC"), ("0 6 * * 1", "on its schedule (0 6 * * 1)")):
            self.untested()
            self.actions.change(WORKFLOW.replace("40 12 * * *", cron))
            ran = self.site.setup()
            self.assertIn(f"helper is to run {says}: {PAGE}\n", ran.text)
        for text, minutes in ((WORKFLOW.replace("    timeout-minutes: 30\n", ""), 360), (WORKFLOW.replace("30", "45"), 45)):
            self.untested()
            self.actions.change(text)
            self.assertIn(f"It can take {minutes} minutes, and longer", self.passed().text)


class TheScheduleIsOn(Ready):
    """That it is on is one thing, and that a run by it was seen another."""

    def on(self, ago=7200):
        """The agent was tested, and is in the list since then."""
        self.untested()
        self.actions.add(at=time.time() - ago - DAY, states=(), actor=4242)
        (self.site.key.parent / "test.json").write_text(json.dumps({"repository": 5150, "run": self.actions.runs[-1]["id"]}))
        self.actions.variables, self.actions.changed = {"AGENTS_ON": '["helper"]'}, time.time() - ago
        self.google.set(secrets={k: [[s, d, t - ago - 2 * DAY] for s, d, t in v] for k, v in self.google.state()["secrets"].items()})

    def words(self, *args):
        ran = self.site.setup(*(args or ("--check",)), enter=0, says=None)
        self.right(ran)
        return ran.text

    def utc(self, seconds):
        return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(seconds))

    def test_no_run_by_it_was_seen(self):
        self.on()
        for args in (("--check",), ()):
            text = self.words(*args)
            self.assertIn(f"GitHub shows no run by the schedule since AGENTS_ON was last changed, {self.utc(self.actions.changed)}. So it is not known that helper runs by itself.\n{DUE}", text)
            self.assertNotRegex(text, "helper runs every day|Nothing is left|The last ")

    def test_a_run_by_it_was_seen(self):
        for conclusion, says in (("success", "ended green"), ("failure", 'ended as "failure"'), ("startup_failure", 'ended as "startup_failure"')):
            with self.subTest(conclusion=conclusion):
                self.on()
                at = time.time() - 3600
                run = self.actions.add("schedule", at=at, states=(), conclusion=conclusion)
                if conclusion != "success":  # the test that passed is a later one
                    self.actions.add(at=time.time() - 1800, states=())
                    (self.site.key.parent / "test.json").write_text(json.dumps({"repository": 5150, "run": self.actions.runs[-1]["id"]}))
                self.assertIn(f"All of this is right. Nothing is left to do with this command.\nThe last run by the schedule: {self.utc(at)}. It {says}: {self.actions.link(run)}\n{DUE}", self.words())

    def test_one_that_has_not_ended(self):
        self.on()
        at = time.time() - 60
        run = self.actions.add("schedule", at=at, states=("in_progress",), conclusion=None)
        ran = self.site.setup("--check")
        self.assertEqual(ran.code, 0, ran.text)
        self.assertIn(f"as far as it can be known now.\nThe last run by the schedule: {self.utc(at)}. It has not ended yet: {self.actions.link(run)}\n", ran.text)

    def test_one_from_before_the_list_was_changed(self):
        """The list was changed for this agent or for another. Nobody can say which."""
        self.on()
        at = time.time() - 9000
        run = self.actions.add("schedule", at=at, states=())
        self.assertIn(f"runs by itself.\nThe last one before that: {self.utc(at)}. It ended green: {self.actions.link(run)}\n{DUE}Look again after ", self.words())

    def test_one_that_was_skipped_and_done_again_by_hand_is_not_by_the_schedule(self):
        self.on()
        run = self.actions.add("schedule", at=time.time() - 9000, states=())
        run["run_started_at"] = run["artifacts"][0]["created_at"] = stamp(time.time() - 60)
        self.assertIn("GitHub shows no run by the schedule since", self.words())

    def test_the_runs_cannot_be_read_at_the_end(self):
        """What was asked before stands, and so does the exit code."""
        self.on()
        real, asked = self.site.answer, []

        def answer(method, url, login, body):
            if url.path.endswith("/agent-helper.yml/runs"):
                asked.append(1)
                if len(asked) > 2:
                    return 502, None
            return real(method, url, login, body)
        self.site.answer = answer
        ran = self.site.setup("--check")
        self.assertEqual(ran.code, 0, ran.text)
        self.assertIn("as far as it can be known now.\nWhether GitHub started a run by the schedule could not be read: ", ran.text)
        self.assertNotIn("no run by the schedule", ran.text)

    def test_one_that_github_skipped_with_another_workflow_file(self):
        self.on()
        at = time.time() - 3600
        run = self.actions.add("schedule", at=at, states=(), conclusion="skipped")
        self.actions.commits.insert(0, ("e" * 40, WORKFLOW + "# older\n"))
        run["head_sha"] = "e" * 40
        ran = self.site.setup("--check")
        self.assertEqual(ran.code, 0, ran.text)
        self.assertIn(f"as far as it can be known now.\nThe last run by the schedule: {self.utc(at)}. GitHub skipped it: {self.actions.link(run)}\n{DUE}Look again after ", ran.text)

    def test_one_behind_a_hundred_others(self):
        self.on(ago=5 * DAY)
        run = self.actions.add("schedule", at=time.time() - 3600, states=())
        for _ in range(100):
            self.actions.add(at=time.time() - 1800, states=())
        self.assertIn(f"It ended green: {self.actions.link(run)}\n", self.words())

    def test_a_workflow_that_cannot_start_is_not_waited_for(self):
        for change in (lambda: self.actions.change(None), lambda: setattr(self.actions, "state", "disabled_manually"), lambda: self.actions.change(WORKFLOW.replace("'helper'", "'other'"))):
            self.on(ago=21 * DAY)
            change()
            ran = self.site.setup("--check")
            self.not_ready(ran, "\nAGENTS_ON names helper, and that stays so.\nNext: ")
            self.assertNotRegex(ran.text, "is to run|[Ll]ook again|is missing|The schedule is on")

    def test_weeks_later(self):
        """On for three weeks: none ever came, or they stopped."""
        for ran_ago, says in ((None, "GitHub shows no run by the schedule since"), (20 * DAY, "The last run by the schedule: ")):
            with self.subTest(ran_ago=ran_ago):
                self.on(ago=21 * DAY)
                if ran_ago:
                    self.actions.add("schedule", at=time.time() - ran_ago, states=(), used={"claude": 1, "github-app": 1, "zulip": 1})
                ran = self.site.setup("--check")
                self.assertEqual(ran.code, 0, ran.text)
                self.assertIn(f"\nAll that this command sets is right, but a run by the schedule is missing.\n{says}", ran.text)
                self.assertRegex(ran.text, "A run is missing since 20[0-9-]{8} 12:40 UTC: one was due then, and GitHub shows none since.")
                self.assertNotRegex(ran.text, "Look again after|Nothing is left|as far as|was changed after")

    def test_the_file_may_have_had_other_times_when_the_run_was_due(self):
        """It was edited, and the agent tested again after that. Then no run is flatly called missing."""
        for old in ("0 6 * * 1", "17 3 * * *"):
            with self.subTest(old=old):
                self.on(ago=21 * DAY)
                self.actions.commits.insert(0, ("e" * 40, WORKFLOW.replace("40 12 * * *", old)))
                run = self.actions.add("schedule", at=time.time() - 5 * DAY, states=(), commit="e" * 40)
                self.actions.add(at=time.time() - 1200, states=())
                (self.site.key.parent / "test.json").write_text(json.dumps({"repository": 5150, "run": self.actions.runs[-1]["id"]}))
                ran = self.site.setup("--check")
                self.assertEqual(ran.code, 0, ran.text)
                self.assertRegex(ran.text, rf"as far as it can be known now\.\nThe last run by the schedule: {UTC}\. It ended green: {self.actions.link(run)}\n{re.escape(DUE)}"
                                 rf"If \.github/workflows/agent-helper\.yml was changed after {UTC}, look again 12 hours after its next time, with --check\. If it was not, a run is missing: one was due then")
                self.assertNotIn("A run is missing", ran.text)
                self.assertNotIn("schedule is missing", ran.text)

    def test_stopped_for_weeks_and_tested_again_after_that(self):
        """From the start of that test on, the times are known. So a run is missing since the first one after it."""
        for edited in (True, False):
            with self.subTest(edited=edited):
                self.on(ago=25 * DAY)
                if edited:
                    self.actions.commits.insert(0, ("e" * 40, WORKFLOW.replace("40 12 * * *", "0 6 * * 1")))
                self.actions.add("schedule", at=time.time() - 23 * DAY, states=(), commit="e" * 40 if edited else None)
                tested = time.time() - 20 * DAY
                run = self.actions.add(at=tested, states=(), used={"claude": 1, "github-app": 1, "zulip": 1})
                (self.site.key.parent / "test.json").write_text(json.dumps({"repository": 5150, "run": run["id"]}))
                ran = self.site.setup("--check")
                self.assertEqual(ran.code, 0, ran.text)
                since = next(at for at in range(int(tested) + 1, int(tested) + DAY + 1) if at % DAY == (12 * 60 + 40) * 60)
                self.assertIn("\nAll that this command sets is right, but a run by the schedule is missing.\nThe last run by the schedule: ", ran.text)
                self.assertIn(f"\n{DUE}A run is missing since {self.utc(since)}: one was due then, and GitHub shows none since.", ran.text)
                self.assertNotIn("was changed after", ran.text)

    def test_what_is_said_as_time_goes_by(self):
        def at(text):
            return calendar.timegm(time.strptime(text, "%Y-%m-%d %H:%M"))
        daily, two, weekly, berlin = "40 12 * * *", "0 18 * * *'\ncron: '0 6 * * *", "0 6 * * 1", "40 12 * * *'\ntimezone: 'Europe/Berlin"
        for cron, since, last, now, wanted in (
                (daily, "2026-12-01 01:00", None, "2026-12-01 01:01", "Look again after 2026-12-02 00:40 UTC"),
                (daily, "2026-12-01 01:00", None, "2026-12-02 00:40", "Look again after 2026-12-02 00:40 UTC"),
                (daily, "2026-12-01 01:00", None, "2026-12-02 00:41", "A run is missing since 2026-12-01 12:40 UTC"),
                (daily, "2026-12-01 01:00", None, "2026-12-22 01:00", "A run is missing since 2026-12-01 12:40 UTC"),
                (daily, "2026-12-01 12:40", None, "2026-12-02 12:00", "Look again after 2026-12-03 00:40 UTC"),  # that time was over
                (daily, "2026-12-01 01:00", "2026-12-01 20:00", "2026-12-02 23:00", "Nothing is left"),  # it came late, and so may the next
                (daily, "2026-12-01 01:00", "2026-12-01 20:00", "2026-12-03 00:41", "A run is missing since 2026-12-02 12:40 UTC"),
                (daily, "2026-12-01 01:00", "2026-12-02 13:00", "2026-12-22 01:00", "A run is missing since 2026-12-03 12:40 UTC"),
                (daily, "2026-12-10 01:00", "2026-12-02 13:00", "2026-12-10 01:01", "Look again after 2026-12-11 00:40 UTC"),  # the list was changed since
                (two, "2026-12-01 07:00", None, "2026-12-02 05:00", "Look again after 2026-12-02 06:00 UTC"),
                (two, "2026-12-01 07:00", None, "2026-12-02 06:01", "A run is missing since 2026-12-01 18:00 UTC"),
                (weekly, "2026-12-01 01:00", None, "2026-12-01 01:01", None), (weekly, "2026-12-01 01:00", None, "2026-12-22 01:00", None),
                (weekly, "2026-12-01 01:00", "2026-12-07 08:00", "2026-12-22 01:00", None), (berlin, "2026-12-01 01:00", None, "2026-12-22 01:00", None)):
            with self.subTest(cron=cron, since=since, last=last, now=now):
                its = runs.Runs(types.SimpleNamespace(name="example/product"), "helper", 1, None, None, "")
                its.read_times(f"cron: '{cron}'\n")
                its.last, its.outcome = runs.Run(6, 6, "workflow_dispatch", "completed", "success", at(since), at(since), "a" * 40, 1, True), runs.Outcome("x")
                rows = [runs.Run(7, 7, "schedule", "completed", "success", at(last), at(last), "a" * 40, 1, True)] if last else []
                with mock.patch.object(its, "newest", return_value=(rows, at(now))):
                    says = "\n".join([(told := its.by_schedule(at(since)))[0], *told[1]])
                self.assertEqual([w for w in ("Look again after", "A run is missing since", "Nothing is left", "If none of the times after") if w in says],
                                 [next((w for w in ("Look again after", "A run is missing since", "Nothing is left") if wanted and wanted.startswith(w)), "If none of the times after")])
                self.assertIn(wanted or f"If none of the times after {last or since} UTC is more than 12 hours past, look again once one is, with --check. Otherwise a run is missing.", says)


class TheReplacedKeys(Ready):
    """Versions of the app's key: what is there now, and what must be left."""
    KEY = "the key in use"

    def versions(self, *states):
        """Each a value, or (state, value). KEY is the one on this machine. The last is the newest."""
        key, rows = self.site.key.read_bytes(), []
        for value in states:
            state, value = value if isinstance(value, tuple) else ("enabled", value)
            rows.append((state, key if value == self.KEY else value))
        self.google.empty(APP)
        for n, (state, value) in enumerate(rows):
            self.google.put(APP, value, state, ago=DAY - n)

    def states(self):
        return [state for state, _ in self.google.versions(APP)]

    def test_all_that_hold_another_key_and_no_other(self):
        for before, after in (((b"old", self.KEY), ["destroyed", "enabled"]), ((self.KEY, b"old", self.KEY), ["enabled", "destroyed", "enabled"]), ((self.KEY,), ["enabled"]),
                              ((b"a", ("destroyed", b""), b"b", b"", self.KEY), ["destroyed"] * 4 + ["enabled"]), ((self.KEY, self.KEY), ["enabled"] * 2)):
            for says in ("yes", "no"):
                with self.subTest(before=before, says=says):
                    self.untested()
                    self.versions(*before)
                    ran = self.site.setup(says=says)
                    self.assertEqual((self.states(), ran.code), (after, 0 if says == "yes" else 1), ran.text)
                    gone = [n for n, (a, b) in enumerate(zip(before, after), 1) if b == "destroyed" and not isinstance(a, tuple)]
                    first = ran.text.split("Press Enter")[0]
                    self.assertEqual(f"are destroyed, which nobody can undo: version {', '.join(map(str, gone))}. The one that the test used stays." in first, bool(gone))
                    for n in gone:
                        self.assertIn(f"Version {n} of {APP} is destroyed.", ran.text)
                    self.assertIn(f"ok        no version of {APP} is left that was replaced", ran.text.split("The state now:")[1])

    def test_the_one_that_this_run_replaces(self):
        self.versions(b"the old one")
        ran = self.site.setup(says="no")
        self.assertIn("are destroyed, which nobody can undo: each one that is there now, if there is any, and holds another key", ran.text.split("Press Enter")[0])
        self.assertEqual(self.states(), ["destroyed", "enabled"])
        self.assertEqual(self.google.versions(APP)[1][1], self.site.key.read_bytes())

    def test_nothing_before_a_test_has_passed(self):
        for change in ({"conclusion": "failure", "reason": "crash: x"}, {"answer": ""}, {"conclusion": "cancelled"}):
            self.untested()
            self.versions(b"old", self.KEY)
            self.actions.next = change
            self.failed(self.site.setup())
            self.assertEqual(self.states(), ["enabled", "enabled"])

    def test_nothing_if_one_cannot_be_read(self):
        for change, says in ((lambda: self.versions(b"old", ("disabled", b"x"), self.KEY), f"version 2 of {APP} is disabled, so it cannot be compared"),
                             (lambda: self.google.set(fails={f"access 2 --secret {APP}": "INTERNAL"}), "gcloud gave no usable answer"),
                             (lambda: self.google.set(fails={f"access 2 --secret {APP}": "PERMISSION_DENIED"}), "Google refuses it")):
            with self.subTest(says=says):
                self.untested()
                self.versions(b"old", b"older", self.KEY)
                change()
                ran = self.site.setup()
                self.not_ready(ran, says, "The schedule is on: helper is to run every day", "One thing is left: a replaced key.")
                self.assertEqual(destroys(self.google.calls()), [])
                self.assertEqual(names(self.actions), ["helper"])

    def test_the_line_for_a_disabled_one_is_right(self):
        self.versions(b"old", ("disabled", b"x"), self.KEY)
        ran = self.site.setup()
        line = re.search(r"^ +(gcloud .* destroy .*)$", ran.text, re.M)[1]
        self.assertEqual(line, f"gcloud secrets versions destroy 2 --secret={APP} --project example-agents")
        subprocess.run(["sh", "-c", line], env=self.site.environment(), check=True, capture_output=True)
        self.right(self.site.setup())
        self.assertEqual((self.states(), len(self.actions.starts)), (["destroyed", "destroyed", "enabled"], 1))

    def test_google_refuses(self):
        for words in ("PERMISSION_DENIED: no", "INTERNAL"):
            self.untested()
            self.versions(b"old", self.KEY)
            self.google.set(fails={"versions destroy": words})
            ran = self.site.setup()
            self.not_ready(ran, "Version 1 was not destroyed: ", f"\n      gcloud secrets versions destroy 1 --secret={APP} --project example-agents\n", "The schedule is on: helper is to run",
                           "with --check: GitHub can start a schedule many hours late.\nOne thing is left: a replaced key.")
            self.assertEqual("Have person@example.com given the role Secret Manager Admin" in ran.text, "DENIED" in words)
            self.google.set(fails={})
            self.right(self.site.setup())
            self.assertEqual((self.states(), len(self.actions.starts)), (["destroyed", "enabled"], 1))

    def test_a_newer_version_that_comes_while_he_thinks(self):
        """Then nobody knows which one the next run gets, and the test says nothing about it."""
        self.versions(b"old", self.KEY)
        key = self.site.key.read_bytes()
        for value in (key, b"somebody else's"):
            ran = self.site.setup(says=None, stop_when=lambda value=value: QUESTION in self.site.printed and (self.google.put(APP, value, ago=-60) or True), typed=b"no\n")
            self.assertIn("othing was destroyed: ", ran.text)
            self.assertEqual(destroys(self.google.calls()), [])
            self.assertEqual(self.states()[0], "enabled")
            self.untested()
            self.versions(b"old", self.KEY)

    def test_the_stores_script_never_destroys_the_newest(self):
        self.versions(b"old", self.KEY)
        env = self.site.environment(STORE_AGENT="helper", STORE_SETTINGS=json.dumps({"project": "example-agents", "provider": "projects/1/locations/global/workloadIdentityPools/a/providers/b"}))
        for version, code in (("2", 1), ("3", 1), ("0", 1), ("latest", 1), ("1", 0)):
            ran = subprocess.run([str(self.site.scripts / "stores/gcp"), "person", "destroy", APP, version], env=env, capture_output=True, timeout=60)
            self.assertEqual(ran.returncode, code, version)
        self.assertEqual(self.states(), ["destroyed", "enabled"])


STOPS = """

if sys.argv[0].endswith("/agent"):
    _run, _at, _begun = run, 0, False

    def run(command, *args, **more):
        global _at
        _at += bool(_begun)
        here = _begun and _at == {number}
        if _begun:
            print(_at, file=open({count!r}, "w"))
        if here and {when!r} == "before":
            os.kill(os.getpid(), {sent})
        if here and {when!r} == "during":
            threading.Timer(0.06, os.kill, (os.getpid(), {sent})).start()
        found = _run(command, *args, **more)
        if here and {when!r} == "after":
            os.kill(os.getpid(), {sent})
        return found
"""


class AStopAnywhere(Ready):
    """Before, in and after every single program that the command starts from the test on, so also between any
    two things that it writes. The next command finishes: with one test in all, the schedule on, the other name
    in the list, and the replaced version destroyed and no other."""

    def site_with_all_to_do(self):
        from github_site import Site
        site = Site()
        site.give_it_everything()
        site.finished()
        site.google.empty(APP)
        key = site.key.read_bytes()
        for n, value in enumerate((key, b"old", key)):
            site.google.put(APP, value, ago=DAY - n)
        site.actions.runs, site.actions.variables = [], {"AGENTS_ON": '["other"]'}
        return site

    def stopped(self, number, when, sent):
        """Why it went wrong, or how many programs there were."""
        site = self.site_with_all_to_do()
        count = site.folder / "count"
        try:
            at = site.scripts / "lib/programs.py"
            good = at.read_text()
            at.write_text(good.replace("import signal\n", "import signal\nimport sys\nimport threading\n", 1) + STOPS.format(number=number, count=str(count), when=when, sent=int(sent)))
            agent = site.scripts / "agent"
            text = agent.read_text()
            assert text.count("            its.alone()\n") == 1
            agent.write_text(text.replace("            its.alone()\n", "            programs._begun = True\n            its.alone()\n"))
            first = site.setup()
            at.write_text(good)
            agent.write_text(text)
            if number and first.code == 0:
                return "it was not stopped" if when != "after" and when != "during" else int(count.read_text())
            if number and sent != signal.SIGKILL and ("Next: " not in first.text or first.code != 2):
                return f"it ended with {first.code}:\n{first.text}"
            last = site.setup()
            found = (last.code, len(site.actions.starts), names(site.actions), [state for state, _ in site.google.versions(APP)])
            if found != (0, 1, ["other", "helper"], ["enabled", "destroyed", "enabled"]):
                return f"{found}\n{first.text}\n=======\n{last.text}"
            return int(count.read_text())
        finally:
            site.close()

    def test_at_every_step(self):
        steps = self.stopped(0, "before", signal.SIGINT)
        self.assertIsInstance(steps, int, steps)
        self.assertGreater(steps, 15)
        with concurrent.futures.ThreadPoolExecutor(3) as pool:
            went = {(number, when, sent.name): pool.submit(self.stopped, number, when, sent) for number in range(1, steps + 1)
                    for when, sent in (("before", signal.SIGKILL), ("during", signal.SIGHUP), ("after", signal.SIGINT))}
        for how, future in went.items():
            with self.subTest(how=how):
                self.assertIsInstance(future.result(), int, future.result())


if __name__ == "__main__":
    unittest.main()
