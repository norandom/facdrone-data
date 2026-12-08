# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Marius Ciepluch
"""CFTC COT transport (R2.1, R2.3).

Proves payload -> fetch -> normalize end-to-end with NO network: a RECORDED
Legacy-Futures frame of the yearly file is fed through an INJECTED per-year
transport, ``CftcCotClient.fetch`` derives the years covering the request window and
concatenates the per-year frames into the RAW shape ``CftcCotNormalizer`` reads, and
the REAL normalizer is then run over that frame and asserted to yield exactly the
``cftc_cot`` table columns (with the unmapped market dropped and the nets derived).

The rows named "recorded" below carry the values the CFTC published in its yearly Legacy
Futures files for that contract and report date.
"""

from __future__ import annotations

import io
import zipfile
from datetime import date, datetime
from unittest.mock import patch

import pandas as pd
import pytest

from facdrone_data.acquisition.families.normalizers.cftc import CftcCotNormalizer
from facdrone_data.acquisition.schema import CFTC_COT
from facdrone_data.providers.cftc_source import (
    CftcCotClient,
    CotYearFetch,
    live_cftc,
    read_year_archive,
)
from facdrone_data_types.ports import FetchRequest, MarketDataClient
from facdrone_data_types.symbols import Provider

_REQ = FetchRequest(
    provider_symbol="GC=F",  # keyless family: not used for mapping (fold is internal)
    dataset="cftc_cot",
    start=date(2023, 6, 1),
    end=date(2024, 2, 1),
)
_TABLE_COLUMNS = [c.name for c in CFTC_COT.columns]


def _cot_row(
    contract: object, market: str, as_of: str, *, counts: tuple[int, int, int, int, int]
) -> dict[str, object]:
    """One Legacy-Futures record carrying the columns the normalizer reads, and the name.

    ``counts`` is ``(noncomm_long, noncomm_short, comm_long, comm_short, open_interest)``."""
    ncl, ncs, cl, cs, oi = counts
    return {
        "Market and Exchange Names": market,
        "CFTC Contract Market Code": contract,
        "As of Date in Form YYYY-MM-DD": as_of,
        "Open Interest (All)": oi,
        "Noncommercial Positions-Long (All)": ncl,
        "Noncommercial Positions-Short (All)": ncs,
        "Commercial Positions-Long (All)": cl,
        "Commercial Positions-Short (All)": cs,
        "% of OI-Noncommercial-Long (All)": round(100.0 * ncl / oi, 1),
        "% of OI-Noncommercial-Short (All)": round(100.0 * ncs / oi, 1),
        "Change in Noncommercial-Long (All)": 10,
        "Change in Noncommercial-Short (All)": -5,
    }


def _recorded_year(year: int) -> pd.DataFrame:
    """A recorded yearly frame for one calendar year: one mapped GOLD row plus
    one UNMAPPED market the normalizer must skip (R5.2)."""
    return pd.DataFrame(
        [
            _cot_row(
                "088691",
                "GOLD - COMMODITY EXCHANGE INC.",
                f"{year}-07-04",
                counts=(200_000, 120_000, 90_000, 160_000, 500_000),
            ),
            _cot_row(
                "054642",  # not in CFTC_CONTRACTS → skipped
                "LEAN HOGS - CHICAGO MERCANTILE EXCHANGE",
                f"{year}-07-04",
                counts=(1_000, 2_000, 3_000, 4_000, 10_000),
            ),
        ]
    )


def _fixed_transport() -> CotYearFetch:
    def _t(year: int) -> pd.DataFrame:
        return _recorded_year(year)

    return _t


def test_client_conforms_to_the_market_data_client_port() -> None:
    client = CftcCotClient(transport=_fixed_transport())
    assert isinstance(client, MarketDataClient)
    assert client.provider is Provider.CFTC
    assert client.datasets() == ("cftc_cot",)


