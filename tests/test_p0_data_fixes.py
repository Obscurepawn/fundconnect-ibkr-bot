"""Unit tests for P0 US fundamentals refresh hardening and SEC zero-lag PIT guard."""

from __future__ import annotations

import warnings
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

from fundconnect_bot.config import ALL_US_SYMBOLS, US_EQUITY_STOCKS
from fundconnect_bot.data.calendars import (
    UNVERIFIED_SEC_LAG_DAYS,
    parse_sec_available_utc,
)
from fundconnect_bot.data.indexone import (
    US_FUNDAMENTALS_BATCH_SIZE,
    refresh_us_indexone_data,
    summarize_us_fundamentals_freshness,
)


def _make_ref_rows() -> list[dict[str, Any]]:
    return [
        {
            "id": f"BBG{idx:09d}",
            "symbol": sym,
            "name": sym,
            "cik": f"{idx + 1:010d}",
            "figi_composite": f"BBG{idx:09d}",
            "mic": "XNAS",
            "currency": "USD",
            "sector": "Technology",
            "industry": "Software",
            "security_type": "Common Stock",
            "is_etf": sym not in US_EQUITY_STOCKS,
            "primary_listing": True,
            "listed_at": "2010-01-01",
            "delisted_at": None,
        }
        for idx, sym in enumerate(ALL_US_SYMBOLS)
    ]


def _make_fin_row(
    qid: str,
    sym: str,
    *,
    rep_date: str,
    fy: str,
    period: str,
    filing_date: str,
    accepted_date: str,
    revenue: float = 1_000_000.0,
) -> dict[str, Any]:
    return {
        "id": qid,
        "symbol": sym,
        "date": rep_date,
        "fiscalYear": fy,
        "period": period,
        "reportedCurrency": "USD",
        "cik": "0001045810",
        "filingDate": filing_date,
        "acceptedDate": accepted_date,
        "revenue": revenue,
        "grossProfit": revenue * 0.6,
        "operatingIncome": revenue * 0.3,
        "netIncome": revenue * 0.25,
        "totalAssets": revenue * 4.0,
        "totalStockholdersEquity": revenue * 2.0,
        "operatingCashFlow": revenue * 0.35,
        "freeCashFlow": revenue * 0.30,
    }


