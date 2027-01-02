"""`agent create`: writes the files of a new agent into a checkout of the marketplace and one of the product,
after it has read them as a run would. README.md, "Making an agent", has the rest.

What must hold, however it ends:
- It writes only into the two checkouts, only files that were not there, and adds only to the two that list
  agents. It commits, pushes and opens nothing, and needs no login but Claude's, and that only for a draft.
- Either everything was written or nothing. Nothing is written before all of it was read back by the code of
  a run, from a commit in a folder of its own, and accepted by Claude Code's own check.
- A file that is there and differs by one letter from what would be written means that the name is taken. So does
  a text that is there and that the answers do not give. After it has written, every file holds what was approved
  or given, and no ending says that nothing was written."""
import contextlib
import difflib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple

import answers as known
import definition
import draft
import look
import pieces
import programs
import runs
import settings
from common import Stop
from plugins import COMMON, Commit, git, only_one

MARKET, PRODUCT = "marketplace", "product"  # the two checkouts
LIST = ".claude-plugin/marketplace.json"
REPOSITORY = "https://github.com/shokobo/run-agent"
COMMIT = re.compile("[0-9a-f]{40}")
GO_ON = "Your answers, to go on with after that: save them in a file and give it with --answers."


class Refused(Exception):
    """Nothing was written. `lines`: why, and what helps."""

    def __init__(self, *lines):
        super().__init__(lines[0])
        self.lines = lines


class Stopped(Exception):
    """By the person."""


def add_to(commands):
    c = commands.add_parser("create", help="write all files of a new agent, from a few answers")
    c.add_argument("agent", metavar="NAME", help="the new agent's name, for good")
    c.add_argument("--marketplace", required=True, metavar="FOLDER", help="a fresh checkout of the marketplace, shokobo/agents")
    c.add_argument("--product", required=True, metavar="FOLDER", help="a fresh checkout of the product's repository")
    c.add_argument("--answers", metavar="FILE", help="all answers as JSON, instead of questions; - for the standard input")
    c.add_argument("--draft", action="store_true", help="with --answers: write no file, print the answers with both texts drafted")
    c.add_argument("--json", action="store_true", help="print what was written, the answers and what is left as JSON on the standard output, and all else on the error output")
    c.add_argument("--action", metavar="COMMIT", help="the commit of run-agent that runs the agent; the newest of its main if left out")


# --- The two checkouts ------------------------------------------------------------------------------------

class Checkout:
    """A folder that this command was given. Nothing is read or written through a link in it."""

    def __init__(self, kind, folder):
        self.kind, self.root = kind, Path(folder).resolve()
        if not self.root.is_dir():
            raise Refused(f"--{kind}: there is no folder {folder}")

    def at(self, path):
        at = self.root
        for part in path.split("/"):
            at = at / part
            if at.is_symlink():
                raise Refused(f"{at} is a link, so nothing is read or written there")
        return at

    def read(self, path):
        """None if it is not there."""
        try:
            return self.at(path).read_bytes()
        except FileNotFoundError:
            return None
        except OSError as e:
            raise Refused(f"{self.root / path} cannot be read: {e.strerror}") from None

    def below(self, folder):
        """The files under a folder. An empty folder is one too: something of that name is there."""
        at = self.at(folder)
        if not os.path.lexists(at):
            return []
        found = [str(p.relative_to(self.root)) for p in sorted(at.rglob("*")) if p.is_symlink() or not p.is_dir()] if at.is_dir() else []
        return found or [folder]