def test_fetch_spans_the_request_years_and_concatenates() -> None:
    captured: list[int] = []

    def _t(year: int) -> pd.DataFrame:
        captured.append(year)
        return _recorded_year(year)

    client = CftcCotClient(transport=_t)
    raw = client.fetch(_REQ)

    # The window 2023-06 .. 2024-02 touches two calendar years; both are pulled whole.
    assert captured == [2023, 2024]
    # Raw is the untouched yearly-file shape: both markets, both years, no projection.
    assert len(raw) == 4
    assert "CFTC Contract Market Code" in raw.columns
    assert "As of Date in Form YYYY-MM-DD" in raw.columns


def test_recorded_payload_maps_through_the_real_normalizer_to_cftc_cot() -> None:
    """payload -> fetch -> REAL normalize -> exactly the cftc_cot columns."""
    client = CftcCotClient(transport=_fixed_transport())
    raw = client.fetch(_REQ)

    out = CftcCotNormalizer().normalize(raw, symbol=None, as_of=datetime(2024, 3, 1, 12, 0))

    assert list(out.columns) == _TABLE_COLUMNS
    # Two years, one MAPPED gold row each; the unmapped market is skipped (R5.2).
    assert len(out) == 2
    assert set(out["symbol"]) == {"GC=F"}  # mapped by contract code, keyless family
    assert sorted(out["date"]) == [date(2023, 7, 4), date(2024, 7, 4)]
    row = out.iloc[0]
    assert row["open_interest"] == 500_000
    assert row["noncomm_net"] == 200_000 - 120_000  # zero-fill-before-subtract
    assert row["comm_net"] == 90_000 - 160_000


def test_unmapped_and_bad_numerics_zero_fill_through_the_normalizer() -> None:
    """A row whose numeric fields are garbage zero-fills, and an unmapped market is
    dropped — proving the recorded payload threads the normalizer's quirks."""

    def _t(year: int) -> pd.DataFrame:
        del year
        return pd.DataFrame(
            [
                {
                    "Market and Exchange Names": "SILVER - COMMODITY EXCHANGE INC.",
                    "CFTC Contract Market Code": "084691",
                    "As of Date in Form YYYY-MM-DD": "2024-01-09",
                    "Open Interest (All)": "n/a",  # bad → 0
                    "Noncommercial Positions-Long (All)": "",  # bad → 0
                    "Noncommercial Positions-Short (All)": 5,
                    "Commercial Positions-Long (All)": 7,
                    "Commercial Positions-Short (All)": 3,
                    "% of OI-Noncommercial-Long (All)": "bad",  # bad → 0.0
                    "% of OI-Noncommercial-Short (All)": 1.5,
                    "Change in Noncommercial-Long (All)": 2,
                    "Change in Noncommercial-Short (All)": 1,
                },
            ]
        )

    client = CftcCotClient(transport=_t)
    req = FetchRequest("SI=F", "cftc_cot", date(2024, 1, 1), date(2024, 1, 31))
    out = CftcCotNormalizer().normalize(
        client.fetch(req), symbol=None, as_of=datetime(2024, 2, 1, 12, 0)
    )

    assert list(out.columns) == _TABLE_COLUMNS
    assert len(out) == 1
    row = out.iloc[0]
    assert row["symbol"] == "SI=F"
    assert row["open_interest"] == 0  # zero-filled
    assert row["noncomm_long"] == 0  # zero-filled
    assert row["noncomm_net"] == 0 - 5  # zero-fill-before-subtract
    assert row["pct_noncomm_long"] == 0.0  # zero-filled float


def _normalized(rows: list[dict[str, object]]) -> pd.DataFrame:
    return CftcCotNormalizer().normalize(
        pd.DataFrame(rows), symbol=None, as_of=datetime(2024, 2, 1, 12, 0)
    )


