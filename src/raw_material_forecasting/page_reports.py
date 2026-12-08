"""The Current Market and Forecast pages as branded Word reports.

Stefan, 23 September 2026: a report for each of these two pages, the selectors deciding what is in
it, the graph showing the last six months and the numbers in a table under it.

Built from the very frames the pages download, so a report and the screen that produced it cannot
disagree. The template, the logos, the type and the footer are the Market Intelligence report's -
one house style, one place to change it.
"""
from __future__ import annotations

from raw_material_forecasting import units
import zipfile
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path

from raw_material_forecasting import how_to_read
from raw_material_forecasting.mi_report import (
    ASSETS, BLUE, BODY, GREY, H1, H2, HTC_LOGO, NAVY, PI3_LOGO, RULE, SMALL, TITLE, _NS,
    _content_width, _core, _CONTENT_TYPES, _figures_table, _footer, _h1, _h2, _h3, _header,
    _HDR_RELS, _image, _p, _R, _RELS, _run, _SETTINGS, _STYLES, _table, contents,
)
from raw_material_forecasting import mi_report
from raw_material_forecasting import monitor_chains
from raw_material_forecasting import price_monitor
from raw_material_forecasting.page_chart import price_chart_png

# Six months of history on the graph (Stefan, 23 September 2026).
WINDOW_DAYS = 183
# Three months in the table under it (Stefan, 23 November 2026: "the table is a bit too long,
# 3 months history is enough"). The graph is for the shape of the market and wants the longer
# run; the table is for the numbers a buyer quotes, and those are recent.
TABLE_MONTHS = 3
CHART_CM = (16.5, 8.5)
# The Price Monitor's graph: the same width, three centimetres lower, drawn from fewer pixels.
#
# Lower, because a market in an edition sits under its own name and has to fit one page. At the
# button's height the last two rows of the forecast fell onto a second page of their own -
# measured on the first real edition, 26 November 2026: 46 markets, 95 pages. At 6.4 cm the
# closing caption alone still went over; at 5.2 a market is one page, checked in Word. Fewer pixels,
# because an edition carries a graph for every market and travels as one email attachment of at
# most 2.9 MB: at the button's resolution 46 markets came to 2.5 MB, and Full Chain would not go.
MONITOR_CHART_CM = (16.5, 5.2)
MONITOR_CHART_PIXELS = 1150


def _doc_rels(with_chart: bool, charts: tuple[str, ...] = ()) -> str:
    chart = (f'<Relationship Id="rIdChart" Type="{_R}/image" Target="media/chart.png"/>'
             if with_chart else "")
    # A document of many markets carries a chart for each, under its own name (`monitor_docx`).
    chart += "".join(f'<Relationship Id="rId{name}" Type="{_R}/image" Target="media/{name}.png"/>'
                     for name in charts)
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rIdStyles" Type="{_R}/styles" Target="styles.xml"/>'
            f'<Relationship Id="rIdSettings" Type="{_R}/settings" Target="settings.xml"/>'
            f'<Relationship Id="rIdHeader" Type="{_R}/header" Target="header1.xml"/>'
            f'<Relationship Id="rIdFooter" Type="{_R}/footer" Target="footer1.xml"/>'
            f'<Relationship Id="rIdHtc" Type="{_R}/image" Target="media/htc_global.png"/>'
            f"{chart}</Relationships>")