class Files:
    """What one agent is made of in the two checkouts: new files, and what is added to the two that list agents."""

    def __init__(self, agent, market, product):
        self.agent, self.market, self.product = agent, market, product
        self.own = {MARKET: f"plugins/{agent}", PRODUCT: f".agents/{agent}"}  # where its plugin can be
        self.page = f".agents/{agent}.md"
        self.workflow, self.start = (f"{runs.FOLDER}/{kind}-{agent}.yml" for kind in ("agent", "start"))
        self.written = None  # once this command has written here: the answers, as it used them
        try:
            self.list = market.read(LIST)
            listed = json.loads(self.list or b"")["plugins"]
            self.listed = [p for p in listed if p["name"] == agent]
            if not any(p["name"] == COMMON for p in listed):
                raise ValueError
        except (ValueError, KeyError, TypeError, RecursionError):
            raise Refused(f"--marketplace: {market.root} is no checkout of the marketplace: its {LIST} does not name the plugin {COMMON}") from None
        self.settings = product.read(settings.CONFIG)
        if self.settings is None:
            raise Refused(f"--product: {product.root} has no {settings.CONFIG}. Write it first: {REPOSITORY}#the-products-file-agentsconfigyml")
        try:
            self.config = settings.read_config(self.settings, agent)
            self.set = settings.read_yaml(self.settings.decode()).get("settings", {}).get(agent)
        except Stop as e:
            raise Refused(f"--product: {e}") from None

    def there(self):
        """Everything of this name that is in either place."""
        found = [(MARKET, p) for p in self.market.below(self.own[MARKET])] + [(PRODUCT, p) for p in self.product.below(self.own[PRODUCT])]
        found += [(PRODUCT, self.page)] if os.path.lexists(self.product.at(self.page)) else []
        # GitHub runs a workflow with either ending.
        return found + [(PRODUCT, f"{runs.FOLDER}/{name}") for kind, agent, name in self.workflows() if agent == self.agent]

    def workflows(self):
        """(agent or start, the agent, the file's name) for each workflow that is named like an agent's."""
        folder = self.product.at(runs.FOLDER)
        names = sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []
        return [(m[1].lower(), m[2].lower(), name) for name in names if (m := re.fullmatch(r"(agent|start)-(.+)\.ya?ml", name, re.I))]

    def texts(self, answers):
        """Where the two texts are: answer -> (checkout, path)."""
        kind = MARKET if answers["definition"] == "public" else PRODUCT
        return {"instructions": (kind, f"{self.own[kind]}/agents/{self.agent}.md"), "page": (PRODUCT, self.page)}

    def stored(self):
        """The names in the store of the keys of the product's other agents: those that any agent can have, and
        those that its definition names, where that is in one of the two checkouts."""
        found = set()
        for other in {agent for kind, agent, _ in self.workflows() if kind == "agent" and agent != self.agent}:
            keys = {known.CLAUDE, *filter(None, (kind.secret for kind in definition.KINDS.values()))}
            for checkout, path in ((self.market, f"plugins/{other}/{definition.FILE}"), (self.product, f".agents/{other}/{definition.FILE}")):
                with contextlib.suppress(Refused, ValueError, KeyError, TypeError, RecursionError):
                    given = json.loads(checkout.read(path) or b"")
                    keys.update(key for key in given["secrets"] if isinstance(key, str))
                    keys.update(key for key in given["after"]["secrets"] if isinstance(key, str))  # most have none, and that is no error here
            found.update(known.stored_as(other, key) for key in keys)
        return frozenset(found)

    def taken(self, others):
        """The places that hold this name."""
        where = [str((self.market if kind == MARKET else self.product).root / path) for kind, path in others]
        where += [f"a line in {self.market.root / LIST}"] if self.listed else []
        return where + ([f"an entry in {self.product.root / settings.CONFIG}"] if self.set is not None else [])

    def read(self, kind, path):
        return (self.market if kind == MARKET else self.product).read(path)

    def text(self, kind, path):
        """What a file says, or None."""
        found = self.read(kind, path)
        try:
            return None if found is None else found.decode()
        except ValueError:
            return None


# --- What is added to the files that list agents --------------------------------------------------------------

def add_to_list(text, entry):
    """marketplace.json with one more plugin, and every other letter as it was."""
    wanted = json.loads(text)
    wanted["plugins"].append(entry)
    new = ",\n" + "\n".join("    " + line for line in pieces.as_json(entry).splitlines())
    for m in reversed(list(re.finditer(r"\}(?=\s*\])", text))):
        found = text[:m.end()] + new + text[m.end():]
        with contextlib.suppress(ValueError):
            if json.loads(found) == wanted:
                return found
    return pieces.as_json(wanted)


def add_settings(text, agent, values):
    """config.yml with the values of one more agent, and every other letter as it was."""
    before = settings.read_yaml(text)
    lines = text.removesuffix("\n").split("\n")
    at = next((n for n, line in enumerate(lines) if re.match("settings:", line)), None)
    step = "  "
    if at is None:
        lines += ["settings:"]
        end = len(lines)
    else:
        below = []  # the lines of `settings`, without what is blank or a comment at its end
        for n in range(at + 1, len(lines)):
            if lines[n].strip() and not lines[n].lstrip().startswith("#"):
                if not lines[n].startswith(" "):
                    break
                below.append(n)
        end = below[-1] + 1 if below else at + 1
        step = re.match(" *", lines[below[0]])[0] if below else step
    new = [f"{step}{agent}:", f"{step}  values:", *(f"{step}    {name}: {pieces.quoted(value)}" for name, value in values.items())]
    found = "\n".join([*lines[:end], *new, *lines[end:]]) + "\n"
    wanted = {**before, "settings": {**before.get("settings", {}), agent: {"values": values}}}
    try:
        if settings.read_yaml(found) == wanted:
            return found
    except Stop:
        pass
    raise Refused(f"{settings.CONFIG} is not written in a way that this command can add to. Write `settings:` and each agent below it on a line of its own, "
                  "as README.md shows, and run the command again")