def test_a_second_contract_on_the_same_commodity_is_not_the_symbol() -> None:
    """Recorded 2024-01-09: the WTI financial contract is listed after the physical one. It
    is a different market with its own code; the symbol keeps the contract it trades."""
    out = _normalized(
        [
            _cot_row(
                "067651",
                "WTI-PHYSICAL - NEW YORK MERCANTILE EXCHANGE",
                "2024-01-09",
                counts=(330_308, 160_626, 640_427, 825_054, 1_598_167),
            ),
            _cot_row(
                "06765A",
                "WTI FINANCIAL CRUDE OIL - NEW YORK MERCANTILE EXCHANGE",
                "2024-01-09",
                counts=(49_143, 14_604, 51_337, 70_272, 127_095),
            ),
        ]
    )

    assert list(out.columns) == _TABLE_COLUMNS
    assert len(out) == 1
    row = out.iloc[0]
    assert (row["symbol"], row["date"]) == ("CL=F", date(2024, 1, 9))
    assert row["open_interest"] == 1_598_167
    assert row["noncomm_net"] == 330_308 - 160_626


def test_a_renamed_market_stays_one_series() -> None:
    """Recorded copper: the padded name and code of the files before 2015, the last week
    under the old name and the first under the new one (February 2022) are one contract."""
    out = _normalized(
        [
            _cot_row(
                "085692 ",
                "COPPER-GRADE #1 - COMMODITY EXCHANGE INC. ",
                "2014-12-30",
                counts=(44_538, 79_591, 92_094, 45_609, 159_107),
            ),
            _cot_row(
                "085692",
                "COPPER-GRADE #1 - COMMODITY EXCHANGE INC.",
                "2022-02-01",
                counts=(68_984, 52_829, 84_446, 105_499, 198_437),
            ),
            _cot_row(
                "085692",
                "COPPER- #1 - COMMODITY EXCHANGE INC.",
                "2022-02-08",
                counts=(74_302, 55_447, 83_203, 108_726, 201_860),
            ),
        ]
    )

    assert set(out["symbol"]) == {"HG=F"}
    assert sorted(out["date"]) == [date(2014, 12, 30), date(2022, 2, 1), date(2022, 2, 8)]
    assert sorted(out["open_interest"]) == [159_107, 198_437, 201_860]


def test_a_misspelled_market_name_does_not_lose_the_week() -> None:
    """Recorded 2022-02-08: the CFTC printed heating oil as "NY HARBOR USLD" for one week."""
    out = _normalized(
        [
            _cot_row(
                "022651",
                "NY HARBOR USLD - NEW YORK MERCANTILE EXCHANGE",
                "2022-02-08",
                counts=(59_340, 52_885, 177_626, 210_060, 349_618),
            )
        ]
    )

    assert [(r.symbol, r.date, r.open_interest) for r in out.itertuples()] == [
        ("HO=F", date(2022, 2, 8), 349_618)
    ]


def test_a_contract_code_parsed_as_a_number_still_maps() -> None:
    """A frame whose code column held digits only loses the leading zero when parsed."""
    out = _normalized(
        [
            _cot_row(
                88691,
                "GOLD - COMMODITY EXCHANGE INC.",
                "2024-01-09",
                counts=(200_000, 120_000, 90_000, 160_000, 500_000),
            ),
            _cot_row(
                2602.0,
                "CORN - CHICAGO BOARD OF TRADE",
                "2024-01-09",
                counts=(300_000, 250_000, 600_000, 620_000, 1_400_000),
            ),
        ]
    )

    assert sorted(out["symbol"]) == ["GC=F", "ZC=F"]


def test_a_repeated_report_dedups_to_one_natural_key_keep_last() -> None:
    """A frame that repeats a contract's report must not survive as duplicate (symbol, date)
    rows: that would crash upsert_panel's single VALUES batch with a Postgres cardinality
    error. Dedup keep="last" (row-by-row last-write-wins)."""
    out = _normalized(
        [
            _cot_row(
                "067651",
                "WTI-PHYSICAL - NEW YORK MERCANTILE EXCHANGE",
                "2024-01-09",
                counts=(200_000, 100_000, 80_000, 150_000, 400_000),
            ),
            _cot_row(
                "067651",
                "WTI-PHYSICAL - NEW YORK MERCANTILE EXCHANGE",
                "2024-01-09",
                counts=(11_000, 22_000, 33_000, 44_000, 99_000),
            ),
        ]
    )

    assert len(out) == 1  # collapsed to a single (CL=F, 2024-01-09) row
    row = out.iloc[0]
    assert (row["symbol"], row["date"]) == ("CL=F", date(2024, 1, 9))
    assert row["open_interest"] == 99_000  # keep="last"
    assert row["noncomm_net"] == 11_000 - 22_000


