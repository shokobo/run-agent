# Run agent

A GitHub action that starts one agent in a container, and the images it runs in. It works for any product: the workflow that calls it, the facts an agent needs and every key stay with the product.

`main` changes only when the owner approves a pull request. Issues are switched off, and pull requests are open to collaborators only.

**State:** the action runs an agent. `scripts/agent create` writes the files of a new one. `scripts/agent setup` makes an agent's GitHub app, stores its key, checks the agent's other keys and its bot on Zulip, tests the agent once, and turns its schedule on if you say so. There is one image and one kind of result, and no version tag yet: name a commit.

## Running an agent

```yaml
name: "Agent: helper"
on:
  schedule: [{ cron: "40 12 * * *" }]
  workflow_dispatch: { inputs: { task: { type: string } } }
permissions: { contents: read, id-token: write }
jobs:
  helper:
    if: github.event_name != 'schedule' || contains(fromJSON(vars.AGENTS_ON || '[]'), 'helper')
    runs-on: ubuntu-latest
    timeout-minutes: 30
    steps:
      - uses: shokobo/run-agent@<commit>
        with: { agent: helper, task: "${{ inputs.task || 'Daily check' }}" }
```

That is the whole workflow, `.github/workflows/agent-helper.yml` on `main`. The action checks out the repository itself, over what is in the job's workspace, and leaves no login in it. It reads [`.agents/config.yml`](#the-products-file-agentsconfigyml) there, [prepares the run](#preparing-a-run), and [runs the agent in a container](scripts/run-container.md).

| Input | |
|---|---|
| `agent` | Required. The agent's name: its plugin is in the marketplace, or [the product keeps it](#an-agent-that-the-product-keeps) |
| `task` | Required. What it is asked, at most 100 KB. **Put nothing secret in it:** GitHub prints the inputs of a step, so the whole task is in the run's log |
| `time-limit` | Minutes for the whole action, from its start to the agent's end, building the image included. `25` unless given, `9999` at most |

**Keep `time-limit` at least 5 minutes below the job's `timeout-minutes`.** When it is over, the action ends the agent, cleans up and says "time limit". When the job's own time is over first, GitHub cancels the job, and all that can be said is "cancelled". The 5 minutes are for keeping the answer and cleaning up. The action cannot see the job's number, so change both together.

### The schedule

