"""A stand-in for `gcloud` and Google's store of keys. It knows exactly the commands that the store's script
may use, and refuses any other. What it prints is what gcloud 575 prints, as far as that can be seen without
a login: the words for no login are gcloud's own, the rest is from its help and Google's pages."""
import base64
import json
import sys
import time

DAY = 24 * 60 * 60
GCLOUD = r'''#!%(python)s
import base64, json, os, resource, signal, subprocess, sys, time
from pathlib import Path
at, args = Path(%(at)r), sys.argv[1:]
g = json.loads(at.read_text())
with open(at.with_name("gcloud.limits"), "a") as limits:
    print(*resource.getrlimit(resource.RLIMIT_CORE), file=limits)
with open(str(at) + ".calls", "a") as calls:
    calls.write(json.dumps(args) + "\n")
with open(str(at) + ".seen", "ab") as seen:
    seen.write(Path("/proc/self/cmdline").read_bytes() + b"\0" + Path("/proc/self/environ").read_bytes() + b"\0")

def log(text):
    """As gcloud does, unless it is told not to."""
    if os.environ.get("CLOUDSDK_CORE_DISABLE_FILE_LOGGING") != "true":
        logs = Path(os.environ["HOME"], ".config/gcloud/logs")
        logs.mkdir(parents=True, exist_ok=True)
        with open(logs / "log", "a") as file:
            file.write(text)
    if os.environ.get("CLOUDSDK_CORE_LOG_HTTP") != "false":
        print(text, file=sys.stderr)

def end(words):
    # A refusal repeats what was sent, as a real one may.
    print("ERROR: (gcloud) " + words, " ".join(args), sent, g.get("login", ""), file=sys.stderr)
    sys.exit(1)

sent, project = "", %(project)r
def tell(text):
    log(text)
    print(text)
    sys.exit(0)

if args == ["auth", "login"]:
    signal.signal(signal.SIGINT, lambda *_: sys.exit("\n\nCommand killed by keyboard interrupt\n"))  # as gcloud does
    if g["hangs"] == "auth login":
        print("hangs", file=open(str(at) + ".hangs", "w"))
        time.sleep(30)
    if not g["sign_in"]:
        end("the sign-in was not finished")
    g.update(g["sign_in"])
    at.write_text(json.dumps(g))
    print("You are now logged in as [" + g["account"] + "].")
    sys.exit(0)
for form, text in g["says"].items():
    if form in " ".join(args):
        tell(text)
if args == ["config", "list", "--format=json(core.account,auth)"]:
    tell(json.dumps({**({"core": {"account": g["account"]}} if g["account"] else {}), **({"auth": g["auth"]} if g["auth"] else {})} or None))
if not g["account"]:
    end("You do not currently have an active account selected.\nPlease run:\n\n  $ gcloud auth login\n\nto obtain new credentials.")
if args[:3] == ["secrets", "versions", "add"]:
    sent = sys.stdin.buffer.read().decode("latin-1")
for form, words in g["fails"].items():
    if form in " ".join(args):
        end(words)
if g["hangs"] and g["hangs"] in " ".join(args):
    sleeps = subprocess.Popen(["sleep", "30"])  # a program of its own, as gcloud may start one
    print("hangs", file=open(str(at) + ".hangs", "w"))
    sleeps.wait()
if g["slow"] and g["slow"] in " ".join(args):
    print("slow", file=open(str(at) + ".slow", "w"))
    time.sleep(1)
if args[:2] == ["auth", "print-access-token"]:
    # Without the account it would print the person's own login. Its words for a refusal are those of gcloud 575.
    assert len(args) == 3 and args[2].startswith("--impersonate-service-account="), args
    account = args[2].partition("=")[2]
    name, _, where = account.partition("@")
    failed = "Failed to impersonate [" + account + "]. Make sure the account that's trying to impersonate it has access to the service account itself and the \"roles/iam.serviceAccountTokenCreator\" role. "
    if where != project + ".iam.gserviceaccount.com" or name not in g["accounts"]:
        end("NOT_FOUND: " + failed + "Not found; Gaia id not found for email " + account)
    if name not in g["may_act_as"]:
        end("PERMISSION_DENIED: " + failed + "Permission 'iam.serviceAccounts.getAccessToken' denied on resource (or it may not exist).")
    made = "marked-own-" + os.urandom(8).hex()
    g["logins"][made] = name
    at.write_text(json.dumps(g))
    print(made)
    sys.exit(0)
if len(args) == 7 and args[:3] == ["iam", "service-accounts", "describe"] and args[4:] == ["--project", project, "--format=value(email,disabled)"]:
    name, _, where = args[3].partition("@")
    if where != project + ".iam.gserviceaccount.com" or name not in g["accounts"]:
        end("NOT_FOUND: Unknown service account.")
    tell(args[3] + "\t" + ("True" if g["accounts"][name] else ""))
if args[:4] == ["secrets", "versions", "access", "latest"]:  # as the line has it that the person runs
    name, file = args[4].removeprefix("--secret="), args[7].removeprefix("--out-file=")
    assert args[4:] == ["--secret=" + name, "--project", project, "--out-file=" + file], args
    Path(file).write_bytes(base64.urlsafe_b64decode(g["secrets"][name][-1][1]))
    sys.exit(0)
if args[:3] == ["secrets", "versions", "access"]:
    n, name = args[3], args[5]
    assert args[4:] == ["--secret", name, "--project", project, "--format=get(payload.data)"], args
elif args[:3] == ["secrets", "versions", "list"]:
    name = args[3]
    assert [a for a in args[4:] if a != "--limit=1"] == ["--project", project, "--sort-by=~createTime", "--format=value(name.basename(),state,createTime)"], args
elif args[:3] == ["secrets", "versions", "destroy"]:
    name = args[4].removeprefix("--secret=")
    assert args[4:] == ["--secret=" + name, "--project", project, "--quiet"] or args[4:] == ["--secret=" + name, "--project", project], args
elif args[:3] == ["secrets", "versions", "add"]:
    name = args[3]
    assert args[4:] == ["--project", project, "--data-file=-", "--quiet"], args
else:
    sys.exit("the stand-in does not know this command: " + " ".join(args))
if name not in g["secrets"]:
    end("NOT_FOUND: Secret [projects/123/secrets/" + name + "] not found.")
versions = g["secrets"][name]
if args[2] == "list":
    shown = len(versions) - (1 if g["late"] and len(versions) > 1 else 0)
    if g["late"]:
        g["late"] -= 1
        at.write_text(json.dumps(g))
    def made(n):
        at = versions[n - 1][2] if len(versions[n - 1]) > 2 else 1_700_000_000 + n
        return time.strftime("%%Y-%%m-%%dT%%H:%%M:%%S", time.gmtime(at)) + ".%%06dZ" %% (at %% 1 * 1e6)
    tell("\n".join("\t".join((str(n), versions[n - 1][0].upper(), made(n))) for n in range(shown, 0, -1)[:1 if "--limit=1" in args else None]))
if args[2] == "destroy":
    if versions[int(args[3]) - 1][0] == "destroyed":
        end("FAILED_PRECONDITION: the version is destroyed")
    versions[int(args[3]) - 1][:2] = "destroyed", ""
    at.write_text(json.dumps(g))
    print("Destroyed version [" + args[3] + "] of the secret [" + name + "].", file=sys.stderr)
    sys.exit(0)
if args[2] == "access":
    state, data = versions[int(n) - 1][:2]
    if state != "enabled":
        end("FAILED_PRECONDITION: the version is " + state)
    tell(data)
g["late"] = g["late_after_add"]
versions.append(["enabled", base64.urlsafe_b64encode(sent.encode("latin-1")).decode(), time.time()])
at.write_text(json.dumps(g))
print("Created version [" + str(len(versions)) + "] of the secret [" + name + "].", file=sys.stderr)
'''