# --- Everything that would be written ---------------------------------------------------------------------------

def make(files, answers, commit, runs_on):
    """{(checkout, path): text} for the new files, and the same for the two that are added to."""
    agent, config = files.agent, files.config
    kind = MARKET if answers["definition"] == "public" else PRODUCT
    new = {(kind, f"{files.own[kind]}/{path}"): text for path, text in pieces.plugin(agent, answers, answers["instructions"]).items()}
    new[PRODUCT, files.page] = answers["page"]
    new[PRODUCT, files.workflow] = pieces.workflow(agent, answers, commit, runs_on)
    if "events" in answers["starts"]:
        new[PRODUCT, files.start] = pieces.start(agent, answers, config.product)
    changed = {}
    if kind == MARKET and files.listed != [pieces.entry(agent, answers)]:
        changed[MARKET, LIST] = add_to_list(files.list.decode(), pieces.entry(agent, answers))
    values = pieces.channel_values(answers)
    if values and files.set is None:
        changed[PRODUCT, settings.CONFIG] = add_settings(files.settings.decode(), agent, values)
    return new, changed


def differs(files, new):
    """The files of this name that are there and are not, letter by letter, what would be written."""
    return [where for where in files.there() if where not in new or files.read(*where) != new[where].encode()]


def refuse_taken(files, answers, commit, runs_on):
    """What is there has to be what would be written. Then an earlier run was cut short, or has done it all.
    A text that is there and not in the answers is nobody's that we know: it is never taken over."""
    there = files.there()
    if not there and not files.listed and files.set is None:
        return
    missing = [name for name in draft.TEXTS if name not in answers]
    new, _ = make(files, {**dict.fromkeys(draft.TEXTS, ""), **answers}, commit, runs_on)
    values = pieces.channel_values(answers)
    unknown = [where for name, where in files.texts(answers).items() if name in missing and where in there]
    if (not unknown and not differs(files, new) and files.listed in ([], [pieces.entry(files.agent, answers)] if answers["definition"] == "public" else [])
            and files.set in (None, {"values": values} if values else None)):
        return
    raise Refused(f"the name {files.agent} is taken, and what is there is not what these answers give:", *(f"  {w}" for w in files.taken(there)),
                  *([f"If an earlier run of yours wrote it, give its texts too: {' and '.join(missing)}."] if unknown else []),
                  "Choose another name. An agent that exists is changed in its files, by hand.")


class Tried(Commit):
    """The checkout as it would be, as a commit in a folder of this command's own. The checkout's git is not
    used: neither its index nor its settings."""

    def __init__(self, checkout, holder, name, paths, files, folder):
        self.holder, self.name = holder, name
        (folder / "git").mkdir()
        super().__init__(folder / "git")
        new = folder / "new"
        new.mkdir()
        for path, text in files.items():
            (new / path).parent.mkdir(parents=True, exist_ok=True)
            (new / path).write_text(text, encoding="utf-8")
        there = [path for path in paths if (checkout.root / path).exists()]
        for root, args in ((checkout.root, there), (new, ["."])):
            if args:
                self.into(root, "add", "--force", "--ignore-removal", "--", *args)
        tree = self.into(new, "write-tree").decode().strip()
        made = self.into(new, "-c", "user.name=agent create", "-c", "user.email=none", "commit-tree", "-m", "as it would be", tree)
        self.read_tree(made.decode().strip())

    def into(self, root, *args):
        return git(root, "--git-dir", str(self.folder), "--work-tree", str(root), *args, failed=f"git could not read {root}")

    def write_all(self, folder):
        folder.mkdir()
        self.into(folder, "checkout-index", "--all")
        return folder


