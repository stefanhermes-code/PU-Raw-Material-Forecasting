from __future__ import annotations

import os
import secrets
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo, available_timezones

import pandas as pd
try:
    import streamlit as st
except ModuleNotFoundError:  # Allows non-UI verification in environments without Streamlit.
    st = None


from dataclasses import replace

from raw_material_forecasting import mail, page_reports, price_monitor
from raw_material_forecasting.platform_admin import products, welcome
from raw_material_forecasting.platform_admin.access import chemical_allowed
from raw_material_forecasting.platform_admin.models import (
    is_on,
    ALL_OF_THE_COMPANYS,
    RESET_SENT,
    SIGN_IN_BLOCKED,
    SIGN_IN_OK,
    CommercialPackage,
    Company,
    CompanyEntitlement,
    DeliveryProfile,
    EntitlementScope,
    Recipient,
    Subscription,
    TemporaryEntitlement,
    UserAccess,
    is_deleted,
    scope_to_dict,
)
from raw_material_forecasting.platform_admin.records import (
    RecordKind,
    cell_list,
    clicked_record,
    read_date,
    read_flag,
    read_list,
    read_text,
    form_mark,
    reason_fields,
    record_tabs,
    show_flash,
    required,
    safe_action,
    scope_cells,
    scope_from_cells,
)
from raw_material_forecasting.platform_admin.repository import PlatformAdminRepository
from raw_material_forecasting.release import restart_message, restart_required, running_version
from raw_material_forecasting.reporting_delivery import (
    DataExportService,
    DeliveryAttemptRepository,
    DeliveryExecutionService,
    LocalSecureLocationAdapter,
    OutputGenerationRepository,
)
from raw_material_forecasting.scheduled_delivery import (
    DeliveryScheduleRepository,
    DeliverySchedulerService,
    NoReleasedRunProvider,
)
from raw_material_forecasting.platform_admin.auth import (
    MINIMUM_PASSWORD_LENGTH,
    PLATFORM_ADMIN_EMAIL,
    login_enabled,
    normalise_email,
)
from raw_material_forecasting.platform_store import SQLITE_FALLBACK, platform_store_engine
from raw_material_forecasting.platform_admin.service import (
    ConfigurationError,
    working_day_began,
    EntitlementViolation,
    PlatformAdminError,
    PlatformAdminService,
    RecipientDomainViolation,
)

DB_PATH = SQLITE_FALLBACK   # kept for the tests and tools that name it; the live store is DATABASE_URL
FEATURE_OPTIONS = [
    "current_market",
    "market_intelligence",
    "forecast",
    "reports",
    "scheduled_delivery",
]
# Polyol is kept as the group token so entitlements sold before the split keep working; the two
# chains are separately sellable because they have separate routes and separate feedstocks.
CHEMICAL_OPTIONS = [
    "TDI", "MDI", "PMDI", "Monomeric MDI",
    "Polyol", "Polyether Polyol", "HR Polyol", "Graft Polyol", "PHD Polyol",
    "PIPA Polyol", "Visco Polyol", "Polyester Polyol",
    "Fatty Acid Ester Polyol", "*",
]
GEOGRAPHY_OPTIONS = [
    "China", "Southeast Asia", "South Asia", "South Korea", "Europe",
    "North America", "Middle East", "Global", "*",
]
def market_selection_ui_incoterms():
    """The delivery terms the application offers, in the selectors' own order.

    Imported lazily and by name rather than at the top: `platform_admin.ui` is imported by `app.py`
    before `market_selection_ui` finishes loading, and a top-level import of it here is a cycle.
    """
    from raw_material_forecasting.market_basis import DELIVERY_TERMS, INCOTERMS

    ordered = ("EXW", "FCA", "FOB", "CFR", "CIF", "DAP", "DDP", "DPU", "CPT", "CIP", "FAS", "FD")
    return [code for code in ordered if code in DELIVERY_TERMS or code in INCOTERMS]


# What an entitlement may name. The third of the three lists that answered "which delivery terms
# does this application know" and disagreed (masterplan F): this one had no FD, so an entitlement
# could not be written for the ICIS Western Europe markets at all. Derived from the one list now,
# with `*` for "any", which is an entitlement's own word and not a delivery term.
INCOTERM_OPTIONS = [*(code for code in market_selection_ui_incoterms()), "*"]
PACKAGING_OPTIONS = ["Not specified", "Drum", "IBC", "ISO Tank", "Flexibag", "Bulk Road Tank", "*"]
REPORT_FORMAT_OPTIONS = ["CSV", "XLSX", "PDF", "*"]
FREQUENCY_OPTIONS = ["Daily", "Weekly", "Monthly", "*"]
CHANNEL_OPTIONS = ["Email", "Secure location", "*"]
ROLE_OPTIONS = ["VIEWER", "COMPANY_ADMIN"]
OVERVIEW = "Dashboard"

# The commercial side: who the customers are, what they bought, who receives what, and the record
# of every change. Customer Reports is here rather than with the market data on Stefan's decision,
# 30 October 2026 - a report is a thing a customer receives, whatever it was built from.
CUSTOMER_PAGES = [
    "Customers",
    "Subscriptions",
    "People",
    "Deliveries",
    "Customer Reports",
    # Usage, added v2.1. It sits next to Change history because the two are the same kind of page -
    # a record of what happened, not a thing to edit. Change history is what WE did to a
    # customer's account; this is what the customer did with it.
    "Usage",
    "Change history",
]
# The product: what we hold, what we cannot yet explain, how the chemicals move together, and the
# forecasts made from all of it.
MARKET_PAGES = [
    "Prices",
    "Open questions",
    "Relationships",
    "Forecasts",
]
# Every destination, in the order the bar offers them. Kept under its old name because several
# tests and the entitlement rules read it.
NAVIGATION = [OVERVIEW, *CUSTOMER_PAGES, *MARKET_PAGES]
# No "Close" in any of these. Closing the application is the button at the right-hand end of the
# bar, beside "Return to previous page": the launcher starts the engine, the collection run and
# delivery worker detached, so closing the console window leaves all three running and holding the
# store (Stefan, 26 September 2026). It is not a destination, so it is not among the destinations.

# Products first (v1.2.133): it is what a customer bought, and from now on the ordinary way to
# say what they may have. The three after it are the scope written by hand - still there, still
# enforced, and where the trial lives (Stefan, 26 November 2026: "The trial is outside the
# current subscriptions, do not put it under anything").
ACCESS_NAVIGATION = ["Products", "Package Templates", "Permanent Entitlements",
                     "Temporary Entitlements"]
PEOPLE_NAVIGATION = ["Users", "Recipients & Domains"]
# Delivery was six blocks stacked on one page: profiles, the schedule, the schedule monitor, what
# had been generated, the send control and what had been sent. Set it up, say when, send it, see
# what happened.
# Email, added v1.2.135: whether the application can send, a test, and every email it tried.
# Price Monitor, added v1.2.136: the editions customers are owed - made, looked at and sent.
DELIVERY_NAVIGATION = ["Price Monitor", "Profiles", "Schedule", "Send", "History", "Email"]
CUSTOMER_REPORT_NAVIGATION = ["Period report", "Landed price calculator"]
# Who is reading right now, every attempt at the two doors, and what has been opened.
# Password requests, added v2.9: every press of "Forgot your password?" and what became of it.
USAGE_NAVIGATION = ["Who is here", "Sign-ins", "Password requests", "Pages opened"]
PRICE_NAVIGATION = ["What we hold", "Bring data in"]
RELATIONSHIP_NAVIGATION = ["The study", "The working behind it"]
FORECAST_NAVIGATION = ["What is available", "How methods are chosen", "How accurate they have been"]
INTELLIGENCE_NAVIGATION = [
    # Purchase History and Producer Signals were removed on 19 September 2026.
    #
    # Purchase History was titled "HTC's own purchase prices" and drew "what HTC paid BASF against
    # what it paid Wanhua". HTC buys nothing. Every transaction price in the store belongs to FNAG
    # and FoamPartner - two foam producers whose procurement history was merged in - and it ends in
    # 2017, so the page drew nine-year-old lines from other companies against a 2026 market with a
    # forecast band on the end.
    #
    # Producer Signals was the intake view for an automated extractor that has produced nothing
    # since it was written: both data/producer_signals.json and its rejected file are empty lists,
    # so not one candidate was ever even considered. The register that works - Market Signals, on
    # Market Intelligence - is maintained by hand and never touched this feed.
    #
    # The extractor code and its tests stay in the repo. Removing a page does not remove a
    # capability, and if the intake is ever wired to live sources the view can come back.
    #
    # Relationship method was added on 19 September 2026. The customer page had grown five sections
    # counting four different populations, and the three that were method evidence rather than
    # results - the series behind each number, the step-by-step chain walk with its lag check, and
    # the weekly lane's fill - moved here, together with the upstream reach control that drove half
    # the inconsistency.
    # Import, added 6 October 2026. Stefan: "I am getting sometimes documents/images with pricing
    # that are interesting to have." It is first in this list because it is the one area here that
    # takes something in rather than showing what is already held.
    "Import",
    # Reports, added 8 October 2026. Darren Millar wants a monthly or quarterly report on the raw
    # material movements to show his own customers, and Neveon wants one too. It sits beside Import
    # because the two are the ways something crosses the boundary of the application: one takes a
    # document in, the other sends one out.
    "Reports",
    "Data & Sources",
    # Investigation, added 19 October 2026. An observation the engine cannot explain is a case
    # with a chain of questions against it rather than a line in a rejection file. Stefan:
    # "I dont know how you are going to build that in the application but that is VITAL."
    #
    # It sits after Data & Sources because that page says what we hold and this one says what we
    # do not yet understand about it.
    "Investigation",
    "Chemical Relationships",
    "Relationship method",
    "Forecast Performance",
    # Forecast Method Management, added 20 October 2026 (Adaptive Forecast Method Selection, WP5):
    # which method makes each forecast, why, overrides and Challenger approval.
    "Forecast Method Management",
    # Forecasts Available, added 30 October 2026. Stefan: "What I really would like to have is a
    # very simple table showing which forecasts are now available, downloadable as csv, not too
    # complicated." It sits beside Forecast Method Management because that page is where a method
    # is changed and this one is where you see what the changes add up to.
    "Forecasts Available",
    "Delivered Price",
]


# A visible name on the left, the key `app.py` registers its renderer under on the right. The keys
# are the application's own wiring and do not move when a label does; `INTELLIGENCE_NAVIGATION`
# above is still the list of them, which is what the tests that guard reachability read.
INTERNAL_PAGES = {
    "What we hold": "Data & Sources",
    "Bring data in": "Import",
    "Open questions": "Investigation",
    "The study": "Chemical Relationships",
    "The working behind it": "Relationship method",
    "What is available": "Forecasts Available",
    "How methods are chosen": "Forecast Method Management",
    "How accurate they have been": "Forecast Performance",
    "Period report": "Reports",
    "Landed price calculator": "Delivered Price",
}


def _chose(mine: str, others: tuple[str, ...]) -> None:
    """One page is open at a time, whichever group it was chosen from.

    Two controls each hold their own value, so without this both would show something selected and
    the bar would claim two open pages. The chosen one wins and the other is cleared. Clicking the
    page already open deselects it in Streamlit's own handling, which would leave the admin on no
    page at all; that reads as "stay here".
    """
    chosen = st.session_state.get(mine)
    if chosen is None:
        # A group the open page does not belong to holds nothing. Nothing was chosen here.
        st.session_state[mine] = st.session_state.get("platform_admin_page")
        return
    st.session_state["platform_admin_page"] = chosen
    for key in others:
        st.session_state[key] = None


def _within(label: str, pages: list[str], key: str):
    """The pages inside one destination. A radio, like every other bar in the application.

    Not `st.tabs`: Streamlit runs the body of every tab on every render, so Forecasts built from
    tabs would draw the availability table, the method management page and the accuracy study each
    time anybody opened it, and make three engine calls to show one of them.
    """
    return st.radio(label, pages, horizontal=True, label_visibility="collapsed", key=key)


def build_service() -> PlatformAdminService:
    # v0.5.42: one store. The engine comes from platform_store, which follows DATABASE_URL.
    return PlatformAdminService(PlatformAdminRepository(platform_store_engine()))


def _as_utc(d: date, t: time = time.min) -> datetime:
    return datetime.combine(d, t, tzinfo=timezone.utc)


def _choices(label: str, options, held, key: str) -> list[str]:
    """A multiselect that can show everything the record holds, listed or not.

    A value the record holds and the list does not offer has to be on the list for the form to be
    drawn at all - Streamlit refuses a default that is not an option - and the one field that
    guarded against that did it by leaving the value out, so saving the form removed it. The owner
    account's entitlement holds the function "*", for everything: opening it and pressing Save
    would have taken that away without a word (found 24 November 2026).
    """
    held = sorted(held)
    offered = [*options, *(value for value in held if value not in options)]
    return st.multiselect(label, offered, default=held, key=key)