def _as_date(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except Exception:
        return None


def _title_block(headline: str, subtitle: str, today: date) -> list[str]:
    return [
        _p(_image("rIdHtc", 2.6, 2.6, 1, "HTC Global"), after=200),
        _p(_run(headline, size=TITLE, bold=True, color=NAVY), after=40),
        _p(_run(subtitle, size=H1, color=BLUE), after=60),
        _p(_run(today.strftime("%d %B %Y").lstrip("0"), size=BODY, color=GREY), after=240,
           rule_bottom=RULE),
    ]


def _chart_block(history, *, currency: str, forecast=None, band=None) -> tuple[str, bytes]:
    png = price_chart_png(history, currency=currency, forecast=forecast, band=band)
    return _p(_image("rIdChart", CHART_CM[0], CHART_CM[1], 2, "Price history"), after=80), png


def _window(rows: list[tuple[date, float]], days: int = WINDOW_DAYS) -> list[tuple[date, float]]:
    if not rows:
        return []
    cutoff = max(day for day, _value in rows) - timedelta(days=days)
    return [(day, value) for day, value in rows if day >= cutoff]


def _forecast_names(days: list[date]) -> tuple[str, list[str], list[str]]:
    """What each forecast row is called: its month, unless two of them share one.

    A monthly forecast is one figure per month and reads best under the month's name. A weekly one
    is three dates four weeks apart, and two of those can fall in the same month - 2 January and
    30 January are both "January 2027". Named by month, the table then carries the same name twice
    over two different numbers, which is what Stefan read as "the numbers are sometimes double" on
    23 November 2026. The cause that day was upstream and is fixed there; this is the report making
    sure it can never say one name twice again, whatever it is handed.

    Returns the column heading, the names for the table and the short ones for the headline band.
    """
    months = [day.strftime("%B %Y") for day in days]
    if len(set(months)) == len(months):
        return "Month", months, [day.strftime("%b %Y") for day in days]
    dated = [day.strftime("%d %b %Y").lstrip("0") for day in days]
    return "Date", dated, dated


def _last_months(rows: list[tuple[date, float]], months: int = TABLE_MONTHS):
    """The months asked for as one row each: (first of month, price, low, high, prints, newest day).

    Stefan, 23 November 2026: "the table is a bit too long, 3 months history is enough". The table
    listed every reading in the window. On TDI Europe that was eleven rows, five of them the same
    2,700 on five consecutive days. On TDI China, which prints daily, it was eighty-nine rows - two
    pages of a report whose forecast is three figures.

    Cutting the window to three months does not fix a daily market: it still prints sixty-seven
    times in three months. So the table is by month, like the forecast above it, and on the same
    footing: a month's price is the **median** of its prints, which is exactly the figure the
    forecast is built from (`app.forecasting.service.bucket`). History and forecast can then be
    read against each other without converting one into the other in your head. Low and high are
    the month's lowest and highest print, so nothing the daily rows said is hidden - only folded.

    A month inside the run with no print is returned with a price of None rather than left out: a
    market that skipped October should say so, not show September next to November as if they met.
    """
    from statistics import median

    if not rows:
        return []
    newest = max(day for day, _value in rows)
    wanted = []
    index = newest.year * 12 + newest.month - 1
    for back in range(months - 1, -1, -1):
        wanted.append(date((index - back) // 12, (index - back) % 12 + 1, 1))
    out = []
    for start in wanted:
        inside = [(day, value) for day, value in rows
                  if (day.year, day.month) == (start.year, start.month)]
        if not inside:
            out.append((start, None, None, None, 0, None))
            continue
        values = [value for _day, value in inside]
        out.append((start, float(median(values)), min(values), max(values), len(values),
                    max(day for day, _value in inside)))
    return out


def _months_table(rows: list[tuple[date, float]], currency: str, width: int, today: date,
                  months: int = TABLE_MONTHS) -> list[str]:
    """The last few months as a table, and the sentence that says what a row is.

    `months` is how many to show. Three by default, which is the Forecast page's report; the Price
    Monitor's edition passes the months inside the quarter it covers. Before 5 December 2026 it
    could not: an edition whose prints had been cut to the quarter still asked for three months
    and got "September 2026 - no price printed" over a quarter that starts in October, which is
    the report contradicting its own window.
    """
    months = _last_months(rows, months)
    if not any(price is not None for _s, price, _lo, _hi, _n, _last in months):
        return [_p(_run("This market has not printed a price in the period this report covers."))]
    body = []
    for start, price, low, high, _prints, last in months:
        name = start.strftime("%B %Y")
        # The month still running is marked with how far into it the prices go, so a November
        # figure on a report dated the 23rd is not read as the whole of November.
        if last is not None and (start.year, start.month) == (today.year, today.month):
            name += f" (to {last.strftime('%d %b').lstrip('0')})"
        if price is None:
            body.append([name, "no price printed", "-", "-"])
        else:
            body.append([name, f"{price:,.0f}", f"{low:,.0f}", f"{high:,.0f}"])
    return [
        _table(["Month", f"Price {units.pair(currency)}", "Low", "High"], body,
               [int(width * .34), int(width * .22), int(width * .22), int(width * .22)],
               numeric={1, 2, 3}),
        _p(_run("A month's price is the middle of the prices printed in it. The forecast is built "
                "from these, and for the month still running from its latest price. Low and high "
                "are the month's lowest and highest print.",
                size=SMALL, italic=True, color=GREY), after=160),
    ]


def _package(body: str, title: str, chart: bytes | None, assets: Path,
             charts: dict[str, bytes] | None = None) -> bytes:
    charts = charts or {}
    document = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {_NS}><w:body>{body}'
        '<w:sectPr><w:headerReference w:type="default" r:id="rIdHeader"/>'
        '<w:footerReference w:type="default" r:id="rIdFooter"/>'
        '<w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1418" w:right="1134" w:bottom="1134" w:left="1134" w:header="567" '
        'w:footer="567" w:gutter="0"/></w:sectPr></w:body></w:document>')
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _CONTENT_TYPES)
        archive.writestr("_rels/.rels", _RELS)
        archive.writestr("docProps/core.xml", _core(title))
        archive.writestr("word/_rels/document.xml.rels",
                         _doc_rels(chart is not None, tuple(charts)))
        archive.writestr("word/_rels/header1.xml.rels", _HDR_RELS)
        archive.writestr("word/styles.xml", _STYLES)
        # `updateFields`, so a contents table arrives with its page numbers already filled in.
        archive.writestr("word/settings.xml", _SETTINGS)
        archive.writestr("word/header1.xml", _header())
        archive.writestr("word/footer1.xml", _footer(title))
        archive.writestr("word/document.xml", document)
        archive.writestr("word/media/pi3_logo.png", (assets / PI3_LOGO.name).read_bytes())
        archive.writestr("word/media/htc_global.png", (assets / HTC_LOGO.name).read_bytes())
        if chart is not None:
            archive.writestr("word/media/chart.png", chart)
        for name, png in charts.items():
            archive.writestr(f"word/media/{name}.png", png)
    return buffer.getvalue()


def _market_line(market: dict) -> str:
    return " · ".join(str(value) for value in market.values() if str(value or "").strip())


def file_name(kind: str, market: dict, today: date | None = None) -> str:
    today = today or date.today()
    where = "_".join(str(value).replace(" ", "-") for value in market.values()
                     if str(value or "").strip())
    return f"{kind}_{where}_{today:%Y%m%d}.docx"


def current_market_docx(history, *, market: dict, currency: str, kicker: str, price: str,
                        priced: str, note: str = "", today: date | None = None,
                        assets: Path = ASSETS) -> bytes:
    """The Current Market page for one selection: the price, six months of it, and the numbers."""
    today = today or date.today()
    rows = _window([(day, value) for day, value in
                    ((_as_date(d), v) for d, v in history or []) if day is not None])
    width = _content_width()
    title = f"{_market_line(market)} Current Market"
    chart, png = _chart_block(rows, currency=currency)
    parts = _title_block(_market_line(market), "Current Market Report", today)
    parts.append(_figures_table({kicker: price, "Priced": priced, "Currency": units.per_unit(currency)},
                                width))
    if note:
        parts.append(_p(_run(note, size=SMALL, italic=True, color=GREY), after=160))
    parts.append(_h1("Price, last six months"))
    parts.append(chart)
    # The numbers start on their own page (Stefan, 23 September 2026): the graph has the first
    # page to itself. Tried without the break on 23 November once the table was three rows, and
    # rendered it: the table fitted under the graph and its caption fell alone onto page two.
    parts.append(_h1("The last three months", page_break=True))
    parts.extend(_months_table(rows, currency, width, today))
    return _package("".join(parts), title, png, assets)


def _forecast_body(history, forecast, *, currency: str, today_price: str, priced: str,
                   note: str, today: date, chart_rel: str = "rIdChart", chart_pic: int = 2,
                   numbers_on_a_new_page: bool = True,
                   chart_cm: tuple[float, float] = CHART_CM,
                   chart_pixels: int | None = None) -> tuple[list[str], bytes, list[tuple]]:
    """One market's forecast report under its title: the band, the graph and the two tables.

    Written once and used twice: by `forecast_docx`, which is the Forecast page's button, and by
    `monitor_docx`, which is that same report for every market a customer's Price Monitor covers
    (Stefan, 26 November 2026: "you can use the forecast report as per the button on the forecast
    page"). One body, so the Monitor cannot come to say something the button does not.

    Returns the parts, the chart, and the forecast rows as (short name, value) for an overview.
    """
    rows = _window([(day, value) for day, value in
                    ((_as_date(d), v) for d, v in history or []) if day is not None])
    ahead = [(day, float(value), None if low is None else float(low),
              None if high is None else float(high))
             for day, value, low, high in
             ((_as_date(p), v, lo, hi) for p, v, lo, hi in forecast or []) if day is not None]
    width = _content_width()
    band = [(day, low, high) for day, _v, low, high in ahead if low is not None and high is not None]
    size = (None if chart_pixels is None
            else (chart_pixels, int(chart_pixels * chart_cm[1] / chart_cm[0])))
    png = price_chart_png(rows, currency=currency,
                          forecast=[(day, value) for day, value, _lo, _hi in ahead], band=band,
                          **({} if size is None else {"size": size}))
    chart = _p(_image(chart_rel, chart_cm[0], chart_cm[1], chart_pic, "Price history"), after=80)
    # Every month of the forecast in the headline band, not just the first.
    #
    # Stefan, 23 November 2026, on a TDI Europe report: *"it shows only one month"*, and then
    # *"The forecast should be 3 months, not the rendering of the whole graph"*. The band showed
    # `ahead[0]` alone - November - while the table under it carried November, December and
    # January. A reader looking at the top of the report saw a one-month forecast.
    #
    # The unit is stated once, on Today, and the months carry the number. Five short columns read
    # better than five long ones, and the unit cannot be in doubt three columns later.
    heading, long_names, short_names = _forecast_names([day for day, _v, _lo, _hi in ahead])
    figures = {"Today": today_price, "Priced": priced}
    for name, (_day, value, _low, _high) in zip(short_names, ahead):
        figures[name] = f"{value:,.0f}"
    parts = [_figures_table(figures, width)]
    if note:
        parts.append(_p(_run(note, size=SMALL, italic=True, color=GREY), after=160))
    parts.append(_h1("Price and forecast, last six months"))
    parts.append(chart)
    # The graph has the first page to itself (Stefan, 23 September 2026) and the numbers have the
    # second: the months behind first, then the months ahead. The two tables have the same four
    # columns at the same widths, so they read straight down as one run of time - where the
    # history alone used to run to two pages and push the forecast between them.
    parts.append(_h1("The last three months", page_break=numbers_on_a_new_page))
    parts.extend(_months_table(rows, currency, width, today))
    if ahead:
        parts.append(_h1("The forecast"))
        parts.append(_table([heading, f"Forecast {units.pair(currency)}", "Low", "High"],
                            [[name, f"{value:,.0f}",
                              "-" if low is None else f"{low:,.0f}",
                              "-" if high is None else f"{high:,.0f}"]
                             for name, (_day, value, low, high) in zip(long_names, ahead)],
                            [int(width * .34), int(width * .22), int(width * .22), int(width * .22)],
                            numeric={1, 2, 3}))
        parts.append(_p(_run("The low and high are the range the forecast has held eight times in "
                             "ten when it was measured against what the market did.",
                             size=SMALL, italic=True, color=GREY), after=160))
    said = [(name, value) for name, (_day, value, _lo, _hi) in zip(short_names, ahead)]
    return parts, png, said


def forecast_docx(history, forecast, *, market: dict, currency: str, today_price: str,
                  priced: str, note: str = "", today: date | None = None,
                  assets: Path = ASSETS) -> bytes:
    """The Forecast page for one selection.

    `forecast` is (period, value, low, high) per horizon, exactly the rows the page's chart draws.
    """
    today = today or date.today()
    title = f"{_market_line(market)} Forecast"
    body, png, _said = _forecast_body(history, forecast, currency=currency,
                                      today_price=today_price, priced=priced, note=note,
                                      today=today)
    parts = _title_block(_market_line(market), "Forecast Report", today) + body
    return _package("".join(parts), title, png, assets)


# ----------------------------------------------------------------- the edition, chain by chain
# Stefan, 5 December 2026, on the 57-page edition that went before this one: nobody wants a
# 57-page report. It is a QUARTERLY report, so neither the prices nor the intelligence reaches
# further than one quarter in either direction; it opens with a contents table and an
# introduction, not with an explainer; "In this edition" carries the feedstocks and has narrative
# in it; and then it is read one CHAIN at a time - the raw material and the feedstock that sets
# its cost - in five parts, in this order:
#
#   1. market intelligence, the market and its signals, and NOT the capacity roster;
#   2. the current price of the raw material;
#   3. the current price of the feedstock;
#   4. the forecast for the raw material;
#   5. the forecast for the feedstock.
#
# A short outlook for the whole of the next quarter closes it, and what used to stand at the front
# - how to read a forecast - is Appendix A.
#
# The sentences this file writes are rules, not editorial. Where the approved draft said "TDI is
# the one to watch", the rule is "the chain where the material and its feedstock both rise
# fastest"; where it described the Hormuz quarter in a paragraph, the rule renders the condition's
# own words and the signals behind them. Nothing here states a direction the figures above it do
# not carry.
EDITION_CHART_CM = (16.5, 5.0)
EDITION_CHART_PIXELS = (1150, int(1150 * 5.0 / 16.5))
# The flag colour for an indication and for a graded supply chain. The house amber
# (`mi_report.AMBER`) is a dark gold that reads as decoration at small sizes; this is the one
# Stefan approved on the reshaped draft, and it is named here rather than imported so that
# changing it cannot reach the Market Intelligence report.
FLAG = "B45309"


def _opens(text: str) -> str:
    """The first letter of a built sentence, capitalised.

    The sentences in this file are assembled from rules, and a rule that answers "one" or "all"
    does not know whether its answer lands mid-sentence or starts one.
    """
    return text[:1].upper() + text[1:] if text else text


def _body(text: str, *, after: int = 140) -> str:
    return _p(_run(text), after=after)


def _note(text: str, *, before: int = 0, after: int = 160) -> str:
    return _p(_run(text, size=SMALL, italic=True, color=GREY), before=before, after=after)


def _lead(text: str) -> str:
    return _p(_run(text, size=H2, color=BLUE), after=200)


def _bullet(text: str) -> str:
    return _p(_run("\u2022  ", bold=True, color=BLUE) + _run(text), after=80)


def _spoken(day: date) -> str:
    return day.strftime("%d %B %Y").lstrip("0")


def _series(entry: dict) -> list[tuple[date, float]]:
    """One market's prints as (day, value), oldest first, with anything undated dropped."""
    return [(day, float(value)) for day, value in
            ((_as_date(d), v) for d, v in (entry.get("history") or [])) if day is not None]


def _ahead(entry: dict) -> list[tuple[date, float, float | None, float | None]]:
    return [(day, float(value), None if low is None else float(low),
             None if high is None else float(high))
            for day, value, low, high in
            ((_as_date(p), v, lo, hi) for p, v, lo, hi in (entry.get("forecast") or []))
            if day is not None]


def _latest(entry: dict) -> tuple[date, float] | None:
    rows = _series(entry)
    return rows[-1] if rows else None


def _move(entry: dict) -> float | None:
    """Where the forecast ends against the latest print, as a percentage. None where either is
    missing, because a direction nothing supports is worse than no direction."""
    now, ahead = _latest(entry), _ahead(entry)
    if now is None or not ahead:
        return None
    return (ahead[-1][1] - now[1]) / now[1] * 100 if now[1] else None


def _shape(entry: dict) -> str:
    """What the forecast path does across the quarter, in four words the outlook can use."""
    values = [value for _day, value, _lo, _hi in _ahead(entry)]
    if len(values) < 2:
        return "steady"
    first, last, top, bottom = values[0], values[-1], max(values), min(values)
    if abs(last - first) / first < 0.005 and (top - bottom) / first < 0.01:
        return "steady"
    if top > values[0] and top > values[-1]:
        return "up then back"
    if bottom < values[0] and bottom < values[-1]:
        return "down then up"
    return "rising" if last > first else "easing"


def _named(entry: dict) -> str:
    return str((entry.get("market") or {}).get("Chemical") or "")


# A chemical's name inside a sentence: "Toluene" -> "toluene", "PO" and "pMDI" unchanged.
# One rule, in the module that owns the chain, so the title of a section and the sentence
# under it cannot come to spell the same chemical two ways.
_mid = monitor_chains.mid_sentence


def _edition_chart(name: str, pic: int, entry: dict, *,
                   with_forecast: bool) -> tuple[str, bytes]:
    rows = _series(entry)
    ahead = _ahead(entry) if with_forecast else []
    png = price_chart_png(
        rows, currency=str(entry.get("currency") or ""),
        forecast=[(day, value) for day, value, _lo, _hi in ahead] or None,
        band=[(day, low, high) for day, _v, low, high in ahead
              if low is not None and high is not None] or None,
        size=EDITION_CHART_PIXELS)
    return _p(_image(f"rId{name}", EDITION_CHART_CM[0], EDITION_CHART_CM[1], 100 + pic,
                     name), after=100), png


def _signal_run(items, *, compact: bool = False) -> list[str]:
    """The quarter's signals as dated entries: what changed, why it matters, what to do about it.

    The edition before this one put these in a two-column table, which cramped a paragraph of
    context into a cell; forty of them were two pages of grey nobody read. Written out, with the
    date as its own line, each one can be read on its own.
    """
    out: list[str] = []
    for one in items:
        flag = ("" if str(getattr(one, "confidence", "")).upper() != "INDICATION"
                else _run("Indication  \u00b7  ", size=SMALL, bold=True, color=FLAG, caps=True))
        kind = str(getattr(one, "type", "") or "").strip()
        out.append(_p(flag + _run(mi_report.mi.format_development_date(one), size=SMALL,
                                  bold=True, color=BLUE, caps=True)
                      + (_run(f"  \u00b7  {kind}", size=SMALL, color=GREY) if kind else ""),
                      before=140, after=30, keep_next=True))
        said = str(getattr(one, "development", "") or "").rstrip(".")
        context = str(getattr(one, "context", "") or "")
        meaning = str(getattr(one, "implication", "") or "")
        out.append(_p(_run(said + ".", bold=True, color=NAVY),
                      after=30 if (context or meaning) else 100, keep_next=bool(context or meaning)))
        if context:
            out.append(_p(_run(context, size=SMALL, color=GREY) if compact else _run(context),
                          after=30 if meaning else 100))
        if meaning:
            out.append(_p(_run("What it means: ", size=SMALL, bold=True, color=NAVY)
                          + _run(meaning.rstrip(".") + ".", size=SMALL, color=NAVY), after=100))
    return out


def _cover(heading: str, subtitle: str, edition: str, customer: str, today: date,
           chains: list[dict], period: str, next_period: str) -> list[str]:
    materials = [chain["material"] for chain in chains]
    paired = [chain for chain in chains if chain.get("feedstock")]
    what = (f"{_opens(_spelled(len(materials)))} raw "
            f"material{'' if len(materials) == 1 else 's'}"
            + ("" if not paired
               else f", {_spelled(len(paired))} of them with the feedstock that sets the cost"
               if len(paired) != len(materials)
               else ", with the feedstock that sets its cost" if len(paired) == 1
               else ", each with the feedstock that sets its cost"))
    return [
        _p(_image("rIdHtc", 2.6, 2.6, 1, "HTC Global"), after=240),
        _p(_run(heading, size=TITLE, bold=True, color=NAVY), after=40),
        _p(_run(subtitle, size=H1, color=BLUE), after=60),
        _p(_run(" \u00b7 ".join(part for part in (edition, customer) if part), bold=True,
                color=NAVY), after=40),
        _p(_run(_spoken(today), color=GREY), after=240, rule_bottom=RULE),
        _lead(f"{what}: where the price stands at the end of {period}, "
              f"what moved it, and what we expect through {next_period}."),
    ]


def _recorded(backdrop: list, reading=None) -> bool:
    """Whether the quarter's chain-wide items earn a record of their own at the back.

    They do when something above has already read them - the shipping Impact line - or when there
    are more of them than an introduction can carry. A handful with nothing standing over them is
    read in the introduction and printed nowhere else: an appendix that repeats the four items on
    the page before it is the habit this edition was reshaped to break.
    """
    return bool(backdrop) and (reading is not None or len(backdrop) > 4)


def _introduction(subtitle: str, period: str, next_period: str, priced_from: date | None,
                  today: date, chains: list[dict], condition, backdrop: list,
                  reading=None) -> list[str]:
    # Named once each. An edition carrying a chemical on two sets of terms used to read "it
    # covers Adipic Acid, Adipic Acid, Diethylene Glycol, Diethylene Glycol": the sentence says
    # WHICH CHEMICALS are in the edition, and that is each of them once.
    materials = _listed(_once([_named(chain["material"]) for chain in chains])) or "no market"
    feeds = _once([_mid(_named(chain["feedstock"])) for chain in chains if chain.get("feedstock")])
    parts = [
        _h1("1  Introduction", page_break=True),
        _body(f"This is the {period} edition of the HTC Global Price Monitor for {subtitle}. It "
              f"covers {materials}"
              + (f", and beside each one the feedstock that does most to set its cost: "
                 f"{_listed(feeds)}." if feeds else ".")
              + (" A polyurethane buyer who watches only the finished isocyanate is reading the "
                 "second half of the sentence." if feeds else "")),
        _body(f"The report looks one quarter back and one quarter forward, and no further."
              + (f" Prices run from {_spoken(priced_from)} to {_spoken(today)};"
                 if priced_from else "")
              + f" the forecast runs to the end of {next_period}. The market intelligence is cut "
                f"the same way: what happened in {period}, not a standing history."),
        _h2("1.1  How it is arranged"),
        _body("After this introduction comes one table of every chemical in the edition and where "
              "we expect it to go. Then the chains, one at a time. Each gets the same five parts, "
              "in the same order:"),
        _bullet("the market intelligence behind the chain - what the market did and what the "
                "signals say;"),
        _bullet("the current price of the raw material;"),
        _bullet("the current price of its feedstock;"),
        _bullet("the forecast for the raw material;"),
        _bullet("the forecast for the feedstock."),
        _body(f"A short outlook for the whole of {next_period} closes the report. How to read a "
              f"forecast figure, and what the low and high around it mean, is in Appendix A: it is "
              f"worth reading once and does not belong in front of the numbers."),
    ]
    if condition is None and reading is None and not backdrop:
        return parts
    parts.append(_h2("1.2  The quarter's backdrop"))
    if condition is not None:
        parts.append(_p(_run(str(condition.state).upper() + "  \u00b7  ", bold=True, color=FLAG)
                        + _run(f"{condition.event}  \u00b7  "
                               f"{mi_report.mi.format_day(condition.reported)}",
                               bold=True, color=NAVY), after=60))
        if getattr(condition, "note", ""):
            parts.append(_body(str(condition.note).rstrip(".") + "."))
        parts.append(_body(
            "This shaped every price in the edition and it is not a chemical. A supply chain "
            "graded like this reaches every market in the report at once - through the feedstocks, "
            "and through freight into every landed cost - so it is set out here once rather than "
            "repeated under each chain."))
    if reading is not None:
        # The one Impact line that is about the chain rather than about a chemical. It stood under
        # every market in the edition before this one, in the same words each time.
        meta = mi_report.mi.horizon_meta(reading)
        parts.append(_p(_run(reading.label, size=SMALL, bold=True, color=BLUE, caps=True)
                        + (_run(f"  \u00b7  {meta}", size=SMALL, color=GREY) if meta else ""),
                        before=160, after=40, keep_next=True))
        parts.append(_p(_run(reading.headline, bold=True, color=NAVY),
                        after=40 if reading.body else 120, keep_next=bool(reading.body)))
        if reading.body:
            parts.append(_body(reading.body))
    if backdrop:
        parts.append(_body(
            f"{_opens(_spelled(len(backdrop)))} reported "
            f"item{'' if len(backdrop) == 1 else 's'} in {period} "
            f"{'names' if len(backdrop) == 1 else 'name'} no single chemical and therefore "
            f"{'belongs' if len(backdrop) == 1 else 'belong'} to the whole chain. "
            + ("They are in Appendix B, each under its own date, with what it means for a "
               "buyer." if _recorded(backdrop, reading)
               else f"{'It is' if len(backdrop) == 1 else 'They are'} below, "
                    f"{'with its date' if len(backdrop) == 1 else 'each under its own date'}.")))
        if reading is None:
            # Nothing above has read them, so they are read here - the newest few of a long run,
            # and all of a short one, which is then the whole record.
            parts.extend(_signal_run(backdrop[:4] if _recorded(backdrop, reading) else backdrop,
                                     compact=True))
    return parts


# The quarter an edition is about is `price_monitor.edition_window`: the Monitor's cadence lives
# in that module, so the window the intelligence is cut to and the window the prices are cut to
# are the same four values, worked out once.
_SPELLED = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
            "ten", "eleven", "twelve")


