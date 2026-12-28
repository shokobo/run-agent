# Run agent

A GitHub action that starts one agent in a container, and the images it runs in. It works for any product: the workflow that calls it, the facts an agent needs and every key stay with the product.

`main` changes only when the owner merges a pull request. Issues are switched off, and pull requests are open to collaborators only.

**State:** `scripts/prepare` makes a run ready: logins, keys and plugins. The action itself is not here yet.

## Preparing a run

```sh
AGENT_TASK="Daily check" scripts/prepare --agent helper --config .agents/config.yml \
  --container "$MEMORY/container" --outside "$MEMORY/outside"
```

It needs Python 3.10 or later, git and openssl, and a GitHub Actions job with `permissions: id-token: write`. Give it two folders in memory, new or empty, neither inside the other. `--repository` is the job's own unless given.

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
| `keys/<name>` | Each key that `agent.json` lists, byte for byte as the store has it |
| `keys/github` | A GitHub login for an hour: the one repository, with the rights in `agent.json` and no others. A login that GitHub made wider is ended and not used |
| `keys/cloud` | A login for an hour as `agent-<name>-run`, the account for the agent's own work, if the product gives it one |
| `plugins/common/`, `plugins/<agent>/` | The plugins, as plain files. A link to a shared skill is replaced by the skill |
| `values/<NAME>` | Each plain value that the product sets for this agent |
| `task` | The task, if there is one |

| `outside/`, never for the container | |
|---|---|
| `login` | The login of `agent-<name>`, which reads the keys |
| `github-app` | The private key of the agent's GitHub app |

GitHub's signed note about the run, which opens the first login, is only passed on in memory. The key that reads a private marketplace is in neither folder.

Everything written can be opened by the caller only. On success it prints `image=`, `answer=` and `marketplace=` (the commit it read), one a line. Otherwise both folders are empty again, it exits with 1, prints one reason, and explains it in one line on the error output:

| | |
|---|---|
| `reason=no plugin` | What was asked for cannot be used: the agent's name, the product's file, the marketplace, a plugin or its `agent.json` |
| `reason=no key` | What was asked for was not given: a login or a key |

**Files are data.** Whatever is not in the forms below stops the run. No key or login is in an argument, in the output or in a message.

## The product's file, `.agents/config.yml`

```yaml
agents: main                 # the version of the marketplace: main, or a tag such as v3
agents_key: marketplace      # only if the marketplace is private: the key that reads it
store: { kind: gcp, project: example-agents, provider: "projects/123/locations/global/workloadIdentityPools/agents/providers/github" }
settings:                    # for each agent, only what it needs
  helper:
    github_app: Iv1.example  # the client id of its GitHub app
    cloud_login: true        # it gets a login as agent-helper-run
    values:
      PRODUCT_CHANNEL: "team updates"
```

- `agents` and `store` are required. An unknown field stops the run.
- **`agents`** is the version of the marketplace, `shokobo/agents`.
- **`agents_key`** names a key with the right to read the marketplace's contents and no other right.
- **`values`** are what an agent's plugin takes from the product, and never secret. A name starts with `PRODUCT_`, so that a value cannot replace a setting of a program in the container. The plugin's text says which it uses.
- **The form** is a small part of YAML: fields by indentation or in `{ }`, and text on one line, quoted if it holds `: ` or ` #`. There are no lists. Every value is text.
- **Whoever can change this file on the product's main branch** chooses the store and the version. Protect it like the workflow.

## The plugin's file, `agent.json`

In `plugins/<agent>/` of the marketplace, beside `.claude-plugin/plugin.json`:

```json
{ "image": "base", "keys": ["claude", "chat"], "github": { "issues": "write", "contents": "read" }, "answer": "artifact" }
```

| Field | |
|---|---|
| `image` | The name of the image it runs in |
| `keys` | The names of the keys that go into its container. Never `github-app`, the key in `agents_key`, or `github` and `cloud`, which are the logins' names |
| `github` | The rights of its GitHub login, each `read` or `write`, as [GitHub names them](https://docs.github.com/en/rest/apps/apps#create-an-installation-access-token-for-an-app). Leave it out for an agent without a GitHub login |
| `answer` | What becomes of its answer. Only `artifact` for now |

All but `github` are required, and there are no others. Names of agents, keys and images are lower-case words of letters and digits, joined by single hyphens. An agent's name has at most 20 characters and does not end in `-run`.

A link in a plugin may lead only to files in the marketplace's `skills/`.

## Keys in the store

A key is called `agent-<agent>-<key>`, such as `agent-helper-claude`. The private key of the agent's GitHub app is `agent-<agent>-github-app`. The store decides who reads what: `prepare` relies on it to refuse every agent but the one whose workflow is running.

**Google** (`kind: gcp`): the keys are in Secret Manager in `project`. The workload identity `provider` accepts GitHub's note and lets the workflow of an agent act as the service account `agent-<agent>`. That one may read the agent's keys, and make logins for `agent-<agent>-run` if there is one.

**Another store** is one more program in `scripts/stores/`, named like its `kind`:

| Call | It |
|---|---|
| `login` | Signs in as the agent and keeps that login in the folder `STORE_FOLDER` |
| `login --cloud` | Does the same and prints a login for the agent's own work |
| `read <name>` | Prints the key, and nothing else |

It finds the agent's name in `STORE_AGENT`, the other fields of `store` as JSON in `STORE_SETTINGS`, and GitHub's `ACTIONS_ID_TOKEN_REQUEST_URL` and `ACTIONS_ID_TOKEN_REQUEST_TOKEN`. If it fails, it exits with 1 and says why in one line on the error output, without a secret: that line is shown.

## Tests

```sh
python3 -m unittest discover -s tests/prepare
```

They take a minute or two, use stand-ins for Google and GitHub on the same machine, and need no key and no network. One test compares the reader of `.agents/config.yml` with PyYAML and is skipped where that is missing.
