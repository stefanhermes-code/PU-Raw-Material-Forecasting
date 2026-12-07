"""A forgotten password, handled without anybody handling it.

Stefan, 7 December 2026: *"I think we need a Forget Password function ... Now I dont want manual
handling, should be full automatic"* - the user clicks a link on the sign-in page, a message goes
to the Platform Admin, a new one-time login is made and emailed, and the user signs in and chooses
another password at once.

Until this, a lost password was a letter to Stefan and a morning of his: open the customer, click
the user, suggest a password, press the welcome button.

WHAT IS DECIDED HERE, AND WHY
-----------------------------
THE OLD PASSWORD KEEPS WORKING until the one-time password is used. The link is on a page anybody
can open, and it takes an address and nothing else. If pressing it replaced the password, anybody
who knew a buyer's email address could lock that buyer out whenever they liked. So the one-time
password waits beside the real one (`PasswordReset`), and takes its place only when it is typed in.

THE SCREEN SAYS THE SAME THING WHATEVER HAPPENED. "No account with that address" would tell a
stranger which of our customers' addresses are real - the reason the sign-in refuses with one
sentence. The truth is in the request list under Platform Admin -> Usage, and in the email to the
Platform Admin.

ONE AT A TIME. Only the newest one-time password for an address opens anything, it opens once, and
it stops after `VALID_FOR`. A second press within `WAIT_BETWEEN` does nothing, so the link cannot
be used to fill somebody's mailbox.

WHAT IS NOT AUTOMATIC. A user who is switched off, and a user who has never been handed a password
at all. Neither has forgotten anything; the first is shut out on purpose and the second has an
account that is being prepared. Both are told to the Platform Admin and nothing is sent to them.
An address nobody holds is written in the list and not emailed to anybody: a stranger typing
addresses must not be able to fill Stefan's inbox either.

Only the words and the rules are here. The work is `PlatformAdminService.request_password_reset`.
"""
from __future__ import annotations

from datetime import timedelta

from .auth import PLATFORM_ADMIN_EMAIL, password_rules
from .models import (
    RESET_MAIL_FAILED,
    RESET_NO_PASSWORD_YET,
    RESET_SENT,
    RESET_UNKNOWN,
    RESET_USED,
    RESET_USER_OFF,
    PasswordReset,
)

PURPOSE = "Password reset"
NOTICE_PURPOSE = "Password reset notice"
SUBJECT = "Your one-time password for PU Raw Material Forecasting"

VALID_FOR = timedelta(hours=24)
WAIT_BETWEEN = timedelta(minutes=5)

# What the sign-in screen says after the link is pressed. One sentence for every outcome.
SAID_ON_THE_SCREEN = (
    "If that address has an account, a one-time password is on its way to it. It works for "
    "24 hours. Your old password keeps working until you use the new one.")


def _hours() -> int:
    return int(VALID_FOR.total_seconds() // 3600)


def body(*, name: str, email: str, password: str, address: str) -> str:
    """The email to the user who pressed the link."""
    greeting = f"Dear {name.strip()}," if str(name or "").strip() else "Hello,"
    return "\n".join([
        greeting,
        "",
        "A new password was asked for on the sign-in page of PU Raw Material Forecasting.",
        "",
        f"Sign in at:         {address}",
        f"Email:              {email}",
        f"One-time password:  {password}",
        "",
        f"It works once, within {_hours()} hours. When you sign in with it, the application asks "
        "you to choose your own password before it opens.",
        "",
        "Your own password has to be:",
        *[f"  - {rule}" for rule in password_rules()[:2]],
        "  - different from the one-time password",
        "",
        "If you did not ask for this, you can ignore this email. Your present password keeps "
        f"working. If it happens again, write to {PLATFORM_ADMIN_EMAIL}.",
        "",
        "Kind regards,",
        "Stefan Hermes",
        "HTC Global",
    ])


WHAT_HAPPENED = {
    RESET_SENT: "One-time password emailed",
    RESET_USED: "One-time password used",
    RESET_MAIL_FAILED: "EMAIL NOT SENT",
    RESET_UNKNOWN: "No such account",
    RESET_USER_OFF: "User is switched off",
    RESET_NO_PASSWORD_YET: "No password handed out yet",
}

# The ones where the user is still waiting and only a person can help.
NEEDS_A_PERSON = frozenset({RESET_MAIL_FAILED, RESET_USER_OFF, RESET_NO_PASSWORD_YET})


def notice_subject(request: PasswordReset, *, who: str, company: str) -> str:
    """Written to be read on a phone, without opening it."""
    name = f"{who} ({company})" if company else who
    if request.outcome == RESET_SENT:
        return f"PU Forecast: {name} forgot their password - a new one was emailed"
    return f"PU Forecast: {name} forgot their password - NOT handled, needs you"


def notice_body(request: PasswordReset, *, who: str, company: str) -> str:
    """The message to the Platform Admin. It never carries the one-time password."""
    opening = {
        RESET_SENT: (
            f"{who} pressed \"Forgot your password?\" on the sign-in page.\n\n"
            "The application made a one-time password and emailed it to them. Nothing is needed "
            f"from you. It works once, within {_hours()} hours, and they have to choose their own "
            "password when they use it. Until then their old password still works."),
        RESET_MAIL_FAILED: (
            f"{who} pressed \"Forgot your password?\" and the email to them was NOT sent:\n\n"
            f"    {request.detail or 'no reason was recorded'}\n\n"
            "They are waiting for a message that is not coming. Set a password for them under "
            "Platform Admin -> Customers -> Users, or have them press the link again once email "
            "works."),
        RESET_USER_OFF: (
            f"{who} pressed \"Forgot your password?\", and their user is switched off.\n\n"
            "Nothing was sent to them. A new password would not let them in."),
        RESET_NO_PASSWORD_YET: (
            f"{who} pressed \"Forgot your password?\", and no password has ever been handed to "
            "them.\n\nNothing was sent. Handing over the first password is yours to do: Platform "
            "Admin -> Customers -> Users, click the user, \"Set it and email it to the user\"."),
    }[request.outcome]
    lines = [opening, "", f"Email:    {request.email}"]
    if company:
        lines.append(f"Customer: {company}")
    lines += ["", "Every request is listed under Platform Admin -> Usage -> Password requests.",
              "", "This is sent by the application itself. Nobody typed it."]
    return "\n".join(lines)
