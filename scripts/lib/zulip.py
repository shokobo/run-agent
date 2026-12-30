"""An agent's bot on Zulip: whether it is what the agent needs. It only reads, with the bot's own key, and
sends that key nowhere but to the address that stands beside it.

The form of Zulip's answers is that of its API pages: https://zulip.com/api/get-own-user and
https://zulip.com/api/get-subscriptions. What is not in that form is never taken as right."""
import base64
import configparser
import re
import time

from common import Refused, call
from look import Check, Page, plain, quoted

# The values of the product's file that name a channel.
CHANNEL = re.compile(r"PRODUCT_ZULIP_(?:[A-Z0-9_]+_)?CHANNEL")
ADMINISTRATORS, ROLES = (100, 200), (100, 200, 300, 400, 600)
SITE = re.compile(r"https://[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*(:[0-9]{1,5})?/?")


class Unfit(Exception):
    """The key is not in the form of a zuliprc. Its text is safe to print."""


def read(zuliprc):
    """(address, what signs in there, the bot's own address), or Unfit."""
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(zuliprc.decode("utf-8"))
        api = parser["api"]
        email, key, site = api["email"], api["key"], api["site"]
    except (UnicodeDecodeError, configparser.Error, KeyError):  # their own text could repeat the key
        raise Unfit("what is stored is not a zuliprc: it needs [api] with email, key and site") from None
    if not SITE.fullmatch(site):
        raise Unfit("the site in its zuliprc is not an https address, so the key was not sent there")
    if not all(re.fullmatch(r"[!-~]+", value) for value in (email, key)) or ":" in email:
        raise Unfit("the email or the key in its zuliprc is empty, or holds a character that none can have")
    return site.rstrip("/"), "Basic " + base64.b64encode(f"{email}:{key}".encode()).decode(), email


class Bot:
    """`channels` are the product's values that name a channel; `new_key` says how a new key gets into the store."""

    def __init__(self, zuliprc, channels, new_key):
        self.channels, self.new_key, self.called = channels, new_key, "the bot"
        self.site = self.login = self.unfit = None
        try:
            self.site, self.login, email = read(zuliprc)
            self.called = plain(email)
        except Unfit as e:
            self.unfit = str(e)

    # --- What Zulip says

    def ask(self, what, path):
        answer = call(what, "GET", f"{self.site}/api/v1/{path}", headers={"Authorization": self.login})
        if answer.get("result") != "success":
            raise Refused(f"{what}: no usable answer")
        return answer

    def me(self):
        what = "Zulip, who the bot is"
        me = self.ask(what, "users/me")
        if type(me.get("user_id")) is not int or not isinstance(me.get("full_name"), str) or type(me.get("is_bot")) is not bool:
            raise Refused(f"{what}: no usable answer")
        return me

    def subscribed(self):
        what = "Zulip, the bot's channels"
        rows = self.ask(what, "users/me/subscriptions").get("subscriptions")
        if not isinstance(rows, list) or not all(isinstance(row, dict) and isinstance(row.get("name"), str) for row in rows):
            raise Refused(f"{what}: no usable answer")
        return [row["name"] for row in rows]

    # --- The checks

    def check(self, says, ask):
        """`ask` gives None, or what differs and either the page or the words that help."""
        try:
            found = ask()
        except Refused as e:
            when = f"after {time.strftime('%H:%M', time.localtime(e.until + 60))}" if e.until else "in a few minutes"
            return Check(says, (str(e),), None, f"Run the same command again {when}. What is done stays done.", asked=False, until=e.until)
        if found is None:
            return Check(says)
        differs, help_ = found
        differs = differs if isinstance(differs, tuple) else (differs,)
        return Check(says, differs, help_) if isinstance(help_, Page) else Check(says, differs, None, help_)

    def key(self):
        def ask():
            if self.unfit:
                return self.unfit, self.new_key
            try:
                self.me()
            except Refused as e:
                if e.status != 401:
                    raise
                return f"{self.site} does not accept the key", (
                    f"Look at the bot: {self.site}/#settings/your-bots (the gear > Settings > Bots). If it is deactivated, reactivate it there and run the "
                    f"same command again. If that does not help, it needs a new key. {self.new_key}")
            return None
        return self.check(f"the Zulip bot's key works{f' at {self.site}' if self.site else ''}", ask)

    def is_bot(self):
        def ask():
            return None if self.me()["is_bot"] else (
                f"it is the key of a person, {self.called}", f"Give the agent a bot of its own, and take this key out of use. {self.new_key}")
        return self.check("it is a bot's key, and not a person's", ask)

    def is_no_administrator(self):
        def ask():
            me = self.me()
            admin, owner, role = me.get("is_admin"), me.get("is_owner"), me.get("role")
            if type(admin) is not bool or type(owner) is not bool or type(role) is not int or role not in ROLES:
                raise Refused("Zulip, the bot's role: no usable answer")
            if not admin and not owner and role not in ADMINISTRATORS:
                return None
            return f"{self.called} is an {'owner' if owner else 'administrator'} of the organization", Page(
                f"{self.site}/#organization/bot-list-admin", "the gear > Organization settings > Bots",
                f"Find {self.called}, click \"Manage bot\", set \"User role\" to \"Member\", then \"Save changes\". Only an administrator can.")
        return self.check("the bot is no administrator", ask)

    def is_in(self, value, channel):
        """The name is compared as it is: the agent's own program looks the channel up by it."""
        def ask():
            if not channel.strip():
                return f"{value} names no channel", "Write the channel's name there, on main of the product. Then run the same command again."
            names = self.subscribed()
            if channel in names:
                return None
            alike = next((name for name in names if name.strip().casefold() == channel.strip().casefold()), None)
            if alike is not None:
                return (f"the channel that {value} names is not written like the one that the bot is in:", *quoted(f'"{alike}"')), (
                    f"Make the two names the same: {value} in the product's .agents/config.yml, or the channel's name on Zulip. "
                    "Then run the same command again.")
            rows = "\n".join(quoted(f'"{channel}"'))
            return f"{self.called} is not subscribed to the channel that {value} names", Page(
                f"{self.site}/#channels/all", "the gear > Channel settings > All",
                f"Select this channel, or create it with exactly this name:\n{rows}\n        Under \"Subscribers\", add {self.called}.")
        return self.check(f"the bot is subscribed to the channel that {value} names", ask)

    def checks(self):
        """What to ask once the key works, in the order in which a person corrects it."""
        return [self.is_bot, self.is_no_administrator,
                *(lambda value=value, channel=channel: self.is_in(value, channel) for value, channel in sorted(self.channels.items()))]

    def all(self):
        first = self.key()
        yield first
        if first.asked and first.differs:  # nothing else can be asked with it
            return
        for check in self.checks():
            yield check()


def channels(values):
    return {name: value for name, value in values.items() if CHANNEL.fullmatch(name)}
