"""What a look at a service gives: a line for each thing that must hold."""
from typing import NamedTuple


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
    """Text from outside, safe to print."""
    return "".join(c if c.isprintable() else " " for c in str(value))[:100]
