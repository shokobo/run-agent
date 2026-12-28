#!/usr/bin/env python3
"""The fixed checks on a change proposed to this repository.

Usage: checks.py REPOSITORY --base COMMIT --head COMMIT [--git DIR]
  REPOSITORY  a key of PATHS; --base the tip of main; --git a repository holding both commits
Exit 0: nothing found. 1: findings, one per line. 2: the change could not be read.

This one file, with Python's standard library and git, is all it needs. It reads files as text and
runs nothing from them.
"""
import argparse
import base64
import contextlib
import html
import json
import os
import posixpath
import re
import signal
import subprocess
import sys
import unicodedata
import urllib.parse
from typing import NamedTuple

# What a change may touch: a name ending in / is a folder, any other is one file at the root.
PATHS = {
    "agents": ("plugins/", "skills/", ".claude-plugin/marketplace.json", "README.md"),
    "run-agent": ("action/", "images/", "scripts/", "tests/", "action.yml", "README.md"),
}
# Where a symlink may be, and the folder its target must be in.
LINKS = {"agents": ("plugins/", "skills/")}
MANIFESTS = {"agents": ".claude-plugin/marketplace.json"}
PLUGIN_MANIFEST = "/.claude-plugin/plugin.json"

FILE, EXECUTABLE, LINK, FOLDER = "100644", "100755", "120000", "40000"
# Plain names only, and none starting with ".git": .github, .gitattributes (it can hide a file
# from the reviewer's diff), .gitmodules.
PLAIN_PATH = re.compile(r"[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*")

# What a change may be at most, so that no input, a stranger's included, costs more than this. More
# is refused, never cut. SECONDS ends whatever is still slow within them.
MAX_COMMITS, MAX_ENTRIES, MAX_DEPTH = 100, 200_000, 40  # entries: of all folders read, all commits
MAX_FILE, MAX_READ, MAX_LINE = 1_000_000, 10_000_000, 4_000  # bytes, bytes, characters
MAX_PATH = 500  # characters; with MAX_ENTRIES, what all names together can take in memory
MAX_SHOWN, SECONDS = 200, 240

# Common forms with a prefix.
KEYS = (
    ("a private key", re.compile(r"BEGIN[ A-Z0-9]{0,40}PRIVATE KEY|PuTTY-User-[K]ey-File")),
    ("a GitHub token", re.compile(r"gh[a-z]_[A-Za-z0-9]{12,}|github_pat_[A-Za-z0-9_]{12,}")),
    ("an Anthropic key", re.compile(r"sk-ant-[A-Za-z0-9_-]{12,}")),
    ("a Google key", re.compile(r"AIza[A-Za-z0-9_-]{20,}|ya29\.[A-Za-z0-9_-]{12,}|GOCSPX-[A-Za-z0-9_-]{12,}"
                                r"|(?<![A-Za-z0-9])1//0[A-Za-z0-9_-]{20,}")),
    ("a Stripe key", re.compile(r"(?:[srp]k_(?:live|test)|whsec)_[A-Za-z0-9]{12,}")),
    ("an AWS key", re.compile(r"(?:AKIA|ASIA)[A-Z0-9]{16}")),
    ("a key of a service", re.compile(r"(?<![A-Za-z0-9])(?:np[a-z]_[A-Za-z0-9]{10,}|xox[a-z]-[A-Za-z0-9-]{12,}"
                                      r"|sk-(?=[A-Za-z_-]{0,60}[0-9])[A-Za-z0-9_-]{24,})")),
    ("a signed token", re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}")),
    # Not `${token}`, `$TOKEN` (capitals only: a password can start with a `$`), `<token>` or `***`, which stand for one, nor an image's tag and digest.
    ("a password in an address", re.compile(r"[a-z0-9+]{1,20}://[^\s/:@]{0,200}:(?!(?:\$\{\w+\}|\$[A-Z][A-Z0-9_]*|<[^\s<>]*>|\*+)@)"
                                            r"[^\s/@]{1,200}@(?!sha256:)")),
)

