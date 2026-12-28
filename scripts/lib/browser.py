"""Pages for the person at the terminal, and the one page of our own, by which GitHub makes an app."""
import contextlib
import hmac
import html
import http.server
import json
import secrets
import threading
import urllib.parse
import webbrowser

PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><title>{title}</title>
<body style="font-family:sans-serif;max-width:40em;margin:3em auto;line-height:1.5"><h1>{title}</h1>{body}</body></html>"""


def show(address):
    """Asks the browser to open it. Some browsers return only when they are closed, so nobody waits."""
    def ask():
        with contextlib.suppress(Exception):  # the terminal has the address too
            webbrowser.open(address)
    threading.Thread(target=ask, daemon=True).start()


class Manifest:
    """Serves the form that takes an app's description to GitHub, and waits for GitHub's one-time code."""

    def __init__(self, organization, app):
        self.state, self.code, self.came = secrets.token_urlsafe(24), None, threading.Event()
        page = self

        class Handler(http.server.BaseHTTPRequestHandler):
            timeout = 30  # a browser may open a connection and send nothing

            def log_message(self, *_):  # it would print the code
                pass

            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                if self.headers.get("Host") != f"127.0.0.1:{page.port}":  # another site's name for this machine
                    self.answer(404, "Not found", "")
                elif url.path == "/":
                    self.answer(200, f"Create the GitHub app {app['name']}", page.form(organization, app))
                elif url.path == "/created":
                    self.receive(urllib.parse.parse_qs(url.query))
                else:
                    self.answer(404, "Not found", "")

            def receive(self, given):
                state, code = given.get("state", [""])[0], given.get("code", [""])[0]
                if not hmac.compare_digest(state.encode(), page.state.encode()) or not code:
                    self.answer(400, "Not accepted", "<p>This is not the answer to the page that the terminal opened. "
                                "Start from that page.</p>")
                    return
                self.answer(200, "Received", "<p>Return to the terminal.</p>")
                if page.code is None:
                    page.code = code
                    page.came.set()

            def answer(self, status, title, body):
                data = PAGE.format(title=html.escape(title), body=body).encode()
                self.send_response(status)
                for name, value in (("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(data))),
                                    ("Cache-Control", "no-store")):
                    self.send_header(name, value)
                self.end_headers()
                with contextlib.suppress(OSError):  # the page may be closed already
                    self.wfile.write(data)

        class Server(http.server.ThreadingHTTPServer):
            def handle_error(self, *_):  # it would print to the terminal
                pass
        self.server = Server(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.address = f"http://127.0.0.1:{self.port}/"

    def form(self, organization, app):
        manifest = json.dumps({**app, "redirect_url": self.address + "created"})
        target = f"https://github.com/organizations/{organization}/settings/apps/new?state={self.state}"
        rights = "".join(f"<li>{html.escape(k)}: {html.escape(v)}</li>" for k, v in app["default_permissions"].items())
        return (f"<p>Owner: {html.escape(organization)}. Anyone can see it. It gets no events from GitHub.</p><p>Its rights:</p><ul>{rights}</ul>"
                f"<p>On GitHub's page, leave the name as it is and click \"Create GitHub App\".</p>"
                f"<form method=\"post\" action=\"{html.escape(target)}\"><input type=\"hidden\" name=\"manifest\" value=\"{html.escape(manifest)}\">"
                "<button type=\"submit\">Continue to GitHub</button></form>")

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, args=(0.1,), daemon=True).start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()

    def wait(self, seconds):
        """GitHub's code, or None if it did not come in time."""
        self.came.wait(seconds)
        return self.code
