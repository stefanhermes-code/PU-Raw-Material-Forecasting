"""Intelligence-enhanced forecast: the engine's feature and event inputs behind the same contract.

The store already holds `feature_observation` rows (feedstock and market features, each with an
`available_from`) and `event_record` rows (announced outages, force majeure, price-change notices).
This method reads them as `context.features` - one `Series` per feature, cut at the cutoff by the
same `build_history` discipline as the target - and fits a small regression of the target's
`steps`-ahead log change on the latest log changes of each feature, with the target's own last change
as the base. Events enter as a feature series the caller builds (a count or a signed weight per
period); this adapter does not know what an event is, only that it is a series.

INELIGIBLE when no feature series is visible at the cutoff, or when no feature leaves MIN_ROWS
periods aligned with the target. Pure Python (Windows Application Control, 25 September 2026).
Deliberately simple: the method's job in Workpackage 2 is to be a Challenger that is scored on the
same exam as the rest; what it learns from the intelligence is for the review to measure, not for
this docstring to claim.

IT CHOOSES ITS FEATURES; IT USED TO DEMAND ALL OF THEM (version 3, 14 December 2026)
------------------------------------------------------------------------------------
A period was kept only if EVERY feature had a value in it. That was written when a market had a
handful of features of one age. A market is now handed its own and everything upstream of it -
PMDI 131 series, of which 63 are usable on Europe regional: benzene customs from 2001 beside event
counts from April 2026 - and no period holds all of them. Measured that day on all 39 MDI series:
the method answered on none, and with the feedstocks restored it still answered on none.

So per horizon it now takes at most MAX_FEATURES, the ones whose change moves most with the
target's change over the horizon, each of which must leave MIN_ROWS periods on its own and jointly.
The choice is made on the history visible at the cutoff and is made again at every backtest origin,
so the score the review gives it includes the cost of having chosen - picking three of sixty on
in-sample fit flatters the fit, and the exam is where that shows.
"""
from __future__ import annotations

import math
from datetime import date

from app.forecasting.adapter import ForecastPoint, Series, period_after, steps_for
from app.forecasting.adapters.base import ForecastContext, ForecastOutput, Ineligible
from app.forecasting.adapters.conditional import ConditionalAdapter, empirical_band, least_squares, at_publication_lag

MIN_ROWS = 24
MIN_FEATURE_POINTS = 12
MAX_FEATURES = 3


