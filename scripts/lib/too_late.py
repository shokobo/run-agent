"""Answers a click on GitHub's page that comes when the command has ended: that it is too late.

browser.py starts it before the page is opened, as a program of its own. So it has none of the command's
memory, which holds keys. It is given two things: the socket at which that page's answer arrives, and the
end of a pipe that says whether the command still lives."""
import contextlib
import html
import http.server
import os
import signal
import socket
import sys

GUARD = 24 * 60 * 60  # seconds for which nobody else can listen at the address after the command
PAGE = """<!doctype html><html lang="en"><meta charset="utf-8">{head}<title>{title}</title>
<body style="font-family:sans-serif;max-width:40em;margin:3em auto;line-height:1.5"><h1>{title}</h1>{body}</body></html>"""


class Handler(http.server.BaseHTTPRequestHandler):
    timeout = 30  # a browser may open a connection and send nothing

    def log_message(self, *_):  # it would print the code
        pass

    def too_late(self):
        self.answer(410, "Too late", "<p>The command has ended, so this page did nothing. Close it. The terminal says how to go on.</p>")
    do_GET = too_late

    def answer(self, status, title, body):
        data = PAGE.format(title=html.escape(title), body=body, head="").encode()
        with contextlib.suppress(OSError):  # the browser may be gone
            self.send_response(status)
            for name, value in (("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(data))), ("Cache-Control", "no-store")):
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)


class Server(http.server.ThreadingHTTPServer):
    def handle_error(self, *_):  # it would print to the terminal
        pass


def main(listening, alive):
    for number in (signal.SIGINT, signal.SIGHUP, signal.SIGQUIT):
        signal.signal(number, signal.SIG_IGN)
    for number in (signal.SIGTERM, signal.SIGALRM):
        signal.signal(number, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_SETMASK, ())
    if os.read(alive, 1):  # the key is there, so the address has served its purpose
        return
    signal.alarm(GUARD)
    server = Server(("127.0.0.1", 0), Handler, bind_and_activate=False)
    server.socket.close()
    server.socket = socket.socket(fileno=listening)
    server.serve_forever()


if __name__ == "__main__":
    main(*map(int, sys.argv[1:]))
