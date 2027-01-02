"""An agent's own program that handles its output after the run. `prepare` keeps it, as it was read from its
commit, outside the container; `action/handle` starts it once the container is gone."""
import json
import shutil

PROGRAM = "after/main.py"  # in the agent's plugin
FOLDER, PLAN = "program", "plan"


def keep(plugin, outside, config, agent, secrets):
    """The program, and what starting it needs: names and the product's plain values, no key. So nothing is
    read again after the agent was at work."""
    folder = outside / FOLDER
    folder.mkdir()
    shutil.copytree(plugin / "after", folder / "after")
    (folder / PLAN).write_text(json.dumps({"agent": agent, "store": config.store, "store_settings": config.store_settings,
                                           "secrets": secrets, "values": config.values}), encoding="utf-8")


def read_plan(folder):
    return json.loads((folder / PLAN).read_bytes())
