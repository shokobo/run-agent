"""An agent's own GitHub app: what it must be, and what GitHub says that it is.

Each check asks GitHub again and gives a Check. It is ok only if GitHub answered, in the form
expected, and nothing differs."""
import contextlib
import json
import os
import re
import time
import urllib.parse
from pathlib import Path

import github
import person
from common import NO_KEY, Refused, Stop, call
from github import ORGANIZATION, ours
from look import Check, Page, plain

SITE = "https://github.com"
MENU = f"{ORGANIZATION} > Settings > Developer settings > GitHub Apps"
ACCOUNTS = ("User", "Organization")
APPS = f"{SITE}/organizations/{ORGANIZATION}/settings/apps"
LOOK = (f"Look at {APPS} ({MENU}). If the app is there, delete it: its name, Advanced, \"Delete GitHub App\". "
        "Then run the same command again.")
# Stands in the app's description on GitHub, and nowhere else: so it holds on every machine, and only who
# owns the app can change it. The name of a repository can change, and could be private; its number is neither.
MADE_FOR = "Made for the repository with the number {}."
STORE_FIRST = "First the store of keys has to say whether it has the app's key."
SAVE = "\"Save changes\" (if GitHub then speaks of a secret for the webhook: the app needs no webhook, so there is nothing to set)"
HIDDEN = {}  # an app that is there, and that GitHub does not let this person see
IN_WORDS = {"read": "Read-only", "write": "Read and write", "admin": "Admin", None: "No access"}  # as on GitHub's page


class Halt(Stop):
    """A stop that also says what to do next."""

    def __init__(self, text, then):
        super().__init__(NO_KEY, text)
        self.then = then


class Unanswered(Halt):
    """GitHub did not say what became of its code, which may still be good."""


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
    def words(value):
        return IN_WORDS[value] if value in IN_WORDS else plain(value)
    return tuple(f"{plain(name)}: now \"{words(given.get(name))}\", must be \"{words(wanted.get(name))}\""
                 for name in sorted({*given, *wanted}) if given.get(name) != wanted.get(name))


def made_for(record):
    """The number of the repository that the app was made for, or None."""
    numbers = re.findall(MADE_FOR.replace(".", r"\.").format("([0-9]{1,18})"), str(record.get("description")))
    return int(numbers[0]) if len(numbers) == 1 else None


