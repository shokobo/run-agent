"""The store's script with each real `gcloud` on the PATH, and a server on this machine in the place of Google.
What gcloud prints is its own: a command's own table changes what it prints for a format that the caller gives,
so google_store.py cannot be written from its help. gcloud gets an empty folder for its settings, no login,
and this server's address for every service that the script asks."""
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

STORE = Path(__file__).resolve().parent.parent.parent / "scripts/stores/gcp"
PROJECT, KEY = "example-agents", "agent-helper-github-app"
ANY_BYTES = bytes(range(256)) + b"\xfb\xff\xfe"


def gclouds():
    found = (shutil.which("gcloud", path=folder) for folder in os.environ["PATH"].split(os.pathsep))
    return list(dict.fromkeys(os.path.realpath(file) for file in found if file))


class Api(BaseHTTPRequestHandler):
    """Secret Manager and IAM, as their pages say. `server.rows` are [state, value, when it was made], the oldest first."""

    def log_message(self, *_):
        pass

    def answer(self, body, code=200):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=UTF-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def no(self, code, status, text="no"):
        self.answer({"error": {"code": code, "message": text, "status": status}}, code)

    def version(self, n):
        state, _, made = self.server.rows[n - 1]
        return {"name": f"projects/123/secrets/{KEY}/versions/{n}", "createTime": made, "state": state, "etag": '"x"', "replicationStatus": {"automatic": {}}}

    def do_GET(self):
        path, rows = self.path.partition("?")[0], self.server.rows
        self.server.asked.append(f"{self.command} {path}")
        last = path.rsplit("/", 1)[1]
        if "/serviceAccounts/" in path:
            if last.startswith("agent-gone"):
                return self.no(404, "NOT_FOUND", "Unknown service account")
            if last.startswith("agent-denied"):
                return self.no(403, "PERMISSION_DENIED", "Permission 'iam.serviceAccounts.get' denied on resource (or it may not exist).")
            return self.answer({"name": f"projects/{PROJECT}/serviceAccounts/{last}", "email": last, "displayName": "An agent", "etag": "MDEwMjE5MjA=",
                                **({"disabled": True} if last.startswith("agent-off") else {})})
        if f"/projects/{PROJECT}/secrets/{KEY}/" not in path:
            return self.no(404, "NOT_FOUND", "Secret [x] not found.")
        if last == "versions":
            return self.answer({"versions": [self.version(n) for n in range(len(rows), 0, -1)], "totalSize": len(rows)} if rows else {})
        n = int(last.removesuffix(":access"))
        if rows[n - 1][0] != "ENABLED":
            return self.no(400, "FAILED_PRECONDITION", "Secret Version [x] is in another state.")
        self.answer({"name": f"projects/123/secrets/{KEY}/versions/{n}", "payload": {"data": base64.b64encode(rows[n - 1][1]).decode()}})

    def do_POST(self):
        path, rows = self.path.partition("?")[0], self.server.rows
        self.server.asked.append(f"{self.command} {path}")
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if path.endswith(":addVersion"):
            rows.append(["ENABLED", base64.b64decode(body["payload"]["data"].translate(str.maketrans("-_", "+/"))), "2026-12-30T05:12:33.5Z"])
            return self.answer(self.version(len(rows)) | {"clientSpecifiedPayloadChecksum": "dataCrc32c" in body["payload"]})
        n = int(path.rsplit("/", 1)[1].removesuffix(":destroy"))
        rows[n - 1][:2] = "DESTROYED", b""
        self.answer(self.version(n))


