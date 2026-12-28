# run-container

Runs one agent, once, in a container of its own. The container is the wall between that agent, the others and the machine.

```sh
scripts/run-container --task task --plugin plugins/common --plugin plugins/demo --agent demo:demo \
  --checkout checkout --keys keys --time-limit 1800 --out out
```

It needs Python 3.9, Docker on Linux (x86-64, cgroup v2), and `setfacl` if the checkout is closed to other users. It was tried on rootless Docker 25, with and without BuildKit.

## In

| | |
|---|---|
| `--task` | A file: what the agent is asked |
| `--plugin` | A folder with a Claude Code plugin, plain files only. Once for each; at least one |
| `--agent` | The plugins' agent to run as. Without it, a plain session |
| `--checkout` | The folder the agent starts in, read-only. If it is closed to other users, the agent's user alone gets the right to read it. One with a login in `.git/config` is refused: for `actions/checkout`, set `persist-credentials: false` |
| `--keys` | A folder in memory (tmpfs), your own, mode 0700, with one plain file for each key. `claude` is Claude's login: an API key, or else the token of `claude setup-token`. **The folder is deleted as soon as it is read** |
| `--values` | Optional. A folder with one file for each environment variable, named `PRODUCT_...` |
| `--time-limit` | Seconds, from the agent's start. Building the image does not count |
| `--memory`, `--processes` | Limits. All that the agent writes is in memory, so it counts too |
| `--image` | Optional. A folder with a Dockerfile that starts with `ARG BASE` and `FROM $BASE`; it is built on `shokobo-agent` |

The agent finds each key in `/run/agent/keys/<name>`, such as `github_app`, `gcp_service_account` and `zulip_bot`. Only `claude` is put to use here.

## Out

`answer.md` in the folder `--out`: the session's last message. Or `reason`: one of these on the first line, the detail below.

| Exit | Reason | When |
|---|---|---|
| 0 | | Answered |
| 10 | no key | `claude` is missing or empty, or Anthropic refused it |
| 11 | no plugin | None given, one is missing or broken, Claude Code did not load it, or none has the agent |
| 12 | usage limit | Anthropic refused for the plan's limit, a rate or the balance |
| 13 | time limit | The agent was still working |
| 14 | crash | Anything else, the machine's Docker, the image and the network included |
| 15 | ended without an answer | The last message was empty |
| 2 | (no file) | Called wrongly. Nothing was started, and the keys were not touched |
| 130, 143 | (no file) | Cancelled |

The log has no text of the agent's, only the names of the tools it uses and, on a failure, the last error, on one line.

## What holds

1. **The agent has no rights:** not root, no capability, `no-new-privileges`, Docker's seccomp profile, no Docker socket, limits on memory and processes. A Docker that cannot hold these limits is refused. Claude Code itself asks nothing before it uses a tool: the container is the wall.
2. **Nothing it writes reaches the disk.** The image and the checkout are read-only, the rest is memory that is never swapped, and a crash is not handed to the machine's crash handler. An image of your own with a `VOLUME` breaks this.
3. **Keys go in through a pipe.** They are in no argument, environment setting, image or log that Docker keeps. In `answer.md` and in the log, a key is replaced by its name.
4. **The network is closed before the agent's container is made.** A second container holds the network and refuses, in one step or not at all, every address that is not public, every address of this machine and all of IPv6. Names are asked through Docker's resolver. Nothing from outside can open a port of the agent.
5. **The end of the script is the end of the agent.** The second container stops when the script does, however that ends, and the agent's processes stop with it.
6. **Nothing is left** after success, a failure, the time limit or a cancel: no container, network, volume or key. A cancel takes about a second. Images stay.
7. **A run uses the image it built,** by the id that `docker build` returned. Docker's cache decides by the files' content whether there is anything to build.

## What does not

- **The agent can send out what it can read:** all public addresses are open to it, and so are names. It can also write a key in another form (encoded, or in parts), which is then not recognised in the answer.
- **A flaw in the kernel** is not stopped by a container.
- **A key that was given can be misused** as long as it is valid.
- **When the script is killed outright** (SIGKILL), its network stays, empty: `docker network ls --filter label=run-agent`.
- **The memory of the script and of Docker** holds the keys for a moment or for the run. Whether that may be swapped is the machine's setting.
- **A port that your router forwards** to this machine is at the router's public address, which this machine does not know as its own.
- **An address this machine gets during a run** is not closed if it is public.

## The image

`images/shokobo-agent/Dockerfile` holds Claude Code, the Zulip server, git, `gh`, `gcloud`, Node, `curl`, `jq` and `openssl`, each at a fixed version. It has no login and no plugin. To raise a version, change it together with its hash, and run the tests.

## Tests

```sh
python3 -m unittest discover -s tests/container -v
```

They take about six minutes, need no key, and run on the Docker that `docker` reaches. What they make is named `run-agent-...` and removed, but for three images. They open one connection each to this machine, its router, the metadata address and example.com.
