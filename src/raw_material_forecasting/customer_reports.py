"""The reports a customer builds for themselves, from the Reports page of the application.

Stefan, 4 December 2026, after the KPX Chemicals meeting: *"For customers with Direct Access we
need to have Reports tab in the customer facing section. Besides the page reports, they should be
able to A) Create a price monitor report within the scope of the subscription but not pre-defined
B) Choose the standard reports monthly/quarterly for the Group(s)."*

So this page gives a Direct Access customer the Price Monitor's own document - the one a Monitor
customer is SENT - built on the spot. Two ways, and they are the same document either way:

  A) markets they choose, within what their subscription opens;
  B) the standard edition for a group they hold, monthly or quarterly.

Nothing here decides what a customer may see. The entitlement does that, in the one place it
already does it - `app._price_monitor_markets` walks the scope - and a choice made on this page can
only ever narrow what that walk returned. A customer who picks a market they do not hold gets
nothing, because the market was never in the list their choice filters.

A Direct Access customer holds no Price Monitor, so B BUILDS the standard edition rather than
handing over a copy that was issued: there is no issued copy to hand over. That is also why
nothing built here is written to the Monitor's issue register - that register is the record of what
HTC sent a Monitor customer, and self-service downloads have no business in it. What is written is
a usage row, so the Usage page shows what a customer pulled and when.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone

from . import price_monitor
from .platform_admin import products
from .platform_admin.models import Subscription

# The feature key that opens this page. It is NOT a new one: `products.scope_for` has given the
# Price Monitor `features={"reports"}` since CR-2026-11-26-01, where it has sat inert because the
# Monitor does not open the application. Direct Access now carries it too, so the page appears for
# a customer who can sign in and is entitled to reports - and a Monitor-only customer still sees
# nothing, because their scope has no application access at all.
FEATURE = "reports"
PAGE = "Reports"

# What the Usage page calls a pull. Two fixed names rather than one per market: a row per market
# would turn "pages this customer opened" into a list of hundreds of one-off page names.
BUILT_TO_ORDER = "Reports: built to order"
STANDARD_EDITION = "Reports: standard edition"

# The two standard editions, in the price list's own words.
CADENCES: tuple[tuple[str, str], ...] = (("Monthly", products.MONTHLY),
                                         ("Quarterly", products.QUARTERLY))


@dataclass(frozen=True)
class Built:
    """One report a customer built, as the store keeps it. The document is held beside it.

    A build walks every market the subscription opens and asks the engine for each one's forecast,
    which is minutes of work, not seconds. What it produces therefore outlives the session that
    asked for it: this is what the page shows a reader coming back to a report that was already
    made, and `made_at` is why it can say when.
    """
    report_id: str
    company_id: str
    user_id: str
    email: str
    kind: str
    line: str
    file_name: str
    markets: int
    size_bytes: int
    made_at: datetime

    @property
    def megabytes(self) -> float:
        return self.size_bytes / 1_000_000


def built_now(*, email: str, company_id: str, user_id: str, kind: str, line: str, file_name: str,
              markets: int, size_bytes: int, at: datetime | None = None) -> Built:
    """A `Built` for a document just finished, with an id of its own."""
    return Built(f"rep-{uuid.uuid4().hex[:12]}", company_id, user_id, email, kind, line,
                 file_name, int(markets), int(size_bytes), at or datetime.now(timezone.utc))


def waiting_since(report: Built, now: datetime | None = None) -> str:
    """How a reader is told when the report they are being offered was made.

    A standard edition is a statement about a month or a quarter, so one built this morning is the
    same document this afternoon. It is not the same document next month, and a reader who is
    handed one without being told when it was made has no way of knowing which they have.

    Said as time passed rather than as a clock reading. The store keeps UTC and the deployment runs
    in UTC; a customer in Bangkok reading "built at 01:28" about something they asked for over
    breakfast would be right to distrust the whole document. How long ago is true everywhere.
    """
    at = report.made_at
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    minutes = int(((now or datetime.now(timezone.utc)) - at).total_seconds() // 60)
    if minutes < 2:
        return "built just now"
    if minutes < 60:
        return f"built {minutes} minutes ago"
    hours = minutes // 60
    if hours < 24:
        return f"built {hours} hour{'' if hours == 1 else 's'} ago"
    days = hours // 24
    if days == 1:
        return "built yesterday"
    return f"built on {at:%d %B}"


def alphabetical(names: Iterable[str]) -> list[str]:
    """Names in the order a reader looks for them: A to Z, case ignored."""
    return sorted({str(one).strip() for one in names if str(one).strip()}, key=str.lower)


def held(subscriptions: Iterable[Subscription], at: datetime) -> list[Subscription]:
    """The Direct Access subscriptions in force: what this customer may build reports from.

    Direct Access is the only product that opens the application, so it is the only one that can
    reach this page. A customer may hold several - sold separately, each with its own dates and its
    own group (CR-2026-11-26-01) - and each is one group they may ask for a standard edition of.
    """
    return [one for one in subscriptions
            if one.product == products.DIRECT_ACCESS and one.is_active(at)]


def groups(subscriptions: Iterable[Subscription], at: datetime) -> list[Subscription]:
    """One subscription per group they hold, the widest first, named as the price list names them.

    Two subscriptions for the same group in different regions would otherwise offer the same group
    twice. The one covering more regions is kept, because its edition is the larger of the two and
    a customer entitled to both wants the larger.
    """
    best: dict[str, Subscription] = {}
    for one in held(subscriptions, at):
        standing = best.get(one.material_group)
        if standing is None or len(one.regions) > len(standing.regions):
            best[one.material_group] = one
    return sorted(best.values(), key=lambda one: group_name(one).lower())


def as_cadence(subscription: Subscription, cadence: str) -> Subscription:
    """The same subscription read as monthly or quarterly, so `price_monitor` can name its edition.

    A Direct Access subscription's edition is ANNUAL - the term it was sold for - and every helper
    that names an edition (`edition_of`, `file_name`) keys on monthly against quarterly instead.
    Rather than teach those a third case that only this page has, the choice is put where they
    already look. Nothing is stored: this subscription never leaves the request it was made in.
    """
    if cadence not in {products.MONTHLY, products.QUARTERLY}:
        raise ValueError(f"not a standard edition: {cadence}")
    return replace(subscription, edition=cadence)


def edition_name(subscription: Subscription, cadence: str, today: date) -> str:
    """"December 2026", or "Q4 2026"."""
    return price_monitor.edition_of(as_cadence(subscription, cadence), today)


def group_name(subscription: Subscription) -> str:
    """The group this subscription is for, in the price list's own words."""
    return products.group(subscription.material_group).name


