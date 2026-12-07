# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Marius Ciepluch
"""Task 3.3: the orchestration-free family refresher persists via the family's typed
strategies (R2.1, R2.4, R5.3, R7.1, R7.4, R8.2)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
from typing import cast

import pandas as pd
import pytest
from sqlalchemy import Date, DateTime, Engine, Table, select

from facdrone_data.acquisition.families.cursors import (
    FullWindow,
    FullWindowFromTail,
    MinMaxRangeGapFill,
)
from facdrone_data.acquisition.families.ports import (
    FamilyPort,
    IncrementalStrategy,
    MergeStrategy,
    Normalizer,
)
from facdrone_data.acquisition.families.refresher import (
    DownloadInputs,
    DownloadReport,
    FamilyRefresher,
    ProviderOutcome,
)
from facdrone_data.acquisition.families.registry import download_families
from facdrone_data.acquisition.families.symbol_mapping import ProviderSymbols
from facdrone_data.acquisition.instrument_table import InstrumentTable
from facdrone_data.acquisition.merge import MergeReceipt, UpsertPanel
from facdrone_data.acquisition.requirement import DataCoverageReport
from facdrone_data.acquisition.schema import DAILY_PRICES
from facdrone_data.acquisition.symbol_registry import SymbolConfigError
from facdrone_data.acquisition.validation import KeepAll
from facdrone_data.cli.render import download_lines
from facdrone_data.quality.ensemble import EnsembleValidator
from facdrone_data.testing import EURUSD
from facdrone_data.testing.fakes import FakeMarketDataClient, synthetic_daily_rows
from facdrone_data_types.enums import AssetClass
from facdrone_data_types.ports import FetchRequest, ProviderAnsweredEmpty, SymbolRegistry
from facdrone_data_types.symbols import CanonicalSymbol, Provider

# The family mappers over an empty identity table: these tests inject their own mappers.
MAPPERS = ProviderSymbols(InstrumentTable(()))

_PRICE_COLS = ["symbol", "date", "open", "high", "low", "close", "volume"]
WHEAT = CanonicalSymbol(canonical_id="ZW=F", asset_class=AssetClass.COMMODITIES, profit_ccy="USD")
_NO_GAPS = DataCoverageReport((), (), (), ())


class _PricesNormalizer:
    """Trivial normalizer: project the fake's raw frame onto daily_prices columns,
    re-keyed to the canonical symbol."""

    def normalize(
        self, raw: pd.DataFrame, *, symbol: CanonicalSymbol | None, as_of: datetime
    ) -> pd.DataFrame:
        del as_of
        out = raw[_PRICE_COLS].copy()
        if symbol is not None:
            out["symbol"] = symbol.canonical_id
        return out


class _FakeRegistry:
    """Maps EURUSD→FMP 'EURUSD'; raises for any other symbol (drives R5.3)."""

    def to_provider(self, sym: CanonicalSymbol, provider: Provider) -> str:
        del provider
        if sym.canonical_id == "EURUSD":
            return "EURUSD"
        raise SymbolConfigError(f"no mapping for {sym.canonical_id!r}")

    def to_canonical(self, provider_symbol: str, provider: Provider) -> CanonicalSymbol:
        raise NotImplementedError

    def all(self) -> tuple[CanonicalSymbol, ...]:
        return (EURUSD,)

    def validate(self) -> None:
        return None


def _port() -> FamilyPort:
    return FamilyPort(
        writer="refresh_fmp_daily",
        target_table=DAILY_PRICES,
        natural_key=("symbol", "date"),
        provider=Provider.FMP,
        incremental=MinMaxRangeGapFill(),
        merge_strategy=UpsertPanel(),
        normalizer=cast(Normalizer, _PricesNormalizer()),  # structural Normalizer
        availability_column="date",
        quality_policy_default="keep_all",
        symbol_mapper=lambda _mappers, symbol: "EURUSD" if symbol == "EURUSD" else None,
    )


def _inputs(engine: Engine, universe: tuple[CanonicalSymbol, ...]) -> DownloadInputs:
    return DownloadInputs(
        universe=universe,
        families=(_port(),),
        want=(date(2024, 1, 1), date(2024, 1, 5)),
        engine=engine,
        clients={Provider.FMP: FakeMarketDataClient(provider=Provider.FMP)},
        registry=cast(SymbolRegistry, _FakeRegistry()),
        symbols=MAPPERS,
        validator=cast(EnsembleValidator, None),  # passthrough gate ignores it
        policy=KeepAll(),
        as_of=datetime(2024, 1, 6, 12, 0),
    )


def test_refresher_persists_rows_via_the_family_strategies(prices_engine: Engine) -> None:
    report = FamilyRefresher().run(_inputs(prices_engine, (EURUSD,)))
    stored = pd.read_sql(select(DAILY_PRICES).order_by(DAILY_PRICES.c.date), prices_engine)
    assert len(stored) == 5  # 2024-01-01 .. 2024-01-05 persisted
    assert set(stored["symbol"]) == {"EURUSD"}  # re-keyed to canonical
    summary = report.summaries[0]
    assert summary.writer == "refresh_fmp_daily"
    assert summary.fetched == 5 and summary.inserted == 5 and summary.updated == 0


def test_refresher_second_run_is_idempotent(prices_engine: Engine) -> None:
    FamilyRefresher().run(_inputs(prices_engine, (EURUSD,)))
    report = FamilyRefresher().run(_inputs(prices_engine, (EURUSD,)))
    # Fully covered → cursor yields no gap → no fetch, no writes (R7.1, R7.4).
    summary = report.summaries[0]
    assert summary.fetched == 0 and summary.inserted == 0 and summary.updated == 0
    assert summary.skipped == 1
    assert len(pd.read_sql(select(DAILY_PRICES), prices_engine)) == 5


@pytest.mark.parametrize("refetch", [False, True])
def test_refresher_refetch_requests_the_whole_stored_window(
    prices_engine: Engine, refetch: bool
) -> None:
    inputs = _inputs(prices_engine, (EURUSD,))
    refresher = FamilyRefresher()
    refresher.run(inputs)
    client = cast(FakeMarketDataClient, inputs.clients[Provider.FMP])
    client.calls.clear()

    summary = refresher.run(replace(inputs, refetch=refetch)).summaries[0]

    expected = [FetchRequest("EURUSD", "daily_prices", *inputs.want)] if refetch else []
    assert client.calls == expected
    assert summary.fetched == (5 if refetch else 0)
    assert summary.provider_outcome == (
        ProviderOutcome.PROVIDER_VERIFIED if refetch else ProviderOutcome.ALREADY_LANDED
    )
    assert len(pd.read_sql(select(DAILY_PRICES), prices_engine)) == 5


def test_refresher_skips_and_records_an_unmapped_symbol(prices_engine: Engine) -> None:
    report = FamilyRefresher().run(_inputs(prices_engine, (EURUSD, WHEAT)))
    by_scope = {s.scope: s for s in report.summaries}
    assert by_scope["ZW=F"].skipped == 1 and by_scope["ZW=F"].fetched == 0  # R5.3
    assert by_scope["EURUSD"].inserted == 5  # the mapped symbol still ran


def test_refresher_fails_open_on_empty_payload(prices_engine: Engine) -> None:
    inputs = _inputs(prices_engine, (EURUSD,))
    empty_client = FakeMarketDataClient(provider=Provider.FMP)
    empty_client.fetch = lambda req: pd.DataFrame(columns=_PRICE_COLS)  # type: ignore[method-assign]
    inputs = DownloadInputs(
        universe=inputs.universe,
        families=inputs.families,
        want=inputs.want,
        engine=inputs.engine,
        clients={Provider.FMP: empty_client},
        registry=inputs.registry,
        symbols=inputs.symbols,
        validator=inputs.validator,
        policy=inputs.policy,
        as_of=inputs.as_of,
    )
    report = FamilyRefresher().run(inputs)  # must not raise
    assert report.summaries[0].fetched == 0
    assert len(pd.read_sql(select(DAILY_PRICES), prices_engine)) == 0


def test_refresher_fails_open_when_a_transport_raises(prices_engine: Engine) -> None:
    """A provider/transport fault (HTTP error, missing optional SDK) must not abort
    the run — the family is recorded with nothing fetched (R2.4)."""
    inputs = _inputs(prices_engine, (EURUSD,))

    def _boom(req: object) -> pd.DataFrame:
        raise ModuleNotFoundError("No module named 'cot_reports'")

    raising = FakeMarketDataClient(provider=Provider.FMP)
    raising.fetch = _boom  # type: ignore[method-assign]
    inputs = DownloadInputs(
        universe=inputs.universe,
        families=inputs.families,
        want=inputs.want,
        engine=inputs.engine,
        clients={Provider.FMP: raising},
        registry=inputs.registry,
        symbols=inputs.symbols,
        validator=inputs.validator,
        policy=inputs.policy,
        as_of=inputs.as_of,
    )
    report = FamilyRefresher().run(inputs)  # must not raise
    assert report.summaries[0].fetched == 0
    assert len(pd.read_sql(select(DAILY_PRICES), prices_engine)) == 0


@pytest.mark.parametrize(
    ("fault", "outcome"),
    [
        (ProviderAnsweredEmpty("no rows"), ProviderOutcome.PROVIDER_EMPTY),
        (ConnectionError("down"), ProviderOutcome.PROVIDER_UNAVAILABLE),
    ],
)
def test_refresher_falls_open_on_what_a_client_raises(
    prices_engine: Engine, fault: Exception, outcome: ProviderOutcome
) -> None:
    """A client raises why no rows came back (the FMP price client: an empty answer, a
    failed request); the refresher lands nothing, runs on (R2.4) and names it: an empty
    answer is provider_empty, a failed request the outage provider_unavailable."""

    def _raise(req: object) -> pd.DataFrame:
        raise fault

    client = FakeMarketDataClient(provider=Provider.FMP)
    client.fetch = _raise  # type: ignore[method-assign]
    inputs = replace(_inputs(prices_engine, (EURUSD,)), clients={Provider.FMP: client})
    (summary,) = FamilyRefresher().run(inputs).summaries  # must not raise
    assert summary.fetched == 0 and summary.inserted == 0
    assert summary.provider_outcome is outcome
    assert len(pd.read_sql(select(DAILY_PRICES), prices_engine)) == 0


class _UnboundNormalizer:
    """A port's static normalizer that the bound one must replace."""

    def normalize(
        self, raw: pd.DataFrame, *, symbol: CanonicalSymbol | None, as_of: datetime
    ) -> pd.DataFrame:
        raise AssertionError("a port that binds its normalizer must not use the static one")