# Many keys have no prefix, so any run of 32 letters and digits counts as one, and so does base64
# that ends in `=`. A commit or a digest is told from a key by what it is attached to, directly
# before or after it, never by what else stands on the line.
LONG_RUN = re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9]{32,}(?![A-Za-z0-9])")
PADDED = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{30,}={1,2}(?![A-Za-z0-9=])")
COMMIT_BEFORE = re.compile(r"""(?:
      (?<![\w./-])[\w.-]+/[\w./-]+@                                     # owner/repository@
    | https://github\.com/[\w.-]+/[\w.-]+/(?:commits?|tree|blob|raw|archive|compare)/(?:[0-9a-f]{40}\.{2,3})?
    | https://raw\.githubusercontent\.com/[\w.-]+/[\w.-]+/
    | (?<![\w-])(?:\w+_)?(?:sha|sha1|ref|rev|commit|revision)["']?\s?[:=]\s?["']?       # ref: , "sha": "
    | (?<![\w-])(?:commit|revision)\s
    | (?<![\w-])git\s(?:checkout|switch|reset|show|cherry-pick|revert|fetch|merge|rebase|log|diff)
      (?:\s(?:--?[a-z][a-z-]*|origin))*\s
    )$""", re.X | re.I)
DIGEST_BEFORE = re.compile(r"""(?<![\w-])(?![\w-]*hmac)(?:[\w-]*[_-])?sha-?(256|384|512)(?:sums?)?["']?\s?[:=]\s?["']?
    (?:sha\1:)?$""", re.X | re.I)
# A line of a checksum file: the digest, two spaces (or a space and a star), a file's name.
CHECKSUM_BEFORE, CHECKSUM_AFTER = re.compile(r"(?:^|[\"'`])$"), re.compile(r" [ *][\w-]*[./][\w./-]*(?=[\"'`\s]|$)")
DIGEST_LENGTH = {"256": 64, "384": 96, "512": 128}
# A lockfile's integrity value, whole: sha512-<88 characters of base64>.
INTEGRITY = re.compile(r"(?<![\w-])sha(?:256-[A-Za-z0-9+/]{43}=|384-[A-Za-z0-9+/]{64}|512-[A-Za-z0-9+/]{86}==)(?![A-Za-z0-9+/=])")
BASE64 = re.compile(r"[A-Za-z0-9+/_-]{16,}")
ESCAPE = re.compile(r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|U(00[01][0-9a-fA-F]{5}))")
# Characters that show as nothing although their category says otherwise (Unicode's
# Default_Ignorable_Code_Point outside category C, and the blank Braille pattern).
UNSEEN = {0x34F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x2800, 0x3164, 0xFFA0,
          *range(0x180B, 0x1810), *range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0)}


class Unreadable(Exception):
    """The change is not in a form these checks can vouch for. Its text is safe to print."""


class Finding(NamedTuple):
    place: str
    rule: str


class Text(NamedTuple):
    """One piece of text that becomes public, and how to name it without repeating it."""
    place: str
    text: str


class FileChange(NamedTuple):
    path: str
    mode: str | None  # None: deleted
    old: bytes | None
    new: bytes | None


class Commit(NamedTuple):
    id: str
    people: tuple  # (name, address) of the author and of the committer
    raw: bytes
    files: list  # of FileChange
    tree: dict  # path -> (mode, object id), after the commit
    before: dict  # the same, before it


# --- Text ----------------------------------------------------------------------------------------

