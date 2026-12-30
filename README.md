# Run agent

A GitHub action that starts one agent in a container, and the images it runs in. It works for any product: the workflow that calls it, the facts an agent needs and every key stay with the product.

`main` changes only when the owner merges a pull request. Issues are switched off, and pull requests are open to collaborators only.

**State:** `scripts/prepare` makes a run ready: logins, keys and plugins. `scripts/run-container` runs the agent and keeps its logins alive. `scripts/agent setup` makes an agent's GitHub app. The action itself is not here yet.

## Preparing a run

```sh
AGENT_TASK="Daily check" scripts/prepare --agent helper --config .agents/config.yml \
  --container "$MEMORY/container" --outside "$MEMORY/outside" --caller $$ --github-app Iv1.example
```

It needs Python 3.10 or later, git and openssl, and a GitHub Actions job with `permissions: id-token: write`. Give it two folders in memory, new or empty, neither inside the other. `--caller` is the process whose end ends the run, `$$` in a shell. `--github-app` is the client id of the agent's own GitHub app, for an agent that has one. The app must be installed on the repository, by its owner: another installation is never used. `--repository` and `--owner-id`, the owner's number, are the job's own unless given.

```mermaid
flowchart LR
  config["The product's<br/>.agents/config.yml"] --> prepare["scripts/prepare"]
  market["The marketplace<br/>of plugins"] -->|"common, the agent's plugin"| prepare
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
| `login` | The login that reads the agent's keys |
| `github-app` | The private key of the agent's GitHub app |
| `renew` | What the logins that end are made from again: names and rights, no secret |

GitHub's signed note about the run, which opens the first login, is only passed on in memory. The key that reads a private marketplace is in neither folder.

Then [`scripts/run-container`](scripts/run-container.md) runs the agent with what is in `container/`. Given `outside/` with `--renew`, it has the logins that last an hour renewed for as long as the agent works. `scripts/renew` does that, outside the container; its first lines say how it is called.

Everything written can be opened by the caller only. On success it prints `image=`, `result=` and `marketplace=` (the commit it read), one a line. Otherwise it exits with 1, prints one reason, and explains it in one line on the error output. A cancelled run gives no reason.

| | |
|---|---|
| `reason=no plugin` | What was asked for cannot be used: the command line, the agent's name, the product's file, the marketplace, a plugin or its `agent.json` |
| `reason=no key` | What was asked for was not given: a login or a key |

**However it ends before it has printed its success, nothing more is fetched, both folders are empty again, and nothing that it started runs on.** That holds for a failure, for a signal to `prepare` or to any process above it, such as the step's shell when GitHub cancels a run, for a caller that is gone before `prepare` has begun, and for more signals during the clean-up. It ends too when one of its own processes is killed. Two limits:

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
- **`product`** begins the names of what belongs to this product's agents, such as the GitHub app `example-helper`. Lower-case words of letters and digits, joined by single hyphens; at most 13 characters. Choose it once: another name means new apps.
- **`agents`** is the version of the marketplace, `shokobo/agents`.
- **`agents_key`** names a key with the right to read the marketplace's contents and no other right. It cannot be a key that an agent gets, or one of an identity.
- **`values`** are what an agent's plugin takes from the product, and never secret. A name starts with `PRODUCT_`, so that a value cannot replace a setting of a program in the container. The plugin's text says which it uses.
- **The form** is a small part of YAML: fields by indentation or in `{ }`, and text on one line, quoted if it holds `: ` or ` #`. There are no lists. Every value is text.
- **Whoever can change this file on the product's main branch** chooses the store and the version. Protect it like the workflow.

## An agent's definition, `agent.json`

In `plugins/<agent>/` of the marketplace, beside `.claude-plugin/plugin.json`:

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

All but `image` are required, and `identities` and `secrets` may be empty. An unknown field, identity or result stops the run. So does a private key in the form in which GitHub gives out an app's, under whatever name it would go into the container.

### Identities

