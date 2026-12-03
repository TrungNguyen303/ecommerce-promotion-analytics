"""
Generate docs/data_dictionary.md from the live SQL Server schema (INFORMATION_SCHEMA), so column names and types
always match the database. Descriptions come from the TABLES / COLUMNS mappings below.

Run: .venv/bin/python src/build_data_dictionary.py
"""
from __future__ import annotations

import pandas as pd
from sqlalchemy import text

from common import ROOT
from db import get_engine

OUT = ROOT / "docs" / "data_dictionary.md"

TABLES = {
    "staging.products": ("One row per product", "Validated copy of products.csv. `id` renamed `product_id`."),
    "staging.orders": ("One row per order", "Validated copy of orders.csv."),
    "staging.order_items": ("One row per order item (1 unit)", "Validated copy of order_items.csv plus the re-derived sold inventory unit."),
    "staging.inventory_items": ("One row per physical inventory unit", "Validated copy of inventory_items.csv. Denormalised product_* attributes were checked against products, then dropped."),
    "staging.programme_enrolment": ("One row per programme x product ever enrolled", "Simulated by src/generate_programme_data.py (seed 20240117)."),
    "staging.eligibility_rules": ("One row per category", "Loaded from config/eligibility_rules.json."),
    "staging.etl_run_log": ("One row per source table per ETL run", "Audit trail written by src/etl_pipeline.py."),
    "analytics.AnalysisConfig": ("Single row", "Configurable analysis date, window length and programme. Set from the JSON config on each run."),
    "analytics.SaleStatus": ("One row per order-item status", "Business interpretation of each status (valid sale or not)."),
    "analytics.EligibilityRules": ("One row per category", "Thresholds read by the eligibility engine; editable without changing any query."),
    "analytics.DimProduct": ("One row per product", "Product dimension; missing brand/name shown as 'Unknown'."),
    "analytics.DimDate": ("One row per calendar day", "Date dimension covering 2018-11-01 to 2024-01-31."),
    "analytics.FactSales": ("One row per order item (1 unit), all statuses", "Historical sales fact; measures filter on is_valid_sale."),
    "analytics.FactInventory": ("One row per physical inventory unit", "Inventory fact; available stock = created <= ts and (not sold or sold > ts)."),
    "analytics.ProductEligibility": ("One row per product at the analysis date", "Output of analytics.usp_refresh_product_eligibility."),
    "analytics.EligibilityRunLog": ("One row per engine run", "Monitoring history of eligibility counts."),
    "reporting.vw_dim_product": ("One row per product", "Power BI table DimProduct."),
    "reporting.vw_dim_date": ("One row per day", "Power BI table DimDate (marked date table)."),
    "reporting.vw_fact_sales": ("One row per order item", "Power BI table FactSales."),
    "reporting.vw_fact_inventory": ("One row per inventory unit", "Optional; not imported into Power BI."),
    "reporting.vw_product_eligibility": ("One row per product", "Power BI table ProductEligibility and the source of the CSV export."),
    "reporting.vw_category_summary": ("One row per category", "Category roll-up; margins computed from aggregated totals."),
    "reporting.vw_eligibility_rules": ("One row per category", "Power BI table EligibilityRules."),
}

