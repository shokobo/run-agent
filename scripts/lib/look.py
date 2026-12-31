"""What a look at a service gives: a line for each thing that must hold."""
import os
import re
from typing import NamedTuple

MARK, ROW = "  | ", 40  # columns, with the mark


class Page(NamedTuple):
    address: str
    menu: str  # the way there by hand
    do: str
    head: str = ""  # set where the page is a step like any other, and nothing is wrong
    refused: str = ""  # what to do if the page does not take the click


class Check(NamedTuple):
    says: str  # what holds when it is ok
    differs: tuple = ()
    page: Page | None = None  # where a person corrects it
    then: str = ""  # what to do when no page corrects it
    asked: bool = True  # whether the service answered
    until: float | None = None  # when the limit ends because of which it did not
    missing: bool = False  # it is not there yet
    ours: bool = False  # this command corrects it
    does: str = "it stores the app's key"  # how, if so
    sign_in: bool = False  # not asked, because the person has to sign in first
    refused: bool = False  # not asked, because the account they signed in with may not
    theirs: bool = False  # it belongs to another product, so nothing may be done with it
    unset: bool = False  # the store was never set up for this

    @property
    def ok(self):
        return self.asked and not self.differs


def plain(value):
    """A name from outside, such as a login, safe in a sentence of ours: one word, of letters, digits and few
    signs, so that no part of it can be read as a sentence or a command. Any other text: `quoted`."""
    return re.sub(r"[^A-Za-z0-9._/@()\[\]-]", "_", str(value))[:100]


def under(lines, by):
    """The lines set in by some spaces, but for quoted rows: with those they would be too long."""
    return [line if line.startswith(MARK.rstrip()) else " " * by + line for line in lines]


def columns():
    try:
        return os.get_terminal_size(1).columns or ROW
    except OSError:
        return ROW


def quoted(text):
    """The rows in which text from outside is printed: an answer, or what a service says. Each begins with a
    mark, and is so short that no terminal of 40 columns or more breaks it, also when the window is made
    narrower later: what is broken goes on at the left edge, where only this command writes. A narrower
    terminal gets shorter rows."""
    room, rows = max(min(columns(), ROW) - len(MARK), 2), []
    for line in text.replace("\r\n", "\n").replace("\t", "    ").split("\n"):
        used, row = 0, ""
        line = "".join(c if c.isprintable() else " " if c.isspace() else "" for c in line).rstrip()
        for part in re.findall(r"\s+|\S+", line):
            wide = sum(map(width, part))
            if used + wide > room and used and not part.isspace():
                rows.append(row)
                row, used = "", 0
            for c in part:
                if used + width(c) > room:
                    rows.append(row)
                    row, used = "", 0
                row, used = row + c, used + width(c)
        rows.append(row)
    return [(MARK + row).rstrip() for row in rows]


def width(c):
    """How many columns it takes, at most: outside the letters of Europe many take two."""
    return 1 if ord(c) < 0x300 else 2