def read_back(files, answers, new, changed):
    """Everything as a run reads it: one of the two places has the plugin, the definition, the product's file,
    and each job's condition. Then Claude Code's own check. Refused if anything is not as the answers say."""
    agent, written = files.agent, {**new, **changed}
    say("Reading it as a run would, and checking the plugin with Claude Code.")
    with tempfile.TemporaryDirectory(prefix="agent-", ignore_cleanup_errors=True) as scratch:
        scratch = Path(scratch)
        for name in (MARKET, PRODUCT, "plugins"):
            (scratch / name).mkdir()
        try:
            market = Tried(files.market, "plugins/", "the marketplace", ("plugins", "skills", LIST), {p: t for (k, p), t in written.items() if k == MARKET}, scratch / MARKET)
            product = Tried(files.product, ".agents/", "the product", (".agents", "skills"), {p: t for (k, p), t in written.items() if k == PRODUCT}, scratch / PRODUCT)
            config = settings.read_config(product.content(settings.CONFIG), agent)
            market.write_plugin(COMMON, scratch / "plugins" / COMMON)
            wants = definition.read_plugin(only_one(agent, market, product), agent, scratch / "plugins" / agent, config.marketplace_key)
        except Stop as e:
            raise Refused(f"a run would stop: {e}") from None
        if (wants.identities, wants.secrets, config.values) != (pieces.identities(answers), pieces.secrets(answers), pieces.channel_values(answers)):
            raise Refused("a run would read something else than the answers say")
        line = runs.condition(agent) if "schedule" in answers["starts"] else None
        jobs = [(files.workflow, [line])] + ([(files.start, [pieces.start_condition(agent, config.product)])] if "events" in answers["starts"] else [])
        for path, conditions in jobs:
            if runs.conditions(new[PRODUCT, path]) != conditions:
                raise Refused(f"{path} does not have the condition that it must have")
        errors, has = draft.check_plugin(scratch / "plugins" / agent)
        if not errors and (has.get("agents") != [f"{agent}:{agent}"] or len(has.get("mcpServers") or []) != bool(answers["zulip"])):
            errors = ["it does not find the agent in it, or other servers than the answers ask for"]
        if not errors and answers["definition"] == "public":
            errors, _ = draft.check_plugin(market.write_all(scratch / "all"))
        if errors:
            raise Refused("Claude Code's check of the plugin failed (claude plugin validate):", *look.quoted("\n".join(errors)))


def write(files, answers, new, changed):
    """All or nothing. After it every file holds what was approved or given: what came meanwhile, while a person
    read, is neither replaced nor taken over. A stop waits until it is done: it must not find half of it."""
    roots, made, folders, before = {MARKET: files.market, PRODUCT: files.product}, [], [], {}
    held = signal.pthread_sigmask(signal.SIG_BLOCK, programs.SIGNALS)
    try:
        others = [roots[kind].root / path for kind, path in differs(files, new)]
        others += [files.market.root / LIST] if files.market.read(LIST) != files.list else []
        others += [files.product.root / settings.CONFIG] if files.product.read(settings.CONFIG) != files.settings else []
        if others:
            raise Refused("something else wrote here meanwhile:", *(f"  {at}" for at in others), "Look at it, and run the command again")
        for (kind, path), text in new.items():
            at = roots[kind].at(path)
            if at.exists():
                continue
            for folder in reversed([p for p in at.parents if not p.exists()]):
                folder.mkdir()
                folders.append(folder)
            with open(at, "x", encoding="utf-8") as file:
                made.append(at)
                file.write(text)
        for (kind, path), text in changed.items():
            at = roots[kind].at(path)
            before[at] = at.read_bytes()
            at.write_text(text, encoding="utf-8")
        files.written = answers if made or before else None
    except Exception as e:
        for at, data in before.items():
            at.write_bytes(data)
        for at in made:
            at.unlink()
        for folder in reversed(folders):
            folder.rmdir()
        if isinstance(e, OSError):
            raise Refused(f"it could not be written, and what had been was removed again: {e.strerror}") from None
        raise
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, held)


# --- What is worked out -------------------------------------------------------------------------------------------

def find_commit(files, given):
    """The commit of the action: the one in this agent's file, if an earlier run wrote it, or the newest."""
    if given:
        return given
    if m := re.search(r"shokobo/run-agent@([0-9a-f]{40})\n", files.text(PRODUCT, files.workflow) or ""):
        return m[1]
    try:
        found = git(Path(tempfile.gettempdir()), "ls-remote", REPOSITORY, "refs/heads/main", failed="").decode().split("\t")[0]
    except Stop:
        found = ""
    if not COMMIT.fullmatch(found):
        raise Refused(f"the newest commit of {REPOSITORY} could not be read. Try again, or name one with --action")
    return found


def find_runner(files, given, person):
    """Where this product's other agents run. GitHub's own runner if there is none yet. If they differ, it is asked."""
    if given:
        return given
    found = {}
    for name in [name for kind, agent, name in files.workflows() if kind == "agent" and agent != files.agent]:
        for line in re.findall(r"(?m)^ +runs-on:(.*)$", files.text(PRODUCT, f"{runs.FOLDER}/{name}") or ""):
            found.setdefault(re.sub(r"\s#.*", "", line).strip(), name)
    if not found:
        return pieces.GITHUBS_RUNNER
    if len(found) == 1:
        with contextlib.suppress(known.Wrong):
            return known.runner(next(iter(found)), None)
    unclear = "where this product's agents run is not clear from its workflows:", *(f"  {name}: {look.plain(runs_on)}" for runs_on, name in found.items())
    if not person:
        raise Refused(*unclear, "Say it with the answer runs_on.")
    say("", f"{unclear[0][:1].upper()}{unclear[0][1:]}", *unclear[1:])
    while True:
        try:
            return known.runner(ask("What shall runs-on be for this one:"), None)
        except known.Wrong as e:
            say(f"  Not possible: {e}.")


