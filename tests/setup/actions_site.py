"""A stand-in for GitHub Actions: an agent's workflow, its runs, and the repository's variables.

The form of a run, its jobs, their annotations and an artifact is that of a real run of the action that ended
with "no key", and of real runs that were cancelled or that GitHub refused to start. What it answers to a
start and to a change of a variable is as GitHub's description of its API has it."""
import base64
import hashlib
import io
import json
import re
import time
import zipfile

WORKFLOW = """\
name: "Agent: helper"
on:
  schedule: [{ cron: "40 12 * * *" }]
  workflow_dispatch: { inputs: { task: { type: string } } }
jobs:
  helper:
    if: github.event_name != 'schedule' || contains(fromJSON(vars.AGENTS_ON || '[]'), 'helper')
    runs-on: ubuntu-latest
    timeout-minutes: 30
    steps:
      - uses: shokobo/run-agent@main
        with: { agent: helper, task: "${{ inputs.task || 'Daily check' }}" }
"""
ANSWER = "All is well.\nNothing was filed."
USED = "Agent helper used these versions of its keys: {}"
AHEAD = 2  # seconds: a run is stamped with whole seconds, and must not look older than a key of just now


def stamp(at):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))


def number(text):
    return hashlib.sha1(text.encode()).hexdigest()


