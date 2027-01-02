"""What the person at the terminal can read on GitHub, with the login that `gh` keeps. It only reads; the
two things that change something are in changes.py."""
import json
import re
import subprocess
import urllib.parse

import programs
from common import NO_KEY, Refused, Stop, limited_until, refusal, text_of
from settings import CONFIG

LIMIT = 60  # seconds for one answer


def answered(what, *args, stdin=subprocess.DEVNULL):
    """(status, headers, body) of one call with `gh api`."""
    try:
        ran = programs.run(["gh", "api", "--include", "--hostname", "github.com", *args], LIMIT, stdin=stdin)
    except (OSError, subprocess.TimeoutExpired):
        raise Refused(f"{what}: gh gave no answer") from None
    head, _, body = ran.stdout.partition(b"\r\n\r\n")
    first, *rows = head.decode("latin-1").splitlines() or [""]
    status = re.match(r"HTTP/[0-9.]+ ([0-9]{3})\b", first)
    if not status or status[1].startswith("2") and ran.returncode:
        raise Refused(f"{what}: gh gave no answer. Look at: gh auth status")
    return int(status[1]), {name.lower(): value.strip() for name, _, value in (row.partition(":") for row in rows)}, body


def read(what, path, accept="application/vnd.github+json"):
    """(headers, body)"""
    status, headers, body = answered(what, "--method", "GET", "-H", f"Accept: {accept}", path)
    if status != 200:
        raise refusal(what, status, limited_until(status, headers))
    return headers, body


def gh(what, path, accept="application/vnd.github+json"):
    return read(what, path, accept)[1]


def parsed(what, body, form=dict):
    try:
        answer = json.loads(body)
    except ValueError:
        answer = None
    if not isinstance(answer, form):
        raise Refused(f"{what}: no usable answer")
    return answer


def gh_json(what, path, form=dict):
    return parsed(what, gh(what, path), form)


def who(what="who you are on GitHub"):
    """The number and name of whose login it is. An app's login gets no answer to this, or is a Bot."""
    try:
        user = gh_json(what, "user")
    except Refused as e:
        if e.until or e.status not in (401, 403):
            raise
        user = {}
    if user.get("type") != "User" or type(user.get("id")) is not int or not isinstance(user.get("login"), str):
        raise Stop(NO_KEY, "gh has no login of a person here. Look at: gh auth status. If GH_TOKEN or GITHUB_TOKEN is set, unset it")
    return user["id"], user["login"]


def product_file(name):
    """(commit, data): the tip of the product's `main`, and its .agents/config.yml there."""
    commit = text_of(gh_json(f"{name}, main", f"repos/{name}/commits/main"), "sha", f"{name}, main")
    return commit, gh(f"{CONFIG} on main of {name}", f"repos/{name}/contents/{CONFIG}?ref={urllib.parse.quote(commit)}", "application/vnd.github.raw+json")