def _spelled(count: int) -> str:
    """A small number as a word, because "Across the 3 chains" is a figure in a sentence.

    Prose spells the small ones and tables print them all. Past twelve the word is longer than the
    figure and the figure reads better, which is where every house style draws the line.
    """
    return _SPELLED[count] if 0 <= count < len(_SPELLED) else f"{count:,}"


def _once(names: list[str]) -> list[str]:
    """The names, each the first time it appears and not again."""
    out: list[str] = []
    for name in names:
        if name and name not in out:
            out.append(name)
    return out


def _listed(names: list[str]) -> str:
    """Names in a sentence: "A", "A and B", "A, B and C"."""
    names = [one for one in names if one]
    if len(names) <= 1:
        return names[0] if names else ""
    return ", ".join(names[:-1]) + " and " + names[-1]


def _quarter_prints(entry: dict, since: date | None) -> list[tuple[date, float]]:
    """This market's prints inside the quarter. One quarter back and no further (Stefan)."""
    rows = _series(entry)
    return [(day, value) for day, value in rows if since is None or day >= since]


def _quarter_ahead(entry: dict, until: date | None):
    ahead = _ahead(entry)
    return [one for one in ahead if until is None or one[0] <= until]


# --------------------------------------------------------------------------- 2. in this edition
def _places(chains: list[dict]) -> list[str]:
    """The geographies an edition covers, in the order a reader meets them."""
    out: list[str] = []
    for chain in chains:
        place = str((chain["material"].get("market") or {}).get("Geography") or "").strip()
        if place and place not in out:
            out.append(place)
    return out


