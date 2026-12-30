"""A stand-in for Zulip's API, over https, and for the person who corrects the bot on its pages.

The answers have the form that Zulip's API pages give for them (https://zulip.com/api/get-own-user,
/get-subscriptions, /rest-error-handling), and what Zulip's published code adds for a bot: `bot_type` and
`bot_owner_id`. They were not recorded from a real bot."""
import base64
import http.server
import json
import ssl
import subprocess
import threading
import urllib.parse

ROLES = {"owner": 100, "administrator": 200, "moderator": 300, "member": 400, "guest": 600}
NO_KEY = {"result": "error", "msg": "Invalid API key", "code": "INVALID_API_KEY"}


class Zulip:
    def __init__(self, folder, key):
        self.key, self.email, self.name = key, "helper-bot@chat.example.com", "Helper Bot"
        self.me = {
            "result": "success", "msg": "", "avatar_url": "x", "avatar_version": 1, "email": self.email, "delivery_email": self.email, "full_name": self.name,
            "is_admin": False, "is_owner": False, "is_guest": False, "is_bot": True, "is_active": True, "role": 400, "timezone": "", "user_id": 5,
            "date_joined": "2019-10-20T07:50+00:00", "max_message_id": 30, "is_imported_stub": False, "bot_type": 1, "bot_owner_id": 4}
        self.channels = ["team updates", "helpers"]
        self.answers = {}  # path -> (status, what it says instead or a function that does, headers)
        self.requests, self.elsewhere = [], []
        self.certificate = folder / "zulip.crt"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-keyout", str(folder / "zulip.key"), "-out", str(self.certificate)], check=True, capture_output=True)
        zulip = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do(self):
                url = urllib.parse.urlsplit(self.path)
                zulip.requests.append((self.command, url.path))
                status, said, headers = zulip.answer(self.command, url.path, self.headers.get("Authorization"))
                if callable(said):  # it answers in a way of its own
                    return said(self)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(said if isinstance(said, bytes) else json.dumps(said).encode())
            do_GET = do_POST = do_PATCH = do_DELETE = do

        class Server(http.server.ThreadingHTTPServer):
            def handle_error(self, *_):
                pass
        self.server = Server(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.certificate, folder / "zulip.key")
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True, do_handshake_on_connect=False)
        self.site = f"https://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def zuliprc(self, **values):
        fields = {"email": self.email, "key": self.key, "site": self.site} | values
        return ("[api]\n" + "".join(f"{k}={v}\n" for k, v in fields.items() if v is not None)).encode()

    def login(self):
        return base64.b64encode(f"{self.email}:{self.key}".encode()).decode()

    def answer(self, method, path, login):
        if path in self.answers:
            return self.answers[path]
        if login != "Basic " + self.login():
            return 401, NO_KEY, {}
        if (method, path) == ("GET", "/api/v1/users/me"):
            return 200, self.me, {}
        if (method, path) == ("GET", "/api/v1/users/me/subscriptions"):
            return 200, {"result": "success", "msg": "", "subscriptions": [self.channel(n, name) for n, name in enumerate(self.channels, 1)]}, {}
        return 404, {"result": "error", "msg": "not found", "code": "BAD_REQUEST"}, {}

    @staticmethod
    def channel(number, name):
        return {"name": name, "stream_id": number, "creator_id": None, "description": "", "invite_only": True, "is_archived": False, "is_muted": False,
                "color": "#e79ab5", "pin_to_top": False, "desktop_notifications": True, "audible_notifications": True, "push_notifications": False}

    def has_role(self, role):
        self.me |= {"role": ROLES[role], "is_admin": role in ("owner", "administrator"), "is_owner": role == "owner"}

    def click(self, address):
        """What the terminal asks for on that page."""
        if address == f"{self.site}/#organization/bot-list-admin":
            self.has_role("member")
        elif address == f"{self.site}/#channels/all":
            self.channels = ["team updates", "helpers"]
        else:
            raise AssertionError(address)
