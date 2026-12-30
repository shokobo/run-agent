"""An agent's keys in the product's store, seen and written with the login of the person who sets the
agent up. Only the store's own script knows which store it is. No key is printed, and none is written to
a file: they are passed on in memory only."""
import json
import os
import subprocess

from common import NO_PLACE, NO_PLUGIN, SIGN_IN, UNUSABLE, Refused, Stop, whole
from identities import KINDS
from keys import STORES
from look import Check

APP, ZULIP = KINDS["github_app"].secret, KINDS["zulip_bot"].secret
AGAIN = "Then run the same command again."
SET_UP = f"Apply the product's own set-up of the store first: it makes the agent's accounts, and a place for each key. {AGAIN}"
# Where a person gets a new one. Of any other key, the agent's plugin says it.
MADE = {
    "claude": "To make a new one, run: claude setup-token. It ends by printing the token.",
    ZULIP: "Zulip gives it out: your picture or the gear > Settings > Bots, the agent's own bot, \"Manage bot\", \"Zuliprc configuration\", download. "
           "Its type must be \"Generic bot\".",
}


class Told(Refused):
    """The store's script said no. `code` is how it ended."""

    def __init__(self, text, code):
        super().__init__(text)
        self.code = code


def printable(said):
    return "".join(c if c.isprintable() else " " for c in said.decode("utf-8", "replace").strip())[:400]


class Stored:
    def __init__(self, config, agent, wants, plugin):
        self.script, self.agent, self.plugin = STORES / config.store, agent, plugin
        if not self.script.is_file():
            raise Stop(NO_PLUGIN, ".agents/config.yml, store: there is no store of this kind")
        self.env = {**os.environ, "STORE_AGENT": agent, "STORE_SETTINGS": json.dumps(config.store_settings)}
        self.identities = [name for name in wants.identities if KINDS[name].secret is None]  # the store itself signs these in
        brought = [kind.secret for name, kind in KINDS.items() if name in wants.identities and kind.secret]
        self.keys = sorted(brought, key=lambda key: key != APP) + list(wants.secrets)  # the one that this command stores comes first
        self.found, self.zuliprc = [], None

    # --- The store's script

    def run(self, *args, key=b""):
        try:
            with whole(key) as end:
                ran = subprocess.run([str(self.script), "person", *args], env=self.env, stdin=end, capture_output=True, timeout=400)
        except (OSError, subprocess.TimeoutExpired):
            raise Told("the store's script did not run to its end", 1) from None
        if ran.returncode:
            raise Told(printable(ran.stderr) or "the store's script failed", ran.returncode)
        return ran.stdout

    def sign_in(self):
        """In the person's terminal. Whether it ended well."""
        try:
            return subprocess.run([str(self.script), "person", "login"], env=self.env).returncode == 0
        except OSError:
            return False

    def name(self, key):
        return f"agent-{self.agent}-{key}"

    # --- What is there

    def check(self, says, holds, ask, unusable):
        """`ask` gives None, or a Check of what differs. `holds` follows `says` when all is right. `unusable`
        says what to do when the store has a place for it and nothing in it that can be used."""
        try:
            return ask() or Check(says + holds)
        except Told as e:
            if e.code == NO_PLACE:
                return Check(says, (str(e),), None, SET_UP, missing=True, unset=True)
            if e.code == UNUSABLE:
                return unusable((str(e),))
            then = "Run the same command again: it then asks you to sign in." if e.code == SIGN_IN else \
                "If the line itself does not say what to do, run the same command again in a few minutes. What is done stays done."
            return Check(says, (str(e),), None, then, asked=False, sign_in=e.code == SIGN_IN)

    def look(self, key_file):
        """A Check for the accounts and for each key. `key_file` is where the GitHub app's key is on this machine."""
        self.zuliprc = None
        says = f"the accounts that {self.agent} signs in with"

        def accounts():
            self.run("place", *self.identities)
        self.found = [self.check(says, " are there", accounts, lambda differs: Check(says, differs, None, f"Do that, if the agent is to work. {AGAIN}"))]
        for key in self.keys:
            self.found.append(self.app_key(key_file) if key == APP else self.other_key(key))
        return self.found

    def app_key(self, file):
        name = self.name(APP)
        says = f"the key {name}"

        def not_yet(differs, missing=True):
            return Check(says, differs, None, "This command stores the app's key, once GitHub has accepted it and the store has a place for everything. Run it without --check.", missing=missing, ours=True)

        def ask():
            there = self.run("read", name)
            try:
                mine = file.read_bytes()
            except FileNotFoundError:
                return not_yet((f"what is stored as {name} is not the key of an app on this machine",), missing=False)
            except OSError as e:
                return Check(says, (f"{file} cannot be read: {e.strerror}",), None, f"Correct this. {AGAIN}")
            return None if there == mine else not_yet((f"another key is stored as {name}",), missing=False)
        return self.check(says, " is stored: it is the one of its GitHub app", ask, not_yet)

    def other_key(self, key):
        name = self.name(key)
        says = f"the key {name}"

        def ask():
            value = self.run("read", name)
            if key == ZULIP:
                self.zuliprc = value
        return self.check(says, " is stored, enabled and not empty", ask, lambda differs: Check(says, differs, None, self.new_one(key), missing=True))

    def new_one(self, key):
        """How a person gets a new key and stores it. This command never asks for one."""
        try:
            line = printable(self.run("line", self.name(key)))
        except Refused as e:
            line = f"(the store does not say how: {e})"
        made = MADE.get(key) or f"What it is and where it is made, the agent's plugin says: {self.plugin}"
        return (f"{made} Save it in a file that only you can open, with nothing else in it. "
                f"This stores it, with the file's path in place of FILE:\n      {line}\n      {AGAIN}")

    # --- The one key that this command stores

    @property
    def app_key_waits(self):
        return any(c.ours for c in self.found)

    @property
    def ready(self):
        """Whether everything has its place. Nothing is stored before that is known."""
        return bool(self.found) and all(c.asked and not c.unset for c in self.found)

    def keep(self, app):
        """Stores the key of the agent's app, if GitHub accepts it now. True: it is stored now. None: it was
        already there. False: GitHub does not accept it, which its own line says."""
        name, key = self.name(APP), app.key_file.read_bytes()
        if not app.key().ok or app.key_file.read_bytes() != key:
            return False
        try:
            if self.run("read", name) == key:
                return None
        except Told as e:
            if e.code != UNUSABLE:
                raise
        self.run("add", name, key=key)
        return True

    def shows(self, key_file):
        return self.app_key(key_file).ok