def _scope_editor(prefix: str, default: EntitlementScope | None = None) -> EntitlementScope:
    default = default or EntitlementScope()
    app_access = st.checkbox("Application access", value=default.application_access, key=f"{prefix}_app")
    features = _choices("Functions", FEATURE_OPTIONS, default.features, f"{prefix}_features")
    chemicals = _choices("Chemicals", CHEMICAL_OPTIONS, default.chemicals, f"{prefix}_chemicals")
    geographies = _choices("Geographies", GEOGRAPHY_OPTIONS, default.geographies, f"{prefix}_geographies")
    incoterms = _choices("Incoterms", INCOTERM_OPTIONS, default.incoterms, f"{prefix}_incoterms")
    packaging = _choices("Packaging", PACKAGING_OPTIONS, default.packaging, f"{prefix}_packaging")
    horizon = st.number_input("Forecast horizon (months)", min_value=0, max_value=36, value=int(default.forecast_horizon_months), key=f"{prefix}_horizon")
    report_formats = _choices("Report/data formats", REPORT_FORMAT_OPTIONS, default.report_formats, f"{prefix}_formats")
    frequencies = _choices("Delivery frequencies", FREQUENCY_OPTIONS, default.delivery_frequencies, f"{prefix}_freqs")
    channels = _choices("Delivery channels", CHANNEL_OPTIONS, default.delivery_channels, f"{prefix}_channels")
    return EntitlementScope(
        application_access=app_access,
        features=frozenset(features),
        chemicals=frozenset(chemicals),
        geographies=frozenset(geographies),
        incoterms=frozenset(incoterms),
        packaging=frozenset(packaging),
        forecast_horizon_months=int(horizon),
        report_formats=frozenset(report_formats),
        delivery_frequencies=frozenset(frequencies),
        delivery_channels=frozenset(channels),
    )


# The three small parts the record pages share live in `records`, beside the tab structure they
# belong to. Named here as well so the seven pages below read as they always did.
_reason_fields = reason_fields
_safe_action = safe_action


def _company_map(service: PlatformAdminService) -> dict[str, Company]:
    return {c.company_id: c for c in service.repo.list_companies()}


def _select_company(service: PlatformAdminService, key: str) -> str | None:
    companies = _company_map(service)
    if not companies:
        st.info("Create a company first.")
        return None
    # A deleted customer is still here, last and marked. Its users, recipients and entitlements
    # are rows that are kept, and this is the only way to them; leaving it out would have made
    # them unreachable until the customer was brought back.
    now = datetime.now(timezone.utc)
    gone = {cid for cid, company in companies.items() if is_deleted(company, at=now)}
    ids = [cid for cid in companies if cid not in gone] + [cid for cid in companies if cid in gone]
    return st.selectbox(
        "Company", ids, key=key,
        format_func=lambda cid: f"{companies[cid].name} ({cid})" + ("  -  deleted" if cid in gone else ""))


# How long before a contract or a grant running out is worth putting on the front page. A contract
# is a conversation with notice; a temporary grant simply stops, and a customer who loses a page
# mid-month without warning is the thing this is here to prevent.
CONTRACT_NOTICE_DAYS = 30
GRANT_NOTICE_DAYS = 7


def _commercial_decisions(service: PlatformAdminService, now: datetime) -> list[dict[str, str]]:
    """What on the commercial side is waiting for somebody, with the date it is waiting for.

    Only things a person has to act on. A contract that runs for another year and a grant that
    expired last month are both quiet: one needs nothing and the other has already happened.
    """
    waiting: list[dict[str, str]] = []
    for company in service.repo.list_companies():
        ends = company.contract_effective_to
        if ends is not None:
            days = (ends - now.date()).days if isinstance(ends, date) else None
            if days is not None and 0 <= days <= CONTRACT_NOTICE_DAYS:
                waiting.append({
                    "What": "Contract ends",
                    "Who": company.name,
                    "When": ends.isoformat(),
                    "In": f"{days} day{'' if days == 1 else 's'}",
                })
        # A product runs on its own dates (v1.2.134), so it runs out on its own date too - and
        # for a customer who holds only products, this line is the only notice there is.
        for held in service.repo.list_subscriptions(company.company_id):
            if not held.is_active(now) or held.effective_to is None:
                continue
            days = (held.effective_to.date() - now.date()).days
            if 0 <= days <= CONTRACT_NOTICE_DAYS:
                waiting.append({
                    "What": f"Product ends ({_subscription_words(held)})",
                    "Who": company.name,
                    "When": held.effective_to.date().isoformat(),
                    "In": f"{days} day{'' if days == 1 else 's'}",
                })
        for grant in service.repo.list_temporary_entitlements(company.company_id):
            if not grant.is_active(now):
                continue
            days = (grant.effective_to - now).days
            if 0 <= days <= GRANT_NOTICE_DAYS:
                waiting.append({
                    "What": f"Temporary grant ends ({grant.reason_type})",
                    "Who": company.name,
                    "When": grant.effective_to.date().isoformat(),
                    "In": f"{days} day{'' if days == 1 else 's'}",
                })
    return waiting


def _failed_deliveries(service: PlatformAdminService) -> list[dict[str, str]]:
    """Sends that did not arrive. A customer is not told; this page is the only place it shows."""
    try:
        records = DeliveryAttemptRepository(service.repo.engine).list_records(None)
    except Exception:          # the table is created on first use; an empty store is not a fault
        return []
    return [{
        "What": "Delivery failed",
        "Who": record.company_id,
        "When": str(record.attempted_at)[:16],
        "In": record.error_message or record.status,
    } for record in records if str(record.status).upper() not in {"DELIVERED", "SUCCESS", "SENT"}]


def _render_dashboard(service: PlatformAdminService,
                      internal_renderers: dict[str, object] | None = None) -> None:
    st.subheader("Dashboard")
    renderers = internal_renderers or {}

    # Did the data arrive, and what state are the forecasts in. Both are about the engine's store,
    # which this module does not reach into, so `app.py` draws them.
    market = renderers.get("Dashboard: market data")
    if callable(market):
        market()
    else:
        st.info("The market-data engine is not connected in this runtime.")

    st.markdown("### Anything needing a decision")
    now = datetime.now(timezone.utc)
    waiting = _commercial_decisions(service, now) + _failed_deliveries(service)

    questions = renderers.get("Open questions waiting")
    open_questions = None
    if callable(questions):
        try:
            open_questions = int(questions())
        except Exception:      # a number nobody can fetch is not a reason to lose the rest
            open_questions = None
    if open_questions:
        waiting.insert(0, {
            "What": "Open questions on the data",
            "Who": "Market data",
            "When": "-",
            "In": f"{open_questions} waiting to be worked",
        })

    if not service.repo.list_companies():
        st.info("No customers are configured yet. Create the first one to start defining what "
                "they may see and what they are sent.")
        if st.button("Create the first customer", type="primary", key="admin_create_first_company"):
            st.session_state["platform_admin_page"] = "Customers"
            st.rerun()
        return
    if not waiting:
        st.success("Nothing is waiting. No contract or grant runs out in the next month, every "
                   "delivery arrived, and no question on the data is open.")
        return
    st.dataframe(pd.DataFrame(waiting), width="stretch", hide_index=True)


STATUS_OPTIONS = ["ACTIVE", "TRIAL", "SUSPENDED", "CLOSED"]


def _company_kind(service: PlatformAdminService) -> RecordKind:
    return RecordKind(
        noun="company",
        id_of=lambda c: c.company_id,
        name_of=lambda c: f"{c.name} ({c.company_id})",
        to_row=lambda c: {
            "company_id": c.company_id, "name": c.name, "status": c.status,
            "contract_effective_from": c.contract_effective_from.isoformat(),
            "contract_effective_to": (c.contract_effective_to.isoformat()
                                      if c.contract_effective_to else ""),
        },
        from_row=lambda row: Company(
            required(row.get("company_id"), "company_id"),
            required(row.get("name"), "name"),
            (read_text(row.get("status")) or STATUS_OPTIONS[0]).upper(),
            read_date(row.get("contract_effective_from")) or date.today(),
            read_date(row.get("contract_effective_to")),
        ),
        save=lambda record, actor, reason: service.create_company(
            record, actor=actor, reason=reason),
    )


def _render_companies(service: PlatformAdminService) -> None:
    st.subheader("Customers")
    companies = service.repo.list_companies()

    def form(editing: Company | None) -> None:
        # Rebuilt when the choice changes - the key carries the id - so the fields show what is
        # stored rather than what the last render left behind.
        mark = form_mark(editing.company_id if editing else None)
        with st.form(f"company_form_{mark}"):
            company_id = st.text_input(
                "Company ID / code", value=editing.company_id if editing else "", placeholder="e.g. sf",
                disabled=editing is not None, key=f"company_id_{mark}",
                help="Fixed once the company exists. Choose it above to change its details.")
            name = st.text_input("Company name", value=editing.name if editing else "",
                                 key=f"company_name_{mark}")
            status = st.selectbox(
                "Status", STATUS_OPTIONS, key=f"company_status_{mark}",
                index=STATUS_OPTIONS.index(editing.status) if editing and editing.status in STATUS_OPTIONS else 0)
            effective_from = st.date_input(
                "Contract effective from", key=f"company_from_{mark}",
                value=editing.contract_effective_from if editing else date.today())
            has_end = st.checkbox(
                "Contract has end date", key=f"company_has_end_{mark}",
                value=bool(editing and editing.contract_effective_to))
            # Never greyed out. Inside a form a tick does nothing until Save, so a date that waited
            # for the tick could not be typed at all: the contract got an end date a year out
            # whether or not that was the date.
            effective_to = st.date_input(
                "Contract effective to (used only when the box above is ticked)",
                key=f"company_to_{mark}",
                value=(editing.contract_effective_to if editing and editing.contract_effective_to
                       else date.today() + timedelta(days=365)))
            actor, reason = _reason_fields(f"company_{mark}")
            submitted = st.form_submit_button(
                "Save changes" if editing else "Create company", type="primary")
            if submitted:
                _safe_action(lambda: service.create_company(
                    Company((editing.company_id if editing else company_id).strip(), name.strip(),
                            status, effective_from, effective_to if has_end else None),
                    actor=actor, reason=reason,
                ))

    record_tabs(_company_kind(service), companies, form, deactivate=service.deactivate,
                key="company", listed=lambda c: dict(c.__dict__))


def _package_kind(service: PlatformAdminService) -> RecordKind:
    return RecordKind(
        noun="package",
        id_of=lambda p: p.package_id,
        name_of=lambda p: f"{p.name} ({p.package_id})",
        to_row=lambda p: {"package_id": p.package_id, "name": p.name, "active": p.active,
                          **scope_cells(p.scope)},
        from_row=lambda row: CommercialPackage(
            required(row.get("package_id"), "package_id"),
            required(row.get("name"), "name"),
            scope_from_cells(row),
            read_flag(row.get("active")),
        ),
        save=lambda record, actor, reason: service.save_package(
            record, actor=actor, reason=reason),
    )


def _render_packages(service: PlatformAdminService) -> None:
    st.subheader("Package Templates")
    st.caption("Templates seed a company entitlement. They are never the contractual truth after creation.")
    packages = service.repo.list_packages()

    def form(editing: CommercialPackage | None) -> None:
        mark = form_mark(editing.package_id if editing else None)
        with st.form(f"package_form_{mark}"):
            package_id = st.text_input(
                "Package ID", value=editing.package_id if editing else "", disabled=editing is not None,
                key=f"package_id_{mark}",
                help="Fixed once the template exists. Choose it above to change its contents.")
            name = st.text_input("Package name", value=editing.name if editing else "",
                                 key=f"package_name_{mark}")
            active = st.checkbox("Active", value=editing.active if editing else True,
                                 key=f"package_active_{mark}")
            scope = _scope_editor(f"package_{mark}", editing.scope if editing else None)
            actor, reason = _reason_fields(f"package_{mark}")
            submitted = st.form_submit_button(
                "Save changes" if editing else "Create template", type="primary")
            if submitted:
                _safe_action(lambda: service.save_package(
                    CommercialPackage((editing.package_id if editing else package_id).strip(),
                                      name.strip(), scope, active), actor=actor, reason=reason
                ))

    record_tabs(_package_kind(service), packages, form, deactivate=service.deactivate, key="package",
                listed=lambda p: {"Package ID": p.package_id, "Name": p.name, "Active": p.active,
                                  **scope_to_dict(p.scope)})


def _permanent_kind(service: PlatformAdminService, company_id: str) -> RecordKind:
    return RecordKind(
        noun="entitlement", gone="ended",
        id_of=lambda e: e.entitlement_id,
        name_of=lambda e: f"{e.entitlement_id} (from {e.effective_from.date()})",
        to_row=lambda e: {
            "entitlement_id": e.entitlement_id, "package_id": e.package_id or "",
            "effective_from": e.effective_from.date().isoformat(),
            "effective_to": e.effective_to.date().isoformat() if e.effective_to else "",
            **scope_cells(e.scope)},
        from_row=lambda row: CompanyEntitlement(
            required(row.get("entitlement_id"), "entitlement_id"), company_id,
            scope_from_cells(row),
            _as_utc(read_date(row.get("effective_from")) or date.today()),
            _as_utc(read_date(row.get("effective_to"))) if read_date(row.get("effective_to")) else None,
            read_text(row.get("package_id")) or None,
        ),
        save=lambda record, actor, reason: service.set_permanent_entitlement(
            record, actor=actor, reason=reason),
    )


