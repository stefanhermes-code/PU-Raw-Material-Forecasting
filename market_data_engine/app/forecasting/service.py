"""Turn an identity's stored observations into a forecast, through the registry.

This is the only place that knows both the store and the model registry, and it is deliberately thin:
build the series at the finest frequency the data genuinely supports, hand it to every model the
licence gate allows, and return what each said. It chooses nothing. Which model a customer sees is a
release decision made on backtest evidence, not a preference expressed here.

Prices stay in the identity's own currency. An identity is single-currency by construction, so
forecasting in it avoids dragging FX into the model - and the display layer already converts at each
observation's own dated rate, which is the only conversion that has ever been correct here.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from statistics import median
from typing import Any, Iterable, Sequence

from app.forecasting import calibration as calibration_module
from app.forecasting.carried_forward import CARRIED_SOURCE
from app.forecasting.europe_chain import CHAINED_SOURCE
from app.forecasting.adapter import (
    DAILY, DEFAULT_HORIZONS, MONTHLY, WEEKLY, ForecastRequest, Purpose, Series,
)
from raw_material_forecasting.plausibility import refuse_value, usable_quantiles
from app.forecasting.registry import ModelRegistry, default_registry
from raw_material_forecasting.units import MT, display_unit


def _label_unit(identity_key: str, currency: str | None) -> str:
    """The label a Series carries: the currency over the unit the STORE holds for that series.

    The unit is the seventh field of the eight-field series key (`app.domain.series_key.FIELDS`),
    read off the string because that is what this function is handed. A key that is not the eight
    fields - a reference series, a test stub - falls back to MT rather than guessing.
    """
    parts = str(identity_key or "").split("|")
    held = display_unit(parts[6]) if len(parts) == 8 else MT
    return f"{currency}/{held}" if currency else held

# A series has to be genuinely at a frequency before it is treated as being at one. Monthly history
# bucketed into weeks passes a count test while sharing almost no weeks with anything - the same trap
# the correlation work hit, and the same rule fixes it here.
# There is no "model that reads the chained Europe history" any more, and that line is the whole of
# masterplan F. The chain is part of the series `store_series.forecast_rows` returns, so every model
# fits on it and this module has no special case. `CHAINED_MODEL = "weighted_error"` named the one
# method of eighteen the glue ever reached - and the one the review has never chosen for anything.

# A market is forecast while it is still being priced (Stefan, 23 September 2026). The European
# delivered purchases stop in January 2017; carrying three months forward from there would be a
# claim about 2017 recorded as if it were made today, and the vintage store would score it.
PRICED_FROM_YEAR = 2026

MIN_POINTS = {DAILY: 30, WEEKLY: 12, MONTHLY: 6}
MIN_DENSITY = {DAILY: 0.5, WEEKLY: 0.6, MONTHLY: 0.6}


def _as_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except Exception:
        return None


def _period(day: date, frequency: str) -> date:
    if frequency == DAILY:
        return day
    if frequency == WEEKLY:
        return day - timedelta(days=day.weekday())
    return date(day.year, day.month, 1)


def _span(first: date, last: date, frequency: str) -> int:
    if frequency == DAILY:
        return (last - first).days + 1
    if frequency == WEEKLY:
        return (last.toordinal() - first.toordinal()) // 7 + 1
    return (last.year - first.year) * 12 + (last.month - first.month) + 1


def bucket(rows: Iterable[dict[str, Any]], frequency: str) -> dict[date, float]:
    """One value per period, the median of the prints inside it.

    The median rather than the mean because a single mistyped print should not move a period, and
    two publishers quoting the same market on the same day are one price with two witnesses.
    """
    buckets: dict[date, list[float]] = {}
    for row in rows:
        day = _as_date(row.get("observation_date"))
        price = row.get("native_price", row.get("price"))
        if day is None or price is None:
            continue
        buckets.setdefault(_period(day, frequency), []).append(float(price))
    return {day: float(median(values)) for day, values in sorted(buckets.items())}


def ending_on_the_newest_price(points: dict[date, float], rows: Iterable[dict[str, Any]],
                               frequency: str, on_or_before: date | None = None) -> dict[date, float]:
    """The bucketed series, with the period holding the newest print counted AT that print.

    WHAT THIS IS FOR
    ----------------
    A bucket is the median of its period's prints, and for every period that is over that is the
    figure to fit on and to score against. The period we are standing in is not over. Its median
    is the median of the prints SO FAR, and late in a month that has moved it is well behind the
    market: on 23 November 2026 Polyether Polyol China had printed 9,436 yuan and its November
    bucket was 10,459. The stored forecast did not use November at all - it stood on October.

    Stefan, 24 November 2026, with the market price now printed beside the forecast: *"test
    starting the forecast from the latest price"*, then *"Yes, build it."*

    WHAT THE TEST SAID
    ------------------
    `scripts/latest_price_vs_month`: 38 weekly series of TDI, MDI and polyols, 2011 to 2023, every
    print day of 2,857 market-months, the engine's own carry-forward, momentum and ETS, scored
    against the full median of the month that followed. Mean absolute error one month ahead:

        from the last FINISHED month, one step further   8.3 - 8.7%   (the stored forecast)
        from the unfinished month's median so far        5.7 - 5.9%   (the page's own forecast)
        from the newest print                            5.0 - 5.3%

    The newest print was closer than the finished month in 74-83% of market-months and closer
    than the median so far in 70-84%. Nothing in the first ten days of a month separates the last
    two; in the last ten the newest print is a fifth to a quarter better; where the price had
    moved more than 6% inside the month it roughly halves the error. By three months ahead the
    gain over the median is 0.1-0.3 points and for momentum none. A price that moved inside a month
    was back on the month's side of itself a month later 19% of the time.

    THE RULE, AND WHAT IT LEAVES ALONE
    ----------------------------------
    The last word in a series is the newest price. Every period before it keeps its median, and
    so does the truth a forecast is scored against - `bucket`, `truth_at` and `vintages.settle`
    are untouched, so a month is still judged on its whole median once it is over.

    When the next period's first print lands, this period goes back to being its median and the
    new one takes the print. A market that prints once a period is unchanged: its newest print
    IS its bucket. A daily series is unchanged for the same reason.

    One function, called where a series is put together: `forecast_identity` for the page's own
    forecast and `history.build_history` for the stored forecast, the eligibility rules and the
    method tournament - so a method is examined on the kind of history it is then asked with.
    """
    if not points or frequency == DAILY:
        return points
    newest = _latest_print(list(rows), on_or_before)
    if newest is None:
        return points
    period = _period(_as_date(newest["date"]), frequency)
    if period not in points:
        return points
    out = dict(points)
    out[period] = float(newest["value"])
    return out


def availability_by_period(rows: Iterable[dict[str, Any]], frequency: str) -> dict[date, date]:
    """When each period's value could first have been read, as opposed to what date it refers to.

    A customs month is published two or three months after the month it describes, so the two dates
    are not the same fact and only one of them belongs in a backtest. The period is known once the
    last print inside it has arrived - the LATEST availability, not the earliest, because the value
    is the consolidation of all of them.

    A row without availability contributes nothing; a period made only of such rows is absent here,
    and the caller treats absent as unknown rather than as available.
    """
    out: dict[date, date] = {}
    for row in rows:
        day = _as_date(row.get("observation_date"))
        moment = _as_date(row.get("available_from")) or _as_date(row.get("publication_date"))
        if day is None or moment is None:
            continue
        period = _period(day, frequency)
        if period not in out or moment > out[period]:
            out[period] = moment
    return out


def best_frequency(rows: Sequence[dict[str, Any]]) -> tuple[str, dict[date, float], dict[str, Any]]:
    """The finest frequency this series actually supports, with the reasoning kept.

    Finest rather than fixed, because the horizons are calendar weeks and the same three cards get
    sharper as collection matures. The report of what was rejected and why is returned with it, so a
    screen can say "monthly, because the weekly series is nine weeks short" instead of just showing
    a coarser answer.
    """
    considered: list[dict[str, Any]] = []
    for frequency in (DAILY, WEEKLY, MONTHLY):
        points = bucket(rows, frequency)
        if not points:
            continue
        days = sorted(points)
        span = _span(days[0], days[-1], frequency)
        density = len(points) / span if span else 0.0
        enough = len(points) >= MIN_POINTS[frequency]
        dense = density >= MIN_DENSITY[frequency]
        considered.append({
            "frequency": frequency, "points": len(points), "span": span,
            "density": round(density, 2), "usable": bool(enough and dense),
            "short_by": max(0, MIN_POINTS[frequency] - len(points)),
        })
        if enough and dense:
            return frequency, points, {"chosen": frequency, "considered": considered}
    return MONTHLY, bucket(rows, MONTHLY), {"chosen": None, "considered": considered}


def _calibration_fit(model, series: Series, weeks: int):
    """A callable the calibrator can roll: train on a prefix, return (forecast, low, high) offsets.

    The model is asked in exactly the way the page asks it, so what is measured is what a reader is
    shown - not an approximation of it standing in for the real thing.
    """
    def fit(train_points):
        if len(train_points) < 4:
            return None
        window = Series(series.key, series.chemical, series.frequency, tuple(train_points),
                        # The same offset the live forecast uses. Without it the band would be
                        # measured three steps out and printed around a forecast four steps out.
                        unit=series.unit, offset_days=series.offset_days)
        try:
            result = model.forecast(ForecastRequest(series=window, as_of=window.last_date,
                                                    horizons=(weeks,)))
        except Exception:
            return None                      # a window this model cannot fit is simply not an origin
        if not result.points:
            return None
        point = result.points[0]
        low = point.quantiles.get(0.1)
        high = point.quantiles.get(0.9)
        if low is None or high is None:
            return None
        return float(point.value), float(low) - float(point.value), float(high) - float(point.value)
    return fit


def _calibrated_points(model, series: Series, result, availability: dict[date, date] | None = None) -> tuple[list[dict], dict]:
    """The model's points with their bands corrected to what actually held, and the evidence why.

    The interval was a claim nobody had checked. On TDI China it claimed 80% and delivered 56%, 60%
    and 50% at one, two and three months - so the page was promising a range that held about half
    the time, and the gap got worse with distance. Each horizon is now rolled through its own
    backtest and the band widened to the narrowest width that would have covered.
    """
    points: list[dict] = []
    calibrations: dict[str, dict] = {}
    widest_low = widest_high = 0.0          # running maxima: see the monotonicity note below
    for point in sorted(result.points, key=lambda item: item.steps):
        calibration = calibration_module.calibrate(
            list(series.points), point.steps, _calibration_fit(model, series, point.horizon_weeks),
            actual_of=lambda item: item[1],
            # Without this the roll trains on months that had not been published at the origin it
            # is pretending to stand on, and the band it cuts is too narrow for the error a
            # forecaster would really have made.
            available_of=(lambda item: availability.get(item[0])) if availability else None,
        )
        calibrations[str(point.horizon_weeks)] = calibration.as_dict()
        quantiles = {q: v for q, v in point.quantiles.items()}
        # The band is the errors this model actually made at this horizon, cut at the percentiles
        # that leave 80% in the middle. It used to be the model's band around its own fit, scaled
        # up on a grid until its backtested coverage reached the target - two approximations in
        # series, which on TDI China printed -24%/+26% where the errors themselves say -14%/+14%.
        #
        # The scale correction stays for a model with too few origins to measure a band from.
        measured = next((band for coverage, *band in calibration.bands if coverage == 0.80), None)
        if calibration.tested and measured is not None:
            low_share, high_share = measured
            quantiles[0.1] = point.value * (1.0 + low_share)
            quantiles[0.9] = point.value * (1.0 + high_share)
        elif calibration.tested and calibration.scale != 1.0:
            quantiles = calibration_module.apply(quantiles, point.value, calibration.scale)

        # Uncertainty cannot fall with distance. Each horizon is calibrated on its own backtest and
        # those land on different scales - on TDI China 2.5, 1.75 and 2.0 - which made the two-month
        # band NARROWER than the one-month band. Nothing about the market says two months out is
        # better known than one; it is fourteen origins disagreeing with sixteen. So a band never
        # shrinks: each horizon carries at least the width of the one before it.
        low, high = quantiles.get(0.1), quantiles.get(0.9)
        if low is not None and high is not None:
            widest_low = max(widest_low, point.value - float(low))
            widest_high = max(widest_high, float(high) - point.value)
            # A price cannot be negative. A band that reaches below zero is arithmetic outrunning
            # the thing it describes, and printing it would discredit every number beside it.
            quantiles[0.1] = max(0.0, point.value - widest_low)
            quantiles[0.9] = point.value + widest_high

        points.append({
            "horizon_weeks": point.horizon_weeks,
            "value": round(point.value, 2),
            "period": point.period.isoformat(),
            "steps": point.steps,
            # Periods ahead of the last price, which is what the card is headed with.
            "ahead": point.steps_ahead or point.steps,
            "resolution": point.resolution,
            "exact": point.exact,
            "note": point.resolution_note,
            "quantiles": {str(q): round(v, 2) for q, v in quantiles.items()},
            "calibration": calibrations[str(point.horizon_weeks)],
        })
    points.sort(key=lambda item: item["horizon_weeks"])
    return points, calibrations


# A market is WATCHED to its newest price when it was printed on at least this many days in the
# stretch before that price: five weeks for a monthly series (weekly or better), eight days for a
# weekly one (daily). One figure a period is not watched, however long the record.
WATCHED_PRINT_DAYS = 4
WATCH_WINDOW_DAYS = {MONTHLY: 35, WEEKLY: 8}


def watched_to_the_newest_price(rows: Iterable[dict[str, Any]], frequency: str,
                                on_or_before: date | None = None) -> bool:
    """Whether the series' last word is a price among several this period, not a lone period figure.

    WHY A METHOD NEEDS TO KNOW
    --------------------------
    Since v1.2.116 a bucketed series ends on the newest print. A smoothing method does not know
    that. It treats the last point like every point before it - a period figure with noise in it -
    and believes a share of it. Polyether Polyol China EXW, 24 November 2026: the price had fallen
    16% in three weeks on two publishers, the share was one half, fitted on a record that is one
    print a month until 2023, and the forecast for each of the next three months was half way back
    up: 9,805 from 9,381.

    Measured (`scripts/latest_price_vs_month/pullback.py`, 41 series printed weekly, 2,857
    market-months): carrying the newest price missed by 5.06, 8.48 and 10.80% at one, two and three
    months, the smoothed level by 5.34, 8.85 and 11.37%. After a fall of 8% or more of which the
    method took 3% or more back, 7.73% against 12.73% at one month - and the price was a further
    1.4% lower a month on, not higher.

    Stefan, 24 November 2026: *"Yes, build it."* What the method then does with the answer, and
    the measurement that narrowed it to the form without a trend, is in `models.ets`.

    WHAT COUNTS
    -----------
    Print DAYS, not prints: two publishers on one day are one day. And only a series bucketed
    coarser than it is printed. On a daily series the last point is a day like every other, and
    the method's share was fitted on days.
    """
    window = WATCH_WINDOW_DAYS.get(frequency)
    if window is None:
        return False
    days = {day for row in rows
            if (day := _as_date(row.get("observation_date"))) is not None
            and row.get("native_price", row.get("price")) is not None
            and (on_or_before is None or day <= on_or_before)}
    if not days:
        return False
    newest = max(days)
    return sum(1 for day in days if (newest - day).days < window) >= WATCHED_PRINT_DAYS


def _latest_print(rows: Sequence[dict[str, Any]],
                  on_or_before: date | None = None) -> dict[str, Any] | None:
    """The newest single observation, with its date and how many publishers agreed that day.

    The count matters: one publisher moving is a publisher moving, and four moving together is the
    market. On 11 September 2026 four independent publishers printed the jump on the same day.

    `on_or_before` is not optional in spirit. A backtest asks for a forecast as of a date in the
    past, and handing it the newest price in the file would date the claim after its own as-of and
    quietly feed the reader a number the model never saw. The first version of this did exactly that
    and a test written months earlier caught it.
    """
    dated = [(day, float(row.get("native_price", row.get("price")) or 0), row.get("source_id") or "")
             for row in rows
             if (day := _as_date(row.get("observation_date"))) is not None
             and row.get("native_price", row.get("price")) is not None
             and (on_or_before is None or day <= on_or_before)]
    if not dated:
        return None
    last = max(day for day, _value, _source in dated)
    same_day = [(value, source) for day, value, source in dated if day == last]
    return {
        "date": last.isoformat(),
        "value": round(median([value for value, _source in same_day]), 2),
        "publishers": len({source for _value, source in same_day if source}),
    }


def forecast_identity(rows: Sequence[dict[str, Any]], *, identity_key: str, chemical: str,
                      currency: str = "", horizons: tuple[int, ...] = DEFAULT_HORIZONS,
                      registry: ModelRegistry | None = None,
                      purpose: Purpose = Purpose.COMMERCIAL,
                      as_of: date | None = None,
                      history_points: int = 60,
                      with_models: bool = True) -> dict[str, Any]:
    """Every eligible model's answer for one identity. Chooses no champion.

    The Europe chain used to arrive here as a `chained=` argument and go to one model. It is in
    `rows` now, because `store_series.forecast_rows` glues it (masterplan F), so there is nothing
    special to do with it and every method is scored on the same history.

    `with_models=False` returns EVERYTHING ELSE and computes no model: the frequency, the series
    the chart draws, the newest print, the anchor, the resolution, the chained count. That is a few
    queries and some bucketing, against the seconds the model loop costs - five models rolled
    through their own backtest, which measured 2 to 20 seconds a market on the published series.

    A caller wants that when the number it is going to publish is the GOVERNED one, which was
    computed by the production job and read out of the store: the model list is then work whose
    result is thrown away. The Price Monitor's editions are exactly that caller - 37 markets, and
    every one of them recomputing five models for a number no reader ever sees.
    """
    registry = registry or default_registry()
    frequency, history, resolution = best_frequency(rows)
    # The series ends on the newest price, not on the median of a period still being printed.
    # A caller that names its as-of gets the newest price it could have had on that day.
    history = ending_on_the_newest_price(history, rows, frequency, as_of)
    # When each period became readable, for the rolling backtest behind the bands. Empty when the
    # rows carry no availability, and then the roll behaves exactly as it did before.
    availability = availability_by_period(rows, frequency)
    # NOT `points`. It used to be, and the model loop below rebinds `points` to a model's forecast
    # points - so `"observations": len(points)` at the end reported how many horizons the LAST model
    # answered, not how much history it read. On 14 September 2026 the customer screen said "Based on
    # 1 periods of consolidated price history" because the last model in the registry declined two of
    # its three horizons. Twenty-eight months of history, reported as one.
    points = history
    if not points:
        return {"identity_key": identity_key, "status": "no_history", "resolution": resolution,
                "horizons": list(horizons), "models": []}

    # How far the last price sits past the last bucket. A market collected daily and priced on the
    # 30th is 29 days past a bucket keyed to the 1st, so three monthly steps from the bucket land
    # two months and one day after the price. Stefan, 30 September 2026, looking at TDI China: the
    # three months have to be three months.
    #
    # On a weekly or daily series the models add this to the distance they cover. On a monthly one
    # they do not, since 23 November 2026: the months forecast are the next three, and the page
    # draws each on the price's own day of its month, which is what makes three months three
    # months without skipping the month a buyer is about to buy in. See `adapter.steps_for`.
    newest = max((_as_date(row.get("observation_date")) for row in rows
                  if _as_date(row.get("observation_date")) is not None
                  and (as_of is None or _as_date(row.get("observation_date")) <= as_of)),
                 default=None)
    last_bucket = max(history) if history else None
    offset_days = ((newest - last_bucket).days
                   if newest is not None and last_bucket is not None and newest > last_bucket else 0)
    series = Series(identity_key, chemical, frequency, tuple(history.items()),
                    # The unit the store holds, read off the identity key's seventh field,
                    # rather than a literal. The old comment here said the store's token was left
                    # alone because rewriting it would split every series in two; measured, no two
                    # identities differ only by unit, and migration 0057 moved them all to MT.
                    unit=_label_unit(identity_key, currency),
                    offset_days=offset_days,
                    ends_on_a_watched_price=watched_to_the_newest_price(rows, frequency, as_of))
    # The model runs from the last BUCKET; the claim is dated by the last PRINT.
    #
    # A monthly bucket is keyed to the first of its month, so `series.last_date` is 1 September even
    # when the newest price in it was struck on the 13th. Reporting that as the as-of put "Forecast
    # starts - 1 Sep 2026" on a screen refreshed on the 14th, which reads as a forecast made a
    # fortnight ago and is the opposite of what happened: it was made today, on data through the
    # 13th. The bucket is the model's business. The date on the claim is the reader's.
    cutoff = as_of or series.last_date
    request = ForecastRequest(series=series.up_to(cutoff), as_of=cutoff, horizons=horizons)
    # Capped at the caller's as-of, NOT at the bucket. The bucket is keyed to the first of its month
    # and holds every print in that month, so capping at the key would hide the prints the model
    # actually read - the September problem in reverse. A caller that names no as-of read everything.
    latest = _latest_print(rows, as_of)
    # A caller that NAMES its as-of owns the date - that is a backtest asking what could have been
    # said on a particular day, and answering with the date of the nearest print instead would move
    # the goalposts of its own question. Only the live path, which passes no as-of, is dated by the
    # newest price it read.
    priced_to = as_of or _as_date((latest or {}).get("date")) or cutoff

    # Which months came from another market carried onto this one (`carried_forward`), by calendar
    # month: a carried row is keyed to the first of its month and the bucket the models forecast
    # from is too, so the two are compared as months rather than as days.
    carried_months = {(day.year, day.month) for day in
                      (_as_date(row.get("observation_date")) for row in rows
                       if str(row.get("source_id") or "") == CARRIED_SOURCE)
                      if day is not None}

    own_months = [day for day in (_as_date(row.get("observation_date")) for row in rows
                                  if str(row.get("source_id") or "") != CARRIED_SOURCE)
                  if day is not None]

    # The last value the models themselves saw. Computed here rather than in the payload below
    # because the plausibility guard judges every forecast against it, and a guard reading a second,
    # separately derived anchor could disagree with the one printed beside the number it refused.
    anchored = series.up_to(cutoff).points
    anchor_value = round(anchored[-1][1], 2) if anchored else None

    models: list[dict[str, Any]] = []
    # Only on the live path. A backtest names its own as-of and is asking what could have been said
    # on a day in the past, which is exactly the question this rule must not answer with silence.
    stale = as_of is None and cutoff is not None and cutoff.year < PRICED_FROM_YEAR
    for spec in ([] if stale or not with_models else registry.candidates(purpose=purpose)):
        try:
            model = registry.create(spec.key, purpose=purpose)
            result = model.forecast(request)
        except Exception as exc:                  # one model must never take the page down
            models.append({"model": spec.key, "name": spec.name, "status": "failed",
                           "error": str(exc)})
            continue
        if not result.points:
            models.append({"model": spec.key, "name": spec.name, "status": "declined",
                           "reason": result.metadata.get("reason", ""),
                           "is_control": spec.is_control})
            continue
        try:
            points, calibrations = _calibrated_points(
                model, series.up_to(cutoff), result, availability=availability)
        except Exception as exc:      # calibration must never take a forecast off the page
            points = [
                {
                    "horizon_weeks": point.horizon_weeks,
                    "value": round(point.value, 2),
                    "period": point.period.isoformat(),
                    "steps": point.steps,
                    "resolution": point.resolution,
                    "exact": point.exact,
                    "note": point.resolution_note,
                    "quantiles": {str(q): round(v, 2) for q, v in point.quantiles.items()},
                    "calibration": {"tested": False, "error": str(exc)[:120]},
                }
                for point in result.points
            ]
            calibrations = {}
        # Nothing impossible leaves this function. Every card in the application and the vintage
        # recorder both publish a model only when its status is "ok", so a refusal here keeps the
        # number off the screen AND out of the store in one move - and carries the reason, which a
        # silent drop would not. See `app/forecasting/plausibility.py` for what the band is measured
        # from and why the centre and the interval are judged separately.
        refusals = [reason for point in points
                    if (reason := refuse_value(point["value"], anchor_value,
                                               point["horizon_weeks"]))]
        if refusals:
            models.append({"model": spec.key, "name": spec.name, "status": "implausible",
                           "reason": refusals[0], "refused": len(refusals),
                           "is_control": spec.is_control})
            continue
        for point in points:
            kept, withheld = usable_quantiles(point.get("quantiles"), anchor_value,
                                              point["horizon_weeks"])
            if withheld:
                point["quantiles"] = kept
                point["quantiles_withheld"] = withheld
        models.append({
            "model": spec.key,
            # What a reader is shown. The key stays an identifier; it is in the vintage store's
            # primary key and in the application's pinned card model, so it cannot be prettified.
            "name": spec.name,
            "explanation": spec.explanation,
            "family": spec.family,
            "version": spec.version,
            "is_control": spec.is_control,
            "status": "ok",
            "metadata": dict(result.metadata),
            "calibration": calibrations,
            "points": points,
        })
    return {
        "identity_key": identity_key,
        "chemical": chemical,
        "currency": currency,
        # The unit the series is in. The card used to print "/ MT" as a literal and never read
        # anything, so nothing on any screen could ever have shown that the store disagreed with
        # it - which it did, holding "t", until migration 0057 (masterplan A, item 4).
        "unit": series.unit,
        # What the claim is dated by: the newest price it read.
        "as_of": priced_to.isoformat() if priced_to else None,
        # The period the model actually forecast from, which is the bucket. Kept because the two are
        # different facts and a screen that conflates them is what caused this.
        "period_start": cutoff.isoformat() if cutoff else None,
        # The last value the models themselves saw. A card comparing its forecast against a headline
        # reference struck on a different day would report a difference of days as a market move.
        "anchor_value": anchor_value,
        # How many months the Europe method read: the published series and the card's changes.
        # How many of the history's months came from the published series rather than from this
        # market's own readings (masterplan F). Reported for the same reason it always was - a
        # reader of the payload can see how much of the history is chained - but it is counted off
        # the rows now, which is where the chain lives.
        "chained_months": sum(1 for row in rows
                              if str(row.get("source_id") or "") == CHAINED_SOURCE),
        # How many months at the END of the history were carried from a market in the same place
        # that is ahead of this one (`carried_forward`), rather than printed for this market. A
        # reader of the payload - and the report's price line - can see that the newest month is
        # another market's move on this market's level rather than a print of its own.
        "carried_months": sum(1 for row in rows
                              if str(row.get("source_id") or "") == CARRIED_SOURCE),
        # And whether the month the models forecast FROM is one of them. The card beside a forecast
        # names the figure it is measured against, and "Last published" over a month nobody
        # published is a mislabel the reader cannot see through (`forecast_cards.reference_label`).
        "anchor_carried": cutoff is not None and (cutoff.year, cutoff.month) in carried_months,
        # The newest month this market was priced in ITSELF, where any month was carried: the date
        # a page naming the carry has to print, and it must not depend on a second reading of the
        # store that a page may not be able to make (`app._carried_note`).
        "carried_from": (max(own_months).isoformat()
                         if carried_months and own_months else None),
        # The series the models actually saw, so a chart drawn from this cannot disagree with the
        # numbers on the cards beside it.
        "history": [[day.isoformat(), round(value, 2)]
                    for day, value in list(series.up_to(cutoff).points)[-history_points:]],
        # Every governed reading, one per date, for the chart.
        #
        # `history` is the model's input: monthly buckets, each the median of its month. That is the
        # right series to fit on and the wrong one to draw. In September 2026 China TDI was read on
        # seventeen days and rose 6.6% across them, 14,688 to 15,664 - and the bucket put a single
        # dot at 14,926, the median of a month that was not over. A chart drawn from it showed the
        # market 4.7% below where it was and hid every reading behind it.
        #
        # The model still fits on buckets. The chart draws what we hold.
        "readings": [[day.isoformat(), round(value, 2)]
                     for day, value in sorted(bucket(rows, DAILY).items())
                     if as_of is None or day <= as_of],
        # The most recent PRINT, not the most recent bucket.
        #
        # A monthly series answers in months, so the cards anchor on the month's median - which is
        # the right number to forecast from and the wrong one to show a buyer on its own. On 13
        # September 2026 the September bucket was 16,850 and the market had printed 17,367 two days
        # earlier: the screen was 3.1% behind a market that had just moved 3.6% in two days, and it
        # had no way to say so. Both numbers now travel to the card.
        "latest": latest,
        "observations": len(history),
        # "no_model" means every model was asked and none could answer. A caller that asked for
        # no model is told that instead, rather than being handed a diagnosis of a loop that never
        # ran.
        "status": ("not_priced" if stale
                   else "governed_only" if not with_models
                   else "ok" if any(m["status"] == "ok" for m in models) else "no_model"),
        # The last year this market was priced in, against the year a forecast starts from.
        "priced_from_year": PRICED_FROM_YEAR,
        "resolution": resolution,
        "horizons": list(horizons),
        # No champion is named. Until a backtest has qualified one, the only honest label on a screen
        # is that these are benchmark controls, and the release gate says so rather than this.
        "released": False,
        "release_reason": "No model has been qualified by a rolling-origin backtest yet.",
        "models": models,
    }
