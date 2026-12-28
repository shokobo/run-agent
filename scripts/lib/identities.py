"""The systems in which an agent can have an identity of its own. Each is one entry of KINDS: a new
system is a new entry, and its line in README.md."""
import re
from typing import Callable, NamedTuple

import github
from common import NO_KEY, Stop


class Run(NamedTuple):
    """What a login can be made from."""
    store: object
    app: str | None  # the client id of the agent's GitHub app
    repository: str
    owner: int | None  # the number of the repository's owner
    outside: object  # the folder that the container never sees


class Kind(NamedTuple):
    secret: str | None  # what the store keeps for it. No agent lists it: the identity brings what may be given
    accepts: Callable  # whether the definition may hold this under the kind's name
    says: str  # what it may hold, for a refusal
    login: Callable  # (Run, what the definition holds) -> the login for the container


def rights(given):
    # Without a right there would be nothing to ask for, and GitHub takes that as "all the app has".
    return isinstance(given, dict) and bool(given) and all(
        re.fullmatch("[a-z_]{1,60}", k) and v in ("read", "write") for k, v in given.items())


def nothing(given):
    return given == {}


def github_login(run, given):
    if not run.app or run.owner is None:
        raise Stop(NO_KEY, "the definition has the identity github_app, so --github-app and --owner-id are needed")
    key = run.outside / "github-app"
    key.write_bytes(run.store.read("github-app"))
    return github.login(run.app, key, run.repository, run.owner, given).encode()


def store_login(run, _):
    login = run.store.login("gcp_service_account")
    if not login.strip():
        raise Stop(NO_KEY, "the store gave no login for gcp_service_account")
    return login


# In this order. GitHub is last, so that no login is left alive there when something else stops the run.
KINDS = {
    "gcp_service_account": Kind(None, nothing, "{}: its rights are set in Google Cloud", store_login),
    "zulip_bot": Kind("zulip", nothing, "{}: its rights are set in Zulip", lambda run, _: run.store.read("zulip")),
    "github_app": Kind("github-app", rights, "at least one right, each read or write", github_login),
}
