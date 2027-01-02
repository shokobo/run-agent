"""What `agent create` has to know of a new agent, and cannot work out: one entry of QUESTIONS for each
answer, with the same check for what a person types and for what a file holds."""
import json
import re
from typing import Callable, NamedTuple

from common import NAME
from identities import KINDS, rights

# Lower-case words, as in the names of the product's values: PRODUCT_ZULIP_<ROLE>_CHANNEL.
ROLE = re.compile(r"[a-z]+(_[a-z]+)*")
MODELS = ("opus", "sonnet", "haiku", "fable")
MODEL = re.compile("|".join(MODELS) + r"|claude-[a-z0-9]+([.-][a-z0-9]+)*")
LABEL = r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}"
RUNNER = re.compile(rf"{LABEL}|\[{LABEL}(, {LABEL})*\]|\$\{{\{{ vars\.[A-Za-z_][A-Za-z0-9_]{{0,99}} \}}\}}")
# What readers of YAML, old ones too, take for nothing, yes or no, a number or a date if it stands without quotes.
NOT_TEXT = re.compile(r"(?i:null|true|false|yes|no|on|off|y|n)|[0-9][0-9a-fxo_.:tz-]*", re.I)
TEXT_MOST = 100_000  # characters
CLAUDE = "claude"  # the key that every agent has: Claude's login

# The rights that an app can have on a repository, as GitHub names them: "app-permissions" in
# https://github.com/github/rest-api-description. A right with a typing mistake would be found only when
# the app is made.
RIGHTS = ("actions", "administration", "artifact_metadata", "attestations", "checks", "code_quality", "codespaces", "contents",
          "dependabot_secrets", "deployments", "discussions", "environments", "issues", "merge_queues", "metadata", "packages",
          "pages", "pull_requests", "repository_custom_properties", "repository_hooks", "repository_projects",
          "secret_scanning_alerts", "secrets", "security_events", "single_file", "statuses", "vulnerability_alerts", "workflows")

# What an agent could do with a right, if it was fooled or wrong, where that is more than the right's name
# says. Who may write may read too. From https://docs.github.com/en/rest/authentication/permissions-required-for-github-apps
FAR = {
    "actions": {"read": "read the logs and files of every workflow run, which can hold more than the repository shows",
                "write": "start every workflow of the repository, a deploy too, with all that the workflow may do, and cancel runs"},
    "administration": {"write": "change the repository's rules and who has access, and delete the repository"},
    "attestations": {"write": "vouch for where a build came from, which those who check it rely on"},
    "checks": {"write": "report a check as passed that a rule for merging waits for, if the rule does not say which app has to report it"},
    "codespaces": {"write": "create machines in the cloud that hold the repository and cost money"},
    "contents": {"write": "push to every branch that no rule protects, main too, merge pull requests, and delete branches and releases"},
    "dependabot_secrets": {"write": "replace the secrets that Dependabot's updates use"},
    "deployments": {"write": "start workflows that wait for a deployment"},
    "environments": {"write": "remove what protects an environment, and change its variables and secrets"},
    "merge_queues": {"write": "change what waits to be merged into a protected branch"},
    "packages": {"write": "replace packages that others install"},
    "pages": {"write": "change what the repository's site shows"},
    "pull_requests": {"write": "approve pull requests of others, which may be all that a merge waits for"},
    "repository_custom_properties": {"write": "change the properties by which an organization can choose the repositories that its rules hold for"},
    "repository_hooks": {"read": "read where the repository's events are sent, and what was sent there",
                         "write": "have everything that happens in the repository sent to an address of its choice"},
    "secret_scanning_alerts": {"read": "read every key and password that GitHub has found in the repository, in full", "write": "close the alerts about them"},
    "secrets": {"write": "replace the secrets that the repository's workflows use"},
    "security_events": {"read": "read which weaknesses were found in the code, before they are corrected",
                        "write": "close those alerts, and report results that a rule for merging may wait for"},
    "statuses": {"write": "report a status as good that a rule for merging waits for"},
    "vulnerability_alerts": {"read": "read which known weaknesses the repository's dependencies have", "write": "close those alerts"},
    "workflows": {"write": "with contents: write, change what the workflows do, and so reach every secret that they are given"},
}
# The others, whose names say it all. A right is in the one list or in the other: a test holds that.
PLAIN = {
    "read": ("administration", "artifact_metadata", "attestations", "checks", "code_quality", "codespaces", "contents", "dependabot_secrets", "deployments", "discussions",
             "environments", "issues", "merge_queues", "metadata", "packages", "pages", "pull_requests", "repository_custom_properties", "repository_projects", "secrets",
             "single_file", "statuses"),
    "write": ("artifact_metadata", "code_quality", "discussions", "issues", "metadata", "repository_projects", "single_file"),
}
NO_KEY = ("no", "none", "nothing", "null")  # said for "no other key", and not meant as the name of one