def _render_permanent(service: PlatformAdminService) -> None:
    st.subheader("Permanent Entitlements")
    st.caption("A company has one contractual entitlement, not a list of them, so Create makes "
               "that one and Edit holds it.")
    company_id = _select_company(service, "perm_company")
    if not company_id:
        return
    current = service.repo.get_company_entitlement(company_id)
    packages = service.repo.list_packages()

    def form(editing: CompanyEntitlement | None) -> None:
        mark = form_mark(editing.entitlement_id if editing else None)
        if editing is None and packages:
            st.markdown("**Seed from package template**")
            with st.form("seed_package_form"):
                package_id = st.selectbox("Package template", [p.package_id for p in packages], format_func=lambda pid: next(p.name for p in packages if p.package_id == pid))
                entitlement_id = st.text_input("Entitlement ID", value=current.entitlement_id if current else f"perm-{company_id}")
                effective_from = st.date_input("Effective from", value=date.today(), key="seed_eff")
                actor, reason = _reason_fields("seed")
                if st.form_submit_button("Create/replace from template"):
                    _safe_action(lambda: service.create_entitlement_from_package(
                        company_id=company_id, package_id=package_id, entitlement_id=entitlement_id.strip(),
                        effective_from=_as_utc(effective_from), actor=actor, reason=reason,
                    ))
            st.markdown("**Or set the contractual entitlement directly**")
        with st.form(f"permanent_form_{mark}"):
            entitlement_id = st.text_input("Entitlement ID", key=f"perm_id_{mark}", value=editing.entitlement_id if editing else f"perm-{company_id}")
            package_ref = st.text_input("Originating package ID (optional)", key=f"perm_pkg_{mark}", value=(editing.package_id or "") if editing else "")
            effective_from = st.date_input("Effective from", key=f"perm_from_{mark}", value=editing.effective_from.date() if editing else date.today())
            has_end = st.checkbox("Entitlement has end date", key=f"perm_has_end_{mark}", value=editing.effective_to is not None if editing else False)
            effective_to = st.date_input("Effective to (used only when the box above is ticked)", key=f"perm_to_{mark}", value=editing.effective_to.date() if editing and editing.effective_to else date.today() + timedelta(days=365))
            scope = _scope_editor(f"permanent_{mark}", editing.scope if editing else None)
            actor, reason = _reason_fields(f"permanent_{mark}")
            if st.form_submit_button("Save contractual entitlement", type="primary"):
                _safe_action(lambda: service.set_permanent_entitlement(
                    CompanyEntitlement(
                        entitlement_id.strip(), company_id, scope, _as_utc(effective_from),
                        _as_utc(effective_to) if has_end else None, package_ref.strip() or None,
                    ), actor=actor, reason=reason,
                ))

    shown = record_tabs(_permanent_kind(service, company_id), [current] if current else [], form,
                        deactivate=service.deactivate, key=f"permanent_{company_id}")
    if shown:
        st.json(scope_to_dict(shown[0].scope))


# ------------------------------------------------------------------------------------- the products
# CR-2026-11-26-01, first piece of work. A product is chosen as it is sold - product, material
# group, origin regions - and the page says what that costs and what it opens before it is saved.
MARKETS_HELD = "Markets held"       # what `app.py` registers the engine's answer under


def _money(amount: int) -> str:
    return f"{products.CURRENCY} {amount:,}"


def _chemical_name(code: str) -> str:
    """A chemical as a person writes it. The store's list of names first, then the route graph's.

    The display names were written for what we hold prices for. A feedstock we hold none for -
    carbon monoxide, the xylenes - is on the route graph and not on that list, and came out as
    its code.
    """
    from raw_material_forecasting.chemicals import display_chemical

    name = display_chemical(code)
    if name != code:
        return name
    node = products.route_graph().node(code)
    # The graph's short name - "CO", "Cumene", "Naphtha" - which is what Chemical Relationships
    # draws, so a feedstock reads the same here as on the page that shows where it sits.
    return node.display_name if node is not None and node.display_name else code


def _subscription_fee(one: Subscription) -> int | None:
    try:
        return products.fee(one.product, one.edition, one.material_group, len(one.regions))
    except ValueError:
        return None                 # a row from before a product or group was renamed


def _subscription_price(one: Subscription) -> products.Price | None:
    """The price agreed for one product: the list, the discount, and the amount for its term."""
    try:
        return products.price(
            one.product, one.edition, one.material_group, len(one.regions),
            discount=one.annual_discount, start=one.effective_from.date(),
            end=one.effective_to.date() if one.effective_to else None)
    except ValueError:
        return None


def _subscription_words(one: Subscription) -> str:
    try:
        what = products.offer(one.product, one.edition).name
        which = products.group(one.material_group).name
    except ValueError:
        what, which = f"{one.product} / {one.edition}", one.material_group
    return f"{what}, {which}, {_region_names(one.regions)}"


def _region_names(codes) -> str:
    known = [region.name for region in products.REGIONS if region.code in set(codes)]
    unknown = sorted(code for code in codes if code not in {r.code for r in products.REGIONS})
    return ", ".join([*known, *unknown]) or "no region"


def _subscription_kind(service: PlatformAdminService, company_id: str) -> RecordKind:
    return RecordKind(
        noun="product", gone="ended",
        id_of=lambda s: s.subscription_id,
        name_of=_subscription_words,
        to_row=lambda s: {
            "subscription_id": s.subscription_id, "product": s.product, "edition": s.edition,
            "material_group": s.material_group, "regions": cell_list(sorted(s.regions)),
            "effective_from": s.effective_from.date().isoformat(),
            "effective_to": s.effective_to.date().isoformat() if s.effective_to else ""},
        from_row=lambda row: Subscription(
            required(row.get("subscription_id"), "subscription_id"), company_id,
            required(row.get("product"), "product").upper(),
            (read_text(row.get("edition")) or products.ANNUAL).upper(),
            required(row.get("material_group"), "material_group").upper(),
            frozenset(code.upper() for code in read_list(row.get("regions"))),
            _as_utc(read_date(row.get("effective_from")) or date.today()),
            _as_utc(read_date(row.get("effective_to"))) if read_date(row.get("effective_to")) else None,
        ),
        save=lambda record, actor, reason: service.save_subscription(
            record, actor=actor, reason=reason),
    )


def _price_state(markets, chemical: str, region_code: str) -> str:
    """Whether we hold a price for one material in one region: now, only an old one, or none."""
    if markets is None:
        return "Not known here"
    mine = [priced for code, geography, priced in markets
            if products.region_of(geography) == region_code
            and chemical_allowed(code, frozenset({chemical}))]
    if any(mine):
        return "Current price"
    return "Old prices only" if mine else "No price held"


def _what_it_opens(group_code: str, region_codes: list[str], markets) -> None:
    """What the choice on screen would give a customer today, counted from what we hold.

    Stefan, 26 November 2026, on Rigid Foam with two of its three materials unpriced: sell it as
    it is. Then the place it is sold has to say what "as it is" is, material by material, so the
    customer hears it from HTC and not from an empty page.
    """
    held = products.group(group_code)
    regions = [region for region in products.REGIONS if region.code in set(region_codes)]
    st.markdown("**What this opens today**")
    if markets is None:
        st.caption("The market data could not be read from here, so this lists what the choice "
                   "names and not which of it holds a price.")
    if not held.materials:
        st.write(held.said)
        if markets is not None:
            for region in regions:
                chemicals = {code for code, geography, priced in markets
                             if priced and products.region_of(geography) == region.code}
                st.write(f"{region.name}: {len(chemicals)} chemicals with a current price.")
        return
    st.dataframe(pd.DataFrame([
        {"Material": _chemical_name(material),
         **{region.name: _price_state(markets, material, region.code) for region in regions}}
        for material in held.materials]), hide_index=True, width="stretch")
    feed = products.feedstocks(group_code)
    rows = [{"Feedstock": _chemical_name(code),
             **{region.name: _price_state(markets, code, region.code) for region in regions}}
            for code in feed]
    priced = sum(1 for row in rows if "Current price" in row.values())
    said = f"Related feedstocks: {len(feed)} belong to these materials."
    if markets is not None:
        said += f" {priced} of them hold a current price in the regions chosen."
    st.write(said)
    with st.expander("The feedstocks by name"):
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")


def _where_each_market_sits(markets) -> None:
    """Which of the store's market names lies in which region. Drawn so that it can be corrected.

    Stefan named the three regions; which market belongs to which is a reading, and a market the
    store holds under a name no region lists is opened for nobody. This is where that shows.

    Written out as lines since v1.2.134. As a table, APAC's thirteen markets were one cell, cut
    off after "South C" (seen on the live site, 26 November 2026) - the one row whose whole
    purpose was to be read to the end.
    """
    held = sorted({geography for _code, geography, _priced in markets}) if markets is not None else None
    names = held if held is not None else sorted(
        {name for region in products.REGIONS for name in region.geographies}
        | set(products.HELD_BACK_FOR_MEA))
    placed: dict[str, list[str]] = {}
    for name in names:
        placed.setdefault(products.where(name), []).append(name)
    sold = [region.name for region in products.REGIONS]
    for where in [*sold, "Held back for MEA", "No region"]:
        if where in placed:
            st.markdown(f"**{where}** ({'sold' if where in sold else 'not sold'}, "
                        f"{len(placed[where])}): " + ", ".join(placed[where]))
    if "No region" in placed:
        st.warning("Held in the store and in no region, so no product opens them: "
                   + ", ".join(placed["No region"]) + ".")
    if held is None:
        st.caption("The market data could not be read from here; these are the names the "
                   "regions are made of, not the ones the store holds.")


def _price_list() -> None:
    st.caption("US dollars per company per year, as on the deck's pricing pages. Held for "
               "reference: nothing is invoiced from here.")
    st.dataframe(pd.DataFrame(products.price_list()), hide_index=True, width="stretch")


def _render_products(service: PlatformAdminService, markets_held=None) -> None:
    st.subheader("Products")
    st.caption("What a customer bought: a product, a material group and the origin regions. "
               "The fee comes from the price list and what it opens is worked out from the choice. "
               "A product is added to whatever the customer has under the entitlements beside "
               "this page; the trial is one of those and is not a product.")
    company_id = _select_company(service, "product_company")
    if not company_id:
        return
    company = service.repo.get_company(company_id)
    held = service.repo.list_subscriptions(company_id)
    markets = markets_held() if callable(markets_held) else None
    now = datetime.now(timezone.utc)

    in_force = [one for one in held if one.is_active(now)]
    if in_force:
        total = sum(fee for fee in map(_subscription_fee, in_force) if fee is not None)
        agreed = sum(one.agreed for one in map(_subscription_price, in_force) if one is not None)
        st.write(f"In force today: {len(in_force)} "
                 f"{'product' if len(in_force) == 1 else 'products'}, {_money(total)} a year by "
                 f"the price list."
                 + (f" Agreed with this customer: {_money(agreed)} a year." if agreed != total
                    else ""))
    access = [one for one in in_force if one.product == products.DIRECT_ACCESS]
    if len(access) > 1:
        st.warning("This customer holds Direct Access more than once. In the application the "
                   "groups and the regions are joined: every group held is open in every region "
                   "held, not each group in its own regions only.")

    offers = [offer.key for offer in products.OFFERS]
    groups = [group.code for group in products.GROUPS]
    regions = [region.code for region in products.REGIONS]

    def form(editing: Subscription | None) -> None:
        mark = form_mark(editing.subscription_id if editing else None)
        # Not an `st.form`: inside one nothing is worked out until Save, and the point of this
        # page is to see the fee and what the choice opens BEFORE saving it.
        editing_key = f"{editing.product}:{editing.edition}" if editing else None
        chosen = st.selectbox(
            "Product", offers, key=f"sub_offer_{mark}",
            index=offers.index(editing_key) if editing_key in offers else 0,
            format_func=lambda key: next(o.name for o in products.OFFERS if o.key == key))
        offer = next(o for o in products.OFFERS if o.key == chosen)
        st.caption(offer.delivers + ".")
        group_code = st.selectbox(
            "Material group", groups, key=f"sub_group_{mark}",
            index=groups.index(editing.material_group) if editing and editing.material_group in groups else 0,
            format_func=lambda code: products.group(code).name)
        st.caption(products.group(group_code).said)
        region_codes = st.multiselect(
            "Origin regions", regions, key=f"sub_regions_{mark}",
            default=[code for code in regions if editing and code in editing.regions],
            format_func=lambda code: products.region(code).name)
        from_col, to_col = st.columns(2)
        with from_col:
            effective_from = st.date_input(
                "Starts on", key=f"sub_from_{mark}",
                value=editing.effective_from.date() if editing else date.today())
        # The tick box is read before the date it switches off is drawn, and drawn after it:
        # above "Ends on" it pushed that field a line below "Starts on" (seen on the live site).
        open_ended = bool(st.session_state.get(
            f"sub_open_{mark}", bool(editing and editing.effective_to is None)))
        with to_col:
            effective_to = st.date_input(
                "Ends on", key=f"sub_to_{mark}", disabled=open_ended,
                value=(editing.effective_to.date() if editing and editing.effective_to
                       else effective_from + timedelta(days=365)))
        open_ended = st.checkbox(
            "No end date", key=f"sub_open_{mark}",
            value=bool(editing and editing.effective_to is None))

        # What was taken off the annual fee for this customer (Stefan, 27 November 2026, on
        # Sheela Foam: "a discount of USD 1000 on the total annual amount").
        discount = int(st.number_input(
            "Discount on the annual fee (USD)", min_value=0, step=100,
            value=int(editing.annual_discount) if editing else 0, key=f"sub_discount_{mark}",
            help="Taken off the annual fee on the price list. The amount for a term shorter or "
                 "longer than a year is worked out from what is left and the two dates."))
        if region_codes:
            fee = products.fee(offer.product, offer.edition, group_code, len(region_codes))
            try:
                agreed = products.price(
                    offer.product, offer.edition, group_code, len(region_codes),
                    discount=discount, start=effective_from,
                    end=None if open_ended else effective_to)
            except ValueError as exc:
                agreed = None
                st.error(f"{exc}.")
            figures = [("Annual fee by the price list", fee,
                        "US dollars per company per year. For reference: nothing is invoiced "
                        "from here.")]
            if agreed is not None and agreed.discount:
                figures.append(("Agreed a year", agreed.agreed,
                                "The price list less the discount."))
            if (agreed is not None and agreed.for_the_term is not None
                    and agreed.for_the_term != agreed.agreed):
                figures.append((f"For this term ({agreed.term})", agreed.for_the_term,
                                "The annual amount agreed, for the part of a year between the "
                                "two dates."))
            for column, (label, amount, said) in zip(st.columns(len(figures)), figures):
                column.metric(label, _money(amount), help=said)
            if len(figures) > 1:
                st.caption(
                    f"{_money(fee)} a year by the price list"
                    + (f", less {_money(agreed.discount)}, is {_money(agreed.agreed)} a year"
                       if agreed.discount else "")
                    + (f". {agreed.term.capitalize()} is {agreed.share:.0%} of a year: "
                       f"{_money(agreed.for_the_term)}"
                       if agreed.for_the_term is not None
                       and agreed.for_the_term != agreed.agreed else "")
                    + ". Nothing is invoiced from here.")
            if not products.DELIVERED_TODAY[offer.product]:
                st.warning(products.NOT_DELIVERED_YET[offer.product])
            _what_it_opens(group_code, region_codes, markets)
        else:
            st.info("Choose at least one origin region to see the fee and what it opens.")
        ends = None if open_ended else effective_to
        if (offer.product == products.DIRECT_ACCESS and company and company.contract_effective_to
                and (ends is None or ends > company.contract_effective_to)):
            st.caption(f"This product runs on its own dates. The customer's contract ends on "
                       f"{company.contract_effective_to}; after that day they keep what this "
                       f"product opens and lose what their entitlements opened.")

        actor, reason = _reason_fields(f"sub_{mark}")
        if st.button("Save changes" if editing else "Add this product", type="primary",
                     key=f"sub_save_{mark}"):
            _safe_action(lambda: service.save_subscription(
                Subscription(
                    editing.subscription_id if editing else f"sub-{company_id}-{uuid4().hex[:8]}",
                    company_id, offer.product, offer.edition, group_code,
                    frozenset(region_codes), _as_utc(effective_from),
                    _as_utc(ends) if ends else None, discount),
                actor=actor, reason=reason))

    def listed(one: Subscription) -> dict:
        fee = _subscription_fee(one)
        agreed = _subscription_price(one)
        try:
            what, which = products.offer(one.product, one.edition).name, products.group(one.material_group).name
        except ValueError:
            what, which = f"{one.product} / {one.edition}", one.material_group
        return {"Product": what, "Material group": which, "Regions": _region_names(one.regions),
                "Annual fee": _money(fee) if fee is not None else "not on the price list",
                "Discount": _money(agreed.discount) if agreed is not None and agreed.discount else "-",
                "Agreed a year": _money(agreed.agreed) if agreed is not None else "-",
                "For the term": (f"{_money(agreed.for_the_term)} for {agreed.term}"
                                 if agreed is not None and agreed.for_the_term is not None
                                 else "runs on"),
                "From": one.effective_from.date(),
                "To": one.effective_to.date() if one.effective_to else None,
                "In force": "Yes" if one.is_active(now) else "No"}

    record_tabs(_subscription_kind(service, company_id), held, form, deactivate=service.deactivate,
                key=f"product_{company_id}", listed=listed)

    with st.expander("Price list"):
        _price_list()
    with st.expander("Where each market sits"):
        _where_each_market_sits(markets)


