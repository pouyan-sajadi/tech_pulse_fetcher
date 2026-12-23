"""Collect dated US economic readings for the market dashboard."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import logging
import math
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import requests


BLS = "https://api.bls.gov/publicAPI/v2/timeseries/data/"
TREASURY = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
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
    # Include the latest print in the trend so the browser can check its endpoint.
    if len(observations) >= 3:
        reading["history"] = [
            {"date": day.isoformat(), "value": observations[day]}
            for day in sorted(observations)[-12:]
        ]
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
    start = today - 24 * DAY
    for year in {today.year, start.year}:
        response = _get(TREASURY, params={
            "data": "daily_treasury_yield_curve", "field_tdr_date_value": year,
        })
        for entry in ElementTree.fromstring(response.content).iterfind(".//{*}properties"):
            value = _number(entry.findtext("{*}BC_10YEAR"))
            if value is None:
                continue
            day = date.fromisoformat(entry.findtext("{*}NEW_DATE")[:10])
            if start <= day <= today:
                yields[day] = value
    if not yields or (today - max(yields)).days > 5:
        return None
    return _reading(yields, sorted(yields)[-2] if len(yields) > 1 else None)


def collect_market_map():
    """Publish economic readings independently of the browser's streaming quotes."""
    today = datetime.now(ZoneInfo("America/New_York")).date()
    macro = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = {
            "cpi": pool.submit(_bls, "CUUR0000SA0", today),
            "jobs": pool.submit(_bls, "LNS14000000", today),
            "treasury": pool.submit(_treasury, today),
        }
        for name, job in jobs.items():
            try:
                data = job.result()
                if data:
                    macro[name] = data
            except Exception as exc:
                logging.warning("Market map skipped %s (%s)", name, type(exc).__name__)

    logging.info("Market map collected %d economic readings.", len(macro))
    return {"macro": macro} if macro else {}