def levels(name):
    """What can be given of a right."""
    return ("write",) if name == "workflows" else ("read", "write")


class Event(NamedTuple):
    """Something that happens on GitHub. Only such whose workflow is always main's own copy: in that of a
    pull request, `pull_request` for one, whoever opened it could write what is started."""
    kinds: tuple | None  # GitHub's activity types. None: it is the end of a run of the workflows that are named
    numbers: dict  # word for the task -> the expression with GitHub's own number. Never a title, a text or a branch's name

    @property
    def field(self):
        return "types" if self.kinds else "workflows"


# https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows
EVENTS = {
    "issue_comment": Event(("created", "edited", "deleted"), {"issue": "github.event.issue.number", "comment": "github.event.comment.id"}),
    "issues": Event(("opened", "edited", "deleted", "transferred", "pinned", "unpinned", "closed", "reopened", "assigned", "unassigned", "labeled",
                     "unlabeled", "locked", "unlocked", "milestoned", "demilestoned", "typed", "untyped"), {"issue": "github.event.issue.number"}),
    "pull_request_target": Event(("opened", "reopened", "ready_for_review", "synchronize", "closed", "labeled", "unlabeled", "edited", "assigned", "unassigned",
                                  "converted_to_draft", "locked", "unlocked", "milestoned", "demilestoned", "review_requested", "review_request_removed",
                                  "auto_merge_enabled", "auto_merge_disabled", "enqueued", "dequeued"), {"pull request": "github.event.pull_request.number"}),
    "discussion": Event(("created", "edited", "deleted", "transferred", "pinned", "unpinned", "labeled", "unlabeled", "locked", "unlocked",
                         "category_changed", "answered", "unanswered"), {"discussion": "github.event.discussion.number"}),
    "workflow_run": Event(None, {"run": "github.event.workflow_run.id"}),
}
BRANCHS_OWN = ("push", "pull_request", "pull_request_review", "pull_request_review_comment", "create", "deployment", "deployment_status", "release", "merge_group")


class Wrong(Exception):
    """An answer that cannot be used. Its text is printed after the answer's name."""


class About(NamedTuple):
    """What an answer has to fit to."""
    agent: str
    marketplace_key: str | None  # a key that no agent gets
    stored: frozenset = frozenset()  # the names in the store of the keys that the product's other agents have


def shown(value):
    return json.dumps(value)[:60]


def one_line(value, most):
    if not isinstance(value, str) or not value.strip():
        raise Wrong("it must be text")
    value = value.strip()
    if not value.isprintable():
        raise Wrong("it must be one line, without control characters")
    if len(value) > most:
        raise Wrong(f"it is longer than {most} characters")
    return value


def names(value, what):
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise Wrong(f"it must be a list of {what}")
    if len(set(value)) != len(value):
        raise Wrong("one is listed twice")
    return value


def yes_or_no(value, _):
    if type(value) is not bool:
        raise Wrong("it must be true or false")
    return value


# --- What starts it ----------------------------------------------------------------------------------

