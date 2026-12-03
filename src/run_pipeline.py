"""
End-to-end pipeline entry point.

    1. Create database, schemas and staging tables        sql/01, sql/02 (idempotent)
    2. Generate simulated programme enrolment             src/generate_programme_data.py (fixed seed)
    3. ETL: validate source files, full-refresh staging   src/etl_pipeline.py
    4. Build analytics model, metrics, engine, views      sql/03 - sql/07
       + sql/08 read-only Power BI login (password from .env)
    5. Set analysis config, load star schema, run the eligibility engine
    6. Run SQL validation checks (pipeline fails if any check fails)
    7. Export ADD/REMOVE recommendations                  src/export_recommendations.py
    8. Regenerate the data dictionary                     src/build_data_dictionary.py -> docs/data_dictionary.md

Run:  .venv/bin/python src/run_pipeline.py [--skip-generate] [--skip-etl]
"""
from __future__ import annotations

import argparse
import os
import sys

import pandas as pd
from sqlalchemy import text

import etl_pipeline
import export_recommendations
import build_data_dictionary
import generate_programme_data
from common import SQL, load_config
from db import get_engine, run_sql_file

SETUP_SCRIPTS = ["01_create_database.sql", "02_create_staging_tables.sql"]
MODEL_SCRIPTS = ["03_create_analytics_model.sql", "04_product_metrics.sql", "05_eligibility_engine.sql",
                 "06_reporting_views.sql", "07_validation_queries.sql"]


def build_analytics() -> pd.DataFrame:
    for script in MODEL_SCRIPTS:
        n = run_sql_file(SQL / script, database="master")
        print(f"[model] executed {script} ({n} batches)")

    pw = os.getenv("MSSQL_POWERBI_PASSWORD")
    if pw:
        run_sql_file(SQL / "08_create_reporting_login.sql", database="master", placeholders={"POWERBI_PASSWORD": pw})
        print("[model] executed 08_create_reporting_login.sql (read-only Power BI login)")
    else:
        print("[model] skipped 08_create_reporting_login.sql: MSSQL_POWERBI_PASSWORD not set")

    cfg = load_config()
    engine = get_engine()
    try:
        with engine.begin() as conn:
            conn.execute(text("""
                MERGE analytics.AnalysisConfig AS t
                USING (SELECT 1 AS config_id, :d AS analysis_date, :w AS sales_window_days, :p AS programme_id) AS s
                   ON t.config_id = s.config_id
                WHEN MATCHED THEN UPDATE SET analysis_date = s.analysis_date, sales_window_days = s.sales_window_days,
                                             programme_id = s.programme_id, updated_at = SYSUTCDATETIME()
                WHEN NOT MATCHED THEN INSERT (config_id, analysis_date, sales_window_days, programme_id)
                                      VALUES (s.config_id, s.analysis_date, s.sales_window_days, s.programme_id);"""),
                {"d": cfg["analysis"]["analysis_date"], "w": cfg["analysis"]["sales_window_days"],
                 "p": cfg["programme"]["programme_id"]})
            conn.execute(text("EXEC analytics.usp_load_star_schema"))
            print("[model] analytics star schema loaded")
        with engine.begin() as conn:
            run = conn.execute(text("EXEC analytics.usp_refresh_product_eligibility")).mappings().one()
            print("[engine] " + ", ".join(f"{k}={v}" for k, v in run.items() if k not in ("run_id", "run_at")))
        with engine.connect() as conn:
            checks = pd.read_sql(text("EXEC analytics.usp_run_validation"), conn)
    finally:
        engine.dispose()
    return checks


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-generate", action="store_true", help="reuse the existing programme_enrolment.csv")
    parser.add_argument("--skip-etl", action="store_true", help="reuse the current staging tables")
    args = parser.parse_args()

    for script in SETUP_SCRIPTS:
        n = run_sql_file(SQL / script, database="master")
        print(f"[setup] executed {script} ({n} batches)")
    if not args.skip_generate:
        generate_programme_data.main()
    if not args.skip_etl:
        summary = etl_pipeline.run()
        if summary["status"] != "Succeeded":
            sys.exit(1)

    checks = build_analytics()
    failed = checks[~checks.passed.astype(bool)]
    print(f"[validate] {len(checks) - len(failed)}/{len(checks)} SQL checks passed")
    if len(failed):
        print(failed.to_string(index=False))
        sys.exit(1)
    export_recommendations.main()
    build_data_dictionary.main()


if __name__ == "__main__":
    main()