def test_non_cftc_dataset_returns_empty_fail_open() -> None:
    client = CftcCotClient(transport=_fixed_transport())
    other = FetchRequest("GC=F", "daily_prices", date(2024, 1, 1), date(2024, 1, 4))
    assert client.fetch(other).empty


def test_fetch_fails_open_on_transport_error_per_year() -> None:
    """A year whose fetch raises is skipped; surviving years still flow through."""

    def _t(year: int) -> pd.DataFrame:
        if year == 2023:
            raise ConnectionError("network down")
        return _recorded_year(year)

    client = CftcCotClient(transport=_t)
    raw = client.fetch(_REQ)  # 2023 raises, 2024 survives
    assert len(raw) == 2  # only the 2024 frame's two rows
    assert raw["As of Date in Form YYYY-MM-DD"].str.startswith("2024").all()


def test_all_years_failing_yields_an_empty_fetch_that_still_normalizes() -> None:
    def _boom(year: int) -> pd.DataFrame:
        del year
        raise ConnectionError("network down")

    client = CftcCotClient(transport=_boom)
    raw = client.fetch(_REQ)
    assert raw.empty
    # The empty raw still threads through the normalizer to the table columns.
    out = CftcCotNormalizer().normalize(raw, symbol=None, as_of=datetime(2024, 3, 1, 12, 0))
    assert list(out.columns) == _TABLE_COLUMNS
    assert out.empty


def _archive(members: dict[str, pd.DataFrame]) -> bytes:
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        for name, frame in members.items():
            archive.writestr(name, frame.to_csv(index=False))
    return payload.getvalue()


@pytest.mark.parametrize("member", ["annual.txt", "Annual.TXT", "annual_2007.txt"])
def test_a_yearly_archive_is_read_whatever_its_member_is_named(member: str) -> None:
    """The CFTC named the member ``Annual.TXT`` for 2000 to 2002 and ``annual_2007.txt`` for
    2007; a reader that opens ``annual.txt`` loses those four years."""
    frame = read_year_archive(_archive({member: _recorded_year(2007)}))

    assert len(frame) == 2
    assert list(frame["As of Date in Form YYYY-MM-DD"]) == ["2007-07-04", "2007-07-04"]
    out = CftcCotNormalizer().normalize(frame, symbol=None, as_of=datetime(2024, 3, 1, 12, 0))
    assert [(r.symbol, r.date) for r in out.itertuples()] == [("GC=F", date(2007, 7, 4))]


def test_a_yearly_archive_with_more_than_one_member_is_refused() -> None:
    two = _archive({"annual.txt": _recorded_year(2007), "other.txt": _recorded_year(2008)})
    with pytest.raises(ValueError, match="too many values"):
        read_year_archive(two)


def test_the_live_transport_requests_the_years_archive_and_writes_no_file() -> None:
    """One GET per year for the CFTC's futures-only archive; the site refuses urllib's own
    User-Agent, so the request names another. Nothing is extracted to disk."""
    with patch("facdrone_data.providers.cftc_source.fetch_url") as fetched:
        fetched.return_value = _archive({"annual_2007.txt": _recorded_year(2007)})
        frame = live_cftc()(2007)

    provider, url, headers = fetched.call_args.args
    assert provider is Provider.CFTC
    assert url == "https://www.cftc.gov/files/dea/history/deacot2007.zip"
    assert "urllib" not in headers["User-Agent"].lower()
    assert len(frame) == 2
