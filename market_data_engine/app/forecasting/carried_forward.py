"""The months since this market's own last print, carried from a market still being priced.

Stefan, 8 December 2026, after a demo: *"Europe is too weak."* Then, once the cause was measured:
*"Chain the November regional prices onto the Comext series so Europe reads current."*

WHAT WAS WRONG, MEASURED AGAINST THE LIVE STORE ON 8 DECEMBER 2026
-------------------------------------------------------------------
Every Europe price in the Price Monitor came from Eurostat Comext, the EU trade statistics, and
Comext publishes a month about two and a half months after it ends:

    month        arrived      days behind
    2026-09      13 Nov            73
    2026-08      15 Oct            75
    2026-07      15 Sep            76
    2026-06      15 Aug            75

Nothing was broken. All fourteen `comext_*_eu` sources were active, weekly, and had collected
successfully between 1 and 4 December. September was simply the newest month that existed, and it
will stay that way: Europe can never be fresher than about ten weeks on that source, while China -
sunsirs, sci99, longzhong, JLC - printed the same day.

So the December edition read 1 September on 16 of Demo Company's 19 Europe sections, and a reader
comparing Europe against China was comparing a ten-week-old customs figure against yesterday.

And a November price for the same chemicals was in the store the whole time. IMARC and
businessanalytiq publish monthly regional prices, are collected daily, and held 1 November. They
could not be used as markets of their own, because they had only just started:

    TDI 9 points, benzene 6, adipic acid 6, PO 6, toluene 4, pMDI 3, pure MDI 2

against the 8 periods of monthly context Chronos needs (`adapters/chronos.py`) and the 24 the
feature models need (`adapters/intelligence.py`). Only TDI cleared the bar - which is exactly why
TDI was the one Europe section in the edition carrying a November price.

The long series has the history and no current price. The short series has the current price and no
history. Neither is wrong; they are the same market written down by two people.

WHAT CROSSES IS THE MOVE, AND IT IS MEASURED OVER A SPAN WE BOTH HOLD
----------------------------------------------------------------------
`europe_chain`, 22 September 2026: *"Joined as levels, the join itself would read as a market move
... and the method would carry it forward as a trend."* The same holds here. Comext adipic acid CIF
sits at EUR 1,963 and the regional market at a different level entirely; concatenated raw, the join
alone would print as a crash.

So what crosses is the CHANGE, and the span it is measured over has to be a span this market holds
too. The rule is one sentence: **the fresher market must hold this market's own last month.** Then
its move from that month to a later one is a move over exactly the span we are missing, and adding
it to our own last price is this market at that later month.

A month-by-month walk, which is what `europe_chain` does backwards, would have carried nothing at
all. The regional series hold September and November and **not October**:

    ADIPIC_ACID  REGIONAL_MARKET   2026-03  2026-09  2026-11
    BENZENE      REGIONAL_MARKET   2026-03  2026-09  2026-11
    PO           REGIONAL_MARKET   2026-03  2026-09  2026-11
    TOLUENE      REGIONAL_MARKET            2026-09  2026-11
    PURE_MDI     REGIONAL_MARKET            2026-09  2026-11
    PMDI         REGIONAL_MARKET   2026-08  2026-09  2026-11
    TDI          REGIONAL_MARKET   2026-03  2026-07  2026-08  2026-09  2026-11

A walk needs each month and the month before it, so it would stop at the October that nobody
printed and the store's November would have stayed unread. Every month the fresher market actually
holds is carried, each one measured from the shared month; the months between are left missing,
because nobody priced them and filling them would be inventing prices. The chart already draws an
unmeasured stretch as a bridge.

**Converted into this market's own money first.** The regional prices are USD and the Comext series
is EUR, and a European buyer settling in EUR feels the currency move as part of the price move. So
each month is converted at its own rate and the change is taken after, which is what
`europe_chain` does with the published series. `earlier_record` refuses to convert, and is right
to: there the number is a ratio between two levels nine years apart, and an FX decision has no
business underneath it. Here it is a two-month change.

**At most six months.** A carry bridges a publication lag; it is not a way to keep a dead series
alive. Six covers Comext's ten weeks and the four months that Türkiye and the United States were
behind on the same day, and refuses the market whose collection has actually stopped.

**A carried month is dated by the last print it is made of.** A carried November is our own
September price plus their September-to-November move, so it is in hand once all three prints have
arrived - and the last of the three is usually ours. On Adipic Acid Europe CIF their prints carried
1 September and 1 November and our own September was a Comext month that did not land until 13
November. The rolling backtest behind the forecast bands reads `available_from`; dated 1 November
this figure would have handed it a fortnight of foresight on a price nobody could yet have
computed.

**A carry is never carried.** The fresher market's own prints are what move crosses from; its own
carried months are filtered out, so a carry is always anchored on something somebody printed.

WHERE IT IS BUILT, AND WHY HERE
--------------------------------
`store_series.forecast_rows`, with `europe_chain` and `earlier_record`: the one door every forecast
comes through - the page, the governed production run, the review job and the overrides. Masterplan
F paid for that lesson once already, when the Europe chain was built inside the `/forecast` handler
and so reached one method of eighteen and no governed forecast at all.

Those two add months BEFORE the market's own earliest. This one adds months AFTER its newest, so
the three are disjoint and all three can apply to one market.
"""
from __future__ import annotations

from datetime import date

# What a carried month is filed as. Not a publisher: these months are another market's move carried
# onto this market's level, so they say so rather than borrowing a source id that would make them
# look collected.
CARRIED_SOURCE = "carried_forward"

