"""How to read the Price Monitor, in plain words, with no market in it.

Stefan, 4 December 2026, after the KPX Chemicals meeting: *"Right now there are 3 reports A) How
to read the forecast B) Market Intelligence C) Forecast report. If I combine the contents then we
are close to a very complete report."* A customer who is sent three documents has to assemble the
report themselves, and the one that teaches them to read the other two is the one that arrives
without branding. So the Monitor carries all three, and this is the front of it.

WHY THIS IS NOT `forecast_explainer`
------------------------------------
`forecast_explainer` writes one market's banner out in full: it quotes that market's forecast, its
own low and high and its own hit rates, and it is the Forecast page's button for the reader looking
at that one screen. An edition of the Monitor carries up to forty-six markets. Repeating those
sentences once per market would be forty-six near-identical pages, and writing them once for the
first market would teach the reader to read a market that is not theirs.

So this is the same teaching with no numbers in it, said once at the front, and it covers the whole
combined report rather than the forecast alone - the price, the forecast, the band, the capacity
roster and the signals. The two overlap in what they explain and share no sentences, which is
deliberate: there is nothing here to keep in step with a figure on a screen.

Blocks rather than XML, the way `forecast_explainer._blocks` is, so the wording can be read and
tested without a zip file. `page_reports` sets them in the report's house style.
"""
from __future__ import annotations

from raw_material_forecasting import units

# ("h1" | "h2" | "p" | "lead" | "note", text)
Block = tuple[str, str]

# What a reader is told the low and high mean. Eight in ten is the measured figure the forecast
# report's own caption carries (`page_reports._forecast_body`), and the two have to agree.
COVERAGE_IN_TEN = "eight times in ten"


def blocks(*, has_intelligence: bool = True) -> list[Block]:
    """The front matter of the Monitor. `has_intelligence` drops the half no edition can fill.

    An edition whose markets carry no capacity roster and no signals should not open with two
    pages explaining a section the reader will never reach.
    """
    out: list[Block] = [
        ("p", "This section explains every part of this report in plain words. Nothing in it is "
              "technical and you do not need a background in statistics to use it. It is written "
              "once, here, and applies to every market in the report."),
        ("h1", "What is in this report"),
        ("p", "The edition opens with a table of every market it covers and what the forecast says "
              "about each one. After that, each market has its own pages."),
        ("h2", "For every market"),
        ("p", f"The price over the last six months as a graph. The last three months as figures. "
              f"The forecast for the months ahead, with a low and a high beside each one. All "
              f"prices are per {units.MT}."),
    ]
    if has_intelligence:
        out.append(("p", "Then what is known about supply in that market: the state of the supply "
                         "chain, the plants that make the material and who owns them, the new "
                         "capacity that is being built, and the dated signals we have collected."))
    out += [
        ("h1", "The price"),
        ("p", "The price is what the market was assessed at by the published sources we read, "
              "converted into one currency so the markets in this report can be read against each "
              "other. It is a market indication, not a quotation: nobody is offering you this "
              "price and we are not offering it either."),
        ("p", "A month's price in the figures table is the middle of the prices printed in that "
              "month, not the first or the last of them. A market that prints daily and a market "
              "that prints weekly are then on the same footing, and the figure is the one the "
              "forecast is built from. The lowest and the highest print of the month stand beside "
              "it, so nothing a busy month said is hidden - only folded."),
        ("p", "The month still running is marked with how far into it the prices go, so a "
              "half-finished month is not read as a whole one."),
        ("h1", "The forecast number"),
        ("p", f"The forecast is our best single estimate of what one {units.MT} will cost in the "
              f"month it is named for. It is one number because that is what a budget takes."),
        ("p", "It is for the typical price across that month, and it starts from the most recent "
              "price we hold: that price is the last thing the method reads before it answers."),
        ("h1", "The direction"),
        ("p", "Read the forecast against today's price at the top of the market's page. The gap "
              "between them is the part most buyers act on: it says which way the market is "
              "heading between the price you can see and the month you are buying for."),
        ("h1", "Low and high"),
        ("p", f"Beside every forecast there is a low and a high. The price has landed inside that "
              f"range {COVERAGE_IN_TEN} when this same forecast was measured against what the "
              f"market actually did."),
        ("p", "These are measured, not assumed. We made this same forecast month by month through "
              "the past few years, each time hiding everything that came afterwards, and recorded "
              "how far each one landed from what the price did. The range is cut straight from "
              "those misses, for this market and this distance ahead."),
        ("p", "The two sides are rarely equal. Where the range reaches further up than down, this "
              "market has surprised on the upside more often than on the downside, and the room "
              "you leave should follow it. The range also widens further out, because a month "
              "further away has been harder to call."),
        ("h1", "A worked example"),
        ("p", f"Say the forecast for a market is 2,000 per {units.MT} with a low of 1,800 and a "
              f"high of 2,250, and you need 100 {units.MT} that month."),
        ("p", "Budget 200,000. Expect the real bill to land between 180,000 and 225,000, and plan "
              f"your exposure on that: {COVERAGE_IN_TEN}, that is where it has landed. The "
              "forecast is the number to budget against; the range is how much room to leave."),
    ]
    if has_intelligence:
        out += [
            ("h1", "What the market intelligence adds"),
            ("p", "The forecast reads the price. The intelligence says what is happening behind "
                  "it, which is how you tell a market that is tight because a plant is down from "
                  "one that is tight because demand has come back."),
            ("h2", "Supply chain condition"),
            ("p", "Where a route to market is disrupted, it is stated above everything it "
                  "explains, with the date it was reported and which inputs it reaches. A reader "
                  "told a price moved and never told the ships had stopped has been given half "
                  "the report."),
            ("h2", "Capacity and new capacity"),
            ("p", "Who can make this material, where, and how much of it a year; then what is "
                  "being built and when it is due. A market where one owner holds most of the "
                  "capacity behaves differently from one where five owners share it, and new "
                  "capacity is the main thing that changes that."),
            ("h2", "Market signals"),
            ("p", "Dated developments, newest first, each with what it means for a buyer. A signal "
                  "marked as an indication is something a producer or a trade source has stated "
                  "and we have not confirmed; it is worth printing and it is not worth printing "
                  "as a fact."),
            ("p", "Signals are collected worldwide and are not narrowed to the region of the "
                  "market they sit under. What a producer does in one region sets what buyers in "
                  "every other one are quoted next."),
        ]
    out += [
        ("h1", "Where this stands"),
        ("p", "The forecast is an estimate of where the market is heading, and the range is a "
              "track record. Neither is a quotation and neither is a promise."),
        ("p", "The sharpest moves in these markets come from plant outages, energy and freight "
              "costs, and export swings. They reach the forecast through the price, so it picks "
              "them up as they land rather than before they happen. That is what the signals "
              "section is for."),
        ("h1", "How to use it"),
        ("p", "Budget on the forecast number. Plan your exposure on the range. Read the signals "
              "for what the price has not yet been told. Revisit all three when the market moves."),
        ("note", f"Prices are per {units.MT}. \"Ton\" is 907 kg in the United States and 1,016 kg "
                 f"in the United Kingdom, so every figure in this report is per {units.MT} and "
                 "never per ton."),
    ]
    return out