def _correlation(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 3:
        return 0.0
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx <= 1e-18 or syy <= 1e-18:
        return 0.0                                            # a constant explains nothing
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / math.sqrt(sxx * syy)


class IntelligenceEnhanced(ConditionalAdapter):
    method_key = "intelligence_enhanced"
    version = "3"   # 3: chooses at most MAX_FEATURES per horizon (14 Dec 2026); 2: publication lag (D2)
    needs = "feature_observation and event_record inputs for the series"

    def related(self, context: ForecastContext) -> tuple[Series, ...]:  # the inputs are features, not markets
        usable = at_publication_lag(context.history,
                                    [s for s in context.features if len(s.points) >= MIN_FEATURE_POINTS])
        if not usable:
            raise Ineligible(f"no feature or event series with {MIN_FEATURE_POINTS}+ periods visible at "
                             f"{context.cutoff.isoformat()}")
        return usable

    def _run(self, context: ForecastContext) -> ForecastOutput:
        features = self.related(context)
        series = context.history
        target = dict(series.points)
        days = [d for d, v in series.points if v > 0]
        columns = [dict(f.points) for f in features]

        def change(col: dict, day: date, previous: date) -> float | None:
            a, b = col.get(previous), col.get(day)
            if a is None or b is None:
                return None
            if a > 0 and b > 0:
                return math.log(b / a)
            return b - a                                      # a count or a signed weight: plain difference

        points: list[ForecastPoint] = []
        diagnostics: dict = {"features": [], "candidates": len(features), "fitted_rows": {}, "chosen": {}}
        last, before = (days[-1], days[-2]) if len(days) >= 2 else (None, None)
        for weeks in context.horizons:
            steps, exact = steps_for(weeks, series.frequency, series.offset_days)
            if last is None:
                continue
            # Every period that has a base change and an answer `steps` later, with each feature's
            # change where it has one.
            base_rows: list[tuple[float, float, list[float | None]]] = []
            for i in range(1, len(days) - steps):
                day, previous = days[i], days[i - 1]
                base_rows.append((math.log(target[day] / target[previous]),
                                  math.log(target[days[i + steps]] / target[day]),
                                  [change(col, day, previous) for col in columns]))
            latest_feats = [change(col, last, before) for col in columns]
            # Rank the candidates: a feature must have a change at the origin (or it cannot be used
            # to answer) and MIN_ROWS periods of its own.
            ranked: list[tuple[float, int]] = []
            for j in range(len(columns)):
                if latest_feats[j] is None:
                    continue
                pairs = [(feats[j], label) for _b, label, feats in base_rows if feats[j] is not None]
                if len(pairs) < MIN_ROWS:
                    continue
                strength = abs(_correlation([x for x, _y in pairs], [y for _x, y in pairs]))
                if strength > 0.0:
                    ranked.append((strength, j))
            ranked.sort(key=lambda item: (-item[0], features[item[1]].key))
            chosen: list[int] = []
            for _strength, j in ranked:
                trial = chosen + [j]
                if sum(1 for _b, _l, feats in base_rows if all(feats[k] is not None for k in trial)) >= MIN_ROWS:
                    chosen = trial
                if len(chosen) == MAX_FEATURES:
                    break
            if not chosen:
                continue
            kept = [(b, label, feats) for b, label, feats in base_rows if all(feats[k] is not None for k in chosen)]
            rows = [[b, *(feats[k] for k in chosen)] for b, _label, feats in kept]
            labels = [label for _b, label, _feats in kept]
            beta = least_squares(rows, labels)
            if not beta:
                continue
            latest = [math.log(target[last] / target[before]), *(latest_feats[k] for k in chosen)]
            # NOTHING IS ASKED OF THE FIT THAT IT HAS NOT SEEN, AND IT ANSWERS NOTHING THE MARKET
            # HAS NOT DONE. A customs volume can jump tenfold in a month; a straight line through
            # 30 periods, asked about a jump outside all of them, said Europe PMDI would go from
            # 2,283 to 25,264 (measured 14 December 2026: 13 of 280 answers were of that kind).
            # Each input is held inside the range it had in the fit, and the answer inside the
            # range of moves the market actually made over this horizon.
            held = [min(max(value, min(row[n] for row in rows)), max(row[n] for row in rows))
                    for n, value in enumerate(latest)]
            raw = beta[0] + sum(b * f for b, f in zip(beta[1:], held))
            predicted = min(max(raw, min(labels)), max(labels))
            if held != latest or predicted != raw:
                diagnostics.setdefault("held_in_range", {})[str(weeks)] = {
                    "inputs": sum(1 for a, b in zip(held, latest) if a != b), "answer": predicted != raw}
            residuals = [label - (beta[0] + sum(b * f for b, f in zip(beta[1:], row))) for row, label in zip(rows, labels)]
            value = target[last] * math.exp(predicted)
            band = empirical_band(residuals, predicted)
            quantiles = {q: target[last] * math.exp(v) for q, v in band.items()}
            points.append(ForecastPoint(weeks, period_after(series.last_date, steps, series.frequency), value,
                                        quantiles, steps, series.frequency, exact, steps_for(weeks, series.frequency)[0]))
            names = [features[k].key for k in chosen]
            diagnostics["chosen"][str(weeks)] = names
            diagnostics["features"] = sorted({*diagnostics["features"], *names})
            diagnostics["fitted_rows"][str(weeks)] = len(rows)
            diagnostics.setdefault("coefficients", {})[str(weeks)] = [round(b, 5) for b in beta]
        if not points:
            raise Ineligible(f"no feature leaves {MIN_ROWS} periods aligned with the target at any horizon")
        return self.succeeded(context, points, diagnostics)