def _place_of(entry: dict) -> str:
    return str((entry.get("market") or {}).get("Geography") or "").strip()


def _terms(entry: dict) -> str:
    """What tells two markets of the same chemical in the same place apart.

    Adipic Acid in Europe is quoted CIF and quoted FOB, and in this edition that is USD 1,963 and
    USD 3,067 - two different prices for what a heading called the same thing. Everything the
    market carries beyond the chemical and the geography is what says which is which, so that is
    what gets appended; today that is the incoterm.
    """
    market = entry.get("market") or {}
    return " · ".join(str(value).strip() for key, value in market.items()
                      if key not in ("Chemical", "Geography") and str(value or "").strip())


def _told_apart(chains: list[dict]) -> set[tuple[str, str]]:
    """The (chemical, place) pairs an edition carries more than once.

    Stefan, 8 December 2026, reading the contents page of his own December edition: two entries
    reading "Adipic Acid - Europe", on different pages, and nothing on the page to say which one
    he wanted. A name a reader cannot look up is a name that is wrong, so where a pair comes up
    twice both of them carry their terms - and where it comes up once, nothing changes.
    """
    seen: dict[tuple[str, str], int] = {}
    for chain in chains:
        key = (_named(chain["material"]), _place_of(chain["material"]))
        seen[key] = seen.get(key, 0) + 1
    return {key for key, times in seen.items() if times > 1}


