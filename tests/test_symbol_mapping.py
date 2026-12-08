# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Marius Ciepluch
"""Task 3.5: provider symbol mapping (R5.1, R5.2, R5.3).

The FMP and Dukascopy maps are ported verbatim. The CFTC map is keyed by contract market
code; the ported map was keyed by market name, which the CFTC changes."""

from __future__ import annotations

import pytest

from facdrone_data.acquisition.families.symbol_mapping import (
    CFTC_CONTRACTS,
    cftc_contract_to_yf,
    has_cot,
    to_duka,
    to_fmp,
    to_fmp_price,
)
from facdrone_data.acquisition.instrument_table import InstrumentTable
from facdrone_data_types.enums import AssetClass
from futures_support import IDENTITY_PATHS

SHIPPED = InstrumentTable(IDENTITY_PATHS)


@pytest.mark.parametrize(
    ("symbol", "expected"),
    [
        ("EURUSD", "EURUSD"),  # facdrone canonical forex IS a Dukascopy name
        ("XAUUSD", "XAUUSD"),  # canonical gold spot maps directly
        ("GC=F", "XAUUSD"),  # gold future → Dukascopy metal (on the tick feed)
        ("ZW=F", None),  # wheat maps to WHTUSD but that is NOT on the tick feed → skip
        ("EURUSD=X", "EURUSD"),  # YF forex suffix form
        ("AAPL", None),  # equity: not on the tick feed → skip
        ("UNKNOWN", None),
    ],
)
def test_to_duka_mapping(symbol: str, expected: str | None) -> None:
    assert to_duka(symbol) == expected


@pytest.mark.parametrize(
    ("yf", "expected"),
    [
        ("GC=F", "GCUSD"),  # gold: explicit table
        ("KC=F", "KCUSX"),  # coffee: USX suffix
        ("EURUSD=X", "EURUSD"),  # forex strip
        ("BTC-USD", "BTCUSD"),  # crypto dash drop
        ("^GDAXI", "^GDAXI"),  # index identity
        ("AAPL", "AAPL"),  # equity identity
        ("DX-Y.NYB", "DX-Y.NYB"),  # dollar index passthrough
    ],
)
def test_to_fmp_price_mapping(yf: str, expected: str) -> None:
    assert to_fmp_price(yf, SHIPPED) == expected


def test_to_fmp_price_returns_none_for_wheat() -> None:
    assert to_fmp_price("ZW=F", SHIPPED) is None  # routes to the yfinance fallback (D8)


@pytest.mark.parametrize(
    ("yf", "expected"),
    [("GC=F", "GC"), ("CL=F", "CL"), ("ZW=F", "ZW"), ("ALV.DE", "ALV.DE"), ("UNKNOWN", "UNKNOWN")],
)
def test_to_fmp_fundamentals_cot_mapping(yf: str, expected: str) -> None:
    assert to_fmp(yf) == expected


def test_has_cot_is_true_only_for_commodities_in_the_table() -> None:
    assert has_cot("GC=F", AssetClass.COMMODITIES) is True
    assert has_cot("GC=F", AssetClass.INDICES) is False  # right symbol, wrong class
    assert has_cot("AAPL", AssetClass.COMMODITIES) is False  # not in the table


def test_cftc_map_names_one_contract_per_symbol() -> None:
    # Fifteen symbols, fifteen contracts: no second contract folds onto a symbol (R5.2).
    assert len(CFTC_CONTRACTS) == len(set(CFTC_CONTRACTS.values())) == 15
    assert all(has_cot(symbol, AssetClass.COMMODITIES) for symbol in CFTC_CONTRACTS.values())
    assert cftc_contract_to_yf("067651") == "CL=F"  # crude oil, light sweet, NYMEX
    assert cftc_contract_to_yf("06765A") is None  # WTI financial: another market
    assert cftc_contract_to_yf("023651") == "NG=F"  # natural gas, NYMEX
    assert cftc_contract_to_yf("023655") is None  # E-mini natural gas: another market


@pytest.mark.parametrize("printed", ["085692", "085692 ", 85692, 85692.0])
def test_cftc_contract_code_is_read_as_the_cftc_prints_it(printed: object) -> None:
    # Padded in the yearly files before 2015; zero-filled again when parsed as a number.
    assert cftc_contract_to_yf(printed) == "HG=F"


@pytest.mark.parametrize("unmapped", ["054642", "", None, float("nan")])
def test_cftc_unmapped_contract_returns_none_for_skip(unmapped: object) -> None:
    assert cftc_contract_to_yf(unmapped) is None  # lean hogs, or no code at all (R5.3)