def fold(text):
    """Compatibility forms and accents undone: fullwidth, styled and accented letters become plain."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.category(c).startswith("M"))


def refused_character(c):
    """Why a character may not be there, or None. What passes is visible, and any letter or digit
    folds to plain ASCII, so a word or a key cannot be written with look-alikes."""
    if " " <= c <= "~" or c == "\t":
        return None
    category = unicodedata.category(c)
    if c == "\ufffd":
        return "bytes that are not UTF-8 text"
    if category[0] in "CZ" or ord(c) in UNSEEN:
        return f"an invisible, control or direction-changing character (U+{ord(c):04X})"
    # Symbols that draw a letter (negative circled, regional indicator) say so in their name only.
    if (not all(f.isascii() or unicodedata.category(f)[0] not in "LN" for f in fold(c))
            or not fold(c).isascii() and "LETTER " in unicodedata.name(c, "")):
        return f"a letter or digit outside the Latin alphabet (U+{ord(c):04X})"
    return None


def show(line):
    """The line with its HTML entities as a page shows them. One with more digits than any character
    has becomes U+FFFD, which is refused."""
    return html.unescape(re.sub(r"&#(?:[0-9]{8,}|[xX][0-9a-fA-F]{7,});?", "\ufffd", line))


def unescape(line):
    def char(m):
        code = int(m[1] or m[2] or m[3], 16)
        return chr(code) if code <= sys.maxunicode else m[0]
    return show(urllib.parse.unquote(ESCAPE.sub(char, line), errors="ignore"))


def views(line):
    """The line as a reader may see or decode it: folded, with escapes undone, without the markup a
    page hides, and then each run of base64 decoded (from each of its first four letters, as a run
    may start inside a word)."""
    seen = [fold(line), fold(unescape(line)), re.sub(r"<[^<>]{0,300}>|[*`~\\]", "", fold(line))]
    for run in BASE64.findall(seen[0]):
        run = run.translate(str.maketrans("-_", "+/"))
        for start in range(4):
            part = run[start:]
            part = part[:-1] if len(part) % 4 == 1 else part
            seen.append(base64.b64decode(part + "=" * (-len(part) % 4)).decode("latin-1"))
    return seen


def name_in_code(run):
    """Whether a run is a long camelCase name: words of 4 letters or more on average. In a random
    key the kind of character changes at almost every one."""
    return (not run.islower() and not run.isupper()
            and len(run) >= 4 * len(re.findall(r"[A-Z]?[a-z]+|[A-Z]+|[0-9]+", run)))


def pinned(line, start, end):
    """Whether the run is a commit or a digest: hex of the right length, attached to what says so."""
    run, before, after = line[start:end], line[max(0, start - 200): start], line[end: end + 200]
    if not re.fullmatch("[0-9a-f]+", run):
        return False
    if len(run) == 40:
        return COMMIT_BEFORE.search(before) is not None
    if len(run) == 64 and CHECKSUM_BEFORE.search(before) and CHECKSUM_AFTER.match(after):
        return True
    label = DIGEST_BEFORE.search(before)
    # What an HMAC takes is a key, also when the name is in two words.
    return (label is not None and DIGEST_LENGTH[label[1]] == len(run)
            and not re.search(r"hmac[^A-Za-z0-9]*$", before[: label.start()], re.I))


def key_rules(line):
    seen = views(line)
    found = [name for v in seen for name, pattern in KEYS if pattern.search(v)]
    for v in seen[:2]:
        v = INTEGRITY.sub(" ", v)
        if any(not name_in_code(m[0]) and not pinned(v, *m.span()) for m in LONG_RUN.finditer(v)):
            found.append("a long run of letters and digits, as in a key")
        if any(all(re.search(kind, m[0]) for kind in ("[a-z]", "[A-Z]", "[0-9]")) for m in PADDED.finditer(v)):
            found.append("a long run of base64")
    return list(dict.fromkeys(found))


def text_findings(texts):
    """Keys and characters. Both hold for everything that becomes public."""
    out = []
    for place, text in texts:
        for n, line in enumerate(text.split("\n"), 1):
            where = f"{place}, line {n}"
            if len(line) > MAX_LINE:
                out.append(Finding(where, f"size: longer than {MAX_LINE} characters"))
                continue
            out += [Finding(where, "key: " + rule) for rule in key_rules(line)]
            refused = [refused_character(c) for v in (line, show(line)) for c in dict.fromkeys(v)]
            out += [Finding(where, "characters: " + r) for r in dict.fromkeys(refused) if r]
    return out


# --- Git -----------------------------------------------------------------------------------------

def git_env(**more):
    """git with no configuration but the repository's own, and none of the caller's settings."""
    return {"PATH": os.environ.get("PATH", os.defpath), "HOME": "/nonexistent", "LC_ALL": "C",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_TERMINAL_PROMPT": "0", **more}


class Objects:
    """Raw objects of a repository, read by id, so that no setting, filter or quoting is in between."""

    def __init__(self, git_dir):
        self.git_dir = str(git_dir)
        self.bytes = self.entries = 0
        self.cat = subprocess.Popen(["git", "-C", self.git_dir, "cat-file", "--batch"], env=git_env(),
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.cat.kill()
        self.cat.stdout.close()
        self.cat.wait()
        with contextlib.suppress(BrokenPipeError):
            self.cat.stdin.close()

    def read(self, oid, kind):
        self.cat.stdin.write(oid.encode() + b"\n")
        self.cat.stdin.flush()
        head = self.cat.stdout.readline().split()
        if len(head) != 3 or head[1] != kind.encode():
            raise Unreadable(f"git object {oid[:12]} is missing or is not a {kind}")
        size = int(head[2])
        self.bytes += size
        if size > MAX_FILE or self.bytes > MAX_READ:
            raise Unreadable(f"the change is too large to check: at most {MAX_FILE:,} bytes a file and "
                             f"{MAX_READ:,} in all")
        data = self.cat.stdout.read(size)
        self.cat.stdout.read(1)
        return data

    def tree(self, oid, prefix="", depth=0):
        """path -> (mode, id) of every file below; a folder with nothing in it is listed itself."""
        data, at, out, names = self.read(oid, "tree"), 0, {}, set()
        while at < len(data):
            end = data.index(b"\0", at)
            mode, name = data[at:end].split(b" ", 1)
            child, at = data[end + 1: end + 21].hex(), end + 21
            name = name.decode("utf-8", "surrogateescape")
            if name in names or "/" in name or name in ("", ".", ".."):
                raise Unreadable(f"tree {oid[:12]} is malformed")
            names.add(name)
            self.entries += 1
            if self.entries > MAX_ENTRIES or depth > MAX_DEPTH:
                raise Unreadable("the change has too many commits, files or nested folders to check")
            if len(prefix) + len(name) > MAX_PATH:
                raise Unreadable(f"the change has a file name longer than {MAX_PATH} characters, folders included")
            if mode == FOLDER.encode():
                out.update(self.tree(child, prefix + name + "/", depth + 1) or {prefix + name: (FOLDER, child)})
            else:
                out[prefix + name] = (mode.decode("latin-1"), child)
        return out


PERSON = re.compile(r"(author|committer) ([^<>\n]*) <([^<>\n]*)> [0-9]{1,12} [+-][0-9]{4}")


def read_change(git_dir, base, head):
    """Every commit that `head` has and `base` lacks, oldest first, with all that it brings."""
    listed = subprocess.run(["git", "-C", str(git_dir), "rev-list", "--reverse", "--topo-order", "--parents",
                             f"--max-count={MAX_COMMITS + 1}", "--end-of-options", head, "^" + base], env=git_env(), capture_output=True, text=True)
    if listed.returncode:
        raise Unreadable("git cannot list the commits between main and the change")
    rows = [line.split() for line in listed.stdout.splitlines()]
    if not rows:
        raise Unreadable("there is no commit that main does not have already")
    if len(rows) > MAX_COMMITS:
        raise Unreadable(f"the change has more than {MAX_COMMITS} commits")
    commits = []
    with Objects(git_dir) as objects:
        for row in rows:
            oid = row[0]
            # One line of commits: what each one brings is then its difference to its parent.
            if len(row) != 2:
                raise Unreadable(f"commit {oid[:12]} is a merge or has no parent: "
                                 "propose a line of ordinary commits on top of main")
            commits.append(read_commit(objects, oid, row[1]))
    return commits


def read_first(git_dir, head):
    """The first commit of an empty repository, whole. `head` is its full id."""
    with Objects(git_dir) as objects:
        return [read_commit(objects, head, None)]


def written(commit):
    """What people wrote into a commit: from the author's line to the end of the message."""
    return "author " + commit.raw.decode("utf-8", "replace").split("\nauthor ", 1)[1]