def test_a_port_binds_its_normalizer_from_the_runs_identity_table(prices_engine: Engine) -> None:
    bound: list[ProviderSymbols] = []

    def bind(symbols: ProviderSymbols) -> Normalizer:
        bound.append(symbols)
        return cast(Normalizer, _PricesNormalizer())

    port = replace(_port(), normalizer=cast(Normalizer, _UnboundNormalizer()), bind_normalizer=bind)
    inputs = replace(_inputs(prices_engine, (EURUSD,)), families=(port,))
    summary = FamilyRefresher().run(inputs).summaries[0]
    assert bound == [MAPPERS]  # once per run, with the run's mappers
    assert summary.inserted == 5


def _stored(engine: Engine, start: date, end: date) -> None:
    """EURUSD rows the panel already holds, landed through the family's own merge."""
    UpsertPanel().merge(
        engine, DAILY_PRICES, synthetic_daily_rows("EURUSD", start, end)[_PRICE_COLS]
    )


@pytest.mark.parametrize(
    ("incremental", "first_requested_day"),
    [
        (MinMaxRangeGapFill(), date(2023, 12, 11)),  # the day after the stored tail
        (FullWindowFromTail(), date(2023, 12, 10)),  # the stored tail itself, re-requested
    ],
)
def test_a_scope_behind_the_window_is_requested_from_its_own_tail(
    prices_engine: Engine, incremental: IncrementalStrategy, first_requested_day: date
) -> None:
    """The window of an unranged download starts where the price panel ends. A scope whose
    stored range ends before that start was asked for the window only, so the days between
    its tail and the window never landed and it stayed behind for good (the monthly FRED
    series, the factor returns and institutional ownership on the operator's store,
    2026-12-07). The family's cursor starts the forward request at the scope's own tail."""
    _stored(prices_engine, date(2023, 12, 1), date(2023, 12, 10))
    inputs = _inputs(prices_engine, (EURUSD,))
    inputs = replace(inputs, families=(replace(_port(), incremental=incremental),))
    client = cast(FakeMarketDataClient, inputs.clients[Provider.FMP])

    (summary,) = FamilyRefresher().run(inputs).summaries

    assert client.calls == [
        FetchRequest("EURUSD", "daily_prices", first_requested_day, inputs.want[1])
    ]
    assert summary.provider_outcome is ProviderOutcome.PROVIDER_VERIFIED
    held = pd.read_sql(select(DAILY_PRICES.c.date).order_by(DAILY_PRICES.c.date), prices_engine)
    assert len(held) == 36  # 2023-12-01 .. 2024-01-05 without a hole


