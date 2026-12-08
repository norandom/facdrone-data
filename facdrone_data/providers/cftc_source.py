# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Marius Ciepluch
"""CFTC Commitment-of-Traders transport (R2.1, R2.3).

This module is the LIVE fetch layer for the ``cftc_cot`` family. CFTC is keyless
and *not* per-symbol: the source pulls the Legacy Futures report a full year at a
time directly from the CFTC (its yearly archive), and the contract-code → YF
symbol mapping happens INSIDE ``CftcCotNormalizer`` (``CFTC_CONTRACTS``), not here. So
``fetch`` ignores ``req.provider_symbol`` for symbol mapping and instead derives the
calendar years spanning ``req.start..req.end``, calls the injected transport once per
year, and concatenates the results into one raw frame.

The returned frame is the RAW shape ``CftcCotNormalizer`` reads: the columns of the
yearly Legacy Futures file that the normalizer consumes (``CFTC Contract Market Code``,
``As of Date in Form YYYY-MM-DD``, the
``Noncommercial``/``Commercial Positions-Long/Short (All)`` counts, ``Open Interest
(All)``, the ``% of OI`` percentages and the ``Change in Noncommercial`` deltas). The
adapter does no projection — the file already carries those columns — so a raw
frame is passed through untouched and the normalizer does the row-by-row mapping.

The network call is an injected ``CotYearFetch`` transport so the adapter is pure and
offline-testable. The live transport (``live_cftc``) GETs one yearly archive through
``policy.fetch_url`` and reads its one member with ``read_year_archive``. The module reads
the archive itself because the member's name is not fixed (see ``read_year_archive``); a
reader that opens ``annual.txt`` loses 2000 to 2002 and 2007.
"""

from __future__ import annotations

import io
import logging
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pandas as pd

from facdrone_data.providers.policy import fetch_url
from facdrone_data_types.symbols import Provider

if TYPE_CHECKING:
    from facdrone_data_types.ports import FetchRequest

log = logging.getLogger(__name__)

# (year) -> the CFTC Legacy-Futures report for that calendar year, as a frame of the yearly
# file's rows. May raise; the adapter catches per year and fails open (a bad year is skipped
# and the remaining years still load).
CotYearFetch = Callable[[int], pd.DataFrame]

# The yearly Legacy Futures archive, futures only. The site answers urllib's own User-Agent
# with a 403, so the request names a browser family.
_YEAR_ARCHIVE_URL = "https://www.cftc.gov/files/dea/history/deacot{year}.zip"
_USER_AGENT = "Mozilla/5.0 (compatible; data ingestion)"


def _years_in_range(start_year: int, end_year: int) -> list[int]:
    """The inclusive list of calendar years spanning a request window. The archive
    is a whole-year file, so any window touching a year pulls that full year (the
    upsert dedups on the natural key, as for any ``FullWindow`` family)."""
    if start_year > end_year:
        return []
    return list(range(start_year, end_year + 1))


def read_year_archive(payload: bytes) -> pd.DataFrame:
    """The report rows of one yearly archive, read in memory.

    The archive holds one text member and the CFTC does not name it the same every year:
    ``annual.txt`` in most, ``Annual.TXT`` for 2000 to 2002, ``annual_2007.txt`` for 2007.
    An archive with any other number of members is refused."""
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        (member,) = archive.namelist()
        with archive.open(member) as rows:
            frame: pd.DataFrame = pd.read_csv(rows, low_memory=False)
    return frame


def live_cftc() -> CotYearFetch:
    """The live transport (wired only at the composition root): one yearly archive, GET
    through ``policy.fetch_url`` with the CFTC row's timeout. CFTC is keyless — there is no
    API key to hold or log."""

    def _cot_year(year: int) -> pd.DataFrame:
        url = _YEAR_ARCHIVE_URL.format(year=year)
        return read_year_archive(fetch_url(Provider.CFTC, url, {"User-Agent": _USER_AGENT}))

    return _cot_year


@dataclass(frozen=True)
class CftcCotClient:
    """``MarketDataClient`` for the CFTC ``cftc_cot`` family (R2.1).

    ``fetch`` derives the calendar years covering ``req.start..req.end``, calls the
    injected per-year transport for each, and concatenates the raw Legacy-Futures
    frames — the RAW shape ``CftcCotNormalizer`` reads (the contract-code mapping and the
    per-symbol keying happen inside the normalizer, so ``req.provider_symbol`` is not
    used for mapping here). A bad year fails open (it is skipped). Any
    non-``cftc_cot`` dataset returns empty → the refresher fails open and skips it."""

    transport: CotYearFetch

    @property
    def provider(self) -> Provider:
        return Provider.CFTC

    def fetch(self, req: FetchRequest) -> pd.DataFrame:
        if req.dataset != "cftc_cot":
            return pd.DataFrame()  # CFTC serves only the COT family

        frames: list[pd.DataFrame] = []
        for year in _years_in_range(req.start.year, req.end.year):
            try:
                year_frame = self.transport(year)
            except Exception as exc:  # noqa: BLE001 — fail-open per year
                log.warning("CFTC yearly archive failed for %s: %s", year, exc)
                continue
            if not year_frame.empty:
                frames.append(year_frame)

        if not frames:
            return pd.DataFrame()
        return pd.concat(frames, ignore_index=True)

    def datasets(self) -> tuple[str, ...]:
        return ("cftc_cot",)
