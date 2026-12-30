"""An agent's runs on GitHub Actions: its workflow, the one test run that `agent setup` starts, and what
became of it.

What must hold, however the command is stopped:
- A run is ours only by the number that GitHub gave for our own start, which is kept in a file. Before the
  start the file says that we are about to ask. If the number never came, ours is the one run that this
  person started by hand right then. Two such runs, or one at another time, are nobody's.
- No run is started while another of the same workflow is going.
- A run shows how the agent does now only if it began after the newest version of each of its keys was made,
  and with the workflow file that main has now. It passed only if it is green and its answer is there."""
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
from common import Refused, moment
from github import ORGANIZATION
from look import Check, plain
from schedule import NAME as SWITCH, HOW

FILE = "test.json"
EVERY = 10  # seconds between two looks at a run
SAYS_AGAIN = 5 * 60  # seconds after which it says that the run still goes on
NO_RUNNER = 10 * 60  # seconds after which nobody waits for a runner any more
UNANSWERED = 5 * 60  # seconds without any answer of GitHub's, after which the waiting ends
FOUND_WITHIN = 60  # seconds after a start in which GitHub shows its run
ANSWER_MOST = 1_000_000  # bytes
SAME = "Then run the same command again: it makes a new test run."
FIRST_JOB = 360  # minutes that GitHub gives a job whose workflow says nothing