class _FakeIndexOneClient:
    """Deterministic mock IndexOneClient simulating server-side filters and truncation modes."""

    def __init__(
        self,
        *,
        fin_by_sym: Mapping[str, list[dict[str, Any]]] | None = None,
        drop_fy2027_when_lte: bool = False,
        drop_last_sym_when_batched: bool = False,
        drop_fy2027_syms_when_batched: set[str] | None = None,
        batch_row_cap: int | None = None,
        duplicate_rows: bool = False,
    ) -> None:
        self._ref_rows = _make_ref_rows()
        self.sym_to_qid = {str(r["symbol"]): str(r["id"]) for r in self._ref_rows}
        self.qid_to_sym = {qid: sym for sym, qid in self.sym_to_qid.items()}
        self._drop_fy2027_when_lte = drop_fy2027_when_lte
        self._drop_last_sym_when_batched = drop_last_sym_when_batched
        self._drop_fy2027_syms_when_batched = drop_fy2027_syms_when_batched or set()
        self._batch_row_cap = batch_row_cap
        self._duplicate_rows = duplicate_rows
        self.calls: list[tuple[str, dict[str, Any]]] = []

        self._fin_by_sym: dict[str, list[dict[str, Any]]] = {}
        for sym in US_EQUITY_STOCKS:
            qid = self.sym_to_qid[sym]
            if fin_by_sym is not None and sym in fin_by_sym:
                self._fin_by_sym[sym] = list(fin_by_sym[sym])
            elif sym in {"NVDA.US", "CRM.US", "TJX.US", "WMT.US"}:
                self._fin_by_sym[sym] = [
                    _make_fin_row(
                        qid,
                        sym,
                        rep_date="2026-01-25",
                        fy="2026",
                        period="Q4",
                        filing_date="2026-02-25",
                        accepted_date="2026-02-25 16:40:00",
                    ),
                    _make_fin_row(
                        qid,
                        sym,
                        rep_date="2026-04-26",
                        fy="2027",
                        period="Q1",
                        filing_date="2026-05-20",
                        accepted_date="2026-05-20 16:35:00",
                    ),
                    _make_fin_row(
                        qid,
                        sym,
                        rep_date="2026-07-26",
                        fy="2027",
                        period="Q2",
                        filing_date="2026-08-26",
                        accepted_date="2026-08-26 16:36:00",
                    ),
                    _make_fin_row(
                        qid,
                        sym,
                        rep_date="2026-10-25",
                        fy="2027",
                        period="Q3",
                        filing_date="2026-11-17",
                        accepted_date="2026-11-17 16:20:51",
                    ),
                ]
            elif sym == "MSFT.US":
                self._fin_by_sym[sym] = [
                    _make_fin_row(
                        qid,
                        sym,
                        rep_date="2026-06-30",
                        fy="2026",
                        period="Q4",
                        filing_date="2026-07-29",
                        accepted_date="2026-07-29 16:08:01",
                    ),
                    _make_fin_row(
                        qid,
                        sym,
                        rep_date="2026-09-30",
                        fy="2027",
                        period="Q1",
                        filing_date="2026-10-28",
                        accepted_date="2026-10-28 16:07:39",
                    ),
                ]
            else:
                self._fin_by_sym[sym] = [
                    _make_fin_row(
                        qid,
                        sym,
                        rep_date="2026-09-30",
                        fy="2026",
                        period="Q3",
                        filing_date="2026-11-02",
                        accepted_date="2026-11-02 16:10:00",
                    ),
                ]

    def execute(
        self,
        operation: str,
        *,
        params: Mapping[str, Any],
        fields: Sequence[str],
    ) -> list[dict[str, Any]]:
        del fields
        self.calls.append((operation, dict(params)))
        if operation == "core_securities_reference":
            return list(self._ref_rows)
        if operation == "i1_core_eod":
            filters = params["filters"]
            batch = next(f["value"] for f in filters if f["field"] == "id")
            return [
                {
                    "id": qid,
                    "date": "2026-12-04",
                    "open": 100.0,
                    "high": 101.0,
                    "low": 99.0,
                    "close": 100.5,
                    "volume": 1_000_000.0,
                    "adjClose": 100.5,
                    "splitAdjClose": 100.5,
                    "marketCap": 1e11,
                }
                for qid in batch
            ]
        if operation == "i1_core_fundamentals":
            filters = list(params["filters"])
            batch = list(next(f["value"] for f in filters if f["field"] == "id"))
            has_lte = any(f["field"] == "date" and f["operator"] == "lte" for f in filters)
            gte_val = next(
                (str(f["value"]) for f in filters if f["field"] == "date" and f["operator"] == "gte"),
                None,
            )
            lte_val = next(
                (str(f["value"]) for f in filters if f["field"] == "date" and f["operator"] == "lte"),
                None,
            )
            effective_batch = (
                batch[:-1] if self._drop_last_sym_when_batched and len(batch) > 1 else batch
            )
            out: list[dict[str, Any]] = []
            for qid in effective_batch:
                sym = self.qid_to_sym[qid]
                for row in self._fin_by_sym.get(sym, ()):
                    rd = str(row["date"])[:10]
                    if gte_val is not None and rd < gte_val:
                        continue
                    if lte_val is not None and rd > lte_val:
                        continue
                    if self._drop_fy2027_when_lte and has_lte and int(row["fiscalYear"]) >= 2027:
                        continue
                    if (
                        len(batch) > 1
                        and sym in self._drop_fy2027_syms_when_batched
                        and int(row["fiscalYear"]) >= 2027
                    ):
                        continue
                    out.append(dict(row))
                    if self._duplicate_rows:
                        out.append(dict(row))
            if self._batch_row_cap is not None and len(batch) > 1:
                return out[: self._batch_row_cap]
            return out
        raise AssertionError(f"Unexpected operation: {operation}")


