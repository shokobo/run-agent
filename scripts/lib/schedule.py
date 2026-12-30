"""Whether an agent runs by itself: the repository variable AGENTS_ON, a JSON list of the agents whose
schedule is on. Each agent's workflow asks it, see README.md."""
import json

import changes
import person
import programs
from common import Refused
from github import ORGANIZATION
from look import Check

NAME = "AGENTS_ON"
SHOWS = (1, 2, 4, 8)  # seconds between looks at a value that was just set
LOGIN = ("Look at: gh auth status. Its login must be yours and needs the right to read and set the repository's variables: gh auth refresh -s repo. "
         "Then run the same command again.")
HOW = f"https://github.com/{ORGANIZATION}/run-agent#the-schedule"


class Broken(Exception):
    """What is there cannot be added to without losing something. `then` is what helps."""

    def __init__(self, text, then):
        super().__init__(text)
        self.then = then


class Schedule:
    def __init__(self, product, agent):
        self.product, self.agent, self.refused = product, agent, False
        self.page = f"https://github.com/{product.name}/settings/variables/actions"

    def read(self):
        """The names in the list, or None if there is no such variable. An empty value is an empty list, as it
        is for the workflows."""
        what = f"the variable {NAME}"
        try:
            value = person.gh_json(what, f"repos/{self.product.name}/actions/variables/{NAME}").get("value")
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

    def turn_on(self):
        """Adds the agent and reads it back. Refused or Broken if that did not come about."""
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
        for pause in (*SHOWS, 0):
            if set(wanted) <= set(self.read() or ()):
                return
            programs.pause(pause)
        raise failed or Refused(f"the variable {NAME} does not show the change")
