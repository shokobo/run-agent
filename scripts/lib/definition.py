"""The plugin's agent.json: what an agent is. The only place that reads it."""
import json
from typing import NamedTuple

import after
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
    try:
        data = (folder / FILE).read_bytes()
    except OSError:
        raise Stop(NO_PLUGIN, f"the plugin {agent} has no {FILE}") from None
    wants = read(data, agent, marketplace_key)
    if wants.after is not None and not (folder / after.PROGRAM).is_file():
        raise Stop(NO_PLUGIN, f"the plugin {agent} has no {after.PROGRAM}, which its {FILE} asks for")
    return wants


class Definition(NamedTuple):
    identities: dict
    secrets: list
    result: str
    image: str
    files: bool = False  # whether it hands over files beside its answer
    after: list | None = None  # the keys of its program that handles its output; None if it has none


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
    check_fields(FILE, given, ("id", "identities", "secrets", "result"), ("image", "files", "after"))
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

    secrets = read_secrets(f"{FILE}, secrets", given["secrets"], marketplace_key)
    its_program = None
    if "after" in given:
        check_fields(f"{FILE}, after", given["after"], ("secrets",))
        its_program = read_secrets(f"{FILE}, after.secrets", given["after"]["secrets"], marketplace_key)
        for secret in its_program:
            if secret in secrets:
                raise wrong(f"{FILE}, after.secrets", f"{secret} is in secrets too, so the agent would get it")
    return Definition(identities, secrets, given["result"], image, given.get("files", False), its_program)


def read_secrets(where, secrets, marketplace_key):
    if not isinstance(secrets, list) or not all(isinstance(s, str) and NAME.fullmatch(s) for s in secrets):
        raise wrong(where, "not a list of names")
    if len(set(secrets)) != len(secrets):
        raise wrong(where, "one is listed twice")
    for secret in secrets:
        if secret == marketplace_key or secret in [kind.secret for kind in KINDS.values()]:
            raise wrong(where, f"{secret} is not given this way: an identity brings its login, or only the action uses it")
    return secrets
