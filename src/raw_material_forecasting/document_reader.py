"""Reading the prices out of a document, so nobody has to map columns by hand.

Stefan, 7 October 2026, looking at the first version of the import screen with his own monitor
document loaded: six dropdowns to fill, every suggestion empty, fourteen rows read and none of them
complete. He was right. A form that asks a reader to describe their own document is not an import.

So the document goes to a model, which returns rows. Stefan settled on 5 October that the document
may leave the machine, and the key is the one PU ExpertCenter already uses.

The guard against an invented number is not trust, it is the quote. Every row must carry the exact
text it was read from, and a row whose quote is not found in the document is dropped before anybody
sees it. A model that makes a price up has to make up the sentence it came from as well, and that
is checkable. What survives is still a proposal: Stefan ticks each row, and the engine only stores
what he ticked.

Nothing here writes, and nothing here fills a blank. A field the document does not state comes back
empty and the row waits for a person, exactly as it does on the hand-mapped path.
"""
from __future__ import annotations

import json
import os
import re
from datetime import date
from typing import Any, Iterable

from raw_material_forecasting.price_import import (OBSERVATION_TYPES, ProposedRow, REQUIRED,
                                                   parse_day, parse_number)
from raw_material_forecasting.market_basis import canonical_basis
from raw_material_forecasting import units
from raw_material_forecasting import price_kinds

DEFAULT_MODEL = "gpt-4.1"
KEY_NAME = "OPENAI_API_KEY"
# Enough of a long report to hold its price tables; a monitor document runs to a few thousand words.
MAX_CHARACTERS = 120_000

