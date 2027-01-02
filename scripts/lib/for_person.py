"""What a run that a person starts takes from that person, where one by GitHub takes it from its job: which
commit of which product, and the agent's keys. Their own logins stay with `gh` and with the store's script,
which use them and give none of them out. Whatever is missing is said in the words of `agent setup`."""
import contextlib
import shutil
from types import SimpleNamespace

import github
import person
from app import field
from common import NO_KEY, NO_PLACE, NO_RIGHT, SIGN_IN, UNUSABLE, Refused, Stop
from definition import Definition
from hold import write
from identities import KINDS
from keys import Store
from product_on_github import ProductOnGitHub
from settings import read_config
from stored import APP, SET_UP, Stored, Told


def setup(agent, repository):
    return f"scripts/agent setup {agent} --repository {repository}"


class Missing(Stop):
    """It says what to do about it, on the lines after the first."""

    def __init__(self, text, then):
        super().__init__(NO_KEY, f"{text}\n{then}")


class PersonsStore(Store):
    """The store, asked with the login of the person. It has no login of the agent's that reads its keys."""

    def __init__(self, kind, settings, agent, folder, repository):
        super().__init__(kind, settings, agent, folder)
        self.setup = setup(agent, repository)
        self.stored = Stored(SimpleNamespace(store=kind, store_settings=settings), agent, Definition({}, [], "", ""), "")

    def run(self, *args):
        try:
            return self.stored.run(*args)
        except Told as e:
            raise Missing(*self.in_words(e, args)) from None

    def in_words(self, e, args):
        if e.code == SIGN_IN:
            return f"You are not signed in to the store of keys: {e}.", f"This opens its sign-in: {self.setup}"
        if e.code == NO_PLACE:
            return f"{e}.", SET_UP
        if e.code == UNUSABLE and args[0] == "read":
            key = args[1].removeprefix(f"agent-{self.agent}-")
            return f"{e}.", f"This makes the agent's GitHub app and stores its key: {self.setup}" if key == APP else self.stored.new_one(key)
        return f"{e}.", e.then or f"Run the same command again in a few minutes. This says what the agent lacks: {self.setup} --check"

    def expect(self, identities, place):
        """What the definition says, and where that was read. Stops if an account of the agent is not there, or
        is switched off, which is how an agent is stopped."""
        self.stored.plugin = f"{place.holder}{self.agent}/ of {place.name}"
        self.run("place", *(name for name in identities if KINDS[name].secret is None))


class ForPerson:
    def __init__(self, agent, repository, outside):
        self.agent, self.outside = agent, outside
        for tool in ("gh", "git", "openssl"):
            if not shutil.which(tool):
                raise Stop(NO_KEY, f"{tool} is not installed")
        person.who()
        what = f"the repository {repository}"
        found = person.gh_json(what, f"repos/{repository}")
        self.repository = field(found, "full_name", str, what)
        self.owner = field(field(found, "owner", dict, what), "id", int, what)
        self.commit, data = person.product_file(self.repository)
        self.config = read_config(data, agent)
        self.write = write

    def store(self):
        return PersonsStore(self.config.store, self.config.store_settings, self.agent, self.outside, self.repository)

    def product(self, _):
        return ProductOnGitHub(self.repository, self.commit)

    def client(self, name):
        what = f"the GitHub app {name}"
        try:
            record = person.gh_json(what, f"apps/{name}")
        except Refused as e:
            if e.status != 404:
                raise
            raise Missing(f"{what}: there is none that you can see.", f"This makes it: {setup(self.agent, self.repository)}") from None
        return github.client_in(name, record)

    @contextlib.contextmanager
    def explained(self):
        """GitHub says no to the app: what differs is not for this command to find out."""
        try:
            yield
        except Missing:
            raise
        except Stop as e:
            raise Missing(f"{e}.", f"This says what is not right: {setup(self.agent, self.repository)} --check") from None