# ---------------------------------------------------------------------------
# 1. SEC zero/negative-lag +60d guard (`calendars.py::parse_sec_available_utc`)
# ---------------------------------------------------------------------------
def test_parse_sec_available_utc_zero_and_negative_lag_baseline_rows() -> None:
    assert UNVERIFIED_SEC_LAG_DAYS == 60

    # Baseline AVGO.US FY2022Q3: filingDate == report_date (2022-07-31 + 60d = Thu 2022-09-29 -> Fri 2022-09-30 EDT open)
    avgo_avail, avgo_rep, avgo_acc = parse_sec_available_utc(
        {
            "mapped_symbol": "AVGO.US",
            "date": "2022-07-31",
            "filingDate": "2022-07-31",
            "acceptedDate": "2022-07-31 00:00:00",
        }
    )
    assert avgo_rep == date(2022, 7, 31)
    assert avgo_acc == datetime(2022, 7, 31, 4, 0, tzinfo=UTC)
    assert avgo_avail == datetime(2022, 9, 30, 13, 30, tzinfo=UTC)

    # Baseline GS.US FY2019Q2: filingDate == report_date (2019-06-30 + 60d = Thu 2019-08-29 -> Fri 2019-08-30 EDT open)
    gs_avail, gs_rep, _ = parse_sec_available_utc(
        {
            "mapped_symbol": "GS.US",
            "date": "2019-06-30",
            "filingDate": "2019-06-30",
            "acceptedDate": "2019-06-30 00:00:00",
        }
    )
    assert gs_rep == date(2019, 6, 30)
    assert gs_avail == datetime(2019, 8, 30, 13, 30, tzinfo=UTC)

    # Baseline UNH.US FY2023Q4: filingDate == report_date, acceptedDate 2 days earlier (leap year 2024-02-29 -> Fri 2024-03-01 EST open)
    unh_avail, unh_rep, _ = parse_sec_available_utc(
        {
            "mapped_symbol": "UNH.US",
            "date": "2023-12-31",
            "filingDate": "2023-12-31",
            "acceptedDate": "2023-12-29 19:00:00",
        }
    )
    assert unh_rep == date(2023, 12, 31)
    assert unh_avail == datetime(2024, 3, 1, 14, 30, tzinfo=UTC)

    # Negative-lag PEP.US FY2025Q2 (-22d vendor defect in Nov-15 snapshot: 2025-06-14 + 60d = Wed 2025-08-13 -> Thu 2025-08-14 EDT open)
    pep_avail, pep_rep, _ = parse_sec_available_utc(
        {
            "mapped_symbol": "PEP.US",
            "date": "2025-06-14",
            "filingDate": "2025-05-23",
            "acceptedDate": "2025-05-23 16:30:34",
        }
    )
    assert pep_rep == date(2025, 6, 14)
    assert pep_avail == datetime(2025, 8, 14, 13, 30, tzinfo=UTC)


def test_parse_sec_available_utc_weekend_holiday_rollover_and_missing_fields() -> None:
    # 2026-05-03 + 60d = Thu 2026-07-02; Fri 2026-07-03 is US Independence Day observed -> Mon 2026-07-06 EDT open
    avail_hol, _, acc_hol = parse_sec_available_utc(
        {
            "mapped_symbol": "ASML.US",
            "date": "2026-05-03",
            "filingDate": "2026-05-03",
            "acceptedDate": None,
        }
    )
    assert acc_hol is None
    assert avail_hol == datetime(2026, 7, 6, 13, 30, tzinfo=UTC)

    # 2026-03-31 + 60d = Sat 2026-05-30 -> Mon 2026-06-01 EDT open
    avail_wknd, _, _ = parse_sec_available_utc(
        {
            "mapped_symbol": "ASML.US",
            "date": "2026-03-31",
            "filingDate": "2026-03-31",
            "acceptedDate": "",
        }
    )
    assert avail_wknd == datetime(2026, 6, 1, 13, 30, tzinfo=UTC)

    # Missing both timestamps still raises explicitly
    with pytest.raises(ValueError, match="Missing SEC publication timestamps"):
        parse_sec_available_utc(
            {"mapped_symbol": "TEST.US", "date": "2026-06-30", "filingDate": "", "acceptedDate": None}
        )


