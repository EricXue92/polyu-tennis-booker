"""Static configuration: URLs, slot priorities, and CSS selectors.

Selectors below were discovered by running `scripts/discover_selectors.py`
against the live PolyU booking system on 2026-05-09. If the UI changes,
re-run discovery, inspect `artifacts/*.html`, and update the values here.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, time
from typing import Callable

_HOST = "https://www40.polyu.edu.hk"


@dataclass(frozen=True)
class Site:
    """One PolyU booking deployment. Staff and students use different J2EE
    context roots on the same host (`starspossfbns` vs `starspossfbstud`);
    every endpoint below hangs off `/<base_path>/secure/ui_make_book/`."""
    base_path: str

    @property
    def _prefix(self) -> str:
        return f"{_HOST}/{self.base_path}/secure/ui_make_book/"

    @property
    def login_url(self) -> str:
        return self._prefix + "make_book.do"

    @property
    def make_book_url(self) -> str:
        return self._prefix + "make_book.do"

    @property
    def make_book_submit_url(self) -> str:
        return self._prefix + "make_book_submit.do"

    @property
    def make_book_result_url(self) -> str:
        return self._prefix + "make_book_result.do"

    @property
    def timetable_url(self) -> str:
        return self._prefix + "timetable.json"

    @property
    def cancel_book_url(self) -> str:
        """"Cancel Booking" page: lists the account's upcoming bookings."""
        return f"{_HOST}/{self.base_path}/secure/ui_cncl_book/cncl_book.do"


STAFF_SITE = Site("starspossfbns")
STUDENT_SITE = Site("starspossfbstud")

# Legacy aliases (staff site). Kept for scripts/ and tests; new code should
# take a Site explicitly.
LOGIN_URL = STAFF_SITE.login_url
SUBMIT_URL = STAFF_SITE.make_book_submit_url

# --- Tennis activity HTTP-API constants (derived from artifacts/http_trace.json) ---
# These are the form-field values PolyU's booking POSTs require for the Tennis
# activity. They are stable across runs — captured from a real booking and
# unchanged for the lifetime of PolyU's current booking system. Re-confirm by
# running scripts/capture_http.py if a booking starts failing with 4xx/5xx.

TIMETABLE_URL = STAFF_SITE.timetable_url
MAKE_BOOK_URL = STAFF_SITE.make_book_url
MAKE_BOOK_SUBMIT_URL = STAFF_SITE.make_book_submit_url
MAKE_BOOK_RESULT_URL = STAFF_SITE.make_book_result_url

TENNIS_DATA_SET_ID = 18
TENNIS_ACTV_ID = 10
TENNIS_CTR_ID = 1
TENNIS_CENTER_NAME = "Shaw Sports Complex"
TENNIS_FACILITIES = {
    10: "Tennis Court No. 1",
    11: "Tennis Court No. 2",
}

# --- Weekend dual booking: staff + student on complementary hours ---
# On Saturdays and Sundays the owner wants two consecutive hours, one booked
# by each account. The accounts fire concurrently at 08:30 and cannot see each
# other's result, so overlap is prevented statically: the staff account only
# ever takes the "even" hours and the student account only the "odd" hours.
# Any pair of outcomes is non-overlapping, and every pair except
# (18:30, 21:30) is adjacent. Neither account has any weekend fallback
# outside its parity — do not "borrow" the other account's hours.
_WEEKEND_WEEKDAYS: frozenset[int] = frozenset({5, 6})  # Sat=5, Sun=6
_STAFF_WEEKEND_SLOTS: tuple[tuple[time, time], ...] = (
    (time(18, 30), time(19, 30)),
    (time(20, 30), time(21, 30)),
)
_STUDENT_WEEKEND_SLOTS: tuple[tuple[time, time], ...] = (
    (time(17, 30), time(18, 30)),
    (time(19, 30), time(20, 30)),
    (time(21, 30), time(22, 30)),
)


