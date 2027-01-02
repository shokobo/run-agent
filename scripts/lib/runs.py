"""An agent's runs on GitHub Actions: its workflow, the one test run that `agent setup` starts, and what
became of it.

What must hold, however the command is stopped:
- A run is ours only by the number that GitHub gave for our own start, which is kept in a file. Before the
  start the file says that we are about to ask. If the number never came, ours is the one run that this
  person started by hand right then. Two such runs, or one at another time, are nobody's.
- No run is started while another of the same workflow is going.
- A run shows how the agent does now only if it began with the workflow file that main has now, with the
  .agents/config.yml that this command read, which names the store, and used the newest version of each key. Which ones it used, the run says itself: the store can give out the
  one before for some time. It passed only if it is green and its answer is there."""
import base64
import calendar
import contextlib
import email.utils
import fcntl
import io
import json
import os
import re
import time
import zipfile
from typing import NamedTuple

import changes
import person
import programs
import settings
from common import Refused, moment
from github import ORGANIZATION
from look import Check, plain, quoted
from schedule import NAME as SWITCH, HOW

FILE = "test.json"
FOLDER = ".github/workflows"
MOST_FILES = 1000  # that GitHub lists of a folder
EVERY = 10  # seconds between two looks at a run
SAYS_AGAIN = 5 * 60  # seconds after which it says that the run still goes on
NO_RUNNER = 10 * 60  # seconds after which nobody waits for a runner any more
LATE = 12 * 3600  # seconds after its time until which no run is called missing: GitHub can start a schedule many hours late
DAY = 86400
UNANSWERED = 5 * 60  # seconds without any answer of GitHub's, after which the waiting ends
FOUND_WITHIN = 60  # seconds after a start in which GitHub shows its run
ANSWER_MOST = 1_000_000  # bytes
SAME = "Then run the same command again: it makes a new test run."
FIRST_JOB = 360  # minutes that GitHub gives a job whose workflow says nothing

# What to do for each reason of README.md, "How it ended".
NEXT = {
    "no key": "What the run says names the login or the key. If a line of the list above is about it and is not \"ok\", correct that first. If all of them are \"ok\", "
              "the store does not let the workflow in: the product's own set-up of the store has to let {file} on main sign in as {agent}, and read its keys. "
              "If a key was stored only some hours ago, the store may not give it out yet: then a second try is enough. " + SAME,
    "no plugin": "Correct what the run names: it is in .agents/config.yml or {file} on main of {product}, or in the agent's plugin, which is in the marketplace or in .agents/{agent}/ of {product}, and never in both. " + SAME,
    "usage limit": "Anthropic refused to go on. Wait until the limit of the Claude plan is over, which https://claude.ai/settings/usage shows, or pay the balance. " + SAME,
    "time limit": "The agent was still at work when its time was over. Give it more in {file} on main: `time-limit` under `with:`, and the job's `timeout-minutes` at least 5 more, or 15 if the agent has a program for its output. " + SAME,
    "crash": "Open the run: the end of its log says what failed. If that is the runner, or Docker on it, correct it there. If it names nothing that you can correct, a second try may be enough. " + SAME,
    "ended without an answer": "The agent ended, and its last message was empty. Run the same command again: it makes a new test run. If that ends the same way, "
                               "the agent's plugin has to say that it ends with an answer.",
    "unsaved work": f"If the run says that files were refused, the agent's plugin has to say what may be handed over, as https://github.com/{ORGANIZATION}/run-agent#files-that-it-hands-over shows. "
                    "Otherwise the agent changed something in its clone that it did not push, and the clone is gone. Read its answer, which can hold the lost text: "
                    "it is at the end of the run's page, under Artifacts. If work is lost again, "
                    "the agent's plugin has to say that it pushes all before it ends. If the run says that it could not be looked at, and says so again, the plugin has to say that "
                    "it removes a broken or very large clone, and one with a folder that it has closed to itself, before it ends. " + SAME,
    "output not handled": "The agent answered, and its own program for its output, after/main.py in its plugin, failed or took too long. The run's summary has what it reports. "
                          "A part may be done, such as a post that is public by now: look at that first. Then correct what the report names. " + SAME,
    "cancelled": "Somebody cancelled it, or a `timeout-minutes` of {file} was over. If it was the time, give the job more there, on main. " + SAME,
}
REFUSED = ("Open the run: its page says why GitHub did not start it. If it says that an action is not allowed, allow shokobo/run-agent@* and actions/* at "
           "https://github.com/{product}/settings/actions (Settings > Actions > General > Actions permissions). Otherwise correct {file} on main. " + SAME)
