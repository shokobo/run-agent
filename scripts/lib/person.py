"""What the person at the terminal can read on GitHub, with the login that `gh` keeps. It only reads."""
import json
import re
import subprocess

from common import NO_KEY, Refused, Stop, limited_until, refusal


def gh(what, path, accept="application/vnd.github+json"):
    try:
        ran = subprocess.run(["gh", "api", "--include", "--hostname", "github.com", "--method", "GET", "-H", f"Accept: {accept}", path],
                             stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        raise Refused(f"{what}: gh gave no answer") from None
    head, _, body = ran.stdout.partition(b"\r\n\r\n")
    first, *rows = head.decode("latin-1").splitlines() or [""]
    status = re.match(r"HTTP/[0-9.]+ ([0-9]{3})\b", first)
    if not status:
        raise Refused(f"{what}: gh gave no answer. Look at: gh auth status")
    if status[1] != "200" or ran.returncode:
        headers = {name.lower(): value.strip() for name, _, value in (row.partition(":") for row in rows)}
        raise refusal(what, int(status[1]), limited_until(int(status[1]), headers))
    return body


def gh_json(what, path, form=dict):
    try:
        answer = json.loads(gh(what, path))
    except ValueError:
        answer = None
    if not isinstance(answer, form):
        raise Refused(f"{what}: no usable answer")
    return answer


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