def _in_this_edition(chains: list[dict], width: int, *, period: str, next_period: str,
                     priced_from: date | None, until: date | None) -> list[str]:
    """One table of every chemical in the edition, the feedstock indented under its material.

    Stefan, 5 December 2026: *"the "in this edition" table should include the feedstock chemicals.
    The table is shitty shaped. Plus put some narrative in it."* The old table was one row per
    market with the whole forecast crammed into a third column as "Jan 2,540 · Feb 2,610 · Mar
    2,655", which is a sentence pretending to be a cell. This one answers the two questions a
    buyer opens an edition with - where is it now, and where is it going - in one number each, and
    the narrative above it says which chain to look at first.

    The sentences are rules, not editorial. "The one to watch" is the chain where the raw material
    and its feedstock are BOTH expected to keep climbing, the fastest of them if there is more
    than one; nothing is called out where no chain qualifies.
    """
    rows: list[list[str]] = []
    told_apart = _told_apart(chains)
    for chain in chains:
        for entry, is_material in ((chain["material"], True), (chain.get("feedstock"), False)):
            if entry is None:
                continue
            now = _latest(entry)
            ahead = _quarter_ahead(entry, until)
            shift = _move(entry)
            arrow = ("\u2192" if shift is None or abs(shift) <= 0.5
                     else "\u2191" if shift > 0 else "\u2193")
            name = _named(entry)
            place = (str((entry.get("market") or {}).get("Geography") or "").strip()
                     if len(_places(chains)) > 1 else "")
            # The same two markets the chain headings have to tell apart: a table that lists
            # "Adipic Acid - Europe" twice, with two different prices, has not said what either
            # row is.
            said = place + (f"  \u00b7  {_terms(entry)}"
                            if is_material and (name, _place_of(entry)) in told_apart else "")
            label = (_p(_run(name, bold=True, color=NAVY)
                        + (_run(f"  \u00b7  {said}", size=SMALL, color=GREY) if said else ""),
                        after=0) if is_material
                     else _p(_run(f"      from {_mid(name)}", size=SMALL, color=GREY), after=0))
            rows.append([label,
                         "-" if now is None else f"{now[1]:,.0f}",
                         "-" if not ahead else f"{ahead[-1][1]:,.0f}",
                         "-" if shift is None else f"{arrow} {shift:+.1f}%"])
    currency = next((str(chain["material"].get("currency") or "") for chain in chains), "")
    moves = [(chain, _move(chain["material"])) for chain in chains]
    rising = [chain for chain, shift in moves if shift is not None and shift > 0.5]
    easing = [chain for chain, shift in moves if shift is not None and shift < -0.5]
    held = [chain for chain, shift in moves if shift is None or abs(shift) <= 0.5]
    total = len(chains)
    said = []
    if rising:
        said.append(f"{'all' if len(rising) == total else _spelled(len(rising))} of the "
                    f"{_spelled(total)} raw material{'' if total == 1 else 's'} "
                    f"{'is' if len(rising) == 1 else 'are'} expected to move higher through "
                    f"{next_period}")
    if easing:
        said.append(f"{_spelled(len(easing))} lower")
    if held:
        said.append(f"{_spelled(len(held))} broadly flat")
    opening = ("Across the " + (f"{_spelled(total)} chains" if total != 1 else "one chain")
               + " in this edition, " + (_listed(said) or "no chemical carries a forecast") + ".")
    # Which feedstocks are pulling in the same direction as the material above them: that is the
    # answer to "why", and it is the one thing a reader cannot get from the table alone.
    agreeing = [_mid(_named(chain["feedstock"])) for chain, shift in moves
                if chain.get("feedstock") and shift is not None
                and (_move(chain["feedstock"]) or 0) * shift > 0 and abs(shift) > 0.5]
    if agreeing:
        opening += (f" The feedstocks tell you why: {_listed(agreeing)} "
                    f"{'is' if len(agreeing) == 1 else 'are'} moving the same way.")
    parts = [_h1("2  In this edition", page_break=True), _body(opening)]
    both = [(chain, shift) for chain, shift in moves
            if chain.get("feedstock") and shift is not None and shift > 0.5
            and (_move(chain["feedstock"]) or 0) > 0.5]
    if both:
        watch, shift = max(both, key=lambda one: one[1])
        only = (" - the only chain in this edition where the raw material and its feedstock are "
                "both expected to keep climbing" if len(both) == 1
                else " - the fastest of the chains where the raw material and its feedstock are "
                     "both expected to keep climbing")
        back = [_named(chain["material"]) for chain in chains
                if _shape(chain["material"]) in ("up then back", "easing")
                and chain is not watch]
        parts.append(_body(
            f"{_named(watch['material'])} is the one to watch: {shift:+.1f}% from today's print "
            f"to the end of {next_period}, with {_mid(_named(watch['feedstock']))} carrying cost "
            f"into it{only}."
            + (f" {_listed(back)} {'is' if len(back) == 1 else 'are'} expected to give back part "
               f"of the quarter's gain." if back else "")))
    parts.append(_table(["Chemical", f"Now {units.pair(currency)}", f"End of {next_period}",
                         "Over the quarter"], rows,
                        [int(width * .40), int(width * .18), int(width * .20), int(width * .22)],
                        numeric={1, 2, 3}))
    newest = max((one[0] for chain in chains for one in [_latest(chain["material"])] if one),
                 default=None)
    parts.append(_note(
        ("\"Now\" is the latest price printed" + (f", on {_spoken(newest)}. " if newest else ". "))
        + f"\"Over the quarter\" is the move from that price to the end of {next_period}. "
        + ("Prices run from " + _spoken(priced_from) + " and no further back. "
           if priced_from else "")
        + "Each chain's own section carries the month-by-month figures and the range around them."))
    return parts


# ---------------------------------------------------------------- 3..n one block per chain
def _which_market(entry: dict) -> str:
    """The market a price belongs to, in full, under the heading of the section that prints it."""
    return _note(_market_line(entry.get("market") or {}), after=100)


def _months_within(since: date | None, newest: date) -> int:
    """How many calendar months the edition's own window reaches, at most a quarter.

    A table that counts three months back from the newest print reaches outside a quarter that
    has only run two of them, and then prints the month before the quarter as missing.
    """
    if since is None:
        return TABLE_MONTHS
    span = (newest.year * 12 + newest.month) - (since.year * 12 + since.month) + 1
    return max(1, min(span, TABLE_MONTHS))


def _current_price(number: str, entry: dict, *, is_material: bool, width: int, today: date,
                   period: str, since: date | None, chart: tuple[str, int]) -> tuple[list[str], bytes]:
    rows = _quarter_prints(entry, since)
    name = _named(entry)
    currency = str(entry.get("currency") or "")
    what = "raw material" if is_material else "feedstock"
    figures = {"Today": entry.get("today_price") or "-",
               "Priced": entry.get("priced") or "-"}
    if rows:
        values = [value for _day, value in rows]
        figures[f"{period} low"] = f"{min(values):,.0f}"
        figures[f"{period} high"] = f"{max(values):,.0f}"
    parts = [_h2(f"{number}  Current price \u2013 {name}"), _which_market(entry),
             _figures_table(figures, width)]
    if not rows:
        parts.append(_body(f"{name} printed no price in {period}."))
        return parts, b""
    graph, png = _edition_chart(chart[0], chart[1], dict(entry, history=rows),
                                with_forecast=False)
    parts.append(graph)
    parts.extend(_months_table(rows, currency, width, today,
                               _months_within(since, rows[-1][0])))
    if entry.get("note"):
        parts.append(_note(str(entry["note"])))
    parts.append(_note(f"The {what}'s price through {period} only."))
    return parts, png