The line with `if:` keeps the schedule off until the repository variable `AGENTS_ON` names the agent. It is a JSON list of the agents whose schedule is on, such as `["helper", "writer"]`. Without the variable, or with an empty one, none is. A run by hand always passes. **Each job in the file needs that line, exactly as above but for the agent's own name:** a copy that still names another agent would follow that one's schedule. [`scripts/agent setup`](#setting-an-agent-up) accepts no other, and needs the file's name, `agent-<agent>.yml`. It also turns nothing on while another workflow on `main` names this agent, or asks `AGENTS_ON` in any other way. It adds the agent to the list after a test that passed. To switch a schedule off, take the name out of the list: Settings > Secrets and variables > Actions > Variables.

### How it ended

| Output | |
|---|---|
| `state` | `answered` or `failed`. The step is green only for `answered`: the agent ended normally, left no unsaved work, its answer is not empty, the answer and [the files it handed over](#files-that-it-hands-over) are kept, and [its own program](#a-program-that-handles-its-output), if it has one, handled them |
| `reason` | Empty for `answered`, otherwise one of these |

| `reason` | |
|---|---|
| `no key` | A login or a key is missing or was refused |
| `no plugin` | What was asked for cannot be used: an input, the product's file, the marketplace, a plugin, its definition or its image. Also when the agent's plugin is in both the marketplace and the product, or in neither |
| `usage limit` | Anthropic refused to go on, for the plan's limit, a rate or the balance |
| `time limit` | `time-limit` was over |
| `crash` | Anything else: the checkout, the runner, Docker, Claude Code, keeping the answer, the files or the report, or cleaning up |
| `ended without an answer` | The agent's last message was empty |
| `unsaved work` | The agent answered, and [work of its own is lost](#work-that-is-lost), or it could not be looked at whether it is. Also when [the files it hands over](#files-that-it-hands-over) were refused. The answer is kept |
| `output not handled` | The agent answered, and [its own program for its output](#a-program-that-handles-its-output) failed or took too long. The answer and the files are kept. A part may be done: the report says what |
| `cancelled` | Somebody cancelled the run, or a `timeout-minutes` of the workflow was over |

A later step reads them with `if: always()` and `steps.<id>.outputs.reason`. A job that ends before the action's first step has no outputs.

- **The answer** is the agent's last message. It is the file `answer.md` in the run's artifact `answer-<agent>`, for as long as the repository keeps artifacts: after `answered`, and after `unsaved work`, as it can hold the text that was lost. When the run fails or is cancelled after the answer was kept, it is there too. It is in neither the log nor the summary. One agent can run once in a workflow run: a second artifact of the same name is refused, and that run says `crash`.
- **The run's summary** shows the state, the reason with its detail, and the commits of the action and of the marketplace. For [an agent that the product keeps](#an-agent-that-the-product-keeps) it also shows the commit that its plugin was read at. After a failure in the container it also shows the last error from inside, without keys, at most 600 plain characters. Whoever can see the run can read that. If the workflow names a branch or tag of the action, its commit is asked of GitHub when the run starts.
- **The versions of its keys** that a run was given stand in a notice on its page after an answer, such as `Agent helper used these versions of its keys: claude 3, github-app 2`. The numbers are no secret. [`scripts/agent setup`](#setting-an-agent-up) reads them there.

### Work that is lost

An agent that changes the product works in a clone inside its container, and the clone is gone when the container is. So when the agent has ended normally, a program in the container [looks at every clone and worktree of the product's repository](scripts/run-container.md#the-look-for-unsaved-work). The run fails with `unsaved work` if one holds

- a file that is changed or new, and not ignored, or
- a commit on its `HEAD`, a branch or a stash that nothing at the remote holds: no branch, tag or pull request there.

It fails so too if that could not be looked at. An agent that made no clone, or pushed everything, has nothing to fear, also when its pull request was merged and the branch deleted meanwhile. A clone of another repository does not count. The log, the summary and the outputs say how many files and commits there were, and no name or text of them.

**This finds work that was forgotten, not work that an agent hides.** The look has the agent's own rights: one that deletes its clone, or changes what git ignores in it, is not found out. Nor is work in a clone so broken that it is no repository any more, in one inside a closed folder, or in a bare repository: [what is not found](scripts/run-container.md#the-look-for-unsaved-work).

### Files that it hands over

An agent whose [definition](#an-agents-definition-agentjson) has `"files": true` finds the empty folder `/run/agent/files` in its container. What it has left there when it ends is the artifact `files-<agent>` of the run: the same files, byte for byte, under the same names, at the artifact's top. So a later step or workflow of the product can use them, with a key that the agent never gets.

- **Only after `answered`.** An agent that left no file has no such artifact, and its run is green. Any other agent hands over nothing, whatever it writes.
- **At most 10 files, and 500,000 bytes together.** Plain files only: no folder and no link. None can be executed afterwards.
- **A name** has 1 to 100 letters, digits and `. _ -`, and begins with a letter or digit. No two names may differ in capitals only.
- **No key.** A file or a name in which a key is recognised, [as in the answer](scripts/run-container.md#what-holds), is refused.
- **One that breaks a rule stops all.** Nothing is handed over, the run fails with `unsaved work`, and the answer is kept. The log and the summary say which rule it was, and no name or text of a file.

**The files are the agent's word, and nobody has checked it.** Whoever reached the agent, with a page that it read, may have written them. Whatever uses them has to look at the number, the names and the contents itself, must not run them or put a text from them into a script, and decides alone what may become of them. It should use them only if the whole run is green: when the clean-up fails, or the run is cancelled in its last seconds, the artifact can be there although the run did not end well.

### A program that handles its output

What an agent hands over often has to be sent somewhere with a key that the agent must not have, such as a post in public. For that its plugin can bring a program, `after/main.py`, and [its definition](#an-agents-definition-agentjson) asks for it, with the names of the keys that it needs:

```json
"files": true,
"after": { "secrets": ["posts"] }
```

The action starts it in the same run, outside the container: **after every answered run, once the container is gone and the answer and the files are kept,** also when no file was handed over. After any other end, `unsaved work` included, it is not started, and its keys are not read. Without `after` nothing is started.

```sh
python3 -I after/main.py --files FOLDER --answer FILE --keys FOLDER --report FILE
```

| It gets | |
|---|---|
| `--files` | A folder with the files that were handed over, or with nothing |
| `--answer` | The agent's answer |
| `--keys` | A folder with one file for each key in `after.secrets`, under its name, byte for byte as the store has it |
| `--report` | Where it writes what it did. The file is not there yet |
| The environment | The product's `PRODUCT_...` values, and `PATH`, `LANG`, `HOME` and `TMPDIR`. The last two, and the current folder, are an empty folder of its own, which goes when it ends |

- **It is Python 3.10,** or what the runner has above that, with its standard library only. Other files may lie beside it in `after/`. With `-I`, Python does not look for modules there, so a program that has some begins with `sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))`. Nothing in that folder can be executed on a runner whose folder in memory is mounted `noexec`.
- **It answers with its exit code:** 0 if all is good. With any other the run fails with `output not handled`. Nothing that it prints is kept or shown, as an error of Python's can repeat a key.
- **The report** is lines of plain text, such as the address of a post. It is in the run's summary, and in the artifact `report-<agent>` as `report.txt`, where a later run can read it, also when the program failed or was ended. At most 40 lines of 300 characters, and each sign but letters, digits and `. , ; : ' ( ) / _ = -` becomes `?`. A line with a key of the program in it, [as in the answer](scripts/run-container.md#what-holds) or as a line of the key's file, is left out. So keep only what is secret in a key, not the name of an account beside it. Whoever can see the run can read the report.
- **10 minutes** for its keys and itself together, outside `time-limit`. So `timeout-minutes` of the job has to be **at least 15 above `time-limit`**, not 5: 40 if `time-limit` is left out. Give each call to a service a limit of its own, so that the program can still report.
- **It is the program of the commit at which the plugin was read,** put aside before the agent starts. Nothing that the agent wrote and no changed file of the clone takes its place. Without `after/main.py`, the run stops with `no plugin` before the agent starts.
- **Its keys are never in the container.** They are read after it is gone. A missing one ends the run with `no key`, and the program is not started. A name cannot be in `secrets` too, and cannot be the key of an identity or the one in `agents_key`. The program itself is in the agent's plugin, so the agent can read it, and can run a check of its own files with it if the program offers one.
- **It gets no other key:** none of the agent's, not the app's private key, no login of the store's or GitHub's. But it runs as the runner's user, not behind a wall. So review it as you review the workflow.
- **When it ends, all that it started ends,** whatever ended it, and its keys and its folder are removed. It may write nowhere else: a file outside its folder stays on a runner of your own.

A whole one, which posts one text. Copy it and change `send` and the rules:

```python
import argparse, json, sys, urllib.request
from pathlib import Path

ap = argparse.ArgumentParser()
for name in ("files", "answer", "keys", "report"):
    ap.add_argument(f"--{name}", type=Path, required=True)
given = ap.parse_args()
API = "https://social.example/api/posts"


def end(line, code):
    given.report.write_text(line + "\n", encoding="utf-8")
    sys.exit(code)


def call(body=None):
    key = (given.keys / "posts").read_text().strip()
    request = urllib.request.Request(API, data=body and json.dumps(body).encode(),
                                     headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as answer:
        return json.load(answer)


try:
    earlier = [post["text"] for post in call()]  # also without a file: so each run shows that the key works
    files = {file.name: file.read_bytes() for file in given.files.iterdir()}
    if not files:
        end("Nothing was handed over.", 0)
    if set(files) != {"post.txt"}:
        end("Refused: a file of no known kind.", 1)
    text = files["post.txt"].decode("utf-8").strip()
    if not 0 < len(text) <= 300 or not text.isprintable():
        end("Refused: post.txt is not one line of 1 to 300 characters.", 1)
    if text in earlier:
        end("Nothing was sent: this text is posted already.", 0)
    end(f"Posted: {call({'text': text})['url']}", 0)
except (OSError, ValueError, KeyError, TypeError) as e:
    end(f"Failed: {type(e).__name__} {getattr(e, 'code', '')}", 1)
```

**What the program has to do itself:**

- **Take the files and the answer as a stranger's word.** Whoever reached the agent may have written them. Check the number, the names and every text, refuse what is not known, run nothing of it, and put none of it into a command or the report. Limit here what may happen in a day: nothing else does.
- **Do nothing twice.** It can be started again with the same text: by a run that was started again, or after one whose service did the work and whose answer got lost. So ask the service what is there before you send.

**Three limits:**

- **A red run can be one whose output was handled:** when the run is cancelled, the clean-up fails or the report cannot be kept after the program has ended. The summary then has the line "Output: handled by the agent's own program".
- **"Re-run" on GitHub starts the agent anew,** with a new answer and new files, and then the program. There is no way to start the program alone.
- **The store does not tell the two lists apart.** It lets the agent's workflow read all keys of the agent. So whoever can change `agent.json` can move a key from `after.secrets` into `secrets`, and so into the container. Review that file like the program.

### What it needs

- **A runner** with Linux on x86-64, Docker, Python 3.10 or later, git and openssl, and `setfacl` if its files are closed to other users.
- **`contents: read`** for the checkout, and **`id-token: write`** for the store of keys.
- **A folder in memory** for all that the run holds: keys, logins, plugins, the answer, the files it hands over and what its program for them needs. It is `/dev/shm`, as on GitHub's own runners. A runner of your own can name another in the environment variable `AGENT_JOB_DIR`: a full path, letters, digits and `. _ -` only. If that folder, or `/dev/shm` without one, is not in memory, the run stops before any key is read. Docker must see the folder too. Nothing is started from it, so it may be mounted `noexec`. [In memory is not "never on a disk"](scripts/run-container.md#what-does-not): most of GitHub's own runners have a swap file, to which a key could be written when memory runs short. They are thrown away after the job.

### What is left

**However the action ends, no key outlives it, and `state` and `reason` are set.**

- **The last step always runs,** after success, a failure and a cancel at any step. It removes the folder with everything in it, and says how it ended.
- **With `timeout-minutes` on the step that uses this action, GitHub ends the last step too,** mostly before it can do anything. A small process outside the steps then removes the keys, the logins and the task within seconds, and the rest, such as the answer and the files, when the job is over. `reason` is what the steps before said, or `crash`, and there is no summary. So set `timeout-minutes` on the job, not on the step.
- **Nobody cleans up** only when the whole machine is stopped, or all processes on it are killed at once. So a runner of your own has to empty that folder between jobs.

## Preparing a run

The action does this; you need it only to call the script yourself.

```sh
AGENT_TASK="Daily check" scripts/prepare --agent helper --config .agents/config.yml \
  --container "$MEMORY/container" --outside "$MEMORY/outside" --caller $$
```

It needs Python 3.10 or later, git and openssl, and a GitHub Actions job with `permissions: id-token: write`. Give it two folders in memory, new or empty, neither inside the other. `--caller` is the process whose end ends the run, `$$` in a shell. An agent's own GitHub app is looked up by its name, `<product>-<agent>`, with the job's login in `GITHUB_TOKEN`; it must belong to `shokobo`. `--github-app` gives its client id instead. The app must be installed on the repository, by its owner: another installation is never used. `--repository` and `--owner-id`, the owner's number, are the job's own unless given. So are `--checkout`, a clone of the product's repository, and `--commit`, the commit that the run started on: `GITHUB_WORKSPACE` and `GITHUB_SHA`. Without them nobody knows whether the product keeps a plugin of that name, so nothing is prepared.

```mermaid
flowchart LR
  config["The product's<br/>.agents/config.yml"] --> prepare["scripts/prepare"]
  market["The marketplace<br/>of plugins"] -->|"common, the agent's plugin"| prepare
  own["The product's<br/>.agents/helper/"] -.->|"or the agent's plugin from here"| prepare
  store["Store of keys"] -->|"the agent's keys"| prepare
  github["GitHub"] -->|"a login for one repository"| prepare
  prepare --> inside["container/"]
  prepare --> outside["outside/"]
```

| `container/`, for the agent | |
|---|---|
| `keys/<secret>` | Each secret that the agent's definition lists, byte for byte as the store has it |
| `keys/github_app`, `keys/gcp_service_account`, `keys/zulip_bot` | The login of each identity in the definition: [what each brings](#identities) |
| `plugins/common/`, `plugins/<agent>/` | The plugins, as plain files. A link to a shared skill is replaced by the skill |
| `values/<NAME>` | Each plain value that the product sets for this agent |
| `task` | The task, if there is one |

| `outside/`, never for the container | |
|---|---|
| `program/` | The agent's program for its output, if it has one, and the names of its keys. No key |
| `login` | The login that reads the agent's keys |
| `github-app` | The private key of the agent's GitHub app |
| `renew` | What the logins that end are made from again: names and rights, no secret |

GitHub's signed note about the run, which opens the first login, is only passed on in memory. The key that reads a private marketplace is in neither folder.

Then [`scripts/run-container`](scripts/run-container.md) runs the agent with what is in `container/`. Given `outside/` with `--renew`, it has the logins that last an hour renewed for as long as the agent works. `scripts/renew` does that, outside the container; its first lines say how it is called.

Everything written can be opened by the caller only. On success it prints `image=`, `result=` and `marketplace=` (the commit it read), one a line, `product=`, the commit of the product, if the agent's plugin came from there, `files=yes` if the agent hands over files, and `after=yes` if it has [a program for its output](#a-program-that-handles-its-output). That one is for the caller to start. Otherwise it exits with 1, prints one reason, and explains it in one line on the error output. A cancelled run gives no reason.

| | |
|---|---|
| `reason=no plugin` | What was asked for cannot be used: the command line, the agent's name, the product's file, the marketplace, the product's commit, a plugin or its `agent.json` |
| `reason=no key` | What was asked for was not given: a login or a key |

**However it ends before it has printed its success, nothing more is fetched, both folders are empty again, and nothing that it started runs on.** That holds for a failure, for a signal to `prepare`, for the end of any process above it, such as the step's shell when GitHub cancels a run, for a caller that is gone before `prepare` has begun, and for more signals during the clean-up. It ends too when one of its own processes is killed. Two limits:

- After a success the folders are the caller's to empty, also when the run is cancelled later.
- If everything is killed in the same instant, or the machine stops, nobody is left to clean up. So put both folders in memory, and [where it is not swapped](scripts/run-container.md#what-does-not). On a system without `/proc` it notices only that its direct parent ended, and that has to be the caller.

**Files are data.** Whatever is not in the forms below stops the run. No key or login is in an argument, in the output or in a message.

## The product's file, `.agents/config.yml`

```yaml
product: example             # your product's short name
agents: main                 # the version of the marketplace: main, or a tag such as v3
agents_key: marketplace      # only if the marketplace is private: the key that reads it
store: { kind: gcp, project: example-agents, provider: "projects/123/locations/global/workloadIdentityPools/agents/providers/github" }
settings:                    # for each agent, what its plugin takes from the product
  helper:
    values:
      PRODUCT_CHANNEL: "team updates"
```

- `product`, `agents` and `store` are required. An unknown field stops the run.
- **`product`** begins the names of what belongs to this product's agents, such as the GitHub app `example-helper`. Lower-case words of letters and digits, joined by single hyphens; at most 13 characters. Choose it once: another name means new apps. Every product needs its own: an app belongs to the one repository that it was made for.
- **`agents`** is the version of the marketplace, `shokobo/agents`.
- **`agents_key`** names a key with the right to read the marketplace's contents and no other right. It cannot be a key that an agent gets, or one of an identity.
- **`values`** are what an agent's plugin takes from the product, and never secret. A name starts with `PRODUCT_`, so that a value cannot replace a setting of a program in the container. The plugin's text says which it uses.
- **The form** is a small part of YAML: fields by indentation or in `{ }`, and text on one line, quoted if it holds `: ` or ` #`. There are no lists. Every value is text.
- **Whoever can change this file on the product's main branch** chooses the store and the version. Protect it like the workflow.

## An agent's definition, `agent.json`

In the agent's plugin, beside `.claude-plugin/plugin.json`. The plugin is `plugins/<agent>/` of the marketplace, or [`.agents/<agent>/` of the product](#an-agent-that-the-product-keeps):

```json
{
  "id": "helper",
  "identities": {
    "github_app": { "contents": "read", "issues": "write" },
    "gcp_service_account": {},
    "zulip_bot": {}
  },
  "secrets": ["claude"],
  "result": "github_workflow_artifact"
}
```

| Field | |
|---|---|
| `id` | The agent's name, for good. The plugin's folder and the names of its keys and accounts come from it. Lower-case words of letters and digits, joined by single hyphens; at most 20 characters, not ending in `-run` |
| `identities` | The systems in which the agent has an identity of its own. No entry, no access |
| `secrets` | The names of the keys that no identity brings. Never `github-app`, `zulip` or the key in `agents_key` |
| `result` | What becomes of its answer, by a script outside the container once the agent has stopped. Only `github_workflow_artifact` for now |
| `image` | The name of the image it runs in. Leave it out for `shokobo-agent` |
| `files` | `true` if it [hands over files](#files-that-it-hands-over) beside its answer. Leave it out if not |
| `after` | `{ "secrets": [...] }` if its plugin has [a program that handles its output](#a-program-that-handles-its-output): the names of the keys that only this program gets, or an empty list. Leave it out if not |

All but `image`, `files` and `after` are required, and `identities` and `secrets` may be empty. An unknown field, identity or result stops the run. So does a private key in the form in which GitHub gives out an app's, under whatever name it would go into the container.

### Identities

| | It holds | The container gets |
|---|---|---|
| `github_app` | The rights, at least one, each `read` or `write`, as [GitHub names them](https://docs.github.com/en/rest/apps/apps#create-an-installation-access-token-for-an-app) | A login for an hour: the one repository, these rights and no others. A login that GitHub made wider is ended and not used |
| `gcp_service_account` | `{}`. Its rights are set in Google Cloud | A login for an hour as the service account `agent-<id>-run` |
| `zulip_bot` | `{}`. Its rights are set in Zulip | The bot's `zuliprc` file, from the key `zulip` |

Another system is one more entry in `scripts/lib/identities.py`. It declares the one key it needs, if any, and whether that key goes into the container. Every run checks the entries. A login made with a key that stays outside, or with none, has to last an hour: it is renewed. One that is itself the key is not.

A link in a plugin may lead only to files in `skills/`, at the top of the repository that holds the plugin.

## An agent that the product keeps

The marketplace is public. A product keeps an agent to itself when its texts would tell strangers something: a plan, a limit, or exactly what the agent checks. An agent that only one product needs can stay there too. Its plugin is then the folder `.agents/<agent>/` of the product's repository, in the same form as in the marketplace, `agent.json` included. The workflow, the keys and the product's file are the same as for any other agent, and the plugin `common` still comes from the marketplace.

- **It is in one of the two places, never in both.** An agent that is found in both, or in neither, stops the run with `no plugin`, and the detail says which. Half a plugin counts as found. Only two things in `.agents/` do not count: a file beside the folder, such as `.agents/helper.md`, and a folder that holds nothing but `skills/`. `.agents` and `.agents/<agent>` have to be folders, not links.
- **It is read at the commit that the run started on,** from git's objects in the job's clone. Changed files, settings, hooks and branches of the clone do not count. **The objects themselves are trusted:** a program that could write into the clone's `.git` can change what the agent gets, and the summary still names the commit. So run nothing that you do not trust in an earlier step, nor in another job on a runner that keeps its workspace.
- **It can do no more than one of the marketplace.** The same code reads it and refuses the same things. It gets the keys that the store gives to this agent's workflow and no others, and it cannot take another name, another image or a key that is never given.
- **A link in it may lead only to plain files in the product's own `skills/`,** not in the marketplace's.

**Nobody reviews it in the marketplace.** What a plugin gets there is missing here: the approval of the marketplace's owner, the check that looks for keys, hidden characters and files in a wrong place, and a version that you raise when you choose to. A change is in force with the first run after it reaches the product's main branch. So this is the product's to do:

- **Let nobody change `.agents/`, the workflow, or `skills/` if a plugin links there, without a review by a person,** such as by code owners and a rule for the main branch. An agent that could change them itself could give itself new instructions, and every right that its GitHub app has.
- **Put no key in it.** Whoever can read the repository can read the plugin, and so can each of its agents: all get the checkout.

[`scripts/agent setup`](#setting-an-agent-up) does not know such an agent yet: it looks for the definition in the marketplace only. Nor does it know one that has no schedule, or that an event starts. While a file `start-NAME.yml` is on `main`, it turns on the schedule of no agent.

## Keys in the store

A key is called `agent-<agent>-<key>`, such as `agent-helper-claude`. The private key of the agent's GitHub app is `agent-<agent>-github-app`. The store decides who reads what: `prepare` relies on it to refuse every agent but the one whose workflow is running.

**Google** (`kind: gcp`): the keys are in Secret Manager in `project`. The workload identity `provider` accepts GitHub's note and lets the workflow of an agent act as the service account `agent-<agent>`. That one may read the agent's keys, and make logins for `agent-<agent>-run`, the agent's identity `gcp_service_account`.

**Another store** is one more program in `scripts/stores/`, named like its `kind`:

| Call | It |
|---|---|
| `login` | Signs in as the agent and keeps that login in the folder `STORE_FOLDER` |
| `login <identity>` | Does the same and prints a login for the agent's own work in that system. An identity it does not know is a failure |
| `read <name>` | Prints the newest version of the key, and nothing else. On the error output it says which one it was, as `version=3`. A store that cannot say it leaves that out: then no test of `agent setup` counts |

Both logins last an hour, and are asked for again while the agent works. `login` replaces the one in the folder in one step. The program finds the agent's name in `STORE_AGENT`, the other fields of `store` as JSON in `STORE_SETTINGS`, and GitHub's `ACTIONS_ID_TOKEN_REQUEST_URL` and `ACTIONS_ID_TOKEN_REQUEST_TOKEN`. If it fails, it exits with 1 and says why in one line on the error output, without a secret: that line is shown. It leaves no process behind, and starts none in a session of its own.

[`scripts/agent setup`](#setting-an-agent-up) calls the same program for the person who runs it, with a login of theirs and their whole environment. It finds `STORE_AGENT` and `STORE_SETTINGS` there, and no `STORE_FOLDER`:

| Call | It |
|---|---|
| `person login` | Has the person sign in, in their terminal |
| `person place [<identity>]` | Finds out whether the accounts are there that the agent signs in with, for `login` and for `login <identity>` |
| `person read <name> [<version>]` | Prints the newest version of the key, which a run gets once the store gives it out everywhere, or the version with that number, and nothing else |
| `person versions <name>` | Prints a line for each version, the newest first: its number, `enabled`, `disabled` or `destroyed`, and when it was made, such as `2026-01-31T12:00:00.5Z`, with a space between them. A later version has a higher number |
| `person destroy <name> <version>` | Destroys that version for good. It refuses the newest |
| `person add <name>` | Stores what is on the standard input, byte for byte, as the newest version. Older versions stay |
| `person where` | Prints in a few words where the keys are kept, such as the project. The person sees it before anything is stored |
| `person line <name> [<version>]` | Prints the command with which a person stores the key from a file, called `FILE` in it, or destroys that version |
| `person copy <name>` | Prints the command that writes the newest version of the key, byte for byte, to `FILE` |

`login`, `where`, `line` and `copy` need no login. The others refuse one that is not a person's. When a call fails, its exit code says how. One line on the error output says why, and a second, if there is one, what the person can do about it:

| Exit code | |
|---|---|
| 1 | It could not find out, or could not do it |
| 3 | The person has to sign in |
| 4 | The store has no place for this key, or no such account: the product's set-up of the store was not applied |
| 5 | There is a place, and nothing in it that a run can use: no version, or the newest is empty or switched off |
| 6 | The account that is signed in lacks a right. The second line names it |

An answer that it does not understand is a 1, never a 0. It puts no key in an argument, in the environment, in a message or in a file, and that holds for the programs it calls and their logs. It keeps itself out of core dumps. `scripts/agent` ends it after 400 seconds, or when it ends itself, with all that it has started, but for a program in a session of its own; so it starts none.

## Making an agent

Any agent is made in two steps: `scripts/agent create` writes its files and changes nothing else, and [`scripts/agent setup`](#setting-an-agent-up) makes what they name real.

```mermaid
flowchart LR
  create["agent create NAME<br/>your answers, and a draft by Claude"] --> files["Files in two checkouts"]
  files --> read["You read them, and<br/>propose them to both repositories"]
  read --> keys["The store of keys,<br/>the bot on Zulip"]
  keys --> setup["agent setup NAME<br/>the app, a test, the schedule"]
```

You need Python 3.10 or later, git, and Claude Code, signed in if it is to draft the texts. Run it in a terminal, with a fresh checkout of the marketplace and one of the product, which has [its file](#the-products-file-agentsconfigyml) already:

```sh
scripts/agent create helper --marketplace ../agents --product ../product
```

1. **It asks** what the agent is for, what starts it, and what it gets. Only [what it cannot work out](#the-answers). A name that is taken or not allowed is refused before the first question.
2. **Claude drafts two texts,** the instructions and the product's page for the agent, and the terminal shows them. Say `yes`, type what Claude shall change, or type `edit` to change them in your editor. What only you can know stands there as `TO DO:`.
3. **It reads everything as a run would:** the definition, the product's file, the condition of each workflow, and the plugin with `claude plugin validate`. If anything is refused, nothing is written.
4. **It writes the files,** and lists what is left in order, each with its command or address.

It writes into the two checkouts only. It commits, pushes and opens nothing, and overwrites no file. Nor does it take one over: a file of this name that is not exactly what these answers give, or a text there that they do not give, means that the name is taken. It needs no login of GitHub, Google or Zulip. Claude drafts without tools, and with no login but its own. Run again with the same answers, it adds only what is missing. An agent that exists is changed in its files, by hand.

Exit code 0: written, or there already. 1: nothing was written, and it says why. 2: stopped by you, and nothing was written. 3: everything was written, but it ended before it had said what is left: it prints all answers, both texts among them, to run it again with.

### The files

| File | What it is for | When |
|---|---|---|
| `agents/NAME.md` | The agent: its model and tools, and below them what it is told in every run, for any product | Always |
| `agent.json` | [Its definition](#an-agents-definition-agentjson): its identities with their rights, and its keys | Always |
| `.claude-plugin/plugin.json` | Makes the folder a plugin of Claude Code | Always |
| `.mcp.json` | The Zulip server, kept to the channels that the product names | With a bot |
| `tests/test_NAME.py` | Shows that Claude Code loads the plugin with these tools, and that the bot is kept to its channels. It needs `claude`, and with a bot `zulipmcp`, which [the image](images/shokobo-agent/Dockerfile) shows how to install | In the marketplace |
| `.claude-plugin/marketplace.json` | One entry more: the list of plugins | In the marketplace |
| `.agents/NAME.md` | What the agent has to know about this product. It reads that first, and stops without it | Always |
| `agent-NAME.yml` | [Runs the agent](#running-an-agent). The only workflow that gets its keys | Always |
| `start-NAME.yml` | Starts `agent-NAME.yml` when an event happens | With an event |
| `.agents/config.yml` | One entry more: the names of its channels | With a bot |

The first five are the plugin: `plugins/NAME/` of the marketplace, or `.agents/NAME/` of the product. The workflows are in `.github/workflows/` of the product.

- **A tool that no answer asked for is not there.** `Bash` comes with a right on GitHub, an account at Google or another key; `Write` and `Edit` with `contents: write`; the tools that read Zulip only if it reads there. Another one, such as `WebSearch`, you add to `tools:` in `agents/NAME.md` before you propose it. So you do with `"files": true` in `agent.json`, for an agent that hands over files beside its answer. So too with [a program that handles them](#a-program-that-handles-its-output): write it, ask for it with `after`, and raise the job's `timeout-minutes`.
- **The workflows run** where the product's other agents do, or on `ubuntu-latest` if there is none, and for 25 minutes at most. [Change both times together](#running-an-agent).
- **An event never reaches the agent's keys.** `start-NAME.yml` holds no key, and can do one thing: start workflows of this repository. It runs only once `AGENTS_ON` names the agent. The task that it gives holds what GitHub itself says, such as `On GitHub, issue 12`, and nothing that others wrote. What the agent itself does never starts it. But two agents that answer each other could go on for ever: prevent that in their instructions. Instructions do not help with `workflow_run`, as a run ends whatever they say: so see to it that no workflow whose end starts this agent is started, directly or through others, by the end of this agent's run. The command warns of that, and does not look.
- **Everything that asks it is served,** one run after the other. At most 100 wait ([`queue: max`](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)); GitHub drops what comes after that.
- **Without a schedule, a run without a task is only a test.** So its default task asks the agent to change nothing.

### The answers

With `--answers FILE`, or `-` for the standard input, no question is asked. Each of the eight has to be there, and one that is missing or wrong is named, before anything is written:

```json
{
  "purpose": "Says of each new issue what it is about, and asks for what is missing.",
  "starts": { "schedule": "06:15", "asked": true, "events": { "issues": ["opened"] } },
  "definition": "product",
  "github": { "issues": "write" },
  "google": false,
  "zulip": { "channels": { "owner": "issue desk" }, "reads": false },
  "keys": ["search-api"],
  "model": "sonnet"
}
```

| Answer | |
|---|---|
| `purpose` | What it is for, in one line. It is also the agent's description |
| `starts` | At least one. `schedule`: a time in UTC for every day, or the five fields of a schedule. `asked`: a person, or another agent that may start workflows. `events`: below |
| `definition` | `public`: in the marketplace, with its `purpose` and instructions. `product`: [the product keeps it](#an-agent-that-the-product-keeps) |
| `github` | Its rights on this one repository, each `read` or `write`. `{}`: no app, no login. For a right that reaches far the command says what the agent could do with it |
| `google` | `true`: a service account of its own. The product gives that its rights |
| `zulip` | `channels`: for each a word that says what it is for, and its name. The word becomes the name of the product's value, such as `PRODUCT_ZULIP_OWNER_CHANNEL`. `reads`: whether it also reads there. `{}`: no bot |
| `keys` | The names of other keys. `claude` is always there. `[]`: none. In the store a key is `agent-NAME-KEY`, and one that another agent of the product has under that name is refused |
| `model` | `opus`, `sonnet`, `haiku`, `fable`, or a full name |
| `instructions`, `page` | The two texts, if Claude is not to draft them. Without a terminal they have to be given: `--draft` writes no file and prints all answers with both texts, to be read, corrected and given back |
| `runs_on` | The runner, as in the workflow's `runs-on`. Needed only if the product's agents use different ones |

| Event | Its list holds | The task names |
|---|---|---|
| `issues`, `pull_request_target`, `discussion` | [Types](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows), such as `opened` | Its number |
| `issue_comment` | Types, such as `created` | The number of the issue and the comment's id. A comment on a pull request is one too |
| `workflow_run` | Names of workflows | The run's id, once it has ended, however that was |

Any other event is refused. For what reaches `main`, name the workflow that runs then. With `pull_request`, for one, GitHub runs the copy of the workflow that the pull request brings, so whoever opened it could write what is started.

**For a program:** with `--json`, the standard output holds one JSON object, and all else goes to the error output: `agent`, the `answers` as they were used, the `files` in each checkout, the name of the `workflow`, the `accounts` and `keys` that the store has to have, its `tools`, what it could do with them (`reach`), and what is `left`. So a product can add what only it has, such as its list of keys. The questions are asked as before.

## Setting an agent up

First [`scripts/agent create`](#making-an-agent) writes the agent's files, and both repositories take them in. Then `scripts/agent setup` makes the agent's own GitHub app with you, one click after the other, and stores the app's key. Then it asks GitHub, the store of keys and Zulip whether all is what the agent's definition says. When all is, it tests the agent once, shows you its answer, and asks whether to turn its schedule on. You need Python 3.10 or later, git, openssl, a browser on the same machine, and `gh` signed in as you, the owner of the product's repository and of the organization `shokobo`. For keys in Google you need `gcloud`; if it is not signed in as you, the command opens Google's sign-in. The product's own set-up of the store has to be applied first: it makes the agent's accounts and a place for each key. The [agent's workflow](#running-an-agent) has to be on `main`. Run the command in a terminal, from a fresh copy:

```sh
d=$(mktemp -d) && gh api repos/shokobo/run-agent/tarball/main | tar -xz -C "$d" --strip-components=1
"$d"/scripts/agent setup helper --repository example/product
```

It reads `.agents/config.yml` from the product's `main`, and the definition from the marketplace at the version named there. Then it prints one list of all that the agent needs, "ok" or what is wrong, and says what it will do, where it will store the app's key, how long the test can take, and what of it is yours. After you press Enter it opens a page for each step:

| Page | You do |
|---|---|
| One from your own machine, which leads to GitHub's "Create GitHub App" | "Continue to GitHub". GitHub may ask for your passkey or password ("Confirm access"). Leave the name as it is, "Create GitHub App for shokobo" |
| "Install" | Check that only the product's repository is selected, "Approve & Install". If GitHub says "This App has changed since you last viewed it", open the same link again and click again |
| When the definition's rights have changed: the app's "Permissions & events", then its installation | Set what the terminal lists, save, then accept it |
| When the bot is an administrator, or not in a channel: Zulip's page for it | What the terminal says |

| It looks at | Right is | If not |
|---|---|---|
| The key of the GitHub app, `agent-<agent>-github-app` | The newest version is the app's key | The command stores it, once GitHub has accepted it as this agent's in the same run |
| Every other key: each of the definition's `secrets`, `zulip` for a `zulip_bot`, and each of `after.secrets`, which the list marks as never given to the agent | The newest version is enabled and not empty | It says where a new one is made, and the line that stores it from a file. You run that |
| The agent's accounts in the store | They are there, and not disabled | It says what to do, and stores nothing before they are there |
| The bot on Zulip, for a `zulip_bot` | Its key works, is a bot's, the bot is no administrator, and it is subscribed to every channel that the product's file names in a value `PRODUCT_ZULIP_…_CHANNEL`, written exactly like that | It opens the page and waits, or says how to store a new key |

Then, only if every line up to here is "ok":

| It | |
|---|---|
| Tests the agent | It starts the agent's workflow on `main`, without a `task`, as the schedule will. **This is a real run:** the agent does its daily work, and may write and file things, and its program for its output, if it has one, handles that for real, such as by a post in public. The command prints the run's link at once, waits for exactly that run, and shows the answer. The test has passed if the run is green and its answer is there and not empty. Otherwise it gives the [reason](#how-it-ended) and what to do |
| Asks "Turn the schedule on?" | Only a typed `yes` does it: the command adds the agent to `AGENTS_ON`, keeps every other name there, and reads it back. After any other answer the schedule stays off, and the next run of the command asks again |
| Destroys the app's keys that were replaced | Every older version of `agent-<agent>-github-app`, so that no run can fetch one, whatever you said about the schedule. Never the version that the test used, nor one that holds the same key. If one of them cannot be read, or the run did not say that it used the newest, none is destroyed. The list before you press Enter names them |

- **A test counts** only if the run says that it used the newest version of each of the agent's keys, those of its program for its output included, and it had the workflow file and the `.agents/config.yml` that `main` has now. For some minutes, seldom hours, after a key was stored, Google can still give out the one before it. An older commit of this action does not say which version it was, so its runs do not count: write a newer one into the workflow. Otherwise the next run of the command makes a new one. Once the schedule is on, the last daily run counts as a test too. A run that GitHub skipped never does.
- **That the schedule is on does not show that the agent runs by it.** GitHub can start a schedule many hours late, or not at all. So the command, with `--check` too, names the last run by the schedule since `AGENTS_ON` was last changed: when it was, how it ended, and its link. If there was none yet, it says so, and when to look again. Once a run that was due after that is more than 12 hours late, it says that one is missing, since when, and what to do. If it cannot know that the workflow file had the same times then, it says that first. It works out the times only of a schedule that is every day and in UTC. For any other it names the rule, and you compare. The exit code is 0 all the same.
- **"It is at work"** is said of the test once a runner has begun a job of it. Until then it waits.
- **Ctrl-C or a closed terminal does not end the test.** The same command finds the run again, by its number in `~/.config/<product>-agents/<agent>/test.json`, and starts no second one. It never starts one while another run of that workflow is going.
- **What others wrote stands apart.** The agent's answer, and what GitHub or a run says, is printed in short rows that begin with `  | `. Every other line is the command's own.
- **It never switches a schedule off.** If something is not right any more, it says so, and that the schedule stays on, or, if the workflow itself is not right, that `AGENTS_ON` still names the agent.

**You can stop at any time.** It says what to do next. Mostly that is to run the same command again: it goes on with what is missing. When all is right, it opens nothing and changes nothing. `--check` never opens or changes anything, and needs no terminal.

| Exit code | |
|---|---|
| 0 | All is right, and the schedule is on. The last lines say whether a run by it was seen, or is missing. Each line that says "ok" was asked in this run |
| 1 | Something is missing or differs, or the schedule is off |
| 2 | It stopped: by you, or because something could not be read or made |

After 1 and 2 it says what to do next.

- **The private key** is only in `~/.config/<product>-agents/<agent>/app.pem` (`$XDG_CONFIG_HOME` in place of `~/.config` if it is set), which only you can open. GitHub gives it out once. The app's client secret and webhook secret are thrown away. Beside the key, `app.json` holds the app's client id, which is public. On another machine the command prints the line that gets the key from the store.
- **An app belongs to one repository.** The command writes the repository's number into the app's description on GitHub, and refuses to use the app, or to store its key, for any other: another product may have the same word in `product` by mistake, or on purpose. A second product chooses another word. If a new repository takes the place of the old one, change the number in the description.
- **Look at the project before you press Enter.** The command names where it stores the app's key. It cannot know whether that is your product's own.
- **Nobody else on the machine can take the key on its way.** GitHub sends a one-time code for it to an address on your machine. If the command ends without the key, close GitHub's page. A small program that never had a key stays for a day and answers a late click on that page, so that no other program can. The command prints its number, and you can end it once the page is closed.
- **The app is public,** because the product's repository can belong to another account than `shokobo`. So anyone can see its name and rights, and install it on their own repositories. That gives them nothing of yours. The command passes over such installations.
- **Your `gh` login changes two things only:** it starts that one workflow, and sets that one variable. For the rest it only reads. Every other change on GitHub is a click of yours. It needs the scope `repo`, which `gh auth login` asks for.
- **Your login at the store of keys** reads the agent's keys, adds one, the app's, and destroys the versions that it replaced. A login that is not a person's is refused.
- **No key is shown or written to a file,** but for the app's own on this machine, and `gcloud` is told to keep none in its log files. A crash writes none to a disk either: the command and all that it starts are kept out of core dumps. Where the limit on them is 0 and cannot be raised to 1, and crashes go to a program, it refuses to start.
- **When it ends, all that it started ends too,** whatever ended it, but for the browser, that small program, and the test, which runs at GitHub. It says "Stopped" only after that. What a service had already received by then, it may still finish. Each call to a service ends after a set time and size, and then says "not read".
- **Zulip is only read,** with the bot's own key. The key goes only to the address in its `zuliprc`, over https, and no redirect is followed. No message is sent.
- **GitHub answers calls without a login 60 times an hour,** for all programs at your address together. The command makes a few, to see that the app is public. When the limit is reached, everything else still goes on, and it says when to run it again.
- **What GitHub's API does not show** is listed as "not read", with the page to look at.

## Tests

```sh
python3 -m unittest discover -s tests
```

They take up to an hour and a half, need no key, and use stand-ins for Google, GitHub and Zulip on the same machine. Those of the action need PyYAML and read `action.yml` as GitHub's runner does, as far as this action uses it. Those of the container need Docker and the internet: [what they do](scripts/run-container.md#tests). `-s tests/action`, `-s tests/create`, `-s tests/prepare` and `-s tests/setup` run without either. Those of `create` use the real `claude plugin validate` if `claude` is there, and also run the tests that it writes if `MARKETPLACE` names a checkout of `shokobo/agents`. One test compares the reader of `.agents/config.yml` with PyYAML and is skipped where that is missing.
