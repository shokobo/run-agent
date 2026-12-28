"""An agent's own GitHub app: what it must be, and what GitHub says that it is.

Each check asks GitHub again and gives a Check. It is ok only if GitHub answered, in the form
expected, and nothing differs."""
import contextlib
import json
import os
import urllib.parse
from pathlib import Path
from typing import NamedTuple

import github
from common import NO_KEY, Refused, Stop, call

ORGANIZATION = "shokobo"  # it owns the app of every agent
SITE = "https://github.com"
MENU = f"{ORGANIZATION} > Settings > Developer settings > GitHub Apps"
ACCOUNTS = ("User", "Organization")


class Page(NamedTuple):
    address: str
    menu: str  # the way there by hand
    do: str


class Check(NamedTuple):
    says: str  # what holds when it is ok
    differs: tuple = ()
    page: Page | None = None  # where a person corrects it
    then: str = ""  # what to do when no page corrects it
    asked: bool = True  # whether GitHub answered
    missing: bool = False  # there is no app yet

    @property
    def ok(self):
        return self.asked and not self.differs


def plain(value):
    """Text from outside, safe to print."""
    return "".join(c if c.isprintable() else " " for c in str(value))[:100]


def field(answer, name, form, what):
    value = answer.get(name)
    if type(value) is not form:
        raise Refused(f"{what}: GitHub's answer has no usable {name}")
    return value


def rights_of(answer, what):
    given = field(answer, "permissions", dict, what)
    if not all(isinstance(v, str) for v in given.values()):
        raise Refused(f"{what}: GitHub's answer has no usable permissions")
    return given


def differences(given, wanted):
    return tuple(f"{plain(name)}: now {plain(given.get(name, 'no access'))}, must be {wanted.get(name, 'no access')}"
                 for name in sorted({*given, *wanted}) if given.get(name) != wanted.get(name))