# WHERE A ROW SAYS ITS GEOGRAPHY, AND WHAT KIND OF PRICE IT IS.
# Rules 6 and 7 were written for the date, and the geography is the same fault one field along.
# Measured 14 December 2026 on the 3 December Price Monitor. Its four table rows were read and
# stored; a fifth price sits in the prose of section 6:
#
#     PUdaily (30 November, secondary market reporting) lists Covestro Shanghai December TDI
#     opening guidance at CNY 16,700/t. ... This is opening guidance, not achieved pricing.
#
# The model quoted that sentence, read the number, the currency, the unit and the period, and
# answered geography null. `missing` came back as exactly ('geography',) - every other required
# field was already filled, basis by `canonical_basis` and the kind by `kind_of` - so one field
# held the whole price back. Rule 1 was doing it: it forbids reading a region out of the prose
# around a row, and nothing said that a row WHICH IS a sentence has that sentence as its own text.
# Rule 8 says it.
#
# The kind had to be settled in the same change, because filling the geography alone would have
# landed Covestro's guidance as `assessed` - the published headline line - next to PUdaily's
# actual East China market price. `price_kinds` keeps `ask` for exactly this ("a posting or an
# offer; nobody traded on it -> never published"), and the list of kinds in this prompt was still
# six of the pre-collapse seven, long after migration 0058 took the store to four. `kind_of` maps
# the old names through `WAS`, so nothing was broken by it; it simply never gave the model a word
# for what this number is.
#
# The other half of the fix is in the engine: `app/domain/origin.national` folded "Shandong,
# China" to China and left a bare "Shandong" alone, so the store holds one POLYETHER_POLYOL market
# called Shandong with a single reading in it. Without that half this row would land under a
# market called Shanghai, joined to nothing, which is the same thing again.
INSTRUCTIONS = """You are reading a document for a polyurethane raw-material price database.

Return every price observation the document states. One object per price, per region, per date.

Rules, in order of importance:
1. Never invent. Every field must come from the document. If the document does not state something,
   use null. Do not infer a currency, an Incoterm, a date or a region from the surrounding prose or
   from another row.
   A table's own column header is part of every row in that column, and is not another row. A
   column headed "CNY/t" states that each price under it is in CNY per t; a column headed
   "Price (USD/MT)" states USD and MT. Read the header for that row's currency and unit.
2. Quote. Every object must carry "quote": the exact run of characters from the document that the
   price was read from, copied character for character. A row without a verbatim quote is discarded.
3. A price range, such as a low and a high separated by a dash, is one observation: put the low in "price_low" and the high
   in "price_high". A single price goes in both.
4. Do not convert anything. Report the currency and the number as written.
5. Ignore tables that are not prices: source registers, coverage summaries, announcement logs
   describing a change without stating a price level.
6. A row states its date wherever it states it, which is often not a column of its own. A region
   cell reading "East China / end Nov" gives the region AND the period: the observation_date for
   that row is end November. Read it from whichever cell holds it, and put it in
   "observation_date" rather than leaving that null.
   The date column's own header can supply the year, e.g. "Observation 2026". Read each row's
   date separately; do not replace abbreviated dates in that column with the report's issue date.
7. A date saying when somebody looked is not when the price held. "Retrieved on", "accessed",
   "as of", "downloaded" and a report's own issue date describe the reading, not the market.
   Never answer with one in "observation_date". If the row names no period at all, use null and
   say so - a null is read correctly further on, and a wrong date is not.
8. A row read out of a sentence takes its fields from that sentence, geography included. A place
   named there is that row's geography even when it is written as part of a producer's or a
   plant's name: "lists Covestro Shanghai December TDI opening guidance at CNY 16,700/t" states
   Shanghai. That is the row's own text, not the prose around it, so rule 1 does not forbid it.
   Answer null only where the sentence names no place at all.

Fields per object:
  chemical          - the material as written, e.g. "Polyether polyol", "TDI", "Polymeric MDI"
  grade             - grade or specification if stated, else null
  geography         - the region, country or place as written, a place named inside the row's
                      own sentence included (rule 8)
  basis             - the Incoterm or delivery term if stated, else null
  observation_date  - as written, e.g. "Aug 2026", "30 Sep 2026"
  currency          - the currency code as written
  unit              - the unit as written, exactly as the document spells it
  price_low         - number only, no separators
  price_high        - number only, no separators
  observation_type  - what kind of price it is, one of:
                        assessed  a publisher's assessment of the market
                        contract  a price agreed between a buyer and a seller
                        deal      a trade that happened
                        ask       a posting, a list price, an offer or opening guidance; a number
                                  nobody has traded on
                      "Opening guidance", "list price", "posting", "offer" and "announced increase"
                      are asks however firmly they are written, and a document that calls a number
                      guidance rather than achieved pricing has made the kind plain. Choose only if
                      the document makes it plain, else null.
  publisher         - who published the price, if the document says
  quote             - the verbatim text

Answer with JSON only: {"rows": [ ... ]}."""


class ReaderUnavailable(RuntimeError):
    """No key, no package, or the model could not be reached. Said plainly on the screen."""


def api_key() -> str:
    return os.environ.get(KEY_NAME, "").strip()


def configured() -> bool:
    return bool(api_key())


def _document_text(document) -> str:
    """The document as the model sees it: its tables written out, then its running text."""
    parts: list[str] = []
    for sheet in getattr(document, "tables", []) or []:
        parts.append(f"### {sheet.name}")
        parts.append(" | ".join(sheet.columns))
        for row in sheet.rows:
            parts.append(" | ".join(row))
        parts.append("")
    text = (getattr(document, "text", "") or "").strip()
    if text:
        parts.append("### text")
        parts.append(text)
    return "\n".join(parts)[:MAX_CHARACTERS]