SKIPPED = "The `if:` of its job has to let a run by hand pass, as " + HOW + " shows. Correct {file} on main. " + SAME
RUNNER = "Look at `runs-on` in {file}, and whether that runner is there and free: https://github.com/{product}/settings/actions/runners. "


class Run(NamedTuple):
    id: int
    number: int  # of the workflow's runs, in their order
    event: str
    status: str
    conclusion: str | None
    made: float
    began: float  # the last try of it
    commit: str
    actor: int | None
    ours: bool  # of this workflow, on main

    @property
    def done(self):
        return self.status == "completed"


class Outcome(NamedTuple):
    """`answer` is the agent's own text. Without one `differs` says what is not as it must be, and `then` what
    helps. `said` is what the run says about it, which can be anybody's words."""
    answer: str = ""
    differs: str = ""
    then: str = ""
    said: str = ""


class NotStarted(Exception):
    def __init__(self, text, then, said=""):
        super().__init__(text)
        self.then, self.said = then, said


def clock(seconds):
    now = time.localtime()
    at = time.localtime(seconds)
    return time.strftime("%H:%M" if at[:3] == now[:3] else "%Y-%m-%d %H:%M", at)


def utc(seconds):
    """As the times of a schedule are written."""
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(seconds))


def condition(agent):
    """What keeps the schedule off until the list names this agent. README.md has it, and no other is accepted."""
    return f"if: github.event_name != 'schedule' || contains(fromJSON(vars.{SWITCH} || '[]'), '{agent}')"


# The same with any agent's name, and nothing else in the line but a comment.
ANY_CONDITION = re.compile(re.escape(condition("NAME")).replace("NAME", "([a-z0-9-]+)") + r"(?:\s+#.*)?")


def conditions(text):
    """Of each job in a workflow: what stands in it as `if:`, or None if it has none. Nothing at all if the
    file is not written in the plain way, a line for each. What is nested deeper is never taken for a job's."""
    lines = [line.rstrip() for line in text.split("\n") if line.strip()]
    if lines.count("jobs:") != 1:
        return []
    lines = lines[lines.index("jobs:") + 1:]
    lines = lines[:next((n for n, line in enumerate(lines) if not line.startswith(" ")), len(lines))]
    found, job, inner = [], None, None

    def indent(line):
        return len(line) - len(line.lstrip(" "))
    for line, after in zip(lines, [*lines[1:], ""]):
        at = indent(line)
        job = at if job is None else job
        if at < job:
            return []
        if at == job:
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*:", line.strip()):
                return []
            found.append(None)
            inner = None
        else:
            inner = at if inner is None else inner
            if at < inner:
                return []
            if at == inner and line.strip().startswith("if:"):
                found[-1] = line.strip() if indent(after) <= at else "it goes on in the next line"
    return found


