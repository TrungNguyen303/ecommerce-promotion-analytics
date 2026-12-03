"""
Export ADD and REMOVE programme recommendations from reporting.vw_product_eligibility to
outputs/programme_recommendations.csv.

This is a simulated decision-support file for a fictional programme, not a marketplace integration.

Run:  .venv/bin/python src/export_recommendations.py
"""
from __future__ import annotations

import pandas as pd
from sqlalchemy import text

from common import OUTPUTS
from db import get_engine

QUERY = text("""
    SELECT analysis_date, recommended_action, product_id, sku, product_name, category, brand, department,
           retail_price, units_sold_30d, revenue_30d, asp_30d, gross_margin_30d, estimated_post_discount_margin,
           available_inventory, days_of_cover, inventory_status, enrolment_status, is_eligible,
           failed_rule_count, primary_exclusion_reason
    FROM reporting.vw_product_eligibility
    WHERE recommended_action IN ('ADD', 'REMOVE')
    ORDER BY action_sort_order, category, revenue_30d DESC, product_id
""")


def main() -> pd.DataFrame:
    engine = get_engine()
    try:
        with engine.connect() as conn:
            df = pd.read_sql(QUERY, conn)
    finally:
        engine.dispose()
    OUTPUTS.mkdir(exist_ok=True)
    path = OUTPUTS / "programme_recommendations.csv"
    df.to_csv(path, index=False)
    counts = df.recommended_action.value_counts().to_dict()
    print(f"[export] wrote {len(df):,} recommendations {counts} to {path.relative_to(OUTPUTS.parent)}")
    return df


if __name__ == "__main__":
    main()