def tree_of(objects, commit):
    return objects.tree(objects.read(commit, "commit").split(b"\n", 1)[0].split()[1].decode())


def read_commit(objects, oid, parent):
    raw = objects.read(oid, "commit")
    header = raw.split(b"\n\n", 1)[0].decode("utf-8", "replace").split("\n")
    people = [PERSON.fullmatch(line) for line in header[-2:]]
    fields = ["tree", *(["parent"] if parent else []), "author", "committer"]
    # Any other line (a signature, an encoding, one of the committer's own) would be published
    # unread by people and unreadable to these checks.
    if [line.split(" ")[0] for line in header] != fields or not all(people):
        raise Unreadable(f"commit {oid[:12]} has more in its header than a tree, a parent, an author and a "
                         "committer (a signature, for example): commit without it")
    before, after = tree_of(objects, parent) if parent else {}, tree_of(objects, oid)

    def content(entry):
        return objects.read(entry[1], "blob") if entry and entry[0] in (FILE, EXECUTABLE, LINK) else None

    files = [FileChange(path, after.get(path, (None,))[0], content(before.get(path)), content(after.get(path)))
             for path in sorted({*before, *after}) if before.get(path) != after.get(path)]
    return Commit(oid, tuple((m[2], m[3]) for m in people), raw, files, after, before)


# --- The checks ----------------------------------------------------------------------------------

def file_place(commit, number, path):
    """The file's name, unless the name itself is what must not be repeated."""
    safe = PLAIN_PATH.fullmatch(path) and not key_rules(path)
    return f"{path if safe else f'changed file {number} (name withheld)'} in commit {commit.id[:12]}"


def decoded(data):
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return None if "\0" in text else text