def _forecast_price(number: str, entry: dict, *, width: int, until: date | None,
                    next_period: str, since: date | None,
                    chart: tuple[str, int]) -> tuple[list[str], bytes]:
    name = _named(entry)
    currency = str(entry.get("currency") or "")
    ahead = _quarter_ahead(entry, until)
    parts = [_h2(f"{number}  Forecast \u2013 {name}"), _which_market(entry)]
    if not ahead:
        parts.append(_body(f"{name} does not carry a forecast in this edition. A market joins as "
                           f"soon as it holds enough price history to be forecast."))
        return parts, b""
    heading, long_names, short_names = _forecast_names([day for day, _v, _lo, _hi in ahead])
    parts.append(_figures_table({label: f"{value:,.0f}" for label, (_d, value, _lo, _hi)
                                 in zip(short_names, ahead)}, width))
    graph, png = _edition_chart(chart[0], chart[1],
                                dict(entry, history=_quarter_prints(entry, since),
                                     forecast=[(day, value, low, high)
                                               for day, value, low, high in ahead]),
                                with_forecast=True)
    parts.append(graph)
    parts.append(_table([heading, f"Forecast {units.pair(currency)}", "Low", "High"],
                        [[label, f"{value:,.0f}",
                          "-" if low is None else f"{low:,.0f}",
                          "-" if high is None else f"{high:,.0f}"]
                         for label, (_d, value, low, high) in zip(long_names, ahead)],
                        [int(width * .34), int(width * .22), int(width * .22), int(width * .22)],
                        numeric={1, 2, 3}))
    parts.append(_note(f"The forecast reaches to the end of {next_period} and no further. The low "
                       f"and high are the range the forecast has held eight times in ten when it "
                       f"was measured against what the market did."))
    return parts, png


def _chain_block(number: int, chain: dict, *, width: int, today: date, period: str,
                 next_period: str, since: date | None, until: date | None,
                 charts: dict[str, bytes], place: str = "", terms: str = "") -> list[str]:
    """One chain: the intelligence behind it, then the four prices, in Stefan's order.

    1 market intelligence, 2 the raw material's price now, 3 the feedstock's price now, 4 the raw
    material's forecast, 5 the feedstock's forecast. The capacity roster and the new-capacity
    pipeline are deliberately not here - *"not put nameplate capacity etc. that is too much
    detail, just the market information and signals but elaborate"* - they stay on the Market
    Intelligence page, and Appendix A says where they went.
    """
    material, feedstock = chain["material"], chain.get("feedstock")
    name = _named(material)
    titled = monitor_chains.chain_title(chain) or name
    parts = [_h1(f"{number}  {titled}" + (f" \u00b7 {place}" if place else "")
                 + (f" \u00b7 {terms}" if terms else ""), page_break=True)]
    route = str(chain.get("route") or "")
    if route:
        parts.append(_lead(route))
    elif feedstock is not None:
        parts.append(_lead(f"{_named(feedstock)} is the feedstock that does most to set the cost "
                           f"of {_mid(name)}, and it turns first."))
    parts.append(_h2(f"{number}.1  Market intelligence"))
    payload = chain.get("intelligence") or {}
    # The market's own readings, and not the two standing ones. Stefan, 5 December 2026: *"not put
    # nameplate capacity etc. that is too much detail, just the market information and signals but
    # elaborate"*. `standing` marks exactly those two - who owns the capacity, what is being built
    # - and they are on the Market Intelligence page in full. The shipping line is left out too:
    # it is about the chain, not the chemical, and it is read once in section 1.2.
    horizons = [one for one in payload.get("horizons") or ()
                if not one.standing and one.label != mi_report.mi.LOGISTICS_LABEL]
    if horizons:
        parts.append(_body(f"What the market did, as the Market Intelligence page reads it on "
                           f"{_spoken(today)}. Each line says how many signals stand behind it "
                           f"and how recent they are."))
        for horizon in horizons:
            meta = mi_report.mi.horizon_meta(horizon)
            parts.append(_p(_run(horizon.label, size=SMALL, bold=True, color=BLUE, caps=True)
                            + (_run(f"  \u00b7  {meta}", size=SMALL, color=GREY) if meta else "")
                            + (_run(f"  \u00b7  {horizon.aging}", size=SMALL, bold=True,
                                    color=BLUE) if horizon.aging else ""),
                            before=160, after=40, keep_next=True))
            parts.append(_p(_run(horizon.headline, bold=True, color=NAVY),
                            after=40 if horizon.body else 120, keep_next=bool(horizon.body)))
            if horizon.body:
                parts.append(_body(horizon.body))
    if not horizons:
        parts.append(_body(f"No reading of {_mid(name)} stands on evidence recent enough to print "
                           f"this quarter. What was reported is below, each item under its own "
                           f"date."))
    named = _listed([_mid(one) for one in
                     (name, _named(feedstock) if feedstock is not None else "") if one])
    parts.append(_h3(f"What was reported about {named} in {period}"))
    signals = list(chain.get("signals") or ())
    if signals:
        parts.extend(_signal_run(signals))
    else:
        parts.append(_body(f"No signal naming {named} was recorded in {period}. What moved this "
                           f"chain is in the quarter's backdrop, in the introduction."))
    parts.append(_note("Signals are collected worldwide and are not narrowed to this report's "
                       "geography: what a producer does in one region sets what buyers in every "
                       "other one are quoted next. Chain-wide signals are in section 1.2.",
                       before=120))
    order: list[tuple[str, dict, bool, bool]] = [
        (f"{number}.2", material, True, False),
    ]
    if feedstock is not None:
        order.append((f"{number}.3", feedstock, False, False))
        order.append((f"{number}.4", material, True, True))
        order.append((f"{number}.5", feedstock, False, True))
    else:
        order.append((f"{number}.3", material, True, True))
    for label, entry, is_material, is_forecast in order:
        key = f"Chart{len(charts) + 1}"
        if is_forecast:
            block, png = _forecast_price(label, entry, width=width, until=until,
                                         next_period=next_period, since=since,
                                         chart=(key, len(charts) + 1))
        else:
            block, png = _current_price(label, entry, is_material=is_material, width=width,
                                        today=today, period=period, since=since,
                                        chart=(key, len(charts) + 1))
        if png:
            charts[key] = png
        parts.extend(block)
    return parts


# ------------------------------------------------------------------------- the closing outlook
def _chain_sentence(chain: dict, next_period: str) -> str:
    """One chain's line in the outlook. The shape of the forecast path, in words, and the number.

    Nothing here states a direction the figures above it do not carry: the percentage is the move
    from the latest print to the last forecast month, and the words are `_shape`, which reads the
    path itself.
    """
    material = chain["material"]
    shift, shape = _move(material), _shape(material)
    feedstock = chain.get("feedstock")
    feed_shift = _move(feedstock) if feedstock is not None else None
    if shift is None:
        return (f"No forecast in this edition. {_named(material)} rejoins the outlook as soon as "
                f"it holds enough price history to be forecast.")
    said = {
        "rising": f"Still rising: {shift:+.1f}% from today's print to the end of {next_period}.",
        "easing": f"Easing: {shift:+.1f}% from today's print to the end of {next_period}.",
        "up then back": f"Up, then back: {shift:+.1f}% net over the quarter.",
        "down then up": f"Down, then up: {shift:+.1f}% net over the quarter.",
        "steady": f"Flat: the forecast holds within a percent of today's print ({shift:+.1f}%).",
    }[shape]
    if feedstock is not None and feed_shift is not None:
        # The display name as it stands, because this starts a sentence: "PO", not "Po".
        feed = _named(feedstock)
        if feed_shift > 0.5 and shift > 0.5:
            said += f" {feed} is carrying cost straight into it ({feed_shift:+.1f}%)."
        elif feed_shift < -0.5 and shift < -0.5:
            said += f" {feed} is giving back first ({feed_shift:+.1f}%)."
        else:
            said += (f" {feed} is expected to go the other way ({feed_shift:+.1f}%), so watch the "
                     f"gap between them.")
    if shift > 2:
        said += " This is a chain where a buyer gains by covering early."
    elif shift < -2:
        said += " A buyer who can wait should."
    return said


