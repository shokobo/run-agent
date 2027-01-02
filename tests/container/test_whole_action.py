"""The whole action with the real `prepare`, `renew` and `run-container` on a real Docker. Stand-ins:
GitHub's runner (tests/action/runner.py), Google and GitHub (tests/prepare), and Claude Code, which does
what its task says (run-agent-stand-in/)."""
import os
import pathlib
import shutil
import subprocess
import sys
import textwrap
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "action"), str(HERE.parent / "prepare")]
import test_run_container as base  # noqa: E402
from test_action import Case as ActionCase  # noqa: E402
from test_run_container import docker  # noqa: E402


def setUpModule():
    base.setUpModule()


def tearDownModule():
    base.tearDownModule()


class Whole(ActionCase):
    def setUp(self):
        super().setUp()
        w = self.world
        # The action knows one image. In this copy that one is the stand-in, built on the real one.
        real = base.rc.Run(None).build(base.rc.BASE)[1]
        image = w.folder / "images/shokobo-agent"
        shutil.copytree(HERE / "run-agent-stand-in", image)
        text = (image / "Dockerfile").read_text()
        self.assertEqual(text.count("ARG BASE\n"), 1)
        (image / "Dockerfile").write_text(text.replace("ARG BASE\n", f"ARG BASE={real}\n"))
        self.environment |= {"PATH": os.environ["PATH"], **{k: v for k, v in os.environ.items() if k.startswith(("DOCKER_", "XDG_"))}}

    def go(self, task, **more):
        return self.job(task=textwrap.dedent(task), **more)

    def holds_always(self, job):
        super().holds_always(job)
        self.assertEqual(self.containers(), [])

    def containers(self):
        """Those of this test: what they were given is in its folder."""
        found = [n for n in docker("ps", "--all", "--filter", "label=run-agent", "--format", "{{.Names}}").split()
                 if str(self.workspace) in docker("inspect", "--format", "{{json .Mounts}}", n, check=False)]
        return found

    def test_answered(self):
        w = self.world
        seen = []

        def upload(job):
            keep = job.upload

            def then(given):
                seen.append(self.containers())
                return keep(given)
            job.upload = then
        job = self.go("""
            echo unique answer; cat /checkout/.agents/config.yml | head -1; env | cut -d= -f1 | sort | tr '\\n' ' '
            ls /run/agent/keys | tr '\\n' ' '; echo "$CLAUDE_ARGS" | grep -o 'helper:helper'""", prepare_job=upload)
        self.assertEqual(job.outputs, {"state": "answered", "reason": ""}, self.said)
        self.assertEqual(seen, [[]], "it is kept after the container is gone")
        answer = job.artifacts["answer-helper"]["answer.md"].decode()
        self.assertIn("unique answer\n", answer)
        self.assertIn("helper:helper", answer)
        self.assertIn("chat claude gcp_service_account github_app zulip_bot", answer)
        for name in ("ACTIONS_", "GITHUB_", "AGENT_TASK", "MEMORY"):
            self.assertNotIn(name, answer)
        self.assertIn("PRODUCT_CHANNEL", answer)
        self.assertNotIn("unique answer", self.said + self.shown)
        self.assertIn(w.git("rev-parse", "main"), self.shown)

    def test_answered_by_an_agent_of_the_product(self):
        """Its plugin is in the repository that is checked out, and not in the marketplace."""
        w, own = self.world, self.workspace / ".agents/helper"
        shutil.copytree(w.market / "plugins/helper", own, symlinks=True)
        shutil.copytree(w.market / "skills", self.workspace / "skills")
        (own / "agents/helper.md").write_text("You are the product's own.\n")
        w.git("rm", "-r", "--quiet", "plugins/helper")
        w.commit()
        job = self.go("""
            cat /run/agent/plugins/1/agents/common.md /run/agent/plugins/2/agents/helper.md /run/agent/plugins/2/skills/backlog/SKILL.md
            ls /run/agent/keys | tr '\\n' ' '; echo "$CLAUDE_ARGS" | grep -o 'helper:helper'""")
        self.assertEqual(job.outputs, {"state": "answered", "reason": ""}, self.said)
        self.assertEqual(job.artifacts["answer-helper"]["answer.md"].decode(),
                         "You are common.\nYou are the product's own.\nHow a backlog works.\nchat claude gcp_service_account github_app zulip_bot helper:helper\n")
        self.assertIn(f"| Commit of the plugin in this repository | `{job.started_on}` |", self.shown)

    def test_failed(self):
        # The stand-in's own process, $PPID, says what Claude Code says of a refusal, and ends.
        refused = """echo '{"type":"result","is_error":true,"api_error_status":%s,"result":"unique words"}' >/proc/$PPID/fd/1; kill -9 $PPID"""
        for task, reason in (("echo unique words >&2; exit 3", "crash"), ("true", "ended without an answer"),
                             (refused % 429, "usage limit"), (refused % 401, "no key")):
            with self.subTest(reason):
                self.failed(self.go(task), reason)
                self.assertNotIn("unique words", self.said)
        self.world.keys["agent-helper-claude"] = b""
        self.failed(self.go("echo x"), "no key")

    def test_unsaved_work(self):
        job = self.go("git init -q /tmp/unique-words; echo unique words >/tmp/unique-words/unique-words; echo the answer")
        self.failed(job, "unsaved work", "the agent left 1 changed or new file and 0 commits that the remote does not have")
        self.assertEqual(job.artifacts, {"answer-helper": {"answer.md": b"the answer\n"}})
        self.assertNotIn("unique", self.said + self.shown)

    def test_files_that_are_handed_over(self):
        self.world.write_market(agent_json={"files": True})
        job = self.go("printf 'unique\\r\\0words' >/run/agent/files/unique-name.txt; echo the answer")
        self.assertEqual(job.outputs, {"state": "answered", "reason": ""}, self.said)
        self.assertEqual(job.artifacts, {"answer-helper": {"answer.md": b"the answer\n"}, "files-helper": {"unique-name.txt": b"unique\r\0words"}})
        self.assertNotIn("unique", self.said + self.shown)
        job = self.go("echo x >/run/agent/files/unique-name.txt; cp /run/agent/keys/claude /run/agent/files/unique; echo the answer")
        self.failed(job, "unsaved work", "the files that the agent hands over were refused: one holds what looks like a key")
        self.assertEqual(job.artifacts, {"answer-helper": {"answer.md": b"the answer\n"}})
        self.assertNotIn("unique", self.said + self.shown)
        self.world.write_market(agent_json={})
        job = self.go("mkdir /run/agent/files; echo x >/run/agent/files/x; echo the answer")
        self.assertEqual((job.outputs["state"], list(job.artifacts)), ("answered", ["answer-helper"]), self.said)

    def test_its_own_program_handles_its_output(self):
        """After the container is gone, with a key that was never in it."""
        w, seen = self.world, []
        w.keys["agent-helper-posts"] = b"marked-posts-0123456789"
        w.write_market({"plugins/helper/after/main.py": textwrap.dedent("""
            import sys
            from pathlib import Path
            files, answer, keys, report = map(Path, sys.argv[2::2])
            key = (keys / "posts").read_text()
            report.write_text(f"{[f.name for f in files.iterdir()][0]} {(files / 'post.txt').read_text().strip()} {len(answer.read_text().split())} {len(key)}\\n{key}\\n")""")},
                       agent_json={"files": True, "after": {"secrets": ["posts"]}})
        answer = w.answer

        def watched(method, url, login, body):
            if "agent-helper-posts" in url.path:
                seen.append(self.containers())
            return answer(method, url, login, body)
        w.answer = watched
        task = """
            echo words >/run/agent/files/post.txt; ls /run/agent/keys /run/agent/plugins/2/after | tr '\\n' ' '
            grep -rl --exclude=task marked-posts /run/agent /tmp /home/node /checkout 2>/dev/null; env | grep -c marked-posts || true"""
        job = self.go(task)
        self.assertEqual(job.outputs, {"state": "answered", "reason": ""}, self.said)
        self.assertEqual(seen, [[]], "its key is read once, after the container is gone")
        self.assertEqual(job.artifacts["files-helper"], {"post.txt": b"words\n"})
        found = job.artifacts["answer-helper"]["answer.md"].decode()
        self.assertEqual(found.split(), "/run/agent/keys: chat claude gcp_service_account github_app zulip_bot /run/agent/plugins/2/after: main.py 0".split())
        self.assertEqual(job.artifacts["report-helper"]["report.txt"].decode(), f"post.txt words {len(found.split())} 23\n(1 with a key in it left out)\n")
        self.assertIn("posts 1", self.said)
        job = self.go("git init -q /tmp/x; echo x >/tmp/x/x; echo the answer")
        self.failed(job, "unsaved work")
        self.assertEqual(len(seen), 1)

    def test_the_time_limit(self):
        file = self.world.folder / "action/run"
        file.write_text(file.read_text().replace("+ 60 * int(", "+ 40 * int("))
        self.failed(self.go("sleep 300", time_limit="1"), "time limit")

    def test_cancelled_while_the_agent_works(self):
        for task in ("sleep 300", "trap '' INT TERM; while :; do echo ::error::x; done"):
            with self.subTest(task):
                job = self.go(task, cancel=lambda at: at == ("in", "run") and any(docker("ps", "--quiet", "--filter", f"name={n}") for n in self.containers()))
                self.assertEqual((job.outputs, job.conclusion), ({"state": "failed", "reason": "cancelled"}, "cancelled"), self.said)

    def test_in_a_folder_where_nothing_can_be_started(self):
        """As a runner may mount its folder for keys: noexec. An agent without a login that is renewed, as
        Docker cannot see a folder that only this test has mounted."""
        script = f"""mount -t tmpfs -o noexec,nosuid,nodev,mode=700 tmpfs {self.memory} && cd {HERE.parent.parent} && exec "$@" """
        inner = ["unshare", "--user", "--map-current-user", "--keep-caps", "--mount", "bash", "-c", script, "-"]
        if subprocess.run([*inner, "true"], capture_output=True).returncode:
            self.skipTest("this machine lets nobody but root mount a folder")
        self.world.write_market(agent_json={"identities": {"zulip_bot": {}}})
        task = "cat /run/agent/plugins/2/skills/backlog/tools/count"
        code = textwrap.dedent(f"""
            import pathlib, subprocess, sys
            sys.path[:0] = [{str(HERE.parent / 'action')!r}]
            from runner import Job
            folder = pathlib.Path({str(self.memory)!r})
            (folder / 'x').write_text('#!/bin/sh\\n'); (folder / 'x').chmod(0o700)
            try:
                subprocess.run([str(folder / 'x')]); sys.exit('it is not noexec')
            except PermissionError:
                (folder / 'x').unlink()
            job = Job(pathlib.Path({str(self.world.folder)!r}), pathlib.Path({str(self.workspace)!r}), {self.environment!r},
                      {{'agent': 'helper', 'task': {task!r}}}, {self.world.job!r}).run()
            print(job.log.read_text(), file=sys.stderr)
            print(job.outputs, sorted(job.artifacts), list(folder.iterdir()))""")
        ran = subprocess.run([*inner, sys.executable, "-B", "-c", code], capture_output=True, text=True, timeout=300)
        self.assertEqual(ran.stdout, "{'state': 'answered', 'reason': ''} ['answer-helper'] []\n", ran.stderr)


if __name__ == "__main__":
    unittest.main()
