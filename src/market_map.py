"""Collect the daily US market map. Only changes and dated macro readings are published."""

import calendar
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import logging
import math
import os
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import requests


SECTORS = ("XLK", "XLE", "XLI", "XLC", "XLF", "XLU", "XLY", "XLB", "XLRE", "XLV", "XLP")
INDEXES = {"SP500": "sp500", "NASDAQCOM": "^IXIC", "DJIA": "^DJI"}
BLS = "https://api.bls.gov/publicAPI/v2/timeseries/data/"
TREASURY = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
EULERPOOL = "https://api.eulerpool.com/api/1/"
DAY = timedelta(days=1)


def _get(url, **kwargs):
    response = requests.get(url, timeout=(4, 10), **kwargs)
    response.raise_for_status()
    return response


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _previous_month(day):
    last = day.replace(day=1) - DAY
    return last.replace(day=min(day.day, last.day))


def _reading(observations, previous_date=None):
    latest = max(observations)
    reading = {"date": latest.isoformat(), "value": observations[latest]}
    if previous_date in observations:
        reading.update(previous_date=previous_date.isoformat(), previous=observations[previous_date])
    return reading


def _bls(series_id, today):
    payload = _get(BLS + series_id).json()
    if payload["status"] != "REQUEST_SUCCEEDED":
        raise ValueError("BLS query rejected")
    series = payload["Results"]["series"][0]
    if series["seriesID"] != series_id:
        raise ValueError("Unexpected BLS series")
    monthly = {}
    for row in series["data"]:
        period = row["period"]
        if not period.startswith("M") or not 1 <= int(period[1:]) <= 12:
            continue
        month = date(int(row["year"]), int(period[1:]), 1)
        value = _number(row["value"])
        if value is not None and month < today.replace(day=1):
            monthly[month] = value
    latest = max(monthly)
    if (today - latest).days > 100:
        return None
    if series_id == "CUUR0000SA0":
        # Headline CPI uses unadjusted levels for the same month one year apart.
        rates = {}
        for month, level in monthly.items():
            base = monthly.get(month.replace(year=month.year - 1))
            if base and base > 0 and level > 0:
                rates[month] = round(100 * (level / base - 1), 1)
        if latest not in rates:
            return None
        monthly = rates
    return _reading(monthly, _previous_month(latest))


def _treasury(today):
    yields = {}
    for year in {today.year, (today - 10 * DAY).year}:
        response = _get(TREASURY, params={
            "data": "daily_treasury_yield_curve", "field_tdr_date_value": year,
        })
        for entry in ElementTree.fromstring(response.content).iterfind(".//{*}properties"):
            value = _number(entry.findtext("{*}BC_10YEAR"))
            if value is None:
                continue
            day = date.fromisoformat(entry.findtext("{*}NEW_DATE")[:10])
            if today - 10 * DAY <= day <= today:
                yields[day] = value
    if not yields or (today - max(yields)).days > 5:
        return None
    return _reading(yields, sorted(yields)[-2] if len(yields) > 1 else None)


def _milliseconds(day):
    return calendar.timegm(day.timetuple()) * 1000


def _quotes(symbol, key, cutoff):
    start = cutoff - 45 * DAY
    headers = {"Authorization": f"Bearer {key}"}
    if symbol in INDEXES:
        payload = _get(
            EULERPOOL + "index/quotes/" + INDEXES[symbol], headers=headers,
            params={"from": start.isoformat(), "to": cutoff.isoformat()},
        ).json()
        rows = ((row["timestamp"], row["price"]) for row in payload["quotes"])
    else:
        rows = _get(
            EULERPOOL + "etf/quotes/" + symbol, headers=headers,
            params={"startdate": _milliseconds(start), "enddate": _milliseconds(cutoff + DAY) - 1},
        ).json()

    closes = {}
    for stamp, raw in rows:
        value = _number(raw)
        if value is None or value <= 0:
            continue
        day = datetime.fromtimestamp(int(stamp) / 1000, timezone.utc).date()
        if start <= day <= cutoff and day.weekday() < 5:
            closes[day] = value
    return closes


def _changes(series, cutoff):
    # Use the same trading sessions across tiles. Never substitute a different day
    # for an individual missing quote or count an absent ETF as a decline.
    sessions = sorted({day for history in series.values() for day in history if day <= cutoff})
    if len(sessions) < 2 or (cutoff - sessions[-1]).days > 4:
        return {}
    latest = sessions[-1]
    targets = {"day": latest - DAY, "week": latest - 7 * DAY, "month": _previous_month(latest)}
    bases = {}
    for period, target in targets.items():
        base = max((day for day in sessions if day <= target), default=None)
        if base and (target - base).days <= 4:
            bases[period] = base
    changes = {}
    for symbol, prices in series.items():
        if latest not in prices:
            continue
        moves = {
            period: round(100 * (prices[latest] / prices[day] - 1), 2)
            for period, day in bases.items() if day in prices
        }
        if moves:
            changes[symbol] = moves
    if not changes:
        return {}
    return {
        "as_of": latest.isoformat(),
        "comparisons": {period: day.isoformat() for period, day in bases.items()},
        "returns": changes,
    }


def collect_market_map():
    """Each source can fail independently without suppressing other panels."""
    now = datetime.now(ZoneInfo("America/New_York"))
    today = now.date()
    # The morning job can see intraday prices. Only include completed sessions.
    cutoff = today if now.hour >= 18 else today - DAY
    key = os.getenv("EULERPOOL_API_KEY", "").strip()
    macro, series = {}, {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {
            "cpi": pool.submit(_bls, "CUUR0000SA0", today),
            "jobs": pool.submit(_bls, "LNS14000000", today),
            "treasury": pool.submit(_treasury, today),
        }
        if key:
            for symbol in (*INDEXES, *SECTORS):
                jobs[symbol] = pool.submit(_quotes, symbol, key, cutoff)
        else:
            logging.info("Market map: no Eulerpool key, collecting economic readings only.")
        for name, job in jobs.items():
            try:
                data = job.result()
                if data:
                    target = series if name in SECTORS or name in INDEXES else macro
                    target[name] = data
            except Exception as exc:
                logging.warning("Market map skipped %s (%s)", name, type(exc).__name__)

    result = _changes(series, cutoff)
    logging.info("Market map collected %d instruments and %d economic readings.",
                 len(result.get("returns", {})), len(macro))
    if macro:
        result["macro"] = macro
    return result
