"""What is now true, beside what happened.

The intake answers one question well. A report is found, read, and its items land in
`briefing_register.csv` and from there in `event_record`: *what happened*. Nothing carried the
answer into the files that say *what is now true* - the capacity rosters and the pipelines the
Market Intelligence page and the engine's own map both read.

The case that showed it (CR, 13 December 2026): the Price Monitor of 18 November carried BASF
inaugurating the expanded Geismar MDI site at about 600 kt on 11 November, confirmed, off the
producer's own announcement. The register held it from 25 November. `pmdi_north_america_capacity.csv`
went on saying 400 kt with a note that the site was "expanding to 600", and the pipeline went on
counting the same 200 kt as still to come.

This module is the missing stage. It reads the register - it does not read documents, and it is not
a second intake - and for each item asks three things in order:

    classify    is this a structural event at all, and of which kind
    resolve     which plant on which roster is it about
    decide      what, if anything, that changes in the master data

Three kinds of event are kept apart because they change different things:

    a temporary event (maintenance, an outage)   an availability record. Nameplate is untouched.
    a planned change (announced, being built)    the pipeline. Nameplate is untouched.
    a completed change (running)                 the capacity roster, and the pipeline line it was.

Nothing is written on a guess. An event that is confirmed and clear is applied; one that looks
structural and cannot be placed safely becomes a review item that says exactly what is missing,
and a person's answer to it is read on the next run. Every write is recorded in
`structural_change_history.csv` with the old value beside the new one, and the three files of a
change are replaced together or not at all.

Nameplate is not production. Nothing here says a plant runs at its nameplate, sells it, or exports
it; the history records installed capacity and leaves utilisation where it is: unknown until
something says otherwise.
"""
from __future__ import annotations

import csv
import hashlib
import io
import os
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable, Sequence

from . import intelligence_register as register
from .chemicals import canonical_code

HISTORY = "structural_change_history.csv"
REVIEW = "structural_review.csv"
AVAILABILITY = "structural_availability.csv"

CAPACITY_COLUMNS = ("plant", "province", "owner", "owner_group", "kt", "note", "source",
                    "internal_note")
PIPELINE_COLUMNS = ("owner", "site", "province", "kt", "due", "status", "note")

HISTORY_COLUMNS = (
    "change_id", "chemical", "geography", "company", "site", "field", "old_value", "new_value",
    "master_delta", "unit", "source_old_value", "source_new_value", "source_delta",
    "effective_date", "announcement_date", "event_type", "event_status", "disposition",
    "pipeline_kt_closed", "pipeline_kt_added", "source_document", "source_url", "evidence_type",
    "evidence_rank", "confidence", "headline", "quote", "supporting_documents",
    "superseded_evidence", "evidence_keys", "reconciled_at", "reconciliation_method",
    "previous_master_source", "new_master_source",
)
REVIEW_COLUMNS = (
    "key", "state", "opened_on", "chemical", "geography", "company", "site", "event_type",
    "question", "headline", "document", "event_date", "proposed_kt", "answer", "answer_plant",
    "answer_kt", "answer_note", "answered_on",
)
AVAILABILITY_COLUMNS = (
    "key", "chemical", "geography", "company", "site", "event_type", "kt_affected", "nameplate_kt",
    "out_from", "out_to", "confidence", "headline", "source_document", "recorded_on",
)

# ---------------------------------------------------------------------------------- vocabulary

CAPACITY, OPERATIONS, TRADE, FEEDSTOCK = "capacity", "operations", "trade", "feedstock"

# Dispositions, as the change request names them.
NO_CHANGE = "NO_CHANGE"
UPDATE_ACTIVE_CAPACITY = "UPDATE_ACTIVE_CAPACITY"
ADD_PIPELINE_PROJECT = "ADD_PIPELINE_PROJECT"
UPDATE_PIPELINE_STATUS = "UPDATE_PIPELINE_STATUS"
PIPELINE_TO_ACTIVE = "PIPELINE_TO_ACTIVE"
CLOSE_CAPACITY = "CLOSE_CAPACITY"
TEMPORARY_UNAVAILABLE_CAPACITY = "TEMPORARY_UNAVAILABLE_CAPACITY"
REVIEW_REQUIRED = "REVIEW_REQUIRED"
WRITES = (UPDATE_ACTIVE_CAPACITY, ADD_PIPELINE_PROJECT, UPDATE_PIPELINE_STATUS,
          PIPELINE_TO_ACTIVE, CLOSE_CAPACITY, TEMPORARY_UNAVAILABLE_CAPACITY)

# Project status, in the order a project moves through it.
ANNOUNCED, UNDER_CONSTRUCTION, COMMISSIONING = "ANNOUNCED", "UNDER_CONSTRUCTION", "COMMISSIONING"
COMPLETED, ACTIVE, CLOSED = "COMPLETED", "ACTIVE", "CLOSED"
_PIPELINE_ORDER = {"FORECAST": 0, "PLANNED": 0, "ANNOUNCED": 0, "APPROVED": 0,
                   "APPROVED, MULTI-YEAR": 0, "UNDER_CONSTRUCTION": 1, "COMMISSIONING": 2}

# The evidence hierarchy for structural capacity. Lower is stronger.
PRODUCER, PUBLISHER, SECONDARY = 1, 5, 6
_EVIDENCE_WORDS = {PRODUCER: "Primary producer announcement",
                   PUBLISHER: "Market-intelligence report",
                   SECONDARY: "Secondary reporting"}

# A change this large is not taken from one market report alone.
MAJOR_KT, MAJOR_SHARE = 100.0, 0.25
# Two reports of a change at one plant within this many days are the same change.
SAME_CHANGE_DAYS = 90

# The rosters carry MDI as one figure per plant - the capacity tables they were built from do not
# split polymeric from pure - so both chemicals are reconciled against the one MDI roster.
_ROSTER_FAMILY = {"PMDI": "pmdi", "PURE_MDI": "pmdi", "MDI": "pmdi", "POLYMERIC_MDI": "pmdi",
                  "TDI": "tdi", "POLYETHER_POLYOL": "polyether_polyol"}
_FAMILY_CODE = {"pmdi": "PMDI", "tdi": "TDI", "polyether_polyol": "POLYETHER_POLYOL"}
_FAMILY_WORDS = (("pmdi", re.compile(r"\b(?:p?mdi|methylene diphenyl)\b", re.I)),
                 ("tdi", re.compile(r"\b(?:tdi|toluene diisocyanate)\b", re.I)),
                 ("polyether_polyol", re.compile(r"\bpolyether polyols?\b", re.I)))
_GEOGRAPHY_SLUG = {"north america": "north_america", "united states": "north_america",
                   "usa": "north_america", "us": "north_america", "china": "china",
                   "europe": "europe"}
_GEOGRAPHY_NAME = {"north_america": "North America", "china": "China", "europe": "Europe"}


def _words(*fragments: str) -> "re.Pattern[str]":
    return re.compile(r"\b(?:" + "|".join(fragments) + r")\b", re.I)


_CAPACITY_CUE = _words(r"capacit\w+", "nameplate", r"expan\w+", r"debottleneck\w*",
                       r"new (?:\w+ ){0,3}(?:plant|line|unit|facility|complex)",
                       r"(?:plant|line|unit|facility|complex|site)\b")
_RUNNING = _words(r"inaugurat\w+", r"start(?:ed|s)?[- ]?up", r"came on[- ]?(?:stream|line)",
                  r"on[- ]stream", r"brought on[- ]?(?:stream|line)", "commissioned",
                  r"(?:started|began|begun|commenced|entered) (?:commercial )?(?:production|operations?)",
                  "now operational", "in operation", "is operating", r"open(?:s|ed)")
_FUTURE = _words("will", r"plans?", "planned", "planning", "expected", r"expects?", "scheduled",
                 "due", "to be", "targeted", r"targets?", r"aims?", r"intends?", "proposed",
                 "slated", "would", "could", "may", "on track")
_BUILT_ONLY = _words(r"construction (?:was |has been |is )?complet\w+", r"mechanical(?:ly)? complet\w+")
_COMMISSIONING = _words("commissioning", r"trial (?:runs?|production)", "start-up phase")
_BUILDING = _words("under construction", r"construction (?:has |had )?(?:began|begun|started)",
                   "construction is under ?way", "broke ground", "groundbreaking", "is building",
                   "being built")
_ANNOUNCED = _words(r"plans? to", "planned", r"will (?:build|expand|add|invest|construct)",
                    r"announc\w+", "approved", "final investment decision", "fid",
                    r"to (?:build|expand|construct)", "feasibility", "proposed", r"intends? to")
_EXPANSION = _words(r"expan\w+", r"debottleneck\w*", r"capacity (?:increase|addition|rise)",
                    r"(?:increas|rais|lift|doubl)\w* (?:\w+ ){0,5}capacity",
                    r"new (?:\w+ ){0,3}(?:plant|line|unit|facility|complex)", "additional capacity")
_NEW_PLANT = _words(r"new (?:\w+ ){0,3}(?:plant|facility|complex)", "greenfield")
_DEBOTTLENECK = _words(r"debottleneck\w*")
_CLOSURE = _words(r"permanent(?:ly)? (?:clos|shut)\w*", r"clos(?:e|es|ed|ing|ure) (?:of )?(?:its |the )?"
                  r"(?:\w+ ){0,4}(?:plant|line|unit|facility|site|production)",
                  r"ceas(?:e|ed|es|ing) (?:\w+ ){0,3}production", r"decommission\w*",
                  r"exit(?:s|ed|ing)? (?:\w+ ){0,3}production", "shut down permanently")
_WRITE_OFF = _words("written off", r"write-?offs?", r"writes? off")
_REDUCTION = _words(r"(?:reduc|cut|lower)\w* (?:\w+ ){0,5}(?:nameplate|capacity)",
                    r"capacity (?:cut|reduction)", r"mothball\w*")
