"""The email that says somebody used their access, and the rules for when it is worth sending.

Stefan, 1 December 2026: *"is it complicated to sent an email to myself when a customer user logs
in?"* — and then, looking at the welcome email the application had sent Raj Ratnam at Sheela Foam
that same morning: *"add initial sign in which when someone gets the new pw"*.

That is the event this exists for. A password is handed over in a message and then nothing happens
for a day, or a week, or never, and until now there was no way to know which. The first time a new
user actually gets in is the moment an account stops being a plan.

THE RULES, AND WHY EACH ONE IS HERE
-----------------------------------
`FIRST`    the first successful sign-in this address has ever made. Always sent. It is the answer
           to "did the welcome email work", it happens once per user in the product's life, and it
           cannot be noisy.
`BLOCKED`  the right password against a shut door — a contract that has run out, a user switched
           off, an entitlement without application access. Always sent, because it is a customer
           trying to work and failing, and nobody else is going to notice.
`RETURN`   an ordinary sign-in, at most one a day per user. A customer whose session drops signs in
           again and again; one email a day says "they are using it" without burying the two above.
`GUESSING` several refusals against one address in a quarter of an hour. Not sent for a single
           wrong password, which is a typo, and not for a stranger's one attempt.

WHAT IS NOT SENT. Nothing when the application cannot send mail - `Mailer` records that attempt as
NOT_CONFIGURED and the sign-in carries on. Nothing for an ordinary single refusal. Nothing for
Stefan's own sign-ins at either door: the register is for watching customers, and an email telling
him he has just signed in would be the fastest way to make him stop reading these.

OFF WITHOUT A RELEASE. `SIGN_IN_ALERTS=off` stops them; `SIGN_IN_ALERT_TO` sends them somewhere
other than the Platform Admin address. Neither is a secret, both follow the mailbox and the sender
in `mail.py`.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta
from typing import Mapping

from .auth import PLATFORM_ADMIN_EMAIL, normalise_email
from .models import SIGN_IN_BLOCKED, SIGN_IN_OK, SIGN_IN_REFUSED, SignIn

PURPOSE = "Sign-in alert"

SWITCH = "SIGN_IN_ALERTS"
RECIPIENT = "SIGN_IN_ALERT_TO"

# What kind of email this is, which is also what decides whether there is one at all.
FIRST = "FIRST"
BLOCKED = "BLOCKED"
RETURN = "RETURN"
GUESSING = "GUESSING"

# Several refusals against one address inside this window is somebody trying passwords. One is a
# typo, and a typo must not send an email or the alerts stop being read.
GUESSING_WINDOW = timedelta(minutes=15)
GUESSING_ATTEMPTS = 5


def switched_on(env: Mapping[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    return str(env.get(SWITCH, "on")).strip().lower() not in {"off", "0", "false", "no"}


def recipient(env: Mapping[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    return str(env.get(RECIPIENT, "")).strip() or PLATFORM_ADMIN_EMAIL


def kind_of_alert(record: SignIn, *, successes_ever: int, successes_today: int,
                  refusals_recently: int, blocks_today: int = 1) -> str | None:
    """Which email this sign-in deserves, or None for the ones not worth an email.

    All three counts include this record, so the first sign-in a user ever makes arrives here as
    1. That is deliberate: the alert is decided after the attempt is written down, so the log is
    the single source of "has this happened before" and nothing has to be remembered between two
    sign-ins.

    `successes_today` is what keeps an ordinary day quiet. A customer whose session drops - and on
    Streamlit a session drops when the host restarts the app, which it does - signs in again and
    again, and each of those would otherwise be an email. One a day per user says "they are using
    it" without burying the first sign-in and the blocked one underneath.
    """
    if is_the_admins_own(record):
        return None
    if record.outcome == SIGN_IN_BLOCKED:
        # Once a day. A customer whose contract has run out will try again, and the second
        # attempt tells Stefan nothing the first did not.
        return BLOCKED if blocks_today <= 1 else None
    if record.outcome == SIGN_IN_OK:
        if successes_ever <= 1:
            return FIRST
        return RETURN if successes_today <= 1 else None
    if record.outcome == SIGN_IN_REFUSED:
        # On the crossing, not above it. `>=` sent an email for the fifth failure and another for
        # the sixth, seventh and every one after it - the alert about somebody hammering the door
        # would itself hammer the inbox. The window rolls, so a burst that keeps going can raise
        # it again later, which is the one time a second email is worth having.
        return GUESSING if refusals_recently == GUESSING_ATTEMPTS else None
    return None


def is_the_admins_own(record: SignIn) -> bool:
    return normalise_email(record.email) == normalise_email(PLATFORM_ADMIN_EMAIL)


def _when(moment: datetime, zone) -> str:
    local = moment.astimezone(zone)
    return f"{local:%H:%M on %-d %B %Y}" if os.name != "nt" else f"{local:%H:%M on %#d %B %Y}"


def subject(kind: str, *, who: str, company: str) -> str:
    """Written to be read on a phone, without opening it."""
    name = f"{who} ({company})" if company else who
    return {
        FIRST: f"PU Forecast: {name} signed in for the first time",
        RETURN: f"PU Forecast: {name} signed in",
        BLOCKED: f"PU Forecast: {name} could not get in",
        GUESSING: f"PU Forecast: repeated failed sign-ins for {name}",
    }[kind]


def body(kind: str, record: SignIn, *, who: str, company: str, zone,
         refusals_recently: int = 0, address: str = "") -> str:
    name = who or record.email
    at = _when(record.happened_at, zone)
    opening = {
        FIRST: (f"{name} signed in for the first time, at {at}.\n\n"
                "This is the first time this account has ever been used, so the password you "
                "handed over has reached them and works."),
        RETURN: f"{name} signed in at {at}.",
        BLOCKED: (f"{name} tried to sign in at {at} and was refused AFTER the password was "
                  "accepted.\n\nTheir password is right. What stopped them is the entitlement:\n\n"
                  f"    {record.detail or 'no reason was recorded'}\n\n"
                  "They cannot fix this themselves."),
        GUESSING: (f"{refusals_recently} failed sign-ins for this address in the last "
                   f"{int(GUESSING_WINDOW.total_seconds() // 60)} minutes, the most recent at "
                   f"{at}.\n\nEither they have forgotten the password, or somebody is trying "
                   "them."),
    }[kind]
    lines = [opening, "", f"Email:    {record.email}"]
    if company:
        lines.append(f"Customer: {company}")
    if address:
        lines += ["", f"Who is reading, and what they open: {address}",
                  "Platform Admin -> Customers -> Usage"]
    lines += ["", "This is sent by the application itself. Nobody typed it.",
              f"To stop these, set {SWITCH}=off."]
    return "\n".join(lines)