def change_texts(commits):
    """All text the commits publish: headers, messages, file names, contents and link targets."""
    out = []
    for c in commits:
        out.append(Text(f"author, committer or message of commit {c.id[:12]}", written(c)))
        for n, f in enumerate(c.files, 1):
            if f.mode is None:
                continue
            place = file_place(c, n, f.path)
            out.append(Text(f"name of {place}", f.path.encode("utf-8", "surrogateescape").decode("utf-8", "replace")))
            text = decoded(f.new) if f.new is not None else None
            if text is not None:
                out.append(Text(place, text))
    return out


def allowed_path(repository, path):
    return (PLAIN_PATH.fullmatch(path) is not None
            and any(path.startswith(p) if p.endswith("/") else path == p for p in PATHS[repository])
            and not any(part.lower().startswith(".git") or part.lower() == "codeowners" for part in path.split("/")))


def bad_link(repository, tree, path, target):
    """Whether a symlink is anything but a plugin's plain relative link to a file or folder in skills/."""
    if repository not in LINKS:
        return True
    holder, shared = LINKS[repository]
    folder = posixpath.dirname(path)
    goal = posixpath.normpath(posixpath.join(folder, target))
    inside = [p for p in tree if p == goal or p.startswith(goal + "/")]
    return not (path.startswith(holder) and goal.startswith(shared) and target == posixpath.relpath(goal, folder)
                and inside and all(tree[p][0] in (FILE, EXECUTABLE) for p in inside))


def parses(data):
    def refuse(_):
        raise ValueError
    try:
        return isinstance(json.loads(data.decode("utf-8"), parse_constant=refuse), dict)
    except (ValueError, RecursionError):
        return False


def fixed_findings(repository, git_dir, commits, others=(), owner_files=()):
    """Every finding of the fixed checks on the commits and on `others`, the texts beside them.
    `owner_files` are paths that may be there although PATHS lacks them; the command line names none."""
    out = []
    with Objects(git_dir) as objects:
        def links(tree):
            return {(p, oid) for p, (mode, oid) in tree.items() if mode == LINK
                    and bad_link(repository, tree, p, objects.read(oid, "blob").decode("utf-8", "replace"))}
        for c in commits:
            for n, f in enumerate(c.files, 1):
                place = file_place(c, n, f.path)
                if f.path not in owner_files and not allowed_path(repository, f.path):
                    out.append(Finding(place, f"path: not one a change to {repository} may touch"))
                if f.mode is None:
                    continue
                if f.mode not in (FILE, EXECUTABLE, LINK):
                    out.append(Finding(place, "file: not a plain file (a submodule, an empty folder or an odd mode)"))
                elif decoded(f.new) is None:
                    out.append(Finding(place, "file: binary, not UTF-8 text"))
            # Links the commit adds, and those it breaks by moving what they point to.
            for path, _ in sorted(links(c.tree) - links(c.before)):
                out.append(Finding(f"{file_place(c, 0, path)}", "link: not a plugin's link to something in skills/"))
        tree = commits[-1].tree
        if repository in MANIFESTS:
            manifest = MANIFESTS[repository]
            for path in sorted({manifest, *(p for p in tree if ("/" + p).endswith(PLUGIN_MANIFEST))}):
                mode, oid = tree.get(path, (None, None))
                if mode not in (FILE, EXECUTABLE) or not parses(objects.read(oid, "blob")):
                    out.append(Finding(file_place(commits[-1], 0, path), "manifest: missing, or not a JSON object"))
    return list(dict.fromkeys(out + text_findings([*others, *change_texts(commits)])))


def main():
    ap = argparse.ArgumentParser(description="The fixed checks on a change to a public repository.")
    ap.add_argument("repository", choices=sorted(PATHS))
    ap.add_argument("--base", required=True, help="the tip of main")
    ap.add_argument("--head", required=True, help="the change's last commit")
    ap.add_argument("--git", default=".", help="a repository that holds both")
    args = ap.parse_args()

    def too_slow(*_):
        raise Unreadable(f"the checks did not finish in {SECONDS} seconds")
    signal.signal(signal.SIGALRM, too_slow)
    signal.alarm(SECONDS)
    try:
        commits = read_change(args.git, args.base, args.head)
        findings = fixed_findings(args.repository, args.git, commits)
    except Unreadable as e:
        print(f"checks: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001 - its text could repeat what was being read
        print(f"checks: the change could not be checked (unexpected {type(e).__name__})", file=sys.stderr)
        return 2
    signal.alarm(0)
    for f in findings[:MAX_SHOWN]:
        print(f"{f.place}: {f.rule}")
    print(f"{len(findings)} finding(s) in {len(commits)} commit(s)"
          + (f", the first {MAX_SHOWN} shown" if len(findings) > MAX_SHOWN else ""))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
