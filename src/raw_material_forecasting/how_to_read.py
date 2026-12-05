"""How to read the Price Monitor, in plain words, with no market in it.

Stefan, 4 December 2026, after the KPX Chemicals meeting: *"Right now there are 3 reports A) How
to read the forecast B) Market Intelligence C) Forecast report. If I combine the contents then we
are close to a very complete report."* A customer who is sent three documents has to assemble the
report themselves, and the one that teaches them to read the other two is the one that arrives
without branding. So the Monitor carries all three, and this is one of them.

AT THE BACK SINCE 5 DECEMBER 2026
---------------------------------
It used to stand at the front. Stefan, on the 57-page edition: *"The How to read this report part
is not really something to start with. Put this in an Appendix."* The numbers come first and the
explainer is Appendix A. Which means it is also rewritten, not moved: the old wording described
six months of history, three months of forecast and a plant-by-plant capacity roster under each
market, and none of that is the report in the reader's hands any more. An edition looks one quarter
back and one quarter forward, reads one chain at a time with the feedstock beside the raw material,
and leaves the capacity roster on the Market Intelligence page. Explaining a report that is not the
one being read is worse than not explaining it.

WHY THIS IS NOT `forecast_explainer`
------------------------------------
`forecast_explainer` writes one market's banner out in full: it quotes that market's forecast, its
own low and high and its own hit rates, and it is the Forecast page's button for the reader looking
at that one screen. An edition of the Monitor carries several chains. Repeating those sentences
once per market would be a dozen near-identical pages, and writing them once for the first market
would teach the reader to read a market that is not theirs.

So this is the same teaching said once, at the back, for the whole edition. The two overlap in
what they explain and share no sentences, which is deliberate: there is nothing here to keep in
step with a figure on a screen.

Blocks rather than XML, the way `forecast_explainer._blocks` is, so the wording can be read and
tested without a zip file. `page_reports` sets them in the report's house style.
"""
from __future__ import annotations

from raw_material_forecasting import units

# ("h1" | "h2" | "h3" | "p" | "lead" | "note" | "bullet", text)
Block = tuple[str, str]

# What a reader is told the low and high mean. Eight in ten is the measured figure the forecast
# report's own caption carries (`page_reports._forecast_body`), and the two have to agree.
COVERAGE_IN_TEN = "eight times in ten"


def _worked(example: dict | None, next_period: str) -> list[Block]:
    """The worked example, built from a real market in the edition where there is one.

    The old version invented a market priced at 2,000 and worked through it. A reader holding an
    edition can check this one: it is the last month of the first chain's own forecast, the same
    figures printed a few pages earlier. Where the caller hands over nothing - an edition with no
    forecast in it - the invented market is still better than silence.
    """
    if not example:
        return [
            ("h3", "A worked example"),
            ("p", f"Say the forecast for a market is 2,000 per {units.MT} with a low of 1,800 and "
                  f"a high of 2,250, and you need 100 {units.MT} that month."),
            ("p", f"Budget 200,000. Expect the real bill to land between 180,000 and 225,000: "
                  f"{COVERAGE_IN_TEN}, that is where it has landed. The forecast is the number to "
                  f"budget against; the range is how much room to leave."),
        ]
    name = str(example.get("name") or "the first market in this edition")
    currency = str(example.get("currency") or "").strip()
    money = (currency + " ") if currency else ""
    today, forecast = float(example["today"]), float(example["forecast"])
    low, high = example.get("low"), example.get("high")
    month = str(example.get("month") or next_period)
    shift = (forecast - today) / today * 100 if today else 0.0
    said = (f"{name} last printed {money}{today:,.0f} per {units.MT}. The forecast for {month} is "
            f"{money}{forecast:,.0f}")
    if low is None or high is None:
        return [("h3", "A worked example"),
                ("p", said + f", so we expect about {shift:+.0f}% by the end of {next_period}. "
                             f"Budget on {forecast:,.0f}.")]
    return [
        ("h3", "A worked example"),
        ("p", said + f", with a low of {float(low):,.0f} and a high of {float(high):,.0f}."),
        ("p", f"Read that as: we expect about {shift:+.0f}% by the end of {next_period}, and "
              f"{COVERAGE_IN_TEN} the {month} price will sit between {float(low):,.0f} and "
              f"{float(high):,.0f}. Budget on {forecast:,.0f}. If a month at {float(high):,.0f} "
              f"would hurt, cover for it now."),
    ]


