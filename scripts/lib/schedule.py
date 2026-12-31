"""Whether an agent runs by itself: the repository variable AGENTS_ON, a JSON list of the agents whose
schedule is on. Each agent's workflow asks it, see README.md."""
import contextlib
import fcntl
import json
import os
import time

import changes
import person
import programs
from common import Refused, moment
from github import ORGANIZATION
from look import Check, plain

NAME = "AGENTS_ON"
SHOWS = (1, 2, 4, 8)  # seconds between looks at a value that was just set
TURN = 60  # seconds to wait for another agent's setup that is changing the list
LOGIN = ("Look at: gh auth status. Its login must be yours and needs the right to read and set the repository's variables: gh auth refresh -s repo. "
         "Then run the same command again.")
HOW = f"https://github.com/{ORGANIZATION}/run-agent#the-schedule"


class Broken(Exception):
    """What is there cannot be added to without losing something. `then` is what helps."""

    def __init__(self, text, then):
        super().__init__(text)
        self.then = then


class NotSeen(Exception):
    """The name was sent, and it is not known that the list is as it must be: GitHub took the change and does not
    show it, or never said whether it did. `said` is its own words."""

    def __init__(self, text, said=""):
        super().__init__(text)
        self.said = said


class Schedule:
    """`folder` is one for all agents of this product. `since` is when the list was last changed."""

    def __init__(self, product, agent, folder):
        self.product, self.agent, self.folder, self.refused, self.since = product, agent, folder, False, None
        self.page = f"https://github.com/{product.name}/settings/variables/actions"

    def read(self):
        """The names in the list, or None if there is no such variable. An empty value is an empty list, as it
        is for the workflows."""
        what = f"the variable {NAME}"
        try:
            found = person.gh_json(what, f"repos/{self.product.name}/actions/variables/{NAME}")
            value, self.since = found.get("value"), moment(found.get("updated_at"), what)
        except Refused as e:
            if e.status != 404:
                raise
            self.not_from_above()
            return None
        if not isinstance(value, str):
            raise Refused(f"{what}: no usable answer")
        try:
            names = json.loads(value) if value.strip() else []
        except (ValueError, RecursionError):
            names = None
        if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
            raise Broken(f"the variable {NAME} is not a JSON list of names. It was left as it is",
                         f"Correct it at {self.page} (Settings > Secrets and variables > Actions > Variables). It must look like [\"{self.agent}\"], "
                         "with the names of all agents whose schedule is on, and be [] if there is none. Then run the same command again.")
        return names

    def not_from_above(self):
        """An organization can have a variable of this name for all its repositories. One of the repository's own
        would take its place, and so switch off the agents that only that one names."""
        if not self.product.in_organization:
            return
        what = "the organization's variables"
        for page in range(1, 101):
            rows = person.gh_json(what, f"repos/{self.product.name}/actions/organization-variables?per_page=30&page={page}").get("variables")
            if not isinstance(rows, list) or not all(isinstance(row, dict) and isinstance(row.get("name"), str) for row in rows):
                raise Refused(f"{what}: no usable answer")
            if any(row["name"].upper() == NAME for row in rows):
                raise Broken(f"{NAME} is a variable of the organization {self.product.owner}, and not of {self.product.name}",
                             f"Make a variable {NAME} of the repository, at {self.page}, with the same value. Then run the same command again.")
            if len(rows) < 30:
                return
        raise Refused(f"{what}: more than can be read")

    def check(self):
        """`missing`: it is off."""
        says = f"the schedule is on: the variable {NAME} of {self.product.name} names {self.agent}"
        try:
            names = self.read()
        except Broken as e:
            return Check(says, (str(e),), None, e.then)
        except Refused as e:
            return Check(says, (str(e),), None, LOGIN if e.status in (401, 403) and not e.until else "Run the same command again in a few minutes. What is done stays done.",
                         asked=False, until=e.until)
        if self.agent in (names or ()):
            return Check(says)
        return Check(says, (f"the schedule is off: {self.agent} does not run by itself",), None, LOGIN if self.refused else "", missing=True, ours=True,
                     does="it asks again, and you type yes. It makes no new test run as long as the agent's keys and its workflow stay as they are")

    @contextlib.contextmanager
    def alone(self):
        """No two of these commands on this machine change the list at the same time: each writes all of it, so
        the later one would drop the name that the other had just added."""
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock, until = os.open(self.folder, os.O_RDONLY), time.monotonic() + TURN
        try:
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > until:
                        raise Refused(f"another agent's setup is changing {NAME} in another terminal") from None
                    programs.pause(0.2)
            yield
        finally:
            os.close(lock)

    def turn_on(self):
        """Adds the agent and reads it back. Refused or Broken: it was not added. NotSeen: it is, or may be."""
        with self.alone():
            self.add()

    def add(self):
        names, failed = self.read(), None
        if self.agent in (names or ()):
            return
        wanted = [*(names or ()), self.agent]
        try:
            changes.set_variable(self.product.name, NAME, json.dumps(wanted), names is not None)
        except Refused as e:
            self.refused = e.status in (401, 403, 404) and not e.until
            if e.status and e.status < 500:
                raise
            failed = e  # it may have been set all the same
        lost, no = [], None
        for pause in (*SHOWS, 0):
            try:
                shows, no = set(self.read() or ()), None
                lost = [name for name in wanted if name not in shows]
                if not lost:
                    return
            except (Refused, Broken) as e:
                no = e
            programs.pause(pause)
        if no and failed:
            raise NotSeen(f"It is not known whether the schedule is on. GitHub did not confirm the change: {failed}. And it could not be read back: {no}", failed.said or getattr(no, "said", ""))
        if no:
            raise NotSeen(f"GitHub took the change. It could not be read back: {no}", getattr(no, "said", ""))
        if self.agent in lost:
            raise failed or NotSeen(f"GitHub took the change. But {NAME} does not show it yet")
        raise NotSeen(f"GitHub took the change. But these names were in the list and are not any more: {', '.join(map(plain, lost))}. Something else changed it at the same time. Add them again at {self.page}")