TEMPORARY_REASONS = ["Trial", "Evaluation", "Commercial Exception"]


def _temporary_kind(service: PlatformAdminService, company_id: str) -> RecordKind:
    return RecordKind(
        noun="grant", gone="ended",
        id_of=lambda g: g.entitlement_id,
        name_of=lambda g: f"{g.entitlement_id} ({g.reason_type}, to {g.effective_to.date()})",
        to_row=lambda g: {
            "entitlement_id": g.entitlement_id, "reason_type": g.reason_type, "reason": g.reason,
            "effective_from": g.effective_from.date().isoformat(),
            "effective_to": g.effective_to.date().isoformat(),
            "approved_by": g.approved_by, **scope_cells(g.scope)},
        from_row=lambda row: TemporaryEntitlement(
            required(row.get("entitlement_id"), "entitlement_id"), company_id,
            scope_from_cells(row),
            _as_utc(read_date(row.get("effective_from")) or date.today()),
            _as_utc(read_date(row.get("effective_to")) or (date.today() + timedelta(days=14))),
            read_text(row.get("reason_type")) or TEMPORARY_REASONS[0],
            required(row.get("reason"), "reason"),
            read_text(row.get("approved_by")) or "HTC Platform Admin",
            read_text(row.get("approved_by")) or "HTC Platform Admin",
        ),
        save=lambda record, actor, reason: service.grant_temporary_entitlement(
            record, actor=actor, reason=reason),
    )


def _render_temporary(service: PlatformAdminService) -> None:
    st.subheader("Temporary Entitlements")
    company_id = _select_company(service, "temp_company")
    if not company_id:
        return
    grants = service.repo.list_temporary_entitlements(company_id)

    def form(editing: TemporaryEntitlement | None) -> None:
        mark = form_mark(editing.entitlement_id if editing else None)
        with st.form(f"temporary_form_{mark}"):
            entitlement_id = st.text_input("Temporary entitlement ID", key=f"temp_id_{mark}", value=editing.entitlement_id if editing else f"temp-{company_id}-{uuid4().hex[:8]}")
            reason_type = st.selectbox("Reason type", TEMPORARY_REASONS, key=f"temp_type_{mark}",
                                       index=TEMPORARY_REASONS.index(editing.reason_type) if editing and editing.reason_type in TEMPORARY_REASONS else 0)
            business_reason = st.text_input("Business reason", key=f"temp_why_{mark}", value=editing.reason if editing else "")
            effective_from = st.date_input("Effective from", key=f"temp_from_{mark}", value=editing.effective_from.date() if editing else date.today())
            effective_to = st.date_input("Expires on", key=f"temp_to_{mark}", value=editing.effective_to.date() if editing else date.today() + timedelta(days=14))
            approved_by = st.text_input("Approved by", key=f"temp_by_{mark}", value=editing.approved_by if editing else "HTC Platform Admin")
            scope = _scope_editor(f"temporary_{mark}", editing.scope if editing else None)
            actor, audit_reason = _reason_fields(f"temporary_{mark}")
            if st.form_submit_button("Save changes" if editing else "Grant temporary entitlement", type="primary"):
                _safe_action(lambda: service.grant_temporary_entitlement(
                    TemporaryEntitlement(
                        entitlement_id.strip(), company_id, scope, _as_utc(effective_from), _as_utc(effective_to),
                        reason_type, business_reason.strip(), actor.strip(), approved_by.strip(),
                    ), actor=actor, reason=audit_reason,
                ))

    now = datetime.now(timezone.utc)
    record_tabs(_temporary_kind(service, company_id), grants, form, deactivate=service.deactivate,
                key=f"temporary_{company_id}",
                listed=lambda g: {
                    "ID": g.entitlement_id, "Type": g.reason_type, "Reason": g.reason,
                    "From": g.effective_from, "To": g.effective_to, "Active now": g.is_active(now),
                    "Scope": scope_to_dict(g.scope)})


def _user_kind(service: PlatformAdminService, company_id: str) -> RecordKind:
    return RecordKind(
        noun="user",
        id_of=lambda u: u.user_id,
        name_of=lambda u: f"{u.email} ({u.role})",
        to_row=lambda u: {"user_id": u.user_id, "email": u.email, "role": u.role,
                          "active": u.active, **scope_cells(u.scope)},
        from_row=lambda row: UserAccess(
            required(row.get("user_id"), "user_id"), company_id,
            required(row.get("email"), "email"),
            (read_text(row.get("role")) or ROLE_OPTIONS[0]).upper(),
            scope_from_cells(row), read_flag(row.get("active")),
        ),
        save=lambda record, actor, reason: service.create_user(
            record, actor=actor, reason=reason),
    )


def _render_users(service: PlatformAdminService) -> None:
    st.subheader("Users")
    company_id = _select_company(service, "user_company")
    if not company_id:
        return
    users = service.repo.list_users(company_id)
    # An account is prepared before its first day (v1.2.139). Said here so that a user who cannot
    # sign in yet is not taken for a mistake.
    starts = service.access_starts_on(company_id)
    if starts is not None:
        st.info(f"Nothing this customer holds is in force yet: their access starts on "
                f"{starts.day} {starts:%B %Y}. Users and passwords can be made now; they can "
                "sign in from that day.")

    def form(editing: UserAccess | None) -> None:
        mark = form_mark(editing.user_id if editing else None)
        # Outside the form, so that ticking it acts at once: the scope fields are drawn only when
        # it is unticked. Inside the form it sat ticked above an unticked "Application access" and
        # eight empty lists, which read as a user who sees everything and may open nothing (seen
        # on the live site, 26 November 2026).
        #
        # v1.2.133. A customer who bought a product holds its materials and their feedstocks by
        # code, and the scope fields offer no feedstock: ticked, the user is given whatever the
        # company holds, today and after any change to it.
        everything = st.checkbox(
            "Sees everything the company holds", key=f"user_all_{mark}",
            value=editing.scope == ALL_OF_THE_COMPANYS if editing else True,
            help="The usual choice. The user sees what the company's products and "
                 "entitlements open, no more, and follows them when they change. Untick to "
                 "give this user less: the fields to choose from then appear in the form.")
        with st.form(f"user_form_{mark}"):
            user_id = st.text_input(
                "User ID", value=editing.user_id if editing else f"user-{uuid4().hex[:8]}",
                disabled=editing is not None, key=f"user_id_{mark}")
            name = st.text_input("Name", value=editing.name if editing else "",
                                 key=f"user_name_{mark}")
            email = st.text_input("User email", value=editing.email if editing else "",
                                  key=f"user_email_{mark}")
            role = st.selectbox(
                "Role", ROLE_OPTIONS, key=f"user_role_{mark}",
                index=ROLE_OPTIONS.index(editing.role) if editing and editing.role in ROLE_OPTIONS else 0)
            active = st.checkbox("Active", value=editing.active if editing else True,
                                 key=f"user_active_{mark}")
            scope = (ALL_OF_THE_COMPANYS if everything else
                     _scope_editor(f"user_{mark}", editing.scope if editing else None))
            actor, reason = _reason_fields(f"user_{mark}")
            if st.form_submit_button("Save changes" if editing else "Create user", type="primary"):
                _safe_action(lambda: service.create_user(
                    UserAccess((editing.user_id if editing else user_id).strip(), company_id,
                               email.strip(), role, scope, active, name.strip()),
                    actor=actor, reason=reason
                ))

    # When each of them was last in, asked once for the company (v2.1). The list said whether a
    # password had been handed out and nothing about whether it was ever used, so an account
    # nobody has touched since July looked exactly like one in daily use.
    last_in = service.last_sign_in_by_email(company_id)
    now = datetime.now(timezone.utc)
    record_tabs(_user_kind(service, company_id), users, form, deactivate=service.deactivate,
                key=f"user_{company_id}",
                listed=lambda u: {
                    "Name": u.name or "-", "User ID": u.user_id, "Email": u.email,
                    "Role": u.role, "Active": u.active,
                    "Password": _password_state(service, u.email),
                    "Last signed in": _ago(last_in.get(normalise_email(u.email)), now),
                    "Scope": scope_to_dict(u.scope)},
                # The password belongs to the user whose row was clicked. It had a dropdown of its
                # own under the list: a second chooser, which could be on a different user from
                # the form above it.
                after=lambda u: _render_user_password(service, u))


def _password_state(service: PlatformAdminService, email: str) -> str:
    """What this account's sign-in looks like, in the user list."""
    credential = service.repo.get_user_credential(email)
    if credential is None:
        return "Not handed out"
    if credential.must_change:
        return "Handed out, not yet replaced"
    return "Chosen by the user"


def _suggested_password() -> str:
    """A password worth handing over: unguessable, and sayable down a telephone line.

    Three words and a number beat a random string here, because this one gets read out or typed
    into a message and then typed again at the other end. It stops guarding the account the moment
    the customer signs in - `set_user_password` marks it as still to be replaced - so its whole
    job is to survive one trip and be entered correctly.
    """
    words = ("Harbour", "Reactor", "Monsoon", "Lattice", "Foundry", "Quarry", "Pigment",
             "Granite", "Compass", "Kiln", "Meridian", "Tanker", "Bellows", "Cinder")
    picked = [secrets.choice(words) for _ in range(3)]
    return "-".join(picked) + "-" + str(secrets.randbelow(90) + 10) + "!"


def _set_password_and_welcome(service: PlatformAdminService, user: UserAccess, password: str,
                              actor: str, reason: str) -> None:
    """Set the start password and email it to the user, in that order.

    The password first: a password the rules refuse must be refused before anything is sent. If
    Microsoft then does not take the message the password stays set, and the refusal says so -
    it is still in the form, to be passed on by hand or replaced.
    """
    service.set_user_password(user.email, password, actor=actor, reason=reason)
    made = mail.mailer_for(service.repo).send(
        [user.email], subject=welcome.SUBJECT,
        body=welcome.body(name=user.name, email=user.email, password=password,
                          address=welcome.application_address(),
                          starts=service.access_starts_on(user.company_id)),
        purpose=welcome.PURPOSE, sent_by=actor, company_id=user.company_id)
    if made.status != mail.ACCEPTED:
        raise ConfigurationError(
            f"The password was set, but the welcome email was not sent: {made.error} "
            "Pass the password on yourself, or set a new one and send it again.")


