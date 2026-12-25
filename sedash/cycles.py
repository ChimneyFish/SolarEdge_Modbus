"""Billing periods: which dates belong to which utility bill.

Configured with one bill start date and a length in months; every other bill follows from that (12 Oct,
12 Dec, 12 Feb, ...). Meter reads slip by a day or two, so single start dates can be corrected
(``dates``) without moving the bills after them. A bill runs through the day before the next one
starts, so no day is billed twice. Without a start date, bills are calendar months.

``opening`` is the kWh bank printed on a bill: it replaces the calculated bank at the start of the bill
containing its date, for kWh banked before this dashboard had any history.
"""
from __future__ import annotations

import calendar
import datetime as dt
import math

MAX_SHIFT = 14  # days a corrected start date may be from the expected one


def _date(v, what: str) -> dt.date:
    try:
        return dt.date.fromisoformat(str(v))
    except ValueError:
        raise ValueError(f"{what} must be a date (YYYY-MM-DD)") from None


def _normalize(raw: dict | None) -> dict:
    raw = raw or {}
    if not isinstance(raw, dict):
        raise ValueError("bill dates must be an object")
    cfg = {"start": None, "months": 1, "dates": [], "opening": None}
    if not raw.get("start"):
        return cfg
    cfg["start"] = _date(raw["start"], "first bill date").isoformat()
    months = raw.get("months", 2)
    if isinstance(months, bool) or not isinstance(months, int) or not 1 <= months <= 12:
        raise ValueError("months per bill must be a whole number of months, 1-12")
    cfg["months"] = months
    dates = raw.get("dates") or []
    if not isinstance(dates, list):
        raise ValueError("corrected bill dates must be a list")
    cfg["dates"] = sorted({_date(d, "corrected bill date").isoformat() for d in dates})
    op = raw.get("opening")
    if op:
        if not isinstance(op, dict) or not isinstance(op.get("kwh"), dict):
            raise ValueError("bank balance must have a date and kWh per period")
        kwh = {}
        for name, v in op["kwh"].items():
            try:
                v = float(v)
            except (TypeError, ValueError):
                raise ValueError(f"bank balance for “{name}” must be a number of kWh") from None
            if not (math.isfinite(v) and 0 <= v <= 1e6):
                raise ValueError(f"bank balance for “{name}” must be 0 or more kWh")
            if v:
                kwh[str(name)[:40]] = v
        cfg["opening"] = {"date": _date(op.get("date"), "bank balance date").isoformat(), "kwh": kwh}
    return cfg


class BillCycles:
    def __init__(self, raw: dict | None = None):
        self.cfg = _normalize(raw)
        self.configured = bool(self.cfg["start"])
        self._anchor = dt.date.fromisoformat(self.cfg["start"] or "2000-01-01")
        self._fixed: dict[int, dt.date] = {}  # bill number -> corrected start
        for d in map(dt.date.fromisoformat, self.cfg["dates"]):
            k = min((self._guess(d) + i for i in (-1, 0, 1)), key=lambda i: abs((self.expected(i) - d).days))
            if abs((self.expected(k) - d).days) > MAX_SHIFT:
                raise ValueError(f"{d} is too far from an expected bill date ({self.expected(k)})")
            if k in self._fixed:
                raise ValueError(f"{self._fixed[k]} and {d} are both start dates for the same bill")
            self._fixed[k] = d

    def _guess(self, d: dt.date) -> int:
        return ((d.year - self._anchor.year) * 12 + d.month - self._anchor.month) // self.cfg["months"]

    def expected(self, k: int) -> dt.date:
        """Start of bill number k by the calendar alone (bill 0 starts on the configured date)."""
        y, m = divmod(self._anchor.year * 12 + self._anchor.month - 1 + k * self.cfg["months"], 12)
        return dt.date(y, m + 1, min(self._anchor.day, calendar.monthrange(y, m + 1)[1]))

    def _start(self, k: int) -> dt.date:
        return self._fixed.get(k) or self.expected(k)

    def _index(self, day: dt.date) -> int:
        k = self._guess(day) + 1
        while self._start(k) > day:
            k -= 1
        return k

    def _span(self, k: int) -> tuple[dt.date, dt.date]:
        return self._start(k), self._start(k + 1) - dt.timedelta(days=1)

    def bill_of(self, day: dt.date) -> tuple[dt.date, dt.date]:
        """(first day, last day) of the bill that contains ``day``."""
        return self._span(self._index(day))

    def between(self, d0: dt.date, d1: dt.date) -> list[tuple[dt.date, dt.date]]:
        """Every bill with at least one day in d0..d1."""
        return [self._span(k) for k in range(self._index(d0), self._index(d1) + 1)]

    def describe(self, d0: dt.date, d1: dt.date) -> list[dict]:
        """Bills in d0..d1 for the page: actual and expected start, and last day."""
        return [{"start": self._start(k).isoformat(), "expected": self.expected(k).isoformat(),
                 "end": self._span(k)[1].isoformat()} for k in range(self._index(d0), self._index(d1) + 1)]

    @property
    def opening_start(self) -> dt.date | None:
        """First day of the bill the opening balance belongs to."""
        op = self.cfg["opening"]
        return self.bill_of(dt.date.fromisoformat(op["date"]))[0] if op else None

    def opening_for(self, first: dt.date) -> dict | None:
        """Bank (Wh per period) to start this bill with instead of the calculated one, if entered."""
        return {k: v * 1000 for k, v in self.cfg["opening"]["kwh"].items()} if first == self.opening_start else None
