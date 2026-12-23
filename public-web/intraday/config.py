"""Research settings shared by profiles, discovery and backtests.

The final holdout (the last six months before the plan was fixed) is never used to choose anything:
profiles, pattern studies and strategy selection read only sessions before HOLDOUT_START."""

from __future__ import annotations

import datetime as _dt

RESEARCH_START = _dt.date(2022, 1, 3)
HOLDOUT_START = _dt.date(2026, 6, 22)
LAST_ENTRY = _dt.time(14, 30)      # no new intraday entries after this bar starts
FLAT_BY = _dt.time(15, 10)         # every position is closed at the open of this bar (closing auction from Aug 2026)
FIRST_ENTRY = _dt.time(9, 30)      # after the 15-minute opening range
Z90 = 1.645