class Actions:
    """`next` is what the next run that is started will do; `test` below has the fields. `starts` keeps what each start sent."""

    def __init__(self, repository):
        self.repository, self.starts, self.sets = repository, [], []
        self.commits, self.state = [], "active"
        self.change(WORKFLOW)
        self.variables, self.above, self.changed = {}, {}, time.time() - 7200
        self.newest = lambda: {"claude": 1}
        self.runs, self.next, self.no_number, self.hidden = [], {}, False, False
        self.others = {"ci.yml": "on: push\n", "agent-writer.yml": WORKFLOW.replace("helper", "writer"), "README.md": "AGENTS_ON"}  # the other files beside it
        self.fails = {}  # "METHOD path" -> status, or a function that is called and may give one

    # --- What is there

    def change(self, text):
        """A commit on main with this workflow. None: without one."""
        self.commits.append((hashlib.sha1(f"{len(self.commits)}".encode()).hexdigest(), text))

    def text(self, ref):
        return self.commits[-1][1] if ref == "main" else dict(self.commits).get(ref)

    def add(self, event="workflow_dispatch", at=None, actor=4242, commit=None, conclusion="success", answer=ANSWER, reason=None, said=(), states=("queued", "in_progress"),
            steps=3, jobs=1, branch="main", artifacts=None, used=True):
        """`states` are what it goes through, a look at a time. The last one stays if `conclusion` is None. `used`
        are the versions of the keys that it says it used, as {key: number}; True: the newest; a list: its notices."""
        at, number = time.time() + AHEAD if at is None else at, len(self.runs) + 1
        said = [*said, *([f"Agent helper failed: {reason}"] if reason else [])]
        if said:
            said = ["Process completed with exit code 1.", *said]
        used = self.newest() if used is True else used
        notices = used if isinstance(used, list) else [USED.format(", ".join(f"{k} {n}" for k, n in sorted(used.items())))]
        run = {"id": 52_000_000_000 + number, "run_number": number, "event": event, "status": states[0] if states else "completed", "conclusion": None, "head_branch": branch,
               "path": ".github/workflows/agent-helper.yml", "head_sha": commit or self.commits[-1][0], "actor": {"id": actor, "login": "x"}, "run_attempt": 1,
               "created_at": stamp(at), "run_started_at": stamp(at), "html_url": "x"}
        rows = [{"id": 700 + number, "name": "answer-helper", "expired": False, "created_at": stamp(at + 1), "size_in_bytes": 1}] if answer is not None and conclusion in (None, "success") else []
        self.runs.append(run | {"left": list(states), "ends": conclusion, "answer": answer, "said": said, "notices": notices, "steps": steps, "jobs": jobs, "artifacts": rows if artifacts is None else artifacts})
        self.look(self.runs[-1], False)
        return self.runs[-1]

    def runs_every_day(self):
        self.variables["AGENTS_ON"] = '["helper"]'
        self.add("schedule", at=time.time() - 3600, states=())

    def look(self, run, on=True):
        if run["left"]:
            run["status"] = run["left"][0]
            if on and (len(run["left"]) > 1 or run["ends"]):
                run["left"].pop(0)
        elif run["ends"]:
            run |= {"status": "completed", "conclusion": run["ends"]}

    def end(self, run, **values):
        run |= {"left": [], **values}
        self.look(run)

    def link(self, run=None):
        return f"https://github.com/{self.repository}/actions/runs/{(run or self.runs[-1])['id']}"

    # --- What the API answers

    def answer(self, method, path, query, body, me):
        """None: it is not about Actions."""
        for form, fails in self.fails.items():
            if re.fullmatch(form, f"{method} {path}"):
                status = fails() if callable(fails) else fails
                if status:
                    return status if isinstance(status, tuple) else (status, None)
        start = f"repos/{self.repository}/"
        if not path.startswith(start):
            return None
        path, name = path[len(start):], "agent-helper.yml"

        def found(value):
            return 200, {"json": value}

        def row(run):
            return {k: v for k, v in run.items() if k not in ("left", "ends", "answer", "said", "notices", "steps", "jobs", "artifacts")}
        if path == f"contents/.github/workflows/{name}":
            text = self.text(query["ref"][0])
            return found({"sha": number(text), "encoding": "base64", "content": base64.encodebytes(text.encode()).decode()}) if text else (404, None)
        files = {**self.others, **({name: self.text("main")} if self.text("main") else {})}
        if path == "contents/.github/workflows":
            return found([{"name": n, "path": f".github/workflows/{n}", "sha": number(text), "type": "file", "size": len(text)} for n, text in files.items()]) if files else (404, None)
        if m := re.fullmatch("git/blobs/([0-9a-f]{40})", path):
            text = next((text for text in files.values() if number(text) == m[1]), None)
            return found({"sha": m[1], "encoding": "base64", "content": base64.encodebytes(text.encode()).decode()}) if text else (404, None)
        if path == f"actions/workflows/{name}":
            return found({"id": 1, "name": "Agent: helper", "state": self.state}) if self.text("main") else (404, None)
        if path == f"actions/workflows/{name}/runs":
            return found({"total_count": len(self.runs), "workflow_runs": [row(r) for r in [r for r in self.runs[::-1] if r["event"] in query.get("event", [r["event"]])][:int(query["per_page"][0])] if not (self.hidden and r is self.runs[-1])]})
        if (method, path) == ("POST", f"actions/workflows/{name}/dispatches"):
            self.starts.append(body)
            run = self.add(actor=me["id"], **self.next)
            return (204, {"raw": ""}) if self.no_number else found({"workflow_run_id": run["id"], "run_url": "x", "html_url": "x"})
        if m := re.fullmatch(r"actions/runs/(\d+)(/jobs|/artifacts|)", path):
            run = next((r for r in self.runs if r["id"] == int(m[1])), None)
            if not run:
                return 404, None
            if not m[2]:
                self.look(run)
                return found(row(run))
            if m[2] == "/artifacts":
                assert query["name"] == ["answer-helper"]
                return found({"total_count": len(run["artifacts"]), "artifacts": run["artifacts"]})
            return found({"total_count": run["jobs"], "jobs": [{"id": run["run_number"], "name": "helper", "status": "completed", "conclusion": run["ends"],
                                                                 "steps": [{}] * run["steps"]}] * run["jobs"]})
        if m := re.fullmatch(r"check-runs/(\d+)/annotations", path):
            run = self.runs[int(m[1]) - 1]
            return found([{"path": ".github", "annotation_level": level, "title": "", "message": text} for level, texts in (
                ("failure", run["said"]), ("notice", run["notices"] if run["conclusion"] == "success" else [])) for text in texts])
        if m := re.fullmatch(r"actions/artifacts/(\d+)/zip", path):
            run = next(r for r in self.runs if int(m[1]) in [a["id"] for a in r["artifacts"]])
            return 200, {"bytes": base64.b64encode(run["answer"] if isinstance(run["answer"], bytes) else packed(run["answer"])).decode()}
        if path == "actions/organization-variables":
            rows = [{"name": k, "value": v} for k, v in self.above.items()]
            page = int(query["page"][0])
            return found({"total_count": len(rows), "variables": rows[(page - 1) * 30:page * 30]})
        if m := re.fullmatch(r"actions/variables(?:/(\w+))?", path):
            if method == "GET":
                return found({"name": m[1], "value": self.variables[m[1]], "created_at": stamp(0), "updated_at": stamp(self.changed)}) if m[1] in self.variables else (404, None)
            there = body["name"] in self.variables
            assert set(body) == {"name", "value"}
            if (method, bool(m[1])) != (("PATCH", True) if there else ("POST", False)):
                return 409 if there else 404, None
            self.sets.append(body["value"])
            self.variables[body["name"]], self.changed = body["value"], time.time()
            return 204 if there else 201, {"raw": ""}
        return None


def packed(text, name="answer.md"):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as file:
        file.writestr(name, text)
    return out.getvalue()


def names(actions):
    return json.loads(actions.variables["AGENTS_ON"])
