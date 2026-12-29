"""The product's .agents/config.yml. It is data: whatever is not in the form that README.md describes
stops the run."""
import json
import re
from typing import NamedTuple

from common import NAME, NO_PLUGIN, Stop
from identities import KINDS

CONFIG = ".agents/config.yml"
VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
# `<product>-<agent>` is the name of a GitHub app, which has 34 characters at most.
PRODUCT = re.compile(r"(?=.{1,13}$)[a-z0-9]+(-[a-z0-9]+)*")
# With this start a value cannot take the place of a variable that a program in the container obeys,
# such as one that says where to send the key.
VALUE_NAME = re.compile(r"PRODUCT_[A-Z0-9_]{1,80}")


def wrong(where, what):
    return Stop(NO_PLUGIN, f"{where}: {what}")


# --- YAML ----------------------------------------------------------------------------------------
# Python has no YAML of its own. This reads the small part that the file needs: maps, as indented
# lines or in braces, and text on one line. It refuses the rest, and reads what it takes as YAML does.

FIELD = re.compile(r"([A-Za-z_][A-Za-z0-9_-]*):(?= |$)")
DOUBLE = re.compile(r'"(?:[^"\\]|\\["\\/bfnrt]|\\u(?![dD][89a-fA-F])[0-9a-fA-F]{4})*"')
SINGLE = re.compile(r"'((?:[^']|'')*)'")
FIRST = r"(?![-?:,\[\]{}#&*!|>'\"%@` ])"  # a sign that means something in YAML does not start plain text
PLAIN = re.compile(FIRST + r"(?:(?!: |:$| #).)+")
PLAIN_IN_BRACES = re.compile(FIRST + r"(?:(?!:[ ,\[\]{}]|:$| #)[^,\[\]{}])+")
MAX_SIZE, MAX_DEPTH = 100_000, 8


class Malformed(Exception):
    pass


def read_text(line, at, plain):
    if m := DOUBLE.match(line, at):
        return json.loads(m[0]), m.end()
    if m := SINGLE.match(line, at):
        return m[1].replace("''", "'"), m.end()
    if m := plain.match(line, at):
        return m[0].rstrip(" "), m.end()
    raise Malformed("not text on one line, nor a map in braces")


def skip(line, at):
    while line[at:at + 1] == " ":
        at += 1
    return at


def read_braces(line, at, depth):
    """The map that starts at `at`, and where it ends."""
    if depth > MAX_DEPTH:
        raise Malformed("nested too deeply")
    out, at = {}, skip(line, at + 1)
    while line[at:at + 1] != "}":
        m = FIELD.match(line, at)
        if not m or m[1] in out:
            raise Malformed("a field is given twice" if m else "a field and a colon are expected in the braces")
        at = skip(line, m.end())
        read = read_braces(line, at, depth + 1) if line[at:at + 1] == "{" else read_text(line, at, PLAIN_IN_BRACES)
        out[m[1]], at = read[0], skip(line, read[1])
        if line[at:at + 1] == ",":
            at = skip(line, at + 1)
        elif line[at:at + 1] != "}":
            raise Malformed("a comma or a closing brace is expected")
    return out, at + 1


