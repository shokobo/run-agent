"""The marketplace, read at one version, and its plugins written out as plain files."""
import base64
import os
import posixpath
import re
import subprocess

import programs
from common import NO_PLUGIN, Stop

MARKETPLACE = "https://github.com/shokobo/agents.git"
COMMON = "common"  # the plugin that every agent loads
SHARED = "skills/"  # where a plugin's links may lead
PART = re.compile(r"[A-Za-z0-9._-]+")
MOST = 100_000_000  # bytes: GitHub takes no larger file
FILES, LINK = {"100644": 0o600, "100755": 0o700}, "120000"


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


class Marketplace:
    """One version of it. Files are read from git's objects, never checked out, so no link, filter or
    setting in them does anything."""

    def __init__(self, version, key, folder):
        self.folder = folder
        git(folder, "init", "--quiet", "--bare", "--template=", failed="git could not make a repository")
        ref = "refs/heads/main" if version == "main" else f"refs/tags/{version}"
        git(folder, "fetch", "--quiet", "--no-tags", "--depth=1", MARKETPLACE, f"{ref}:refs/version", key=key,
            failed=f"the marketplace could not be read at {version}: it must be main or a tag that is there, "
                   "and the key, if it needs one, must be good")
        self.commit = git(folder, "rev-parse", "--verify", "refs/version^{commit}",
                          failed=f"{version} of the marketplace is not a commit").decode().strip()
        self.tree = {}  # path -> (mode, object)
        for row in git(folder, "ls-tree", "-r", "-z", self.commit, failed="the marketplace cannot be listed").split(b"\0")[:-1]:
            head, path = row.split(b"\t", 1)
            mode, _, oid = head.decode().split()
            self.tree[path.decode("utf-8", "surrogateescape")] = (mode, oid)

    def content(self, path):
        return git(self.folder, "cat-file", "blob", self.tree[path][1], failed="a file of the marketplace cannot be read")

    def below(self, folder):
        return [p for p in self.tree if p.startswith(folder.rstrip("/") + "/")]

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

    def write_plugin(self, name, folder):
        """Writes the plugin into `folder`, which is new. A link becomes a copy of what it leads to."""
        start = f"plugins/{name}/"
        if start + ".claude-plugin/plugin.json" not in self.tree:
            raise Stop(NO_PLUGIN, f"the marketplace has no plugin {name} at this version")
        files = {}
        for path in self.below(start):
            files.update(self.read_link(path) if self.tree[path][0] == LINK else {path: path})
        folder.mkdir()
        for path, source in files.items():
            parts = path[len(start):].split("/")
            mode = FILES.get(self.tree[source][0])
            if mode is None or not all(PART.fullmatch(p) and p not in (".", "..") for p in parts):
                raise Stop(NO_PLUGIN, f"the plugin {name} holds something other than plain files with plain names")
            at = folder.joinpath(*parts)
            at.parent.mkdir(parents=True, exist_ok=True)
            at.write_bytes(self.content(source))
            at.chmod(mode)
