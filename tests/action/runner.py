"""Runs action.yml as GitHub's runner does, as far as the action depends on it, with stand-ins for
GitHub's two actions. How a step gets its environment and its outputs, what a failure and a cancel do
to the steps after it, and which signals a step gets, are as in CompositeActionHandler.cs and
ProcessInvoker.cs of github.com/actions/runner. What this file does not know, it refuses.
"""
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml  # PyYAML: GitHub reads action.yml with a full reader, so a test may not have a smaller one

sys.path.append(str(Path(__file__).resolve().parent.parent / "prepare"))
from standins import GIT_ENV, heard  # noqa: E402

TOKENS = re.compile(r"\s*(?:('(?:[^']|'')*')|([a-z_][\w-]*(?:\.[\w-]+)*(?:\(\))?)|(==|!=|\|\||&&))", re.I)
SIGINT_WAIT, SIGTERM_WAIT = 7.5, 2.5


class Expression:
    """Texts, names, always(), ==, !=, && and ||. Everything is text here."""

    def __init__(self, text, find):
        self.find, self.tokens, at = find, [], 0
        while text[at:].strip():
            m = TOKENS.match(text, at)
            if not m:
                raise ValueError(f"not known here: {text}")
            self.tokens.append(m)
            at = m.end()
        self.at = 0

    def take(self, *signs):
        if self.at < len(self.tokens) and self.tokens[self.at][3] in signs:
            self.at += 1
            return self.tokens[self.at - 1][3]
        return None

    def one(self):
        m = self.tokens[self.at]
        self.at += 1
        if m[1]:
            return m[1][1:-1].replace("''", "'")
        if m[2] == "always()":
            return "true"
        return self.find(m[2].split("."))

    def compared(self):
        left = self.one()
        sign = self.take("==", "!=")
        return left if not sign else "true" if (left.lower() == self.one().lower()) == (sign == "==") else ""

    def both(self):
        value = self.compared()
        while self.take("&&"):
            other = self.compared()
            value = value and other
        return value

    def value(self):
        value = self.both()
        while self.take("||"):
            other = self.both()
            value = value or other
        if self.at != len(self.tokens):
            raise ValueError("more than was understood")
        return value


def read_outputs(file):
    """GITHUB_OUTPUT, both forms of a line."""
    out, lines = {}, file.read_text().split("\n")
    while lines:
        line = lines.pop(0)
        if m := re.fullmatch(r"([^=]+?)<<(.+)", line):
            end = lines.index(m[2])
            out[m[1]], lines = "\n".join(lines[:end]), lines[end + 1:]
        elif line:
            name, value = line.split("=", 1)
            out[name] = value
    return out


