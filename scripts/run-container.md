# run-container

Runs one agent, once, in a container of its own. The container is the wall between that agent, the others and the machine.

```sh
scripts/run-container --task task --plugin plugins/common --plugin plugins/demo --agent demo:demo \
  --checkout checkout --keys keys --renew outside --time-limit 1800 --out out
```

It needs Python 3.9, Docker on Linux (x86-64, cgroup v2), and `setfacl` if the checkout is closed to other users. It was tried on rootless Docker 25, with and without BuildKit.

## In

| | |
|---|---|
| `--task` | A file: what the agent is asked |
| `--plugin` | A folder with a Claude Code plugin, plain files only. Once for each; at least one |
| `--agent` | The plugins' agent to run as. Without it, a plain session |
| `--checkout` | The folder the agent starts in, read-only. If it is closed to other users, the agent's user alone gets the right to read it. One with a login in `.git/config` is refused: for `actions/checkout`, set `persist-credentials: false` |
| `--keys` | A folder in memory (tmpfs), your own, mode 0700, with one plain file for each key. `claude` is Claude's login: an API key, or else the token of `claude setup-token`. **The folder is deleted as soon as it is read.** With `--renew` it stays until the run ends, with nothing in it but the logins that are renewed |
| `--renew` | Optional. The folder in memory that `prepare` filled to stay outside the container: [the logins are renewed from it](#logins-that-end). It needs Python 3.10 |
| `--values` | Optional. A folder with one file for each environment variable, named `PRODUCT_...` |
| `--time-limit` | Seconds, from the agent's start. Building the image does not count |
| `--memory`, `--processes` | Limits. All that the agent writes is in memory, so it counts too |
| `--image` | Optional. A folder with a Dockerfile that starts with `ARG BASE` and `FROM $BASE`; it is built on `shokobo-agent` |

The folders of `--keys` and `--renew` may not be inside anything that the agent is given (`--checkout`, `--plugin`, `--values`, `--task`, `--image`), nor around it, nor one inside the other. Links are followed. The script then starts nothing.

The agent finds each key in `/run/agent/keys/<name>`, such as `github_app`, `gcp_service_account` and `zulip_bot`. These are put to use for it:

| Key | Used by |
|---|---|
| `claude` | Claude Code |
| `github_app` | `gh`, and git for `https://github.com` only. It overrides a `GH_TOKEN` that the agent sets |
| `gcp_service_account` | `gcloud` |

`gh`, git and `gcloud` read the login each time they are called. Without one, each says so itself: "not logged into any GitHub hosts", "no login", "do not currently have an active account".

## Logins that end

The logins of GitHub and Google last an hour. With `--renew`, `scripts/renew` makes each again when half an hour is left, outside the container, and so for the login that reads the agent's keys, which is never in it. A command that the agent starts after that uses the new one. One that still runs goes on with the old one, until that ends.

```mermaid
flowchart LR
  subgraph outside["Outside the container"]
    folder["outside/<br/>the app's private key"] --> renew["scripts/renew"]
    renew -->|"a new login"| script["run-container"]
    script -->|"replaces the file"| logins["A folder in memory"]
  end
  renew <--> services["GitHub, Google"]
  subgraph container["The agent's container"]
    seen["/run/logins, read-only"] --> tools["gh, git, gcloud"]
  end
  logins -->|"mounted"| seen
```

- **Each login has at least 10 minutes left at any moment,** as long as GitHub and Google answer. The agent does not start with less, unless a renewal has failed.
- **A renewed login is as narrow as the first:** made and checked by the same code as in `prepare`, from what `prepare` wrote down. Neither the product's file nor the definition is read again, and no key that does not end is fetched again.
- **A renewal that fails is tried again** every minute, and so is one without an answer after 4 minutes. If a login ends before it worked, the run goes on, and the log says which one and why. It says so once each time that happens, and at most 20 times in a run, so the whole log has at most 25 lines.
- **Whoever calls the script gives it what `prepare` had:** in a GitHub job, `ACTIONS_ID_TOKEN_REQUEST_URL` and `ACTIONS_ID_TOKEN_REQUEST_TOKEN` in the environment. They do not reach the container.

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

**The log** is at most 25 lines, all of them the script's own words, or those of `renew` on why it failed. Nothing from inside the container is in it, so an agent cannot give a command to what reads the log, as GitHub's runner does. A log that nobody reads is not waited for.

**`reason`** has three lines at most: the reason, the script's detail, and after `It said:` up to 600 characters of the last error from inside, on that one line, with any sign but the plainest replaced by `?`.

**`answer.md`** is the agent's own text, unchanged but for keys. Do not print it to a log.

## What holds

1. **The agent has no rights:** not root, no capability, `no-new-privileges`, Docker's seccomp profile, no Docker socket, limits on memory and processes. A Docker that cannot hold these limits is refused. Claude Code itself asks nothing before it uses a tool: the container is the wall.
2. **Nothing it writes reaches the disk.** The image and the checkout are read-only, the rest is memory that is never swapped, and a crash is not handed to the machine's crash handler. An image of your own with a `VOLUME` breaks this.
3. **Keys go in through a pipe,** and logins that are renewed through a folder in memory. They are in no argument, environment setting, image or log that Docker keeps. In `answer.md` and `reason`, a secret that is recognised in a key file is replaced by the key's name, whether it was there from the start or came later, and so is any piece of it from 12 characters on. Recognised are:
   - a file of one line, from 8 characters on, that is not JSON: so the logins of Claude, GitHub and Google;
   - a value after a name that ends in `key`, `secret`, `token` or `password`, from 8 characters on and up to a space, quote or comma: so the key in a `.zuliprc`;
   - a private key in PEM form;
   - any run of 16 or more letters, digits and `+ / _ -` with a digit in it. A name or an address from a key file can be one, and is then missing from the answer.

   Nothing else is: not a password without a digit under another name, for example, or as one of two bare lines.
4. **The network is closed before the agent's container is made.** A second container holds the network and refuses the rest in one step or not at all. The agent reaches names, through Docker's resolver, and public IPv4 addresses. It does not reach:
   - any address that is not public, so also no provider's metadata address, and nothing over IPv6;
   - this machine, at any of its addresses, and what it stands on, also where those addresses are public: the networks that it has an address in, its routers and its name servers;
   - `168.63.129.16`, which looks public and is the host under a machine at Azure, so under GitHub's own runners.

   What a provider offers at an ordinary public address is as open as the rest of the internet. Nothing from outside can open a port of the agent.
5. **The end of the script is the end of the agent.** The second container stops when the script does, however that ends, and the agent's processes stop with it.
6. **Nothing is left** after success, a failure, the time limit or a cancel, also in the middle of a renewal: no process, container, network, volume or key. The folder given with `--renew` is the caller's to empty. A cancel takes about a second, also while the agent prints without end. Images stay.
7. **A run uses the image it built,** by the id that `docker build` returned. Docker's cache decides by the files' content whether there is anything to build.
8. **What the agent prints costs the script little.** It reads in small steps and keeps at most a few lines of 1 MB each. A last message in a longer line is not read: that is "ended without an answer".
9. **A crash of the script stores no key.** The script and the docker clients that it starts are kept out of core dumps, whatever the machine's settings. Where the limit on core dumps is 0 and cannot be raised to 1, and crashes go to a program, the script refuses to start: with 0, the kernel would still hand the memory over.
10. **An agent cannot disturb a renewal.** The logins that are renewed are files that only the outside can change: in the container their folder is mounted read-only. Each is replaced in one step, so a program reads the old one or the new one, whole. Nothing for it runs in the container, and nothing is read from there. An agent that removes its own link in `/run/agent/keys` harms only itself; `/run/logins/<name>` stays.
11. **What renews is out of reach:** the app's private key, the login that reads the agent's keys, GitHub's signed note and what a job asks for it with are in no file, environment or process that the container can see.

## What does not

- **The agent can send out what it can read:** all public addresses are open to it, and so are names. It can also write a key in another form (encoded, or in parts), which is then not recognised in the answer.
- **Building `--image` is not behind these walls.** Its `RUN` lines run as root in an ordinary build container, on Docker's normal network: they reach the internet, this machine and what is around it. They get no key. Give only a Dockerfile that you would run yourself, never one that an agent or a stranger can change.
- **A flaw in the kernel** is not stopped by a container.
- **A key that was given can be misused** as long as it is valid.
- **When the script is killed outright** (SIGKILL), its network stays, empty: `docker network ls --filter label=run-agent`. So does the folder of `--keys` with the logins that are renewed, which end within the hour.
- **"In memory" is not "never on a disk".** A machine that swaps can write the folders of `--keys` and `--renew` to its swap space. With `--renew` they hold, for the whole run, the app's private key, the login that reads the agent's keys and the logins that are renewed. The script checks only that both are in memory. What keeps them off the disk is a machine without swap, a tmpfs mounted with `noswap` (Linux 6.4), or a ramfs. Where none of these holds, whoever can read the swap space can find them there, also later.
- **The memory of the script and of Docker** holds the keys for a moment or for the run. Whether that may be swapped, and what a crash of Docker's own service stores, are the machine's settings.
- **A port that your router forwards** to this machine is at the router's public address, which this machine does not know as its own.
- **An address this machine gets during a run** is not closed if it is public.

## The image

`images/shokobo-agent/Dockerfile` holds Claude Code, the Zulip server, git, `gh`, `gcloud`, Node, `curl`, `jq` and `openssl`, each at a fixed version. It has no login and no plugin. To raise a version, change it together with its hash, and run the tests.

## Tests

```sh
python3 -m unittest discover -s tests/container -v
```

They take 15 to 30 minutes, need no key, and run on the Docker that `docker` reaches. What they make is named `run-agent-...` and removed, but for three images. They open one connection each to this machine, its router, the metadata address and example.com.