def test_parse_sec_available_utc_accepted_only_ny_date_boundary_and_later_overrides() -> None:
    # Bare 19:00 EST on report_date is next calendar day in UTC (2024-01-01T00:00Z),
    # but NY date is still 2023-12-31 <= report_date -> must clamp to +60d open!
    avail_bare, _, _ = parse_sec_available_utc(
        {
            "mapped_symbol": "NOFILE.US",
            "date": "2023-12-31",
            "filingDate": None,
            "acceptedDate": "2023-12-31 19:00:00",
        }
    )
    assert avail_bare == datetime(2024, 3, 1, 14, 30, tzinfo=UTC)

    # Explicit UTC timestamp whose NY date is still 2023-12-31 -> must clamp!
    avail_utc, _, _ = parse_sec_available_utc(
        {
            "mapped_symbol": "NOFILE.US",
            "date": "2023-12-31",
            "filingDate": None,
            "acceptedDate": "2024-01-01T02:00:00+00:00",
        }
    )
    assert avail_utc == datetime(2024, 3, 1, 14, 30, tzinfo=UTC)

    # Missing filingDate with genuine post-period acceptedDate -> NOT clamped
    avail_valid_acc, _, _ = parse_sec_available_utc(
        {
            "mapped_symbol": "VALIDACC.US",
            "date": "2026-06-30",
            "filingDate": None,
            "acceptedDate": "2026-08-05 16:30:00",
        }
    )
    assert avail_valid_acc == datetime(2026, 8, 5, 20, 30, tzinfo=UTC)

    # Zero-lag filingDate paired with a later (+90d) acceptedDate -> keep the later acceptedDate
    avail_late_acc, _, _ = parse_sec_available_utc(
        {
            "mapped_symbol": "RESTATE.US",
            "date": "2026-03-31",
            "filingDate": "2026-03-31",
            "acceptedDate": "2026-07-15 16:00:00",
        }
    )
    assert avail_late_acc == datetime(2026, 7, 15, 20, 0, tzinfo=UTC)

    # Zero-lag acceptedDate paired with valid later filingDate (> report_date) -> uses next XNYS open after filingDate
    avail_later_filing, _, _ = parse_sec_available_utc(
        {
            "mapped_symbol": "LATERFILE.US",
            "date": "2026-06-30",
            "filingDate": "2026-08-05",
            "acceptedDate": "2026-06-30 00:00:00",
        }
    )
    assert avail_later_filing == datetime(2026, 8, 6, 13, 30, tzinfo=UTC)


def test_parse_sec_available_utc_preserves_normal_positive_lag_filings() -> None:
    # NVDA FY2027Q3 after-close filing (EST = UTC-5)
    nvda_avail, nvda_rep, _ = parse_sec_available_utc(
        {
            "mapped_symbol": "NVDA.US",
            "date": "2026-10-25",
            "filingDate": "2026-11-17",
            "acceptedDate": "2026-11-17 16:20:51",
        }
    )
    assert nvda_rep == date(2026, 10, 25)
    assert nvda_avail == datetime(2026, 11, 17, 21, 20, 51, tzinfo=UTC)

    # CRM FY2027Q3 evening filing where filingDate is next day -> next XNYS open after filingDate
    crm_avail, crm_rep, _ = parse_sec_available_utc(
        {
            "mapped_symbol": "CRM.US",
            "date": "2026-10-31",
            "filingDate": "2026-12-03",
            "acceptedDate": "2026-12-02 18:25:09",
        }
    )
    assert crm_rep == date(2026, 10, 31)
    assert crm_avail == datetime(2026, 12, 4, 14, 30, tzinfo=UTC)


