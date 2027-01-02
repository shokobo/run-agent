"""The plugin's agent.json: what an agent is. The only place that reads it."""
import json
from typing import NamedTuple

from common import NAME, NO_PLUGIN, Stop
from identities import KINDS, check
from plugins import COMMON
from settings import check_fields, check_text, wrong

FILE = "agent.json"
IMAGE = "shokobo-agent"
RESULTS = ("github_workflow_artifact",)


def is_agent(name):
    # `<agent>-run` is the name of an agent's second account.
    return bool(NAME.fullmatch(name)) and len(name) <= 20 and not name.endswith("-run") and name != COMMON


def read_plugin(place, agent, folder, marketplace_key):
    """Writes the agent's plugin into `folder`, which is new, and gives its definition."""
    place.write_plugin(agent, folder)
    return read_place(place, agent, marketplace_key)


def read_place(place, agent, marketplace_key):
    """The definition in the agent's plugin, which has to be one that a run can get. It writes nothing."""
    files = place.plugin(agent)
    if FILE not in files:
        raise Stop(NO_PLUGIN, f"the plugin {agent} has no {FILE}")
    return read(place.content(files[FILE]), agent, marketplace_key)


class Definition(NamedTuple):
    identities: dict
    secrets: list
    result: str
    image: str
    files: bool  # whether it hands over files beside its answer


def read(data, agent, marketplace_key):
    """The definition of `agent`, or Stop. `marketplace_key` is the name of the key that is never given."""
    check(KINDS)

    def once(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError
        return dict(pairs)
    try:
        given = json.loads(data.decode("utf-8"), object_pairs_hook=once)
    except (ValueError, RecursionError):
        raise wrong(FILE, "not JSON, or a field is given twice") from None
    check_fields(FILE, given, ("id", "identities", "secrets", "result"), ("image", "files"))
    if given["id"] != agent:
        raise wrong(f"{FILE}, id", "it is not the name of the plugin's folder and of the agent asked for")
    if not isinstance(given["result"], str) or given["result"] not in RESULTS:
        raise wrong(f"{FILE}, result", "it must be " + " or ".join(RESULTS))
    image = check_text(f"{FILE}, image", given.get("image", IMAGE), NAME, "not the name of an image")

    if not isinstance(given.get("files", False), bool):
        raise wrong(f"{FILE}, files", "it must be true or false")

    identities = given["identities"]
    check_fields(f"{FILE}, identities", identities, (), KINDS)
    for kind, holds in identities.items():
        if not KINDS[kind].accepts(holds):
            raise wrong(f"{FILE}, identities.{kind}", f"it must be {KINDS[kind].says}")

    secrets = given["secrets"]
    if not isinstance(secrets, list) or not all(isinstance(s, str) and NAME.fullmatch(s) for s in secrets):
        raise wrong(f"{FILE}, secrets", "not a list of names")
    if len(set(secrets)) != len(secrets):
        raise wrong(f"{FILE}, secrets", "one is listed twice")
    for secret in secrets:
        if secret == marketplace_key or secret in [kind.secret for kind in KINDS.values()]:
            raise wrong(f"{FILE}, secrets", f"{secret} is not given this way: an identity brings its login, or only the action uses it")
    return Definition(identities, secrets, given["result"], image, given.get("files", False))