def _outlook(number: int, chains: list[dict], *, next_period: str, condition,
             signals: int) -> list[str]:
    shapes = {_shape(chain["material"]) for chain in chains if _move(chain["material"]) is not None}
    moves = [_move(chain["material"]) for chain in chains]
    up = [one for one in moves if one is not None and one > 0.5]
    down = [one for one in moves if one is not None and one < -0.5]
    parts = [
        _h1(f"{number}  Outlook for {next_period}", page_break=True),
        _lead("One quarter, "
              + (f"{_spelled(len(shapes))} different shapes." if len(shapes) > 1
                 else "one direction." if shapes else "no forecast yet.")),
    ]
    if up and down:
        parts.append(_body(
            f"We expect {next_period} to open firm and end mixed. "
            f"{_opens(_spelled(len(up)))} of the {_spelled(len(chains))} chains "
            f"{'carries' if len(up) == 1 else 'carry'} a rise and {_spelled(len(down))} an "
            f"easing, and the cost pressure that built through the quarter sits in the "
            f"feedstocks, which have not yet passed all of it on. The chains part company from "
            f"there."))
    elif up:
        parts.append(_body(
            f"We expect {next_period} to be firmer throughout. Every chain in this edition that "
            f"carries a forecast carries a rise, which is unusual and means the pressure is in "
            f"the chain rather than in any one plant."))
    elif down:
        parts.append(_body(
            f"We expect {next_period} to ease. Every chain in this edition that carries a "
            f"forecast gives back part of the quarter's gain, which usually means capacity "
            f"landing or an outage ending rather than demand falling away."))
    else:
        parts.append(_body(f"We expect {next_period} to hold close to where the quarter ended. "
                           f"No chain in this edition carries a move of more than a percent."))
    for chain in chains:
        parts.append(_h3(_named(chain["material"])))
        parts.append(_body(_chain_sentence(chain, next_period)))
    parts.append(_h3("What would change this"))
    if condition is not None and getattr(condition, "event", ""):
        parts.append(_body(
            f"One thing, and it is outside the chemistry. {condition.event} is the swing factor. "
            f"If it normalises sooner than we expect, every figure above is too high - the "
            f"feedstocks give back first and the raw materials follow with the usual lag. If it "
            f"widens instead, the easing we expect does not arrive and the chains keep climbing."))
    elif signals:
        parts.append(_body(
            f"The {_spelled(signals)} signals behind these figures are in the sections above, "
            f"each with the date it was reported. The ones marked as an indication are the ones "
            f"to re-read "
            f"first: they are what a producer or a trade source has stated and we have not yet "
            f"been able to confirm."))
    else:
        parts.append(_body(
            "Nothing was reported this quarter that the prices above do not already carry. The "
            "sharpest moves in these markets come from plant outages, energy and freight costs, "
            "and export swings, and they reach a forecast through the price as they land."))
    parts.append(_note("An outlook is a reading, not a forecast figure. The numbers it quotes are "
                       "the forecasts in the sections above; the sentences around them are ours."))
    return parts


# ------------------------------------------------------------------------------- the appendices
def _appendix_how_to_read(letter: str, **said) -> list[str]:
    """Appendix A, in the report's own house style. The wording is `how_to_read.blocks`.

    Stefan, 5 December 2026: *"The How to read this report part is not really something to start
    with. Put this in an Appendix."* It was the first eight pages of the edition; it is now the
    back of it, and the wording was rewritten with it so that it describes the report being read.
    """
    parts = [_h1(f"Appendix {letter}  How to read this report", page_break=True)]
    for kind, text in how_to_read.blocks(**said):
        if kind == "h1" or kind == "h2":
            parts.append(_h3(text))
        elif kind == "h3":
            parts.append(_h3(text))
        elif kind == "lead":
            parts.append(_lead(text))
        elif kind == "note":
            parts.append(_note(text, before=320))
        elif kind == "bullet":
            parts.append(_bullet(text))
        else:
            parts.append(_body(text))
    return parts


def _appendix_supply_record(letter: str, items, *, period: str) -> list[str]:
    """The dated evidence behind the introduction's reading of the quarter.

    These are the signals that name no single chemical, so they belong to the whole chain. The
    reading is in section 1.2, where a reader meets it before the numbers; the record is here,
    where it can be checked without standing between the reader and the first price. This is where
    forty repeated signals went: they were printed under every chemical in the edition.
    """
    return [
        _h1(f"Appendix {letter}  The quarter's supply-chain record", page_break=True),
        _body(f"The {_spelled(len(items))} item{'' if len(items) == 1 else 's'} behind the "
              f"reading in "
              f"section 1.2, newest first. Each names no single chemical, which is why it is told "
              f"once here rather than under each chain: a disruption to freight or to a shared "
              f"feedstock reaches every market in {period} alike."),
        *_signal_run(items, compact=True),
    ]


def _appendix_industry(letter: str, items, width: int, *, period: str) -> list[str]:
    return [
        _h1(f"Appendix {letter}  Products and technology this quarter", page_break=True),
        _body(f"{_opens(_spelled(len(items)))} "
              f"item{'' if len(items) == 1 else 's'} reported in {period} that name "
              f"no chemical in this edition and do not move a price this quarter, kept because "
              f"they say where the industry is going. They are listed once, not under each "
              f"chain."),
        _table(["Date", "What was reported"],
               [[mi_report.mi.format_development_date(one),
                 _p(_run(str(getattr(one, "development", "") or "").rstrip(".") + ".",
                         size=SMALL), after=0)]
                for one in items],
               [int(width * .16), int(width * .84)]),
    ]


def _appendix_coverage(letter: str, coverage: dict, in_this_edition: set[str],
                       width: int) -> list[str]:
    """"What this report covers": the group that was bought, and every chemical inside it.

    Stefan, 4 December 2026: *"I need to have a list of chemicals covered in each group."* A
    customer reading an edition of six markets cannot tell whether six is what they bought. So the
    group's own materials and their feedstocks are listed, and each one says where it stands. A
    chemical the customer is entitled to and we do not yet forecast is said plainly rather than
    left out: it is a fact about the product, and hiding it is how a sample report becomes a
    complaint.

    Three answers where the edition's builder said which chemicals it reads a price for, two where
    it did not. "Forecast in this edition" is a market with its own section above. "Priced, not yet
    forecast" is a market we read a published price for that has not earned a forecast. "Tracked in
    the chain" is a step we follow for its effect on cost and nobody quotes - a gas, a captive
    intermediate - and calling that one the same thing as TDI is what made the first draft of this
    page read as padding: thirty-five rows saying "in scope", three of them gases.

    The split is NOT taken from the route graph, which marks every one of the thirty-five
    `price_tracked`. It comes from `coverage["priced"]`, which the builder fills from the store.
    """
    if not coverage:
        return []
    name = str(coverage.get("name") or "")
    priced = coverage.get("priced")
    known = priced is not None
    priced = set(priced or ())
    parts = [_h1(f"Appendix {letter}  What this report covers", page_break=True)]
    line = " · ".join(part for part in (name, str(coverage.get("regions") or "")) if part)
    if line:
        parts.append(_p(_run(line, size=BODY, bold=True, color=BLUE), after=200,
                        rule_bottom=RULE))
    if coverage.get("said"):
        parts.append(_body(str(coverage["said"])))

    def stands(one: str, *, a_material: bool) -> str:
        if one in in_this_edition:
            return "Forecast in this edition"
        if not known:
            return "In scope"
        if one in priced:
            return "Priced, not yet forecast"
        return "In scope" if a_material else "Tracked in the chain"

    def rows(names, *, a_material: bool) -> list[list[str]]:
        return [[one, stands(one, a_material=a_material)] for one in names]

    materials = tuple(coverage.get("materials") or ())
    # The markets first, then the chain behind them: a reader looks for what they are buying
    # before what moves it. Alphabetical inside each run, and untouched where nobody said which.
    feeds = sorted(coverage.get("feedstocks") or (),
                   key=lambda one: (one not in in_this_edition and one not in priced, one))
    if not materials:
        parts.append(_body("This subscription covers the complete tracked catalogue: both foam "
                           "groups and every other material and feedstock we price. The chains in "
                           "this edition are the ones that carry a forecast today."))
        return parts
    parts.append(_h3("The raw materials"))
    parts.append(_table(["Material", "Where it stands"], rows(materials, a_material=True),
                        [int(width * .62), int(width * .38)]))
    if feeds:
        parts.append(_h3("Their feedstocks"))
        parts.append(_body("Every chemical upstream of the raw materials above, to the top of the "
                           "chain. These are what move the price of what you buy. The ones that "
                           "are markets in their own right come first; the one that does most to "
                           "set each material's cost is the one printed beside it in the edition."))
        parts.append(_table(["Feedstock", "Where it stands"], rows(feeds, a_material=False),
                            [int(width * .62), int(width * .38)]))
    parts.append(_note(("\"Priced, not yet forecast\" is a market we read a published price for "
                        "that does not yet hold enough history to be forecast; it joins the "
                        "edition as soon as it does. \"Tracked in the chain\" is a step we follow "
                        "for its effect on cost and nobody quotes a price for - a gas, or an "
                        "intermediate a plant makes and consumes itself. " if known else "")
                       + "Everything listed here belongs to this subscription. A market joins the "
                         "edition as soon as it holds enough price history to be forecast.",
                       before=160))
    return parts