def test_a_scope_without_history_is_requested_for_the_window(prices_engine: Engine) -> None:
    """Nothing stored means no tail to reach back to: the window is the request."""
    inputs = _inputs(prices_engine, (EURUSD,))
    inputs = replace(inputs, families=(replace(_port(), incremental=FullWindowFromTail()),))
    client = cast(FakeMarketDataClient, inputs.clients[Provider.FMP])

    FamilyRefresher().run(inputs)

    assert client.calls == [FetchRequest("EURUSD", "daily_prices", *inputs.want)]


def test_the_exact_window_cursor_is_not_widened_to_the_stored_tail(prices_engine: Engine) -> None:
    """``FullWindow`` is what a caller binds to request the window it names and no more:
    the consumer's daemon swaps it in for an intraday freshness request inside a decision.
    Release 1.0.1 read the tail in the refresher, for every cursor, so that request would
    have reached back to a tail months old."""
    _stored(prices_engine, date(2023, 12, 1), date(2023, 12, 10))
    inputs = _inputs(prices_engine, (EURUSD,))
    inputs = replace(inputs, families=(replace(_port(), incremental=FullWindow()),))
    client = cast(FakeMarketDataClient, inputs.clients[Provider.FMP])

    FamilyRefresher().run(inputs)

    assert client.calls == [FetchRequest("EURUSD", "daily_prices", *inputs.want)]