_FORCE_MAJEURE = _words("force majeure")
_UNPLANNED = _words("unplanned", r"outages?", r"explosions?", r"fires?", "technical failure",
                    r"tripp?ed", r"leaks?")
_MAINTENANCE = _words("maintenance", r"turnarounds?", r"overhauls?")
_RESTART = _words(r"restart\w*", r"resum(?:e|ed|es|ing) (?:\w+ ){0,2}(?:production|operations?)",
                  "back on stream", "back online")
_REDUCED_RATE = _words(r"reduced (?:operating )?rates?", r"(?:cut|cutting|lowered|reduced) "
                       r"(?:\w+ ){0,2}(?:operating )?rates?", r"curtail\w*",
                       r"run(?:ning|s)? at (?:about |around )?\d+ ?%")
_SHUTDOWN = _words(r"shut ?downs?", r"shuts? down", r"halt(?:ed|s)?", r"idled?", "offline",
                   "taken down")
_ANTI_DUMPING = _words(r"anti-?dumping", "countervailing")
_IMPORT_RESTRICTION = _words(r"import (?:ban|restrictions?|quotas?|licen[cs]\w+|curbs?)")
_EXPORT_RESTRICTION = _words(r"export (?:ban|restrictions?|quotas?|controls?|licen[cs]\w+|curbs?)")
_TRADE_MEASURE = _words(r"tariffs?", r"dut(?:y|ies)", "safeguard", "sanctions?")
_FEEDSTOCK = _words("toluene", "benzene", "aniline", "chlorine", "propylene oxide", "naphtha",
                    "nitric acid", "ethylene oxide")
_DISRUPTION = _words(r"shortages?", r"disrupt\w+", r"outages?", "force majeure", r"curtail\w*")
_HEDGED = _words("is reported", "are reported", "reportedly", "according to", "is said",
                 "sources say", "market sources", "is understood", r"rumou?r\w*", "unconfirmed")
_SAYS_SO = _words(r"the company (?:reports?|said|says|announced|confirmed|stated|states)",
                  r"(?:said|announced|confirmed|stated) (?:in|on) (?:a|its) (?:press |news )?"
                  r"(?:release|statement|announcement)")
_GROUP_TOTAL = _words("group", r"global(?:ly)?", "worldwide", "company-wide", r"across (?:its|all)",
                      "combined", "regional", "in the region", r"(?:north )?american capacity",
                      "european capacity", "asian capacity", "chinese capacity")

_FIGURE = re.compile(
    r"(?<![\w.,/$€£])(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*-?\s*(million|thousand)?\s*"
    r"(kt(?:pa|/y(?:ear|r)?|/a)?|ktpa|(?:metric\s+)?(?:tons?|tonnes?)(?:\s*(?:per|/|a)\s*"
    r"(?:year|annum|yr|y|a))?|t/y(?:ear|r)?|tpa|万吨)(?![A-Za-z])", re.I)
_FROM_TO = re.compile(r"\bfrom\s+(?:about |approximately |around |some |roughly )?(?P<old>[\d.,]+)"
                      r"[^.;]{0,60}?\bto\s+(?:about |approximately |around |some |roughly )?"
                      r"(?P<new>[\d.,]+)", re.I)
_APPROX = re.compile(r"(?:about|approximately|around|roughly|some|nearly|almost|circa|~)\s*$", re.I)
_BEFORE_DELTA = re.compile(r"\b(?:by|adds?|adding|added|additional|extra|another|increase of|"
                           r"expansion of|more than)\s+(?:about |approximately |around |roughly |"
                           r"some |nearly |almost )?$", re.I)
_BEFORE_OLD = re.compile(r"\bfrom\s+(?:about |approximately |around |roughly |some |nearly |"
                         r"almost )?$", re.I)
_BEFORE_TOTAL = re.compile(r"\b(?:to|total(?:ling|ing)?|reach(?:es|ed|ing)?|capacity of|capacity is|"
                           r"capacity at|capacity stands at)\s+(?:about |approximately |around |"
                           r"roughly |some |nearly |almost )?$", re.I)
# "No confirmed European shutdowns" is a statement that nothing happened.
_NEGATED = re.compile(r"^\s*(?:no|not|none)\b|\bno (?:confirmed|broad|new|evidence)\b|\bdoes not point to\b", re.I)
# A phase or a line of a plant is part of it, and how large a part is not ours to assume.
_PART_OF_PLANT = re.compile(r"\b(?:phase|line|train|unit)\s+(?:[IVX]+|\d+|one|two|three|four)\b", re.I)
_DURATION = re.compile(r"\b(\d{1,3})[- ](day|week|month)s?\b", re.I)
_YEAR = re.compile(r"\b(?:in|by|for|during|from)\s+(?:the\s+)?(?:(?:first|second|third|fourth|"
                   r"q[1-4])\s+(?:quarter|half)\s+(?:of\s+)?)?(20[2-4]\d)\b", re.I)
_SITE_NAMED = re.compile(r"\b(?:at|in)\s+([A-Z][A-Za-zÀ-ɏ'-]+(?:\s+[A-Z][A-Za-zÀ-ɏ'-]+)?)")
_NOT_A_SITE = {"January", "February", "March", "April", "May", "June", "July", "August",
               "September", "October", "November", "December", "China", "Europe", "Asia",
               "North America", "America", "India", "Q1", "Q2", "Q3", "Q4", "The", "This"}


# ------------------------------------------------------------------------------- the event

@dataclass
class Event:
    """One register item read as a structural event."""

    entry: Any
    key: str
    structural_class: str
    event_type: str
    status: str = ""
    new_total: float | None = None      # what the source says the plant now is
    delta: float | None = None          # what the source says was added or removed
    old_total: float | None = None      # what the source says it was before
    approximate: bool = False
    figure_unclear: str = ""            # why no figure could be relied on, where one was needed
    may_be_group_total: bool = False
    evidence_rank: int = PUBLISHER
    days_out: int | None = None
    due: str = ""

    @property
    def text(self) -> str:
        return _text_of(self.entry)

    @property
    def confirmed(self) -> bool:
        return str(getattr(self.entry, "confidence", "")).strip().upper() == register.CONFIRMED

    @property
    def effective(self) -> date | None:
        return _day(getattr(self.entry, "event_date", ""))

    @property
    def reported(self) -> date | None:
        return _day(getattr(self.entry, "reported", ""))

    @property
    def document(self) -> str:
        return str(getattr(self.entry, "document", "") or "").strip()


@dataclass
class Decision:
    event: Event
    disposition: str
    reason: str = ""
    chemical: str = ""
    geography: str = ""
    company: str = ""
    site: str = ""
    old_kt: float | None = None
    new_kt: float | None = None
    question: str = ""
    method: str = "AUTOMATIC"
    duplicate_of: str = ""              # the change this is further evidence for
    # What `_apply` needs, kept out of the public face of the decision.
    market: Any = None
    plant_rows: list[int] = field(default_factory=list)
    pipeline_rows: list[int] = field(default_factory=list)
    superseded: list[str] = field(default_factory=list)


@dataclass
class Report:
    """What one run did. Returned rather than raised, whatever happened."""

    read: int = 0
    structural: int = 0
    decisions: list[Decision] = field(default_factory=list)
    applied: list[Decision] = field(default_factory=list)
    review: list[Decision] = field(default_factory=list)
    error: str = ""

    def count(self, disposition: str) -> int:
        return sum(1 for one in self.decisions if one.disposition == disposition)

    def summary(self) -> str:
        if self.error:
            return f"Structural reconciliation did not run: {self.error}"
        parts = [f"{len(self.applied)} applied"] if self.applied else []
        if self.review:
            parts.append(f"{len(self.review)} waiting for a person")
        return ("Structural reconciliation: " + (", ".join(parts) or "nothing to change")
                + f" ({self.structural} structural of {self.read} items read).")


# ------------------------------------------------------------------------------- small helpers

def _day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value or "").strip()[:10])
    except ValueError:
        return None


def _text_of(entry: Any) -> str:
    # Each field is its own sentence. A headline carries no full stop, and run into the paragraph
    # after it "BASF opens the expansion" would borrow the "could" of the sentence that follows.
    parts = [str(getattr(entry, name, "") or "").strip() for name in ("headline", "context", "quote")]
    return " ".join(part if part[-1] in ".;!?" else part + "." for part in parts if part)


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower()).strip("_")


def _number(value: Any) -> float | None:
    text = str(value or "").replace(",", "").strip()
    try:
        return float(text) if text else None
    except ValueError:
        return None


def _kt(value: float | None) -> str:
    if value is None:
        return ""
    return str(int(round(value))) if abs(value - round(value)) < 0.05 else f"{value:.1f}"


def _named(name: str, text: str) -> bool:
    name = str(name or "").strip()
    if len(name) < 2:
        return False
    return re.search(r"(?<![A-Za-z0-9])" + re.escape(name) + r"(?![A-Za-z0-9])", text, re.I) is not None


def event_key(entry: Any) -> str:
    """The same statement out of the same document, as the register itself keys it."""
    which = (str(getattr(entry, "document_sha", "") or "").strip().lower()
             or str(getattr(entry, "document", "") or "").strip().lower())
    headline = str(getattr(entry, "headline", "") or "").strip().lower()
    return hashlib.sha1(f"{which}|{headline}".encode("utf-8")).hexdigest()[:14]


def _sentences(text: str) -> list[str]:
    # A full stop inside a number or an abbreviation is not the end of a sentence.
    return [part.strip() for part in re.split(r"(?<=[a-z0-9\)])[.;]\s+(?=[A-Z])", text) if part.strip()]


# ------------------------------------------------------------------------------- 1. classify

