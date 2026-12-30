"""Pages for the person at the terminal, and the one page of our own, by which GitHub makes an app.

GitHub sends the one-time code for the new app's key to an address on this machine, and whoever has
the code gets the key. So nobody else may learn what the answer must hold, or listen at that address:
not while the command waits, and not after it."""
import contextlib
import hmac
import html
import json
import os
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path

import too_late
from programs import SIGNALS


def show(address):
    """Asks the browser to open it. Some browsers return only when they are closed, so nobody waits."""
    def ask():
        with contextlib.suppress(Exception):  # the terminal has the address too
            webbrowser.open(address)
    threading.Thread(target=ask, daemon=True).start()


def same(a, b):
    return hmac.compare_digest(a.encode(), b.encode())


class Manifest:
    """Serves the form that takes an app's description to GitHub, and takes GitHub's one-time codes."""

    def __init__(self, organization, app):
        self.state, self.path = secrets.token_urlsafe(24), "/" + secrets.token_urlsafe(24)
        self.codes, self.seen, self.lock = [], set(), threading.Condition()
        self.over = False  # from then on no code is taken, and the browser is told so
        self.stopped = False  # the person, or a signal, wants the command to end
        page = self

        class Handler(too_late.Handler):
            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                if self.headers.get("Host") != f"127.0.0.1:{page.port}":  # another site's name for this machine
                    self.answer(404, "Not found", "")
                elif url.path == "/created":
                    self.receive(urllib.parse.parse_qs(url.query))
                elif page.over:
                    self.too_late()
                elif same(url.path, page.path):
                    self.answer(200, f"Create the GitHub app {app['name']}", page.form(organization, app))
                else:
                    self.answer(404, "Not found", "<p>Open the address that the terminal shows.</p>")

            def receive(self, given):
                state, code = given.get("state", [""])[0], given.get("code", [""])[0]
                if not same(state, page.state) or not code:
                    self.answer(400, "Not accepted", "<p>This is not the answer to the page that the terminal opened. "
                                "Start from that page.</p>")
                elif page.take(code):  # kept before anything is said, since the browser may be gone
                    self.answer(200, "Received", "<p>Return to the terminal.</p>")
                else:
                    self.too_late()

        self.server = too_late.Server(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.address = f"http://127.0.0.1:{self.port}{self.path}"

    def form(self, organization, app):
        manifest = json.dumps({**app, "redirect_url": f"http://127.0.0.1:{self.port}/created"})
        target = f"https://github.com/organizations/{organization}/settings/apps/new?state={self.state}"
        rights = "".join(f"<li>{html.escape(k)}: {html.escape(v)}</li>" for k, v in app["default_permissions"].items())
        return (f"<p>Owner: {html.escape(organization)}. Anyone can see it. It gets no events from GitHub.</p><p>Its rights:</p><ul>{rights}</ul>"
                f"<p>GitHub may first ask for your passkey or password (\"Confirm access\"). Its next page shows only the name. Leave it as it is "
                f"and click \"Create GitHub App for {html.escape(organization)}\".</p>"
                f"<form method=\"post\" action=\"{html.escape(target)}\"><input type=\"hidden\" name=\"manifest\" value=\"{html.escape(manifest)}\">"
                "<button type=\"submit\">Continue to GitHub</button></form>")

    # --- Its life

    def __enter__(self):
        try:
            self.guard()
            self.open()
        except BaseException:
            self.done()  # no page was opened
            raise
        return self

    def open(self):
        # What a browser is told to open stands in the list of processes, which every user of this
        # machine can read. So it is told a file that only this user can read, and that leads on.
        self.folder = tempfile.TemporaryDirectory(prefix="agent-", ignore_cleanup_errors=True)
        start = Path(self.folder.name) / "start.html"
        with open(os.open(start, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as file:
            file.write(too_late.PAGE.format(title="Create a GitHub app", body=f"<p><a href=\"{self.address}\">Continue</a></p>",
                                            head=f"<meta http-equiv=\"refresh\" content=\"0;url={self.address}\">"))
        self.start = start.as_uri()
        threading.Thread(target=self.server.serve_forever, args=(0.1,), daemon=True).start()

    def __exit__(self, *_):
        with self.lock:
            self.over = True
        self.server.shutdown()
        self.server.server_close()
        self.folder.cleanup()
        os.close(self.alive)

    def guard(self):
        """Starts a program that has the address too. However this command ends, without `done`, a click on
        GitHub's page can still send a code. As far as seen, GitHub makes the app only for whoever exchanges
        that code, and gives them the key: so it must not reach another program at the same address."""
        ended, self.alive = os.pipe()
        self.guards = None
        held = signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)  # a stop must not leave it unknown
        try:
            listening = self.server.fileno()
            self.guards = subprocess.Popen([sys.executable, "-I", too_late.__file__, str(listening), str(ended)], pass_fds=(listening, ended), env={}, cwd="/",
                                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            self.keeper = self.guards.pid
        finally:
            os.close(ended)
            signal.pthread_sigmask(signal.SIG_SETMASK, held)

    def done(self):
        """The key is here, so the address has served its purpose."""
        with contextlib.suppress(OSError):  # it may have been ended from outside
            os.write(self.alive, b"x")
            if self.guards:
                self.guards.wait()

    # --- The codes

    def take(self, code):
        with self.lock:
            if self.over:
                return False
            if code not in self.seen:
                self.seen.add(code)
                self.codes.append(code)
                self.lock.notify()
            return True

    def next_code(self, end):
        """A code from GitHub, or None if none came by then or the command must stop. After None, none
        is taken any more, so a code is never taken and then forgotten."""
        with self.lock:
            while not self.codes:
                if self.stopped or time.monotonic() > end:
                    self.over = True
                    return None
                self.lock.wait(0.2)
            return self.codes.pop(0)
