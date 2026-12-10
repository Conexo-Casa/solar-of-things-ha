"""Station daily / yearly / lifetime PV (#45).

Payloads trimmed from the owner's Sumry stations (live, 2026-10-22): the station
summary family — category/monthly (one point per day) and category/total (one
point per year) — same shape as the yearly summary the monthly sensors read.
"""
from __future__ import annotations

from datetime import datetime, timezone

from custom_components.solar_of_things.api import SolarOfThingsAPI, sum_real_points


# ── #45: station daily / yearly / lifetime PV ────────────────────────────────
def _prop(key, points):
    return {
        "property": {"key": key, "unit": "kWh"},
        "timePoints": [{"time": t, "value": v, "isRealValue": r} for t, v, r in points],
    }


YEARLY = {"code": 0, "data": {"properties": [
    _prop("pvGeneratedEnergy", [("2026-09", 300.0, True), ("2026-10", 107.819, True),
                                ("2026-11", 0, False)]),
    _prop("buyElectricityQuantity", [("2026-10", 0, False)]),
]}}
MONTH = {"code": 0, "data": {"properties": [
    _prop("pvGeneratedEnergy", [("2026-10-21", 3.1, True), ("2026-10-22", 2.646, True),
                                ("2026-10-23", 0, False)]),
]}}
TOTAL = {"code": 0, "data": {"properties": [
    _prop("pvGeneratedEnergy", [("2025", 14.8, True), ("2026", 2808.009, True)]),
    _prop("buyElectricityQuantity", [("2026", None, True)]),
]}}


class _Resp:
    def __init__(self, body):
        self._body = body

    def raise_for_status(self):
        return None

    def json(self):
        return self._body


def _station_api(total=TOTAL, month=MONTH):
    api = SolarOfThingsAPI(iot_token="t")
    api._ensure_token_valid = lambda: None
    api._now = lambda: datetime(2026, 10, 22, 16, tzinfo=timezone.utc)

    def _post(url, **k):
        if "category/yearly" in url:
            return _Resp(YEARLY)
        if "category/monthly" in url:
            assert k["json"] == {"time": "2026-10"}
            return _Resp(month)
        if "category/total" in url:
            return _Resp(total)
        raise AssertionError(url)

    api.session.post = _post
    return api


def test_45_station_periods_from_summaries() -> None:
    data = _station_api().fetch_monthly_summary("423564924235513857")
    assert data["monthly_pv_generated"] == 107.819          # unchanged
    assert data["daily_pv_generated"] == 2.646
    assert data["yearly_pv_generated"] == 407.819            # real months only
    assert round(data["lifetime_pv_generated"], 3) == 2822.809


def test_period_failure_leaves_only_that_sensor_unknown() -> None:
    def boom(*a, **k):
        raise RuntimeError("portal down")

    api = _station_api()
    real = api.session.post
    api.session.post = lambda url, **k: boom() if "category/total" in url else real(url, **k)
    data = api.fetch_monthly_summary("s")
    assert data["lifetime_pv_generated"] is None
    assert data["daily_pv_generated"] == 2.646
    assert data["monthly_pv_generated"] == 107.819


def test_padded_or_missing_points_read_unknown() -> None:
    assert sum_real_points(YEARLY, "buyElectricityQuantity") is None
    assert sum_real_points(TOTAL, "buyElectricityQuantity") is None   # value None
    assert sum_real_points({"code": 0, "data": None}, "pvGeneratedEnergy") is None
