"""What the scripts share: how a run stops, names, and calls to an API."""
import json
import re
import urllib.error
import urllib.request

NO_KEY, NO_PLUGIN = "no key", "no plugin"
# An agent's or a key's name. It becomes part of paths, accounts and addresses, so nothing else passes.
NAME = re.compile(r"(?=.{1,64}$)[a-z][a-z0-9]*(-[a-z0-9]+)*")
REPOSITORY = re.compile(r"[A-Za-z0-9_-]+/(?!\.{1,2}$)[A-Za-z0-9._-]+")


class Stop(Exception):
    """Ends the run with one reason. Its text is printed, so it never holds a key, a login or an
    answer from outside."""

    def __init__(self, reason, text):
        super().__init__(text)
        self.reason = reason


class Refused(Exception):
    """An API said no. Its text is safe to print. `status` is None when there was no usable answer."""

    def __init__(self, text, status=None):
        super().__init__(text)
        self.status = status


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):  # a redirect would carry the login to another address
        return None


def call(what, method, url, login=None, body=None, headers=None, form=dict):
    """The JSON answer, which must be a `form`. `what` names the call in a message; the address could hold more than it should."""
    try:
        request = urllib.request.Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                                         headers={"Accept": "application/json", "Content-Type": "application/json",
                                                  "User-Agent": "run-agent", **(headers or {})})
        if login:
            request.add_unredirected_header("Authorization", "Bearer " + login)
        with urllib.request.build_opener(NoRedirect).open(request, timeout=30) as answer:
            data = answer.read()
        answered = json.loads(data) if data else form()
    except urllib.error.HTTPError as e:
        # The status only: an answer's text can repeat what was sent.
        raise Refused(f"{what}: refused with status {e.code}", e.code) from None
    except Exception:  # noqa: BLE001 - Python's own message can repeat a header, and so a login
        raise Refused(f"{what}: no usable answer") from None
    if not isinstance(answered, form):
        raise Refused(f"{what}: no usable answer")
    return answered


def text_of(answer, field, what):
    """A field that must be there and hold text."""
    value = answer.get(field)
    if not isinstance(value, str) or not value:
        raise Refused(f"{what}: no usable answer")
    return value