# How far past its own last month a market may be carried. A publication lag, not a dead series.
MOST_MONTHS = 6

# A market on one of these bases is a reference series or a purchase record rather than a market
# price, so it neither carries nor is carried from. The same two `europe_chain` exempts.
EXEMPT_BASES = frozenset({"DDP", "DAP"})


def _months_between(earlier: date, later: date) -> int:
    return (later.year - earlier.year) * 12 + later.month - earlier.month


def carried(ours: dict[date, float], theirs: dict[date, float],
            *, most_months: int = MOST_MONTHS) -> dict[date, float]:
    """The months after ours that `theirs` holds, as our own last price plus their move to it.

    Both are monthly, keyed by the first of the month, in the same money. Empty unless `theirs`
    holds our own last month: without that shared month their move would be measured over a
    different span from the one we are missing.
    """
    if not ours or not theirs:
        return {}
    last = max(ours)
    if last not in theirs:
        return {}
    base = theirs[last]
    return {month: ours[last] + (value - base)
            for month, value in sorted(theirs.items())
            if month > last and 0 < _months_between(last, month) <= most_months}


def continued(session, identity, rows, *, rows_for):
    """The months since this market's own last print, carried from a market that is ahead of it.

    `rows_for(identity_id)` fetches another market's rows; passed in rather than imported, so this
    module does not import the module that calls it - the arrangement `europe_chain` uses.
    """
    from app.db.models import MarketIdentityModel, PriceObservationModel
    from app.forecasting.service import MONTHLY, availability_by_period, bucket
    from app.fx.rates import cross_rate, rate_table
    from sqlalchemy import func, select

    if str(getattr(identity, "commercial_basis", "") or "").upper() in EXEMPT_BASES:
        return []
    ours = bucket(rows, MONTHLY)
    if not ours:
        return []
    last_of_its_own = max(ours)

    siblings = [
        other for other in session.scalars(
            select(MarketIdentityModel)
            .where(MarketIdentityModel.product_family == identity.product_family)
            .where(MarketIdentityModel.market_geography == identity.market_geography))
        if other.id != identity.id
        and str(other.commercial_basis or "").upper() not in EXEMPT_BASES
        # The same chemical in the same place. A grade is a grade of it; a different chemical or a
        # different place is a different market and its move is not ours.
        and str(other.product_grade_or_chemistry or "") == str(
            getattr(identity, "product_grade_or_chemistry", "") or "")
    ]
    if not siblings:
        return []

    # WHICH SIBLINGS ARE AHEAD, ASKED ONCE ON THE SESSION WE ALREADY HOLD
    #
    # `rows_for` opens a session of its own, so calling it per sibling from inside a session is how
    # a pool of fifteen empties - `earlier_record` records the afternoon that cost 1,566 failed
    # connections. What decides a sibling here is where its record ENDS, and one query answers that
    # for all of them without reading a price.
    spans = dict(session.execute(
        select(PriceObservationModel.identity_id, func.max(PriceObservationModel.observation_date))
        .where(PriceObservationModel.identity_id.in_([other.id for other in siblings]))
        .where(PriceObservationModel.price.is_not(None))
        .group_by(PriceObservationModel.identity_id)).all())

    ahead = []
    for other in siblings:
        newest = spans.get(other.id)
        if newest is None:
            continue
        newest = newest.date() if hasattr(newest, "date") else newest
        month = date(newest.year, newest.month, 1)
        if 0 < _months_between(last_of_its_own, month) <= MOST_MONTHS:
            ahead.append((month, other))
    if not ahead:
        return []
    # The market that reaches furthest first, so the freshest answer is the one that is taken.
    ahead.sort(key=lambda one: one[0], reverse=True)

    table = rate_table(session)
    target = str(getattr(identity, "currency", "") or "").upper()
    for _month, other in ahead:
        # Its own prints only. A carry anchored on a carry is anchored on nothing anybody printed.
        theirs_rows = [row for row in rows_for(other.id)
                       if str(row.get("source_id") or "") != CARRIED_SOURCE]
        theirs = bucket(theirs_rows, MONTHLY)
        held_in = str(other.currency or "").upper()
        if held_in != target:
            converted: dict[date, float] = {}
            for month, value in theirs.items():
                rate = cross_rate(table, month, held_in, target)
                if rate is not None:
                    converted[month] = float(value) * rate[0]
            theirs = converted
        line = carried(ours, theirs)
        if not line:
            continue
        known = availability_by_period(theirs_rows, MONTHLY)
        ours_known = availability_by_period(rows, MONTHLY)
        out = []
        for month, value in sorted(line.items()):
            # EVERY PRINT THE FIGURE IS MADE OF, AND THE LAST OF THEM TO ARRIVE
            #
            # A carried November is our own September price plus their September-to-November move,
            # so it is in hand only once all three have arrived - and the last of the three is
            # usually ours. Measured 8 December 2026 on Adipic Acid Europe CIF: their September and
            # November prints carried 1 September and 1 November, and our own September was a
            # Comext month that did not arrive until 13 November. Dated 1 November, the figure
            # would have given the rolling backtest behind the forecast bands a fortnight of
            # foresight on a price nobody could have computed yet.
            moment = max([one for one in (known.get(month), known.get(last_of_its_own),
                                          ours_known.get(last_of_its_own))
                          if one is not None] or [month])
            out.append({"source_id": CARRIED_SOURCE, "observation_date": month,
                        "native_price": float(value), "available_from": moment})
        return out
    return []