| | It holds | The container gets |
|---|---|---|
| `github_app` | The rights, at least one, each `read` or `write`, as [GitHub names them](https://docs.github.com/en/rest/apps/apps#create-an-installation-access-token-for-an-app) | A login for an hour: the one repository, these rights and no others. A login that GitHub made wider is ended and not used |
| `gcp_service_account` | `{}`. Its rights are set in Google Cloud | A login for an hour as the service account `agent-<id>-run` |
| `zulip_bot` | `{}`. Its rights are set in Zulip | The bot's `zuliprc` file, from the key `zulip` |

Another system is one more entry in `scripts/lib/identities.py`. It declares the one key it needs, if any, and whether that key goes into the container. Every run checks the entries. A login made with a key that stays outside, or with none, has to last an hour: it is renewed. One that is itself the key is not.

A link in a plugin may lead only to files in the marketplace's `skills/`.

## Keys in the store

A key is called `agent-<agent>-<key>`, such as `agent-helper-claude`. The private key of the agent's GitHub app is `agent-<agent>-github-app`. The store decides who reads what: `prepare` relies on it to refuse every agent but the one whose workflow is running.

**Google** (`kind: gcp`): the keys are in Secret Manager in `project`. The workload identity `provider` accepts GitHub's note and lets the workflow of an agent act as the service account `agent-<agent>`. That one may read the agent's keys, and make logins for `agent-<agent>-run`, the agent's identity `gcp_service_account`.

**Another store** is one more program in `scripts/stores/`, named like its `kind`:

| Call | It |
|---|---|
| `login` | Signs in as the agent and keeps that login in the folder `STORE_FOLDER` |
| `login <identity>` | Does the same and prints a login for the agent's own work in that system. An identity it does not know is a failure |
| `read <name>` | Prints the key, and nothing else |

Both logins last an hour, and are asked for again while the agent works. `login` replaces the one in the folder in one step. The program finds the agent's name in `STORE_AGENT`, the other fields of `store` as JSON in `STORE_SETTINGS`, and GitHub's `ACTIONS_ID_TOKEN_REQUEST_URL` and `ACTIONS_ID_TOKEN_REQUEST_TOKEN`. If it fails, it exits with 1 and says why in one line on the error output, without a secret: that line is shown. It leaves no process behind, and starts none in a session of its own.

## Setting an agent up

`scripts/agent setup` makes the agent's own GitHub app with you, one click after the other, and then asks GitHub whether the app is what the agent's definition says. You need Python 3.10 or later, git, openssl, a browser on the same machine, and `gh` signed in as you, the owner of the product's repository and of the organization `shokobo`. Run it in a terminal, from a fresh copy:

```sh
d=$(mktemp -d) && gh api repos/shokobo/run-agent/tarball/main | tar -xz -C "$d" --strip-components=1
"$d"/scripts/agent setup helper --repository example/product
```

It reads `.agents/config.yml` from the product's `main`, and the definition from the marketplace at the version named there. Then it lists what is missing, and opens a page for each step:

| Page | You do |
|---|---|
| One from your own machine, which leads to GitHub's "Create GitHub App" | "Continue to GitHub". GitHub may ask for your passkey or password ("Confirm access"). Leave the name as it is, "Create GitHub App for shokobo" |
| "Install" | Check that only the product's repository is selected, "Approve & Install" |
| When the definition's rights have changed: the app's "Permissions & events", then its installation | Set what the terminal lists, save, then accept it |

**You can stop at any time.** It says what to do next. Mostly that is to run the same command again: it goes on with what is missing. When all is right, it opens nothing and changes nothing. `--check` never opens or changes anything, and needs no terminal.

| Exit code | |
|---|---|
| 0 | GitHub is ready. Each line that says "ok" was asked of GitHub in this run |
| 1 | Something is missing or differs |
| 2 | It stopped: by you, or because something could not be read or made |

After 1 and 2 it says what to do next.

- **The private key** is only in `~/.config/<product>-agents/<agent>/app.pem` (`$XDG_CONFIG_HOME` in place of `~/.config` if it is set), which only you can open. GitHub gives it out once. The app's client secret and webhook secret are thrown away. Beside the key, `app.json` holds the app's client id, which is public. Copy both when you move to another machine.
- **Nobody else on the machine can take the key on its way.** GitHub sends a one-time code for it to an address on your machine. If the command ends without the key, close GitHub's page. A small process stays for a day and answers a late click on that page, so that no other program can. The command prints its number, and you can end it once the page is closed.
- **The app is public,** because the product's repository can belong to another account than `shokobo`. So anyone can see its name and rights, and install it on their own repositories. That gives them nothing of yours. The command passes over such installations.
- **Your `gh` login only reads.** Every change is a click of yours.
- **GitHub answers calls without a login 60 times an hour,** for all programs at your address together. The command makes a few, to see that the app is public. When the limit is reached, everything else still goes on, and it says when to run it again.
- **What GitHub's API does not show** is listed as "not read", with the page to look at.

It does not yet store the agent's keys, test it or start its schedule.

## Tests

```sh
python3 -m unittest discover -s tests
```

They take 20 to 40 minutes, need no key, and use stand-ins for Google and GitHub on the same machine. Those of the container need Docker and the internet: [what they do](scripts/run-container.md#tests). `-s tests/prepare` and `-s tests/setup` run without either. One test compares the reader of `.agents/config.yml` with PyYAML and is skipped where that is missing.
