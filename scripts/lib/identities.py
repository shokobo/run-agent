"""The systems in which an agent can have an identity of its own. Each is one entry of KINDS: a new
system is a new entry, and its line in README.md. `check` and `bring` hold for every entry, so that
none can put a login in a secret's place or read a key that it does not declare."""
import re
from pathlib import Path
from typing import Callable, NamedTuple

import github
from common import NAME, NO_KEY, NO_PLUGIN, Stop


class Run(NamedTuple):
    """What a login can be made from. No entry gets the store: `bring` reads the one key it declares."""
    sign_in: Callable  # the name of an identity -> the login that the store gives for it
    app: str | None  # the client id of the agent's GitHub app, if it has one
    repository: str
    owner: int | None  # the number of the repository's owner
    outside: Path  # the folder that the container never sees
    write: Callable = Path.write_bytes  # how a key is put there


class Kind(NamedTuple):
    accepts: Callable  # whether the definition may hold this under the kind's name
    says: str  # what it may hold, for a refusal
    login: Callable  # (Run, what the definition holds, the key) -> the login for the container
    secret: str | None = None  # the key that the store keeps for it; no agent can list it
    given: bool = False  # whether that key is itself the login, which then does not end. Otherwise it
    # never goes in, and the login that is made with it ends LIFETIME later and is renewed


def rights(holds):
    # Without a right there would be nothing to ask for, and GitHub takes that as "all the app has".
    return isinstance(holds, dict) and bool(holds) and all(
        re.fullmatch("[a-z_]{1,60}", k) and v in ("read", "write") for k, v in holds.items())


def nothing(holds):
    return holds == {}


def github_login(run, holds, key):
    if run.owner is None:
        raise Stop(NO_KEY, "the definition has the identity github_app, so --owner-id is needed")
    file = run.outside / "github-app"
    if key is not None:  # a renewal finds it there
        run.write(file, key)
    return github.login(run.app, file, run.repository, run.owner, holds).encode()


# In this order. GitHub is last, so that no login is left alive there when something else stops the run.
KINDS = {
    "gcp_service_account": Kind(nothing, "{}: its rights are set in Google Cloud",
                                lambda run, holds, key: run.sign_in("gcp_service_account")),
    "zulip_bot": Kind(nothing, "{}: its rights are set in Zulip", lambda run, holds, key: key, secret="zulip", given=True),
    "github_app": Kind(rights, "at least one right, each read or write", github_login, secret="github-app"),
}


def check(kinds):
    """Stops if an entry could weaken the others, or itself."""
    declared = [kind.secret for kind in kinds.values() if kind.secret is not None]
    for name, kind in kinds.items():
        # A login's file stands beside the secrets' files, and a secret's name has no underscore.
        if NAME.fullmatch(name) or not re.fullmatch("[a-z0-9]+(_[a-z0-9]+)+", name):
            raise Stop(NO_PLUGIN, "an identity's name must be words joined by underscores")
        if kind.secret is not None and (not NAME.fullmatch(kind.secret) or declared.count(kind.secret) > 1):
            raise Stop(NO_PLUGIN, f"the identity {name} must declare a key of its own")
        if kind.given and kind.secret is None:
            raise Stop(NO_PLUGIN, f"the identity {name} gives a key that it does not declare")


def bring(name, holds, run, store=None):
    """The login of one identity, for the container. A renewal reads no key, and gives no `store`."""
    kind = KINDS[name]
    key = None if kind.secret is None or store is None else store.read(kind.secret, given=kind.given)
    login = kind.login(run, holds, key)
    if not login.strip():
        raise Stop(NO_KEY, f"there is no login for {name}")
    return login