FIELDS = (("minute", 0, 59, ()), ("hour", 0, 23, ()), ("day of the month", 1, 31, ()),
          ("month", 1, 12, ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")),
          ("day of the week", 0, 6, ("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT")))
SHORTEST = 5  # minutes between two starts: GitHub takes no shorter schedule


def times(text, what, low, high, words):
    """The numbers that one field of a schedule stands for."""
    def number(part):
        n = low + words.index(part.upper()) if part.upper() in words else int(part) if re.fullmatch("[0-9]{1,2}", part) else -1
        if not low <= n <= high:
            raise Wrong(f'the {what} "{text}" is not from {low} to {high}')
        return n
    found = set()
    for part in text.split(","):
        m = re.fullmatch(r"(\*|[0-9A-Za-z]+(?:-[0-9A-Za-z]+)?)(?:/([0-9]{1,2}))?", part)
        if not m or m[2] and int(m[2]) == 0:
            raise Wrong(f'the {what} "{text}" is not in the form of a schedule')
        first, _, last = ("-" if m[1] == "*" else m[1]).partition("-")
        start = number(first) if first else low
        end = number(last) if last else high if m[1] == "*" or m[2] else start
        if end < start:
            raise Wrong(f'the {what} "{text}" ends before it begins')
        found.update(range(start, end + 1, int(m[2] or 1)))
    return found


def schedule(value):
    """A time of day, or the five fields that GitHub takes."""
    if not isinstance(value, str):
        raise Wrong("schedule must be text, such as \"12:40\" or \"40 12 * * 1\"")
    if m := re.fullmatch(r"([01]?[0-9]|2[0-3]):([0-5][0-9])", value.strip()):
        return f"{int(m[2])} {int(m[1])} * * *"
    fields = value.split()
    if len(fields) != len(FIELDS):
        raise Wrong(f"the schedule {shown(value)} is neither a time such as 12:40 nor five fields such as 40 12 * * 1")
    minutes, hours, *_ = [times(text, *field) for text, field in zip(fields, FIELDS)]
    starts = sorted(hour * 60 + minute for hour in hours for minute in minutes)
    if any(b - a < SHORTEST for a, b in zip(starts, [*starts[1:], starts[0] + 24 * 60])):
        raise Wrong(f"GitHub starts nothing more often than every {SHORTEST} minutes")
    return " ".join(fields)


def events(value, agent):
    if not isinstance(value, dict) or not value:
        raise Wrong('events must be such as {"issues": ["opened"]}')
    for name, which in value.items():
        if name not in EVENTS:
            why = ": a branch's or tag's own copy of the workflow would run, so whoever wrote it could start the agent as they like" if name in BRANCHS_OWN else ""
            raise Wrong(f"the event {shown(name)} cannot start an agent{why}. Possible: {', '.join(EVENTS)}")
        event = EVENTS[name]
        if not isinstance(which, list) or not which or not all(isinstance(w, str) for w in which) or len(set(which)) != len(which):
            raise Wrong(f"{name} must be a list of different {event.field}")
        if event.kinds and (other := [w for w in which if w not in event.kinds]):
            raise Wrong(f"{name} has no type {shown(other[0])}. Possible: {', '.join(event.kinds)}")
        if name == "workflow_run":
            for workflow in which:
                one_line(workflow, 200)
                if re.search(r"[*?+!\[\]\\]", workflow):
                    raise Wrong(f"{shown(workflow)} must be the name of one workflow, not a pattern")
                if workflow.lower() in (f"agent: {agent}", f"start: {agent}"):
                    raise Wrong(f"{shown(workflow)} is this agent's own workflow, so it would start itself for ever")
    return {name: list(value[name]) for name in EVENTS if name in value}


def starts(value, about):
    """In the order of README.md."""
    if not isinstance(value, dict) or not value:
        raise Wrong('it must name at least one of schedule, asked and events, such as {"schedule": "12:40"}')
    if other := [name for name in value if name not in ("schedule", "asked", "events")]:
        raise Wrong(f"{shown(other[0])} is none of schedule, asked and events")
    found = {}
    if "schedule" in value:
        found["schedule"] = schedule(value["schedule"])
    if "asked" in value:
        if value["asked"] is not True:
            raise Wrong("asked must be true, or left out")
        found["asked"] = True
    if "events" in value:
        found["events"] = events(value["events"], about.agent)
    return found


# --- What it is, and what it gets ------------------------------------------------------------------------

def purpose(value, _):
    return one_line(value, 500)


def place(value, _):
    if value not in ("public", "product"):
        raise Wrong("it must be public or product")
    return value


def github(value, _):
    if not isinstance(value, dict):
        raise Wrong('it must be such as {"issues": "write"}, or {} for no login on GitHub')
    for name, right in value.items():
        if name not in RIGHTS:
            raise Wrong(f"GitHub has no right {shown(name)} on a repository. Possible: {', '.join(RIGHTS)}")
        if right not in levels(name):
            raise Wrong(f"{name} must be write" if name == "workflows" else f"{name} must be read or write")
    if value and not rights(value):
        raise Wrong("not rights that an agent can have")
    return dict(value)


def zulip(value, _):
    if value == {}:
        return {}
    if not isinstance(value, dict) or set(value) != {"channels", "reads"}:
        raise Wrong('it must be such as {"channels": {"owner": "the channel"}, "reads": false}, or {} for no bot')
    if type(value["reads"]) is not bool:
        raise Wrong("reads must be true or false")
    channels = value["channels"]
    if not isinstance(channels, dict) or not channels:
        raise Wrong("channels must name at least one, such as {\"owner\": \"the channel\"}")
    for role, name in channels.items():
        if not ROLE.fullmatch(role) or len(role) > 40:
            raise Wrong(f"{shown(role)} is not a word for what a channel is for, such as owner or agents")
        try:
            if one_line(name, 60) != name:
                raise Wrong("it begins or ends with a space")
        except Wrong as e:
            raise Wrong(f"the channel for {role}: {e}") from None
        if "," in name or name.upper() == "__ALL__":  # zulipmcp takes the one for two channels, the other for every one
            raise Wrong(f"the channel for {role} must be the name of one channel, without a comma")
    return {"channels": dict(channels), "reads": value["reads"]}


def stored_as(agent, key):
    """A key's name in the product's store."""
    return f"agent-{agent}-{key}"


def keys(value, about):
    for name in names(value, "names"):
        if name == CLAUDE:
            raise Wrong(f"{CLAUDE} is not to be named: every agent has it")
        if name in NO_KEY:
            raise Wrong(f"{name} would be the name of a key. For no other key leave the line empty, or give [] in a file")
        if not NAME.fullmatch(name):
            raise Wrong(f"{shown(name)} is not a name that a key can have: lower-case words of letters and digits, joined by single hyphens")
        if name == about.marketplace_key:
            raise Wrong(f"{name} reads the marketplace, and no agent gets it")
        if name in [kind.secret for kind in KINDS.values()]:
            raise Wrong(f"{name} comes with the agent's {'bot on Zulip' if name == 'zulip' else 'rights on GitHub'}, and is not named here")
        if (stored := stored_as(about.agent, name)) in about.stored:
            raise Wrong(f"{name} would be {stored} in the store of keys, and that is the key of another agent")
    return list(value)


def model(value, _):
    if not isinstance(value, str) or not MODEL.fullmatch(value):
        raise Wrong(f"it must be {', '.join(MODELS)}, or a model's full name such as claude-sonnet-4-5")
    return value


def text(value, _):
    if not isinstance(value, str) or not value.strip():
        raise Wrong("it must be text")
    if len(value) > TEXT_MOST:
        raise Wrong(f"it is longer than {TEXT_MOST} characters")
    if other := next((c for c in value if c != "\n" and not c.isprintable()), None):
        raise Wrong(f"it holds a tab or another character that does not show (U+{ord(other):04X})")
    if value.lstrip().startswith("---"):
        raise Wrong("it must not begin with ---: the command writes what stands between such lines itself")
    return value.strip() + "\n"


def runner(value, _):
    if not isinstance(value, str) or not RUNNER.fullmatch(value):
        raise Wrong("it must be what runs-on can hold: a label, labels such as [self-hosted, agents], or a variable such as ${{ vars.AGENTS_RUNNER }}")
    if other := [label for label in value.strip("[]").split(", ") if NOT_TEXT.fullmatch(label)]:
        raise Wrong(f"the label {other[0]} would be read as something other than text in the workflow. Give the runner another label")
    return value


# --- All of them ---------------------------------------------------------------------------------------

class Question(NamedTuple):
    check: Callable  # (value, About) -> the value as it is used, or Wrong
    about: str  # what the file has to say, for an answer that is missing


QUESTIONS = {
    "purpose": Question(purpose, "what the agent is for, in one or two sentences"),
    "starts": Question(starts, "what starts it: schedule, asked, events, or several of them"),
    "definition": Question(place, "whether its definition is public, or stays in the product"),
    "github": Question(github, "its rights on GitHub, {} for none"),
    "google": Question(yes_or_no, "whether it has an account at Google"),
    "zulip": Question(zulip, "its bot on Zulip with the channels, {} for none"),
    "keys": Question(keys, f"its other keys, [] for none. {CLAUDE} is always there"),
    "model": Question(model, f"the model: {', '.join(MODELS)}, or a full name"),
}
# Worked out or drafted if they are not given.
OPTIONAL = {"instructions": text, "page": text, "runs_on": runner}


class Unusable(Exception):
    """`problems`: one line for each answer that is missing or wrong."""

    def __init__(self, problems):
        super().__init__("the answers cannot be used")
        self.problems = problems


def read_file(data):
    def once(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError
        return dict(pairs)
    try:
        given = json.loads(data.decode("utf-8"), object_pairs_hook=once)
    except (ValueError, RecursionError):
        raise Unusable(["it is not JSON, or an answer is given twice"]) from None
    if not isinstance(given, dict):
        raise Unusable(["it is not a JSON object with a field for each answer"])
    return given


def check_all(given, about):
    """All of them, each as it is used. Every one that is missing or wrong is named at once."""
    found, problems = {}, [f"{shown(name)}: there is no such answer" for name in given if name not in QUESTIONS and name not in OPTIONAL]
    for name, question in QUESTIONS.items():
        if name not in given:
            problems.append(f"{name} is missing: {question.about}")
    for name, check in {**{name: q.check for name, q in QUESTIONS.items()}, **OPTIONAL}.items():
        if name in given:
            try:
                found[name] = check(given[name], about)
            except Wrong as e:
                problems.append(f"{name}: {e}")
    if problems:
        raise Unusable(problems)
    return found
