"""Where an agent's plugin is, the marketplace or the product's own repository, each read at one commit, and
the plugin written out as plain files."""
import base64
import os
import posixpath
import re
import subprocess
from pathlib import Path

import programs
from common import NO_PLUGIN, Stop

MARKETPLACE = "https://github.com/shokobo/agents.git"
COMMON = "common"  # the plugin that every agent loads
SHARED = "skills/"  # where a plugin's links may lead
PART = re.compile(r"[A-Za-z0-9._-]+")
NO_PART = (".", "..", ".git")  # git refuses them too, in what it fetches itself
MOST = 100_000_000  # bytes: GitHub takes no larger file
FILES, LINK, FOLDER = {"100644": 0o600, "100755": 0o700}, "120000", "040000"


def git(folder, *args, failed, key=None):
    settings = {"fetch.fsckObjects": "true", "http.followRedirects": "false", "credential.helper": "",
                "maintenance.auto": "false", "gc.auto": "0"}
    if key:
        # In the environment of this one process: not on its command line and in no file.
        settings["http.extraHeader"] = "Authorization: Basic " + base64.b64encode(b"x-access-token:" + key.strip()).decode()
    env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": "/nonexistent", "LC_ALL": "C",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
           "GIT_ALLOW_PROTOCOL": MARKETPLACE.split(":")[0], "GIT_CONFIG_COUNT": str(len(settings))}
    for i, (name, value) in enumerate(settings.items()):
        env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"] = name, value
    try:
        ran = programs.run(["git", "-C", str(folder), *args], 300, env=env, most=MOST)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        ran = None
    if ran is None or ran.returncode:
        raise Stop(NO_PLUGIN, failed)  # without git's words, which could repeat what it was given
    return ran.stdout


class Commit:
    """One commit of a repository that has plugins in `holder`. Files are read from git's objects, never checked
    out, so no link, filter or setting in them does anything."""

    holder = name = None  # `name` is what a message calls the repository

    def __init__(self, folder):
        self.folder = folder  # a repository of this run's own, without a setting from elsewhere
        git(folder, "init", "--quiet", "--bare", "--template=", failed="git could not make a repository")

    def read_tree(self, commit, *only):
        rows = []
        for row in git(self.folder, "ls-tree", "-r", "-t", "-z", commit, *only, failed=f"{self.name} cannot be listed").split(b"\0")[:-1]:
            head, path = row.split(b"\t", 1)
            mode, _, oid = head.decode().split()
            rows.append((path.decode("utf-8", "surrogateescape"), mode, oid))
        self.keep_tree(commit, rows)

    def keep_tree(self, commit, rows):
        """`rows` are (path, mode, object), of folders too."""
        self.commit = commit
        self.tree, seen = {}, set()  # path -> (mode, object), without folders
        for path, mode, oid in rows:
            if path in seen:
                raise Stop(NO_PLUGIN, f"{self.name} has a file or folder twice, under one name")
            seen.add(path)
            if mode != FOLDER:
                self.tree[path] = (mode, oid)

    def content(self, path):
        return git(self.folder, "cat-file", "blob", self.tree[path][1], failed=f"a file of {self.name} cannot be read")

    def below(self, folder):
        return [p for p in self.tree if p.startswith(folder.rstrip("/") + "/")]

    def has(self, agent):
        """Whether there is anything of a plugin with this name, whole or not."""
        for path in (self.holder.rstrip("/"), self.holder + agent):
            if path in self.tree:
                raise Stop(NO_PLUGIN, f"{path} of {self.name} is not a folder")
        return bool(self.below(self.holder + agent))

    def read_link(self, path):
        """{path in the plugin: file it stands for}, for a link to something in skills/."""
        target = self.content(path).decode("utf-8", "replace")
        goal = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
        if goal in self.tree:
            found = {path: goal}
        else:
            found = {path + p[len(goal):]: p for p in self.below(goal)}
        if not goal.startswith(SHARED) or not found or any(self.tree[p][0] not in FILES for p in found.values()):
            raise Stop(NO_PLUGIN, "a link in a plugin leads to something other than plain files in skills/")
        return found

    def plugin(self, name):
        """{path in the plugin: file it stands for}, or Stop if it holds anything that a run must not get."""
        start = f"{self.holder}{name}/"
        if start + ".claude-plugin/plugin.json" not in self.tree:
            raise Stop(NO_PLUGIN, f"{self.name} has no plugin {name} at this version: {start} has no .claude-plugin/plugin.json")
        files = {}
        for path in self.below(start):
            files.update(self.read_link(path) if self.tree[path][0] == LINK else {path: path})
        files = {path[len(start):]: source for path, source in files.items()}
        for path, source in files.items():
            if self.tree[source][0] not in FILES or not all(PART.fullmatch(p) and p.lower() not in NO_PART for p in path.split("/")):
                raise Stop(NO_PLUGIN, f"the plugin {name} holds something other than plain files with plain names")
        return files

    def write_plugin(self, name, folder):
        """Writes the plugin into `folder`, which is new. A link becomes a copy of what it leads to."""
        files = self.plugin(name)
        folder.mkdir()
        for path, source in files.items():
            at = folder.joinpath(*path.split("/"))
            at.parent.mkdir(parents=True, exist_ok=True)
            at.write_bytes(self.content(source))
            at.chmod(FILES[self.tree[source][0]])