def product_name(files):
    """OWNER/NAME, as the checkout's own git says it."""
    try:
        said = git(files.product.root, "remote", "get-url", "origin", failed="").decode().strip()
    except Stop:
        said = ""
    m = re.search(r"github\.com[:/]([A-Za-z0-9_-]+/[A-Za-z0-9._-]+?)(?:\.git)?/?$", said)
    return m[1] if m else "OWNER/NAME"


# --- The questions ----------------------------------------------------------------------------------------------------

out = sys.stdout


def say(*lines):
    print(*lines, sep="\n", file=out, flush=True)


def ask(text):
    print(text, end=" ", file=out, flush=True)
    line = sys.stdin.readline()
    if not line:
        raise Stopped
    return line.strip()


def yes(text):
    while True:
        said = ask(f"{text} (yes or no)").lower()
        if said in ("yes", "y", "no", "n"):
            return said[0] == "y"
        say("  Type yes or no.")


def words(text):
    return [w for w in re.split(r"[,\s]+", text) if w]


def typed_starts():
    say("What starts it? Any of these, or several, with a space between them:", "  schedule   at set times", "  asked      a person, or another agent that may start workflows",
        "  event      something that happens on GitHub, such as a new issue")
    found, kinds = {}, words(ask("Started by:").lower())
    if other := [k for k in kinds if k not in ("schedule", "asked", "event", "events")]:
        raise known.Wrong(f"{other[0]} is none of the three")
    if "schedule" in kinds:
        found["schedule"] = known.schedule(ask("When? A time in UTC for every day, such as 12:40, or the five fields of a schedule, such as 40 12 * * 1:"))
    if "asked" in kinds:
        found["asked"] = True
    if {"event", "events"} & set(kinds):
        say("Which events? One in a line, and an empty line at the end. Such as:", "  issues opened", "  pull_request_target opened ready_for_review",
            "  issue_comment created", "  discussion created", "  workflow_run NAME OF THE WORKFLOW    when a run of it has ended")
        found["events"] = {}
        while line := ask("Event:"):
            name, _, rest = line.partition(" ")
            found["events"].setdefault(name, []).extend([rest.strip()] if name == "workflow_run" else words(rest))
    return found


def typed_github():
    say("Which rights does it need on GitHub, in this one repository? Such as: contents read, issues write", "An empty line for none: then it has no login there, and still a read-only copy of main.")
    found = {}
    for part in [p for p in ask("Rights:").split(",") if p.strip()]:
        name, *right = re.split(r"[:\s]+", part.strip())
        found[name] = " ".join(right)
    return found


def typed_zulip():
    if not yes("Does it have a bot of its own on Zulip?"):
        return {}
    say("Its channels, one in a line: a word for what the channel is for, then its name. An empty line at the end. Such as:", "  owner the channel where it writes to you", "  agents the channel for all agents")
    channels = {}
    while line := ask("Channel:"):
        role, _, name = line.partition(" ")
        channels[role.rstrip(":")] = name.strip()
    return {"channels": channels, "reads": yes("Does it also read there, such as your answers? No: it only writes")}


TYPED = {
    "purpose": lambda: ask("What is it for? One or two sentences:"),
    "starts": typed_starts,
    "definition": lambda: "public" if yes("Is its definition public, in the marketplace, so that any product can use it? Then what you just wrote is public too. "
                                          "No: it stays in the product's repository") else "product",
    "github": typed_github,
    "google": lambda: yes("Does it have an account of its own at Google, for gcloud?"),
    "zulip": typed_zulip,
    "keys": lambda: words(ask("Which other keys does it need? Names with a space between them, such as search-api. Claude's is always there. An empty line for none:")),
    "model": lambda: ask(f"Which model? {', '.join(known.MODELS)}, or a full name:"),
}


def ask_all(about):
    found = {}
    for name, question in known.QUESTIONS.items():
        say("")
        while True:
            try:
                found[name] = question.check(TYPED[name](), about)
                break
            except known.Wrong as e:
                say(f"  Not possible: {e}.", "")
        if name == "github":
            for line in pieces.reach({"github": found[name], "google": False, "zulip": {}, "keys": [], "starts": {}}):
                say(f"  Know this: {line}")
    return found


# --- The two texts -------------------------------------------------------------------------------------------------------

