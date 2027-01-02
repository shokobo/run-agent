"""An agent's keys in the product's store, seen and written with the login of the person who sets the
agent up. Only the store's own script knows which store it is. No key is printed, and none is written to
a file: they are passed on in memory only."""
import json
import os
import re
import shlex
import subprocess
from typing import NamedTuple

import programs
from common import NO_PLACE, NO_PLUGIN, NO_RIGHT, NOT_UNDERSTOOD, SIGN_IN, UNUSABLE, Refused, Stop, moment, whole
from identities import KINDS
from keys import STORES
from look import Check

APP, ZULIP = KINDS["github_app"].secret, KINDS["zulip_bot"].secret
AGAIN = "Then run the same command again."
LIMIT = 400  # seconds for one call of the store's script, which may ask the store three times
SIGN_IN_WAIT = 15 * 60  # seconds for a person's sign-in
SET_UP = f"Apply the product's own set-up of the store first: it makes the agent's accounts, and a place for each key. {AGAIN}"
FAULT = ("This is a fault of this command, and nothing that you can correct. Running it again ends the same way. "
         "Report it to the people who keep shokobo/run-agent, with what this command printed.")
# Where a person gets a new one. Of any other key, the agent's plugin says it.
MADE = {
    "claude": "To make a new one, run: claude setup-token. It ends by printing the token.",
    ZULIP: "Zulip gives it out: your picture or the gear > Settings > Bots, the agent's own bot, \"Manage bot\", \"Zuliprc configuration\", download. "
           "Its type must be \"Generic bot\".",
}


class Told(Refused):
    """The store's script said no. `code` is how it ended, `then` what the script says to do about it."""

    def __init__(self, text, code, then=""):
        super().__init__(text)
        self.code, self.then = code, then or (FAULT if code == NOT_UNDERSTOOD else "")

    def not_read(self, says):
        """The Check for what could not be asked because of this."""
        then = self.then if self.code == NOT_UNDERSTOOD else f"{self.then} {AGAIN}" if self.then else "" if self.code == SIGN_IN else "Run the same command again in a few minutes. What is done stays done."
        return Check(says, (str(self),), None, then, asked=False, sign_in=self.code == SIGN_IN, refused=self.code == NO_RIGHT)


def printable(said):
    return "".join(c if c.isprintable() else " " for c in said.decode("utf-8", "replace").strip())[:400]


class Version(NamedTuple):
    number: int
    state: str  # enabled, disabled or destroyed
    made: float


