"""Claude Code as `agent create` uses it: it drafts an agent's two texts, and checks a plugin."""
import json
import os
import subprocess
import tempfile

import pieces
from answers import Wrong, text

DRAFT_LIMIT, CHECK_LIMIT = 600, 120  # seconds
LOGIN = ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY")
TEXTS = ("instructions", "page")
ASKS = """\
You write the texts of a new software agent, which runs by itself in a container. The user message is JSON: \
`answers`, what its owner said about it; `tools`, the only tools it gets; and a first version of both texts. \
If there is `correction`, the owner has read that version: make that change, and leave the rest as it is.

- `instructions`: what the agent is told in every run, in any product that uses it. Keep the headings, and every \
line that is a rule or says how something works, word for word. Replace each line that holds "TO DO:" by what follows \
from the answers, short and exact: the steps in their order, how it sees that each went well, what it must not do. \
Name no product, company or person: what differs from product to product is read from the product's file.
- `page`: the product's file. It holds facts about one product, which you do not know. Never make one up. Keep the \
headings, and turn each "TO DO:" into one or more that say exactly which fact this agent needs there. Each begins \
with "TO DO:".
- Use no tool, right, key or channel that the answers do not give. Write plain words in short sentences, as Markdown, \
without a line of --- at the start.

Answer with one JSON object and nothing else: {"instructions": "...", "page": "..."}"""


class NoDraft(Exception):
    """Its text says why, and is safe to print."""


def environment(**more):
    """Nothing of this session but where programs are: no login of GitHub, Google or Zulip."""
    return {"PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C.UTF-8", "DISABLE_AUTOUPDATER": "1", **more}


def draft(agent, answers, texts, correction=""):
    """Both texts, by a session without tools, servers, settings or a folder, and with no login but Claude's."""
    asked = {"name": agent, "answers": {k: v for k, v in answers.items() if k not in TEXTS}, "tools": pieces.tools(agent, answers), **texts,
             **({"correction": correction} if correction else {})}
    command = ["claude", "-p", "--safe-mode", "--setting-sources", "", "--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence",
               "--tools", "", "--output-format", "stream-json", "--verbose", "--system-prompt", ASKS]
    env = environment(HOME=os.environ.get("HOME", "/nonexistent"), **{k: os.environ[k] for k in LOGIN if k in os.environ})
    with tempfile.TemporaryDirectory(prefix="agent-", ignore_cleanup_errors=True) as empty:
        try:
            ran = subprocess.run(command, input=json.dumps(asked).encode(), env=env, cwd=empty, capture_output=True, timeout=DRAFT_LIMIT)
        except subprocess.TimeoutExpired:
            raise NoDraft(f"Claude gave no answer in {DRAFT_LIMIT // 60} minutes") from None
        except OSError:
            raise NoDraft("claude could not be started") from None
    try:
        said = [json.loads(line) for line in ran.stdout.decode("utf-8").splitlines() if line.strip()]
        began = [e for e in said if e.get("type") == "system" and e.get("subtype") == "init"]
        ended = [e for e in said if e.get("type") == "result"]
        if len(began) != 1 or began[0]["tools"] != [] or began[0]["mcp_servers"] != []:
            raise NoDraft("Claude did not say that it has no tools, so its text is not used")
        if ran.returncode or len(ended) != 1 or ended[0]["subtype"] != "success" or ended[0]["is_error"] is not False:
            raise NoDraft("Claude ended with an error. Is it signed in? Look at: claude auth status")
        answer = ended[0]["result"].strip()
        answer = json.loads(answer.removeprefix("```json").removeprefix("```").removesuffix("```"))
        return {name: text(answer[name], None) for name in TEXTS}
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError, Wrong):
        raise NoDraft("Claude's answer is not in the form asked for") from None


def check_plugin(folder):
    """What `claude plugin validate` finds wrong with a plugin or a marketplace, and what it has read in it.
    It asks no model and needs no login, so it gets an empty home."""
    with tempfile.TemporaryDirectory(prefix="agent-", ignore_cleanup_errors=True) as home:
        try:
            ran = subprocess.run(["claude", "plugin", "validate", "--json", str(folder)], env=environment(HOME=home), cwd=home,
                                 stdin=subprocess.DEVNULL, capture_output=True, timeout=CHECK_LIMIT)
            found = json.loads(ran.stdout)
            # Of an agent's file even a broken head is only a warning, and the agent would start without what it says.
            errors = [e["message"] for e in found["manifest"]["errors"]] + [e["message"] for part in found["contents"] for e in (*part["errors"], *part["warnings"])]
            if found["success"] is True and not ran.returncode and not errors:
                return [], found.get("provides") or {}
            return errors or ["it says no more"], {}
        except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, RecursionError):
            return ["it gave no usable answer"], {}