class Marketplace(Commit):
    """One version of it."""

    holder, name = "plugins/", "the marketplace"

    def __init__(self, version, key, folder):
        super().__init__(folder)
        ref = "refs/heads/main" if version == "main" else f"refs/tags/{version}"
        git(folder, "fetch", "--quiet", "--no-tags", "--depth=1", MARKETPLACE, f"{ref}:refs/version", key=key,
            failed=f"the marketplace could not be read at {version}: it must be main or a tag that is there, "
                   "and the key, if it needs one, must be good")
        self.read_tree(git(folder, "rev-parse", "--verify", "refs/version^{commit}",
                      failed=f"{version} of the marketplace is not a commit").decode().strip())


class Product(Commit):
    """The repository that the job has checked out, at the commit that the run started on. Of the clone only
    git's store of objects is used: not its files, settings, branches or replacements. The objects are trusted:
    git does not compare a file's text with its hash when it reads it."""

    holder, name = ".agents/", "this repository"

    def __init__(self, checkout, commit, folder):
        super().__init__(folder)
        failed = "the commit that the run started on cannot be read: --checkout must be a clone that holds it, and --commit its full name"
        objects = Path(checkout, ".git/objects")
        if not checkout or not re.fullmatch("[0-9a-f]{40}", commit) or not objects.is_dir():
            raise Stop(NO_PLUGIN, failed)
        Path(folder, "objects/info/alternates").write_bytes(os.fsencode(objects.resolve()) + b"\n")
        if git(folder, "cat-file", "-t", commit, failed=failed) != b"commit\n":
            raise Stop(NO_PLUGIN, failed)
        self.read_tree(commit, ".agents", "skills")

    def has(self, agent):
        """A folder that holds nothing but `skills/` is no plugin of the agent."""
        return super().has(agent) and any(not p.startswith(f"{self.holder}{agent}/skills/") for p in self.below(self.holder + agent))


def only_one(agent, marketplace, product):
    """The one of the two that has the agent's plugin."""
    found = [place for place in (marketplace, product) if place.has(agent)]
    if len(found) != 1:
        is_in = f"the plugin {agent} is in both" if found else f"there is no plugin {agent}: it is in neither"
        raise Stop(NO_PLUGIN, f"{is_in} {marketplace.name} {'and' if found else 'nor'} {product.holder}{agent}/ of {product.name}, and must be in exactly one of them")
    return found[0]
