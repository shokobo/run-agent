"""A GitHub login for one agent: one repository, the rights in its definition, one hour."""
import base64
import contextlib
import json
import os
import re
import subprocess
import time
import urllib.parse

import programs
from common import NO_KEY, Refused, Stop, call, text_of, whole

API = "https://api.github.com"
ORGANIZATION = "shokobo"  # it owns the app of every agent
CLIENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}


def ours(record):
    owner = record.get("owner")
    return isinstance(owner, dict) and str(owner.get("login")).lower() == ORGANIZATION.lower()


def client_of(name, login):
    """The client id of an agent's app, which GitHub gives for its name. `login` is the run's own: without
    one, GitHub answers 60 times an hour for the whole machine."""
    what = f"the GitHub app {name}"
    if not login:
        raise Stop(NO_KEY, f"{what}: the job's GITHUB_TOKEN is needed to look it up, or --github-app")
    try:
        record = call(what, "GET", f"{API}/apps/{urllib.parse.quote(name, safe='')}", login, headers=HEADERS)
    except Refused as e:
        raise Stop(NO_KEY, f"{what}: there is none that everybody can see; `scripts/agent setup` makes it" if e.status == 404 else str(e)) from None
    return client_in(name, record)


def client_in(name, record):
    """The client id in what GitHub says of the app with this name, if that is one of ours."""
    what = f"the GitHub app {name}"
    if record.get("slug") != name or not ours(record):
        raise Stop(NO_KEY, f"{what}: it does not belong to {ORGANIZATION}, so it is not used")
    client = record.get("client_id")
    if not isinstance(client, str) or not CLIENT.fullmatch(client):
        raise Stop(NO_KEY, f"{what}: no usable answer")
    return client


def app_login(app, key_file):
    """A note that says "I am this app", good for 8 minutes. openssl signs it: Python cannot."""
    def b64(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=")
    now = int(time.time())
    note = b".".join(b64(json.dumps(part).encode()) for part in (
        {"alg": "RS256", "typ": "JWT"}, {"iat": now - 60, "exp": now + 480, "iss": app}))
    try:
        with whole(note) as end:
            signed = programs.run(["openssl", "dgst", "-sha256", "-sign", str(key_file)], 30, stdin=end, env={"PATH": os.environ.get("PATH", os.defpath)})
    except (OSError, subprocess.TimeoutExpired):
        raise Stop(NO_KEY, "openssl could not be run") from None
    if signed.returncode or not signed.stdout:
        raise Stop(NO_KEY, "the GitHub app's key cannot sign")
    return (note + b"." + b64(signed.stdout)).decode()


def exactly(made, repository, rights):
    """Whether GitHub gave what was asked for and no more."""
    given, reaches = made.get("permissions"), made.get("repositories")
    if not isinstance(given, dict) or not isinstance(reaches, list):
        return False
    # GitHub adds this one to every login. It shows that a repository is there, not what is in it.
    given = {k: v for k, v in given.items() if (k, v) != ("metadata", "read") or k in rights}
    names = [r.get("full_name") if isinstance(r, dict) else None for r in reaches]
    return (given == rights and made.get("repository_selection") == "selected"
            and [str(name).lower() for name in names] == [repository.lower()])


def end(token):
    call("ending the login", "DELETE", f"{API}/installation/token", token, headers=HEADERS)


def login(app, key_file, repository, owner, rights):
    signed = app_login(app, key_file)
    try:
        what = "the GitHub app's place in the repository"
        # Asked for by the repository: anyone may install a public app, so there can be others.
        place = call(what, "GET", f"{API}/repos/{repository}/installation", signed, headers=HEADERS)
        installation, account = place.get("id"), place.get("account")
        if type(installation) is not int or not isinstance(account, dict):
            raise Refused(f"{what}: no usable answer")
        if account.get("id") != owner:
            raise Refused(f"{what}: it belongs to another owner than the repository of this run")
        what = "a GitHub login with the definition's rights"
        made = call(what, "POST", f"{API}/app/installations/{installation}/access_tokens", signed,
                    {"repositories": [repository.split("/")[1]], "permissions": rights}, HEADERS)
        token = text_of(made, "token", what)
    except Refused as e:
        raise Stop(NO_KEY, str(e)) from None
    if not exactly(made, repository, rights):
        with contextlib.suppress(Refused):  # then it ends by itself, within the hour
            end(token)
        raise Stop(NO_KEY, "GitHub gave a login with other rights or repositories than asked for; it was not used")
    return token