def read_yaml(text):
    """The file's map: every name to text or to another map. A number or `true` stays text."""
    top = {}
    maps = [(0, top)]  # the open maps, each with its indentation; -1: not known before its first line
    for n, line in enumerate(text.removesuffix("\n").split("\n"), 1):
        try:
            if not line.isprintable():
                raise Malformed("a tab, another control character or a Windows line ending")
            at = skip(line, 0)
            if at == len(line) or line[at] == "#":
                continue
            if maps[-1][0] == -1:
                if at <= maps[-2][0]:
                    raise Malformed("the field above it has no value")
                maps[-1] = (at, maps[-1][1])
            while maps[-1][0] > at:
                maps.pop()
            m = FIELD.match(line, at)
            if maps[-1][0] != at or not m:
                raise Malformed("not a field at the place of the ones above it")
            fields = maps[-1][1]
            if m[1] in fields:
                raise Malformed("a field is given twice")
            at = skip(line, m.end())
            if at == len(line) or line[at] == "#":
                if len(maps) > MAX_DEPTH:
                    raise Malformed("nested too deeply")
                fields[m[1]] = {}
                maps.append((-1, fields[m[1]]))
                continue
            fields[m[1]], end = read_braces(line, at, 1) if line[at] == "{" else read_text(line, at, PLAIN)
            if not re.fullmatch(r" *| +#.*", line[end:]):
                raise Malformed("more after the value")
        except Malformed as e:
            raise wrong(f"{CONFIG}, line {n}", e) from None
    if maps[-1][0] == -1:
        raise wrong(CONFIG, "its last field has no value")
    return top


# --- What the fields may be ------------------------------------------------------------------------

def check_fields(where, given, needed, optional=()):
    if not isinstance(given, dict):
        raise wrong(where, "not a map of fields")
    for name in given:
        if name not in (*needed, *optional):
            raise wrong(where, "unknown field " + (name if re.fullmatch(r"\w{1,40}", name, re.A) else "(name not shown)"))
    for name in needed:
        if name not in given:
            raise wrong(where, f"the field {name} is missing")


def check_text(where, value, form, says):
    if not isinstance(value, str) or not form.fullmatch(value):
        raise wrong(where, says)
    return value


class Config(NamedTuple):
    product: str
    version: str  # of the marketplace
    marketplace_key: str | None  # the name of the key that reads it
    store: str
    store_settings: dict
    values: dict


def load_config(path, agent):
    try:
        with open(path, "rb") as file:
            data = file.read(MAX_SIZE + 1)
    except OSError:
        raise wrong(CONFIG, "it cannot be read as text") from None
    return read_config(data, agent)


def read_config(data, agent):
    try:
        text = data.decode("utf-8")
    except ValueError:
        raise wrong(CONFIG, "it cannot be read as text") from None
    if len(data) > MAX_SIZE:
        raise wrong(CONFIG, "it is too large")
    top = read_yaml(text)
    check_fields(CONFIG, top, ("product", "agents", "store"), ("agents_key", "settings"))
    product = check_text(f"{CONFIG}, product", top["product"], PRODUCT,
                         "it must be lower-case words of letters and digits, joined by single hyphens, at most 13 characters")
    version = check_text(f"{CONFIG}, agents", top["agents"], VERSION, "it must be main or a tag")
    key = top.get("agents_key")
    if key is not None:
        check_text(f"{CONFIG}, agents_key", key, NAME, "not the name of a key")
        if key in [kind.secret for kind in KINDS.values()]:
            raise wrong(f"{CONFIG}, agents_key", f"{key} is the key of an identity, so it cannot be this one too")
    store = top["store"]
    if not isinstance(store, dict) or not all(isinstance(v, str) for v in store.values()):
        raise wrong(f"{CONFIG}, store", "not a map of plain values")
    kind = check_text(f"{CONFIG}, store", store.get("kind"), NAME, "kind must name a store")

    all_settings = top.get("settings", {})
    if not isinstance(all_settings, dict):
        raise wrong(f"{CONFIG}, settings", "not a map of agents")
    where, mine = f"{CONFIG}, settings.{agent}", all_settings.get(agent, {})
    check_fields(where, mine, (), ("values",))
    values = mine.get("values", {})
    if not isinstance(values, dict) or not all(
            VALUE_NAME.fullmatch(k) and isinstance(v, str) and "\0" not in v for k, v in values.items()):
        raise wrong(f"{where}.values", "each must be a name such as PRODUCT_CHANNEL, with text")
    return Config(product, version, key, kind, {k: v for k, v in store.items() if k != "kind"}, values)
