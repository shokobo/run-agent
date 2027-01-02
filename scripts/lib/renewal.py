"""What a run's logins are made from again when they end. `prepare` writes it down once, in the folder
that stays outside the container, so that a renewal asks for what the first login was and reads neither
the product's file nor the agent's definition again."""
import json
import time

from common import LIFETIME, NO_KEY, Stop
from for_person import PersonsStore
from identities import KINDS, Run, bring
from keys import Store, refuse_unfit

FILE = "renew"
STORE = "store"  # the login that reads the agent's keys, which stays outside


def write_plan(outside, began, config, run, agent, identities, person=False):
    (outside / FILE).write_text(json.dumps({
        "ends": began + LIFETIME, "agent": agent, "store": config.store, "store_settings": config.store_settings,
        **({"person": True} if person else {}), "github_app": run.app, "repository": run.repository, "owner": run.owner,
        "identities": {name: holds for name, holds in identities.items() if not KINDS[name].given}}))


def read_plan(outside):
    try:
        return json.loads((outside / FILE).read_bytes())
    except (OSError, ValueError):
        raise Stop(NO_KEY, "the folder outside does not say how to renew, as `prepare` leaves it") from None


def names(outside):
    """When the logins that `prepare` made end, and which there are: for the container, and not."""
    plan = read_plan(outside)
    return {"ends": plan["ends"], "container": sorted(plan["identities"]), "outside": [] if "person" in plan else [STORE]}


def renew(name, outside):
    """A new login in place of `name`, and when it ends. The one that stays outside is only stored there."""
    plan, ends = read_plan(outside), time.time() + LIFETIME
    store = Store(plan["store"], plan["store_settings"], plan["agent"], outside)
    if "person" in plan:  # the store is asked with their login each time, and GitHub with the app's key alone
        store = PersonsStore(plan["store"], plan["store_settings"], plan["agent"], outside, plan["repository"])
    elif name == STORE:
        store.login()
        return {"ends": ends}
    if name not in plan["identities"]:
        raise Stop(NO_KEY, "this run has no such login to renew")
    run = Run(store.login, plan["github_app"], plan["repository"], plan["owner"], outside)
    login = bring(name, plan["identities"][name], run)
    refuse_unfit(name, login, outside)
    return {"ends": ends, "login": login.decode()}