def _render_user_password(service: PlatformAdminService, user: UserAccess) -> None:
    """Handing a customer their first password, and resetting one they have lost.

    Stefan sets it here; the application makes them replace it before it opens (see
    `_render_password_change` in app.py). HTC never holds a customer's own password: what is
    stored is a PBKDF2 digest, and nothing on this screen can read one back.

    Since v1.2.143 the same screen can send it on (Stefan, 27 November 2026: "Will the user get
    an email with this PW?" - "Yes I think that welcome button saves me time"). And a suggested
    password is put into the two fields, where it had to be copied into each by hand.
    """
    if not user.active:          # a deleted user cannot sign in, so there is nothing to hand over
        return
    mark = form_mark(user.user_id)
    with st.expander("Sign-in password"):
        st.caption(f"Sign-in for {user.email}: {_password_state(service, user.email)}")

        suggestion_key = f"user_password_suggestion_{user.user_id}"
        if st.button("Suggest a password", key=f"suggest_{user.user_id}"):
            made = _suggested_password()
            st.session_state[suggestion_key] = made
            # Before the two fields are drawn in this run, so they come up filled.
            st.session_state[f"user_password_{mark}"] = made
            st.session_state[f"user_password_confirm_{mark}"] = made
        suggestion = st.session_state.get(suggestion_key, "")
        if suggestion:
            st.code(suggestion, language=None)
            st.caption("It is filled in below. The user replaces it the first time they sign in.")

        mailer = mail.mailer_for(service.repo)
        with st.form(f"user_password_form_{mark}"):
            password = st.text_input(
                "Password to hand over", type="password",
                help=f"At least {MINIMUM_PASSWORD_LENGTH} characters, and three of: small "
                     "letter, capital, digit, punctuation.",
                key=f"user_password_{mark}")
            confirm = st.text_input("Confirm", type="password",
                                    key=f"user_password_confirm_{mark}")
            actor, reason = _reason_fields(f"user_password_{mark}")
            only_set, and_send = st.columns(2)
            with only_set:
                set_it = st.form_submit_button("Set this password")
            with and_send:
                send_it = st.form_submit_button("Set it and email it to the user", type="primary",
                                                disabled=not mailer.configured)
            if mailer.configured:
                st.caption(f"The email goes to {user.email} from {mailer.sender_address}: where "
                           "to sign in, this password, and that it has to be replaced at the "
                           "first sign-in.")
            else:
                st.caption("The application cannot send email here, so the password is passed "
                           "on by hand. Deliveries, Email says what is not set.")
            if set_it or send_it:
                if password != confirm:
                    st.error("The two passwords are not the same.")
                elif send_it:
                    _safe_action(lambda: _set_password_and_welcome(
                        service, user, password, actor, reason),
                        done=f"Password set and the welcome email sent to {user.email}.")
                else:
                    _safe_action(lambda: service.set_user_password(
                        user.email, password, actor=actor, reason=reason))


def _recipient_kind(service: PlatformAdminService, company_id: str) -> RecordKind:
    return RecordKind(
        noun="recipient",
        id_of=lambda r: r.recipient_id,
        name_of=lambda r: f"{r.name} <{r.email}>",
        to_row=lambda r: {"recipient_id": r.recipient_id, "name": r.name, "email": r.email,
                          "active": r.active, "external_exception": r.external_exception,
                          "exception_reason": r.exception_reason or ""},
        from_row=lambda row: Recipient(
            required(row.get("recipient_id"), "recipient_id"), company_id,
            required(row.get("email"), "email"),
            required(row.get("name"), "name"),
            read_flag(row.get("external_exception"), default=False),
            read_text(row.get("exception_reason")) or None,
            read_flag(row.get("active")),
        ),
        # The domain rule is the service's and the import does not go round it: an address outside
        # the company's approved domains is refused unless the sheet carries the exception and the
        # reason for it, exactly as the form demands.
        save=lambda record, actor, reason: service.add_recipient(
            record, actor=actor, reason=reason, allow_external=record.external_exception,
            exception_reason=record.exception_reason),
    )


def _render_recipients(service: PlatformAdminService) -> None:
    st.subheader("Recipients & Domains")
    company_id = _select_company(service, "recipient_company")
    if not company_id:
        return
    current_domains = sorted(service.repo.list_approved_domains(company_id))
    with st.form("domain_form"):
        domains_text = st.text_area("Approved company email domains", value="\n".join(current_domains), help="One domain per line. Do not include @.")
        actor, reason = _reason_fields("domains")
        if st.form_submit_button("Save approved domains"):
            domains = {line.strip().lower().lstrip("@") for line in domains_text.splitlines() if line.strip()}
            _safe_action(lambda: service.set_approved_domains(company_id, domains, actor=actor, reason=reason))
    recipients = service.repo.list_recipients(company_id)

    def form(editing: Recipient | None) -> None:
        mark = form_mark(editing.recipient_id if editing else None)
        with st.form(f"recipient_form_{mark}"):
            recipient_id = st.text_input(
                "Recipient ID", value=editing.recipient_id if editing else f"rec-{uuid4().hex[:8]}",
                disabled=editing is not None, key=f"recipient_id_{mark}")
            name = st.text_input("Recipient name", value=editing.name if editing else "",
                                 key=f"recipient_name_{mark}")
            email = st.text_input("Recipient email", value=editing.email if editing else "",
                                  key=f"recipient_email_{mark}")
            allow_external = st.checkbox(
                "HTC-approved external-domain exception", key=f"recipient_external_{mark}",
                value=bool(editing and editing.external_exception))
            exception_reason = st.text_input(
                "External exception reason", key=f"recipient_why_{mark}",
                value=(editing.exception_reason or "") if editing else "", disabled=not allow_external)
            actor, reason = _reason_fields(f"recipient_{mark}")
            if st.form_submit_button("Save changes" if editing else "Create recipient", type="primary"):
                _safe_action(lambda: service.add_recipient(
                    Recipient((editing.recipient_id if editing else recipient_id).strip(), company_id,
                              email.strip(), name.strip(),
                              active=editing.active if editing else True),
                    actor=actor, reason=reason, allow_external=allow_external,
                    exception_reason=exception_reason if allow_external else None,
                ))

    record_tabs(_recipient_kind(service, company_id), recipients, form, deactivate=service.deactivate,
                key=f"recipient_{company_id}", listed=lambda r: dict(r.__dict__))


def _profile_kind(service: PlatformAdminService, company_id: str) -> RecordKind:
    return RecordKind(
        noun="profile",
        id_of=lambda p: p.profile_id,
        name_of=lambda p: f"{p.name} ({p.frequency})",
        to_row=lambda p: {
            "profile_id": p.profile_id, "name": p.name, "frequency": p.frequency,
            "formats": cell_list(p.formats), "channels": cell_list(p.channels),
            "recipient_ids": cell_list(p.recipient_ids), "active": p.active,
            **scope_cells(p.scope)},
        from_row=lambda row: DeliveryProfile(
            required(row.get("profile_id"), "profile_id"), company_id,
            required(row.get("name"), "name"),
            scope_from_cells(row),
            read_text(row.get("frequency")) or FREQUENCY_OPTIONS[0],
            read_list(row.get("formats")), read_list(row.get("channels")),
            read_list(row.get("recipient_ids")), read_flag(row.get("active")),
        ),
        save=lambda record, actor, reason: service.save_delivery_profile(
            record, actor=actor, reason=reason),
    )


def _render_delivery_profiles(service: PlatformAdminService) -> None:
    st.subheader("Delivery Profiles")
    company_id = _select_company(service, "profile_company")
    if not company_id:
        return
    recipients = service.repo.list_recipients(company_id)
    profiles = service.repo.list_delivery_profiles(company_id)
    frequencies = FREQUENCY_OPTIONS[:-1]

    def form(editing: DeliveryProfile | None) -> None:
        mark = form_mark(editing.profile_id if editing else None)
        with st.form(f"delivery_form_{mark}"):
            profile_id = st.text_input(
                "Profile ID", value=editing.profile_id if editing else f"profile-{uuid4().hex[:8]}",
                disabled=editing is not None, key=f"profile_id_{mark}")
            name = st.text_input("Profile name", value=editing.name if editing else "",
                                 key=f"profile_name_{mark}")
            frequency = st.selectbox(
                "Frequency", frequencies, key=f"profile_freq_{mark}",
                index=frequencies.index(editing.frequency) if editing and editing.frequency in frequencies else 0)
            formats = st.multiselect("Formats", REPORT_FORMAT_OPTIONS[:-1], key=f"profile_formats_{mark}",
                                     default=sorted(editing.formats) if editing else [])
            channels = st.multiselect("Channels", CHANNEL_OPTIONS[:-1], key=f"profile_channels_{mark}",
                                      default=sorted(editing.channels) if editing else [])
            recipient_ids = st.multiselect(
                "Recipients", [r.recipient_id for r in recipients], key=f"profile_recipients_{mark}",
                default=[r.recipient_id for r in recipients
                         if editing and r.recipient_id in editing.recipient_ids],
                format_func=lambda rid: next(f"{r.name} <{r.email}>" for r in recipients if r.recipient_id == rid),
            )
            active = st.checkbox("Active", value=editing.active if editing else True,
                                 key=f"profile_active_{mark}")
            scope = _scope_editor(f"profile_{mark}", editing.scope if editing else None)
            actor, reason = _reason_fields(f"profile_{mark}")
            if st.form_submit_button("Save changes" if editing else "Create profile", type="primary"):
                _safe_action(lambda: service.save_delivery_profile(
                    DeliveryProfile(
                        (editing.profile_id if editing else profile_id).strip(), company_id,
                        name.strip(), scope, frequency,
                        frozenset(formats), frozenset(channels), frozenset(recipient_ids), active,
                    ), actor=actor, reason=reason,
                ))

    record_tabs(_profile_kind(service, company_id), profiles, form, deactivate=service.deactivate,
                key=f"profile_{company_id}",
                listed=lambda p: {
                    "Profile": p.name, "Frequency": p.frequency, "Formats": sorted(p.formats),
                    "Channels": sorted(p.channels), "Recipients": sorted(p.recipient_ids),
                    "Active": p.active, "Scope": scope_to_dict(p.scope)})



def _build_delivery_scheduler(service: PlatformAdminService) -> DeliverySchedulerService:
    schedule_repo = DeliveryScheduleRepository(service.repo.engine)
    generation_repo = OutputGenerationRepository(service.repo.engine)
    delivery_repo = DeliveryAttemptRepository(service.repo.engine)
    exports = DataExportService(service, generation_repo, Path("data/generated_outputs"))
    delivery = DeliveryExecutionService(
        service,
        generation_repo,
        delivery_repo,
        secure_location_adapter=LocalSecureLocationAdapter(_delivery_secure_root()),
        email_adapter=mail.delivery_adapter(service.repo, sent_by="Delivery schedule"),
    )
    return DeliverySchedulerService(
        service,
        schedule_repo,
        NoReleasedRunProvider(),
        exports,
        delivery,
    )


def _render_schedule_configuration(service: PlatformAdminService) -> None:
    st.markdown("### Schedule Configuration")
    company_id = _select_company(service, "schedule_company")
    if not company_id:
        return
    profiles = service.repo.list_delivery_profiles(company_id)
    if not profiles:
        st.info("Create a Delivery Profile before configuring a schedule.")
        return

    scheduler = _build_delivery_scheduler(service)
    held = {profile.profile_id: scheduler.schedules.get_schedule(profile.profile_id)
            for profile in profiles}

    def listed(profile: DeliveryProfile) -> dict[str, object]:
        schedule = held[profile.profile_id]
        return {
            "Delivery profile": profile.name, "Frequency": profile.frequency,
            "First delivery": schedule.first_delivery_date if schedule else "Not scheduled",
            "Time": (f"{schedule.delivery_time:%H:%M} {schedule.timezone_name}" if schedule else ""),
            "Enabled": bool(schedule and schedule.enabled),
        }

    # The standard chooser (`records.clicked_record`): the profiles in a table, and the schedule
    # of the one clicked opens. It was a dropdown above a form that was always open.
    profile_id = clicked_record([listed(profile) for profile in profiles],
                                [profile.profile_id for profile in profiles],
                                key=f"schedule_{company_id}")
    if profile_id is None:
        return
    profile = next(profile for profile in profiles if profile.profile_id == profile_id)
    existing = held[profile_id]
    # The widgets carry the profile, and the writes made. With one set of keys for every profile
    # the form went on holding the last profile's date and time when another was chosen.
    mark = form_mark(profile_id)
    st.markdown(f"#### {profile.name}")

    timezone_options = sorted(available_timezones())
    default_timezone = existing.timezone_name if existing else "Asia/Bangkok"
    if default_timezone not in timezone_options:
        timezone_options = [default_timezone] + timezone_options
    timezone_index = timezone_options.index(default_timezone)

    with st.form(f"delivery_schedule_form_{mark}"):
        st.caption(f"Frequency: {profile.frequency}")
        first_delivery_date = st.date_input(
            "First delivery date",
            value=existing.first_delivery_date if existing else date.today(),
            key=f"schedule_first_delivery_date_{mark}",
        )
        delivery_time = st.time_input(
            "Delivery time",
            value=existing.delivery_time if existing else time(8, 0),
            key=f"schedule_delivery_time_{mark}",
        )
        timezone_name = st.selectbox(
            "Timezone",
            timezone_options,
            index=timezone_index,
            key=f"schedule_timezone_{mark}",
            help="IANA timezone; delivery time is interpreted in this timezone.",
        )
        enabled = st.checkbox(
            "Schedule enabled",
            value=existing.enabled if existing else True,
            key=f"schedule_enabled_{mark}",
        )
        actor, reason = _reason_fields(f"schedule_{mark}")
        if st.form_submit_button("Save schedule", type="primary"):
            _safe_action(lambda: scheduler.save_schedule(
                profile_id,
                timezone_name=timezone_name,
                delivery_time=delivery_time,
                first_delivery_date=first_delivery_date,
                enabled=enabled,
                actor=actor,
                reason=reason,
            ))