def edit(agent, texts):
    """In the person's own editor."""
    with tempfile.TemporaryDirectory(prefix="agent-", ignore_cleanup_errors=True) as folder:
        paths = {"instructions": Path(folder, f"instructions-of-{agent}.md"), "page": Path(folder, f"product-page-of-{agent}.md")}
        for name, path in paths.items():
            path.write_text(texts[name], encoding="utf-8")
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
        try:
            ran = subprocess.run(["sh", "-c", f'{editor} "$@"', "sh", *map(str, paths.values())], stdout=out)
            if ran.returncode:
                raise known.Wrong(f"the editor ended with {ran.returncode}, so nothing was taken from it")
            return {name: known.text(path.read_text(encoding="utf-8"), None) for name, path in paths.items()}
        except (OSError, ValueError) as e:
            raise known.Wrong(f"what the editor left cannot be read: {type(e).__name__}") from None


def ask_claude(agent, answers, texts, correction=""):
    say("", "Claude is writing the two texts. This can take some minutes.")
    try:
        return draft.draft(agent, answers, texts, correction)
    except draft.NoDraft as e:
        say(f"{e}.")
        return None


def settle(agent, answers, texts):
    """Both texts as the person wants them. What is given stays what Claude starts from."""
    found = ask_claude(agent, answers, texts)
    if not found:
        say(f"So these are the first versions, with a line \"{pieces.TO_DO}\" wherever something is to be written.")
    texts, shown = found or texts, None
    while True:
        for name, title in (("instructions", f"What {agent} is told in every run"), ("page", f"The product's page for it, .agents/{agent}.md")):
            rows = texts[name].splitlines()
            if shown is None:
                say("", f"{title}:", "", *(f"  | {row}" for row in rows))
            else:  # all of it again would hide what is new
                changes = [row for row in difflib.ndiff(shown[name].splitlines(), rows) if row[0] in "+-"]
                say("", f"{title}: {'these lines changed, - before and + now.' if changes else 'nothing changed.'}", *(f"  | {row}" for row in changes))
        shown = texts
        say("", f"Its tools: {', '.join(pieces.tools(agent, answers))}. They follow from the answers.", *(f"Know this: {line}" for line in pieces.reach(answers)), "")
        said = ask("Write the files with these texts? yes, no, show (all of it again), edit (in your editor), or say what Claude shall change:")
        if said.lower() in ("yes", "y"):
            return texts
        if said.lower() in ("no", "n"):
            raise Stopped
        if said.lower() == "show":
            shown = None
        elif said.lower() == "edit":
            try:
                texts = edit(agent, texts)
            except known.Wrong as e:
                say(f"Not possible: {e}.")
        elif said:
            texts = ask_claude(agent, answers, texts, said) or texts


# --- What is left ----------------------------------------------------------------------------------------------------------

class Told(NamedTuple):
    """One thing that is left to do, in its order."""
    step: str
    how: str  # a command or an address


def left(files, answers):
    agent, repository, name = files.agent, product_name(files), f"{files.config.product}-{files.agent}"
    public, how, steps = answers["definition"] == "public", answers["starts"], []
    texts = f"{(files.market if public else files.product).root / files.own[MARKET if public else PRODUCT]}/agents/{agent}.md", str(files.product.root / files.page)
    open_ = sum(answers[t].count(pieces.TO_DO) for t in draft.TEXTS)
    steps.append(Told("Read what was written" + (f", and write what is missing: {open_} places say \"{pieces.TO_DO}\"" if open_ else ""), " ".join(texts)))
    if public:
        steps.append(Told("Test the plugin, in the marketplace's checkout. It needs claude" + (" and zulipmcp, as images/shokobo-agent/Dockerfile of run-agent installs it," if answers["zulip"] else "") + " installed, and no login", f"python3 -m unittest discover -s {files.own[MARKET]}/tests"))
        steps.append(Told(f"Say in the marketplace's README.md what {agent} takes from a product, and propose that with the files above that are in {files.market.root}",
                          "https://github.com/shokobo/agents/pulls"))
    steps.append(Told(f"Propose to the product the files above that are in {files.product.root}", f"https://github.com/{repository}/pulls"))
    accounts, kept = result_keys(agent, answers)
    steps.append(Told(f"Make a place for each key in the product's store of keys, and what signs in there: the accounts {' and '.join(accounts)}; the keys {', '.join(kept)}", f"{REPOSITORY}#keys-in-the-store"))
    if answers["google"]:
        steps.append(Told(f"Give the account agent-{agent}-run its rights at Google, once it is there, and no more than it needs", "https://docs.cloud.google.com/iam/docs/granting-changing-revoking-access"))
    if answers["zulip"]:
        channels = ", ".join(pieces.quoted(c) for c in dict.fromkeys(answers["zulip"]["channels"].values()))
        steps.append(Told(f"Make a generic bot {name} on Zulip (the gear > Settings > Bots), add it to {channels}, and store its zuliprc as agent-{agent}-zulip", "https://zulip.com/help/add-a-bot-or-integration"))
    steps.append(Told(f"Make a login of Claude for it alone, and store it as agent-{agent}-{known.CLAUDE}", "claude setup-token"))
    if answers["keys"]:
        steps.append(Told(f"Store its other keys: {', '.join(f'agent-{agent}-{key}' for key in answers['keys'])}", f"{REPOSITORY}#keys-in-the-store"))
    gaps = cannot_set_up(answers)
    steps.append(Told(("Make its app, and test it" if answers["github"] else "Check all of it, and test it") + (", from a fresh copy of run-agent" + (f". It does not yet take {', or '.join(gaps)}" if gaps else "")),
                      f"scripts/agent setup {agent} --repository {repository}"))
    if "schedule" in how or "events" in how:
        steps.append(Told(f"It starts by itself only when {runs.SWITCH} names it. The command above asks you that after the test", f"https://github.com/{repository}/settings/variables/actions"))
    if "asked" in how:
        steps.append(Told("Ask it something", f"gh workflow run agent-{agent}.yml --repo {repository} --ref main --raw-field task=\"YOUR TASK\""))
    return steps