# ---------------------------------------------------------------------------
# 2. IndexOne US fundamentals refresh hardening (`indexone.py`)
# ---------------------------------------------------------------------------
def test_refresh_us_indexone_omits_server_lte_uses_small_batches_and_filters_locally(
    tmp_path: Path,
) -> None:
    assert US_FUNDAMENTALS_BATCH_SIZE <= 4
    client = _FakeIndexOneClient(drop_fy2027_when_lte=True)
    # Inject one pre-window row and one post-end_date row to verify strict local filtering
    nvda_qid = client.sym_to_qid["NVDA.US"]
    client._fin_by_sym["NVDA.US"].insert(
        0,
        _make_fin_row(
            nvda_qid,
            "NVDA.US",
            rep_date="2021-10-31",
            fy="2022",
            period="Q3",
            filing_date="2021-11-17",
            accepted_date="2021-11-17 16:20:00",
        ),
    )
    client._fin_by_sym["NVDA.US"].append(
        _make_fin_row(
            nvda_qid,
            "NVDA.US",
            rep_date="2027-01-31",
            fy="2027",
            period="Q4",
            filing_date="2027-02-24",
            accepted_date="2027-02-24 16:20:00",
        )
    )

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        ds = refresh_us_indexone_data(
            tmp_path,
            end_date=date(2026, 12, 4),
            fundamental_start=date(2022, 1, 1),
            client=client,  # type: ignore[arg-type]
        )

    assert not caught
    fin_calls = [params for op, params in client.calls if op == "i1_core_fundamentals"]
    assert fin_calls
    for params in fin_calls:
        filters = params["filters"]
        batch = next(f["value"] for f in filters if f["field"] == "id")
        assert len(batch) <= US_FUNDAMENTALS_BATCH_SIZE
        assert not any(f["field"] == "date" and f["operator"] == "lte" for f in filters)

    # All 4 Jan-FY stocks + MSFT retain FY2027 rows, while out-of-window rows are excluded
    persisted = pq.read_table(tmp_path / "us" / "us_fundamentals.parquet").to_pylist()
    assert len(persisted) == len(ds.fundamentals_rows)
    nvda_dates = [str(r["date"])[:10] for r in persisted if r["mapped_symbol"] == "NVDA.US"]
    assert nvda_dates == ["2026-01-25", "2026-04-26", "2026-07-26", "2026-10-25"]
    for sym in ("CRM.US", "TJX.US", "WMT.US"):
        assert any(r["mapped_symbol"] == sym and str(r["fiscalYear"]) == "2027" for r in persisted)
    assert any(r["mapped_symbol"] == "MSFT.US" and str(r["fiscalYear"]) == "2027" for r in persisted)


def test_refresh_us_indexone_recovers_from_missing_symbol_batch_truncation(tmp_path: Path) -> None:
    client = _FakeIndexOneClient(drop_last_sym_when_batched=True)
    ds = refresh_us_indexone_data(
        tmp_path,
        end_date=date(2026, 12, 4),
        client=client,  # type: ignore[arg-type]
    )
    covered = {str(r["mapped_symbol"]) for r in ds.fundamentals_rows}
    assert covered == set(US_EQUITY_STOCKS)


def test_refresh_us_indexone_recovers_from_stale_tail_truncation_and_deduplicates(
    tmp_path: Path,
) -> None:
    # Server drops FY2027 for NVDA/WMT in batched queries (leaving 2026-01-25, age=313d > 150d),
    # and duplicates every row; single-symbol retry must recover FY2027 cleanly with zero duplicates.
    client = _FakeIndexOneClient(
        drop_fy2027_syms_when_batched={"NVDA.US", "WMT.US"},
        duplicate_rows=True,
    )
    # Also add a legitimate restatement on MSFT (same fiscalYear/period, later filingDate)
    msft_qid = client.sym_to_qid["MSFT.US"]
    client._fin_by_sym["MSFT.US"].append(
        _make_fin_row(
            msft_qid,
            "MSFT.US",
            rep_date="2026-09-30",
            fy="2027",
            period="Q1",
            filing_date="2026-11-10",
            accepted_date="2026-11-10 16:05:00",
            revenue=1_050_000.0,
        )
    )

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        ds = refresh_us_indexone_data(
            tmp_path,
            end_date=date(2026, 12, 4),
            client=client,  # type: ignore[arg-type]
        )

    assert not caught
    for sym in ("NVDA.US", "WMT.US"):
        sym_rows = [r for r in ds.fundamentals_rows if r["mapped_symbol"] == sym]
        assert [str(r["date"])[:10] for r in sym_rows] == [
            "2026-01-25",
            "2026-04-26",
            "2026-07-26",
            "2026-10-25",
        ]
    # Both original and amended MSFT FY2027Q1 filings are preserved (distinct filingDate)
    msft_q1 = [
        r
        for r in ds.fundamentals_rows
        if r["mapped_symbol"] == "MSFT.US" and str(r["date"])[:10] == "2026-09-30"
    ]
    assert [str(r["filingDate"]) for r in msft_q1] == ["2026-10-28", "2026-11-10"]