def _render_schedule_monitor(service: PlatformAdminService) -> None:
    st.markdown("### Schedule Monitor")
    scheduler = _build_delivery_scheduler(service)
    rows = scheduler.monitor_rows()
    if not rows:
        st.info("No delivery schedules have been configured yet.")
    else:
        st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)

    st.caption("Released forecast run provider: waiting for the production forecast-release interface.")
    if not login_enabled():
        if st.button("Run due schedules now", key="delivery_schedule_run_due"):
            try:
                results = scheduler.run_due_once(
                    actor="HTC Platform Admin",
                    force_retry_waiting=True,
                )
            except PlatformAdminError as exc:
                st.error(str(exc))
                return
            if not results:
                st.info("No schedules are due.")
            for result in results:
                message = f"{result.profile_id}: {result.status}"
                if result.status == "COMPLETED":
                    st.success(message)
                elif result.status in {"WAITING_FOR_RUN", "PARTIAL"}:
                    st.warning(message)
                else:
                    st.error(message)

def _render_generation_history(service: PlatformAdminService) -> None:
    st.markdown("### Generation History")
    companies = service.repo.list_companies()
    options = ["All"] + [company.company_id for company in companies]
    selected = st.selectbox("Generation company filter", options, key="generation_history_company")
    records = OutputGenerationRepository(service.repo.engine).list_records(
        None if selected == "All" else selected
    )
    if not records:
        st.info("No report or data outputs have been generated yet.")
        return
    st.dataframe(pd.DataFrame([
        {
            "Generated at": record.generated_at,
            "Company": record.company_id,
            "Delivery profile": record.delivery_profile_id or "On demand",
            "Run ID": record.run_id,
            "Model / version": record.model_version,
            "Type": record.output_type,
            "Format": record.output_format,
            "Status": record.status,
            "Rows": record.row_count,
            "Generated by": record.generated_by,
            "File": Path(record.file_path).name if record.file_path else "-",
            "Path": record.file_path or "-",
            "Error": record.error_message or "",
        } for record in records
    ]), width="stretch", hide_index=True)


def _delivery_secure_root() -> Path:
    return Path(os.environ.get("HTC_SECURE_DELIVERY_ROOT", "data/secure_delivery"))


def _render_delivery_execution(service: PlatformAdminService) -> None:
    st.markdown("### Deliver validated output")
    secure_root = _delivery_secure_root()
    st.caption(f"Secure location root: {secure_root}")
    mailer = mail.mailer_for(service.repo)
    st.caption(f"Email: sent from {mailer.sender_address}" if mailer.configured else
               "Email: not set up, so an email delivery is recorded as not configured. "
               "See Deliveries, Email.")

    generation_repo = OutputGenerationRepository(service.repo.engine)
    eligible = [
        record for record in generation_repo.list_records()
        if record.status == "VALIDATED" and record.delivery_profile_id
    ]
    if not eligible:
        st.info("No profile-bound validated outputs are available for delivery.")
        return

    generation_ids = [record.generation_id for record in eligible]
    selected_id = st.selectbox(
        "Validated output",
        generation_ids,
        key="delivery_execution_generation",
        format_func=lambda gid: next(
            f"{r.company_id} | {r.output_format} | {r.run_id} | {r.generated_at}"
            for r in eligible if r.generation_id == gid
        ),
    )
    actor = st.text_input("Delivered by", value="HTC Platform Admin", key="delivery_execution_actor")
    if st.button("Deliver now", type="primary", key="delivery_execution_submit"):
        delivery_repo = DeliveryAttemptRepository(service.repo.engine)
        executor = DeliveryExecutionService(
            service,
            generation_repo,
            delivery_repo,
            secure_location_adapter=LocalSecureLocationAdapter(secure_root),
            email_adapter=mail.delivery_adapter(service.repo, sent_by=actor),
        )
        try:
            results = executor.deliver(selected_id, delivered_by=actor)
        except PlatformAdminError as exc:
            st.error(str(exc))
            return
        for result in results:
            message = f"{result.channel}: {result.status}"
            if result.status == "DELIVERED":
                st.success(message)
            elif result.status == "NOT_CONFIGURED":
                st.warning(message)
            else:
                st.error(message)


# -------------------------------------------------------------------------------- the Price Monitor
MONITOR_MARKETS = "Price Monitor markets"      # what `app.py` registers the Forecast page's data under


def _monitor_recipients(service: PlatformAdminService, company_id: str) -> list[str]:
    return sorted(recipient.email for recipient in service.repo.list_recipients(company_id)
                  if recipient.active)


def _make_monitor_issue(service: PlatformAdminService, subscription: Subscription,
                        company: Company, edition: str, markets_for, by: str,
                        replaces: price_monitor.MonitorIssue | None = None) -> None:
    """Build this edition from the Forecast page's own data and keep it. Raises with the reason."""
    if not by.strip():
        raise ConfigurationError("Fill in 'Made by' first. Nothing was made.")
    if not callable(markets_for):
        raise ConfigurationError("The market data is not connected here. Nothing was made.")
    # Eleven minutes for 46 markets on the first real edition: every market's forecast is asked
    # of the engine. A bar that moves and names the market it is on is the difference between
    # waiting and wondering whether to press again.
    bar = st.progress(0.0, text="Finding the markets this product covers ...")

    def tell(done: int, of: int, name: str) -> None:
        bar.progress(min(done / max(of, 1), 1.0), text=f"{done} of {of}: {name}")

    try:
        found = markets_for(service.subscription_scope(subscription), tell)
    finally:
        bar.empty()
    if found is None:
        raise ConfigurationError("The market data could not be read just now. Nothing was made; "
                                 "try again in a minute.")
    now = datetime.now(timezone.utc)
    reasons = [(one, price_monitor.why_left_out(one.get("forecast"), now.date())) for one in found]
    entries = [one for one, reason in reasons if reason is None]
    left_out = "; ".join(
        " · ".join(str(value) for value in one["market"].values()) + f" ({reason})"
        for one, reason in reasons if reason is not None)
    if not entries:
        raise ConfigurationError("No market in this product carries a forecast for the months "
                                 "ahead, so there is nothing to put in the report. Nothing was "
                                 "made." + (f" Left out: {left_out}." if left_out else ""))
    try:
        covers = price_monitor.coverage(subscription)
    except (OSError, ValueError):
        # The route graph is a file. An edition is worth sending without its closing coverage
        # page; it is not worth losing to a file that would not open.
        covers = {}
    document = page_reports.monitor_docx(
        **price_monitor.edition_parts(entries, now.date()), heading="Price Monitor",
        subtitle=price_monitor.subtitle(subscription), edition=f"{edition} edition",
        customer=company.name, today=now.date(), coverage=covers)
    if replaces is not None:
        service.repo.update_monitor_issue(replace(replaces, status=price_monitor.REPLACED))
    service.repo.add_monitor_issue(price_monitor.MonitorIssue(
        issue_id=f"mon-{uuid4().hex[:12]}", subscription_id=subscription.subscription_id,
        company_id=company.company_id, edition=edition,
        title=f"Price Monitor, {price_monitor.subtitle(subscription)}, {edition}",
        file_name=price_monitor.file_name(company.name, subscription, edition),
        markets=len(entries), size_bytes=len(document), status=price_monitor.MADE,
        made_at=now, made_by=by.strip(),
        note=f"Left out: {left_out}" if left_out else ""), document)


def _send_monitor_issue(service: PlatformAdminService, subscription: Subscription,
                        issue: price_monitor.MonitorIssue, to: list[str], by: str) -> None:
    if not by.strip():
        raise ConfigurationError("Fill in 'Sent by' first. Nothing was sent.")
    document = service.repo.monitor_issue_content(issue.issue_id)
    if not document:
        raise ConfigurationError("The document for this edition could not be read. Nothing was sent.")
    made = mail.mailer_for(service.repo).send(
        to, subject=price_monitor.email_subject(subscription, issue.edition),
        body=price_monitor.email_body(subscription, issue.edition, issue.markets),
        purpose="Price Monitor", sent_by=by, company_id=issue.company_id,
        attachments=[mail.Attachment(issue.file_name, document, price_monitor.DOCX)])
    if made.status != mail.ACCEPTED:
        raise ConfigurationError(f"{made.error} Nothing was sent.")
    service.repo.update_monitor_issue(replace(
        issue, status=price_monitor.SENT, sent_at=made.sent_at, sent_by=by.strip(),
        recipients=made.recipients, mail_id=made.mail_id))


def _monitor_panel(service: PlatformAdminService, subscription: Subscription, company: Company,
                   edition: str, issue: price_monitor.MonitorIssue | None, markets_for) -> None:
    """What can be done with one customer's edition, by the state it is in."""
    mark = form_mark(subscription.subscription_id)
    st.markdown(f"#### {company.name}: {edition} edition")
    if issue is None or issue.status == price_monitor.HELD:
        if issue is not None:
            st.info(f"Held back by {issue.sent_by or issue.made_by}. Making it again issues it "
                    f"after all.")
        st.write("Making it reads the forecast for every market this product covers. That can "
                 "take a minute or two.")
        by = st.text_input("Made by", value="HTC Platform Admin", key=f"monitor_by_{mark}")
        if st.button(f"Make the {edition} report", type="primary", key=f"monitor_make_{mark}"):
            with st.spinner("Reading the forecasts and writing the report ..."):
                _safe_action(lambda: _make_monitor_issue(
                    service, subscription, company, edition, markets_for, by, replaces=issue),
                    done=f"The {edition} report for {company.name} is made. Open it below "
                         f"before sending it.")
        return

    st.write(f"Made on {issue.made_at:%d %B %Y at %H:%M} UTC by {issue.made_by}: "
             f"{issue.markets} markets, {issue.size_bytes / 1_000_000:.1f} MB.")
    if issue.note:
        st.warning(f"{issue.note}. These markets' forecasts need looking at on the Forecast page; "
                   f"the customer is not sent them.")
    if issue.size_bytes > mail.ATTACHMENTS_LIMIT_BYTES:
        st.warning(f"This edition is larger than one email carries "
                   f"({mail.ATTACHMENTS_LIMIT_BYTES / 1_000_000:.1f} MB). It can be opened here "
                   f"and sent by hand; the Send button will be refused.")
    document = service.repo.monitor_issue_content(issue.issue_id)
    if document:
        st.download_button("Open the report (Word)", data=document, file_name=issue.file_name,
                           mime=price_monitor.DOCX, key=f"monitor_open_{issue.issue_id}")
    if issue.status == price_monitor.SENT:
        st.success(f"Sent on {issue.sent_at:%d %B %Y at %H:%M} UTC by {issue.sent_by} to "
                   + ", ".join(issue.recipients) + ".")
        return

    to = _monitor_recipients(service, company.company_id)
    mailer = mail.mailer_for(service.repo)
    st.markdown("**The email it goes in**")
    st.text(f"From: {mailer.sender_address}\nTo: {', '.join(to) or '(nobody yet)'}\n"
            f"Subject: {price_monitor.email_subject(subscription, edition)}\n"
            f"Attached: {issue.file_name}\n\n"
            + price_monitor.email_body(subscription, edition, issue.markets))
    if not to:
        st.warning("This customer has no recipient, so there is nobody to send it to. Add one "
                   "under People, Recipients & Domains.")
    if not mailer.configured:
        st.warning("The application cannot send email yet. See Deliveries, Email.")
    by = st.text_input("Sent by", value="HTC Platform Admin", key=f"monitor_sender_{mark}")
    send_col, hold_col, again_col = st.columns(3)
    with send_col:
        if st.button(f"Send to {len(to)} recipient{'' if len(to) == 1 else 's'}", type="primary",
                     key=f"monitor_send_{mark}", disabled=not to or not mailer.configured):
            _safe_action(lambda: _send_monitor_issue(service, subscription, issue, to, by),
                         done=f"The {edition} report was sent to {', '.join(to)}.")
    with hold_col:
        if st.button("Hold this edition back", key=f"monitor_hold_{mark}"):
            _safe_action(lambda: service.repo.update_monitor_issue(replace(
                issue, status=price_monitor.HELD, sent_by=by.strip() or "HTC Platform Admin")),
                done=f"The {edition} report for {company.name} is held back. Nothing was sent.")
    with again_col:
        if st.button("Make it again", key=f"monitor_again_{mark}"):
            with st.spinner("Reading the forecasts and writing the report ..."):
                _safe_action(lambda: _make_monitor_issue(
                    service, subscription, company, edition, markets_for, by, replaces=issue),
                    done=f"The {edition} report for {company.name} was made again.")