class _OneGap:
    """A consumer's stand-in cursor: the window, read from nothing."""

    def gaps(
        self, engine: Engine, table: Table, want: tuple[date, date], *, scope: str | None
    ) -> tuple[tuple[date, date], ...]:
        del engine, table, scope
        return (want,)


def test_the_refresher_reads_the_store_only_through_the_cursor(prices_engine: Engine) -> None:
    """The cursor is the seam for every stored read that shapes a request. A consumer that
    binds its own cursor and merge runs the refresher on an engine that is not one (the
    core's download tests do); release 1.0.1 broke six of them with a read of its own."""

    class _Kept:
        def merge(self, engine: Engine, table: Table, frame: pd.DataFrame) -> MergeReceipt:
            del engine, table
            return MergeReceipt(written=len(frame), conflicts=0, inserted=len(frame))

    port = replace(
        _port(),
        incremental=cast(IncrementalStrategy, _OneGap()),
        merge_strategy=cast(MergeStrategy, _Kept()),
    )
    inputs = replace(
        _inputs(prices_engine, (EURUSD,)), families=(port,), engine=cast(Engine, object())
    )

    (summary,) = FamilyRefresher().run(inputs).summaries

    assert summary.inserted == 5 and summary.provider_outcome is ProviderOutcome.PROVIDER_VERIFIED


def test_every_dated_full_upsert_family_starts_at_its_stored_tail() -> None:
    """The declaration is per family, so a new one can forget it: a registered family whose
    cursor returns the window as it is must have no date axis to read a tail from."""
    exact = {
        port.writer
        for port in download_families().families()
        if isinstance(port.incremental, FullWindow)
    }
    assert exact == {"upsert_etf_meta", "refresh_positions_summary"}
    for port in download_families().families():
        if isinstance(port.incremental, FullWindowFromTail):
            assert port.incremental.date_column == port.availability_column, port.writer
            column = port.target_table.c[port.incremental.date_column]
            assert isinstance(column.type, (Date, DateTime)), port.writer
            scoped = port.incremental.scope_column
            assert scoped is None or scoped in port.target_table.c, port.writer


def test_a_refetch_is_not_widened_to_the_stored_tail(prices_engine: Engine) -> None:
    """A refetch re-requests exactly the window the operator named."""
    _stored(prices_engine, date(2023, 12, 1), date(2023, 12, 10))
    inputs = replace(_inputs(prices_engine, (EURUSD,)), refetch=True)
    client = cast(FakeMarketDataClient, inputs.clients[Provider.FMP])

    FamilyRefresher().run(inputs)

    assert client.calls == [FetchRequest("EURUSD", "daily_prices", *inputs.want)]


def test_a_failed_request_is_named_in_the_summary(prices_engine: Engine) -> None:
    """A fault the refresher fails open on used to leave no trace but the outcome
    provider_unavailable, the same line an empty window printed, so a fault in this module's
    own request read as an outage. The summary carries the exception's class; an empty
    answer carries none."""

    def _raise(req: object) -> pd.DataFrame:
        raise KeyError("apikey=secret")

    client = FakeMarketDataClient(provider=Provider.FMP)
    client.fetch = _raise  # type: ignore[method-assign]
    inputs = replace(_inputs(prices_engine, (EURUSD,)), clients={Provider.FMP: client})

    (summary,) = FamilyRefresher().run(inputs).summaries

    assert summary.provider_outcome is ProviderOutcome.PROVIDER_UNAVAILABLE
    assert summary.fault == "KeyError"  # the class only: a message can carry a key
    (line, *_rest) = download_lines(DownloadReport((summary,), coverage=_NO_GAPS))
    assert line.endswith("provider_outcome=provider_unavailable cursor=- fault=KeyError")