class App:
    """`product` is what the caller read of it: name, number, owner, owner_number; and `others`, the
    other accounts of the person who runs this, by number."""

    def __init__(self, product_name, agent, rights, product):
        self.name, self.rights, self.product = f"{product_name}-{agent}", rights, product
        self.wanted = {"metadata": "read", **rights}  # GitHub gives this one to every app
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config").absolute()
        self.folder = base / f"{product_name}-agents" / agent
        self.key_file, self.about = self.folder / "app.pem", self.folder / "app.json"
        self.client = None

    # --- What GitHub says

    def ask(self, what, path, form=dict):
        """As the app. The note that signs it in is good for minutes, so each call gets a new one."""
        return call(what, "GET", github.API + path, github.app_login(self.client_id(), self.key_file), headers=github.HEADERS, form=form)

    def seen_by_anyone(self, name):
        """The app of this name, read without a login, or None: a private app looks like none."""
        try:
            return call("the app's public page", "GET", f"{github.API}/apps/{urllib.parse.quote(name, safe='')}", headers=github.HEADERS)
        except Refused as e:
            if e.status == 404:
                return None
            raise

    def client_id(self):
        """Which app the key belongs to: what was kept beside it, else the public app of this name."""
        if self.client is None:
            try:
                self.client = field(json.loads(self.about.read_text(encoding="utf-8")), "client_id", str, "")
            except (OSError, ValueError, AttributeError, Refused):
                there = self.seen_by_anyone(self.name)
                if there is None or not self.ours(there):
                    raise Stop(NO_KEY, f"{self.about} does not say which app the key belongs to, and {ORGANIZATION} has no public "
                                       f"app {self.name}") from None
                self.client = field(there, "client_id", str, "the app's public page")
        return self.client

    def record(self):
        what = "the app's own record"
        record = self.ask(what, "/app")
        owner = field(record, "owner", dict, what)
        for part, name, form in ((record, "slug", str), (record, "id", int), (owner, "login", str), (owner, "id", int)):
            field(part, name, form, what)
        return record

    @staticmethod
    def ours(record):
        owner = record.get("owner")
        return isinstance(owner, dict) and str(owner.get("login")).lower() == ORGANIZATION.lower()

    def installations(self):
        """[(account's number, installation)]. Anyone may install a public app, so a stranger's is only
        counted past, whatever it looks like."""
        what, rows = "where the app is installed", []
        for page in range(1, 101):
            found = self.ask(what, f"/app/installations?per_page=100&page={page}", form=list)
            for row in found:
                if not isinstance(row, dict):
                    raise Refused(f"{what}: no usable answer")
                # The number of an enterprise can be that of an account.
                if field(row, "target_type", str, what) in ACCOUNTS:
                    rows.append((field(row, "target_id", int, what), row))
            if len(found) < 100:
                return rows
        raise Refused(f"{what}: more than can be read")

    def place(self):
        """The installation on the product's owner, or None."""
        return next((row for number, row in self.installations() if number == self.product.owner_number), None)

    def place_page(self, row, do):
        what = "where the app is installed"
        number, login = field(row, "id", int, what), field(field(row, "account", dict, what), "login", str, what)
        organization, account = row["target_type"] == "Organization", urllib.parse.quote(login, safe="")
        return Page(f"{SITE}/{f'organizations/{account}/' if organization else ''}settings/installations/{number}",
                    f"{plain(login) if organization else 'your picture'} > Settings > "
                    f"{'GitHub Apps' if organization else 'Applications > Installed GitHub Apps'} > {self.name} > Configure", do)

    def settings_page(self, slug, part, menu, do):
        return Page(f"{SITE}/organizations/{ORGANIZATION}/settings/apps/{urllib.parse.quote(slug, safe='')}{part}",
                    f"{MENU} > {plain(slug)}{menu}", do)

    # --- The checks

    def check(self, says, ask):
        """`ask` gives None, or what differs and either the page or the words that help."""
        try:
            found = ask()
        except Refused as e:
            return Check(says, (str(e),), None, "Run the same command again in a few minutes.", asked=False)
        except Stop as e:
            return Check(says, (str(e),))
        except OSError:
            return Check(says, (f"{self.folder} cannot be read",))
        if found is None:
            return Check(says)
        differs, help_ = found
        return Check(says, tuple(differs), help_) if isinstance(help_, Page) else Check(says, tuple(differs), None, help_)

    taken = None  # who has the name that the app must get; asked once

    def key(self):
        says = f"the key signs in, as {self.name}, owned by {ORGANIZATION}"
        if not os.path.lexists(self.key_file):
            return self.no_key(says)

        def ask():
            open_to = [p for p in (self.folder, self.key_file) if p.stat().st_mode & 0o077]
            if open_to:
                return [f"{p} is not closed to others" for p in open_to], \
                    f"Run: chmod 700 '{self.folder}' && chmod 600 '{self.key_file}'"
            try:
                record = self.record()
            except Refused as e:
                if e.status not in (401, 404):
                    raise
                return [f"GitHub does not accept the key in {self.key_file}"], (
                    f"If the app was deleted, delete the folder {self.folder} and run the same command again. If it is still there, make a new "
                    f"key under \"Private keys\" on {self.settings_page(self.name, '', '', '').address} and put it in that file's place.")
            if not self.ours(record):
                return [f"the app belongs to another owner than {ORGANIZATION}"], \
                    f"Delete the app and the folder {self.folder}, then run the same command again."
            if record["slug"] != self.name:
                if self.taken is None:
                    self.taken = self.seen_by_anyone(self.name) or {}
                if self.taken and not self.ours(self.taken):
                    return self.name_taken()
                return [f"the app is called {plain(record['slug'])}, and must be called {self.name}"], self.settings_page(
                    record["slug"], "", " > Edit", f"Set \"GitHub App name\" to {self.name}, then \"Save changes\".")
            return None
        return self.check(says, ask)

    def name_taken(self):
        return [f"the name {self.name} belongs to somebody else's app"], (
            "Choose another `product` in the product's .agents/config.yml: a name on GitHub can be used once.")

    def no_key(self, says):
        def ask():
            there = self.seen_by_anyone(self.name)
            if there is None:
                return [f"there is no app {self.name}, or it is not public"], ""
            if not self.ours(there):
                return self.name_taken()
            page = self.settings_page(self.name, "/advanced", " > Edit > Advanced", "")
            return [f"the app {self.name} exists, but its key is not on this machine"], (
                f"Copy the key from the machine that has it to {self.key_file}. If no machine has it, delete the app at {page.address} "
                f"({page.menu}, \"Delete GitHub App\"). Then run the same command again.")
        found = self.check(says, ask)
        return found._replace(missing=found.asked and not found.then)

    def public(self):
        def ask():
            record = self.record()
            there = self.seen_by_anyone(record["slug"])
            if there is None or there.get("id") != record["id"]:
                return ["it cannot be read without a login"], self.settings_page(
                    record["slug"], "/advanced", " > Edit > Advanced", "Click \"Make public\".")
            return None
        return self.check("the app is public", ask)

    def app_rights(self):
        def ask():
            record = self.record()
            differs = differences(rights_of(record, "the app's own record"), self.wanted)
            if events := field(record, "events", list, "the app's own record"):
                differs += (f"events: it gets {', '.join(map(plain, events))}, must get none",)
            return differs and (differs, self.settings_page(
                record["slug"], "/permissions", " > Edit > Permissions & events", "Set each of these, then \"Save changes\".")) or None
        return self.check("its rights are those of the definition, and metadata: read, and it gets no events", ask)

    def installed(self):
        product = self.product

        def ask():
            record = self.record()
            others = {**product.others, record["owner"]["id"]: ORGANIZATION}
            others.pop(product.owner_number, None)
            differs, page, mine = [], None, None
            for number, row in self.installations():
                if number == product.owner_number:
                    mine = row
                elif number in others:
                    differs.append(f"it is installed on {plain(others[number])}, where it has nothing to do")
                    page = page or self.place_page(row, "At the bottom, click \"Uninstall\".")
            if mine is None:
                differs.append(f"it is not installed on {product.owner}")
                page = page or Page(
                    f"{SITE}/apps/{urllib.parse.quote(record['slug'], safe='')}/installations/new/permissions?suggested_target_id={product.owner_number}"
                    f"&repository_ids[]={product.number}",
                    f"{SITE.removeprefix('https://')}/apps/{plain(record['slug'])} > Install",
                    f"Check that \"Only select repositories\" is chosen, with {product.name} alone, then click \"Install\".")
            else:
                if "suspended_at" not in mine:
                    raise Refused("where the app is installed: GitHub does not say whether it is suspended")
                if mine["suspended_at"] is not None:
                    differs.append(f"it is suspended on {product.owner}")
                    page = page or self.place_page(mine, "At the bottom, click \"Unsuspend\".")
            return differs and (differs, page) or None
        return self.check(f"it is installed on {product.owner}, and is not suspended", ask)

    def on_the_place(self, ask):
        def found():
            row = self.place()
            if row is None:
                return [f"it is not installed on {self.product.owner}"], ""
            return ask(row)
        return found

    def place_rights(self):
        def ask(row):
            differs = differences(rights_of(row, "where the app is installed"), self.wanted)
            return differs and (differs, self.place_page(row, "Accept the new rights: \"Review request\", then \"Accept new permissions\".")) or None
        return self.check(f"its installation on {self.product.owner} has the same rights", self.on_the_place(ask))

    def reaches(self):
        product = self.product

        def ask(row):
            page = self.place_page(row, f"Under \"Repository access\", choose \"Only select repositories\" with {product.name} alone, then \"Save\".")
            chosen = field(row, "repository_selection", str, "where the app is installed")
            if chosen == "all":
                return [f"it reaches all repositories of {product.owner}"], page
            if chosen != "selected":
                raise Refused("where the app is installed: GitHub's answer has no usable repository_selection")
            what = "the repositories that the app reaches"
            made = call(what, "POST", f"{github.API}/app/installations/{field(row, 'id', int, what)}/access_tokens",
                        github.app_login(self.client_id(), self.key_file), {"permissions": {"metadata": "read"}}, github.HEADERS)
            token = field(made, "token", str, what)
            try:
                found = call(what, "GET", f"{github.API}/installation/repositories?per_page=100", token, headers=github.HEADERS)
            finally:
                with contextlib.suppress(Refused):  # then it ends by itself, within the hour
                    github.end(token)
            count, rows = field(found, "total_count", int, what), field(found, "repositories", list, what)
            if not all(isinstance(r, dict) for r in rows) or len(rows) != min(count, 100):
                raise Refused(f"{what}: GitHub did not list them all")
            numbers = [field(r, "id", int, what) for r in rows]
            if numbers == [product.number]:
                return None
            names = [plain(r.get("full_name")) for r in rows]
            return [f"it reaches {', '.join(names[:10])}{f' and {count - 10} more' if count > 10 else ''}" if names else "it reaches no repository"], page
        return self.check(f"it reaches {product.name} and no other repository", self.on_the_place(ask))

    def run_login(self):
        """By the code that a run uses, so that what is proven here is what a run does."""
        def ask():
            github.end(github.login(self.client_id(), self.key_file, self.product.name, self.product.owner_number, self.rights))
        return self.check("a login as a run makes it works, and was ended at once", ask)

    def all(self):
        """Every check, in the order in which a person corrects them."""
        first = self.key()
        yield first
        for check in (self.public, self.app_rights, self.installed, self.place_rights, self.reaches, self.run_login):
            found = check() if first.ok or first.page else None
            if found is not None:
                yield found

    # --- The key

    def manifest(self):
        return {"name": self.name, "url": f"{SITE}/{ORGANIZATION}", "public": True,
                "description": "An agent. It works only in the repositories where its owner installed it.",
                "hook_attributes": {"url": f"{SITE}/{ORGANIZATION}", "active": False},
                "default_permissions": self.wanted, "default_events": []}

    def open_folder(self):
        """Before GitHub makes an app: its key is given once, so there must be a place for it."""
        self.folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.folder.mkdir(mode=0o700, exist_ok=True)
        self.folder.chmod(0o700)
        with open(os.open(self.about, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), "w"):
            pass
        self.about.unlink()

    def close_folder(self):
        """Leaves no folder behind that holds nothing."""
        for folder in (self.folder, self.folder.parent):
            with contextlib.suppress(OSError):
                folder.rmdir()

    def keep_key(self, code):
        """Exchanges GitHub's code for the app and keeps its key, before any other call. Of the rest of
        the answer, which holds two more secrets, only the client id is kept."""
        what = "the new app's key"
        made = call(what, "POST", f"{github.API}/app-manifests/{urllib.parse.quote(code, safe='')}/conversions", headers=github.HEADERS)
        if not self.ours(made):
            raise Stop(NO_KEY, f"the new app does not belong to {ORGANIZATION}, so its key was not stored. Delete that app where you made it")
        key, client = field(made, "pem", str, what), field(made, "client_id", str, what)
        if "PRIVATE KEY-----" not in key:
            raise Refused(f"{what}: GitHub's answer has no usable pem")
        self.write(self.key_file, key)
        self.client = client
        self.write(self.about, json.dumps({"client_id": client}) + "\n")

    @staticmethod
    def write(file, text):
        """A new file, for its owner only; one that is there is never replaced."""
        with open(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "w", encoding="utf-8") as out:
            try:
                out.write(text)
                out.flush()
                os.fsync(out.fileno())
            except OSError:  # a full disk: half a key is worse than none
                os.unlink(file)
                raise