def _normalise(raw: dict[str, Any], haystack: str, *, year: int | None = None) -> ProposedRow | None:
    """One answered object as a proposed row, or nothing if its quote is not in the document."""
    quote = str(raw.get("quote") or "").strip()
    if not quote or _flatten(quote) not in haystack:
        return None
    values: dict[str, Any] = {}
    for field_name, key in (("chemical", "chemical"), ("geography", "geography"),
                            ("basis", "basis"), ("packaging", "packaging"),
                            ("currency", "currency"), ("unit", "unit")):
        value = str(raw.get(key) or "").strip()
        if value and value.lower() not in ("null", "none", "not stated", "n/a", "-"):
            values[field_name] = value
    day = parse_day(str(raw.get("observation_date") or ""), year=year)
    if day:
        values["observation_date"] = day
    low = parse_number(str(raw.get("price_low") if raw.get("price_low") is not None else ""))
    high = parse_number(str(raw.get("price_high") if raw.get("price_high") is not None else ""))
    prices = [value for value in (low, high) if value]
    if prices:
        # A range is one market with two ends. The midpoint is what a series carries.
        values["price"] = sum(prices) / len(prices)
        # THE ENDS, AS NUMBERS - NOT ONLY AS PROSE INSIDE THE QUOTE.
        # This used to stop at the midpoint, on the reasoning that the ends "stay in the quote
        # beside it so nothing is hidden". They were hidden: the quote is free text, and no chart,
        # no band and no query can read a number out of it. The store has carried `price_low` and
        # `price_high` the whole time - 13,826 ICIS readings use them, and the import path already
        # maps them to `price_min` and `price_max` - so the ends were being dropped on the one
        # step between a reader that reads them and a store that wants them.
        # Measured 13 December 2026: every one of the 81 hand-imported readings in the store had
        # both ends null. The 3 December Price Monitor quotes pure MDI China at 20,200-20,600 and
        # the model returned both; 20,400 was stored alone, and the width of that market - how
        # far apart the ends were - was gone. A midpoint read back later looks like a firm price.
        values["price_low"] = min(prices)
        values["price_high"] = max(prices)
    kind = str(raw.get("observation_type") or "").strip()
    # A published price is a market price unless the document says it is something else. The model
    # is told to name a kind only when the document makes it plain, which it almost never does, so
    # every row arrived without one and was held back: 23 of 23 on the 6 October 2026 Price
    # Monitor, and not one import ever reached the store. Stefan's rule for the whole application:
    # no gates that make no sense. The kind stays editable on screen.
    values["observation_type"] = price_kinds.kind_of(kind)
    # No Incoterm in the document is a fact about the quote, not a gap in it. Stefan, 19 October
    # 2026: keep the price under Unspecified rather than drop it. Editable on screen.
    # A delivery term is one of a known set or it is Unspecified, never the document's own prose.
    # The Price Monitor of 20 October 2026 proposed "delivery: Linyi; formal Incoterm n/s", and
    # `commercial_basis` is part of an identity's comparability group - that wording would have
    # opened a market holding one price, joined to nothing. The wording itself is not lost: it is
    # in the quote beside the row. Stefan, 22 October 2026: "Inventing new Terms (the only other
    # real INCO term allowed is Unspecified)."
    values["basis"] = canonical_basis(values.get("basis", ""))
    # Every spelling of a metric tonne becomes the one token the store keeps, which `units`
    # decides - this module used to keep a seventh-spelling list of its own, two spellings short
    # of the store's.
    values["unit"] = units.canonical_unit(values.get("unit", ""))
    problems: list[str] = []
    if low and high and high < low:
        problems.append("the range reads high to low")
    missing = tuple(name for name in REQUIRED if not values.get(name))
    row = ProposedRow(values=values, source_row=0, missing=missing, problems=tuple(problems))
    row.values["quote"] = quote
    row.values["publisher"] = str(raw.get("publisher") or "").strip()
    row.values["grade"] = str(raw.get("grade") or "").strip()
    return row


UNSPECIFIED_BASIS = "UNSPECIFIED"
UNSPECIFIED_BASIS_WORDS = {"not stated", "not specified", "unspecified", "unknown", "n/a", "na", "none", "-"}