def cannot_set_up(answers):
    """What `agent setup` refuses today. README.md, "Setting an agent up", says the same."""
    return [*(["an agent that the product keeps"] if answers["definition"] == "product" else []),
            *(["one that an event starts"] if "events" in answers["starts"] else []),
            *(["one without a schedule"] if "schedule" not in answers["starts"] else [])]


def result_keys(agent, answers):
    """(accounts, keys) that the product's store needs for it."""
    brought = [definition.KINDS[kind].secret for kind in pieces.identities(answers)]
    return ([f"agent-{agent}", *([f"agent-{agent}-run"] if answers["google"] else [])],
            [known.stored_as(agent, key) for key in (*pieces.secrets(answers), *filter(None, brought))])


# --- The command --------------------------------------------------------------------------------------------------------------

def refuse_name(name):
    why = ("it is the plugin that every agent loads" if name == COMMON else "it is longer than 20 characters" if len(name) > 20
           else "it ends in -run, which is the name of an agent's second account" if name.endswith("-run")
           else "it must be lower-case words of letters and digits, joined by single hyphens, and begin with a letter" if not definition.is_agent(name)
           else "without quotes, YAML reads it as something other than text, and the workflow would have no such agent" if known.NOT_TEXT.fullmatch(name) else None)
    if why:
        raise Refused(f"{look.plain(name)} is not a name that an agent can have: {why}")


def read_answers(args, about):
    try:
        data = sys.stdin.buffer.read() if args.answers == "-" else Path(args.answers).read_bytes()
    except OSError as e:
        raise Refused(f"--answers: {args.answers} cannot be read: {e.strerror}") from None
    try:
        return known.check_all(known.read_file(data), about)
    except known.Unusable as e:
        raise Refused(f"--answers: {len(e.problems)} {'answer is' if len(e.problems) == 1 else 'answers are'} missing or wrong:", *(f"  {p}" for p in e.problems),
                      f"What each can be: {REPOSITORY}#the-answers") from None


def begin(args):
    """The two checkouts, for a name that an agent can have."""
    refuse_name(args.agent)
    if args.action and not COMMIT.fullmatch(args.action):
        raise Refused("--action must be the full name of a commit, 40 characters")
    if args.draft and not args.answers:
        raise Refused("--draft needs --answers")
    return Files(args.agent, Checkout(MARKET, args.marketplace), Checkout(PRODUCT, args.product))