@unittest.skipUnless(gclouds(), "gcloud is not installed here")
class TheStoresScriptWithARealGcloud(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Api)
        self.server.rows, self.server.asked = [], []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        address = f"http://127.0.0.1:{self.server.server_port}/"
        self.env = {"HOME": folder.name, "CLOUDSDK_CONFIG": f"{folder.name}/gcloud", "CLOUDSDK_CORE_ACCOUNT": "person@example.com",
                    "CLOUDSDK_AUTH_DISABLE_CREDENTIALS": "true", "CLOUDSDK_API_ENDPOINT_OVERRIDES_SECRETMANAGER": address, "CLOUDSDK_API_ENDPOINT_OVERRIDES_IAM": address,
                    "STORE_SETTINGS": json.dumps({"project": PROJECT, "provider": "projects/1/locations/global/workloadIdentityPools/a/providers/b"})}

    def each(self, test):
        for gcloud in gclouds():
            with self.subTest(gcloud=gcloud):
                self.env["PATH"] = f"{os.path.dirname(gcloud)}:{os.path.dirname(sys.executable)}:/usr/bin:/bin"
                test()

    def call(self, *args, key=b"", agent="helper", **more):
        env = {name: value for name, value in (self.env | {"STORE_AGENT": agent} | more).items() if value is not None}
        ran = subprocess.run([str(STORE), "person", *args], env=env, input=key, capture_output=True, timeout=300)
        return ran.returncode, ran.stdout, ran.stderr.decode()

    def test_versions_read_add_and_destroy(self):
        def test():
            self.server.rows = []
            self.assertEqual(self.call("versions", KEY), (0, b"", ""))
            self.assertEqual(self.call("read", KEY), (5, b"", f"nothing is stored yet as {KEY}\n"))
            self.server.rows = [["ENABLED", ANY_BYTES, "2026-12-28T05:12:33.123456Z"], ["DISABLED", b"x", "2026-12-28T05:12:35Z"], ["ENABLED", b"abcd", "2026-12-29T05:12:33.120Z"]]
            self.assertEqual(self.call("read", KEY), (0, b"abcd", ""))  # which is base64 itself
            self.assertEqual(self.call("read", KEY, "1"), (0, ANY_BYTES, ""))
            self.assertEqual(self.call("add", KEY, key=ANY_BYTES + b"\n"), (0, b"", ""))
            self.assertEqual(self.call("read", KEY), (0, ANY_BYTES + b"\n", ""))
            self.assertEqual(self.call("destroy", KEY, "4")[0], 1)
            self.assertEqual(self.call("destroy", KEY, "1"), (0, b"", ""))
            self.assertEqual(self.call("versions", KEY), (0, b"4 enabled 2026-12-30T05:12:33.5Z\n3 enabled 2026-12-29T05:12:33.120Z\n"
                                                             b"2 disabled 2026-12-28T05:12:35Z\n1 destroyed 2026-12-28T05:12:33.123456Z\n", ""))
            self.assertEqual(self.call("versions", "agent-helper-other")[0], 4)
        self.each(test)

    def test_the_accounts(self):
        def test():
            self.assertEqual(self.call("place", "gcp_service_account"), (0, b"", ""))
            self.assertEqual([self.call("place", agent=agent)[0] for agent in ("gone", "off", "denied")], [4, 5, 6])
        self.each(test)

    def test_whom_it_is_signed_in_as(self):
        def test():
            self.server.asked.clear()
            self.assertEqual(self.call("place", CLOUDSDK_CORE_ACCOUNT=None)[0], 3)
            self.assertEqual(self.call("place", CLOUDSDK_CORE_ACCOUNT=None, CLOUDSDK_AUTH_DISABLE_CREDENTIALS=None)[0], 3)
            code, _, says = self.call("place", CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT="a@example.iam.gserviceaccount.com")
            self.assertEqual((code, says.splitlines()[0]), (1, "gcloud is set to work as somebody else than you"))
            self.assertEqual(self.server.asked, [])
            self.assertEqual(self.call("read", KEY, CLOUDSDK_AUTH_DISABLE_CREDENTIALS=None)[0], 3)  # an account, and no login of it
        self.each(test)


if __name__ == "__main__":
    unittest.main()
