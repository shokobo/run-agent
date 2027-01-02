"""What the scripts share: how a run stops, names, calls to an API, and how a key is passed on."""
import calendar
import contextlib
import json
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.request

NO_KEY, NO_PLUGIN = "no key", "no plugin"
# How a store's script ends for a person, when it is neither done (0) nor could not say (1): they have to
# sign in; the store was never set up for this; it was, and what is there cannot be used; the account that
# they signed in with lacks a right; or the script does not understand what the store answered.
SIGN_IN, NO_PLACE, UNUSABLE, NO_RIGHT, NOT_UNDERSTOOD = 3, 4, 5, 6, 7
CALL_LIMIT, CALL_MOST = 30, 20_000_000  # seconds and bytes: what one answer of an API may take
LIFETIME = 3600  # seconds: how long GitHub's logins last, and Google's are asked to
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
    """An API said no. Its text is safe to print. `status` is None when there was no usable answer;
    `until` is when a limit of the API's ends, if that is why. `said` is what the service says itself."""

    def __init__(self, text, status=None, until=None):
        super().__init__(text)
        self.status, self.until, self.said = status, until, ""


def limited_until(status, headers):
    """When the limit ends that a refusal is about, or None if it is about something else."""
    # https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api
    if status in (403, 429):
        after, end = headers.get("retry-after") or "", headers.get("x-ratelimit-reset") or ""
        if re.fullmatch("[0-9]{1,6}", after):
            return time.time() + int(after)
        if headers.get("x-ratelimit-remaining") == "0" and re.fullmatch("[0-9]{1,12}", end):
            return int(end)
    return None


def refusal(what, status, until):
    limit = ""
    if until:
        limit = f": too many calls. The limit ends at {time.strftime('%H:%M', time.localtime(until))}, in {max(1, round((until - time.time()) / 60))} min"
    return Refused(f"{what}: refused with status {status}{limit}", status, until)


def moment(text, what):
    """A point in time as GitHub and Google write it, 2026-01-31T12:00:00.5Z, in seconds."""
    m = re.fullmatch(r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(\.[0-9]{1,9})?(?:Z|\+00:00)", text) if isinstance(text, str) else None
    try:
        return calendar.timegm(time.strptime(m[1], "%Y-%m-%dT%H:%M:%S")) + float(m[2] or 0)
    except (TypeError, ValueError):
        raise Refused(f"{what}: no usable answer") from None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):  # a redirect would carry the login to another address
        return None


def in_time(what, ask):
    """What `ask` returns. A server that sends a byte now and then would keep it at work for ever, so it is
    left behind when its time is over: in a thread that ends with the program, if not before."""
    came = queue.SimpleQueue()

    def work():
        try:
            came.put((ask(), None))
        except Exception as e:  # noqa: BLE001 - it is raised again below
            came.put((None, e))
    threading.Thread(target=work, daemon=True).start()
    until = time.monotonic() + CALL_LIMIT
    while True:
        try:
            found, failed = came.get(timeout=0.2)  # a signal that comes just before a wait is heard only after it
            break
        except queue.Empty:
            if time.monotonic() > until:
                raise Refused(f"{what}: no whole answer within {CALL_LIMIT} seconds") from None
    if failed:
        raise failed
    if len(found) > CALL_MOST:
        raise Refused(f"{what}: the answer is too large")
    return found


def call(what, method, url, login=None, body=None, headers=None, form=dict):
    """The JSON answer, which must be a `form`. `what` names the call in a message; the address could hold more than it should."""
    try:
        request = urllib.request.Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                                         headers={"Accept": "application/json", "Content-Type": "application/json",
                                                  "User-Agent": "run-agent", **(headers or {})})
        if login:
            request.add_unredirected_header("Authorization", "Bearer " + login)

        def ask():
            with urllib.request.build_opener(NoRedirect).open(request, timeout=CALL_LIMIT) as answer:
                return answer.read(CALL_MOST + 1)
        data = in_time(what, ask)
        answered = json.loads(data) if data else form()
    except urllib.error.HTTPError as e:
        # The status only: an answer's text can repeat what was sent.
        raise refusal(what, e.code, limited_until(e.code, {k.lower(): v for k, v in e.headers.items()})) from None
    except Refused:
        raise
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


@contextlib.contextmanager
def whole(value):
    """What a program reads `value` from. All of it is there before the program starts, so whatever is
    stopped in the middle, nobody takes half a key for a whole one."""
    reading, writing = os.pipe()
    with open(reading, "rb") as end:
        try:
            os.set_blocking(writing, False)
            passed = os.write(writing, value)
        except OSError:
            passed = -1
        finally:
            os.close(writing)
        if passed != len(value):
            raise Refused("the key is too long to be passed on")
        yield end