# What to do for each reason of README.md, "How it ended".
NEXT = {
    "no key": "The words after \"no key\" name the login or the key. If a line of the list above is about it and is not \"ok\", correct that first. If all of them are \"ok\", "
              "the store does not let the workflow in: the product's own set-up of the store has to let {file} on main sign in as {agent}, and read its keys. " + SAME,
    "no plugin": "Correct what the words after \"no plugin\" name: it is in .agents/config.yml or {file} on main of {product}, or in the agent's plugin in the marketplace. " + SAME,
    "usage limit": "Anthropic refused to go on. Wait until the limit of the Claude plan is over, which https://claude.ai/settings/usage shows, or pay the balance. " + SAME,
    "time limit": "The agent was still at work when its time was over. Give it more in {file} on main: `time-limit` under `with:`, and the job's `timeout-minutes` at least 5 more. " + SAME,
    "crash": "Open the run: the end of its log says what failed. If that is the runner, or Docker on it, correct it there. If it names nothing that you can correct, a second try may be enough. " + SAME,
    "ended without an answer": "The agent ended, and its last message was empty. Run the same command again: it makes a new test run. If that ends the same way, "
                               "the agent's plugin has to say that it ends with an answer.",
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
    """`answer` is the agent's own text. Without one `differs` says what is not as it must be, and `then` what helps."""
    answer: str = ""
    differs: str = ""
    then: str = ""


class NotStarted(Exception):
    def __init__(self, text, then):
        super().__init__(text)
        self.then = then


def clock(seconds):
    now = time.localtime()
    at = time.localtime(seconds)
    return time.strftime("%H:%M" if at[:3] == now[:3] else "%Y-%m-%d %H:%M", at)


def shown(answer):
    """The answer's lines, safe for a terminal. Each is marked, so that none passes for a line of this command."""
    lines = answer.replace("\r\n", "\n").replace("\t", "    ").split("\n")
    return ["  | " + "".join(c if c.isprintable() else " " if c.isspace() else "" for c in line) for line in lines]


class Runs:
    """`stored` says when the agent's keys were made, `folder` is where the number of the test run is kept."""

    def __init__(self, product, agent, me, stored, folder):
        self.product, self.agent, self.me, self.stored, self.folder = product, agent, me, stored, folder
        self.name = f"agent-{agent}.yml"
        self.path = f".github/workflows/{self.name}"
        self.page = f"https://github.com/{product.name}/actions/workflows/{self.name}"
        self.file, self.minutes, self.when, self.lock = None, FIRST_JOB, "", None
        self.last, self.outcome = None, None  # the run that shows how the agent does, and how it ended

    def words(self, text):
        return text.replace("{file}", self.path).replace("{product}", self.product.name).replace("{agent}", f"agent-{self.agent}")

    def link(self, run):
        return f"https://github.com/{self.product.name}/actions/runs/{run if type(run) is int else run.id}"

    # --- The workflow

    def blob(self, commit):
        """The file's number at a commit, which changes with every change of it, and the answer that has it."""
        what = f"{self.path} on {'main' if commit == 'main' else 'the commit of the run'}"
        found = person.gh_json(what, f"repos/{self.product.name}/contents/{self.path}?ref={commit}")
        if not re.fullmatch("[0-9a-f]{40,64}", str(found.get("sha"))):
            raise Refused(f"{what}: no usable answer")
        return found["sha"], found

    def workflow(self):
        says = f"the workflow {self.name} is on main, switched on, with a schedule that waits for the variable {SWITCH}"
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
            text = re.sub(r"(?m)(^|\s)#.*$", "", text)
            differs = [says for form, says in (
                (r"\bworkflow_dispatch\b", "it cannot be started by hand: it has no workflow_dispatch"), (r"\bcron:", "it has no schedule"),
                (rf"\bvars\.{SWITCH}\b", f"it does not ask the variable {SWITCH}, so its schedule is always on")) if not re.search(form, text)]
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

    def read_times(self, text):
        crons = [cron.strip() for cron in re.findall(r"\bcron:\s*[\"']?([^\"'}\n]+)", text)]
        daily = [re.fullmatch(r"([0-9]{1,2}) ([0-9]{1,2}) \* \* \*", cron) for cron in crons]
        self.when = f"on its schedule ({plain(', '.join(crons))})" if not all(daily) else "every day" if "timezone:" in text else (
            "every day, at " + " and ".join(f"{int(m[2]):02}:{int(m[1]):02}" for m in daily) + " UTC")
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

    def newest(self):
        """The newest hundred, and what time it is for GitHub."""
        what = "the runs of the workflow"
        headers, body = person.read(what, f"repos/{self.product.name}/actions/workflows/{self.name}/runs?per_page=100")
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
        """Why it does not show how the agent does now, or nothing."""
        for name, made in self.stored.made().items():
            if made >= run.began:
                return f"the key {name} was stored after it began"
        try:
            if self.blob(run.commit)[0] == self.blob("main")[0]:
                return ""
        except Refused as e:
            if e.status != 404:
                raise
        return f"{self.path} was changed after it began"

    def judged(self, run):
        """The Outcome of a run that has ended."""
        if run.conclusion != "success":
            return self.why(run)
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

    def why(self, run):
        """What the action, or else GitHub, says about a run that is not green."""
        if run.conclusion == "startup_failure":
            return Outcome(differs="GitHub refused to start it", then=self.words(REFUSED))
        if run.conclusion == "skipped":
            return Outcome(differs="GitHub skipped it: the workflow lets no run by hand pass", then=self.words(SKIPPED))
        jobs, said = self.jobs(run), []
        for job in jobs:
            if job.get("conclusion") not in ("success", "skipped"):
                what = "why the run failed"
                rows = person.gh_json(what, f"repos/{self.product.name}/check-runs/{job['id']}/annotations?per_page=100", list)
                said += [str(row.get("message")) for row in rows if isinstance(row, dict) and row.get("annotation_level") == "failure"]
        for text in said:
            m = re.fullmatch(rf"Agent {re.escape(self.agent)} failed: ({'|'.join(NEXT)}): (.*)", text, re.S)
            if m:
                then = self.words(NEXT[m[1]])
                if m[1] == "no key" and "Claude" in m[2] and "claude" in self.stored.keys:
                    then = self.stored.new_one("claude")
                return Outcome(differs=f"{m[1]}: {self.line(m[2])}", then=then)
        if run.conclusion == "cancelled" and not any(job.get("steps") for job in jobs):
            return Outcome(differs="it was cancelled before a runner took it", then=self.words(f"If nobody cancelled it, no runner took it for a day. {RUNNER}{SAME}"))
        if run.conclusion == "cancelled":
            return Outcome(differs="cancelled", then=self.words(NEXT["cancelled"]))
        said = [text for text in said if not text.startswith("Process completed with exit code")]
        return Outcome(differs=f"it ended as \"{plain(run.conclusion)}\", before the action could say why" + (f". GitHub says: {self.line(said[0])}" if said else ""),
                       then=self.words(REFUSED.replace("why GitHub did not start it", "what failed")))

    @staticmethod
    def line(text):
        return "".join(c if c.isprintable() else " " for c in text)[:800]

    def check(self, on, wait):
        """Whether the last run that shows how the agent does now has answered. Once the schedule is `on`, one by
        the schedule shows it as well: it does the same."""
        says, self.last, self.outcome = f"{self.agent} answered in its last run", None, None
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
            return Check(says, (f"{about}, {self.link(run)}, did not pass: {self.outcome.differs}",), None, self.outcome.then)
        return Check(f"{says}, {about}: {self.link(run)}")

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
                raise NotStarted(str(e), self.refused(e)) from None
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
        queued, before, run = None, None, None
        while True:
            try:
                run = self.one(number)
                answered = time.monotonic()
            except Refused as e:
                if e.until or time.monotonic() - answered > (FOUND_WITHIN if e.status == 404 else UNANSWERED):
                    return Outcome(differs=f"GitHub does not say how the run is doing: {e}", then=self.not_read("", e).then + f" It finds the run again: {self.link(number)}")
            if run:
                if run.done:
                    return run
                now = time.monotonic()
                state = {"in_progress": "It is at work.", "waiting": "It waits until somebody approves it: open the link.",
                         "pending": "It waits until an earlier run has ended."}.get(run.status, "It waits for a runner.")
                if state != before:
                    say(f"  {clock(time.time())}  {state}")
                    before, told = state, now
                elif now - told > SAYS_AGAIN:
                    say(f"  {clock(time.time())}  {state} {round((now - began) / 60)} minutes so far.")
                    told = now
                queued = None if run.status == "in_progress" else queued or now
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
