# Changelog

All notable changes to this module are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the module follows
[Semantic Versioning](https://semver.org/spec/v2.0.0.html) as described in
`docs/versioning.md`.

## [Unreleased]

## [1.0.4] - 2026-12-08

`facdrone-data` 1.0.4 and `facdrone-data-types` 1.0.4, released together. No schema change
and no migration. Existing `cftc_cot` rows are corrected by re-requesting the window
(`facdrone-data refetch --family cftc_cot`).

### Fixed

- `refresh_cftc_cot` keys a report row by its CFTC contract market code, not by its market
  name. The name is not stable: the yearly files pad it with a space before 2015, and copper,
  crude oil, natural gas and heating oil were renamed in February 2022. With the name map a
  request for a year before 2015 landed no row; copper and heating oil were stored from
  February 2022 only; `CL=F` held the WTI financial contract from 2019-03-26 where that
  contract was listed after the physical one; and `NG=F` held the E-mini contract from 2022
  and stopped on 2024-08-27. Each of the fifteen symbols now maps to one contract
  (`CFTC_CONTRACTS`), and a second contract on the same commodity is not folded onto the
  symbol. Verified on the yearly files 2000 to 2026: the 5,126 stored rows of the eleven
  symbols that were complete are reproduced value for value.

- `refresh_cftc_cot` reads the CFTC's yearly archive itself (`read_year_archive`), in
  memory, and no longer through `cot_reports`. That library extracts the archive into the
  working directory and opens `annual.txt`; the CFTC named the member `Annual.TXT` for 2000
  to 2002 and `annual_2007.txt` for 2007, so those four years failed, were skipped, and the
  extracted files stayed in the working directory. The request now carries the CFTC row's
  timeout of 30 seconds, where the library's request carried none.

### Removed

- `CFTC_MAP` and `cftc_market_to_yf` in `facdrone_data.acquisition.families.symbol_mapping`,
  replaced by `CFTC_CONTRACTS` and `cftc_contract_to_yf`. No document named them.
- The dependency on `cot-reports`.

## [1.0.3] - 2026-12-07

`facdrone-data` 1.0.3 and `facdrone-data-types` 1.0.3, released together. No schema change
and no migration.

### Fixed

- `refresh_etf_holdings` lands rows again. The family iterated the instrument universe,
  which holds no fund, so every scope was requested and none landed; `fmp_etf_holdings`
  stopped at 2026-05-29. It now iterates fourteen declared funds (`ETF_HOLDINGS_FUNDS`: the
  eleven Select Sector SPDR funds, COPX, GDX and USO, the set the table held), the fetch
  stamps the fund's ticker on each row and the normalizer reads it when the scope is no
  instrument.

## [1.0.2] - 2026-12-07

`facdrone-data` 1.0.2 and `facdrone-data-types` 1.0.2, released together. It supersedes
1.0.1, which no consumer should pin. No schema change and no migration.

### Fixed

- The stored tail is read by the family's cursor, not by the refresher. Release 1.0.1 read
  it in the refresher for every cursor, with two faults. A caller that binds `FullWindow` to
  request exactly the window it names (a consumer's intraday freshness request) had that
  window started at a tail that could be months old. And a consumer that binds its own
  cursor and merge could no longer run the refresher without a database. The cursors that
  already read a stored tail start their forward request there; the dated full-upsert
  families declare the new `FullWindowFromTail`; `FullWindow` is the exact window again.

### Removed

- `facdrone_data.acquisition.families.cursors.stored_tail`, added in 1.0.1 for the
  refresher's read and named in no document.

## [1.0.1] - 2026-12-07

`facdrone-data` 1.0.1 and `facdrone-data-types` 1.0.1, released together (`facdrone-data`
requires `facdrone-data-types==1.0.1`). The types package is unchanged; its version moves
with the module's. No schema change and no migration.

### Fixed

- A download no longer leaves a family behind the price panel. The window of an unranged
  download starts where `daily_prices` ends, and every cursor but the yfinance one started
  its forward request no earlier than that, so a scope whose stored range ended before the
  window (a monthly FRED series, the factor returns, the ETF holdings, one order-flow
  symbol) was asked for the last week only and never caught up. The forward request now
  starts at the scope's own stored tail. A refetch still requests exactly its window.
- A request that raised is named on the scope's summary line (`fault=<exception class>`).
  It printed `provider_outcome=provider_unavailable` alone, the same line as a window the
  provider had no rows for, so a fault in this module's request read as an outage.

## [1.0.0] - 2026-10-28

The first release: `facdrone-data` 1.0.0 and `facdrone-data-types` 1.0.0, released together
(`facdrone-data` requires `facdrone-data-types==1.0.0`). The wheels and sdists are attached to
the release; nothing is published to a package index.

### Added

- `facdrone-data` command line with `download`, `refetch`, `update`, `quality` and `status`.
- A module configuration file naming the universe, the identity files and the default
  family selector, with an example in `examples/`.
- Credential sources (environment or one named file), the database address from `--dsn` or
  `FACDRONE_DATA_DSN`, and redaction of keys from logs and error text.
- Optional extras: `kedro`, `fmp` and `dukascopy`. A family whose extra is missing is
  reported as unavailable and the download continues.
- Apache-2.0 `LICENSE`, `NOTICE` and the licence header on every Python file, checked by
  `tools/check_headers.py`.
- README, point-in-time rules, a guide to adding a family, credentials and versioning
  documents.
- The module's own migration chain (`facdrone_data/migrations`, revision `fd0001_baseline`,
  its version in `facdrone_data_alembic_version`) and `facdrone-data db upgrade|current|check|stamp`;
  a database that already holds the tables is adopted with `db check` then `db stamp`.
- A pytest plugin with an embedded PostgreSQL per test process (`facdrone_data.testing`, extra
  `testing`).
- The instrument tables key on `venue_symbol`, the venue's symbol for the instrument.
- One provider policy table (`facdrone_data.providers.policy`): every adapter reads its
  timeout and retries from it.
- The FX types live in `facdrone_data_types.fx`; `facdrone_data.fx` re-exports them.
- `InstrumentTable.without_intraday()` names the rows declared `intraday: unavailable`, so a
  reader can leave them out of its intraday scope. The field was documentation only before;
  a value other than `fmp` or `unavailable` is refused at the file boundary.
- An identity row may declare `intraday_zone`, the IANA zone its intraday bars are stamped
  in (the canonical key only; refused on a row declared `intraday: unavailable`).
  `InstrumentTable.intraday_zone()` returns it, or the provider's declared zone for a row
  without one; `InstrumentTable.intraday_zones()` builds the `IntradayZones` resolver. The
  shipped `cfd.yml` declares the nine non-US cash indices (London, Berlin, Amsterdam, Paris,
  Madrid, Tokyo, Hong Kong, Sydney).
- The FMP client tells an empty answer from a failure: `fmp_records` returns `[]` only when
  FMP answered with no records and raises `FmpRequestError` on a transport or HTTP fault;
  the price client raises `ProviderAnsweredEmpty` (`facdrone_data_types.ports`) when every
  request was answered empty. A failed intraday window no longer discards the other
  windows' bars.

### Changed

- `intraday_timestamp` and `intraday_or_skip` take the zone the stamp was written in
  instead of a provider; `provider_zone(provider)` reads a provider's declared default.
- The live provider clients are split by concern (routing client, the FMP families, the
  factor-return clients); the providers, their order, routes and keys are unchanged.

### Fixed

- An empty provider answer is `provider_empty`, not a provider outage: when every requested
  gap was answered empty, the refresher records `ProviderOutcome.PROVIDER_EMPTY` and
  `AcquisitionOutcome.failed` does not count it, so a closed market no longer fails a
  scheduled refresh. Any failed gap still reads `provider_unavailable`.
- Intraday completeness is judged in each symbol's own zone. A bar stamped in Frankfurt or
  Sydney time was read as New York time and looked unfinished for hours after it closed.
  Stored openings are unchanged.
- A family without a date axis lands with no cursor; the refresh no longer stops on a
  symbol-keyed family such as `etf_meta`.

### Not yet present

- The generated schema reference and entity-relationship documents for the module's tables.