def _render_price_monitor(service: PlatformAdminService, markets_for=None) -> None:
    """The editions customers are owed: made here, looked at, then sent.

    CR-2026-11-26-01, fourth piece. Stefan, 26 November 2026, on what the Monitor's report is:
    *"you can use the forecast report as per the button on the forecast page"*. So an edition is
    that report for every market the customer's product covers, in one Word document.
    """
    st.subheader("Price Monitor")
    st.caption("An edition is the Forecast page's report for every market a customer's Price "
               "Monitor covers, in one Word document. It is made here, looked at, and then sent "
               "to the customer's recipients. Nothing is sent by itself: a person makes and sends "
               "each edition, and this page says which are owed.")
    now = datetime.now(timezone.utc)
    companies = _company_map(service)
    held = [one for one in service.repo.list_subscriptions()
            if one.product == products.PRICE_MONITOR and one.is_active(now)
            and one.company_id in companies and is_on(companies[one.company_id], at=now)]
    issues = service.repo.list_monitor_issues()
    if not held:
        st.info("No customer holds the Price Monitor today. It is given under Subscriptions, "
                "Products.")
    else:
        owed = {one.subscription_id: price_monitor.edition_of(one, now.date()) for one in held}
        current = {one.subscription_id: price_monitor.current_issue(
            issues, one.subscription_id, owed[one.subscription_id]) for one in held}
        st.markdown("**Editions owed now**")
        opened = clicked_record(
            [{"Customer": companies[one.company_id].name,
              "Edition": owed[one.subscription_id],
              "Every": "Quarter" if one.edition == products.QUARTERLY else "Month",
              "Material group": products.group(one.material_group).name,
              "Regions": _region_names(one.regions),
              "Owed since": price_monitor.due_since(one, now.date()),
              "State": price_monitor.STATE_WORDS[
                  current[one.subscription_id].status if current[one.subscription_id] else None],
              "Recipients": len(_monitor_recipients(service, one.company_id))}
             for one in held],
            [one.subscription_id for one in held], key="monitor")
        chosen = next((one for one in held if one.subscription_id == opened), None)
        if chosen is not None:
            _monitor_panel(service, chosen, companies[chosen.company_id],
                           owed[chosen.subscription_id], current[chosen.subscription_id],
                           markets_for)

    st.markdown("**Every edition made**")
    if not issues:
        st.info("No edition has been made yet.")
        return
    _monitor_history(issues, companies)


def _monitor_history(issues, companies) -> None:
    st.dataframe(pd.DataFrame([{
        "Made": one.made_at, "Customer": getattr(companies.get(one.company_id), "name", one.company_id),
        "Edition": one.edition, "Markets": one.markets,
        "State": price_monitor.STATE_WORDS.get(one.status, one.status),
        "Sent to": ", ".join(one.recipients), "Sent": one.sent_at, "Made by": one.made_by,
        "Sent or held by": one.sent_by, "File": one.file_name, "Note": one.note}
        for one in issues]),
        width="stretch", hide_index=True)


MAIL_STATUS_WORDS = {
    mail.ACCEPTED: "Accepted by Microsoft",
    mail.REFUSED: "Refused",
    mail.NOT_CONFIGURED: "Not sent: email is not set up",
}


def _render_email(service: PlatformAdminService) -> None:
    """Whether the application can send an email, a test of it, and every email it tried to send.

    CR-2026-11-26-01, second piece. The acceptance is one sentence - press "Send a test" and
    receive it - and the rest of the page is what makes a failure of that readable: which
    setting is missing, by name, or what Microsoft said, in words.
    """
    st.subheader("Email")
    mailer = mail.mailer_for(service.repo)
    mailbox, sender = mail.addresses()
    if mailer.configured:
        st.success(f"The application can send email. Customers see **{sender}**; the mail goes "
                   f"through the mailbox {mailbox}, whose Sent Items keeps a copy.")
    else:
        st.warning("The application cannot send email yet. Not set: "
                   + ", ".join(mailer.missing) + ".")
        with st.expander("What has to be set, and where", expanded=True):
            st.markdown(
                "Three values from a Microsoft Entra **app registration** that has the Microsoft "
                "Graph *application* permission **Mail.Send**, with admin consent:\n\n"
                f"- `{mail.TENANT}` - the Directory (tenant) ID\n"
                f"- `{mail.CLIENT}` - the Application (client) ID\n"
                f"- `{mail.SECRET}` - the client secret's **value**, not its ID\n\n"
                "On this computer they go in `secrets.env`, beside the store. On the live site "
                "they go in the app's Secrets box, each on a line of its own like "
                "`DATABASE_URL`.\n\n"
                f"Two more may be set and need not be: `{mail.MAILBOX}` (now {mailbox}) and "
                f"`{mail.SENDER}` (now {sender}).")

    st.markdown("**Send a test**")
    with st.form("mail_test"):
        to = st.text_input("To", value=PLATFORM_ADMIN_EMAIL, key="mail_test_to")
        by = st.text_input("Sent by", value="HTC Platform Admin", key="mail_test_by")
        pressed = st.form_submit_button("Send a test", type="primary",
                                        disabled=not mailer.configured)
    if pressed:
        if not by.strip():
            st.error("Fill in 'Sent by' before sending. Nothing was sent.")
        else:
            made = mailer.send(
                [address for address in to.replace(";", ",").split(",")],
                subject=f"Test from PU Raw Material Forecasting v{running_version()}",
                body=("This is a test from PU Raw Material Forecasting.\n\n"
                      "If you are reading it, the application can send email.\n\n"
                      f"It was asked to come from: {sender}\n"
                      "Please look at the sender shown above this message. If it shows another "
                      "address, sending from an alias is not switched on for the organisation.\n\n"
                      f"Sent from Platform Admin by {by.strip()}."),
                purpose="Test", sent_by=by)
            if made.status == mail.ACCEPTED:
                st.success(f"Microsoft accepted it for {', '.join(made.recipients)}. Check that "
                           f"it arrives, and that it shows {sender} as the sender.")
            else:
                st.error(made.error)

    st.markdown("**Every email the application tried to send**")
    sent = service.repo.list_mail()
    if not sent:
        st.info("No email has been sent or tried yet.")
        return
    st.dataframe(pd.DataFrame([{
        "When": one.sent_at, "To": ", ".join(one.recipients), "Subject": one.subject,
        "What for": one.purpose, "Result": MAIL_STATUS_WORDS.get(one.status, one.status),
        "Why not": one.error, "Attached": ", ".join(one.attachments), "From": one.sender,
        "Sent by": one.sent_by, "Customer": one.company_id} for one in sent]),
        width="stretch", hide_index=True)
    st.caption("Accepted means Microsoft took the message for sending. A wrong address bounces "
               "later, into the mailbox, and is not shown here.")


def _render_delivery_history(service: PlatformAdminService) -> None:
    st.markdown("### Delivery History")
    companies = service.repo.list_companies()
    options = ["All"] + [company.company_id for company in companies]
    selected = st.selectbox("Delivery company filter", options, key="delivery_history_company")
    records = DeliveryAttemptRepository(service.repo.engine).list_records(
        None if selected == "All" else selected
    )
    if not records:
        st.info("No delivery attempts have been recorded yet.")
        return
    st.dataframe(pd.DataFrame([
        {
            "Attempted at": record.attempted_at,
            "Company": record.company_id,
            "Delivery profile": record.delivery_profile_id,
            "Generation": record.generation_id,
            "Channel": record.channel,
            "Destinations": ", ".join(record.destinations) if record.destinations else "-",
            "Status": record.status,
            "Delivered by": record.delivered_by,
            "Artifact": Path(record.artifact_path).name,
            "Delivered location": record.delivered_location or "-",
            "Completed at": record.completed_at,
            "Error": record.error_message or "",
        } for record in records
    ]), width="stretch", hide_index=True)


def _render_audit(service: PlatformAdminService) -> None:
    st.subheader("Change history")
    companies = service.repo.list_companies()
    options = ["All"] + [c.company_id for c in companies]
    selected = st.selectbox("Company filter", options, key="audit_company")
    records = service.list_audit(None if selected == "All" else selected)
    if not records:
        st.info("No audit records yet.")
        return
    st.dataframe(pd.DataFrame([
        {
            "Changed at": r.changed_at,
            "Company": r.company_id,
            "Entity": r.entity_type,
            "Entity ID": r.entity_id,
            "Action": r.action,
            "Changed by": r.actor,
            "Reason": r.reason,
            "Effective date": r.effective_date,
            "Old value": r.old_value_json,
            "New value": r.new_value_json,
        } for r in records
    ]), width="stretch", hide_index=True)


def _ago(when: datetime | None, now: datetime) -> str:
    """How long ago, in words. A timestamp answers "when"; this answers "is that recent"."""
    if when is None:
        return "-"
    seconds = max(0, int((now - when).total_seconds()))
    if seconds < 90:
        return "just now"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} minutes ago"
    hours = minutes // 60
    if hours < 24:
        return f"{hours} hours ago" if hours > 1 else "an hour ago"
    days = hours // 24
    if days < 14:
        return f"{days} days ago" if days > 1 else "yesterday"
    return f"{days // 7} weeks ago"


def _company_names(service: PlatformAdminService) -> dict[str, str]:
    return {company.company_id: company.name for company in service.repo.list_companies()}


# Whose day a day is: the service's answer, not a second one. The sign-in alerts count "today"
# too, and a day boundary defined in two places is two days.
_working_day_began = working_day_began


def _render_who_is_here(service: PlatformAdminService) -> None:
    """The nearest thing to "who is logged in", and honest about why it is not exact.

    Streamlit never tells the server that somebody left: a customer closes the tab and nothing is
    sent. And the signed-in address lives in one session's memory, which no other process can
    read. So presence cannot be looked up - it can only be inferred from the last page somebody
    opened, and this page says so in as many words rather than claiming a live count.
    """
    st.subheader("Who is here")
    now = datetime.now(timezone.utc)
    here = service.readers_here_now(at=now)
    names = _company_names(service)
    st.caption("Nobody tells the application when a reader leaves, so this is the last page each "
               "person opened within the last fifteen minutes. Somebody who signed in and walked "
               "away is still listed until that passes.")
    if not here:
        st.info("Nobody has opened a page in the last fifteen minutes.")
    else:
        st.dataframe(pd.DataFrame([
            {
                "Company": names.get(view.company_id, view.company_id or "-"),
                "Email": view.email,
                "On page": view.page,
                "Last seen": _ago(view.opened_at, now),
                "At": view.opened_at,
            } for view in here
        ]), width="stretch", hide_index=True)

    # Today's attempts at both doors, under it: "is anybody here" and "did anybody try" are the
    # same question when the answer to the first is no. Counted in the store, and counted over
    # this reader's day rather than UTC's - see `_working_day_began`.
    st.markdown("##### Sign-ins today")
    counts = service.sign_in_counts_since(_working_day_began(now))
    if not counts:
        st.caption("No sign-in has been attempted today.")
        return
    opened = counts.get(SIGN_IN_OK, 0)
    refused = sum(count for outcome, count in counts.items() if outcome != SIGN_IN_OK)
    left, right = st.columns(2)
    left.metric("Opened", opened)
    right.metric("Refused or blocked", refused)


def _render_sign_ins(service: PlatformAdminService) -> None:
    """Every attempt at the front door and the admin door, newest first."""
    st.subheader("Sign-ins")
    names = _company_names(service)
    options = ["All"] + list(names)
    selected = st.selectbox("Company filter", options, key="sign_in_company",
                            format_func=lambda cid: names.get(cid, cid))
    records = service.list_sign_ins(company_id=None if selected == "All" else selected)
    if not records:
        st.info("No sign-in has been attempted yet. Nothing is recorded from before v2.1, and "
                "nothing is recorded on a machine where login is switched off.")
        return
    now = datetime.now(timezone.utc)
    st.caption("REFUSED is a pair that opened no account. BLOCKED is the one to act on: the "
               "password was right and the entitlement still would not let them in.")
    st.dataframe(pd.DataFrame([
        {
            "At": one.happened_at,
            "When": _ago(one.happened_at, now),
            "Email": one.email,
            "Company": names.get(one.company_id, one.company_id or "-"),
            "Outcome": one.outcome,
            "Why": one.detail or "",
        } for one in records
    ]), width="stretch", hide_index=True)
    blocked = [one for one in records if one.outcome == SIGN_IN_BLOCKED]
    if blocked:
        st.warning(f"{len(blocked)} attempt(s) were blocked with the right password. These are "
                   "customers who tried to get in and could not.")


def _render_password_requests(service: PlatformAdminService) -> None:
    """Every press of "Forgot your password?", newest first, and what the application did.

    There is nothing to press here on purpose (Stefan, 7 December 2026: "I dont want manual
    handling"). The application has already made the one-time password and sent it. What this
    page is for is the request it could NOT handle, which is said first and in a warning.
    """
    from raw_material_forecasting.platform_admin import password_reset

    st.subheader("Password requests")
    st.caption("A user who presses \"Forgot your password?\" on the sign-in page is emailed a "
               f"one-time password by the application itself. It works once, within "
               f"{int(password_reset.VALID_FOR.total_seconds() // 3600)} hours, and they choose "
               "their own when they use it. Their old password keeps working until then. You get "
               "an email each time.")
    requests = service.list_password_resets()
    if not requests:
        st.info("Nobody has asked for a new password yet.")
        return
    names = _company_names(service)
    now = datetime.now(timezone.utc)

    def what_happened(one) -> str:
        if one.outcome == RESET_SENT and not one.opens_at(now):
            return "One-time password emailed, never used"
        return password_reset.WHAT_HAPPENED.get(one.outcome, one.outcome)

    waiting = [one for one in requests if one.outcome in password_reset.NEEDS_A_PERSON
               and now - one.requested_at < timedelta(days=7)]
    if waiting:
        st.warning(f"{len(waiting)} request(s) in the last 7 days could not be handled "
                   "automatically. These users are still waiting: "
                   + ", ".join(sorted({one.email for one in waiting})) + ".")
    st.dataframe(pd.DataFrame([
        {
            "At": one.requested_at,
            "When": _ago(one.requested_at, now),
            "Email": one.email,
            "Company": names.get(one.company_id, one.company_id or "-"),
            "What happened": what_happened(one),
            "Used": _ago(one.used_at, now) if one.used_at else "",
            "Why": one.detail or "",
        } for one in requests
    ]), width="stretch", hide_index=True)