class Stored:
    def __init__(self, config, agent, wants, plugin):
        self.script, self.agent, self.plugin = STORES / config.store, agent, plugin
        if not self.script.is_file():
            raise Stop(NO_PLUGIN, ".agents/config.yml, store: there is no store of this kind")
        self.env = {**os.environ, "STORE_AGENT": agent, "STORE_SETTINGS": json.dumps(config.store_settings)}
        self.identities = [name for name in wants.identities if KINDS[name].secret is None]  # the store itself signs these in
        brought = [kind.secret for name, kind in KINDS.items() if name in wants.identities and kind.secret]
        self.keys = sorted(brought, key=lambda key: key != APP) + list(wants.secrets)  # the one that this command stores comes first
        self.found, self.zuliprc, self.where = [], None, ""
        self.replaced, self.not_destroyed = [], None  # the versions of the app's key to destroy, and why that did not come about
        self.holds = False  # whether a key of the app is there that is not the one on this machine; None: not known

    # --- The store's script

    def run(self, *args, key=b""):
        try:
            with whole(key) as end:
                ran = programs.run([str(self.script), "person", *args], LIMIT, stdin=end, env=self.env)
        except (OSError, subprocess.TimeoutExpired):
            raise Told("the store's script did not run to its end", 1) from None
        if ran.returncode:
            says, _, then = ran.stderr.strip().partition(b"\n")
            raise Told(printable(says) or "the store's script failed", ran.returncode, printable(then))
        return ran.stdout

    def sign_in(self):
        """In the person's terminal. Whether it ended well."""
        try:
            return programs.run([str(self.script), "person", "login"], SIGN_IN_WAIT, env=self.env, terminal=True).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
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
                return unusable(e)
            return e.not_read(says)

    def look(self, key_file):
        """A Check for the accounts and for each key. `key_file` is where the GitHub app's key is on this machine."""
        self.zuliprc = None
        try:
            self.where = printable(self.run("where"))
        except Told:
            self.where = ""  # then nothing is stored, and the lines below say why
        says = f"the accounts that {self.agent} signs in with"

        def accounts():
            self.run("place", *self.identities)
        self.found = [self.check(says, " are there", accounts, lambda e: Check(says, (str(e),), None, f"{e.then} {AGAIN}".lstrip()))]
        for key in self.keys:
            self.found.append(self.app_key(key_file) if key == APP else self.other_key(key))
        return self.found

    def app_key(self, file):
        name = self.name(APP)
        says = f"the key {name}"
        self.holds = None

        def not_yet(e):
            self.holds = False
            return Check(says, (str(e),), None, missing=True, ours=True)

        def ask():
            there = self.run("read", name)
            self.holds = True
            try:
                mine = file.read_bytes()
            except FileNotFoundError:
                return Check(says, (f"a key is stored as {name}, and none is on this machine to compare it with",), None, ours=True)
            except OSError as e:
                return Check(says, (f"{file} cannot be read: {e.strerror}",), None, f"Correct this. {AGAIN}")
            self.holds = there != mine
            return Check(says, (f"another key is stored as {name}",), None, ours=True) if self.holds else None
        found = self.check(says, " is stored: it is the one of its GitHub app", ask, not_yet)
        if found.unset:
            self.holds = False
        return found

    def fetched(self, file):
        """How a person puts the stored key of the app on this machine."""
        try:
            line = printable(self.run("copy", self.name(APP)))
        except Refused as e:
            line = f"(the store does not say how: {e})"
        folder, file = shlex.quote(str(file.parent)), shlex.quote(str(file))
        return (f"The store has a key for this app, which may be the one that works. Do not delete the app. Put that key on this machine, with this line:\n"
                f"      (umask 077 && mkdir -p {folder} && {line.replace('FILE', file)})\n      {AGAIN}")

    def other_key(self, key):
        name = self.name(key)
        says = f"the key {name}"

        def ask():
            value = self.run("read", name)
            if key == ZULIP:
                self.zuliprc = value
        return self.check(says, " is stored, enabled and not empty", ask, lambda e: Check(says, (str(e),), None, self.new_one(key), missing=True))

    def new_one(self, key):
        """How a person gets a new key and stores it. This command never asks for one."""
        try:
            line = printable(self.run("line", self.name(key)))
        except Refused as e:
            line = f"(the store does not say how: {e})"
        made = MADE.get(key) or f"What it is and where it is made, the agent's plugin says: {self.plugin}"
        return (f"{made} Save it in a file that only you can open, with nothing else in it. "
                f"This stores it, with the file's path in place of FILE:\n      {line}\n      {AGAIN}")

    @property
    def signed_out(self):
        return any(c.sign_in for c in self.found)

    @property
    def wants_sign_in(self):
        """Why the person has to sign in, or with another account, before anything else. Else nothing. An account
        that may see a part is the right one, and lacks a right: then the line says which."""
        if self.signed_out or all(c.refused for c in self.found):
            return next(c.differs[0] for c in self.found if c.sign_in or c.refused)
        return ""

    # --- The one key that this command stores

    @property
    def app_key_waits(self):
        return any(c.ours for c in self.found)

    @property
    def ready(self):
        """Whether everything has its place. Nothing is stored before that is known."""
        return bool(self.found and self.where) and all(c.asked and not c.unset for c in self.found)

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

    # --- The versions that it replaced

    def versions(self, name):
        """All of them, the newest first, which is the one that a run gets."""
        what, found = f"the versions of {name}", []
        try:
            for row in self.run("versions", name).decode().splitlines():
                number, state, made = row.split(" ")
                if not re.fullmatch("[1-9][0-9]{0,17}", number) or state not in ("enabled", "disabled", "destroyed"):
                    raise ValueError
                found.append(Version(int(number), state, moment(made, what)))
        except Told:
            raise
        except (ValueError, Refused):
            raise Told(f"{what}: the store's script gave an answer that this command does not understand", NOT_UNDERSTOOD) from None
        if [v.number for v in found] != sorted({v.number for v in found}, reverse=True) or [v.made for v in found] != sorted((v.made for v in found), reverse=True):
            raise Told(f"{what}: their order is not clear", NOT_UNDERSTOOD)
        return found

    def newest(self):
        """{key: its newest version} of each of the agent's keys."""
        found = {}
        for key in self.keys:
            versions = self.versions(self.name(key))
            if not versions:
                raise Refused(f"the versions of {self.name(key)}: there is none")
            found[key] = versions[0]
        return found

    def to_destroy(self, key_file, used=None):
        """The older versions of the app's key that hold another key. Raises, and so gives none, if one of them
        could not be read, or if the newest is not the key on this machine, or not the one that was `used`."""
        name = self.name(APP)
        versions, key = self.versions(name), key_file.read_bytes()
        if not versions or versions[0].state != "enabled" or self.run("read", name, str(versions[0].number)) != key:
            raise Refused(f"the newest version of {name} is not the key on this machine")
        if used is not None and versions[0].number != used:
            raise Refused(f"the test used version {used} of {name}, and the newest is {versions[0].number}")
        found = []
        for version in versions[1:]:
            if version.state == "disabled":  # the store gives out no such version, so nobody can say what it holds
                raise Told(f"version {version.number} of {name} is disabled, so it cannot be compared with the one in use", UNUSABLE, self.line(version.number))
            if version.state == "enabled" and self.run("read", name, str(version.number)) != key:
                found.append(version.number)
        return found

    def line(self, number):
        """How a person destroys that version."""
        try:
            return f"If you do not need it, run this line, which cannot be undone:\n      {printable(self.run('line', self.name(APP), str(number)))}\n     "
        except Refused as e:
            return f"The store does not say how to destroy it: {e}."

    def older(self, key_file):
        """A Check for them. Until a test has passed they stay: the agent may be at work with one."""
        name, self.replaced = self.name(APP), []
        says = f"no version of {name} is left that was replaced"
        if self.not_destroyed:
            return self.not_destroyed.not_read(says)._replace(asked=True)
        try:
            self.replaced = self.to_destroy(key_file)
        except Told as e:
            return e.not_read(says)._replace(asked=e.code == UNUSABLE)
        except (Refused, OSError) as e:
            return Check(says, (str(e) if isinstance(e, Refused) else f"{key_file} cannot be read: {e.strerror}",), None, AGAIN, asked=False)
        return Check(says, (f"replaced, and still there: version {listed(self.replaced)}",), None, ours=True, does=f"it destroys them, once {self.agent} has passed a test with the newest one") if self.replaced else Check(says)

    def destroy(self, key_file, used, say):
        """Destroys them after a test that passed and `used` that version. All is read again first."""
        self.not_destroyed, number = None, None
        try:
            for number in self.to_destroy(key_file, used):
                self.run("destroy", self.name(APP), str(number))
                say(f"Version {number} of {self.name(APP)} is destroyed.")
        except (Refused, OSError) as e:
            text = str(e) if isinstance(e, Refused) else f"{key_file} cannot be read: {e.strerror}"
            then = [part for part in (getattr(e, "then", ""), self.line(number) if number else "") if part]
            self.not_destroyed = Told(f"{f'version {number} was not destroyed: ' if number else 'nothing was destroyed: '}{text}",
                                      NOT_UNDERSTOOD if getattr(e, "code", 0) == NOT_UNDERSTOOD else UNUSABLE, " ".join(then))
            say(f"{str(self.not_destroyed)[:1].upper()}{str(self.not_destroyed)[1:]}.")


def listed(numbers):
    return ", ".join(map(str, sorted(numbers)))