def by_group_name(subscriptions: Iterable[Subscription]) -> dict[str, Subscription]:
    """The groups held, keyed on the name a customer reads, in that name's order."""
    return {group_name(one): one
            for one in sorted(subscriptions, key=lambda one: group_name(one).lower())}


def file_name(company_name: str, subscription: Subscription, edition: str) -> str:
    return price_monitor.file_name(company_name, subscription, edition)


def to_order_file_name(company_name: str, today: date) -> str:
    """What a built-to-order report is called. Dated, because two of them differ by their markets
    and nothing in a file name could say which was which."""
    return "Price_Monitor_" + "_".join(
        price_monitor.for_a_file_name(part)
        for part in (company_name or "Report", "Built to order", f"{today:%Y%m%d}")) + ".docx"


def chosen_markets(markets: Iterable[tuple[str, str, str]],
                   chemicals: Iterable[str],
                   geographies: Iterable[str]) -> set[tuple[str, str, str]]:
    """The markets a customer's two choices come to, out of the markets they hold.

    `markets` is what the entitlement walk found, so this can only subtract. An empty choice means
    "all of them" on that dimension, which is what a reader expects of a filter they left alone.
    """
    want_chemical = {str(one).strip() for one in chemicals if str(one).strip()}
    want_geography = {str(one).strip() for one in geographies if str(one).strip()}
    return {(chemical, geography, incoterm) for chemical, geography, incoterm in markets
            if (not want_chemical or chemical in want_chemical)
            and (not want_geography or geography in want_geography)}


def subtitle_for_chosen(markets: Iterable[tuple[str, str, str]]) -> str:
    """What stands under the heading of a built-to-order report: what the customer asked for.

    Named in the order a reader looks for them, case ignored, as every selector in the application
    is (`app._alphabetical`): pMDI belongs between Graft Polyol and Polyether Polyol, not after
    every upper-case name.
    """
    chosen = list(markets)
    chemicals = alphabetical({chemical for chemical, _geography, _incoterm in chosen})
    geographies = alphabetical({geography for _chemical, geography, _incoterm in chosen})
    if not chosen:
        return ""
    return " · ".join((
        ", ".join(chemicals) if len(chemicals) <= 3 else f"{len(chemicals)} chemicals",
        ", ".join(geographies) if len(geographies) <= 3 else f"{len(geographies)} markets",
    ))