class Runs:
    """`stored` says when the agent's keys were made, `folder` is where the number of the test run is kept.
    `commit` is the one of main at which the command read the product's file."""

    def __init__(self, product, agent, me, stored, folder, commit):
        self.product, self.agent, self.me, self.stored, self.folder, self.commit = product, agent, me, stored, folder, commit
        self.name = f"agent-{agent}.yml"
        self.path = f"{FOLDER}/{self.name}"
        self.page = f"https://github.com/{product.name}/actions/workflows/{self.name}"
        self.file, self.minutes, self.when, self.lock = None, FIRST_JOB, "", None
        self.times = []  # of a UTC day, in seconds, if it runs every day and they are known
        self.last, self.outcome = None, None  # the run that shows how the agent does, and how it ended
        self.texts = {}  # of other workflows, by the number that changes with each change
        self.used, self.keys = {}, {}  # key -> the version of it that this run was given, and the newest one

    def words(self, text):
        return text.replace("{file}", self.path).replace("{product}", self.product.name).replace("{agent}", f"agent-{self.agent}")

    def link(self, run):
        return f"https://github.com/{self.product.name}/actions/runs/{run if type(run) is int else run.id}"

    # --- The workflow

    def blob(self, commit, path=None):
        """The number of a file, the workflow's own if none is named, at a commit, which changes with every
        change of it, and the answer that has it."""
        path = path or self.path
        what = f"{path} on {'main' if commit in ('main', self.commit) else 'the commit of the run'}"
        found = person.gh_json(what, f"repos/{self.product.name}/contents/{path}?ref={commit}")
        if not re.fullmatch("[0-9a-f]{40,64}", str(found.get("sha"))):
            raise Refused(f"{what}: no usable answer")
        return found["sha"], found

    def workflow(self):
        says = f"the workflow {self.name} is on main, switched on, with a schedule that waits until {SWITCH} names {self.agent}"
        correct = f"Correct {self.path} on main of {self.product.name}, as {HOW} shows. Then run the same command again."
        try:
            try:
                self.file, found = self.blob("main")
            except Refused as e:
                if e.status != 404:
                    raise
                return Check(says, (f"{self.product.name} has no {self.path} on main",), None,
                             f"Add it, as https://github.com/{ORGANIZATION}/run-agent#running-an-agent shows. Then run the same command again.", missing=True)
            try:
                text = base64.b64decode(found["content"]).decode()
            except (KeyError, TypeError, ValueError):
                raise Refused(f"{self.path}: no usable answer") from None
            text = re.sub(r"(?m)(^|\s)#.*$", "", text).replace("\r\n", "\n")
            differs = [says for form, says in (
                (r"\bworkflow_dispatch\b", "it cannot be started by hand: it has no workflow_dispatch"), (r"\bcron:", "it has no schedule")) if not re.search(form, text)]
            jobs = conditions(text)
            if not jobs or any(job != condition(self.agent) for job in jobs):
                differs.append(f"not each of its jobs has this line, so {SWITCH} does not turn {self.agent}'s schedule on and off:")
                differs.append(f"  {condition(self.agent)}")
            if differs:
                return Check(says, tuple(differs), None, correct)
            self.read_times(text)
            state = person.gh_json(f"the workflow {self.name}", f"repos/{self.product.name}/actions/workflows/{self.name}").get("state")
            if not isinstance(state, str):
                raise Refused(f"the workflow {self.name}: no usable answer")
            if state != "active":
                return Check(says, (f"GitHub has it switched off ({plain(state)})",), None, f"Open {self.page} and click \"Enable workflow\". Then run the same command again.")
        except Refused as e:
            return self.not_read(says, e)
        return Check(says)

    def others(self):
        """Whether this agent's name in the list starts no other workflow. The file of a second agent is mostly a
        copy of the first one's, and a name forgotten there would start both. Only the README's line with
        another name is known not to."""
        says, what = f"no other workflow on main starts when {SWITCH} names {self.agent}", "the other workflows on main"
        differs = []
        try:
            try:
                rows = person.gh_json(what, f"repos/{self.product.name}/contents/{FOLDER}?ref=main", list)
            except Refused as e:
                if e.status != 404:
                    raise
                rows = []
            if len(rows) >= MOST_FILES:
                raise Refused(f"{what}: more than can be read")
            if not all(isinstance(row, dict) and isinstance(row.get("name"), str) and re.fullmatch("[0-9a-f]{40,64}", str(row.get("sha"))) for row in rows):
                raise Refused(f"{what}: no usable answer")
            for row in rows:
                name = row["name"]
                if name == self.name or not name.lower().endswith((".yml", ".yaml")):
                    continue
                asks = [line.strip() for line in self.text(what, row["sha"]).splitlines() if SWITCH in line.upper() and not line.lstrip().startswith("#")]
                named = [m[1] if (m := ANY_CONDITION.fullmatch(line)) else None for line in asks]
                if all(n and n != self.agent for n in named):
                    continue
                own = re.fullmatch(r"agent-([a-z0-9-]+)\.ya?ml", name)
                path = f"{FOLDER}/{plain(name)}"
                why = f"{path} names {self.agent}, so it would start too" if self.agent in named else f"{path} asks {SWITCH} in another way than the agents' workflows, so it may start too"
                if own and own[1] != self.agent:
                    differs += [f"{why}. The line there has to be:", f"  {condition(own[1])}"]
                else:
                    differs.append(f"{why}. {SWITCH} is only for the one workflow of each agent, agent-<agent>.yml")
        except Refused as e:
            return self.not_read(says, e)
        if differs:
            return Check(says, tuple(differs), None, f"Correct {'that file' if len(differs) < 3 else 'those files'} on main of {self.product.name}, as {HOW} shows. Then run the same command again.")
        return Check(says)

    def text(self, what, number):
        """Of a file by its number. Each is read once."""
        if number not in self.texts:
            found = person.gh_json(what, f"repos/{self.product.name}/git/blobs/{number}")
            try:
                if found["encoding"] != "base64":
                    raise ValueError
                self.texts[number] = base64.b64decode(found["content"]).decode("utf-8", "replace")
            except (KeyError, TypeError, ValueError):
                raise Refused(f"{what}: no usable answer") from None
        return self.texts[number]

    def read_times(self, text):
        crons = [cron.strip() for cron in re.findall(r"\bcron:\s*[\"']?([^\"'}\n]+)", text)]
        daily = [re.fullmatch(r"([0-9]{1,2}) ([0-9]{1,2}) \* \* \*", cron) for cron in crons]
        known = all(re.fullmatch(r"[0-9A-Z*,/ -]{1,40}", cron) for cron in crons)
        self.when = ("on its schedule" + (f" ({', '.join(crons)})" if known else "")) if not all(daily) else "every day" if "timezone:" in text else (
            "every day, at " + " and ".join(f"{int(m[2]):02}:{int(m[1]):02}" for m in daily) + " UTC")
        self.times = [int(m[2]) * 3600 + int(m[1]) * 60 for m in daily] if all(daily) and "timezone:" not in text else []
        minutes = [int(n) for n in re.findall(r"(?m)^\s*timeout-minutes:\s*([0-9]{1,5})\s*$", text)]
        self.minutes = max(minutes, default=FIRST_JOB)

    @staticmethod
    def not_read(says, e):
        when = f"after {time.strftime('%H:%M', time.localtime(e.until + 60))}" if e.until else "in a few minutes"
        return Check(says, (str(e),), None, f"Run the same command again {when}. What is done stays done.", asked=False, until=e.until)

    # --- What GitHub says of the runs

    def run(self, row):
        what = "a run of the workflow"
        try:
            path, branch, actor = row["path"].split("@")[0], row["head_branch"], (row.get("actor") or {}).get("id")
            found = Run(row["id"], row["run_number"], row["event"], row["status"], row["conclusion"], moment(row["created_at"], what), moment(row["run_started_at"], what),
                        row["head_sha"], actor, path == self.path and branch == "main")
        except (KeyError, TypeError, AttributeError):
            raise Refused(f"{what}: no usable answer") from None
        if type(found.id) is not int or type(found.number) is not int or not isinstance(found.status, str) or not re.fullmatch("[0-9a-f]{40,64}", str(found.commit)):
            raise Refused(f"{what}: no usable answer")
        return found

    def one(self, number):
        return self.run(person.gh_json("the run", f"repos/{self.product.name}/actions/runs/{number}"))

    def newest(self, only=""):
        """The newest hundred, `only` narrows which, and what time it is for GitHub."""
        what = "the runs of the workflow"
        headers, body = person.read(what, f"repos/{self.product.name}/actions/workflows/{self.name}/runs?per_page=100{only}")
        rows = person.parsed(what, body).get("workflow_runs")
        try:
            now = calendar.timegm(email.utils.parsedate(headers["date"]))
        except (KeyError, TypeError, ValueError):
            raise Refused(f"{what}: no usable answer") from None
        if not isinstance(rows, list):
            raise Refused(f"{what}: no usable answer")
        return [self.run(row) for row in rows], now

    # --- Which one is ours

    def kept(self):
        """What the file says, if it is about this repository."""
        try:
            kept = json.loads((self.folder / FILE).read_text(encoding="utf-8"))
            good = kept["repository"] == self.product.number and (type(kept.get("run")) is int or type(kept["after"]) is int and type(kept["asked"]) is int)
            return kept if good else {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {}

    def keep(self, **what):
        """In one step, so that the file is never half written."""
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        new = self.folder / (FILE + ".new")
        with open(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), "w", encoding="utf-8") as out:
            out.write(json.dumps({"repository": self.product.number, **what}) + "\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(new, self.folder / FILE)

    def ours(self, wait):
        """The run that this command started last, or None. With `wait` it gives GitHub the time to show it."""
        kept = self.kept()
        if "run" in kept:
            try:
                run = self.one(kept["run"])
            except Refused as e:
                if e.status != 404:
                    raise
                return None  # somebody deleted it
            return run if run.ours and run.event == "workflow_dispatch" else None
        while kept:
            rows, now = self.newest()
            found = [r for r in rows if r.ours and r.event == "workflow_dispatch" and r.actor == self.me and r.number > kept["after"]
                     and -5 <= r.made - kept["asked"] <= FOUND_WITHIN]
            if found or not wait or not 0 <= now - kept["asked"] <= FOUND_WITHIN:
                return found[0] if len(found) == 1 else None
            programs.pause(EVERY)
        return None

    # --- What a run shows

    def stale(self, run):
        """Why it cannot show how the agent does now, or nothing."""
        self.keys = self.stored.newest()
        for key, version in self.keys.items():
            if version.made >= run.began:
                return f"the key {self.stored.name(key)} was stored after it began"
        # The product's file names the store: with another one the same numbers are other keys.
        for path, now, why in ((self.path, "main", f"{self.path} was changed after it began"),
                               (settings.CONFIG, self.commit, f"it did not have the {settings.CONFIG} that this command read")):
            try:
                if self.blob(run.commit, path)[0] == self.blob(now, path)[0]:
                    continue
            except Refused as e:
                if e.status != 404:
                    raise
            return why
        return ""

    def notes(self, run, level):
        """[(job, what a step of it said)] at that level."""
        what, found = "what the run said", []
        for job in self.jobs(run):
            rows = person.gh_json(what, f"repos/{self.product.name}/check-runs/{job['id']}/annotations?per_page=100", list)
            found += [str(row.get("message")) for row in rows if isinstance(row, dict) and row.get("annotation_level") == level]
        return found

    def versions_used(self, run):
        """{key: the version that the run was given}, as the action says it (action/end). None if it does not:
        an older action, or two such lines, of which one can be anybody's."""
        found = [m[1] for text in self.notes(run, "notice")
                 if (m := re.fullmatch(rf"Agent {re.escape(self.agent)} used these versions of its keys: ([a-z0-9-]+ [0-9]{{1,18}}(?:, [a-z0-9-]+ [0-9]{{1,18}})*)", text))]
        return {key: int(number) for key, number in (pair.split(" ") for pair in found[0].split(", "))} if len(found) == 1 else None

    def not_the_newest(self, run):
        """An Outcome if it is not known that the run used the newest version of each key, or nothing."""
        self.used = self.versions_used(run) or {}
        for key, version in self.keys.items():
            name, used = self.stored.name(key), self.used.get(key)
            if used is None:
                return Outcome(differs=f"it is green, but it does not say which version of {name} it used. So it does not count, and no key is destroyed", then=self.words(
                    f"Its workflow uses an older {ORGANIZATION}/run-agent, which does not say it. Write the newest commit of its main behind `uses: {ORGANIZATION}/run-agent@` in {{file}} on main. {SAME}"))
            if used != version.number:
                return Outcome(differs=f"it is green, but it used version {used} of {name}, and the newest is {version.number}. So it does not count, and no key is destroyed", then=(
                    f"The store can give out the version before for some minutes, seldom for some hours. Wait a little. {SAME}"))
        return None

    def judged(self, run):
        """The Outcome of a run that has ended."""
        if run.conclusion != "success":
            return self.why(run)
        if no := self.not_the_newest(run):
            return no
        answer = self.answer(run)
        if answer is None:
            return Outcome(differs="it is green, but it kept no answer of the agent's", then=self.words(
                f"Its workflow has to use {ORGANIZATION}/run-agent with `agent: {self.agent}`. Correct {{file}} on main. If it does, the answer was deleted or its time was over. {SAME}"))
        if not answer.strip():
            return Outcome(differs="its answer is empty", then=self.words(NEXT["ended without an answer"]))
        return Outcome(answer)

    def answer(self, run):
        """The agent's last message, or None. Only of this try: a run can be done again."""
        what, name = "the agent's answer", f"answer-{self.agent}"
        rows = person.gh_json(what, f"repos/{self.product.name}/actions/runs/{run.id}/artifacts?per_page=100&name={name}").get("artifacts")
        try:
            found = [row["id"] for row in rows if row["name"] == name and not row["expired"] and moment(row["created_at"], what) >= run.began]
        except (KeyError, TypeError):
            raise Refused(f"{what}: no usable answer") from None
        if not found:
            return None
        if type(max(found)) is not int:
            raise Refused(f"{what}: no usable answer")
        try:
            with zipfile.ZipFile(io.BytesIO(person.gh(what, f"repos/{self.product.name}/actions/artifacts/{max(found)}/zip"))) as packed, packed.open("answer.md") as file:
                text = file.read(ANSWER_MOST + 1)
        except (zipfile.BadZipFile, KeyError, RuntimeError, NotImplementedError, EOFError, OSError, ValueError):
            raise Refused(f"{what}: no usable answer") from None
        return text[:ANSWER_MOST].decode("utf-8", "replace") + ("\n(More was cut off here.)" if len(text) > ANSWER_MOST else "")

    def jobs(self, run):
        what = "the jobs of the run"
        rows = person.gh_json(what, f"repos/{self.product.name}/actions/runs/{run.id}/jobs?per_page=100").get("jobs")
        if not isinstance(rows, list) or not all(isinstance(row, dict) and type(row.get("id")) is int for row in rows):
            raise Refused(f"{what}: no usable answer")
        return rows

    def begun(self, run):
        """Whether a runner has begun a job of it. Until then a job has no steps."""
        return any(job.get("steps") for job in self.jobs(run))

    def why(self, run):
        """What the action, or else GitHub, says about a run that is not green."""
        if run.conclusion == "startup_failure":
            return Outcome(differs="GitHub refused to start it", then=self.words(REFUSED))
        if run.conclusion == "skipped":
            return Outcome(differs="GitHub skipped it: the workflow lets no run by hand pass", then=self.words(SKIPPED))
        said = self.notes(run, "failure")
        for text in said:
            m = re.fullmatch(rf"Agent {re.escape(self.agent)} failed: ({'|'.join(NEXT)}): (.*)", text, re.S)
            if m:
                then = self.words(NEXT[m[1]])
                if m[1] == "no key" and "Claude" in m[2] and "claude" in self.stored.keys:
                    then = self.stored.new_one("claude")
                return Outcome(differs=m[1], said=m[2], then=then)
        if run.conclusion == "cancelled" and not self.begun(run):
            return Outcome(differs="it was cancelled before a runner took it", then=self.words(f"If nobody cancelled it, no runner took it for a day. {RUNNER}{SAME}"))
        if run.conclusion == "cancelled":
            return Outcome(differs="cancelled", then=self.words(NEXT["cancelled"]))
        said = [text for text in said if not text.startswith("Process completed with exit code")]
        return Outcome(differs=f"it ended as \"{plain(run.conclusion)}\", before the action could say why", said=said[0] if said else "",
                       then=self.words(REFUSED.replace("why GitHub did not start it", "what failed")))

    def check(self, on, wait):
        """Whether the last run that shows how the agent does now has answered. Once the schedule is `on`, one by
        the schedule shows it as well: it does the same."""
        says, self.last, self.outcome, self.used = f"{self.agent} answered in its last run", None, None, {}
        try:
            run = self.ours(wait)
            if on and (run is None or run.done):
                rows = [r for r in self.newest()[0] if r.ours and r.event == "schedule" and r.done and r.conclusion != "skipped" and (run is None or r.began > run.began)]
                run = max(rows, key=lambda r: r.began, default=run)
            if run is None:
                return Check(says, (f"{self.agent} was not tested yet, as far as this machine knows",), None, missing=True, ours=True, does=f"it tests {self.agent}")
            self.last, about = run, f"{'its test run' if run.event != 'schedule' else 'the scheduled run'} of {clock(run.began)}"
            if not run.done:
                return Check(says, (f"{about} is still going: {self.link(run)}",), None, missing=True, ours=True, does="it waits for that run, and starts no second one")
            if why := self.stale(run):
                self.last = None
                return Check(says, (f"{about} does not count any more: {why}",), None, missing=True, ours=True, does=f"it tests {self.agent} again")
            self.outcome = self.judged(run)
        except Refused as e:
            return e.not_read(says) if hasattr(e, "not_read") else self.not_read(says, e)
        if self.outcome.differs:
            said = self.outcome.said[:800]
            return Check(says, (f"{about}, {self.link(run)}, did not pass: {self.outcome.differs}{'. It says:' if said else ''}", *(quoted(said) if said else ())), None, self.outcome.then)
        return Check(f"{says}, {about}: {self.link(run)}")

    def not_skipped(self, schedule, since):
        """The Check that the schedule is on, or why it is not: GitHub skipped the last run by the schedule,
        though the list had named the agent already, `since` when at the latest."""
        try:
            row = max((r for r in self.newest()[0] if r.ours and r.event == "schedule" and r.done), key=lambda r: r.began, default=None)
            if row is None or row.conclusion != "skipped" or row.began <= since or self.blob(row.commit)[0] != self.file:
                return schedule
        except Refused as e:
            return self.not_read(schedule.says, e)
        return Check(schedule.says, (f"{SWITCH} names {self.agent}, but GitHub skipped its scheduled run of {clock(row.began)}: {self.link(row)}",), None,
                     self.words(f"Look at that page, and at `if:` in {{file}} on main: {HOW}. After the next scheduled run, run the same command again."))

    def by_schedule(self, since):
        """What to say when all is right, and the lines on what GitHub shows of the schedule, which is on since
        `since` at the latest. That it is on does not show that it starts anything."""
        right, page = "All of this is right, as far as it can be known now.", f"{self.agent} is to run {self.when}: {self.page}"
        try:
            rows, now = self.newest("&event=schedule")
        except Refused as e:
            return right, (f"Whether GitHub started a run by the schedule could not be read: {e}. {self.not_read('', e).then}", page)
        # `made`, not `began`: one that was skipped can be done again by hand.
        row = max((r for r in rows if r.ours), key=lambda r: r.made, default=None)
        last = row and f"{utc(row.made)}. {self.ended(row)}: {self.link(row)}"
        after = max(since, row.made if row else 0)
        lines = (f"The last run by the schedule: {last}", page) if row and row.made > since else (
            f"GitHub shows no run by the schedule since {SWITCH} was last changed, {utc(since)}. So it is not known that {self.agent} runs by itself.",
            *([f"The last one before that: {last}"] if row else []), page)
        hours, wrong = round(LATE / 3600), (
            "Open that page and look for the reason. If it shows none, switch the workflow off and on again there (\"Disable workflow\", \"Enable workflow\"): GitHub may then take up its schedule. Until a run comes, \"Run workflow\" "
            "there starts one by hand.")
        if not self.times:
            return right, (*lines, f"This command does not work out the times of this schedule. GitHub can start a run many hours late. If none of the times after {utc(after)} is more than "
                           f"{hours} hours past, look again once one is, with --check. Otherwise a run is missing. {wrong}")

        def first(after):
            return min(at + DAY * ((after - at) // DAY + 1) for at in self.times)
        due = first(after)
        # A run that was judged had the file that main has now. Only from then on is it known that the times were these.
        sure = first(max(after, self.last.began)) if self.outcome else now
        if now > due + LATE:
            late = f"one was due then, and GitHub shows none since. It can start one many hours late, but more than {hours} have passed. {wrong}"
            again = f"look again {hours} hours after its next time, with --check."
            if now > sure + LATE:
                return "All that this command sets is right, but a run by the schedule is missing.", (
                    *lines, f"A run is missing since {utc(sure)}: {late} If the workflow was switched on only after that time, {again}")
            return right, (*lines, self.words(f"If {{file}} was changed after {utc(due)}, {again} If it was not, a run is missing: {late}"))
        if row and row.made > since and row.done and row.conclusion != "skipped":
            return "All of this is right. Nothing is left to do with this command.", lines
        return right, (*lines, f"Look again after {utc(due + LATE)}, with --check: GitHub can start a schedule many hours late.")

    @staticmethod
    def ended(run):
        return "It has not ended yet" if not run.done else "It ended green" if run.conclusion == "success" else "GitHub skipped it" if run.conclusion == "skipped" else f"It ended as \"{plain(run.conclusion)}\""

    # --- The test run

    def alone(self):
        """No second command on this machine starts a run at the same time. It holds until this one ends."""
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.lock = self.lock or os.open(self.folder, os.O_RDONLY)
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise NotStarted("the same command is at work in another terminal", "Go on there, or end it there. Then run the same command again.") from None

    def start(self):
        """Starts the workflow and gives the number of its run. It is written down that we ask before we do."""
        rows, now = self.newest()
        if going := next((r for r in rows if not r.done), None):
            raise NotStarted(f"another run of {self.name} is going, which this command did not start: {self.link(going)}",
                             "Wait until it has ended, or cancel it on that page. Then run the same command again.")
        self.keep(after=max((r.number for r in rows), default=0), asked=now)
        try:
            number, lost = changes.start(self.product.name, self.name), None
        except Refused as e:
            if e.status and e.status < 500:  # then nothing was started
                (self.folder / FILE).unlink(missing_ok=True)
                raise NotStarted(str(e), self.refused(e), e.said) from None
            number, lost = None, e
        if number is None:
            run = self.ours(wait=True)
            if run is None:
                raise NotStarted(f"GitHub did not say whether it started the run{f' ({lost})' if lost else ''}, and shows none",
                                 "Run the same command again in a minute. If the run shows by then, it goes on with it.")
            number = run.id
        self.keep(run=number)
        return number

    def refused(self, e):
        if e.until:
            return f"Run the same command again after {time.strftime('%H:%M', time.localtime(e.until + 60))}."
        if e.status in (401, 403, 404):
            return ("Look at: gh auth status. Its login must be yours and needs the right to start workflows: gh auth refresh -s repo. Also look whether Actions is switched on: "
                    f"https://github.com/{self.product.name}/settings/actions. Then run the same command again.")
        return self.words("Correct {file} on main, as " + HOW + " shows: its `workflow_dispatch` may have no input that is required. Then run the same command again.")

    def follow(self, number, say):
        """Waits for this one run. The run once it has ended, or an Outcome if there is no more to wait for."""
        began = told = answered = time.monotonic()
        queued, before, run, begun = None, None, None, False
        while True:
            try:
                found = self.one(number)
                # GitHub calls a run "in_progress" also while no runner has taken a job of it.
                begun = begun or found.status == "in_progress" and self.begun(found)
                run, answered = found, time.monotonic()
            except Refused as e:
                if e.until or time.monotonic() - answered > (FOUND_WITHIN if e.status == 404 else UNANSWERED):
                    return Outcome(differs=f"GitHub does not say how the run is doing: {e}", then=self.not_read("", e).then + f" It finds the run again: {self.link(number)}")
            if run:
                if run.done:
                    return run
                now = time.monotonic()
                works = begun and run.status == "in_progress"
                state = "It is at work." if works else {
                    "waiting": "It waits until somebody approves it: open the link.",
                    "pending": "It waits until an earlier run has ended."}.get(run.status, "It waits for a runner.")
                if state != before:
                    say(f"  {clock(time.time())}  {state}")
                    before, told = state, now
                elif now - told > SAYS_AGAIN:
                    say(f"  {clock(time.time())}  {state} {round((now - began) / 60)} minutes so far.")
                    told = now
                queued = None if works else queued or now
                if queued and now - queued > NO_RUNNER:
                    nobody = run.status not in ("waiting", "pending")
                    return Outcome(differs=f"{'no runner took it' if nobody else 'it did not begin'} in {round(NO_RUNNER / 60)} minutes", then=self.words(
                        (RUNNER if nobody else "") + f"The run still waits: {self.link(number)}. As soon as it can begin, it does. Then run the same command again: it goes on with this run. "
                        "Or cancel it on its page, and run the same command again: it makes a new one."))
            programs.pause(EVERY)

    def close(self):
        if self.lock is not None:
            with contextlib.suppress(OSError):
                os.close(self.lock)