def blocks(*, period: str = "the quarter", next_period: str = "the next quarter",
           priced: str = "", has_intelligence: bool = True,
           paired: bool = True, example: dict | None = None) -> list[Block]:
    """Appendix A, for the edition in the reader's hands.

    `period` and `next_period` are the quarter behind and the quarter ahead, by name, so the text
    says Q4 2026 and Q1 2027 rather than "this quarter". `priced` is the day of the latest price in
    the edition. `has_intelligence` drops the half an edition with no signals cannot fill; `paired`
    drops the explanation of the feedstock sitting beside the raw material where none does.
    """
    out: list[Block] = [
        ("lead", "Read this once. It applies to every chain in every edition."),
        ("p", "Nothing here is technical and you do not need a background in statistics to use "
              "it. It is at the back because the numbers come first; it is worth ten minutes the "
              "first time you receive an edition."),
        ("h3", "What is in it"),
        ("p", "An introduction, which includes the one thing that shaped every price in the "
              "quarter. Then \"In this edition\": one table, every chemical, where it stands and "
              f"where we expect it to go. Then the chains, one at a time{', the raw material and the feedstock that sets its cost, together, because they move together' if paired else ''}. "
              "Each chain carries the market intelligence behind it, then its price sections. A "
              f"short outlook for the whole of {next_period} closes it."),
    ]
    if paired:
        out += [
            ("h3", "Why the raw material and the feedstock sit together"),
            ("p", "Because the feedstock is the early warning. Toluene turns before TDI does; "
                  "propylene oxide turns before polyether polyol does. A buyer reading the "
                  "isocyanate alone sees the move when it arrives. A buyer reading both sees it "
                  "coming, which is the whole point of paying for a forecast."),
        ]
    out += [
        ("h3", "The price"),
        ("p", "The price is what the market was assessed at by the published sources we read, "
              "converted into one currency so every chemical in this edition can be read against "
              "the others. It is a market indication, not a quotation: your own contract price "
              "will differ, and the number to act on is the direction, not the level."),
        ("p", "\"Today\" is the latest price printed"
              + (f" - {priced} in this edition." if priced else ".")
              + " A month's figure in the history table is the middle of the prices printed in "
                "that month, not the first or the last, because that is the figure the forecast "
                "is built from. A market that prints daily and a market that prints weekly are "
                "then on the same footing. Low and high beside it are that month's lowest and "
                "highest print, so nothing is hidden - only folded."),
        ("p", "The month still running is marked with how far into it the prices go, so a "
              "half-finished month is not read as a whole one."),
        ("h3", "One quarter back, one quarter forward"),
        ("p", "This is a quarterly report, so it looks one quarter in each direction and no "
              "further. Three months of prints behind, three months of forecast ahead. A longer "
              "history belongs on the Historic Pricing page, where you can take as much of it as "
              "you want; a longer forecast would be a figure we cannot stand behind."),
        ("h3", "The forecast number"),
        ("p", f"One figure per month, for the three months of {next_period}. It is our best "
              f"single estimate of what the market will be assessed at in that month, on the same "
              f"basis as the prices above it - same currency, same delivery terms, same market. It "
              f"is one number because that is what a budget takes, and it starts from the most "
              f"recent price we hold: that price is the last thing the method reads before it "
              f"answers."),
        ("h3", "The direction"),
        ("p", "Read the forecast against today's price. The gap between them is the part most "
              "buyers act on: it says which way the market is heading between the price you can "
              "see and the month you are buying for. The table in \"In this edition\" states that "
              "gap for every chemical in one place."),
        ("h3", "Low and high"),
        ("p", "The low and high are not the worst and best cases. They are the range the price has "
              f"landed inside {COVERAGE_IN_TEN} when this same forecast was measured against what "
              f"the market actually did. Two editions in ten, it falls outside them."),
        ("p", "These are measured, not assumed. We made this same forecast month by month through "
              "the past few years, each time hiding everything that came afterwards, and recorded "
              "how far each one landed from what the price did. The range is cut straight from "
              "those misses, for this market and this distance ahead."),
        ("p", "The two sides are rarely equal. Where the range reaches further up than down, this "
              "market has surprised on the upside more often than on the downside, and the room "
              "you leave should follow it. The range also widens further out, because a month "
              "further away has been harder to call."),
    ]
    out += _worked(example, next_period)
    if has_intelligence:
        out += [
            ("h3", "What the market intelligence adds"),
            ("p", "The forecast is built from prices. The intelligence is why they moved, and it "
                  "is the half a model cannot see. It is how you tell a market that is tight "
                  "because a plant is down from one that is tight because demand has come back. "
                  "Two parts matter:"),
            ("bullet", "the state of the supply chain - whether the material can physically get "
                       "to you, which where it applies is set out in the introduction, above "
                       "everything it explains;"),
            ("bullet", "the quarter's signals - a plant down for maintenance, an outage, a "
                       "capacity addition, a trade case, a price move reported in the market. "
                       "Each one says what was reported, why it matters and what it means for a "
                       "buyer."),
            ("p", "A signal marked as an indication is something a producer or a trade source has "
                  "stated and we have not confirmed; it is worth printing and it is not worth "
                  "printing as a fact."),
            ("p", "Signals are collected worldwide and are not narrowed to the geography of this "
                  "report. What a producer does in one region sets what buyers in every other one "
                  "are quoted next."),
        ]
    out += [
        ("h3", "What is not in it"),
        ("p", "Nameplate capacity, the plant-by-plant roster and the full new-capacity pipeline "
              "are not reproduced in the edition. They change slowly, they ran to pages, and they "
              "are on the Market Intelligence page in full for any customer who wants them. What "
              f"is in the edition is what moved in {period}."),
        ("h3", "Where this stands"),
        ("p", "Every price is drawn from published sources we read and record; every signal names "
              "the date it was reported. Nothing in this report is invented, smoothed or filled "
              "in: where a market stopped printing, the line stops. The forecast is an estimate "
              "of where the market is heading and the range is a track record. Neither is a "
              "quotation and neither is a promise."),
        ("p", "The sharpest moves in these markets come from plant outages, energy and freight "
              "costs, and export swings. They reach the forecast through the price, so it picks "
              "them up as they land rather than before they happen. That is what the signals are "
              "for."),
        ("h3", "How to use it"),
        ("bullet", "Budget on the forecast number."),
        ("bullet", "Cover against the high where a month at that level would hurt."),
        ("bullet", "Watch the feedstock to see the raw material coming."
                   if paired else "Plan your exposure on the range."),
        ("bullet", "Read the signals before you read the forecast - they are the reason it "
                   "changed."),
        ("note", f"Prices are per {units.MT}. \"Ton\" is 907 kg in the United States and 1,016 kg "
                 f"in the United Kingdom, so every figure in this report is per {units.MT} and "
                 "never per ton."),
    ]
    return out
