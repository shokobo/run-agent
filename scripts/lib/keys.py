"""Where keys come from, and what may never go into the container."""
import base64
import json
import os
import re
import subprocess
from pathlib import Path

from common import NO_KEY, NO_PLUGIN, Stop

STORES = Path(__file__).resolve().parent.parent / "stores"


class Store:
    """The script that knows where keys are. It gets what it needs and nothing of the container's."""

    def __init__(self, kind, settings, agent, folder):
        self.script = STORES / kind
        if not self.script.is_file():
            raise Stop(NO_PLUGIN, ".agents/config.yml, store: there is no store of this kind")
        passed = ("PATH", "ACTIONS_ID_TOKEN_REQUEST_URL", "ACTIONS_ID_TOKEN_REQUEST_TOKEN")
        self.env = {**{k: os.environ[k] for k in passed if k in os.environ}, "STORE_FOLDER": str(folder),
                    "STORE_AGENT": agent, "STORE_SETTINGS": json.dumps(settings)}
        self.agent = agent
        self.uses, self.kept_back = {}, []  # each key read, and whether it is given; the values that are not
        self.versions = {}  # which version of each key it was, if the store said it

    def run(self, *args):
        try:
            ran = subprocess.run([str(self.script), *args], env=self.env, stdin=subprocess.DEVNULL, capture_output=True, timeout=180)
        except (OSError, subprocess.TimeoutExpired):
            raise Stop(NO_KEY, "the store's script did not run to its end") from None
        if ran.returncode:
            said = "".join(c if c.isprintable() else " " for c in ran.stderr.decode("utf-8", "replace").strip())
            raise Stop(NO_KEY, said[:300] or "the store's script failed")
        if args[0] == "read" and (m := re.fullmatch(rb"version=([1-9][0-9]{0,17})\n", ran.stderr)):
            self.versions[args[1].removeprefix(f"agent-{self.agent}-")] = int(m[1])
        return ran.stdout

    def login(self, *identity):
        return self.run("login", *identity)

    def expect(self, identities, place):
        """Nothing in a job: the store shows which accounts are there when it signs in."""

    def read(self, key, given):
        """The key. `given` says whether it is for the container; no key is both, whoever names it."""
        if self.uses.setdefault(key, given) != given:
            raise Stop(NO_PLUGIN, f"the key {key} is used outside the container, so it cannot be given to it as well")
        value = self.run("read", f"agent-{self.agent}-{key}")
        if not value.strip():
            raise Stop(NO_KEY, f"the key agent-{self.agent}-{key} is empty")
        if not given:
            self.kept_back.append(value)
        return value


def is_private_key(value):
    """A GitHub app's key among them, whatever its name in the store. GitHub gives it out in this
    form; it is found inside other text too, and in base64."""
    try:
        decoded = base64.b64decode(b"".join(value.split()), validate=True)
    except ValueError:
        decoded = b""
    return any(b"PRIVATE KEY-----" in text for text in (value, decoded))


def holds(value, kept):
    """Whether what goes in is what is kept back, or has it inside. A few letters can be in anything."""
    value, kept = value.strip(), kept.strip()
    return value == kept or len(kept) >= 16 and kept in value


def refuse_unfit(name, value, outside, kept_back=()):
    """Stops if the key or login `value` may not go into the container. Every one passes here, the
    first and the renewed. `kept_back` is what stays outside and is in no file of the folder `outside`."""
    for kept in (*kept_back, *(p.read_bytes() for p in outside.iterdir() if p.is_file())):
        if holds(value, kept):
            raise Stop(NO_PLUGIN, f"{name} would give the container what only the action may use")
    if is_private_key(value):
        raise Stop(NO_PLUGIN, f"{name} is a private key, and none goes into a container")