def _flatten(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _numeric_day_parts(text: str) -> tuple[int, int, int | None] | None:
    match = re.fullmatch(r"(\d{1,2})([-/.])(\d{1,2})(?:\2((?:19|20)\d{2}))?", text)
    if not match:
        return None
    return int(match[1]), int(match[3]), int(match[4]) if match[4] else None


def _ordered_day(first: int, second: int, year: int | None, order: str | None) -> str | None:
    if not year or not order:
        return None
    month, day = (first, second) if order == "MD" else (second, first)
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def _quoted_observation_day(document, quote: str, *, year: int | None) -> tuple[str | None, bool]:
    """The observation-date cell belonging to the quoted row, when it is unambiguous.

    A column of 12-11, 12-14 and 12-15 establishes month-day order, with its header supplying
    the year. A lone 12-11 does not. A quote shared by differently dated rows does not identify
    a date either. The boolean distinguishes those cases from a quote with no date column.
    """
    quoted = _flatten(quote)
    candidates: list[str | None] = []
    for sheet in getattr(document, "tables", []) or []:
        for column, header in enumerate(sheet.columns):
            heading = _flatten(header)
            label = _flatten(re.sub(r"\b(?:20\d{2}|yyyy|mm|dd)\b|[-/_.():]", " ",
                                    heading, flags=re.I)).lower()
            if label not in {"observation", "observation date", "observation period", "obs",
                             "obs date", "date", "period", "month", "datum"}:
                continue
            header_year = re.search(r"\b(20\d{2})\b", heading)
            column_year = int(header_year.group(1)) if header_year else year
            orders = set()
            for cells in sheet.rows:
                if column >= len(cells):
                    continue
                numeric = _numeric_day_parts(str(cells[column]).strip())
                if numeric:
                    first, second, own_year = numeric
                    possible = {order for order in ("MD", "DM")
                                if _ordered_day(first, second, own_year or column_year, order)}
                    if len(possible) == 1:
                        orders.update(possible)
            if re.search(r"MM[-/.]DD", heading, re.I):
                order = "MD"
            elif re.search(r"DD[-/.]MM", heading, re.I):
                order = "DM"
            else:
                order = next(iter(orders)) if len(orders) == 1 else None
            for cells in sheet.rows:
                written_row = _flatten(" | ".join(cells))
                if not quoted or not (quoted in written_row or written_row in quoted):
                    continue
                if column >= len(cells) or not str(cells[column]).strip():
                    candidates.append(None)
                    continue
                written_day = str(cells[column]).strip()
                numeric = _numeric_day_parts(written_day)
                if numeric:
                    first, second, own_year = numeric
                    parsed = _ordered_day(first, second, own_year or column_year, order)
                else:
                    parsed = parse_day(written_day, year=column_year)
                candidates.append(parsed)
    if not candidates:
        return None, False
    unique = set(candidates)
    return (next(iter(unique)) if len(unique) == 1 else None), True


def stated_day(document) -> str:
    """The day the document says it was written, or "" when it says nothing.

    WHY THIS COMES BEFORE THE FILE NAME. A row the model dated null falls back to the document's
    own day, and that used to be read from the file name alone. A file name is when the report was
    issued or retrieved; it is not when the prices in it held.

    Measured 13 December 2026 on "2026-12-03 - Global PU Raw Material Price Monitor.docx". The
    model returned observation_date null for three of its four prices - correctly, because their
    period is written inside the region cell, "East China / end Nov", not in a date column. The
    fallback then stamped all three 3 December. The document itself says, in as many words:

        All observations below were retrieved on 3 December. Publication date: 30 November 2026.

    and lists both its sources as 30 November. The fourth row, "China / 30 Nov", was dated 30
    November and was right. So an end-November price was filed in December, three times, and
    `supply_conditions.day_of_document` could have said 30 November all along - the register has
    been caching exactly that for this file since the night it arrived.

    Imported here rather than at the top of the module to keep the price reader free of the
    supply-conditions import chain, which is the same reason `document_identity` takes its day
    reader as an argument.
    """
    try:
        from raw_material_forecasting import supply_conditions
        return supply_conditions.day_of_document(document) or ""
    except Exception:
        # A document whose day cannot be read is not a document that cannot be priced.
        return ""


def rows_from_answer(answer: str, document) -> list[ProposedRow]:
    """The model's answer as proposed rows, with every unquoted row dropped.

    Split out from the call so the checking can be tested without a network and without a key.
    """
    try:
        payload = json.loads(answer)
    except json.JSONDecodeError as exc:
        raise ReaderUnavailable(f"the reader's answer was not readable: {exc}") from exc
    haystack = _flatten(_document_text(document))
    # A price the document quotes without its own date carries the document's day: what the report
    # says about itself first, and only then the date its file name leads with
    # ("2026-10-06 - Global PU Raw Material Price Monitor.docx"). Still editable on screen.
    document_day = stated_day(document) or document_date(getattr(document, "name", "") or "")
    # A report writes its periods without a year, because the year is in its own header: the
    # Price Monitor of 3 December 2026 dates its four prices "end Nov" and "30 Nov". The report's
    # own year settles those.
    # That year was added when this was first chased, and it was not enough. The model never
    # answered "end Nov" at all: the period sits inside the region cell, nothing told the model a
    # date could live there, so it answered null - correctly - and three prices fell through to
    # the line below and were stamped with the file name, 3 December. Both halves are fixed now:
    # rules 6 and 7 tell the model where a date hides and which dates are not one, and
    # `stated_day` reads what the report says about itself before anybody reads its file name.
    document_year = int(document_day[:4]) if document_day else None
    out: list[ProposedRow] = []
    for index, raw in enumerate(payload.get("rows") or [], start=1):
        if not isinstance(raw, dict):
            continue
        row = _normalise(raw, haystack, year=document_year)
        if row is None:
            continue
        quoted_day, has_quoted_date = _quoted_observation_day(
            document, row.values["quote"], year=document_year)
        if has_quoted_date:
            row.values.pop("observation_date", None)
            if quoted_day:
                row.values["observation_date"] = quoted_day
            row.missing = tuple(name for name in REQUIRED if not row.values.get(name))
        elif not row.values.get("observation_date") and document_day:
            row.values["observation_date"] = document_day
            row.missing = tuple(name for name in row.missing if name != "observation_date")
        row.source_row = index
        out.append(row)
    return out


def document_date(name: str) -> str | None:
    """The day a file name leads with, as ISO, or None."""
    match = re.match(r"\s*(20\d{2})[-_.](\d{2})[-_.](\d{2})", str(name or ""))
    if not match:
        return None
    try:
        from datetime import date
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3))).isoformat()
    except ValueError:
        return None


def read_rows(document, *, model: str = DEFAULT_MODEL, client=None) -> list[ProposedRow]:
    """Ask the model for every price in this document. `client` is for tests."""
    body = _document_text(document)
    if not body.strip():
        return []
    if client is None:
        key = api_key()
        if not key:
            raise ReaderUnavailable(
                f"{KEY_NAME} is not set in the engine's environment, so the document cannot be "
                "read automatically. The columns can still be mapped by hand below.")
        try:
            from openai import OpenAI
        except ModuleNotFoundError as exc:
            raise ReaderUnavailable(
                "the openai package is not installed in this environment") from exc
        client = OpenAI(api_key=key)
    try:
        answer = client.chat.completions.create(
            model=model,
            response_format={"type": "json_object"},
            temperature=0,
            messages=[{"role": "system", "content": INSTRUCTIONS},
                      {"role": "user", "content": body}],
        )
        text = answer.choices[0].message.content
    except ReaderUnavailable:
        raise
    except Exception as exc:
        raise ReaderUnavailable(f"the reader could not be reached: {exc}") from exc
    return rows_from_answer(text or "{}", document)
