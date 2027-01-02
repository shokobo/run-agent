"""The product's repository as `agent setup` reads it: from GitHub, with the login that `gh` keeps. It may be
private, so nothing of it is written to the disk, and of its files only what is needed is read."""
import re

import person
from common import Refused, Stop
from look import plain
from plugins import FOLDER, SHARED, Product

OBJECT = re.compile("[0-9a-f]{40,64}")


class ProductOnGitHub(Product):
    """At one commit. What a run reads from the job's clone with git, this asks GitHub for; what it may be is
    judged by the same code."""

    def __init__(self, repository, commit):
        self.name = repository
        rows = [row for row in self.rows(commit) if row[0] in (self.holder.rstrip("/"), SHARED.rstrip("/"))]
        for top, mode, number in tuple(rows):
            if mode == FOLDER:
                rows += [(f"{top}/{path}", *row) for path, *row in self.rows(number, "?recursive=1")]
        self.keep_tree(commit, rows)

    def rows(self, number, how=""):
        """[(path, mode, object)] of a folder, or of the top one of a commit."""
        what = f"the files of {self.name}"
        answer = person.gh_json(what, f"repos/{self.name}/git/trees/{number}{how}")
        if answer.get("truncated") is not False:
            raise Refused(f"{what}: more than can be read")
        try:
            rows = [(row["path"], row["mode"], row["sha"]) for row in answer["tree"]]
        except (KeyError, TypeError):
            raise Refused(f"{what}: no usable answer") from None
        if not all(isinstance(value, str) for row in rows for value in row) or not all(OBJECT.fullmatch(number) for _, _, number in rows):
            raise Refused(f"{what}: no usable answer")
        return rows

    def same_at(self, commit, agent):
        """Whether the agent's plugin was the same at another commit, with the skills that it links to."""
        if commit == self.commit:
            return True
        try:
            mine, other = ({path: at.tree[source] for path, source in at.plugin(agent).items()} for at in (self, ProductOnGitHub(self.name, commit)))
        except Stop:  # it was not there, or nothing that a run can get
            return False
        return mine == other

    def content(self, path):
        return person.gh(f"{plain(path)} of {self.name}", f"repos/{self.name}/git/blobs/{self.tree[path][1]}", "application/vnd.github.raw+json")
