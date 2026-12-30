"""All that `agent setup` changes with the person's own login on GitHub: it starts the agent's workflow, and
sets one variable. Everything else there is a click of theirs."""
import json

import person
from common import Refused, limited_until, refusal, whole
from look import plain

VERSION = "2026-03-10"  # of GitHub's API: from it on, the start of a workflow is answered with the run's number


def send(what, method, path, body):
    with whole(json.dumps(body).encode()) as end:
        status, headers, said = person.answered(what, "--method", method, "-H", "Accept: application/vnd.github+json", "-H", f"X-GitHub-Api-Version: {VERSION}",
                                                "--input", "-", path, stdin=end)
    if 200 <= status < 300:
        return said
    no = refusal(what, status, limited_until(status, headers))
    try:  # nothing secret was sent, so GitHub's own words can be shown
        words = plain(json.loads(said)["message"])
    except (ValueError, KeyError, TypeError):
        raise no from None
    raise Refused(f"{no}, \"{words}\"", status, no.until)


def start(repository, workflow):
    """Starts the workflow on main, without any input. The number of its run, or None if GitHub did not say it."""
    said = send("starting the workflow", "POST", f"repos/{repository}/actions/workflows/{workflow}/dispatches", {"ref": "main"})
    try:
        number = json.loads(said)["workflow_run_id"]
    except (ValueError, KeyError, TypeError):
        return None
    return number if type(number) is int else None


def set_variable(repository, name, value, there):
    """`there` is whether the repository has it already."""
    path = f"repos/{repository}/actions/variables"
    send(f"setting {name}", *(("PATCH", f"{path}/{name}") if there else ("POST", path)), {"name": name, "value": value})