def monitor_docx(chains, *, heading: str, subtitle: str, edition: str, customer: str = "",
                 today: date | None = None, assets: Path = ASSETS,
                 coverage: dict | None = None, period: str | None = None,
                 next_period: str | None = None, priced_from: date | None = None,
                 forecast_until: date | None = None, condition=None, backdrop=(),
                 industry=(), reading=None) -> bytes:
    """The Price Monitor edition: one quarter, one chain at a time, in the shape Stefan approved.

    CR-2026-11-26-01, fourth piece, reshaped on 5 December 2026. `chains` is what
    `monitor_chains.chains` builds, with the intelligence attached: for each chain a `material`
    entry, the `feedstock` entry that does most to set its cost or None, the `intelligence`
    payload for the material's own market, and the `signals` that name the chain's chemicals.
    An entry is what `forecast_docx` takes for one market - `market`, `history`, `forecast`,
    `currency`, `today_price`, `priced` and an optional `note`.

    What changed, and why, in Stefan's own order:

    * It is a QUARTERLY report, so nothing reaches further than one quarter either way. The
      prices start at `priced_from` (the quarter's first day by default) and the forecast stops at
      `forecast_until` (the end of the next quarter). The intelligence is cut the same way by the
      caller, which is the only thing that has the store open.
    * It opens with a CONTENTS table carrying page numbers - a Word field, filled in when the
      document opens, because where a section falls depends on the reader's fonts and printer.
    * It opens with an INTRODUCTION, not with the explainer. "How to read this report" is
      Appendix A.
    * "In this edition" carries the FEEDSTOCKS, one row each under their material, and narrative
      above the table.
    * Each chain is then read in five parts in one fixed order: the market intelligence, the raw
      material's price now, the feedstock's price now, the raw material's forecast, the
      feedstock's forecast. No nameplate capacity and no capacity pipeline: those stay on the
      Market Intelligence page, and Appendix A says so.
    * A short OUTLOOK for the whole of the next quarter closes it.

    The 57-page edition this replaces printed the chain-wide signals under every chemical that
    carried them - forty of them, three times over. They are read once in section 1.2 and
    recorded once in Appendix B. `condition`, `backdrop` and `industry` are those chain-wide
    parts: the supply-chain condition, the dated signals that name no single chemical and move a
    price, and the ones that name none and do not.
    """
    today = today or date.today()
    window = price_monitor.edition_window(today)
    period = period or window["period"]
    next_period = next_period or window["next_period"]
    since = priced_from if priced_from is not None else window["priced_from"]
    until = forecast_until if forecast_until is not None else window["forecast_until"]
    width = _content_width()
    chains = list(chains)
    backdrop, industry = list(backdrop or ()), list(industry or ())

    charts: dict[str, bytes] = {}
    parts = _cover(heading, subtitle, edition, customer, today, chains, period, next_period)
    parts.append(_h1("Contents", page_break=True, listed=False))
    parts.append(contents(width))
    parts.extend(_introduction(subtitle, period, next_period, since, today, chains, condition,
                               backdrop, reading))
    parts.extend(_in_this_edition(chains, width, period=period, next_period=next_period,
                                  priced_from=since, until=until))
    number = 2
    places = _places(chains)
    twice = _told_apart(chains)
    for chain in chains:
        number += 1
        material = chain["material"]
        parts.extend(_chain_block(number, chain, width=width, today=today, period=period,
                                  next_period=next_period, since=since, until=until,
                                  charts=charts,
                                  place=_place_of(material) if len(places) > 1 else "",
                                  terms=_terms(material)
                                  if (_named(material), _place_of(material)) in twice else ""))
    told = sum(len(chain.get("signals") or ()) for chain in chains)
    parts.extend(_outlook(number + 1, chains, next_period=next_period, condition=condition,
                          signals=told + len(backdrop)))

    # Every chemical the edition reached, materials and feedstocks alike, so the coverage appendix
    # can say which of the subscription's chemicals carry a forecast today.
    in_this_edition = {_named(chain[key]) for chain in chains for key in ("material", "feedstock")
                       if chain.get(key) is not None}
    in_this_edition.discard("")
    # The chain that moves most, for the worked example in Appendix A. A reader learning to read
    # a forecast learns nothing from "we expect about -1%": the example has to have a decision in
    # it, and the one chain in the edition with a decision in it is the one that moves.
    moving = [chain["material"] for chain in chains
              if _quarter_ahead(chain["material"], until) and _move(chain["material"]) is not None]
    first = max(moving, key=lambda entry: abs(_move(entry)), default=None)
    example = None
    if first is not None:
        now, last = _latest(first), _quarter_ahead(first, until)[-1]
        if now is not None:
            example = {"name": _named(first), "currency": str(first.get("currency") or ""),
                       "today": now[1], "forecast": last[1], "low": last[2], "high": last[3],
                       "month": last[0].strftime("%B %Y")}
    priced_day = next((str(chain["material"].get("priced") or "") for chain in chains), "")
    letters = iter("ABCDEFGH")
    closing = _appendix_how_to_read(
        next(letters), period=period, next_period=next_period, priced=priced_day,
        has_intelligence=bool(told or backdrop),
        paired=any(chain.get("feedstock") for chain in chains), example=example)
    if _recorded(backdrop, reading):
        closing += _appendix_supply_record(next(letters), backdrop, period=period)
    if industry:
        closing += _appendix_industry(next(letters), industry, width, period=period)
    # Which of the subscription's chemicals we read a published price for. It rides on the entries
    # because the gatherer that builds them is the only thing here that has the store open; an
    # edition built without it says "in scope" rather than guessing.
    said = [chain[key].get("priced_chemicals") for chain in chains
            for key in ("material", "feedstock")
            if chain.get(key) is not None and chain[key].get("priced_chemicals") is not None]
    covers = dict(coverage or {})
    if covers and said:
        covers["priced"] = {str(one).strip() for names in said for one in names}
    closing += _appendix_coverage(next(letters), covers, in_this_edition, width)
    # Short, because the footer carries it on every page beside the page number, and the long one
    # ran into "Page 4 of 26" with nothing between them.
    title = f"Price Monitor, {edition}"
    return _package("".join(parts + closing), title, None, assets, charts=charts)
