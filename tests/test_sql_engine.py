"""Integration tests for the T-SQL analytics layer. Skipped automatically when SQL Server is not reachable.
Run after `src/run_pipeline.py` has built the model."""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import text
from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from common import ROOT, OUTPUTS, evaluate_eligibility, load_config, product_metrics, rules_frame  # noqa: E402

load_dotenv(ROOT / ".env")


@pytest.fixture(scope="module")
def engine():
    try:
        from db import get_engine
        e = get_engine()
        with e.connect() as c:
            if c.execute(text("SELECT COUNT(*) FROM analytics.ProductEligibility")).scalar_one() == 0:
                pytest.skip("analytics model not built: run src/run_pipeline.py first")
        return e
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"SQL Server not reachable: {exc}")


def eligibility(conn) -> pd.DataFrame:
    return pd.read_sql(text("SELECT * FROM analytics.ProductEligibility"), conn).drop(columns="refreshed_at") \
             .sort_values("product_id").reset_index(drop=True)


def test_all_sql_validation_checks_pass(engine):
    with engine.connect() as c:
        checks = pd.read_sql(text("EXEC analytics.usp_run_validation"), c)
    failed = checks[~checks.passed.astype(bool)]
    assert len(checks) >= 50
    assert failed.empty, failed.to_string()


def test_sql_engine_matches_independent_python_evaluation(engine):
    import generate_programme_data as g
    cfg = load_config()
    a = cfg["analysis"]
    p, oi, ii = g.load_sources()
    m = product_metrics(p, oi, ii, pd.Timestamp(a["analysis_date"], tz="UTC"), a["sales_window_days"], a["valid_sale_statuses"])
    py = evaluate_eligibility(m, rules_frame(cfg))
    with engine.connect() as c:
        sql = pd.read_sql(text("SELECT product_id, is_eligible, units_sold_30d, available_inventory FROM analytics.ProductEligibility"),
                          c).set_index("product_id")
    joined = sql.join(py.rename("py")).join(m[["units_sold", "available_inventory"]].add_suffix("_py").rename(
        columns={"units_sold_py": "units_sold"}))
    assert (joined.units_sold_30d == joined.units_sold).all()
    assert (joined.available_inventory == joined.available_inventory_py).all()
    mismatched = joined[joined.is_eligible.astype(bool) != joined.py]
    assert mismatched.empty, mismatched.head().to_string()


def test_rule_change_needs_no_query_change(engine):
    """Tightening a threshold in the rules table changes results; the transaction is rolled back afterwards."""
    with engine.connect() as c:
        tx = c.begin()
        try:
            before = c.execute(text("SELECT SUM(CAST(is_eligible AS INT)) FROM analytics.ProductEligibility")).scalar_one()
            c.execute(text("UPDATE analytics.EligibilityRules SET minimum_available_inventory = 10"))
            c.execute(text("EXEC analytics.usp_refresh_product_eligibility")).fetchall()
            after = c.execute(text("SELECT SUM(CAST(is_eligible AS INT)) FROM analytics.ProductEligibility")).scalar_one()
            too_low = c.execute(text("SELECT COUNT(*) FROM analytics.ProductEligibility WHERE is_eligible = 1 AND available_inventory < 10")).scalar_one()
        finally:
            tx.rollback()
        restored = c.execute(text("SELECT SUM(CAST(is_eligible AS INT)) FROM analytics.ProductEligibility")).scalar_one()
    assert after < before and too_low == 0
    assert restored == before


def test_engine_rerun_is_deterministic(engine):
    with engine.begin() as c:
        first = eligibility(c)
        c.execute(text("EXEC analytics.usp_refresh_product_eligibility")).fetchall()
        second = eligibility(c)
    pd.testing.assert_frame_equal(first, second)


def test_metrics_function_supports_historical_dates(engine):
    with engine.connect() as c:
        hist = pd.read_sql(text("SELECT SUM(units_sold_30d) units, SUM(available_inventory) stock "
                                "FROM analytics.fn_product_metrics('2023-10-01', 30)"), c).iloc[0]
        direct = c.execute(text("SELECT COUNT(*) FROM analytics.FactSales WHERE is_valid_sale = 1 "
                                "AND created_at >= '2023-09-01' AND created_at < '2023-10-01'")).scalar_one()
    assert hist.units == direct and hist.stock > 0


def test_export_contains_only_add_and_remove(engine):
    df = pd.read_csv(OUTPUTS / "programme_recommendations.csv")
    with engine.connect() as c:
        counts = dict(c.execute(text("SELECT recommended_action, COUNT(*) FROM analytics.ProductEligibility "
                                     "WHERE recommended_action IN ('ADD','REMOVE') GROUP BY recommended_action")).all())
    assert set(df.recommended_action) == {"ADD", "REMOVE"}
    assert df.product_id.is_unique
    assert df.recommended_action.value_counts().to_dict() == counts
    assert df.loc[df.recommended_action == "ADD", "is_eligible"].astype(bool).all()
    assert df.loc[df.recommended_action == "REMOVE", "primary_exclusion_reason"].notna().all()


def test_powerbi_reader_is_read_only_on_reporting(engine):
    import os

    import pyodbc
    pw = os.getenv("MSSQL_POWERBI_PASSWORD")
    if not pw:
        pytest.skip("MSSQL_POWERBI_PASSWORD not set")
    conn = pyodbc.connect(f"DRIVER={{{os.getenv('MSSQL_DRIVER')}}};SERVER={os.getenv('MSSQL_SERVER')},{os.getenv('MSSQL_PORT')};"
                          f"DATABASE={os.getenv('MSSQL_DATABASE')};UID=powerbi_reader;PWD={pw};Encrypt=yes;TrustServerCertificate=yes")
    try:
        assert conn.execute("SELECT COUNT(*) FROM reporting.vw_product_eligibility").fetchone()[0] > 0
        for stmt in ("SELECT TOP 1 * FROM analytics.ProductEligibility", "SELECT TOP 1 * FROM staging.products",
                     "DELETE FROM reporting.vw_eligibility_rules"):
            with pytest.raises(pyodbc.Error):
                conn.execute(stmt).fetchall()
    finally:
        conn.close()


def test_dim_date_trend_flags(engine):
    with engine.connect() as c:
        row = c.execute(text("""
            SELECT MAX(CASE WHEN is_before_analysis_date = 1 THEN [date] END) AS last_reliable_day,
                   MAX(CASE WHEN is_complete_week = 1 THEN week_start_date END) AS last_complete_week
            FROM reporting.vw_dim_date""")).one()
    assert str(row.last_reliable_day) == "2024-01-16"
    assert str(row.last_complete_week) == "2024-01-08"