COLUMNS = {
    # identifiers
    "product_id": "Product identifier (source products.id).",
    "order_id": "Order identifier.",
    "order_item_id": "Order-item identifier (source order_items.id).",
    "inventory_item_id": "Physical inventory unit. In order_items/FactSales: the sold unit re-derived on (product_id, sold_at = created_at).",
    "source_inventory_item_id": "inventory_item_id as delivered in the source; points to an unsold unit (data quality issue), kept for traceability.",
    "user_id": "Customer identifier (not used in analysis).",
    "sku": "Stock-keeping unit code (unique per product).",
    "distribution_center_id": "Distribution centre holding the product (1-10).",
    "programme_id": "Programme identifier (fictional 'PRG-5FOR5-001').",
    "config_id": "Always 1 (single-row table).",
    "run_id": "Pipeline/engine run identifier.",
    "run_log_id": "Surrogate key of the log row.",
    "date_key": "Date key yyyymmdd.",
    "sales_date_key": "Date key (yyyymmdd) of the order-item creation date.",
    "created_date_key": "Date key of inventory receipt.",
    "sold_date_key": "Date key of the sale of the unit (NULL if unsold).",
    # product attributes
    "product_name": "Product name.", "brand": "Brand.", "category": "Product category (26 values, as in the source).",
    "department": "Men or Women.", "retail_price": "Catalogue list price (USD, rounded to cents).",
    "cost": "Unit cost (USD, 4 decimals).", "product_cost": "Unit cost (USD). In FactSales: cost of the sold unit.",
    "catalogue_gross_margin": "(retail_price - cost) / retail_price.",
    # orders / sales
    "status": "Order or order-item status: Complete, Shipped, Processing, Cancelled, Returned.",
    "order_item_status": "Order-item status.", "status_group": "Fulfilled / In progress / Lost.",
    "is_valid_sale": "1 for Complete, Shipped, Processing (counted as sales); 0 for Cancelled, Returned.",
    "interpretation": "Business meaning of the status.",
    "gender": "Customer gender recorded on the order (not used).",
    "created_at": "Creation timestamp (UTC).", "shipped_at": "Ship timestamp (UTC); NULL until shipped.",
    "delivered_at": "Delivery timestamp (UTC); NULL until delivered.", "returned_at": "Return timestamp (UTC); NULL unless returned.",
    "sold_at": "Timestamp the unit was sold (UTC); NULL = unsold (legitimate).",
    "num_of_item": "Number of items in the order (1-4).", "units": "Units per row (always 1).",
    "sale_price": "Selling price of the item (USD).", "selling_price": "Selling price of the item (USD).",
    "gross_profit": "selling_price - product_cost.", "cost_source": "'Inventory item' (sold unit linked) or 'Catalogue' (fallback; unused).",
    "sales_date": "Order-item creation date.", "is_sold": "1 if the unit has been sold.",
    "created_date": "Inventory receipt date.", "sold_date": "Sale date of the unit.",
    # calendar
    "date": "Calendar date.", "year": "Year.", "quarter": "Quarter number.", "quarter_name": "Q1-Q4.",
    "month_number": "Month 1-12.", "month_name": "Month name.", "year_month": "yyyy-MM.", "iso_week": "ISO week number.",
    "week_start_date": "Monday of the week.", "day_of_week": "1 = Monday ... 7 = Sunday.", "day_name": "Day name.",
    "is_weekend": "1 for Saturday/Sunday.",
    "is_before_analysis_date": "1 if the date is before the analysis date (use to exclude incomplete trailing days in trends).",
    "is_complete_week": "1 if the whole week ends before the analysis date (filter for weekly trends).",
    # config & rules
    "analysis_date": "Date at which eligibility is evaluated (00:00 UTC). Currently 2024-01-17.",
    "sales_window_days": "Length of the sales window in days (30).", "window_days": "Sales window length used for the run.",
    "category_enabled": "1 if the category participates in the programme.",
    "minimum_asp": "Rule: minimum ASP (USD).", "maximum_asp": "Rule: maximum ASP (USD).",
    "minimum_gross_margin": "Rule: minimum gross margin (fraction).",
    "minimum_available_inventory": "Rule: minimum units available.",
    "minimum_units_sold_30d": "Rule: minimum valid units sold in the window.",
    "minimum_post_discount_margin": "Rule: minimum estimated post-discount margin (fraction).",
    "discount_percentage": "Programme discount (0.05).", "updated_at": "Last update timestamp (UTC).",
    # enrolment
    "enrolment_date": "Date the product was enrolled (simulated).",
    "enrolment_status": "Active / Withdrawn (staging); Active / Withdrawn / Not enrolled (eligibility).",
    "is_enrolled": "1 if enrolment is Active and dated on or before the analysis date.",
    # metrics
    "units_sold_30d": "Valid units sold in the 30 days before the analysis date.",
    "revenue_30d": "Revenue of valid sales in the window (USD).", "cogs_30d": "Cost of goods sold in the window (USD).",
    "gross_profit_30d": "revenue_30d - cogs_30d.", "asp_30d": "revenue_30d / units_sold_30d; NULL when nothing sold.",
    "gross_margin_30d": "gross_profit_30d / revenue_30d; NULL when nothing sold.",
    "cancelled_units_30d": "Cancelled units in the window (excluded from sales).", "returned_units_30d": "Returned units in the window (excluded).",
    "evaluated_asp": "ASP the rules were evaluated on: asp_30d, or retail_price when nothing sold.",
    "evaluated_gross_margin": "Margin the rules were evaluated on: gross_margin_30d, or catalogue margin when nothing sold.",
    "margin_basis": "'30-day sales' or 'Catalogue (no 30-day sales)'.",
    "estimated_post_discount_margin": "Hypothetical (GM - d) / (1 - d): retailer-funded discount, unchanged costs.",
    "estimated_discount_exposure_30d": "Hypothetical revenue_30d x discount (full-redemption scenario, not actual spend).",
    "inventory_record_count": "Inventory units ever received for the product.",
    "available_inventory": "Units on hand at the analysis date (received and not yet sold): a dataset-derived estimate.",
    "future_receipts_excluded": "Units received after the analysis date (not counted).",
    "avg_daily_units_30d": "units_sold_30d / window days.",
    "days_of_cover": "available_inventory / average daily units; NULL when nothing sold.",
    "inventory_status": "In stock / Low stock (below the category minimum) / Out of stock / No inventory data.",
    # flags & outcome
    "has_commercial_data": "1 if price > 0 and cost is known.", "has_inventory_data": "1 if the product has any inventory records.",
    "is_category_eligible": "Rule flag: category enabled.", "is_asp_eligible": "Rule flag: minimum_asp <= evaluated_asp <= maximum_asp.",
    "is_margin_eligible": "Rule flag: evaluated_gross_margin >= minimum.", "is_inventory_eligible": "Rule flag: available_inventory >= minimum.",
    "is_sales_eligible": "Rule flag: units_sold_30d >= minimum.",
    "is_post_discount_margin_eligible": "Rule flag: estimated_post_discount_margin >= minimum.",
    "is_eligible": "1 only when all six rule flags pass and commercial and inventory data exist.",
    "failed_rule_count": "Number of the six rule flags that fail (0-6).",
    "primary_exclusion_reason": "First failing rule in priority order; NULL when eligible.",
    "recommended_action": "ADD (eligible, not enrolled) / KEEP (eligible, enrolled) / REMOVE (ineligible, enrolled) / EXCLUDE.",
    "action_sort_order": "1 ADD, 2 REMOVE, 3 KEEP, 4 EXCLUDE (report sort order).",
    "category_revenue_rank": "DENSE_RANK of revenue_30d within the category.",
    "category_eligibility_rate": "Share of eligible products in the category (window AVG).",
    "refreshed_at": "Timestamp of the engine run (UTC).",
    # summaries / logs
    "total_products": "Products.", "eligible_products": "Eligible products.", "enrolled_products": "Currently enrolled products.",
    "add_count": "ADD products.", "keep_count": "KEEP products.", "remove_count": "REMOVE products.", "exclude_count": "EXCLUDE products.",
    "eligibility_rate": "eligible_products / total_products.", "weighted_asp_30d": "SUM(revenue) / SUM(units).",
    "weighted_gross_margin_30d": "SUM(gross profit) / SUM(revenue).",
    "run_at": "Run timestamp (UTC).", "source_table": "Source dataset name.", "started_at": "Start time (UTC).",
    "finished_at": "End time (UTC).", "input_rows": "Rows read.", "duplicate_rows": "Exact duplicates removed.",
    "rejected_rows": "Rows written to data/rejected.", "accepted_rows": "Rows passing validation.", "loaded_rows": "Rows loaded.",
    "error_details": "Error message for failed runs.",
}