class Google:
    """`account` is whom gcloud is signed in as, `sign_in` what changes when the person signs in. `fails` and
    `says` answer any command that holds their text. After an adding, `late_after_add` lists show the version
    before it. `may_act_as` are the accounts that the person can get a login of, and `logins` those that they got.
    A command with the text `slow` takes a second, one with `hangs` half a minute."""

    def __init__(self, at, shims, project):
        self.at, self.marked = at, []
        self.write({"account": "person@example.com", "auth": {}, "sign_in": None, "accounts": {"agent-helper": False},
                    "secrets": {"agent-helper-github-app": []}, "fails": {}, "says": {}, "late": 0, "late_after_add": 0, "slow": "", "hangs": "",
                    "may_act_as": [], "logins": {}})
        shim = shims / "gcloud"
        shim.write_text(GCLOUD % {"python": sys.executable, "at": str(at), "project": project})
        shim.chmod(0o755)

    def write(self, state):
        self.at.write_text(json.dumps(state))

    def state(self):
        return json.loads(self.at.read_text())

    def set(self, **values):
        self.write(self.state() | values)

    def put(self, name, value, state="enabled", ago=0):
        """One more version, made so many seconds `ago`. `value` None makes the place only."""
        g = self.state()
        versions = g["secrets"].setdefault(name, [])
        if value is not None:
            versions.append([state, base64.urlsafe_b64encode(value).decode(), time.time() - ago])
        self.write(g)

    def empty(self, name):
        """Its place stays."""
        self.set(secrets=self.state()["secrets"] | {name: []})

    def versions(self, name):
        return [(state, base64.urlsafe_b64decode(data)) for state, data, *_ in self.state()["secrets"][name]]

    def calls(self):
        """The commands so far, and none of them after this."""
        file = self.at.with_name(self.at.name + ".calls")
        rows = [json.loads(row) for row in file.read_text().splitlines()] if file.exists() else []
        file.unlink(missing_ok=True)
        return rows

    def seen(self):
        """Every argument and environment that gcloud was given."""
        file = self.at.with_name(self.at.name + ".seen")
        return file.read_bytes() if file.exists() else b""