def _figures(text: str) -> list[tuple[float, str, bool, str]]:
    """Every capacity figure in the text: (kt, role, approximate, the sentence it is in).

    A figure counts only inside a sentence that is about capacity. "Exports of 30,000 tons" is a
    tonnage and is not a plant.
    """
    found = []
    for sentence in _sentences(text):
        if not _CAPACITY_CUE.search(sentence):
            continue
        for match in _FIGURE.finditer(sentence):
            value = _number(match.group(1))
            if value is None:
                continue
            scale, unit = (match.group(2) or "").lower(), match.group(3).lower()
            if unit == "万吨":
                kt = value * 10
            elif unit.startswith("kt"):
                kt = value
            else:
                kt = value * {"million": 1e6, "thousand": 1e3}.get(scale, 1.0) / 1000.0
            if not 5 <= kt <= 6000:
                continue        # a cargo, a truckload, or a typing error - not a plant
            before = sentence[:match.start()]
            if _BEFORE_OLD.search(before):
                role = "OLD"
            elif _BEFORE_DELTA.search(before):
                role = "DELTA"
            elif _BEFORE_TOTAL.search(before):
                role = "TOTAL"
            elif re.search(r"\btotal\b", sentence, re.I):
                role = "TOTAL"
            elif re.match(r"\s*-?\s*(?:line|unit|plant|expansion|project|facility)\b",
                          sentence[match.end():], re.I):
                role = "DELTA"
            else:
                role = "UNKNOWN"
            found.append((kt, role, bool(_APPROX.search(before)), sentence))
    return found


def _evidence_rank(entry: Any, text: str) -> int:
    """Who is speaking. A producer announcing its own plant outranks anybody reporting on it."""
    if register.names_a_source(text) or str(getattr(entry, "attribution", "") or "").strip():
        return PUBLISHER
    if _HEDGED.search(text):
        return SECONDARY
    headline = str(getattr(entry, "headline", "") or "")
    # The producer is the subject of its own sentence and the sentence is in the active voice:
    # "BASF completed and inaugurated", "Covestro started up". Or the item says outright that the
    # company is the one reporting.
    if _SAYS_SO.search(text) or re.match(
            r"\s*[A-Z][\w&.-]*(?:\s+[A-Z][\w&.-]*){0,2}\s+(?:has |have )?(?:completed|inaugurated|"
            r"started|commissioned|announced|confirmed|opened|closed|declared|began|restarted)\b",
            headline):
        return PRODUCER
    return PUBLISHER


def classify(entry: Any) -> Event | None:
    """One register item as a structural event, or None where it is not one.

    Read from the item's own words - the headline, why it matters, and the passage it was read
    from - because the stored `kind` is a guess made at import and is wrong often enough to matter:
    the Geismar inauguration is stored as "Product".
    """
    text = _text_of(entry)
    if not text:
        return None
    headline = str(getattr(entry, "headline", "") or "")
    if _NEGATED.search(headline):
        return None
    made = dict(entry=entry, key=event_key(entry), evidence_rank=_evidence_rank(entry, text))

    def running(sentences: Iterable[str]) -> bool:
        return any(_RUNNING.search(s) and not _FUTURE.search(s) for s in sentences)

    sentences = _sentences(text)
    # Operations first where the HEADLINE says so: a plant restarting after maintenance mentions
    # its capacity, and is not a capacity event.
    if _FORCE_MAJEURE.search(headline):
        kind = (OPERATIONS, "FORCE_MAJEURE")
    elif _MAINTENANCE.search(headline) and not _RESTART.search(headline):
        kind = (OPERATIONS, "PLANNED_MAINTENANCE")
    elif _RESTART.search(headline):
        kind = (OPERATIONS, "RESTART")
    elif _CLOSURE.search(text) and _CAPACITY_CUE.search(text):
        kind = (CAPACITY, "PERMANENT_CLOSURE")
    elif _WRITE_OFF.search(text) and _CAPACITY_CUE.search(text):
        kind = (CAPACITY, "CAPACITY_WRITE_OFF")
    elif _EXPANSION.search(text) and re.search(r"capacit|kt|tons|tonnes|t/y", text, re.I):
        new_plant = bool(_NEW_PLANT.search(text))
        if _DEBOTTLENECK.search(text):
            kind = (CAPACITY, "DEBOTTLENECKING")
        elif running(sentences):
            kind = (CAPACITY, "NEW_PLANT_COMPLETED" if new_plant else "EXPANSION_COMPLETED")
        elif _BUILT_ONLY.search(text) or _COMMISSIONING.search(text) or _BUILDING.search(text):
            kind = (CAPACITY, "EXPANSION_UNDER_CONSTRUCTION")
        elif _ANNOUNCED.search(text):
            kind = (CAPACITY, "NEW_PLANT_ANNOUNCED" if new_plant else "EXPANSION_ANNOUNCED")
        else:
            kind = (CAPACITY, "CAPACITY_INCREASE")
    elif _REDUCTION.search(text):
        kind = (CAPACITY, "CAPACITY_REDUCTION")
    elif _UNPLANNED.search(headline) and _SHUTDOWN.search(text):
        kind = (OPERATIONS, "UNPLANNED_OUTAGE")
    elif _REDUCED_RATE.search(headline):
        kind = (OPERATIONS, "REDUCED_OPERATING_RATE")
    elif _SHUTDOWN.search(headline):
        kind = (OPERATIONS, "SHUTDOWN")
    elif _ANTI_DUMPING.search(text):
        kind = (TRADE, "ANTI_DUMPING_MEASURE")
    elif _IMPORT_RESTRICTION.search(text):
        kind = (TRADE, "IMPORT_RESTRICTION")
    elif _EXPORT_RESTRICTION.search(text):
        kind = (TRADE, "EXPORT_RESTRICTION")
    elif _TRADE_MEASURE.search(headline):
        kind = (TRADE, "TRADE_MEASURE")
    elif _FEEDSTOCK.search(headline) and _DISRUPTION.search(headline):
        kind = (FEEDSTOCK, "FEEDSTOCK_SUPPLY_DISRUPTION")
    else:
        return None

    event = Event(structural_class=kind[0], event_type=kind[1], **made)
    if event.structural_class == OPERATIONS:
        duration = _DURATION.search(text)
        if duration:
            event.days_out = int(duration.group(1)) * {"day": 1, "week": 7, "month": 30}[
                duration.group(2).lower()]
        return event
    if event.structural_class != CAPACITY:
        return event

    # ---- status
    if event.event_type in ("PERMANENT_CLOSURE", "CAPACITY_WRITE_OFF", "CAPACITY_REDUCTION"):
        happened = any(re.search(r"\b(?:closed|has closed|shut|ceased|decommissioned|written off|"
                                 r"mothballed|permanently closed)\b", s, re.I)
                       and not _FUTURE.search(s) for s in sentences)
        event.status = CLOSED if happened else ANNOUNCED
    elif running(sentences):
        event.status = ACTIVE
    elif _BUILT_ONLY.search(text):
        event.status = COMPLETED            # built, and nothing says it is running
    elif _COMMISSIONING.search(text):
        event.status = COMMISSIONING
    elif _BUILDING.search(text):
        event.status = UNDER_CONSTRUCTION
    elif _ANNOUNCED.search(text):
        event.status = ANNOUNCED
    year = _YEAR.search(text)
    if year and event.status in (ANNOUNCED, UNDER_CONSTRUCTION, COMMISSIONING):
        event.due = f"{year.group(1)}-12-31"

    # ---- figures
    figures = _figures(text)
    span = _FROM_TO.search(text)
    totals = sorted({round(kt, 1) for kt, role, _a, _s in figures if role == "TOTAL"})
    deltas = sorted({round(kt, 1) for kt, role, _a, _s in figures if role == "DELTA"})
    olds = sorted({round(kt, 1) for kt, role, _a, _s in figures if role == "OLD"})
    unknown = sorted({round(kt, 1) for kt, role, _a, _s in figures if role == "UNKNOWN"})
    event.approximate = any(approx for _kt_, _r, approx, _s in figures)
    if span and len(figures) >= 2 and olds:
        # "from 330 to 535 kt": the second figure is the new total whatever word preceded it.
        after = [kt for kt, role, _a, _s in figures if role != "OLD"]
        if after:
            totals = sorted({round(after[0], 1)})
            deltas = []
    if len(totals) > 1:
        event.figure_unclear = ("the item gives more than one total capacity ("
                                + ", ".join(_kt(v) for v in totals) + " kt)")
    elif totals:
        event.new_total = totals[0]
    if len(deltas) == 1 and not event.figure_unclear:
        event.delta = deltas[0]
    elif len(deltas) > 1:
        event.figure_unclear = event.figure_unclear or (
            "the item gives more than one capacity step (" + ", ".join(_kt(v) for v in deltas) + " kt)")
    if len(olds) == 1:
        event.old_total = olds[0]
    if event.new_total is None and event.delta is None and not event.figure_unclear:
        if len(unknown) == 1:
            event.figure_unclear = (f"{_kt(unknown[0])} kt is stated, and the item does not say "
                                    "whether that is the plant's total or the size of the step")
        elif unknown:
            event.figure_unclear = "several capacity figures are stated and none is clearly the new total"
        else:
            event.figure_unclear = "no capacity figure with a unit is stated"
    event.may_be_group_total = any(
        role in ("TOTAL", "UNKNOWN") and _GROUP_TOTAL.search(sentence)
        and not re.search(r"\bsite\b", sentence, re.I)
        for _kt_, role, _a, sentence in figures)
    return event


# ------------------------------------------------------------------------------- the master data

@dataclass
class Market:
    """One roster and its pipeline, held as rows so they can be written back unchanged."""

    slug: str
    family: str
    geography_slug: str
    capacity: list[dict]
    pipeline: list[dict]
    has_capacity_file: bool = True

    @property
    def chemical(self) -> str:
        return _FAMILY_CODE.get(self.family, self.family.upper())

    @property
    def geography(self) -> str:
        return _GEOGRAPHY_NAME.get(self.geography_slug,
                                   self.geography_slug.replace("_", " ").title())

    def total(self) -> float:
        return sum(_number(row.get("kt")) or 0.0 for row in self.capacity)

    def pipeline_total(self) -> float:
        return sum(_number(row.get("kt")) or 0.0 for row in self.pipeline)