def slot_priority_for(target_date: date) -> tuple[tuple[time, time], ...]:
    """Staff slot rule: weekends only, even hours only; sits out weekdays.

    The owner stopped weekday staff bookings on 2026-10-08 — weekdays belong
    to the student account now.
    """
    if target_date.weekday() in _WEEKEND_WEEKDAYS:
        return _STAFF_WEEKEND_SLOTS
    return ()


# On weekdays the student account prefers 18:30-19:30 but takes any evening
# hour from 17:30 to 22:30 (owner's choice, 2026-11-04; it was 18:30 only from
# 2026-10-11). It is the only weekday account: the second student account
# (`student2`, Wed/Fri) was stopped on 2026-11-21 at the owner's request.
_STUDENT_WEEKDAY_SLOTS: tuple[tuple[time, time], ...] = (
    (time(18, 30), time(19, 30)),
    (time(17, 30), time(18, 30)),
    (time(19, 30), time(20, 30)),
    (time(20, 30), time(21, 30)),
    (time(21, 30), time(22, 30)),
)


def student_slot_priority_for(target_date: date) -> tuple[tuple[time, time], ...]:
    """Student slot rule: odd hours on weekends, the weekday ladder otherwise."""
    if target_date.weekday() in _WEEKEND_WEEKDAYS:
        return _STUDENT_WEEKEND_SLOTS
    return _STUDENT_WEEKDAY_SLOTS


@dataclass(frozen=True)
class Account:
    """A login identity plus the site it lives on and its slot rule.

    `slot_priority(target_date)` returning an empty tuple means the account
    sits this run out. `notify_result` accounts get their outcome (booked or
    not) emailed to the owner after the run — see src/notify.py.
    """
    name: str
    site: Site
    username_env: str
    password_env: str
    slot_priority: Callable[[date], tuple[tuple[time, time], ...]]
    notify_result: bool = False


STAFF_ACCOUNT = Account(
    name="staff",
    site=STAFF_SITE,
    username_env="POLYU_USERNAME",
    password_env="POLYU_PASSWORD",
    slot_priority=slot_priority_for,
)
STUDENT_ACCOUNT = Account(
    name="student",
    site=STUDENT_SITE,
    username_env="POLYU_STUDENT_USERNAME",
    password_env="POLYU_STUDENT_PASSWORD",
    slot_priority=student_slot_priority_for,
    notify_result=True,
)
# Order matters only for logging; the accounts book concurrently.
ACCOUNTS: tuple[Account, ...] = (STAFF_ACCOUNT, STUDENT_ACCOUNT)

TRIGGER_TIME_HKT = time(8, 30, 0)

# Master switch. While True, the daily run books nothing for any account and
# exits 0 (so the watchdog sees a successful run and stays quiet); a dry run
# still works. The slot rules above are untouched — resume by setting False.
#
# Paused 2026-11-22 → 2026-12-13 for the exam period (courts closed); resumed
# at the owner's request, first booking run 2026-12-14 for target 2026-12-21.
BOOKING_PAUSED = False


class _Pending:
    """Sentinel marking a selector that has not yet been filled in."""

    def __repr__(self) -> str:  # pragma: no cover - debug aid only
        return "PENDING_DISCOVERY"

    def __bool__(self) -> bool:
        return False


PENDING_DISCOVERY = _Pending()


def require(value: object, name: str) -> str:
    if isinstance(value, _Pending) or value is None:
        raise RuntimeError(
            f"Selector {name!r} is not configured. "
            f"Run scripts/discover_selectors.py and fill it into src/config.py."
        )
    assert isinstance(value, str)
    return value


@dataclass(frozen=True)
class Selectors:
    # Login form (POSS j_security_check)
    login_username: str | _Pending = 'input[name="j_username"]'
    login_password: str | _Pending = 'input[name="j_password"]'
    login_submit: str | _Pending = 'button[type="submit"][name="buttonAction"]'

SELECTORS = Selectors()
