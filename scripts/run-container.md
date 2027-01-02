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
| `--files` | Optional. An empty folder, not that of `--out`: [the files that the agent hands over](#the-files-that-it-hands-over) are written there. Without it the agent can hand over none |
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

`answer.md` in the folder `--out`: the session's last message. Or `reason`: one of these on the first line, the detail below. After "unsaved work" there are both. With `--files`, [the files that the agent hands over](#the-files-that-it-hands-over) are in that folder, only beside an answer with exit code 0.

| Exit | Reason | When |
|---|---|---|
| 0 | | Answered |
| 10 | no key | `claude` is missing or empty, or Anthropic refused it |
| 11 | no plugin | None given, one is missing or broken, Claude Code did not load it, or none has the agent |
| 12 | usage limit | Anthropic refused for the plan's limit, a rate or the balance |
| 13 | time limit | The agent was still working |
| 14 | crash | Anything else, the machine's Docker, the image and the network included |
| 15 | ended without an answer | The last message was empty |
| 16 | unsaved work | Answered, but [work of the agent is lost](#the-look-for-unsaved-work), or it could not be looked at whether it is. Also when the files that it hands over were refused |
| 2 | (no file) | Called wrongly. Nothing was started, and the keys were not touched |
| 130, 143 | (no file) | Cancelled. During the look for unsaved work: both files, with "unsaved work" |

**The log** is at most 25 lines, all of them the script's own words, or those of `renew` on why it failed. Nothing from inside the container is in it, so an agent cannot give a command to what reads the log, as GitHub's runner does. A log that nobody reads is not waited for.

**`reason`** has three lines at most: the reason, the script's detail, and after `It said:` up to 600 characters of the last error from inside, on that one line, with any sign but the plainest replaced by `?`.

**`answer.md`** is the agent's own text, unchanged but for keys. Do not print it to a log.

## The look for unsaved work

All that the agent wrote is gone with its container, but for its answer and [the files that it hands over](#the-files-that-it-hands-over). So `start-agent` waits for Claude Code to end. If its exit code is 0, `start-agent` ends whatever the agent has left running and starts `find-unsaved`, in the container, as the agent's user and behind the same walls.

- **Where:** every folder that the agent can write to, at any depth. Links are not followed.
- **What a clone is:** a folder with files whose `.git` has what git needs to call it a repository (a `HEAD` with a branch or commit, `objects` and `refs`), or a worktree of a repository. An empty `.git`, a marker file, a bare repository and pieces of a repository are none, and say nothing.
- **Which clones:** those of the product's repository. That is one with a remote at the same address as a remote of `--checkout`, in any form of address, or one without a remote on another machine that has the commit that was checked out. If `--checkout` names no remote, every clone counts.
- **Files:** those that `git status` shows as changed or new. Ignored ones do not count, nor does a file that is exactly as git itself writes it. One that was moved counts as two. Missing files count, unless more are missing than there: such a clone was made without its files, or with a few of them. So an agent that deletes more than half of all files, and does not commit that, is not found out.
- **Commits:** those on a `HEAD`, a branch or a stash that no remote branch in the clone has, and that nothing holds which the remote lists: its branches, tags and pull requests, as they are at that moment. The remote is asked only if there are any. Then git may load the history of what is listed, without files, into the clone. Without an answer in 20 seconds, what is known by then counts. GitHub keeps a pull request's commits after its branch was merged in another form and deleted. What the remote lists no more, such as a branch that was deleted without a pull request, counts as lost.
- **How long:** 60 seconds at most, and within `--time-limit`.
- **If the agent stops all programs of its user,** `start-agent` is one of them. Once there is a result, `run-container` tells it to go on, every 2 seconds.
- **What comes out:** the two numbers. If a clone of the product, or one of which it cannot be told whose it is, cannot be read, or the look takes too long, that is "unsaved work" as well, and the detail says that it could not be looked at. A closed folder in such a clone is enough, unless git ignores it. One elsewhere is no reason.
- **What is not found:** work in a clone that was deleted, or broken so that it is none any more, such as one without its `HEAD`. Work in a bare repository that no worktree belongs to. A clone whose folder, or one around it, the agent closed. Files in a worktree that stands inside a `.git` folder; its commits count. A clone whose settings say that it is bare (`core.bare`), although it has files. Work that an agent hides.

A run that failed for another reason keeps that one, and nothing is looked for.

## The files that it hands over

With `--files`, the agent finds the empty folder `/run/agent/files`, in memory like all that it writes. After the look for unsaved work, when all its programs have ended, `start-agent` starts `hand-over`. That prints the files, names and contents in base64, in one line. `run-container` reads the line, checks it, and writes the files to the folder of `--files` once the containers are gone.

- **When:** only if the run ends with exit code 0. After any other end the folder of `--files` is empty.
- **What is refused:** more than 10 files, or more than 500,000 bytes together, which is what fits into a line of 1 MB in base64. Anything that is not a plain file, or a link in place of the folder. A name that is not 1 to 100 letters, digits and `. _ -`, beginning with a letter or digit, or that differs from another in capitals only. A file that cannot be read within 10 seconds for all. A name or a file with a key in it, recognised as in `answer.md`.
- **Then** no file is written, the reason is "unsaved work", and the detail says which rule it was. The answer is kept. If work is lost too, the detail says only that.
- **What they are afterwards:** plain files with mode 0600. An agent that removed the folder hands over nothing, as one that left it empty.
- **Whose word it is:** the agent's. `hand-over` runs as the agent's user, so nothing it says is trusted, and each rule but that on links and other kinds is checked again outside, where a name and a content are all that can arrive. What is in the files nobody checks but for keys.

## What holds

1. **The agent has no rights:** not root, no capability, `no-new-privileges`, Docker's seccomp profile, no Docker socket, limits on memory and processes. A Docker that cannot hold these limits is refused. Claude Code itself asks nothing before it uses a tool: the container is the wall.
2. **Nothing it writes reaches the disk.** The image and the checkout are read-only, the rest is memory that is never swapped, and a crash is not handed to the machine's crash handler. What leaves the container, the answer and the files that it hands over, goes where the caller of the script says. An image of your own with a `VOLUME` breaks this.
3. **Keys go in through a pipe,** and logins that are renewed through a folder in memory. They are in no argument, environment setting, image or log that Docker keeps. In `answer.md` and `reason`, a secret that is recognised in a key file is replaced by the key's name, whether it was there from the start or came later, and so is any piece of it from 12 characters on. A file that the agent hands over is not changed but refused if it holds one. Recognised are:
   - a file of one line, from 8 characters on, that is not JSON: so the logins of Claude, GitHub and Google;
   - a value after a name that ends in `key`, `secret`, `token` or `password`, from 8 characters on and up to a space, quote or comma: so the key in a `.zuliprc`;
   - a private key in PEM form;
   - any run of 16 or more letters, digits and `+ / _ -` with a digit in it. A name or an address from a key file can be one, and is then missing from the answer, or has a file refused.

   Nothing else is: not a password without a digit under another name, for example, or as one of two bare lines.
4. **The network is closed before the agent's container is made.** A second container holds the network and refuses the rest in one step or not at all. The agent reaches names, through Docker's resolver, and public IPv4 addresses. It does not reach:
   - any address that is not public, so also no provider's metadata address, and nothing over IPv6;
   - this machine, at any of its addresses, and what it stands on, also where those addresses are public: the networks that it has an address in, its routers and its name servers;
   - `168.63.129.16`, which looks public and is the host under a machine at Azure, so under GitHub's own runners.

   What a provider offers at an ordinary public address is as open as the rest of the internet. Nothing from outside can open a port of the agent.
5. **The end of the script is the end of the agent.** The second container stops when the script does, however that ends, and the agent's processes stop with it.
6. **Nothing is left** after success, a failure, the time limit or a cancel, also in the middle of a renewal: no process, container, network, volume or key. The folder given with `--renew` is the caller's to empty. A cancel takes about a second, also while the agent prints without end. Images stay.
7. **A run uses the image it built,** by the id that `docker build` returned. Docker's cache decides by the files' content whether there is anything to build.
8. **What the agent prints costs the script little.** It reads in small steps and keeps at most a few lines of 1 MB each, the one with the files among them. A last message in a longer line is not read: that is "ended without an answer".
9. **A crash of the script stores no key.** The script and the docker clients that it starts are kept out of core dumps, whatever the machine's settings. Where the limit on core dumps is 0 and cannot be raised to 1, and crashes go to a program, the script refuses to start: with 0, the kernel would still hand the memory over.
10. **An agent cannot disturb a renewal.** The logins that are renewed are files that only the outside can change: in the container their folder is mounted read-only. Each is replaced in one step, so a program reads the old one or the new one, whole. Nothing for it runs in the container, and nothing is read from there. An agent that removes its own link in `/run/agent/keys` harms only itself; `/run/logins/<name>` stays.
11. **What renews is out of reach:** the app's private key, the login that reads the agent's keys, GitHub's signed note and what a job asks for it with are in no file, environment or process that the container can see.
12. **What the agent prints or leaves running does not hide unsaved work.** The result of the look is the last line from the container, written after all other processes of the agent's user were killed: once before the look and once after it, as git runs programs that a clone's settings name. If that line is missing, or is anything but two numbers, it could not be looked at. Nothing of a clone leaves the container but these numbers.
13. **Files come out as data.** No folder outside is open to the agent: the files come through the same pipe as the answer, and the script itself writes them, under names of plain letters, as files that did not exist before and that nobody can execute. Without `--files`, such a line is not looked at.

## What does not

- **The agent can send out what it can read:** all public addresses are open to it, and so are names. It can also write a key in another form (encoded, or in parts), which is then not recognised in the answer or in a file that it hands over.
- **Building `--image` is not behind these walls.** Its `RUN` lines run as root in an ordinary build container, on Docker's normal network: they reach the internet, this machine and what is around it. They get no key. Give only a Dockerfile that you would run yourself, never one that an agent or a stranger can change.
- **The look for unsaved work finds what was forgotten, not what an agent hides.** It has the agent's own rights. An agent can delete its clone, have git ignore a file, or note a push that never was. On a machine that lets a process change another one of the same user (`kernel.yama.ptrace_scope` 0), it can also change `start-agent` itself. Commits that only git's own log of the clone still has, and ignored files, are not counted.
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