def main() -> None:
    engine = get_engine()
    cols = pd.read_sql(text("""
        SELECT c.TABLE_SCHEMA s, c.TABLE_NAME t, c.COLUMN_NAME col, c.DATA_TYPE dt, c.CHARACTER_MAXIMUM_LENGTH len,
               c.NUMERIC_PRECISION p, c.NUMERIC_SCALE sc, c.IS_NULLABLE nul, c.ORDINAL_POSITION pos, tb.TABLE_TYPE tt
        FROM INFORMATION_SCHEMA.COLUMNS c JOIN INFORMATION_SCHEMA.TABLES tb
          ON tb.TABLE_SCHEMA = c.TABLE_SCHEMA AND tb.TABLE_NAME = c.TABLE_NAME
        WHERE c.TABLE_SCHEMA IN ('staging', 'analytics', 'reporting')
        ORDER BY CASE c.TABLE_SCHEMA WHEN 'staging' THEN 1 WHEN 'analytics' THEN 2 ELSE 3 END, c.TABLE_NAME, c.ORDINAL_POSITION"""), engine)
    pk = pd.read_sql(text("""
        SELECT ku.TABLE_SCHEMA s, ku.TABLE_NAME t, ku.COLUMN_NAME col FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS tc
        JOIN INFORMATION_SCHEMA.KEY_COLUMN_USAGE ku ON ku.CONSTRAINT_NAME = tc.CONSTRAINT_NAME
        WHERE tc.CONSTRAINT_TYPE = 'PRIMARY KEY'"""), engine)
    counts = {}
    with engine.connect() as c:
        for (s, t), _ in cols.groupby(["s", "t"]):
            counts[f"{s}.{t}"] = c.execute(text(f"SELECT COUNT_BIG(*) FROM [{s}].[{t}]")).scalar_one()
    engine.dispose()
    pkset = set(zip(pk.s, pk.t, pk.col))

    def sqltype(r) -> str:
        if r.dt in ("nvarchar", "nchar", "varchar", "char"):
            return f"{r.dt}({'max' if r.len == -1 else int(r.len)})"
        if r.dt == "decimal":
            return f"decimal({int(r.p)},{int(r.sc)})"
        return r.dt

    missing = sorted({c for c in cols.col if c not in COLUMNS})
    lines = ["# Data dictionary", "",
             "Generated by `src/build_data_dictionary.py` from the live SQL Server schema (`INFORMATION_SCHEMA`), so names and",
             "types always match the database. Row counts are as of the last pipeline run. All timestamps are UTC.", "",
             "Schemas: `staging` holds validated source data (full refresh by the Python ETL). `analytics` holds the star schema,",
             "configuration and the eligibility engine. `reporting` holds the views consumed by Power BI and the CSV export.", "",
             "## Tables and views", "", "| Object | Type | Grain | Rows | Description |", "|---|---|---|---:|---|"]
    for (s, t), g in cols.groupby(["s", "t"], sort=False):
        name = f"{s}.{t}"
        grain, desc = TABLES.get(name, ("", ""))
        lines.append(f"| `{name}` | {'view' if g.tt.iloc[0] == 'VIEW' else 'table'} | {grain} | {counts[name]:,} | {desc} |")
    for (s, t), g in cols.groupby(["s", "t"], sort=False):
        name = f"{s}.{t}"
        lines += ["", f"## `{name}`", "", f"{TABLES.get(name, ('', ''))[0]}. {TABLES.get(name, ('', ''))[1]}", "",
                  "| Column | Type | Null | Key | Description |", "|---|---|---|---|---|"]
        for r in g.itertuples():
            key = "PK" if (s, t, r.col) in pkset else ""
            lines.append(f"| `{r.col}` | {sqltype(r)} | {'yes' if r.nul == 'YES' else 'no'} | {key} | {COLUMNS.get(r.col, '')} |")
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[dictionary] wrote {OUT.relative_to(ROOT)}: {cols.groupby(['s', 't']).ngroups} objects, {len(cols)} columns"
          + (f"; undescribed columns: {missing}" if missing else "; every column described"))


if __name__ == "__main__":
    main()
