"""Which feedstock stands beside which raw material in an edition of the Price Monitor.

Stefan, 5 December 2026, on the reshaped report: the edition is to be read one chain at a time -
the raw material and the feedstock that sets its cost, together, because the feedstock turns first.
Toluene moves before TDI does; propylene oxide moves before polyether polyol does. A buyer reading
the isocyanate alone sees the move when it arrives; a buyer reading both sees it coming.

So each raw material in an edition needs ONE feedstock named beside it, and the rule for choosing
it has to be a rule rather than a list somebody maintains. The route graph alone will not do it:
TDI reaches five priced chemicals in one step - carbon monoxide, chlorine, hydrogen, nitric acid
and toluene - and only one of those is a thing a buyer of TDI watches or is quoted.

The rule, in order:

  1. **Upstream, within two priced steps.** Further than that and the chemical is not a feedstock,
     it is the oil price.
  2. **Not a chain root.** `is_root` in the graph marks exactly the entry points of the chains -
     crude oil, brine (chlorine, caustic soda, hydrogen), air (oxygen), natural gas (CO, methanol,
     nitric acid), biomass (glycerol, sucrose, sorbitol). Those are utilities and commodities, not
     a named feedstock line in a polyurethane buyer's cost sheet. This is the test that removes
     four of TDI's five candidates without anybody writing their names down.
  3. **Not a starter.** A `STARTER_FOR` edge is the molecule a polyol is built out from, not the
     input whose price carries. It is why glycerol and TMP do not stand beside polyether polyol.
  4. **A market this edition actually carries.** The report has to SHOW the feedstock's price and
     its forecast, so a feedstock we hold no forecast market for is no use, however right it is in
     the chemistry. This also keeps the pairing honest as coverage grows: add a market and the
     pairing improves by itself.
  5. **Then the one we know best**, by how many prices we hold for it. EO and PO are both one
     priced step from polyether polyol and neither is a root or a starter; PO is quoted daily in
     China and EO is not, so PO wins on evidence. Breaking that tie on the alphabet would have put
     EO under every polyol in every edition.

Nothing here claims the chosen feedstock predicts the material's price. That is measured on the
Chemical Relationships page and is a different question: `correlation_view.best_per_chemical`
deliberately picks the pair with the most overlapping months rather than the strongest finding,
which is right for a study and wrong for a report, where the reader wants the feedstock they buy.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from . import market_intelligence as mi
from .chemicals import display_chemical, family_of

# Two priced steps. One reaches toluene from TDI and aniline from pMDI; two reaches naphtha, which
# is a feedstock of the feedstock and belongs in a chain diagram, not beside a price.
WITHIN_PRICED_STEPS = 2
# The edge that says "this is what the polyol is built out from", which is not what carries a price.
STARTER = "STARTER_FOR"


def _immediate_relations(graph, target: str, upstream: str) -> set[str]:
    """How `upstream` enters `target`, where it enters it directly. Empty when it does not."""
    return {edge.relation for edge in graph.inputs_to(target)
            if edge.from_chemical == upstream and edge.active}


def candidates(target: str, graph, *, within: int = WITHIN_PRICED_STEPS
               ) -> list[tuple[str, int]]:
    """Every chemical that could stand beside `target`, nearest first, with its distance.

    Rules 1 to 3: upstream within `within` priced steps, not a chain root, not a starter. Returns
    (store code, priced steps). The order is the graph's own - priced steps, then reactions - with
    the alphabet last, so the answer never depends on dictionary order.
    """
    if graph is None or not str(target or "").strip():
        return []
    try:
        found = graph.upstream_candidates(target, max_priced_steps=within)
    except Exception:  # noqa: BLE001 - a graph that cannot answer leaves the chain unpaired
        return []
    keep = []
    for one in found:
        if one.root_class is not None:
            continue
        relations = _immediate_relations(graph, target, one.chemical)
        if relations and relations == {STARTER}:
            continue
        keep.append(one)
    keep.sort(key=lambda one: (one.priced_steps, one.chemical_steps, one.chemical))
    return [(one.chemical, one.priced_steps) for one in keep]


def principal_feedstock(target: str, graph, *, among: Iterable[str],
                        prints: Mapping[str, int] | None = None,
                        within: int = WITHIN_PRICED_STEPS) -> str | None:
    """The feedstock to put beside `target`, or None where the edition carries none.

    `among` is the codes this edition holds a forecast market for - rule 4. `prints` is how many
    prices we hold per code, which breaks a tie between two equally close feedstocks - rule 5.
    """
    held = {str(code).strip().upper() for code in among if str(code or "").strip()}
    counted = {str(code).strip().upper(): int(number or 0)
               for code, number in (prints or {}).items()}
    offered = [(code, steps) for code, steps in candidates(target, graph, within=within)
               if code in held]
    if not offered:
        return None
    nearest = min(steps for _code, steps in offered)
    closest = [code for code, steps in offered if steps == nearest]
    if len(closest) == 1:
        return closest[0]
    # Equally close. The one we hold the most prices for wins, and the alphabet only settles a tie
    # between two we know equally well - never the choice itself.
    return max(closest, key=lambda code: (counted.get(code, 0), code))


def _code_of(entry: Mapping) -> str:
    return family_of((entry.get("market") or {}).get("Chemical"))


def _place_of(entry: Mapping) -> str:
    return str((entry.get("market") or {}).get("Geography") or "").strip()


def chains(entries, graph, prints: Mapping[str, int] | None = None) -> list[dict]:
    """An edition's markets grouped into chains: a raw material, and its feedstock under it.

    Every entry comes back exactly once, as the head of a chain or as another chain's feedstock.
    Nothing is dropped and nothing is shown twice, which is the whole contract of this function:
    a customer paying for fifteen markets is sent fifteen.

    Heads are taken most-downstream first - by how many chemicals lie upstream of them - so TDI is
    offered toluene before toluene is offered naphtha. A chemical already claimed as somebody's
    feedstock is not a head of its own.
    """
    held = [dict(entry) for entry in entries or ()]
    for entry in held:
        entry["chemical_code"] = _code_of(entry)
    by_place: dict[str, list[dict]] = {}
    for entry in held:
        by_place.setdefault(_place_of(entry), []).append(entry)

    def reach(entry: dict) -> int:
        """How many chemicals lie upstream of this one: how far down the chain it sits."""
        return len(candidates(entry["chemical_code"], graph, within=3))

    out: list[dict] = []
    for place in sorted(by_place):
        mine = by_place[place]
        codes = {entry["chemical_code"] for entry in mine}
        taken: set[int] = set()
        made: list[dict] = []
        order = sorted(range(len(mine)),
                       key=lambda index: (-reach(mine[index]),
                                          str((mine[index].get("market") or {}).get("Chemical"))))
        for index in order:
            if index in taken:
                continue
            material = mine[index]
            taken.add(index)
            wanted = principal_feedstock(material["chemical_code"], graph,
                                         among=codes - {material["chemical_code"]}, prints=prints)
            feedstock = None
            if wanted is not None:
                for other in order:
                    if other not in taken and mine[other]["chemical_code"] == wanted:
                        feedstock = mine[other]
                        taken.add(other)
                        break
            made.append({"material": material, "feedstock": feedstock})
        # Claimed most-downstream first, so TDI is offered toluene before toluene is offered
        # naphtha. READ in the order a reader looks for a chemical: A to Z, case ignored, as every
        # selector in the application is ordered.
        made.sort(key=lambda chain: str(
            (chain["material"].get("market") or {}).get("Chemical") or "").lower())
        out.extend(made)
    return out


def chain_title(chain: Mapping) -> str:
    """"TDI and toluene", or just "TDI" where the edition carries no feedstock for it."""
    material = (chain.get("material") or {}).get("market", {}).get("Chemical", "")
    feedstock = chain.get("feedstock")
    if not feedstock:
        return str(material)
    return f"{material} and {mid_sentence((feedstock.get('market') or {}).get('Chemical', ''))}"


def mid_sentence(name: str) -> str:
    """A chemical's name as it reads inside a sentence: "Toluene" -> "toluene", "PO" -> "PO".

    An ordinary word loses its capital. An abbreviation keeps it, because "pO" and "eO" are not
    chemicals, and pMDI is already written the way the trade writes it.
    """
    text = str(name or "")
    if len(text) < 2 or not text[1:2].islower():
        return text
    return text[:1].lower() + text[1:]

# The signal types that move a cost, and the ones that are news about the industry rather than
# about a price. Both are kept; they are told in different places and at different length - the
# first in the quarter's backdrop and in the chains, the second in an appendix of its own.
PRICE_MOVING = frozenset({"Market", "Operations", "Capacity", "Feedstock", "Trade", "Logistics"})


def _within(items, since, until) -> list:
    return [one for one in items or ()
            if (since is None or one.date >= since) and (until is None or one.date <= until)]


def _newest_first(items) -> list:
    return sorted(items, key=lambda one: one.date, reverse=True)


def _prints_from(entries) -> dict[str, int]:
    """How many prices the edition holds for each chemical: the tie-breaker of rule 5.

    Measured on the editionu2019s own entries rather than on the store, because it is the edition
    that has to print the feedstock's price and its forecast. EO and PO are both one priced step
    from a polyether polyol and neither is a root or a starter; the one we hold more prices for is
    the one a buyer is actually quoted.
    """
    counted: dict[str, int] = {}
    for entry in entries or ():
        code = _code_of(entry)
        counted[code] = max(counted.get(code, 0), len(entry.get("history") or ()))
    return counted


def dressed(entries, graph, *, since=None, until=None, prints=None):
    """An edition's entries as chains, with the quarter's intelligence sorted into its three homes.

    Stefan, 5 December 2026, on the 57-page edition: the market intelligence is to be cut to one
    quarter, elaborated where it names the chemical, and not repeated. Three homes, and a signal
    lands in exactly one of them:

    * **Under its chain**, where it names one of the chain's chemicals (`Development.specific`).
      Written out in full, with its context and what it means for a buyer.
    * **In the quarter's backdrop**, where it names no chemical at all and moves a cost - freight
      through a strait, an energy price, a duty. That reaches every market in the edition at once,
      so it is read once in the introduction and recorded once in an appendix. This is where the
      40 repeated signals went: the old edition printed them under every chemical that carried
      them, which is how 40 became 120 and the report became 57 pages.
    * **In the industry appendix**, where it names no chemical and moves no cost: a product
      launch, a technology, a plant someone intends to build in 2031. Worth keeping, not worth a
      page in front of a price.

    Returns what `page_reports.monitor_docx` takes, by the names it takes it under, so a
    caller hands the whole of it over without unpacking it. `condition` is the supply chain's
    own grade and `reading` the Impact line that reads the shipping record; both are about the
    chain rather than about one chemical - `mi_report.payload_for` returns the same ones for
    every market - so the first market that answers settles them for the edition, and the
    chains are left to say what is theirs alone.
    """
    made = chains(entries, graph, prints if prints is not None else _prints_from(entries))
    seen: dict[tuple, object] = {}
    condition = None
    reading = None
    for chain in made:
        told: dict[tuple, object] = {}
        for key in ("material", "feedstock"):
            entry = chain.get(key)
            payload = (entry or {}).get("intelligence") or {}
            if condition is None:
                condition = payload.get("condition")
            if reading is None:
                reading = next((one for one in payload.get("horizons") or ()
                                if one.label == mi.LOGISTICS_LABEL), None)
            for one in _within(payload.get("developments"), since, until):
                if getattr(one, "specific", False):
                    told.setdefault((one.date, one.development), one)
                else:
                    seen.setdefault((one.date, one.development), one)
        chain["intelligence"] = (chain["material"].get("intelligence") or {})
        chain["signals"] = _newest_first(told.values())
    return {"chains": made,
            "backdrop": _newest_first(one for one in seen.values()
                                      if one.type in PRICE_MOVING),
            "industry": _newest_first(one for one in seen.values()
                                      if one.type not in PRICE_MOVING),
            "condition": condition, "reading": reading}