class App:
    """`product` is what the caller read of it: name, number, owner, owner_number; and `others`, the
    accounts that the person who runs this can change, and `member_of`, where they only belong, by number."""

    def __init__(self, product_name, agent, rights, product):
        self.name, self.rights, self.product = f"{product_name}-{agent}", rights, product
        self.word, self.description = product_name, f"An agent. It works only in the repositories where its owner installed it. {MADE_FOR.format(product.number)}"
        self.wanted = {"metadata": "read", **rights}  # GitHub gives this one to every app
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config").absolute()
        self.folder = base / f"{product_name}-agents" / agent
        self.key_file, self.about = self.folder / "app.pem", self.folder / "app.json"
        self.client, self.notes = None, []
        self.made_now = False  # in this run
        self.other_key = lambda: ""  # what to do if the store may have the key that works; else nothing

    # --- What GitHub says

    def ask(self, what, path, form=dict):
        """As the app. The note that signs it in is good for minutes, so each call gets a new one."""
        return call(what, "GET", github.API + path, github.app_login(self.client_id(), self.key_file), headers=github.HEADERS, form=form)

    @staticmethod
    def seen_by_anyone(name):
        """The app of this name, read without a login, or None: a private app looks like none. GitHub
        answers such calls 60 times an hour, for all programs at one address together."""
        try:
            return call("the app, read without a login", "GET", f"{github.API}/apps/{urllib.parse.quote(name, safe='')}", headers=github.HEADERS)
        except Refused as e:
            if e.status == 404:
                return None
            raise

    @staticmethod
    def named(name):
        """The app of this name, read with the person's login, None or HIDDEN. A private app may look
        like none here too."""
        try:
            return person.gh_json(f"the app {name}", f"apps/{urllib.parse.quote(name, safe='')}")
        except Refused as e:
            if e.status == 404:
                return None
            if e.status == 403 and not e.until:
                return HIDDEN
            raise

    def kept_client(self):
        try:
            return field(json.loads(self.about.read_text(encoding="utf-8")), "client_id", str, "") or None
        except (OSError, ValueError, AttributeError, Refused):
            return None

    def named_client(self):
        there = self.named(self.name)
        return field(there, "client_id", str, f"the app {self.name}") if there and ours(there) else None

    def client_id(self):
        """Which app the key belongs to: what was kept beside it, else the app of this name."""
        if self.client is None:
            self.client = self.kept_client() or self.named_client()
            if self.client is None:
                raise Halt(f"{self.about} does not say which app the key belongs to, and no app {self.name} of {ORGANIZATION} is to be seen", (
                    f"Find the app under {APPS} ({MENU}): it may have another name, or be private. Copy its \"Client ID\" into this command, "
                    f"in place of ID, and run it:\n      echo '{{\"client_id\": \"ID\"}}' > '{self.about}'\n"
                    f"      Then run the same command again. If the app is not there, delete the folder {self.folder} instead."))
        return self.client

    def record(self):
        what = "the app's own record"
        record = self.ask(what, "/app")
        owner = field(record, "owner", dict, what)
        for part, name, form in ((record, "slug", str), (record, "id", int), (owner, "login", str), (owner, "id", int)):
            field(part, name, form, what)
        return record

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
                    f"{'Installed GitHub Apps' if organization else 'Applications > Installed GitHub Apps'} > {self.name} > Configure", do)

    def settings_page(self, slug, part, menu, do):
        return Page(f"{SITE}/organizations/{ORGANIZATION}/settings/apps/{urllib.parse.quote(slug, safe='')}{part}",
                    f"{MENU} > {plain(slug)}{menu}", do)

    # --- The product that it was made for

    def other_product(self, record):
        """None if the app was made for this product, else what differs and what helps. The word `product` is
        only text in a file that another product can have too, and nobody's key may get into its store."""
        number, name = made_for(record), self.product.name
        if number == self.product.number:
            return None
        page = self.settings_page(field(record, "slug", str, "the app"), "", " > Edit", f"Set \"Description\" to this text, then {SAVE}: {self.description}")
        either = (f"open {page.address} ({page.menu}), set \"Description\" to this text, and click {SAVE}:\n"
                  f"      {self.description}\n      If it was not, choose another `product` in {name}'s .agents/config.yml. Then run the same command again.")
        if number is None:
            differs = ["the app does not say for which repository it was made"]
            return differs, page if self.made_now else f"If the app was made for {name}, {either}"
        self.theirs = True
        try:
            whose = plain(field(person.gh_json("the app's repository", f"repositories/{number}"), "full_name", str, "the app's repository"))
        except Refused:  # it is gone, or private and somebody else's: only the person can know which
            return [f"the app {plain(record.get('slug'))} was made for the repository with the number {number}, which GitHub does not show you, and not for {name}"], (
                f"If the app was made for an earlier repository of the same product, which {name} has replaced, {either}")
        return [f"the app {plain(record.get('slug'))} was made for {whose}, and not for {name}"], (
            f"Choose another `product` in {name}'s .agents/config.yml: \"{self.word}\" is another product's. Then run the same command again.")

    # --- The checks

    def check(self, says, ask):
        """`ask` gives None, or what differs and either the page or the words that help."""
        try:
            found = ask()
        except Refused as e:
            when = f"after {time.strftime('%H:%M', time.localtime(e.until + 60))}" if e.until else "in a few minutes"
            return Check(says, (str(e),), None, f"Run the same command again {when}. What is done stays done.", asked=False, until=e.until)
        except Stop as e:
            return Check(says, (str(e),), None, getattr(e, "then", ""))
        except OSError as e:
            return Check(says, (f"{self.key_file} cannot be read: {e.strerror}",), None, (
                f"It must be a plain file in a folder, both yours. Look at: ls -la '{self.folder}'. If it is not, delete it. Then run the same command again."))
        if found is None:
            return Check(says)
        differs, help_ = found
        return Check(says, tuple(differs), help_) if isinstance(help_, Page) else Check(says, tuple(differs), None, help_)

    taken = False  # who has the name that the app must get; asked once

    theirs = False  # the last look at the key found another product's app

    def another_key(self, what):
        with contextlib.suppress(Refused):  # a new key for the app of another product would be no help
            there = self.named(self.name)
            if there and ours(there) and (other := self.other_product(there)):
                return other
        if words := self.other_key():
            return [what], words
        page = self.settings_page(self.name, "/key_pairs", " > Edit > Credentials > Key pairs", "")
        return [what], (f"If the app was deleted, delete the folder {self.folder} and run the same command again. If it is still there, make a new key: "
                        f"{page.address} ({page.menu}), \"New key\". Put the file that you get in the place of {self.key_file}, run: chmod 600 "
                        f"'{self.key_file}', then the same command again. When it says that all is right, delete the old key on that page.")

    def key(self):
        says = f"the key signs in, as {self.name}, owned by {ORGANIZATION} and made for {self.product.name}"
        self.theirs = False
        if not os.path.lexists(self.key_file):
            return self.no_key(says)

        def ask():
            open_to = [p for p in (self.folder, self.key_file) if p.stat().st_mode & 0o077]
            if open_to:
                return [f"{p} is not closed to others" for p in open_to], \
                    f"Run: chmod 700 '{self.folder}' && chmod 600 '{self.key_file}'"
            try:
                github.app_login("any", self.key_file)
            except Stop:
                return self.another_key(f"what is in {self.key_file} is not a whole key")
            self.client_id()
            record = self.signed_in()
            if record is None:
                return self.another_key(f"GitHub does not accept the key in {self.key_file}")
            if not ours(record):
                return [f"the app belongs to another owner than {ORGANIZATION}"], \
                    (f"An agent may run with this app, so transfer it to {ORGANIZATION}: under its owner's Settings > Developer settings > GitHub Apps, click its name, "
                     f"\"Advanced\", \"Transfer ownership\", and give {ORGANIZATION} as the new owner. Only if nothing uses it, delete the app and the folder {self.folder} "
                     "instead. Then run the same command again.")
            if other := self.other_product(record):
                return other
            if record["slug"] != self.name:
                if self.taken is False:
                    self.taken = self.named(self.name)
                if self.taken is not None and not ours(self.taken):
                    return self.name_taken(self.taken)
                return [f"the app is called {plain(record['slug'])}, and must be called {self.name}"], self.settings_page(
                    record["slug"], "", " > Edit", f"Set \"GitHub App name\" to {self.name}, then {SAVE}.")
            return None
        found = self.check(says, ask)
        return found._replace(theirs=self.theirs)

    def signed_in(self):
        """The app's record, or None if GitHub does not take the key. What is kept beside the key can be
        of another app, as after a copy by hand: then the app of this name is tried too."""
        def tried():
            try:
                return self.record()
            except Refused as e:
                if e.status not in (401, 404):
                    raise
                return None
        record, named = tried(), None
        if record is None:
            named = self.named_client()
        if named and named != self.client:
            self.client = named
            record = tried()
        return record

    def name_taken(self, there):
        if there is HIDDEN:
            return [f"GitHub has an app {self.name}, but does not show it to you: it is private"], (
                f"Look for it under {APPS} ({MENU}). If it is there, click its name, \"Advanced\", \"Make public\", and run the same command again. "
                "If it is not there, it is somebody else's: choose another `product` in the product's .agents/config.yml.")
        return [f"the name {self.name} belongs to somebody else's app"], (
            "Choose another `product` in the product's .agents/config.yml: a name on GitHub can be used once.")

    def no_key(self, says):
        def ask():
            there = self.named(self.name)
            if there is None:
                return [f"there is no app {self.name} to be seen"], ""
            if not ours(there):
                return self.name_taken(there)
            if other := self.other_product(there):
                return other
            page = self.settings_page(self.name, "/advanced", " > Edit > Advanced", "")
            return [f"the app {self.name} exists, but its key is not on this machine"], self.other_key() or (
                f"Copy app.pem and app.json from the machine that has them to {self.folder}. If no machine has them, delete the app at {page.address} "
                f"({page.menu}, \"Delete GitHub App\"). Then run the same command again. If you deleted it just now, wait a minute or two: GitHub "
                "still shows it for a while.")
        found = self.check(says, ask)
        return found._replace(missing=found.asked and not found.then and not found.page, theirs=self.theirs)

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
                record["slug"], "/permissions", " > Edit > Permissions & events", "Open \"Repository permissions\", or the part that has the right, set each of these, then \"Save changes\".")) or None
        return self.check("its rights are those of the definition, and metadata: read, and it gets no events", ask)

    def installed(self):
        product = self.product

        def ask():
            record = self.record()
            others = {**product.others, record["owner"]["id"]: ORGANIZATION}
            others.pop(product.owner_number, None)
            differs, page, mine, self.notes = [], None, None, []
            for number, row in self.installations():
                if number == product.owner_number:
                    mine = row
                elif number in others:
                    differs.append(f"it is installed on {plain(others[number])}, where it has nothing to do")
                    page = page or self.place_page(row, "At the bottom, click \"Uninstall\".")
                elif number in product.member_of:
                    self.notes.append(f"it is also installed on {plain(product.member_of[number])}, an organization that you belong to. If that was you, "
                                      f"uninstall it: {self.place_page(row, '').address}")
            if mine is None:
                differs.append(f"it is not installed on {product.owner}")
                page = page or Page(
                    f"{SITE}/apps/{urllib.parse.quote(record['slug'], safe='')}/installations/new/permissions?suggested_target_id={product.owner_number}"
                    f"&repository_ids[]={product.number}",
                    f"{SITE.removeprefix('https://')}/apps/{plain(record['slug'])} > Install",
                    f"Check that \"Only select repositories\" is chosen, with {product.name} alone, then click \"Approve & Install\", or \"Install\".",
                    f"Install the app on {product.name}:",
                    "If GitHub answers \"This App has changed since you last viewed it\", nothing was installed: open this same link again, and click again. "
                    "Choose nothing from the list of accounts that it shows then: the page behind it has \"All repositories\" chosen.")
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
                "description": self.description,
                "hook_attributes": {"url": f"{SITE}/{ORGANIZATION}", "active": False},
                "default_permissions": self.wanted, "default_events": []}

    def open_folder(self):
        """Before GitHub makes an app: its key is given once, so there must be a place for it."""
        try:
            self.folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.folder.mkdir(mode=0o700, exist_ok=True)
            self.folder.chmod(0o700)
            self.about.unlink(missing_ok=True)  # of an app whose key is gone
            self.write(self.about, " " * 20_000)
            self.about.unlink()
        except OSError as e:
            raise Halt(f"nothing can be written in {self.folder}: {e.strerror}. No page was opened",
                       "Correct this, then run the same command again.") from None

    def close_folder(self):
        """Leaves no folder behind that holds nothing."""
        for folder in (self.folder, self.folder.parent):
            with contextlib.suppress(OSError):
                folder.rmdir()

    @staticmethod
    def exchange(code, wait):
        """GitHub's answer to the code, which it gives once, or None if it never gave out this code."""
        lost = None
        for n in range(6):
            if n:
                wait()
            try:
                return call("the new app's key", "POST", f"{github.API}/app-manifests/{urllib.parse.quote(code, safe='')}/conversions",
                            headers=github.HEADERS)
            except Refused as e:
                if e.status == 404 and lost is None:
                    return None
                if e.status == 404:  # an earlier try used the code, and its answer was lost
                    raise Halt(f"GitHub's answer with the new app's key was lost ({lost}). Nothing was stored", LOOK) from None
                lost = e
        raise Unanswered(f"GitHub did not give the new app's key ({lost}). Nothing was stored", LOOK)

    def keep_key(self, code, wait=lambda: None):
        """Exchanges GitHub's code for the app and keeps its key, before any other call. Of the rest of
        the answer, which holds two more secrets, only the client id is kept. Whether the code was one."""
        made = self.exchange(code, wait)
        if made is None:
            return False
        if not ours(made):
            raise Halt(f"the new app does not belong to {ORGANIZATION}, so its key was not stored",
                       "Delete that app where you made it, then run the same command again.")
        key, client = made.get("pem"), made.get("client_id")
        if not (isinstance(key, str) and "PRIVATE KEY-----" in key and isinstance(client, str) and client):
            raise Halt("GitHub has made the app, but its answer holds no usable key. Nothing was stored", LOOK)
        try:
            self.write(self.key_file, key)
        except FileExistsError:
            raise Halt(f"GitHub has made the app, but another key came to {self.key_file} meanwhile. It was left as it is, and the new app's "
                       "key was not stored", LOOK) from None
        except OSError as e:
            raise Halt(f"GitHub has made the app, but its key could not be written to {self.key_file}: {e.strerror}. Nothing was stored",
                       LOOK) from None
        self.client, self.made_now = client, True
        return True

    def keep_client(self):
        """Keeps which app the key belongs to, if that is not there. Whether it is."""
        if self.client == self.kept_client():
            return True
        try:
            self.about.unlink(missing_ok=True)
            self.write(self.about, json.dumps({"client_id": self.client}) + "\n")
        except OSError:
            return False
        return True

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
