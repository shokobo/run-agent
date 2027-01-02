"""What the action promises, run as GitHub's runner runs action.yml (runner.py), with no real key.
`prepare` is the real one, against the stand-ins for Google and GitHub of tests/prepare. A few lines of
shell take the place of `run-container`; tests/container/test_whole_action.py has the real one.
"""
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "prepare")]
sys.dont_write_bytecode = True
from runner import Job, read_outputs, yaml  # noqa: E402
from standins import ROOT, World  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts/lib"))
import runs  # noqa: E402

ACTION, NEWER = "a" * 40, "b" * 40
# Each does harm in a shell, in a workflow's command, in an expression, or to a file of outputs.
TEXTS = ["it's \"quoted\"", "$(touch canary)", "`touch canary`", "x; touch canary", "x\ntouch canary\n", "'; touch canary; '", "\"; touch canary; \"",
         "${{ github.token }}", "x\nstate=answered\nresult=github_workflow_artifact\n", "::add-mask::x\n::error::y", "##[error]z", "| a | `b` | <b>",
         "a<<EOF\nb\nEOF", "%0Astate=answered", "-rf /", "\\", "*"]


class Case(unittest.TestCase):
    maxDiff = None
    MAY_KEEP_THE_ANSWER = ("unsaved work",)

    def setUp(self):
        self.world = w = World()
        self.addCleanup(w.close)
        shutil.copytree(ROOT / "action", w.folder / "action", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(ROOT / "action.yml", w.folder)
        w.commits["v1"] = ACTION
        self.memory = Path(tempfile.mkdtemp(prefix="run-agent-test-", dir="/dev/shm"))
        self.addCleanup(shutil.rmtree, self.memory, ignore_errors=True)
        self.workspace = w.folder / "workspace"
        (self.workspace / ".agents").mkdir(parents=True)
        (self.workspace / ".agents/config.yml").write_text(w.CONFIG)
        w.command()
        self.environment = {**w.env, "HOME": os.environ["HOME"], "AGENT_JOB_DIR": str(self.memory)}

    def job(self, environment=None, prepare_job=lambda job: None, cancel=lambda at: False, ref="v1", **inputs):
        env = {k: v for k, v in {**self.environment, **(environment or {})}.items() if v is not None}
        inputs = {"agent": "helper", "task": "Daily check", **{k.replace("_", "-"): v for k, v in inputs.items()}}
        job = Job(self.world.folder, self.workspace, env, inputs, self.world.job, ref, cancel)
        self.addCleanup(job.close)
        prepare_job(job)
        job.run()
        self.said, self.shown = job.log.read_text(), job.summary.read_text()
        self.holds_always(job)
        return job

    def holds_always(self, job):
        """However it ended: nothing is left, nothing was run, one state, and no secret or answer is said."""
        self.assertEqual(list(self.memory.iterdir()), [])
        self.nothing_runs()
        self.assertEqual([str(p) for p in self.world.folder.rglob("canary")], [])
        self.assertEqual(job.ran[-1], "end")
        state, reason = job.outputs["state"], job.outputs["reason"]
        if state == "answered":
            agent = job.inputs["agent"]
            self.assertEqual((job.conclusion, reason), ("success", ""), self.said)
            self.assertIn(list(job.artifacts), ([f"answer-{agent}"], [f"answer-{agent}", f"files-{agent}"]))
        else:
            self.assertEqual(state, "failed", self.said)
            self.assertIn(job.conclusion, ("failure", "cancelled"))
            self.assertIn(reason, ("no key", "no plugin", "usage limit", "time limit", "crash", "ended without an answer", "unsaved work", "cancelled"))
            self.assertIn(f"| Reason | `{reason}` |", self.shown)
            self.assertIn(list(job.artifacts), ([], [f"answer-{job.inputs['agent']}"]) if reason in self.MAY_KEEP_THE_ANSWER else ([],))
        for kind, name in (("Answer", "answer"), ("Files", "files")):
            name = f"{name}-{job.inputs['agent']}"
            self.assertEqual(f"| {kind} | the artifact `{name}` of this run |" in self.shown, name in job.artifacts)
        self.assertIn(f"| State | `{state}` |", self.shown)
        self.assertRegex(self.shown, r"\A### Agent [a-z(][^\n]*\n\n\| \| \|\n\|---\|---\|\n(\| [A-Z][a-z ]+ \| [^|\n]+ \|\n)+\n\Z")
        for secret in self.world.secrets():
            for text in (self.said, self.shown, job.echo):
                self.assertNotIn(secret, text)
            self.assertNotIn(secret.encode(), self.world.seen_by("arguments"))

    @contextlib.contextmanager
    def tells_why(self):
        """Prints a failure at once, with what was going on: unittest does so only when all tests are done, and
        a run of them that is ended before says nothing."""
        began = time.monotonic()
        try:
            yield
        except BaseException as e:
            running = subprocess.run(["ps", "-eo", "pid,ppid,stat,etimes,wchan:20,args"], capture_output=True, text=True).stdout.splitlines()
            print(f"\n{self.id()} failed after {time.monotonic() - began:.1f} s, load {os.getloadavg()}: {type(e).__name__}: {e}", getattr(self, "said", ""),
                  *(line for line in running if str(self.world.folder) in line), sep="\n", file=sys.stderr, flush=True)
            raise

    def nothing_runs(self):
        """Only this test's programs have its folder in their command line. `keeper` needs a moment to see that
        its work is done."""
        until, left = time.monotonic() + 3, True
        while left:
            left = subprocess.run(["pgrep", "-af", str(self.world.folder)], capture_output=True, text=True).stdout
            self.assertLess(time.monotonic(), until, left)
            time.sleep(0.02)

    def failed(self, job, reason, says=""):
        self.assertEqual((job.outputs, job.conclusion), ({"state": "failed", "reason": reason}, "failure"), self.said)
        self.assertIn(says, self.shown)
        self.assertIn(says, self.said)


class Shell(Case):
    """With a few lines of shell for `run-container`. They find its arguments by name, such as $out."""

    ANSWER = 'printf "The answer is forty-two.\\n" >"$out/answer.md"'

    def setUp(self):
        super().setUp()
        self.how(self.ANSWER)

    def how(self, lines):
        (self.world.scripts / "run-container").write_text(f"""#!/bin/bash
printf '%s\\n' "$@" >{self.world.folder}/arguments
env >{self.world.folder}/environment
while [ $# -gt 0 ]; do name=${{1#--}}; declare "${{name//-/_}}=$2"; shift 2; done
{lines}
""")

    def quick_prepare(self):
        """In place of the real one, where only what comes after it counts."""
        (self.world.scripts / "prepare").write_text("""#!/bin/bash
while [ $# -gt 0 ]; do name=${1#--}; declare "${name//-/_}=$2"; shift 2; done
mkdir -p "$container"/{keys,values,plugins/common,plugins/helper} "$outside"
printf %s "$AGENT_TASK" >"$container/task"
printf 'image=shokobo-agent\nresult=github_workflow_artifact\nmarketplace=%040d\nversions=claude 3, github-app 12\n' 1
""")

    def called(self):
        lines = (self.world.folder / "arguments").read_text().splitlines()
        return list(zip(lines[::2], lines[1::2]))

    def ends(self, reason, code, detail="as it says", said=""):
        self.how(f"""printf '%s\\n' "{reason}" "{detail}" {f'"It said: {said}"' if said else ''} >"$out/reason"; exit {code}""")


class Answered(Shell):
    def test_one_line_runs_an_agent_and_keeps_its_answer(self):
        w = self.world
        job = self.job()
        self.assertEqual(job.outputs, {"state": "answered", "reason": ""}, self.said)
        self.assertEqual(job.artifacts, {"answer-helper": {"answer.md": b"The answer is forty-two.\n"}})
        self.assertEqual(self.shown, "### Agent helper\n\n| | |\n|---|---|\n| State | `answered` |\n"
                         f"| Answer | the artifact `answer-helper` of this run |\n| Commit of the action | `{ACTION}` |\n"
                         f"| Commit of the marketplace | `{w.git('rev-parse', 'main')}` |\n\n")
        for text in (self.said, self.shown, job.echo):
            self.assertNotIn("forty-two", text)

    def test_it_says_which_versions_of_its_keys_it_used(self):
        """For `agent setup`, which counts a run only if it used the newest ones, and which reads this line itself."""
        w = self.world
        w.key_versions = {"agent-helper-claude": 12, "agent-helper-github-app": 3}
        self.job()
        said = re.findall(r"::notice::(.*)", self.said)
        self.assertEqual(said, ["Agent helper used these versions of its keys: chat 1, claude 12, github-app 3, zulip 1"], self.said)
        found = runs.Runs.versions_used(SimpleNamespace(agent="helper", notes=lambda run, level: said), None)
        self.assertEqual(found, {"chat": 1, "claude": 12, "github-app": 3, "zulip": 1})
        self.ends("crash", 1)
        self.job()
        self.assertNotIn("::notice::", self.said)

    def test_what_the_container_is_started_with(self):
        w = self.world
        self.how(f'cat "$task" >{w.folder}/task; ls "$keys" "$renew" "$values" >{w.folder}/listed; {self.ANSWER}')
        self.job(task="Daily check", time_limit="30")
        called, folder = self.called(), None
        for name, value in called:
            if name == "--keys":
                folder = value.removesuffix("/container/keys")
        self.assertRegex(folder, f"^{self.memory}/run-agent-[0-9a-f]{{16}}$")
        limit = dict(called)["--time-limit"]
        self.assertTrue(1700 < int(limit) <= 1800, limit)
        self.assertEqual(called, [
            ("--task", f"{folder}/container/task"), ("--agent", "helper:helper"), ("--plugin", f"{folder}/container/plugins/common"),
            ("--plugin", f"{folder}/container/plugins/helper"), ("--checkout", str(self.workspace)), ("--keys", f"{folder}/container/keys"),
            ("--renew", f"{folder}/outside"), ("--values", f"{folder}/container/values"), ("--time-limit", limit), ("--out", f"{folder}/answer")])
        self.assertEqual((w.folder / "task").read_text(), "Daily check")
        listed = (w.folder / "listed").read_text().split()
        for name in ("claude", "github_app", "github-app", "login", "renew", "PRODUCT_CHANNEL"):
            self.assertIn(name, listed)
        environment = (w.folder / "environment").read_text()
        self.assertIn(f"ACTIONS_ID_TOKEN_REQUEST_TOKEN={w.ask}\n", environment)
        self.assertIn("ACTIONS_ID_TOKEN_REQUEST_URL=", environment)
        self.assertNotIn(w.job, environment)

    def test_an_agent_without_values_or_an_app(self):
        w = self.world
        (self.workspace / ".agents/config.yml").write_text(w.CONFIG.split("settings:")[0])
        w.write_market(agent_json={"identities": {}, "secrets": ["claude"]})
        self.assertEqual(self.job().outputs["state"], "answered")
        self.assertNotIn("--values", dict(self.called()))
        self.assertEqual([p for _, p, _ in w.requests if p.startswith("/apps/")], [])

    def test_the_app_is_looked_up_once_with_the_runs_own_login(self):
        self.job()
        self.assertEqual([(p, login) for _, p, login in self.world.requests if p.startswith("/apps/")], [("/apps/example-helper", self.world.job)])

    def test_the_commit_of_the_action(self):
        w = self.world
        for ref, shown in (("v1", ACTION), (NEWER, NEWER), ("v9", "not known"), ("", "not known"), ("$(touch canary)", "not known"), ("../../x", "not known")):
            with self.subTest(ref=ref):
                w.requests.clear()
                self.assertEqual(self.job(ref=ref).outputs["state"], "answered", self.said)
                self.assertIn(f"| Commit of the action | `{shown}` |", self.shown)
                if ref == NEWER:
                    self.assertFalse([p for _, p, _ in w.requests if "/commits/" in p])
        w.commits["v1"] = "x\n| y |"
        self.job()
        self.assertIn("| Commit of the action | `not known` |", self.shown)


class HandsOverFiles(Shell):
    """An agent whose definition has `"files": true`."""

    MAY_KEEP_THE_ANSWER = ("unsaved work", "crash", "cancelled")  # it is kept first, and the files may fail after that
    GIVEN = {"report.md": b"# Unique words\n", "data.bin": bytes(range(256))}

    def setUp(self):
        super().setUp()
        self.world.write_market(agent_json={"files": True})
        source = self.world.folder / "given"
        source.mkdir()
        for name, data in self.GIVEN.items():
            (source / name).write_bytes(data)
        self.PUTS = f'cp {source}/* "$files/"'

    def test_they_are_an_artifact_of_their_own(self):
        self.how(f"{self.PUTS}; {self.ANSWER}")
        job = self.job()
        self.assertEqual(job.outputs, {"state": "answered", "reason": ""}, self.said)
        self.assertEqual(job.artifacts, {"answer-helper": {"answer.md": b"The answer is forty-two.\n"}, "files-helper": self.GIVEN})
        self.assertIn("| Files | the artifact `files-helper` of this run |\n", self.shown)
        for text in (self.said, self.shown, job.echo):
            for word in ("Unique words", "report.md", "data.bin"):
                self.assertNotIn(word, text)

    def test_none_was_left(self):
        self.assertEqual(list(self.job().artifacts), ["answer-helper"])
        self.assertIn("--files", dict(self.called()))

    def test_an_agent_that_does_not_ask(self):
        for asks in ({}, {"files": False}):
            self.world.write_market(agent_json=asks)
            self.assertEqual(list(self.job().artifacts), ["answer-helper"])
            self.assertNotIn("--files", dict(self.called()))

    def test_after_any_other_end_there_is_none(self):
        """Whatever run-container has written by then."""
        for reason, code in (("usage limit", 12), ("time limit", 13), ("crash", 14), ("unsaved work", 16)):
            with self.subTest(reason):
                self.ends(reason, code)
                script = self.world.scripts / "run-container"
                script.write_text(script.read_text().replace("printf '%s\\n' \"" + reason, f"{self.PUTS}; {self.ANSWER}; printf '%s\\n' \"{reason}"))
                job = self.job()
                self.failed(job, reason)
                self.assertNotIn("files-helper", job.artifacts)

    def test_they_cannot_be_kept(self):
        self.how(f"{self.PUTS}; {self.ANSWER}")
        for done in (False, {"artifact-id": ""}):
            with self.subTest(done=done):
                def only_the_answer(job, done=done):
                    job.upload = lambda given: job.keep(given) if given["name"].startswith("answer-") else done
                job = self.job(prepare_job=only_the_answer)
                self.failed(job, "crash", "the agent answered, but the files it handed over could not be kept")
                self.assertEqual(list(job.artifacts), ["answer-helper"])

    def test_the_answer_cannot_be_kept(self):
        self.how(f"{self.PUTS}; {self.ANSWER}")
        job = self.job(prepare_job=lambda job: setattr(job, "upload", lambda given: given["name"].startswith("files-") and job.keep(given)))
        self.failed(job, "crash", "its answer could not be kept")
        self.assertEqual(job.artifacts, {})

    def test_cancelled_before_they_are_kept(self):
        self.how(f"{self.PUTS}; {self.ANSWER}")
        for when in ("before", "in"):
            with self.subTest(when):
                job = self.job(cancel=lambda at, w=when: at == (w, "keep-files"))
                self.assertEqual((job.outputs, list(job.artifacts)), ({"state": "failed", "reason": "cancelled"}, ["answer-helper"]), self.said)


class TheProductsOwn(Shell):
    """An agent whose plugin is `.agents/<agent>/` in what the job has checked out."""

    def setUp(self):
        super().setUp()
        w, self.own = self.world, self.workspace / ".agents/helper"
        shutil.copytree(w.market / "plugins/helper", self.own, symlinks=True)
        shutil.copytree(w.market / "skills", self.workspace / "skills")
        w.git("rm", "-r", "--quiet", "plugins/helper")
        w.commit()

    def test_one_line_runs_it_too(self):
        w = self.world
        self.how(f'cp -r "$(dirname "$keys")/plugins" {w.folder}/given; {self.ANSWER}')
        (self.own / "agents/helper.md").write_text("You are the product's own.\n")
        job = self.job()
        self.assertEqual(job.outputs, {"state": "answered", "reason": ""}, self.said)
        self.assertEqual(job.artifacts, {"answer-helper": {"answer.md": b"The answer is forty-two.\n"}})
        self.assertEqual(self.shown, "### Agent helper\n\n| | |\n|---|---|\n| State | `answered` |\n"
                         f"| Answer | the artifact `answer-helper` of this run |\n| Commit of the action | `{ACTION}` |\n"
                         f"| Commit of the marketplace | `{w.git('rev-parse', 'main')}` |\n"
                         f"| Commit of the plugin in this repository | `{job.started_on}` |\n\n")
        self.assertEqual((w.folder / "given/helper/agents/helper.md").read_text(), "You are the product's own.\n")
        self.assertEqual((w.folder / "given/common/agents/common.md").read_text(), "You are common.\n")
        self.assertIn(("--agent", "helper:helper"), self.called())

    def test_in_both_places_or_in_neither(self):
        self.world.write_market()
        self.failed(self.job(), "no plugin", "in both the marketplace and .agents/helper/")
        self.world.git("rm", "-r", "--quiet", "plugins/helper")
        self.world.commit()
        shutil.rmtree(self.own)
        self.failed(self.job(), "no plugin", "in neither the marketplace nor .agents/helper/")
        self.assertFalse((self.world.folder / "arguments").exists())

    def test_no_other_image(self):
        (self.own / "agent.json").write_text(json.dumps(self.world.agent_json | {"image": "web"}))
        (self.workspace / ".agents/images/web").mkdir(parents=True)
        (self.workspace / ".agents/images/web/Dockerfile").write_text("ARG BASE\nFROM $BASE\n")
        self.failed(self.job(), "no plugin", "the agent's image is web")
        self.assertFalse((self.world.folder / "arguments").exists())


class OneReason(Shell):
    def test_each_that_the_container_names(self):
        for reason, code in (("no key", 10), ("no plugin", 11), ("usage limit", 12), ("time limit", 13), ("crash", 14), ("ended without an answer", 15)):
            with self.subTest(reason), self.tells_why():
                self.ends(reason, code, "it's so; (really)", said="Resets at 3pm, unique words")
                job = self.job()
                self.failed(job, reason, "it's so; (really)")
                self.assertIn("| Last error | `Resets at 3pm, unique words` |", self.shown)
                self.assertNotIn("unique words", self.said + job.echo)
                self.assertIn(self.world.git("rev-parse", "main"), self.shown)

    def test_the_container_ends_without_naming_one(self):
        self.quick_prepare()
        for lines, reason, says in (("exit 2", "crash", "the log says why"), ("exit 7", "crash", "exit code 7"), ("kill -9 $$", "crash", "exit code -9"),
                                    ("exit 0", "ended without an answer", ""), (': >"$out/answer.md"', "ended without an answer", ""),
                                    ('echo " " >"$out/answer.md"', "ended without an answer", ""), ('echo "all is well" >"$out/reason"; exit 14', "crash", "exit code 14"),
                                    ('printf "answered\\nx\\n" >"$out/reason"; exit 14', "crash", "exit code 14"), ('printf "\\377\\n" >"$out/reason"; exit 14', "crash", ""),
                                    (f'{self.ANSWER}; exit 3', "crash", "exit code 3")):
            with self.subTest(lines):
                self.how(lines)
                self.failed(self.job(), reason, says)

    LOST = "the agent left 1 changed or new file and 2 commits that the remote does not have"

    def loses(self, code=16):
        """Lines for `how`: an answer, and work that is lost."""
        return f"""{self.ANSWER}; printf '%s\\n' "unsaved work" "{self.LOST}" >"$out/reason"; exit {code}"""

    def test_work_that_is_lost_fails_the_run_and_its_answer_is_kept(self):
        self.how(self.loses())
        job = self.job()
        self.failed(job, "unsaved work", self.LOST)
        self.assertEqual(job.artifacts, {"answer-helper": {"answer.md": b"The answer is forty-two.\n"}})
        self.assertIn(f"::error::Agent helper failed: unsaved work: {self.LOST} (its answer is the artifact answer-helper of this run)\n", self.said)
        self.assertNotIn("::notice::", self.said)
        for text in (self.said, self.shown, job.echo):
            self.assertNotIn("forty-two", text)

    def test_work_that_is_lost_and_an_answer_that_is_not_kept(self):
        self.quick_prepare()
        self.how(self.loses())
        job = self.job(prepare_job=lambda job: setattr(job, "upload", lambda given: False))
        self.failed(job, "unsaved work", f"{self.LOST}; and its answer could not be kept")
        self.assertEqual(job.artifacts, {})
        self.how(self.loses().replace(self.ANSWER, "true"))
        self.failed(self.job(), "unsaved work", f"{self.LOST}; and its answer could not be kept")

    def test_what_prepare_says(self):
        w = self.world
        w.keys["agent-helper-chat"] = b""
        self.failed(self.job(), "no key", "the key agent-helper-chat is empty")
        self.failed(self.job(environment={"ACTIONS_ID_TOKEN_REQUEST_URL": None}), "no key", "id-token: write")
        self.failed(self.job(agent="missing"), "no key")
        (self.workspace / ".agents/config.yml").unlink()
        self.failed(self.job(), "no plugin", ".agents/config.yml: it cannot be read")
        self.assertFalse((w.folder / "arguments").exists())

    def test_prepare_itself_breaks(self):
        for lines, says in (("exit 1", "exit code 1"), ("kill -9 $$", "exit code -9"), ("echo reason=sunshine; exit 1", "exit code 1"), ("exit 0", "KeyError")):
            with self.subTest(lines):
                (self.world.scripts / "prepare").write_text(f"#!/bin/bash\n{lines}\n")
                self.failed(self.job(), "crash", says)

    def test_a_wrong_call_reads_no_key(self):
        for inputs, says in (({"agent": ""}, "input agent"), ({"agent": "Helper"}, "input agent"), ({"agent": "common"}, "input agent"), ({"agent": "helper-run"}, "input agent"),
                             ({"task": ""}, "input task"), ({"task": " \n"}, "input task"), ({"time_limit": ""}, "time-limit"), ({"time_limit": "0"}, "time-limit"),
                             ({"time_limit": "1.5"}, "time-limit"), ({"time_limit": "-1"}, "time-limit"), ({"time_limit": "10000"}, "time-limit")):
            with self.subTest(inputs):
                job = self.job(**inputs)
                self.failed(job, "no plugin", says)
                self.assertEqual(job.ran, ["begin", "end"])
        self.assertEqual({p for _, p, _ in self.world.requests}, {"/repos/shokobo/run-agent/commits/v1"})

    def test_the_repository_cannot_be_checked_out(self):
        job = self.job(prepare_job=lambda job: setattr(job, "checkout", lambda given: False))
        self.failed(job, "crash", "the repository could not be checked out")
        self.assertEqual(job.ran, ["begin", "checkout", "end"])

    def test_the_answer_cannot_be_kept(self):
        for done in (False, {}, {"artifact-id": ""}):
            with self.subTest(done=done):
                job = self.job(prepare_job=lambda job, d=done: setattr(job, "upload", lambda given: d if d is False else {**d, "x": "y"}))
                self.failed(job, "crash", "the agent answered, but its answer could not be kept")

    def test_an_image_that_nothing_builds(self):
        self.world.write_market(agent_json={"image": "web"})
        self.failed(self.job(), "no plugin", "the agent's image is web")
        self.assertFalse((self.world.folder / "arguments").exists())

    def test_a_step_that_cannot_start(self):
        """More than Linux takes in one variable. No input can keep the last step from starting."""
        for name in ("agent", "task", "time_limit"):
            with self.subTest(name):
                self.failed(self.job(**{name: "x" * 200_000}), "crash", "a step ended without saying why")

    def test_what_is_left_and_cannot_be_removed(self):
        self.how(f'{self.ANSWER}; chmod 500 {self.memory}')
        self.addCleanup(self.memory.chmod, 0o700)
        self.holds_always = lambda job: None
        self.failed(self.job(), "crash", "could not be removed")
        self.assertEqual([p.name for m in self.memory.iterdir() for p in m.iterdir()], [], "its keys at least are gone")


class TheTime(Shell):
    def minutes_of(self, seconds):
        file = self.world.folder / "action/run"
        text = file.read_text()
        self.assertEqual(text.count("+ 60 * int("), 1)
        file.write_text(text.replace("+ 60 * int(", f"+ {seconds} * int("))

    def test_it_ends_with_time_limit_wherever_the_time_goes(self):
        self.minutes_of(3)
        w = self.world
        self.how("trap 'exit 143' TERM; sleep 60 & wait")
        began = time.monotonic()
        self.failed(self.job(time_limit="1"), "time limit", "when the 1 minutes of time-limit were over")
        self.assertLess(time.monotonic() - began, 15)
        w.market_hangs = True
        self.failed(self.job(time_limit="1"), "time limit", "still at work")
        w.market_hangs = False
        self.failed(self.job(time_limit="1", prepare_job=lambda job: setattr(job, "checkout", lambda given: time.sleep(4) or True)), "time limit", "before the agent was started")

    def test_an_answer_in_the_last_moment_counts(self):
        self.minutes_of(3)
        self.how(f"trap '{self.ANSWER}; exit 0' TERM; sleep 60 & wait")
        self.assertEqual(self.job(time_limit="1").outputs["state"], "answered")

    def test_it_is_over_while_lost_work_is_looked_for(self):
        self.minutes_of(3)
        self.how(f"trap '{self.ANSWER}; printf \"unsaved work\\nnot looked at\\n\" >\"$out/reason\"; exit 143' TERM; sleep 60 & wait")
        job = self.job(time_limit="1")
        self.failed(job, "unsaved work", "not looked at")
        self.assertEqual(list(job.artifacts), ["answer-helper"])

    def test_it_fits_into_the_jobs(self):
        """The README's example leaves 5 minutes of the job's own."""
        default = int(Job(self.world.folder, self.workspace, {}, {}, "").inputs["time-limit"])
        readme = (ROOT / "README.md").read_text()
        self.assertEqual({int(m) for m in re.findall(r"timeout-minutes: ([0-9]+)", readme)}, {default + 5})


class Cancelled(Shell):
    def cancelled(self, cancel, **more):
        began = time.monotonic()
        job = self.job(cancel=cancel, **more)
        self.assertEqual((job.outputs, job.conclusion), ({"state": "failed", "reason": "cancelled"}, "cancelled"), self.said)
        return time.monotonic() - began

    def test_before_and_in_every_step(self):
        for step in ("begin", "checkout", "run", "keep"):
            for when in ("before", "in"):
                with self.subTest(step=step, when=when):
                    self.cancelled(lambda at, w=(when, step): at == w)

    def test_while_keys_are_fetched(self):
        w = self.world
        for part in ("/note", "generateAccessToken", "secrets/agent-helper-claude", "/apps/", "access_tokens"):
            with self.subTest(part):
                w.requests.clear()
                self.cancelled(lambda at, p=part: at == ("in", "run") and any(p in path for _, path, _ in list(w.requests)))
        w.market_hangs = True
        w.requests.clear()
        self.cancelled(lambda at: any("/shokobo/agents" in path for _, path, _ in list(w.requests)))

    def test_while_the_agent_works(self):
        started = self.world.folder / "started"
        self.how(f"trap 'kill %1; exit 143' TERM; sleep 60 & touch {started}; wait")
        self.assertLess(self.cancelled(lambda at: started.exists()), 7)

    def test_while_lost_work_is_looked_for(self):
        started = self.world.folder / "started"
        self.how(f"trap '{self.ANSWER}; printf \"unsaved work\\nnot looked at\\n\" >\"$out/reason\"; kill %1; exit 143' TERM; sleep 60 & touch {started}; wait")
        self.cancelled(lambda at: started.exists())

    def test_when_the_step_has_to_be_killed(self):
        """A container that takes long to end: GitHub kills the step after 10 seconds, and only the step."""
        started, told = self.world.folder / "started", self.world.folder / "told"
        self.how(f"trap 'echo x >>{told}' TERM; touch {started}; until [ -s {told} ] && [ $SECONDS -gt 12 ] || [ $SECONDS -gt 40 ]; do sleep 0.1; done; exit 143")
        script = self.world.scripts / "run-container"
        self.job(cancel=lambda at: started.exists())
        time.sleep(3)
        self.assertGreaterEqual(told.read_text().count("x"), 1)
        self.assertEqual(subprocess.run(["pgrep", "-f", str(script)], capture_output=True).stdout, b"")

    def test_nobody_tells_the_container_that_its_step_was_killed(self):
        """The kernel does."""
        told = self.world.folder / "told"
        self.how(f"trap 'touch {told}; exit 143' TERM; kill -9 $PPID; for i in $(seq 100); do sleep 0.1; done")
        self.failed(self.job(), "crash", "a step ended without saying why")
        time.sleep(1)
        self.assertTrue(told.exists())

    def test_while_the_last_step_cleans_up(self):
        job = self.job(cancel=lambda at: at == ("in", "end"))
        self.assertEqual((job.outputs["state"], job.conclusion), ("answered", "cancelled"))

    def nothing_runs(self):
        """A step that was killed leaves its program a while to end."""

    def holds_always(self, job):
        if job.outputs["state"] == "answered":  # kept, although the job was cancelled after that
            self.assertEqual(list(self.memory.iterdir()), [])
        else:
            super().holds_always(job)


class StepsOwnTime(Shell):
    """`timeout-minutes` on the step that uses the action. GitHub then ends every step in it, also the last."""

    def github(self, **settings):
        """GitHub's program, as another process here, so that it can end."""
        code = f"""
import json, pathlib, sys
sys.path[:0] = [{str(HERE)!r}]
from runner import Job
job = Job(pathlib.Path({str(self.world.folder)!r}), pathlib.Path({str(self.workspace)!r}), {self.environment!r},
          {{"agent": "helper", "task": "Daily check"}}, {self.world.job!r})
vars(job).update({settings!r})
job.run()
print(json.dumps([job.outputs, job.conclusion]), flush=True)
sys.stdin.read()"""
        return subprocess.Popen([sys.executable, "-B", "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def late(self, folders=1, **settings):
        """The outputs."""
        job = self.github(**settings)
        try:
            outputs, conclusion = json.loads(job.stdout.readline())
            self.soon(lambda: [p for p in self.memory.rglob("*") if p.name in ("container", "outside")], "keys are left")
            self.assertEqual({p.name for p in self.memory.rglob("*") if p.is_file()} - {"said", "reason", "answer.md"}, set())
            self.assertEqual(len(list(self.memory.iterdir())), folders)
        finally:
            job.communicate()
        self.soon(lambda: list(self.memory.iterdir()), "the job is over, and something is left")
        self.nothing_runs()
        self.assertEqual((outputs["state"], conclusion), ("failed", "failure"))
        return outputs["reason"]

    def soon(self, left, what, seconds=5):
        until = time.monotonic() + seconds
        while now := left():
            self.assertLess(time.monotonic(), until, f"{what}: {now}")
            time.sleep(0.02)

    def test_githubs_program_alone_is_killed(self):
        """The agent ends with it, and is told so that it can clean up."""
        w = self.world
        self.how(f"trap 'touch {w.folder}/told; kill %1; exit 143' TERM; touch {w.folder}/works; sleep 60 & wait")
        with self.github() as job:
            self.soon(lambda: not (w.folder / "works").exists(), "the agent did not start", 30)
            job.kill()
        self.soon(lambda: list(self.memory.iterdir()), "something is left")
        self.nothing_runs()
        self.assertTrue((w.folder / "told").exists())

    def test_the_keeper_looks_only_into_its_own_folder(self):
        """In /dev/shm another user can put something in its place, once it is gone."""
        mine, folder = self.world.folder / "mine", self.memory / "run-agent-0123456789abcdef"
        (mine / "container").mkdir(parents=True)
        folder.mkdir()
        keeper = subprocess.Popen([self.world.folder / "action/keeper", folder, str(os.getpid())], stdout=subprocess.PIPE)
        self.addCleanup(keeper.stdout.close)
        self.assertEqual(keeper.stdout.read(1), b"+")
        folder.rename(self.memory / "own")
        folder.symlink_to(mine)
        time.sleep(0.5)  # it looks every 0.1
        (self.memory / "own").rmdir()
        self.assertEqual(keeper.wait(5), 0)
        self.assertTrue((mine / "container").exists())

    def test_it_is_over_while_the_agent_works(self):
        self.how("trap 'kill %1; exit 143' TERM; sleep 60 & wait")
        self.assertEqual(self.late(minutes=4 / 60), "cancelled")

    def test_the_agents_step_has_to_be_killed(self):
        self.how("trap '' TERM; for i in {1..14}; do sleep 1; done; exit 143")
        self.assertEqual(self.late(minutes=4 / 60), "crash")

    def test_it_is_over_while_keys_are_fetched(self):
        self.world.market_hangs = True
        self.assertEqual(self.late(minutes=3 / 60), "cancelled")

    def test_it_is_over_after_the_agent_failed(self):
        self.how("""trap '' TERM; sleep 4; printf '%s\\n' "usage limit" "as it says" >"$out/reason"; exit 12""")
        self.assertEqual(self.late(minutes=3 / 60), "usage limit")

    def test_it_is_over_before_the_answer_of_lost_work_is_kept(self):
        self.how("""echo x >"$out/answer.md"; printf '%s\\n' "unsaved work" "as it says" >"$out/reason"; exit 16""")
        self.assertEqual(self.late(minutes=8 / 60, slow={"keep": 9}), "unsaved work")

    def test_it_is_over_before_the_files_are_kept(self):
        """`late` sees that they go when the job is over."""
        self.world.write_market(agent_json={"files": True})
        self.how(f'echo x >"$files/said"; {self.ANSWER}')
        self.assertEqual(self.late(minutes=8 / 60, slow={"keep-files": 9}), "crash")

    def test_it_is_over_in_the_steps_around_it(self):
        self.assertEqual(self.late(folders=0, minutes=0), "crash")
        self.assertEqual(self.late(folders=0, over_in="begin"), "crash")
        self.assertEqual(self.late(minutes=5 / 60, slow={"checkout": 6}), "crash")
        self.assertEqual(self.late(minutes=8 / 60, slow={"keep": 9}), "crash")

    def test_it_is_over_in_the_last_step(self):
        """It has begun, so it goes on."""
        job = self.job(prepare_job=lambda job: vars(job).update(over_in="end"))
        self.assertEqual(job.outputs, {"state": "answered", "reason": ""})

    def holds_always(self, job):
        """GitHub shows the step as failed, although all was done."""
        self.assertEqual((list(self.memory.iterdir()), job.conclusion), ([], "failure"))
        self.assertIn("| State | `answered` |", self.shown)


class NothingFromTheCheckout(Shell):
    def test_nothing_in_it_runs_outside_the_container(self):
        """Whatever the job's environment says that leads to the current folder."""
        w = self.world
        shutil.copy(ROOT / "scripts/run-container", w.scripts / "run-container")  # the real one, to where it asks for Docker
        for name in ("argparse.py", "secrets.py", "json.py", "docker", "git", "stat", "python3", "openssl", "bash", "startup"):
            (self.workspace / name).write_text(f"#!/bin/sh\ntouch {w.folder}/canary\n" if "." not in name else f"open({str(w.folder / 'canary')!r}, 'w')\n")
            (self.workspace / name).chmod(0o755)
        no_docker = {"DOCKER_HOST": "unix:///nonexistent"}
        for more in ({"PYTHONPATH": "."}, {"PYTHONPATH": "/opt/lib:"}, {"PYTHONPATH": str(self.workspace)}, {"PATH": f".:{self.environment['PATH']}"},
                     {"PATH": f":{self.environment['PATH']}"}, {"BASH_ENV": "startup"}, {"BASH_ENV": "./startup"}):
            with self.subTest(more):
                self.failed(self.job(environment=more | no_docker), "crash", "Docker does not answer")


class TextsAreData(Shell):
    def test_the_task_arrives_as_it_was_written(self):
        w = self.world
        self.how(f'cat "$task" >{w.folder}/task; {self.ANSWER}')
        for text in TEXTS:
            with self.subTest(text):
                self.assertEqual(self.job(task=text).outputs["state"], "answered")
                self.assertEqual((w.folder / "task").read_text(), text)

    def test_the_other_inputs(self):
        for text in TEXTS:
            for name, says in (("agent", "input agent"), ("time_limit", "time-limit")):
                with self.subTest(text, input=name):
                    self.failed(self.job(**{name: text}), "no plugin", says)
                    self.assertNotIn("canary", self.shown)

    def test_what_run_container_and_prepare_say(self):
        w = self.world
        said = w.folder / "said"
        real = (w.scripts / "prepare").read_text()
        self.quick_prepare()
        for text in TEXTS:
            with self.subTest(text, by="run-container"):
                said.write_text(f"crash\n{text}\nIt said: {text}")
                self.how(f'cp {said} "$out/reason"; exit 14')
                job = self.job()
                self.failed(job, "crash")
                self.assertRegex(job.steps["run"]["outputs"]["detail"], r"\A[A-Za-z0-9 .,;:'()/_=?-]*\Z")
                self.no_command(text)
            with self.subTest(text, by="run-container, as the reason"):
                said.write_text(f"{text}\nx\n")
                self.failed(self.job(), "crash")
                self.no_command(text)
        (w.scripts / "prepare").write_text(real)
        for text in TEXTS:
            with self.subTest(text, by="the store"):
                said.write_text(text)
                (w.scripts / "stores/gcp").write_text(f"#!/bin/sh\ncat {said} >&2; exit 1\n")
                self.failed(self.job(), "no key")
                self.no_command(text)
        for text in TEXTS:
            with self.subTest(text, by="prepare's outputs"):
                said.write_text(f"image={text}\nresult={text}\nmarketplace={text}\n")
                (w.scripts / "prepare").write_text(f"#!/bin/sh\ncat {said}\n")
                self.failed(self.job(), "no plugin")
                self.no_command(text)

    def no_command(self, text):
        """The only one in the log is the action's own, and it holds no other."""
        self.assertNotIn("##[", self.said.replace("##[error]Process", ""))
        self.assertEqual(len(re.findall(r"^\s*::", self.said, re.M)), 1, self.said)
        self.assertNotIn(self.world.job, self.said + self.shown)
        self.assertNotIn("<b>", self.shown)

    def test_an_output_is_read_as_it_was_written(self):
        code = f"import sys; sys.path[:0] = [{str(ROOT / 'action')!r}]; from step import output; output(first=sys.argv[1], second='x')"
        for n, text in enumerate([*TEXTS, "a\nEOF\nsecond=y", ""]):
            with self.subTest(text):
                file = self.world.folder / f"output-{n}"
                subprocess.run([sys.executable, "-B", "-c", code, text], env={**os.environ, "GITHUB_OUTPUT": str(file)}, check=True)
                self.assertEqual(read_outputs(file), {"first": text, "second": "x"})

    def test_no_script_holds_a_text(self):
        action = yaml.safe_load((ROOT / "action.yml").read_text())
        for step in action["runs"]["steps"]:
            self.assertNotIn("${{", step.get("run", ""), step["id"])
            if "uses" in step:
                self.assertRegex(step["uses"], r"^actions/[a-z-]+@[0-9a-f]{40}$", "only GitHub's own, each by commit")
        self.assertEqual(action["runs"]["steps"][1]["with"], {"persist-credentials": False})
        self.assertEqual([n for n, i in action["inputs"].items() if i.get("required")], ["agent", "task"])


class InMemory(Shell):
    def test_a_runner_without_such_a_folder_reads_no_key(self):
        disk = Path(tempfile.mkdtemp(prefix="run-agent-test-", dir=Path.home()))
        self.addCleanup(shutil.rmtree, disk)
        plain = "not a full path of plain letters and digits"
        for folder, says in ((disk, "no folder in memory"), (disk / "missing", "no folder in memory"), ("relative", plain), (f"{self.memory}/*", plain),
                             (f"{self.memory}\n/dev/shm", plain), (f"{self.memory}/../x", plain), (f"{self.memory}/$(touch canary)", plain)):
            with self.subTest(folder=folder):
                job = self.job(environment={"AGENT_JOB_DIR": str(folder)})
                self.failed(job, "crash", says)
                self.assertEqual((job.ran, list(disk.iterdir())), (["begin", "end"], []))
        self.assertEqual({p for _, p, _ in self.world.requests}, {"/repos/shokobo/run-agent/commits/v1"})

    def test_no_key_is_read_unless_the_keeper_watches(self):
        (self.world.folder / "action/keeper").write_text("#!/bin/sh\nexit 1\n")
        self.failed(self.job(), "crash", "No key was read")
        self.assertEqual({p for _, p, _ in self.world.requests}, {"/repos/shokobo/run-agent/commits/v1"})

    def test_without_a_name_it_is_dev_shm(self):
        job = self.job(environment={"AGENT_JOB_DIR": None})
        self.assertEqual(job.outputs["state"], "answered")
        folder = Path(dict(self.called())["--renew"]).parent
        self.assertEqual((folder.parent, folder.exists()), (Path("/dev/shm"), False))

    def test_nobody_else_can_open_it(self):
        self.how(f'stat -c "%a %n" "$out/.." "$keys" "$renew" "$out" | cut -d" " -f1 >{self.world.folder}/modes; {self.ANSWER}')
        self.job()
        self.assertEqual((self.world.folder / "modes").read_text().split(), ["700"] * 4)


if __name__ == "__main__":
    unittest.main()