def _render_pages_opened(service: PlatformAdminService) -> None:
    """What each customer actually looks at, counted in the store rather than listed row by row."""
    st.subheader("Pages opened")
    names = _company_names(service)
    options = ["All"] + list(names)
    selected = st.selectbox("Company filter", options, key="page_view_company",
                            format_func=lambda cid: names.get(cid, cid))
    windows = {"Last 7 days": 7, "Last 30 days": 30, "Last 90 days": 90, "Everything": None}
    chosen = st.radio("Period", list(windows), horizontal=True, key="page_view_period")
    days = windows[chosen]
    now = datetime.now(timezone.utc)
    since = None if days is None else now - timedelta(days=days)
    counts = service.page_view_counts(
        since=since, company_id=None if selected == "All" else selected)
    if not counts:
        st.info("No page has been opened by a signed-in reader in this period.")
        return
    st.caption("A page counts once when it is opened, and again if it is held for more than five "
               "minutes. It is a measure of visits, not of clicks.")
    st.dataframe(pd.DataFrame([
        {
            "Company": names.get(company_id, company_id or "-"),
            "Email": email,
            "Page": page,
            "Times opened": opened,
            "Last opened": last,
            "When": _ago(last, now),
        } for company_id, email, page, opened, last in counts
    ]), width="stretch", hide_index=True)


def _authenticate(service: PlatformAdminService, internal_renderers=None) -> None:
    """The admin door, drawn like the rest of the application instead of like a bare form.

    Stefan, 3 December 2026: *"Why do I get this crappy login when I use the Admin app login?"*

    Because this is the one screen in the product that never got the banner. The customer's door
    has carried it since `resolve_runtime_access` was written; this one stops the script before
    `render_platform_admin` reaches the line that asks for it, so everything below - banner,
    gauge, caption, version - was dead code at sign-in time. It asks for the banner itself now,
    and stands the form in the same narrow column the customer sign-in uses. A password box the
    full width of a wide-layout page was most of what made it look unfinished.
    """
    if not login_enabled():
        return

    if st.session_state.get("platform_admin_auth_email") == PLATFORM_ADMIN_EMAIL:
        return

    banner = (internal_renderers or {}).get("Brand header")
    if callable(banner):
        banner()
    else:
        st.title("HTC Platform Admin")

    left, _right = st.columns([1.1, 1.9])
    with left:
        st.markdown("### Platform Admin")
        if not service.platform_admin_password_is_set():
            st.caption("First login: set the Platform Admin password")
            with st.form("admin_first_login"):
                email = st.text_input("Admin email")
                password = st.text_input("Set Platform Admin password", type="password")
                confirm = st.text_input("Confirm password", type="password")
                submitted = st.form_submit_button("Set password and sign in", type="primary",
                                                  width="stretch")
            if submitted:
                if password != confirm:
                    st.error("Passwords do not match")
                else:
                    try:
                        service.set_initial_platform_admin_password(email, password)
                    except PlatformAdminError as exc:
                        st.error(str(exc))
                    else:
                        st.session_state["platform_admin_auth_email"] = PLATFORM_ADMIN_EMAIL
                        st.rerun()
            st.stop()

        with st.form("admin_login"):
            email = st.text_input("Admin email")
            password = st.text_input("Password", type="password")
            submitted = st.form_submit_button("Sign in", type="primary", width="stretch")
        if submitted:
            if service.verify_platform_admin_password(email, password):
                st.session_state["platform_admin_auth_email"] = PLATFORM_ADMIN_EMAIL
                st.rerun()
            st.error("Invalid Platform Admin credentials")
        st.caption("HTC's own door. Customers sign in on the application itself.")
    st.stop()


def _render_admin_password(service: PlatformAdminService) -> None:
    """The Platform Admin replacing their own password, at the foot of the Dashboard.

    Only where there is a sign-in to change the password of: with login off, nobody has proved
    who they are and the page would be asking a stranger for the old one.
    """
    if not login_enabled():
        return
    mark = form_mark("admin_password")
    with st.expander("Change the Platform Admin password"):
        from raw_material_forecasting.platform_admin.auth import password_rules

        length, kinds, _unlike_the_start = password_rules()
        st.caption(f"The new password has to be {length}; {kinds}; different from the "
                   "current one.")
        with st.form(f"admin_password_form_{mark}"):
            current = st.text_input("Current password", type="password",
                                    key=f"admin_password_current_{mark}")
            chosen = st.text_input("New password", type="password",
                                   key=f"admin_password_new_{mark}")
            confirm = st.text_input("New password again", type="password",
                                    key=f"admin_password_confirm_{mark}")
            if st.form_submit_button("Change the password", type="primary"):
                if chosen != confirm:
                    st.error("The two new passwords are not the same.")
                else:
                    _safe_action(
                        lambda: service.change_platform_admin_password(
                            PLATFORM_ADMIN_EMAIL, current, chosen),
                        done="The Platform Admin password was changed. Sign in with the new "
                             "one from now on.")


def _sign_out_of_platform_admin() -> None:
    """Leave the admin door. One of these, however many buttons ask for it."""
    st.session_state.pop("platform_admin_auth_email", None)
    st.rerun()


def render_platform_admin(internal_renderers: dict[str, object] | None = None) -> None:
    service = build_service()
    internal_renderers = internal_renderers or {}
    _authenticate(service, internal_renderers)

    # Closing is a thing you do to an application running on your own machine. On a published
    # deployment the same button sends SIGTERM to the one process serving everybody, so `app.py`
    # registers the renderer only where there is something to close (v1.2.104).
    closing_is_possible = callable(internal_renderers.get("Close the application"))
    # Stefan, 23 November 2026: *"instead of Close maybe you could have suggest to make this into a
    # Log Out button"*. Right - the slot at the end of the bar is where the hand already goes, and
    # on a deployment leaving is what you actually want to do there. So where there is nothing to
    # close, that slot signs you out instead of standing empty.
    signing_out_is_on_the_bar = login_enabled() and not closing_is_possible

    # Signing out stays above the title. Returning to the application does not: it sits beside the
    # section bar, further down this function. Stefan, 4 October 2026. Unless the bar is carrying
    # it, in which case one screen would be offering the same thing twice.
    if login_enabled() and not signing_out_is_on_the_bar:
        signout_col, _spacer = st.columns([1.6, 6])
        with signout_col:
            if st.button("Sign out", width="stretch", key="platform_admin_signout"):
                _sign_out_of_platform_admin()

    # The same banner and the same gauge as every other page. Both belong to `app.py`; this module
    # asks for them by name, as it does for the pages themselves.
    banner = internal_renderers.get("Brand header")
    if callable(banner):
        banner()
    else:
        st.title("Platform Admin")
    gauge = internal_renderers.get("Collection gauge")
    if callable(gauge):
        gauge()

    # "Platform Admin" leads the line now that the banner carries the product name, so the reader
    # can still see at a glance which part of the application they are in.
    running = running_version()
    if login_enabled():
        st.caption(f"Platform Admin · HTC-controlled workspace · Admin {PLATFORM_ADMIN_EMAIL} · v{running}")
    else:
        st.caption(f"Platform Admin · Development mode · Login disabled · "
                   f"Admin {PLATFORM_ADMIN_EMAIL} · v{running}")
    if restart_required():
        st.warning(restart_message())

    # The way out sits on the section bar, beside Dashboard through Close, as its own button.
    # Stefan, 4 October 2026. It was above the title before, where the first control on a page lies
    # under Streamlit's header band; here it is clear of it and it reads as what it is - one more
    # place to go, on the row that holds the places to go.
    # Where the page is, in one place. The two group controls each hold their own value and clear
    # the other's, so the bar can never show two open pages.
    if "platform_admin_page" not in st.session_state:
        st.session_state["platform_admin_page"] = OVERVIEW
        st.session_state["platform_admin_overview"] = OVERVIEW
        st.session_state["platform_admin_customers"] = None
        st.session_state["platform_admin_market"] = None

    # Three columns whenever the end of the bar has something to offer: the sections, the way out,
    # and either closing the application or signing out. Two only in development mode, where
    # login is off and there is nothing to sign out of.
    last_slot_is_used = closing_is_possible or signing_out_is_on_the_bar
    columns = [5, 2.2, 2.2] if last_slot_is_used else [5, 2.2]
    nav_col, exit_col, *rest = st.columns(columns, vertical_alignment="center")
    close_col = rest[0] if rest else None
    with nav_col:
        st.radio(
            "Overview", [OVERVIEW], horizontal=True, label_visibility="collapsed",
            key="platform_admin_overview", on_change=_chose,
            args=("platform_admin_overview", ("platform_admin_customers", "platform_admin_market")),
        )
    with exit_col:
        if st.button("← Return to previous page", width="stretch", key="platform_admin_exit"):
            st.session_state["application_navigation"] = "Current Market"
            # Remove only the admin route, so any other query parameter survives the trip back.
            try:
                del st.query_params["admin"]
            except (KeyError, AttributeError):
                st.query_params.clear()
            st.rerun()
    if close_col is not None:
        with close_col:
            if closing_is_possible:
                # The same two flags `main()` sets from the top-row Close, so there is one close
                # page, one question and one yes however you arrive. Straight to the question: a
                # button that exists to reveal the real button is a third click on a two-click
                # decision (Stefan, 16 October 2026: "I now need to push 3 times").
                if st.button("Close the application", width="stretch",
                             key="platform_admin_close"):
                    st.session_state["closing_the_application"] = True
                    st.session_state["shutdown_asked"] = True
                    st.rerun()
            elif st.button("Sign out", width="stretch", key="platform_admin_signout_bar"):
                _sign_out_of_platform_admin()

    # The two groups, each named. The name is the whole point: before this the bar was seven peers
    # in a wrapping row and nothing on it said which half of the work a page belonged to.
    st.radio(
        "Customers", CUSTOMER_PAGES, horizontal=True, key="platform_admin_customers",
        on_change=_chose,
        args=("platform_admin_customers", ("platform_admin_overview", "platform_admin_market")),
    )
    st.radio(
        "Market data and forecasts", MARKET_PAGES, horizontal=True, key="platform_admin_market",
        on_change=_chose,
        args=("platform_admin_market", ("platform_admin_overview", "platform_admin_customers")),
    )
    section = st.session_state["platform_admin_page"]
    st.divider()
    # What the last save or delete did, said once, above the page it changed.
    show_flash()

    # Closing takes over the page, as it does in the application. "Keep it running" clears
    # `shutdown_asked`, and this puts the reader back on the section they were looking at.
    if st.session_state.get("closing_the_application"):
        if not st.session_state.get("shutdown_asked") and not st.session_state.get("shutdown_done"):
            st.session_state["closing_the_application"] = False
            st.rerun()
        renderer = internal_renderers.get("Close the application")
        if renderer is None:
            st.info("Closing from the browser is not connected in this runtime.")
            return
        renderer()
        return

    def _internal(pages: list[str], key: str) -> None:
        """One of the application's own pages, chosen by its name on the bar rather than its key."""
        chosen = _within("area", pages, key) if len(pages) > 1 else pages[0]
        renderer = internal_renderers.get(INTERNAL_PAGES[chosen])
        if renderer is None:
            st.info(f"{chosen} is not connected in this runtime.")
            return
        renderer()

    if section == OVERVIEW:
        _render_dashboard(service, internal_renderers)
        _render_admin_password(service)
        return

    # ---- Customers ------------------------------------------------------------------------------
    if section == "Customers":
        _render_companies(service)
        return
    if section == "Subscriptions":
        area = _within("Subscriptions area", ACCESS_NAVIGATION, "platform_admin_access_area")
        if area == "Products":
            _render_products(service, internal_renderers.get(MARKETS_HELD))
            return
        {
            "Package Templates": _render_packages,
            "Permanent Entitlements": _render_permanent,
            "Temporary Entitlements": _render_temporary,
        }[area](service)
        return
    if section == "People":
        {
            "Users": _render_users,
            "Recipients & Domains": _render_recipients,
        }[_within("People area", PEOPLE_NAVIGATION, "platform_admin_people_area")](service)
        return
    if section == "Deliveries":
        # Six blocks on one page until 30 October 2026, with no way to get past the first without
        # scrolling through all of them: set it up, say when, send it, see what happened.
        chosen = _within("Deliveries area", DELIVERY_NAVIGATION, "platform_admin_delivery_area")
        if chosen == "Price Monitor":
            _render_price_monitor(service, internal_renderers.get(MONITOR_MARKETS))
        elif chosen == "Profiles":
            _render_delivery_profiles(service)
        elif chosen == "Schedule":
            _render_schedule_configuration(service)
            _render_schedule_monitor(service)
        elif chosen == "Send":
            _render_delivery_execution(service)
        elif chosen == "Email":
            _render_email(service)
        else:
            _render_generation_history(service)
            _render_delivery_history(service)
        return
    if section == "Customer Reports":
        _internal(CUSTOMER_REPORT_NAVIGATION, "platform_admin_report_area")
        return
    if section == "Usage":
        {
            "Who is here": _render_who_is_here,
            "Sign-ins": _render_sign_ins,
            "Password requests": _render_password_requests,
            "Pages opened": _render_pages_opened,
        }[_within("Usage area", USAGE_NAVIGATION, "platform_admin_usage_area")](service)
        return
    if section == "Change history":
        _render_audit(service)
        return

    # ---- Market data and forecasts ----------------------------------------------------------------
    if section == "Prices":
        _internal(PRICE_NAVIGATION, "platform_admin_price_area")
        return
    if section == "Open questions":
        _internal(["Open questions"], "platform_admin_question_area")
        return
    if section == "Relationships":
        _internal(RELATIONSHIP_NAVIGATION, "platform_admin_relationship_area")
        return
    if section == "Forecasts":
        _internal(FORECAST_NAVIGATION, "platform_admin_forecast_area")
        return
    # A page on the bar with nothing behind it is a dead end, and saying so beats a blank screen.
    st.info(f"{section} is not connected in this runtime.")
