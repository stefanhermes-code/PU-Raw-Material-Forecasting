from __future__ import annotations

import html as html_lib
import re
from datetime import datetime, timezone

import httpx

from app.domain.schemas import ExtractedRecord, SourceItem
from raw_material_forecasting import price_kinds

_MONTHS = {name: i for i, name in enumerate(
    "January February March April May June July August September October November December".split(), 1)}
_MONTH_NAMES = "|".join(_MONTHS)


class ProcurementResourcePriceConnector:
    """Procurement Resource's free price-trend page: one table of country, Incoterm and price.

    The page has printed two shapes. Until some time after 1 November 2026 the month sat in the
    row, one price per row:

        Product | Region | Incoterm Basis | Price | Last Updated Month
        Polyether Polyol | Germany | CIF | USD 3,057.56/MT | July 2026

    It now prints two months side by side and names them in the COLUMN HEADER, with no month in
    the row at all:

        Product | Region | Incoterm Basis | Price (November 2026) | Price (October 2026) | MoM
        Toluene Diisocyanate | Germany | CIF | USD 1,945.23/MT | USD 2,449.22/MT | -20.58%

    The old rule required a month name straight after the price, so from the day the page changed
    it matched nothing. It was read every night and stored nothing, and the last German TDI price
    in the store stayed 1 October while the page itself had moved on to November. A collector that
    quietly stops looks exactly like a market with no news.

    Both shapes are read. The header is asked for its months first; where it names them, every
    price in a row is dated by the column it sits under. Only the countries in ``countries`` are
    kept, mapped to their configured market (Germany stays Germany, with Germany kept as the
    destination). Verified against both live pages on 9 December 2026: Germany CIF TDI at
    USD 1,945.23/MT for November and 2,449.22 for October, Germany CIF polyether polyol at
    3,294.67 and 3,289.74.
    """

    allow_empty_parse = False
    _MARKERS = ("/MT",)

    def __init__(self, source_id: str, source_url: str, product: str, countries: dict[str, str]):
        self.source_id = source_id
        self.source_url = source_url
        self.product = product
        self.countries = countries

    def discover(self) -> list[SourceItem]:
        return [SourceItem(source_url=self.source_url)]

    @staticmethod
    def _headers() -> dict[str, str]:
        return {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/152.0.0.0 Safari/537.36 Edg/152.0.0.0",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }

    def _fetch_http(self, item: SourceItem) -> bytes:
        response = httpx.get(item.source_url, follow_redirects=True, timeout=30.0, headers=self._headers())
        response.raise_for_status()
        return response.content

    def fetch_item(self, item: SourceItem) -> bytes:
        try:
            payload = self._fetch_http(item)
        except Exception:
            payload = b""
        if payload and self.extract_html(payload.decode("utf-8", "replace"), item.source_url):
            return payload
        from app.sources.edge_cdp import EdgeUnavailable, fetch_rendered_text

        try:
            text = fetch_rendered_text(item.source_url, any_markers=self._MARKERS)
        except EdgeUnavailable:
            if payload:
                return payload
            raise
        return (
            '<html><body data-acquisition="edge-cdp"><pre>' + html_lib.escape(text) + "</pre></body></html>"
        ).encode("utf-8")

    @staticmethod
    def _visible_text(html: str) -> str:
        html = re.sub(r"<(script|style)\b.*?</\1>", " ", html, flags=re.S | re.I)
        text = html_lib.unescape(re.sub(r"<[^>]+>", " ", html))
        return re.sub(r"[\s\xa0]+", " ", text)

    _BASIS = "EXW|FCA|FOB|CFR|CIF|CPT|CIP|DAP|DPU|DDP"

    @classmethod
    def _header_months(cls, text: str) -> list[datetime]:
        """The months the price columns are headed with, in the order they are printed."""
        header = re.compile(rf"Price\s*\(\s*({_MONTH_NAMES})\s+(20\d{{2}})\s*\)", re.I)
        out: list[datetime] = []
        for month, year in header.findall(text):
            when = datetime(int(year), _MONTHS[month.capitalize()], 1, tzinfo=timezone.utc)
            if when not in out:
                out.append(when)
        return out

    def _record(self, country: str, market: str, basis: str, price: str,
                observed: datetime, source_url: str | None) -> ExtractedRecord:
        return ExtractedRecord(
            kind="price",
            source_url=source_url or self.source_url,
            publication_date=observed,
            data={
                "type": "price",
                "product": self.product,
                "market_geography": market,
                "destination": country,
                "commercial_basis": basis.upper(),
                "price": round(float(price.replace(",", "")), 2),
                "currency": "USD",
                "unit": "t",
                "observation_type": price_kinds.ASSESSED,
                "observation_date": observed,
                "source_label": f"Procurement Resource {country} {basis.upper()} {self.product}, "
                                f"{observed:%B %Y}",
            },
        )

    def extract_html(self, html: str, source_url: str | None = None) -> list[ExtractedRecord]:
        text = self._visible_text(html)
        out: dict[tuple[str, datetime], ExtractedRecord] = {}

        # The shape the page prints now: the months are in the header and a row carries one price
        # per month, in that order.
        months = self._header_months(text)
        if months:
            prices = r"\s+".join([rf"USD\s+(?P<p{n}>[\d,]+(?:\.\d+)?)\s*/\s*MT"
                                  for n in range(len(months))])
            wide = re.compile(
                rf"{re.escape(self.product)}\s+(?P<country>[A-Z][A-Za-z .]+?)\s+"
                rf"(?P<basis>{self._BASIS})\s+{prices}", re.I)
            for m in wide.finditer(text):
                country = m.group("country").strip()
                market = self.countries.get(country)
                if market is None:
                    continue
                for n, observed in enumerate(months):
                    key = (country, observed)
                    if key not in out:
                        out[key] = self._record(country, market, m.group("basis"),
                                                m.group(f"p{n}"), observed, source_url)
        if out:
            return list(out.values())

        # The shape it printed before: the month sits in the row, after the price.
        narrow = re.compile(
            rf"{re.escape(self.product)}\s+(?P<country>[A-Z][A-Za-z .]+?)\s+"
            rf"(?P<basis>{self._BASIS})\s+USD\s+(?P<price>[\d,]+(?:\.\d+)?)\s*/\s*MT"
            rf"\s+(?P<month>{_MONTH_NAMES})\s+(?P<year>20\d{{2}})", re.I)
        for m in narrow.finditer(text):
            country = m.group("country").strip()
            market = self.countries.get(country)
            if market is None:
                continue
            observed = datetime(int(m.group("year")), _MONTHS[m.group("month").capitalize()], 1,
                                tzinfo=timezone.utc)
            key = (country, observed)
            if key not in out:
                out[key] = self._record(country, market, m.group("basis"), m.group("price"),
                                        observed, source_url)
        return list(out.values())