def create(args, files):
    there, about = files.there(), known.About(args.agent, files.config.marketplace_key, files.stored())
    if theirs := sorted(name for name in about.stored if name in [known.stored_as(args.agent, key) for key in (known.CLAUDE, *(kind.secret for kind in definition.KINDS.values()))]):
        raise Refused(f"the name {args.agent} is taken: {theirs[0]} in the store of keys is the key of another agent")
    for tool in ("git", "claude"):
        if not shutil.which(tool):
            raise Refused(f"{tool} is not installed")
    person = not args.answers
    if person:
        if taken := files.taken(there):
            raise Refused(f"the name {args.agent} is taken:", *(f"  {w}" for w in taken), "Choose another name. An agent that exists is changed in its files, by hand.")
        if not (sys.stdin.isatty() and out.isatty()):
            raise Refused("this needs a terminal and a person. Without them, give all answers with --answers", f"What each can be: {REPOSITORY}#the-answers")
        say(f"A new agent, {args.agent}. Nothing is written before you have seen it and said yes. Ctrl-C stops.")
    runs_on = commit = None
    answers = None if person else read_answers(args, about)
    runs_on, commit = find_runner(files, None if person else answers.get("runs_on"), person), find_commit(files, args.action)
    answers = answers or ask_all(about)
    answers["runs_on"] = runs_on
    refuse_taken(files, answers, commit, runs_on)
    if not args.action and (PRODUCT, files.workflow) in there:
        say(f"The action stays at the commit that {files.workflow} names already: {commit}")
    first = {"instructions": pieces.instructions(args.agent, answers), "page": pieces.page(args.agent, answers)}
    if missing := [name for name in draft.TEXTS if name not in answers]:
        given = {name: answers.get(name, first[name]) for name in draft.TEXTS}
        if args.draft:
            found = ask_claude(args.agent, answers, given)
            if not found:
                raise Refused("there is no draft")
            answers.update({name: found[name] for name in missing})
        elif person or args.answers != "-" and sys.stdin.isatty() and out.isatty():
            answers.update(settle(args.agent, answers, given))
        else:
            raise Refused(f"--answers: {' and '.join(missing)} {'is' if len(missing) == 1 else 'are'} missing, and nobody is here to read a draft",
                          "Have Claude draft it with --draft, read it, and give what it prints with --answers.")
    if args.draft:
        print(pieces.as_json(answers), end="", flush=True)
        return
    try:
        finish(args, files, answers, commit, runs_on)
    except Refused:
        if person or missing:
            say("", GO_ON, pieces.as_json(answers))
        raise


def finish(args, files, answers, commit, runs_on):
    """All that is said afterwards is worked out before the write, so that little can go wrong after it."""
    agent = args.agent
    new, changed = make(files, answers, commit, runs_on)
    read_back(files, answers, new, changed)
    fresh = [where for where in new if files.read(*where) is None]
    roots, reach, steps = {MARKET: files.market.root, PRODUCT: files.product.root}, pieces.reach(answers), left(files, answers)
    paths = {kind: [p for k, p in new if k == kind] for kind in roots}
    if answers["definition"] == "public":
        paths[MARKET].append(LIST)
    if answers["zulip"]:
        paths[PRODUCT].append(settings.CONFIG)
    accounts, kept = result_keys(agent, answers)
    for_a_program = pieces.as_json({"agent": agent, "answers": answers, "files": paths, "workflow": pieces.workflow_name(agent), "accounts": accounts, "keys": kept,
                                    "tools": pieces.tools(agent, answers), "reach": reach, "left": [step._asdict() for step in steps]})
    write(files, answers, new, changed)
    say("", "Written, and nothing was committed or sent:" if files.written else "All of it was there already, as these answers give it. Nothing was written.",
        *(f"  {roots[kind] / path}" for kind, path in fresh), *(f"  {roots[kind] / path} (one entry more)" for kind, path in changed))
    if reach:
        say("", "Know this before you propose it:", *(f"  {line}" for line in reach))
    say("", "What is left, in this order:", *(f"  {n}. {step.step}:\n     {step.how}" for n, step in enumerate(steps, 1)))
    if args.json:
        print(for_a_program, end="", flush=True)


def main(args):
    """The exit code."""
    global out
    out = sys.stderr if args.json or args.draft else sys.stdout
    os.umask(0o022)  # they are files for others to read
    for s in programs.SIGNALS:
        signal.signal(s, programs.stop)
    files = None
    try:
        files = begin(args)
        create(args, files)
        return 0
    except BaseException as e:  # noqa: BLE001 - however it ends, it says which of the two is true
        for s in programs.SIGNALS:
            signal.signal(s, signal.SIG_IGN)
        stopped = isinstance(e, (KeyboardInterrupt, Stopped))
        if files and files.written:
            lines, code = ["All files were written, but this ended before it had said what is left" + ("." if stopped else f": {type(e).__name__}."),
                           "Run it again, and it writes nothing twice and says it.", GO_ON, pieces.as_json(files.written)], 3
        elif stopped:
            lines, code = ["Stopped by you. Nothing was written."], 2
        elif isinstance(e, Refused):
            lines, code = [f"Nothing was written: {e.lines[0]}{'' if e.lines[0].endswith(':') else '.'}", *e.lines[1:]], 1
        elif isinstance(e, Stop):
            lines, code = [f"Nothing was written: {e}."], 1
        elif isinstance(e, OSError):
            lines, code = [f"Nothing was written: {e.strerror or type(e).__name__}."], 1
        else:
            raise
    with contextlib.suppress(OSError, ValueError):
        print("", *lines, sep="\n", file=sys.stderr, flush=True)
    for stream in (sys.stdout, sys.stderr):  # what could not be printed must not change the exit code when Python ends
        try:
            stream.flush()
        except (OSError, ValueError):
            os.dup2(os.open(os.devnull, os.O_WRONLY), stream.fileno())
    return code