def test_refresh_us_indexone_recovers_from_row_cap_truncation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fundconnect_bot.data.indexone as idx_mod

    monkeypatch.setattr(idx_mod, "US_FUNDAMENTALS_SPLIT_ROW_THRESHOLD", 4)
    client = _FakeIndexOneClient(batch_row_cap=4)
    ds = refresh_us_indexone_data(
        tmp_path,
        end_date=date(2026, 12, 4),
        client=client,  # type: ignore[arg-type]
    )
    nvda_rows = [r for r in ds.fundamentals_rows if r["mapped_symbol"] == "NVDA.US"]
    assert len(nvda_rows) == 4
    assert {str(r["mapped_symbol"]) for r in ds.fundamentals_rows} == set(US_EQUITY_STOCKS)


def test_refresh_us_indexone_raises_on_missing_symbol_after_retry(tmp_path: Path) -> None:
    client = _FakeIndexOneClient(fin_by_sym={"NVDA.US": []})
    with pytest.raises(RuntimeError, match="NVDA.US"):
        refresh_us_indexone_data(
            tmp_path,
            end_date=date(2026, 12, 4),
            client=client,  # type: ignore[arg-type]
        )


def test_refresh_us_indexone_warns_or_raises_on_persistent_stale_fundamentals(
    tmp_path: Path,
) -> None:
    base = _FakeIndexOneClient()
    nvda_qid = base.sym_to_qid["NVDA.US"]
    stale_nvda = [
        _make_fin_row(
            nvda_qid,
            "NVDA.US",
            rep_date="2026-01-25",
            fy="2026",
            period="Q4",
            filing_date="2026-02-25",
            accepted_date="2026-02-25 16:40:00",
        )
    ]
    client = _FakeIndexOneClient(fin_by_sym={"NVDA.US": stale_nvda})

    with pytest.warns(RuntimeWarning, match="NVDA.US"):
        refresh_us_indexone_data(
            tmp_path / "warn_run",
            end_date=date(2026, 12, 4),
            client=client,  # type: ignore[arg-type]
        )

    with pytest.raises(RuntimeError, match="NVDA.US"):
        refresh_us_indexone_data(
            tmp_path / "strict_run",
            end_date=date(2026, 12, 4),
            client=client,  # type: ignore[arg-type]
            strict_freshness=True,
        )


def test_refresh_us_indexone_validates_parameters(tmp_path: Path) -> None:
    client = _FakeIndexOneClient()
    with pytest.raises(ValueError, match="fundamentals_batch_size"):
        refresh_us_indexone_data(
            tmp_path,
            end_date=date(2026, 12, 4),
            client=client,  # type: ignore[arg-type]
            fundamentals_batch_size=0,
        )
    with pytest.raises(ValueError, match="max_fundamental_age_days"):
        refresh_us_indexone_data(
            tmp_path,
            end_date=date(2026, 12, 4),
            client=client,  # type: ignore[arg-type]
            max_fundamental_age_days=-1,
        )


def test_summarize_us_fundamentals_freshness_respects_pit_filing_date() -> None:
    rows = [
        {
            **_make_fin_row(
                "Q1",
                "CRM.US",
                rep_date="2026-07-31",
                fy="2027",
                period="Q2",
                filing_date="2026-08-27",
                accepted_date="2026-08-26 18:54:46",
            ),
            "mapped_symbol": "CRM.US",
        },
        {
            **_make_fin_row(
                "Q1",
                "CRM.US",
                rep_date="2026-10-31",
                fy="2027",
                period="Q3",
                filing_date="2026-12-03",
                accepted_date="2026-12-02 18:25:09",
            ),
            "mapped_symbol": "CRM.US",
        },
    ]
    summary_nov = summarize_us_fundamentals_freshness(
        rows, symbols=("CRM.US", "MISSING.US"), asof_date=date(2026, 11, 25), max_age_days=180
    )
    assert summary_nov["CRM.US"].latest_report_date == date(2026, 7, 31)
    assert summary_nov["CRM.US"].age_days == 117
    assert summary_nov["CRM.US"].is_stale is False
    assert summary_nov["MISSING.US"].latest_report_date is None
    assert summary_nov["MISSING.US"].is_stale is True

    summary_dec = summarize_us_fundamentals_freshness(
        rows, symbols=("CRM.US",), asof_date=date(2026, 12, 4), max_age_days=180
    )
    assert summary_dec["CRM.US"].latest_report_date == date(2026, 10, 31)
    assert summary_dec["CRM.US"].age_days == 34
    assert summary_dec["CRM.US"].fiscal_year == "2027"
    assert summary_dec["CRM.US"].period == "Q3"
