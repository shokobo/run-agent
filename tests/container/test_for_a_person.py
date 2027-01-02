"""`prepare --person`, `run-container` and `renew` together, as they are, against stand-ins for Google and GitHub."""
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "person")]
import test_run_container as base  # noqa: E402
from at_home import Home  # noqa: E402
from test_run_container import docker, until  # noqa: E402


def setUpModule():
    base.setUpModule()


def tearDownModule():
    base.tearDownModule()


class AtHome(base.Case):
    def test_the_agent_gets_new_logins_and_sees_nothing_of_the_persons(self):
        w = Home()
        self.addCleanup(w.close)
        shutil.copytree(base.ROOT / "images", w.folder / "images")
        ran = w.start()
        self.assertEqual(ran.returncode, 0, ran.stderr)
        w.hosts.unlink()  # from here on the person's login at GitHub is not needed
        plan = json.loads((w.out / "renew").read_text())
        (w.out / "renew").write_text(json.dumps(plan | {"ends": time.time() + 1810}))  # renewed when 1800 are left
        first = [hashlib.sha256((w.inside / "keys" / name).read_bytes()).hexdigest() for name in ("github_app", "gcp_service_account")]
        run = base.Started(self, f"""
            until ! sha256sum /run/logins/* | grep -q -e {first[0]} -e {first[1]}; do sleep 0.1; done
            sha256sum /run/logins/* | cut -d' ' -f1
            {{ env; cat /proc/[0-9]*/environ /proc/[0-9]*/cmdline; find /run /tmp /home /checkout -type f -not -path /tmp/all -print0 | xargs -0 cat; }} 2>/dev/null >/tmp/all
            touch /tmp/look; until [ -e /tmp/go ]; do sleep 0.1; done""",
                           f"--renew={w.out}", f"--keys={w.inside}/keys", script=(str(w.scripts / "run-container"),),
                           env=w.environment(HOME=os.environ["HOME"]), limit=90)
        name = run.agent()
        until(lambda: docker("exec", name, "ls", "/tmp/look"))
        seen = subprocess.run(["docker", "exec", name, "cat", "/tmp/all"], capture_output=True, check=True).stdout
        docker("exec", name, "touch", "/tmp/go")
        said = self.answered(run.end()).split()
        made = [list(w.google.state()["logins"])[-1], list(w.github_logins)[-1]]
        self.assertEqual((len(w.google.state()["logins"]), len(w.github_logins)), (2, 2))
        self.assertEqual(said, [*(hashlib.sha256(login.encode()).hexdigest() for login in made)])
        for login in made:
            self.assertIn(login.encode(), seen, "the look finds what is there")
        for secret in (w.person, w.google_login, "PRIVATE KEY"):
            self.assertNotIn(secret.encode(), seen)


if __name__ == "__main__":
    unittest.main()