def _read_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)
                if any((value or "").strip() for value in row.values())]


def _csv_text(rows: Sequence[dict], columns: Sequence[str]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(columns), lineterminator="\n",
                            extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({column: row.get(column, "") for column in columns})
    return out.getvalue()


def _split_slug(stem: str) -> tuple[str, str] | None:
    for family in sorted(set(_ROSTER_FAMILY.values()), key=len, reverse=True):
        if stem.startswith(family + "_"):
            return family, stem[len(family) + 1:]
    head, _, tail = stem.partition("_")
    return (head, tail) if head and tail else None


def load_markets(directory: Path) -> dict[str, Market]:
    directory = Path(directory)
    stems = {path.name[:-len("_capacity.csv")] for path in directory.glob("*_capacity.csv")}
    stems |= {path.name[:-len("_pipeline.csv")] for path in directory.glob("*_pipeline.csv")}
    markets = {}
    for stem in sorted(stems):
        parts = _split_slug(stem)
        if parts is None:
            continue
        capacity_path = directory / f"{stem}_capacity.csv"
        markets[stem] = Market(
            slug=stem, family=parts[0], geography_slug=parts[1],
            capacity=_read_rows(capacity_path),
            pipeline=_read_rows(directory / f"{stem}_pipeline.csv"),
            has_capacity_file=capacity_path.exists())
    return markets


def _site_of(row: dict) -> str:
    """"BASF, Geismar" -> "Geismar". A roster line that is only an owner has no site to name."""
    plant, owner = str(row.get("plant") or "").strip(), str(row.get("owner") or "").strip()
    if "," in plant:
        return plant.split(",", 1)[1].strip()
    if owner and plant.lower().startswith(owner.lower()):
        return plant[len(owner):].strip(" ,")
    return ""


def _owners_of(row: dict) -> set[str]:
    names = {str(row.get("owner") or "").strip(), str(row.get("owner_group") or "").strip()}
    plant = str(row.get("plant") or "")
    if "," in plant:
        names.add(plant.split(",", 1)[0].strip())
    return {name for name in names if name}


def _families_of(event: Event) -> list[str]:
    named = [canonical_code(part) for part in
             str(getattr(event.entry, "chemicals", "") or "").split(";") if part.strip()]
    families = [_ROSTER_FAMILY[code] for code in named if code in _ROSTER_FAMILY]
    if not named:
        # The item names no chemical in its Scope line. Its own words may still say which.
        families = [family for family, pattern in _FAMILY_WORDS if pattern.search(event.text)]
    return list(dict.fromkeys(families))


def _geographies_of(event: Event) -> list[str] | None:
    """The roster geographies the item is about, or None where it does not narrow them."""
    named = [part.strip() for part in
             str(getattr(event.entry, "geographies", "") or "").split(";") if part.strip()]
    slugs = [_GEOGRAPHY_SLUG[name.lower()] for name in named if name.lower() in _GEOGRAPHY_SLUG]
    # "Asia", "Worldwide" and a blank place a plant nowhere in particular. Every roster is then
    # searched for the plant by name, and none is assumed.
    return slugs or None


@dataclass
class Place:
    market: Market
    owner: str
    site: str
    plant_rows: list[int]
    pipeline_rows: list[int]


def resolve(event: Event, markets: dict[str, Market]) -> tuple[list[Place], str]:
    """Which plant this is about: the places that match, and why not where none does.

    A place is an owner AND a site, both named in the item. An owner alone is not a plant - BASF
    runs MDI at more than one site - and is reported as such rather than narrowed by assumption.
    """
    families = _families_of(event)
    if not families:
        return [], "no-material"
    geographies = _geographies_of(event)
    candidates = [market for market in markets.values() if market.family in families
                  and (geographies is None or market.geography_slug in geographies)]
    if not candidates:
        return [], "no-roster"
    text = event.text
    places: list[Place] = []
    owner_only: list[tuple[Market, str]] = []
    for market in candidates:
        sites: dict[tuple[str, str], Place] = {}
        by_province: dict[tuple[str, str], list[int]] = {}
        for index, row in enumerate(market.capacity):
            owners = [name for name in _owners_of(row) if _named(name, text)]
            if not owners:
                continue
            site = _site_of(row)
            owner = str(row.get("owner") or owners[0]).strip()
            if site and _named(site.split(",")[0].strip(), text):
                sites.setdefault((owner, site), Place(market, owner, site, [], [])).plant_rows.append(index)
            else:
                owner_only.append((market, owner))
                if site and _named(str(row.get("province") or ""), text):
                    by_province.setdefault((owner, site), []).append(index)
        # "BASF opens major MDI expansion in Louisiana" names the state and not the town. Where the
        # owner has exactly one site in that state on this roster, the state has named it.
        if not sites and len(by_province) == 1:
            (owner, site), rows = next(iter(by_province.items()))
            sites[(owner, site)] = Place(market, owner, site, list(rows), [])
            for index, row in enumerate(market.pipeline):
                if (str(row.get("owner") or "").strip(), str(row.get("site") or "").strip()) == (owner, site):
                    sites[(owner, site)].pipeline_rows.append(index)
        for index, row in enumerate(market.pipeline):
            owner, site = str(row.get("owner") or "").strip(), str(row.get("site") or "").strip()
            if not _named(owner, text) or index in sites.get((owner, site), Place(market, "", "", [], [])).pipeline_rows:
                continue
            head = re.split(r"[,(]", site)[0].strip()
            if site and (_named(head, text) or any(_named(part.strip(" )"), text)
                                                   for part in re.split(r"[,(]", site)[1:])):
                sites.setdefault((owner, site), Place(market, owner, site, [], [])).pipeline_rows.append(index)
            else:
                owner_only.append((market, owner))
        places += list(sites.values())
    if places:
        return places, ""
    if owner_only:
        return [], "owner-only:" + ", ".join(sorted({owner for _m, owner in owner_only}))
    return [], ("no-plant" if geographies is not None else "no-plant-anywhere")


# ------------------------------------------------------------------------------- 3. decide

def _status_rank(value: str) -> int:
    return _PIPELINE_ORDER.get(str(value or "").strip().upper(), 0)


def _major(old: float, new: float) -> bool:
    step = abs(new - old)
    return step >= MAJOR_KT or (old > 0 and step / old >= MAJOR_SHARE)


def _new_site(event: Event) -> str:
    for match in _SITE_NAMED.finditer(str(getattr(event.entry, "headline", "") or "")):
        name = match.group(1).strip()
        if name not in _NOT_A_SITE and name.split()[0] not in _NOT_A_SITE:
            return name
    return ""


def _known_owner(event: Event, markets: dict[str, Market]) -> str:
    owners = {str(row.get("owner") or "").strip() for market in markets.values()
              for row in list(market.capacity) + list(market.pipeline)}
    found = sorted((name for name in owners if name and _named(name, event.text)), key=len,
                   reverse=True)
    return found[0] if found else ""


def decide(event: Event, markets: dict[str, Market], history: Sequence[dict] = (),
           answers: dict[str, dict] | None = None, support: int = 1,
           today: date | None = None) -> Decision:
    """What one event changes. Never writes; `run` applies what comes back."""
    today = today or date.today()
    answer = (answers or {}).get(event.key) or {}
    verdict = str(answer.get("answer") or "").strip().upper()

    def out(disposition: str, reason: str = "", **more) -> Decision:
        return Decision(event=event, disposition=disposition, reason=reason, **more)

    def review(question: str, **more) -> Decision:
        proposed = event.new_total if event.new_total is not None else None
        return Decision(event=event, disposition=REVIEW_REQUIRED, question=question,
                        reason=question, new_kt=more.pop("new_kt", proposed), **more)

    if verdict == "DISMISS":
        return out(NO_CHANGE, "dismissed by a person on review")
    # Already applied: the same statement out of the same document changes nothing twice.
    for record in history:
        if event.key in str(record.get("evidence_keys") or "").split(";"):
            return out(NO_CHANGE, "already reconciled", duplicate_of=record.get("change_id", ""))
    if event.structural_class in (TRADE, FEEDSTOCK):
        return out(NO_CHANGE, "kept as an event signal; it changes no capacity record")

    places, why = resolve(event, markets)

    # ------------------------------------------------ a person has answered the question
    if verdict == "APPLY":
        wanted = str(answer.get("answer_plant") or "").strip()
        kt = _number(answer.get("answer_kt"))
        for market in markets.values():
            rows = [index for index, row in enumerate(market.capacity)
                    if f"{market.slug}|{row.get('plant', '').strip()}" == wanted]
            if rows and kt is not None and len(rows) == 1:
                row = market.capacity[rows[0]]
                old = _number(row.get("kt")) or 0.0
                site = _site_of(row)
                owner = str(row.get("owner") or "").strip()
                pipeline = [i for i, line in enumerate(market.pipeline)
                            if str(line.get("owner") or "").strip() == owner
                            and str(line.get("site") or "").strip() == site
                            and abs((_number(line.get("kt")) or 0.0) - (kt - old)) <= max(5.0, 0.05 * abs(kt - old))]
                if abs(kt - old) < 0.05:
                    return out(NO_CHANGE, "the answer confirms the figure already held",
                               chemical=market.chemical, geography=market.geography,
                               company=owner, site=site, old_kt=old, new_kt=kt)
                return out(PIPELINE_TO_ACTIVE if pipeline else
                           (CLOSE_CAPACITY if kt == 0 else UPDATE_ACTIVE_CAPACITY),
                           "applied on a person's answer to the review question",
                           chemical=market.chemical, geography=market.geography, company=owner,
                           site=site, old_kt=old, new_kt=kt, market=market, plant_rows=rows,
                           pipeline_rows=pipeline[:1], method="REVIEWED")
        return review("The answer names a plant or a figure this run could not use: "
                      f"plant '{wanted}', kt '{answer.get('answer_kt', '')}'.")

    # ------------------------------------------------ operations: never nameplate
    if event.structural_class == OPERATIONS:
        if not event.confirmed:
            return out(NO_CHANGE, "not confirmed; kept as an event signal only")
        if len(places) != 1 or not places[0].plant_rows:
            return out(NO_CHANGE, "kept as an event signal; no single plant on a roster is named")
        place = places[0]
        nameplate = sum(_number(place.market.capacity[i].get("kt")) or 0.0 for i in place.plant_rows)
        return out(TEMPORARY_UNAVAILABLE_CAPACITY,
                   "a temporary event: nameplate is unchanged",
                   chemical=place.market.chemical, geography=place.market.geography,
                   company=place.owner, site=place.site, old_kt=nameplate, new_kt=nameplate,
                   market=place.market, plant_rows=place.plant_rows)

    # ------------------------------------------------ capacity
    if not event.confirmed:
        return out(NO_CHANGE, "not confirmed; structural data moves on confirmed evidence only")
    if why == "no-material":
        return out(NO_CHANGE, "no chemical we keep a roster for is named")
    if why == "no-roster":
        return out(NO_CHANGE, "outside the markets we keep a roster for")
    if why == "no-plant-anywhere":
        return out(NO_CHANGE, "names no plant on a roster we keep, and no market we keep one for")

    describes = f"{event.event_type.replace('_', ' ').lower()}"
    if why.startswith("owner-only:"):
        owner = why.split(":", 1)[1]
        if event.status in (ANNOUNCED, UNDER_CONSTRUCTION, COMMISSIONING) and "," not in owner:
            # A known producer and a site we hold no line for: a new project, for the pipeline.
            site = _new_site(event)
            step = event.delta if event.delta is not None else event.new_total
            families, geographies = _families_of(event), _geographies_of(event)
            homes = [m for m in markets.values() if m.family in families
                     and (geographies is None or m.geography_slug in geographies)]
            if site and step and len(homes) == 1 and not event.may_be_group_total:
                return out(ADD_PIPELINE_PROJECT, "a confirmed project we held no line for",
                           chemical=homes[0].chemical, geography=homes[0].geography,
                           company=owner, site=site, old_kt=0.0, new_kt=step, market=homes[0])
        return review(f"{owner} is named with a {describes}, and no site of theirs on our roster "
                      "is named in the item. Which plant is it?", company=owner)
    if why == "no-plant":
        owner = _known_owner(event, markets)
        site = _new_site(event)
        step = event.delta if event.delta is not None else event.new_total
        families, geographies = _families_of(event), _geographies_of(event)
        homes = [m for m in markets.values() if m.family in families
                 and (geographies is None or m.geography_slug in geographies)]
        if (owner and site and step and len(homes) == 1 and not event.may_be_group_total
                and event.status in (ANNOUNCED, UNDER_CONSTRUCTION, COMMISSIONING)):
            return out(ADD_PIPELINE_PROJECT, "a confirmed project we held no line for",
                       chemical=homes[0].chemical, geography=homes[0].geography, company=owner,
                       site=site, old_kt=0.0, new_kt=step, market=homes[0])
        return review(f"A {describes} is confirmed and no plant on our roster is named in it: a "
                      "new site, or a company spelled differently from our roster.")
    if len(places) > 1:
        named = "; ".join(f"{p.owner} {p.site} ({p.market.chemical} {p.market.geography})"
                          for p in places)
        return review(f"The item matches more than one plant: {named}. Which one changed?")

    place = places[0]
    market = place.market
    base = dict(chemical=market.chemical, geography=market.geography, company=place.owner,
                site=place.site, market=market, plant_rows=place.plant_rows)
    held = sum(_number(market.capacity[i].get("kt")) or 0.0 for i in place.plant_rows)
    lines = [(i, _number(market.pipeline[i].get("kt")) or 0.0) for i in place.pipeline_rows]
    where = f"{place.owner} {place.site}"

    # ---- closures and reductions
    if event.event_type in ("PERMANENT_CLOSURE", "CAPACITY_WRITE_OFF", "CAPACITY_REDUCTION"):
        if not place.plant_rows:
            return review(f"A {describes} at {where} is confirmed, and we hold no active line "
                          "there to close.", **base)
        if event.status != CLOSED:
            return review(f"A {describes} at {where} is announced and has not happened yet. "
                          "Apply it when it takes effect.", **base, old_kt=held)
        if event.effective is None:
            return review(f"A {describes} at {where} is confirmed and the item gives no date "
                          "for it.", **base, old_kt=held)
        if len(place.plant_rows) > 1 and event.delta is None and event.new_total is None:
            return review(f"{where} is {len(place.plant_rows)} lines on our roster ({_kt(held)} kt "
                          "together) and the item does not say whether all of them closed.",
                          **base, old_kt=held)
        removed = event.delta if event.delta is not None else (
            held - event.new_total if event.new_total is not None else held)
        if event.event_type == "PERMANENT_CLOSURE" and event.delta is None and event.new_total is None:
            removed = held
        left = held - removed
        if left < -0.05 or (len(place.plant_rows) > 1 and 0.05 < left):
            return review(f"The item takes {_kt(removed)} kt out of {where}, which does not fit "
                          f"the {_kt(held)} kt we hold there.", **base, old_kt=held)
        if left <= 0.05:
            return out(CLOSE_CAPACITY, "a confirmed permanent closure", **base, old_kt=held,
                       new_kt=0.0)
        return out(UPDATE_ACTIVE_CAPACITY, "a confirmed capacity reduction", **base, old_kt=held,
                   new_kt=left)

    # ---- not running yet: the pipeline, never the roster
    if event.status in (ANNOUNCED, UNDER_CONSTRUCTION, COMMISSIONING):
        step = event.delta
        if step is None and event.new_total is not None and place.plant_rows:
            step = event.new_total - held
        if lines:
            match = [i for i, kt in lines if step is not None
                     and abs(kt - step) <= max(5.0, 0.05 * abs(step))]
            target = match[0] if match else (lines[0][0] if len(lines) == 1 else None)
            if target is None:
                return review(f"{where} has {len(lines)} projects in the pipeline and the item "
                              "does not say which one it is about.", **base, old_kt=held)
            current = str(market.pipeline[target].get("status") or "")
            if _status_rank(event.status) > _status_rank(current):
                return out(UPDATE_PIPELINE_STATUS, f"{current or 'no status'} to {event.status}",
                           **base, pipeline_rows=[target], old_kt=held, new_kt=held)
            return out(NO_CHANGE, "confirms the project already in the pipeline", **base,
                       old_kt=held, new_kt=held)
        if step is None or step <= 0 or event.may_be_group_total:
            return review(f"An {describes} at {where} is confirmed, and the size of the step "
                          f"cannot be read from the item ({event.figure_unclear or 'the figure may be a group total'}).",
                          **base, old_kt=held)
        return out(ADD_PIPELINE_PROJECT, "a confirmed project we held no line for", **base,
                   old_kt=0.0, new_kt=step)

    # ---- built, and nothing says it runs
    if event.status == COMPLETED:
        return review(f"Construction at {where} is reported complete, and the item does not say "
                      "production has started. Nameplate moves when the plant runs.", **base,
                      old_kt=held)
    if event.status != ACTIVE:
        return review(f"A {describes} at {where} is confirmed and the item does not make clear "
                      "whether it is planned, under way or running.", **base, old_kt=held)

    # ---- running: this is the one that changes nameplate
    if event.effective is None:
        return review(f"The {describes} at {where} is confirmed as running and the item gives "
                      "no date for it.", **base, old_kt=held)
    if event.effective > today:
        return review(f"The {describes} at {where} is dated {event.effective.isoformat()}, which "
                      "has not come yet.", **base, old_kt=held)
    for record in history:
        if ((record.get("chemical"), record.get("geography"), record.get("company"),
             record.get("site")) == (market.chemical, market.geography, place.owner, place.site)
                and record.get("field") == "nameplate_capacity_kt"):
            earlier = _day(record.get("effective_date"))
            same_step = (event.delta is not None and event.new_total is None and abs(
                event.delta - abs(_number(record.get("master_delta")) or 0.0)) <= max(25.0, 0.15 * event.delta))
            if earlier and abs((event.effective - earlier).days) <= SAME_CHANGE_DAYS and (
                    same_step or (event.new_total is None and event.delta is None)):
                # A second report of a change already made. It strengthens that change; a step
                # counted twice is the one mistake this file must never make.
                return out(NO_CHANGE, "confirms a change already reconciled", **base, old_kt=held,
                           new_kt=held, duplicate_of=record.get("change_id", ""))
    if event.figure_unclear:
        return review(f"The {describes} at {where} is confirmed, and {event.figure_unclear}.",
                      **base, old_kt=held)
    target = event.new_total if event.new_total is not None else held + (event.delta or 0.0)
    if event.may_be_group_total:
        return review(f"{place.owner} capacity of {_kt(target)} kt is identified, and the item "
                      f"does not establish whether that is {place.site} alone or a group or "
                      "regional total.", **base, old_kt=held, new_kt=target)
    if not place.plant_rows:
        # A plant that did not exist on the roster: it can only come out of the pipeline.
        match = [i for i, kt in lines if abs(kt - target) <= max(5.0, 0.05 * target)]
        if len(match) >= 1:
            return out(PIPELINE_TO_ACTIVE, "a pipeline project confirmed as running",
                       **{**base, "plant_rows": []}, pipeline_rows=match[:1], old_kt=0.0,
                       new_kt=target)
        return review(f"A new plant at {where} is confirmed as running at {_kt(target)} kt and "
                      "we hold no pipeline line of that size to turn into it.", **base,
                      new_kt=target)
    if abs(target - held) < 0.05:
        return out(NO_CHANGE, "confirms the capacity already held", **base, old_kt=held,
                   new_kt=target)
    if len(place.plant_rows) > 1:
        return review(f"{where} is {len(place.plant_rows)} lines on our roster ({_kt(held)} kt "
                      f"together) and the item gives a site total of {_kt(target)} kt. It cannot "
                      "be placed on one line.", **base, old_kt=held, new_kt=target)
    if target < held:
        return review(f"The item reports an expansion at {where} to {_kt(target)} kt, and we "
                      f"hold {_kt(held)} kt there already.", **base, old_kt=held, new_kt=target)
    # A stronger and newer source may supersede what an earlier one put there; an equal one that
    # disagrees about the same change is a conflict, and a person decides it.
    for record in history:
        if (record.get("chemical") == market.chemical and record.get("geography") == market.geography
                and record.get("company") == place.owner and record.get("site") == place.site
                and record.get("field") == "nameplate_capacity_kt"):
            earlier = _day(record.get("effective_date"))
            if earlier and abs((event.effective - earlier).days) <= SAME_CHANGE_DAYS:
                if event.evidence_rank >= int(_number(record.get("evidence_rank")) or PUBLISHER):
                    return review(
                        f"{where} was set to {record.get('new_value')} kt on "
                        f"{record.get('source_document')}, and this item says {_kt(target)} kt for "
                        "the same change without being the stronger source.", **base,
                        old_kt=held, new_kt=target)
    if _major(held, target) and event.evidence_rank > 3 and support < 2:
        return review(f"{where} moving from {_kt(held)} to {_kt(target)} kt is a major change, "
                      "and it rests on one market report rather than on the producer's own "
                      "announcement or on two independent reports.", **base, old_kt=held,
                      new_kt=target)
    step = target - held
    match = [i for i, kt in lines if abs(kt - step) <= max(5.0, 0.05 * step)]
    if match:
        return out(PIPELINE_TO_ACTIVE, "a pipeline project confirmed as running", **base,
                   pipeline_rows=match[:1], old_kt=held, new_kt=target)
    if lines:
        return review(f"The item takes {where} from {_kt(held)} to {_kt(target)} kt, a step of "
                      f"{_kt(step)} kt, and the pipeline holds "
                      + " and ".join(f"{_kt(kt)} kt" for _i, kt in lines)
                      + " for that site. The step and the project do not match.", **base,
                      old_kt=held, new_kt=target)
    return out(UPDATE_ACTIVE_CAPACITY, "a confirmed capacity change with no pipeline line behind it",
               **base, old_kt=held, new_kt=target)


# ------------------------------------------------------------------------------- the files

def load_history(directory: Path) -> list[dict]:
    return _read_rows(Path(directory) / HISTORY)


def load_review(directory: Path, *, open_only: bool = False) -> list[dict]:
    rows = _read_rows(Path(directory) / REVIEW)
    return [row for row in rows if not open_only or row.get("state") == "OPEN"]


def load_availability(directory: Path) -> list[dict]:
    return _read_rows(Path(directory) / AVAILABILITY)


def open_reviews(directory: Path) -> int:
    """How many structural events are waiting for a person. Never raises: it feeds a dashboard."""
    try:
        return len(load_review(directory, open_only=True))
    except Exception:
        return 0


def answer_review(directory: Path, key: str, *, answer: str, plant: str = "", kt: str = "",
                  note: str = "", today: date | None = None) -> bool:
    """Record a person's answer to one review question. The next run reads it."""
    rows = load_review(directory)
    found = False
    for row in rows:
        if row.get("key") == key:
            row.update(answer=str(answer).strip().upper(), answer_plant=plant, answer_kt=str(kt),
                       answer_note=note, answered_on=(today or date.today()).isoformat())
            found = True
    if found:
        _commit({Path(directory) / REVIEW: _csv_text(rows, REVIEW_COLUMNS)})
    return found


def _commit(files: dict[Path, str]) -> None:
    """Replace several files together, or none of them.

    Each new file is written beside the old one first. Only when every one of them is on disk are
    they moved into place, and if a move fails the ones already moved are put back from the copies
    taken just before - a roster that says 600 beside a pipeline that still counts the 200 is the
    inconsistency this whole stage exists to remove.
    """
    staged: list[tuple[Path, Path, Path | None]] = []
    try:
        for path, text in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            fresh = path.with_name(path.name + ".reconciling")
            fresh.write_text(text, encoding="utf-8", newline="")
            staged.append((path, fresh, None))
    except Exception:
        for _path, fresh, _kept in staged:
            fresh.unlink(missing_ok=True)
        raise
    done: list[tuple[Path, Path | None]] = []
    try:
        for path, fresh, _none in staged:
            kept = None
            if path.exists():
                kept = path.with_name(path.name + ".before_reconciling")
                kept.write_bytes(path.read_bytes())
            os.replace(fresh, path)
            done.append((path, kept))
    except Exception:
        for path, kept in done:
            if kept is not None:
                os.replace(kept, path)
            else:
                path.unlink(missing_ok=True)
        for path, fresh, _none in staged:
            fresh.unlink(missing_ok=True)
            path.with_name(path.name + ".before_reconciling").unlink(missing_ok=True)
        raise
    for _path, kept in done:
        if kept is not None:
            kept.unlink(missing_ok=True)


def _history_record(decision: Decision, today: date, *, pipeline_closed: float = 0.0,
                    pipeline_added: float = 0.0, field_name: str = "nameplate_capacity_kt",
                    old_value: str = "", new_value: str = "", previous_source: str = "") -> dict:
    event = decision.event
    entry = event.entry
    old, new = decision.old_kt, decision.new_kt
    source_delta = event.delta
    if source_delta is None and event.new_total is not None and event.old_total is not None:
        source_delta = event.new_total - event.old_total
    approx = "approx. " if event.approximate else ""
    stamp = hashlib.sha1(f"{decision.chemical}|{decision.geography}|{decision.company}|"
                         f"{decision.site}|{field_name}|{event.key}".encode()).hexdigest()[:10]
    return {
        "change_id": stamp, "chemical": decision.chemical, "geography": decision.geography,
        "company": decision.company, "site": decision.site, "field": field_name,
        "old_value": old_value or _kt(old), "new_value": new_value or _kt(new),
        "master_delta": (f"{(new or 0) - (old or 0):+.0f}" if field_name == "nameplate_capacity_kt"
                         and old is not None and new is not None else ""),
        "unit": "kt/year",
        "source_old_value": (approx + _kt(event.old_total)) if event.old_total is not None else "",
        "source_new_value": (approx + _kt(event.new_total)) if event.new_total is not None else "",
        "source_delta": (approx + f"{source_delta:+.0f}") if source_delta is not None else "",
        "effective_date": event.effective.isoformat() if event.effective else "",
        "announcement_date": event.reported.isoformat() if event.reported else "",
        "event_type": event.event_type, "event_status": event.status,
        "disposition": decision.disposition,
        "pipeline_kt_closed": _kt(pipeline_closed) if pipeline_closed else "",
        "pipeline_kt_added": _kt(pipeline_added) if pipeline_added else "",
        "source_document": event.document, "source_url": "",
        "evidence_type": _EVIDENCE_WORDS.get(event.evidence_rank, "Market-intelligence report"),
        "evidence_rank": str(event.evidence_rank),
        "confidence": str(getattr(entry, "confidence", "") or ""),
        "headline": str(getattr(entry, "headline", "") or ""),
        "quote": str(getattr(entry, "quote", "") or ""),
        "supporting_documents": "", "superseded_evidence": "; ".join(decision.superseded),
        "evidence_keys": event.key,
        "reconciled_at": today.isoformat(), "reconciliation_method": decision.method,
        "previous_master_source": previous_source,
        "new_master_source": f"{event.document} ({event.effective.isoformat() if event.effective else 'undated'})",
    }


def _apply(decision: Decision, history: list[dict], availability: list[dict],
           touched: set[str], today: date) -> bool:
    """Carry one decision into the rows held in memory. Nothing is on disk until `_commit`.

    False where there turned out to be nothing to write: a restart with no outage on record, or a
    second report of an outage already held.
    """
    market: Market = decision.market
    event = decision.event
    when = event.effective.strftime("%d %b %Y") if event.effective else "an undated event"
    trail = f"Reconciled {today.isoformat()} from {event.document}"

    if decision.disposition == TEMPORARY_UNAVAILABLE_CAPACITY:
        # Its own file and no line in the change history: the plant's nameplate did not change,
        # and the history is the list of the times it did.
        start = event.effective or event.reported
        here = [row for row in availability
                if (row.get("chemical"), row.get("geography"), row.get("company"), row.get("site"))
                == (decision.chemical, decision.geography, decision.company, decision.site)]
        if event.event_type == "RESTART":
            still_out = [row for row in here if not row.get("out_to")
                         and start and (_day(row.get("out_from")) or start) <= start]
            for row in still_out:
                row["out_to"] = start.isoformat()
            return bool(still_out)
        if any(row.get("key") == event.key or (
                row.get("event_type") == event.event_type and start and _day(row.get("out_from"))
                and abs((start - _day(row.get("out_from"))).days) <= 14) for row in here):
            return False
        end = (start + timedelta(days=event.days_out)) if (start and event.days_out) else None
        # A plant that is down is wholly out. A phase of it is out by what the item says that
        # phase is - "Ningbo MDI Phase II, with a stated 1 million tonnes per year" - and where
        # the item gives no such figure, or the event is a reduced rate, by an amount nobody
        # stated. A blank says so.
        partial = event.event_type == "REDUCED_OPERATING_RATE" or _PART_OF_PLANT.search(event.text)
        stated = sorted({round(kt, 1) for kt, _role, _approx, _s in _figures(event.text)
                         if kt <= (decision.old_kt or 0.0)})
        unit_kt = _kt(stated[0]) if (len(stated) == 1 and event.event_type != "REDUCED_OPERATING_RATE") else ""
        availability.append({
            "key": event.key, "chemical": decision.chemical, "geography": decision.geography,
            "company": decision.company, "site": decision.site, "event_type": event.event_type,
            "kt_affected": unit_kt if partial else _kt(decision.old_kt),
            "nameplate_kt": _kt(decision.old_kt),
            "out_from": start.isoformat() if start else "", "out_to": end.isoformat() if end else "",
            "confidence": str(getattr(event.entry, "confidence", "") or ""),
            "headline": str(getattr(event.entry, "headline", "") or ""),
            "source_document": event.document, "recorded_on": today.isoformat()})
        return True

    touched.add(market.slug)
    closed = added = 0.0
    previous = ""
    if decision.disposition == ADD_PIPELINE_PROJECT:
        market.pipeline.append({
            "owner": decision.company, "site": decision.site, "province": "",
            "kt": _kt(decision.new_kt), "due": event.due,
            "status": event.status, "note": ""})
        added = decision.new_kt or 0.0
        history.append(_history_record(decision, today, pipeline_added=added,
                                       field_name="pipeline_project", old_value="none",
                                       new_value=f"{_kt(decision.new_kt)} kt {event.status}"))
        return True
    if decision.disposition == UPDATE_PIPELINE_STATUS:
        line = market.pipeline[decision.pipeline_rows[0]]
        before = str(line.get("status") or "")
        line["status"] = event.status
        history.append(_history_record(decision, today, field_name="pipeline_status",
                                       old_value=before, new_value=event.status))
        return True

    # The three that change the roster.
    for index in sorted(decision.pipeline_rows, reverse=True):
        closed += _number(market.pipeline[index].get("kt")) or 0.0
        del market.pipeline[index]
    if decision.plant_rows:
        row = market.capacity[decision.plant_rows[0]]
        previous = str(row.get("internal_note") or "")[:160]
        if decision.disposition == CLOSE_CAPACITY:
            for index in sorted(decision.plant_rows, reverse=True):
                del market.capacity[index]
        else:
            row["kt"] = _kt(decision.new_kt)
            # The public note said what the plant was GOING to be. It now is that, so the note
            # has nothing left to say; how the figure got here is bookkeeping and stays internal.
            if re.search(r"\b(?:expanding|rising|due|planned|to \d)", str(row.get("note") or ""), re.I):
                row["note"] = ""
            row["internal_note"] = (str(row.get("internal_note") or "").rstrip("; ")
                                    + f"; {trail}: {_kt(decision.old_kt)} to {_kt(decision.new_kt)} kt, "
                                    f"confirmed running {when}").lstrip("; ")
    else:
        owner = decision.company
        market.capacity.append({
            "plant": f"{owner}, {decision.site}", "province": "", "owner": owner,
            "owner_group": owner, "kt": _kt(decision.new_kt), "note": "",
            "source": "Source not disclosed",
            "internal_note": f"{trail}: new plant, confirmed running {when}"})
    history.append(_history_record(decision, today, pipeline_closed=closed,
                                   previous_source=previous))
    return True


def _file_review(decision: Decision, review: list[dict], today: date) -> None:
    event = decision.event
    for row in review:
        if row.get("key") == event.key:
            if row.get("state") == "OPEN":
                row["question"] = decision.question     # the question may have sharpened
            else:
                row.update(state="OPEN", question=decision.question)
            return
    review.append({
        "key": event.key, "state": "OPEN", "opened_on": today.isoformat(),
        "chemical": decision.chemical or ";".join(_FAMILY_CODE.get(f, f) for f in _families_of(event)),
        "geography": decision.geography or str(getattr(event.entry, "geographies", "") or ""),
        "company": decision.company, "site": decision.site, "event_type": event.event_type,
        "question": decision.question, "headline": str(getattr(event.entry, "headline", "") or ""),
        "document": event.document,
        "event_date": event.effective.isoformat() if event.effective else "",
        "proposed_kt": _kt(decision.new_kt), "answer": "", "answer_plant": "", "answer_kt": "",
        "answer_note": "", "answered_on": ""})


def _plant_key(decision: Decision) -> tuple[str, str, str, str]:
    return (decision.chemical, decision.geography, decision.company, decision.site)


def reconcile(entries: Sequence[Any], directory: Path, *, today: date | None = None,
              dry_run: bool = False) -> Report:
    """Classify, resolve, decide and write. Raises on a failed write; `run` is the safe door."""
    directory = Path(directory)
    today = today or date.today()
    report = Report(read=len(entries))
    markets = load_markets(directory)
    history = load_history(directory)
    review = load_review(directory)
    availability = load_availability(directory)
    answers = {row["key"]: row for row in review if str(row.get("answer") or "").strip()}

    events = [event for event in (classify(entry) for entry in entries) if event is not None]
    report.structural = len(events)
    # Oldest first, so each change is decided against the rows as the one before it left them.
    events.sort(key=lambda e: (e.effective or e.reported or date.min, e.key))

    # A first look at everything, writing nothing, to see which reports are about the same change.
    # Two things come out of it. How many separate documents give the same figure for the same
    # plant - two market reports agreeing is what lets a major change through without the
    # producer's own announcement. And where reports of one change DISAGREE: the stronger source
    # is taken, and where none is stronger nothing is written and a person is asked.
    said: dict[tuple, set[str]] = {}
    changing: dict[tuple, list[Decision]] = {}
    for event in events:
        seen = decide(event, markets, history, answers, support=2, today=today)
        if seen.company and seen.new_kt is not None:
            said.setdefault(_plant_key(seen) + (_kt(seen.new_kt),), set()).add(event.document.lower())
        # Compared by what each report CLAIMS the plant now is, whatever would have been done
        # with the claim: a figure that fits no pipeline line is still a figure somebody gave.
        if (event.structural_class == CAPACITY and event.status == ACTIVE and seen.method == "AUTOMATIC"
                and seen.site and seen.new_kt is not None and seen.old_kt is not None
                and abs(seen.new_kt - seen.old_kt) > 0.05):
            changing.setdefault(_plant_key(seen), []).append(seen)
    conflict: dict[str, str] = {}       # event -> the question, or "" where it is simply outranked
    outranked: dict[str, list[str]] = {}
    outranked_keys: dict[str, list[str]] = {}
    for plant, group in changing.items():
        start = group[0].event.effective or today
        same = [d for d in group
                if abs(((d.event.effective or today) - start).days) <= SAME_CHANGE_DAYS]
        if len({_kt(d.new_kt) for d in same}) < 2:
            continue
        best = min(d.event.evidence_rank for d in same)
        leading = {_kt(d.new_kt) for d in same if d.event.evidence_rank == best}
        if len(leading) > 1:
            heard = "; ".join(f"{_kt(d.new_kt)} kt ({d.event.document})" for d in same)
            for d in same:
                conflict[d.event.key] = (
                    f"{plant[2]} {plant[3]}: the reports disagree and none is the stronger "
                    f"source - {heard}. We hold {_kt(d.old_kt)} kt.")
        else:
            winner = next(d for d in same if d.event.evidence_rank == best)
            outranked[winner.event.key] = [f"{_kt(d.new_kt)} kt ({d.event.document})"
                                           for d in same if _kt(d.new_kt) not in leading]
            outranked_keys[winner.event.key] = [d.event.key for d in same
                                                if _kt(d.new_kt) not in leading]
            for d in same:
                if _kt(d.new_kt) not in leading:
                    conflict[d.event.key] = ""

    def settle(event: Event) -> Decision:
        first = decide(event, markets, history, answers, support=2, today=today)
        support = len(said.get(_plant_key(first) + (_kt(first.new_kt),), ())) or 1
        decision = decide(event, markets, history, answers, support=support, today=today)
        # Asked of the first look, not of the second: a disagreement is the question to put,
        # ahead of "this is a large change resting on one report".
        if event.key in conflict and first.disposition != NO_CHANGE:
            place = dict(chemical=first.chemical, geography=first.geography,
                         company=first.company, site=first.site, old_kt=first.old_kt)
            if conflict[event.key]:
                return Decision(event=event, disposition=REVIEW_REQUIRED, new_kt=first.new_kt,
                                question=conflict[event.key], reason=conflict[event.key], **place)
            return Decision(event=event, disposition=NO_CHANGE, **place,
                            reason="outranked by a stronger source for the same change")
        decision.superseded = outranked.get(event.key, [])
        return decision

    touched: set[str] = set()
    final: dict[str, Decision] = {}

    def carry(event: Event, decision: Decision) -> Decision:
        if decision.disposition in WRITES and not _apply(decision, history, availability, touched, today):
            decision = Decision(event=event, disposition=NO_CHANGE, chemical=decision.chemical,
                                geography=decision.geography, company=decision.company,
                                site=decision.site, old_kt=decision.old_kt, new_kt=decision.old_kt,
                                reason="already on record; nothing further to write")
        elif decision.disposition in WRITES and outranked_keys.get(event.key) and history:
            # What was outranked is evidence about this change, and is filed with it - so the
            # next run knows it has been weighed and does not weigh it again.
            history[-1]["evidence_keys"] = ";".join(
                [history[-1]["evidence_keys"]] + outranked_keys[event.key])
        final[event.key] = decision
        return decision

    for event in events:
        carry(event, settle(event))
    # A question asked before the change that answers it was applied is asked again: a report
    # with no figure, dated a week before the one that gave the figure, is evidence for that
    # change and not a question about it.
    for event in events:
        if final[event.key].disposition == REVIEW_REQUIRED:
            again = settle(event)
            if again.disposition != REVIEW_REQUIRED:
                carry(event, again)

    for event in events:
        decision = final[event.key]
        report.decisions.append(decision)
        if decision.disposition in WRITES:
            report.applied.append(decision)
        elif decision.disposition == REVIEW_REQUIRED:
            _file_review(decision, review, today)
            report.review.append(decision)
        elif decision.reason.startswith("confirms") or decision.duplicate_of:
            # A further report of a change already made strengthens that change. It adds nothing.
            for record in history:
                same_plant = (record.get("chemical"), record.get("geography"),
                              record.get("company"), record.get("site")) == _plant_key(decision)
                if record.get("change_id") == decision.duplicate_of or (
                        not decision.duplicate_of and same_plant
                        and record.get("field") == "nameplate_capacity_kt"
                        and record.get("new_value") == _kt(decision.new_kt)):
                    keys = [k for k in str(record.get("evidence_keys") or "").split(";") if k]
                    if event.key not in keys:
                        record["evidence_keys"] = ";".join(keys + [event.key])
                        documents = [d for d in str(record.get("supporting_documents") or "").split("; ") if d]
                        if event.document and event.document != record.get("source_document") \
                                and event.document not in documents:
                            record["supporting_documents"] = "; ".join(documents + [event.document])
                    break

    # A question this run no longer asks has been answered, by the data or by a person.
    asked = {decision.event.key for decision in report.review}
    for row in review:
        if row.get("state") == "OPEN" and row.get("key") not in asked \
                and not str(row.get("key", "")).startswith("error-"):
            row["state"] = "RESOLVED"

    if dry_run:
        return report
    files: dict[Path, str] = {}
    for slug in sorted(touched):
        market = markets[slug]
        files[directory / f"{slug}_capacity.csv"] = _csv_text(market.capacity, CAPACITY_COLUMNS)
        files[directory / f"{slug}_pipeline.csv"] = _csv_text(market.pipeline, PIPELINE_COLUMNS)
    for name, rows, columns in ((HISTORY, history, HISTORY_COLUMNS), (REVIEW, review, REVIEW_COLUMNS),
                                (AVAILABILITY, availability, AVAILABILITY_COLUMNS)):
        if rows or (directory / name).exists():
            files[directory / name] = _csv_text(rows, columns)
    # Each file keeps the line endings it had, and only what actually differs is replaced: a run
    # that changes nothing touches nothing, and a changed roster shows as the one line that moved.
    changed: dict[Path, str] = {}
    for path, text in files.items():
        if path.exists():
            before = path.read_bytes()
            if b"\r\n" in before:
                text = text.replace("\n", "\r\n")
            if before.decode("utf-8-sig") == text:
                continue
        changed[path] = text
    if changed:
        _commit(changed)
    return report


def run(directory: Path, *, today: date | None = None, entries: Sequence[Any] | None = None) -> Report:
    """Reconcile the whole register against the master data. Never raises.

    Called after every import and by the nightly round. It always reads the WHOLE register rather
    than only what just arrived: what is already reconciled is recognised and skipped, so the same
    call is the backfill, the nightly run and the rerun after a person answers a question.

    If it fails, nothing of the intake is undone - the register and `event_record` were written
    before this was called - and the failure is filed as a review item so somebody sees it.
    """
    directory = Path(directory)
    today = today or date.today()
    try:
        return reconcile(entries if entries is not None else register.load(directory), directory,
                         today=today)
    except Exception as problem:        # noqa: BLE001 - this is the door that must not raise
        report = Report(error=f"{type(problem).__name__}: {problem}")
        try:
            review = load_review(directory)
            key = "error-" + hashlib.sha1(report.error.encode()).hexdigest()[:10]
            if not any(row.get("key") == key and row.get("state") == "OPEN" for row in review):
                review.append({"key": key, "state": "OPEN", "opened_on": today.isoformat(),
                               "event_type": "RECONCILIATION_ERROR",
                               "question": "Structural reconciliation failed and changed nothing: "
                                           + report.error,
                               "headline": "", "document": ""})
                _commit({directory / REVIEW: _csv_text(review, REVIEW_COLUMNS)})
        except Exception:               # noqa: BLE001
            pass
        return report


# ------------------------------------------------------------------------------- for the page

def changes_for(directory: Path, *, chemical: str, geography: str) -> list[dict]:
    """The capacity changes made to one market's roster, newest first."""
    family = _ROSTER_FAMILY.get(canonical_code(chemical), _slug(chemical))
    code = _FAMILY_CODE.get(family, canonical_code(chemical))
    rows = [row for row in load_history(directory)
            if row.get("chemical") == code and row.get("geography") == geography
            and row.get("field") in ("nameplate_capacity_kt", "pipeline_project", "pipeline_status")]
    return sorted(rows, key=lambda row: row.get("effective_date") or row.get("reconciled_at") or "",
                  reverse=True)


def change_words(disposition: str, old_kt: float | None, new_kt: float | None) -> str:
    if disposition == CLOSE_CAPACITY:
        return f"{_kt(old_kt)} kt closed"
    if disposition == ADD_PIPELINE_PROJECT:
        return f"{_kt(new_kt)} kt added to the pipeline"
    if disposition == UPDATE_PIPELINE_STATUS:
        return "pipeline status updated"
    return f"{_kt(old_kt)} to {_kt(new_kt)} kt"


_WHY = {PIPELINE_TO_ACTIVE: "Updated from confirmed capacity event",
        UPDATE_ACTIVE_CAPACITY: "Updated from confirmed capacity event",
        CLOSE_CAPACITY: "Closed on confirmed permanent closure",
        ADD_PIPELINE_PROJECT: "Added to the pipeline on a confirmed announcement",
        UPDATE_PIPELINE_STATUS: "Project status updated on a confirmed report"}


def change_line(change: dict) -> tuple[str, str]:
    """One history record as the two phrases the page prints: what moved, and why."""
    if change.get("field") == "nameplate_capacity_kt":
        what = f"{change.get('old_value')} \u2192 {change.get('new_value')}"
    elif change.get("field") == "pipeline_project":
        what = f"+{str(change.get('new_value') or '').split(' kt')[0]} planned"
    else:
        what = str(change.get("new_value") or "").replace("_", " ").lower()
    why = _WHY.get(change.get("disposition", ""), "Updated from a confirmed report")
    if change.get("reconciliation_method") == "REVIEWED":
        why += ", decided on review"
    return what, why


# ------------------------------------------------------------------------------- for the forecaster

def capacity_feature_rows(chemical: str, *, until: date, directory: Path) -> dict[str, list[dict]]:
    """Installed capacity as numbers a forecast can use, one weekly series per measure.

    Capacity, not sentiment: how many kt are installed, how many were added in the last 30, 90,
    180 and 365 days, how many are still in the pipeline. The event that announced a change stays
    in `event_record` and goes on being counted; this is the other half - the state the event left.

    A series starts one week before the first change the history holds for this chemical, because
    that is the first day the earlier state is known rather than assumed, and it steps on the day
    the change was KNOWN - the later of the event's date and the day it was reported - so a
    forecast cut before the report does not see it.

    "global" is the rosters we hold - China, Europe and North America - and no more than that.
    Nameplate only. Nothing here says a plant ran at it.
    """
    family = _ROSTER_FAMILY.get(canonical_code(chemical))
    if not family:
        return {}
    code = _FAMILY_CODE[family]
    directory = Path(directory)
    history = [row for row in load_history(directory) if row.get("chemical") == code]
    availability = [row for row in load_availability(directory) if row.get("chemical") == code]

    def known(row: dict) -> date | None:
        days = [d for d in (_day(row.get("effective_date")), _day(row.get("announcement_date"))) if d]
        return max(days) if days else _day(row.get("reconciled_at"))

    steps = [(known(row), row) for row in history]
    steps = [(day, row) for day, row in steps if day is not None]
    starts = [day for day, _row in steps] + [d for d in (_day(r.get("out_from")) for r in availability) if d]
    if not starts:
        return {}
    markets = {slug: market for slug, market in load_markets(directory).items()
               if market.family == family}
    current = {market.geography: market.total() for market in markets.values()}
    pipeline_now = sum(market.pipeline_total() for market in markets.values())

    def moved(row: dict) -> float:
        return _number(row.get("master_delta")) or 0.0

    out: dict[str, list[dict]] = {}

    def put(name: str, day: date, value: float) -> None:
        out.setdefault(f"feature:capacity:{code}:{name}", []).append(
            {"observation_date": day, "native_price": float(value), "available_from": day})

    day = min(starts) - timedelta(days=7)
    while day <= until:
        later = [row for when, row in steps if when > day]
        nameplate = [row for when, row in steps
                     if when <= day and row.get("field") == "nameplate_capacity_kt"]
        total = 0.0
        for geography, now in current.items():
            then = now - sum(moved(row) for row in later
                             if row.get("geography") == geography
                             and row.get("field") == "nameplate_capacity_kt")
            total += then
            if any(row.get("geography") == geography for _w, row in steps):
                put(f"{_slug(geography)}:active_nameplate_kt", day, then)
        put("global:active_nameplate_kt", day, total)
        for window in (30, 90, 180, 365):
            inside = [row for when, row in steps if day - timedelta(days=window) < when <= day
                      and row.get("field") == "nameplate_capacity_kt"]
            put(f"global:added_{window}d_kt", day, sum(max(moved(r), 0.0) for r in inside))
            if window == 365:
                put("global:closed_365d_kt", day, sum(-min(moved(r), 0.0) for r in inside))
                put("global:net_change_365d_kt", day, sum(moved(r) for r in inside))
        put("global:commissioned_kt", day, sum(max(moved(r), 0.0) for r in nameplate))
        put("global:pipeline_kt", day, pipeline_now + sum(
            (_number(row.get("pipeline_kt_closed")) or 0.0)
            - (_number(row.get("pipeline_kt_added")) or 0.0) for row in later))
        if availability:
            down = 0.0
            for row in availability:
                start, end = _day(row.get("out_from")), _day(row.get("out_to"))
                # An outage with no stated end is counted for the week it was reported and no
                # longer. How long it ran is not known, and a guess here would be a number.
                end = end or (start + timedelta(days=6) if start else None)
                if start and end and start <= day <= end:
                    down += _number(row.get("kt_affected")) or 0.0
            put("global:temporarily_unavailable_kt", day, down)
        day += timedelta(days=7)
    return out