class Job:
    """One job with one step, `uses:` this action. `environment` is what the machine and GitHub give it.
    `minutes` is that step's own `timeout-minutes`: all steps in the action share it, and it stops also those
    that always run. One that starts after that time gets its signal before bash has read a line: with GitHub's
    own ProcessInvoker, a trap in the first line was in time in 5 of 300 runs. So it is lost here. `over_in` is
    the step in which the time is over, as soon as its program is there. `slow` is seconds by step."""

    minutes, over_in, slow = None, None, {}

    def __init__(self, folder, workspace, environment, inputs, token, ref="v1", cancel=lambda step: False):
        self.action, self.workspace, self.environment, self.token, self.ref = folder, workspace, environment, token, ref
        self.definition = yaml.safe_load((folder / "action.yml").read_text())
        wanted = self.definition["inputs"]
        self.inputs = {name: str(inputs.get(name, about.get("default", ""))) for name, about in wanted.items()}
        assert set(inputs) <= set(wanted), "GitHub only warns of an input that is not there"
        self.cancel, self.status, self.failed = cancel, "success", False
        self.steps, self.ran, self.artifacts = {}, [], {}
        self.echo = ""  # each step's environment, which GitHub writes into the log, with its secrets masked
        self.temp = Path(tempfile.mkdtemp(dir=folder, prefix="runner-"))
        self.summary, self.log = self.temp / "summary", self.temp / "log"
        self.summary.touch()
        self.log.touch()
        self.checkout = lambda given: True  # GitHub's two actions; a test can replace both
        self.upload = self.keep

    def keep(self, given):
        """actions/upload-artifact, for one file or for a folder of files: then they are at the artifact's top. It
        leaves out hidden ones."""
        assert given["if-no-files-found"] == "error", "otherwise it is green without an artifact"
        path = Path(given["path"])
        files = {f.name: f.read_bytes() for f in ([path] if path.is_file() else path.iterdir() if path.is_dir() else []) if not f.name.startswith(".")}
        if given["name"] in self.artifacts or not files:
            return False
        self.artifacts[given["name"]] = files
        return {"artifact-id": str(len(self.artifacts))}

    def find(self, name):
        kind, *rest = name
        if kind == "steps":
            step = self.steps.get(rest[0], {"outputs": {}})
            return step["outputs"].get(rest[2], "") if rest[1] == "outputs" else step.get(rest[1], "")
        known = {"inputs": self.inputs, "job": {"status": self.status},
                 "github": {"token": self.token, "workspace": str(self.workspace), "action_repository": "shokobo/run-agent", "action_ref": self.ref, "action_path": str(self.action)}}
        return known[kind][".".join(rest)]

    def fill(self, text):
        """The value of a field. What is put in is not looked at again."""
        return re.sub(r"\$\{\{(.*?)\}\}", lambda m: Expression(m[1], self.find).value(), str(text).lower() if isinstance(text, bool) else str(text), flags=re.S)

    def late(self):
        return self.minutes is not None and time.monotonic() >= self.began + 60 * self.minutes

    def commit(self):
        """What is in the workspace, as the commit that the run started on. GitHub's checkout leaves a clone."""
        def git(*args):
            return subprocess.run(["git", "-C", str(self.workspace), "-c", "maintenance.auto=false", *args], env=GIT_ENV, check=True, capture_output=True, text=True).stdout.strip()
        git("init", "--quiet", "--initial-branch=main")
        git("add", "--all")
        git("commit", "--quiet", "--allow-empty", "-m", "change")
        return git("rev-parse", "HEAD")

    def run(self):
        self.started_on = self.commit()
        self.began = time.monotonic()
        for step in self.definition["runs"]["steps"]:
            assert set(step) <= {"name", "id", "if", "shell", "working-directory", "run", "env", "uses", "with"}, step
            condition, env = step.get("if", ""), {k: self.fill(v) for k, v in step.get("env", {}).items()}
            always = "always()" in condition
            if self.status != "cancelled" and self.cancel(("before", step["id"])):
                self.status = "cancelled"
            goes = (always or not self.failed and self.status == "success") and (not condition or Expression(condition, self.find).value())
            outcome, outputs = "skipped", {}
            if goes:
                self.ran.append(step["id"])
                outcome, outputs = self.uses(step) if "uses" in step else self.script(step, env, always)
            self.steps[step["id"]] = {"outcome": outcome, "outputs": outputs}
            self.failed |= outcome in ("failure", "cancelled")
        self.outputs = {name: self.fill(about["value"]) for name, about in self.definition["outputs"].items()}
        self.conclusion = "cancelled" if self.status == "cancelled" else "failure" if self.failed else "success"
        return self

    def uses(self, step):
        given = {k: self.fill(v) for k, v in step["with"].items()}
        if self.status != "cancelled" and self.cancel(("in", step["id"])):
            self.status = "cancelled"
            return "cancelled", {}
        if self.late():
            return "failure", {}
        time.sleep(self.slow.get(step["id"], 0))
        done = {"actions/checkout": self.checkout, "actions/upload-artifact": self.upload}[step["uses"].split("@")[0]](given)
        if self.late():
            return "failure", {}
        return ("success", done if isinstance(done, dict) else {}) if done else ("failure", {})

    def script(self, step, env, always):
        assert step["shell"] == "bash"
        script, output = self.temp / "script.sh", self.temp / f"output-{step['id']}"
        script.write_text(step["run"] + "\n")
        output.touch()
        self.echo += "".join(f"  {k}: {v}\n" for k, v in env.items()).replace(self.token, "***")
        env = {**self.environment, "GITHUB_WORKSPACE": str(self.workspace), "GITHUB_ACTION_PATH": str(self.action), "GITHUB_ACTIONS": "true",
               "GITHUB_SHA": self.started_on,
               "GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": str(self.summary), **env}
        with self.log.open("a") as log:
            try:
                process = subprocess.Popen(["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", str(script)], env=env, cwd=self.fill(step["working-directory"]),
                                           stdin=subprocess.DEVNULL, stdout=log, stderr=log, preexec_fn=heard)
            except OSError as e:  # such as an environment that is too large
                log.write(f"##[error]{e.strerror}\n")
                return "failure", {}
            if self.late():
                process.kill()
            cancelled = late = False
            while process.poll() is None:
                if self.status != "cancelled" and self.cancel(("in", step["id"])):
                    self.status = "cancelled"
                    if not always:  # one that always runs goes on
                        cancelled = True
                        self.end(process)
                if step["id"] == self.over_in and re.fullmatch(rf"[^\0]*python[^\0]*\0.*/action/{self.over_in}\0", Path(f"/proc/{process.pid}/cmdline").read_text(), re.S):
                    self.minutes = 0
                if self.late() and not late:
                    late = True
                    self.end(process)
                time.sleep(0.001)
        return "cancelled" if cancelled else "failure" if late or process.returncode else "success", read_outputs(output)

    @staticmethod
    def end(process):
        """Only the step's own process is signalled, and killed at last."""
        for number, wait in ((signal.SIGINT, SIGINT_WAIT), (signal.SIGTERM, SIGTERM_WAIT)):
            process.send_signal(number)
            try:
                process.wait(wait)
                return
            except subprocess.TimeoutExpired:
                pass
        process.kill()
        process.wait()

    def close(self):
        shutil.rmtree(self.temp, ignore_errors=True)
