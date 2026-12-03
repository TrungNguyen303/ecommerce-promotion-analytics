"""Shared paths, config loading and product-level metric helpers used by the Python scripts.

The authoritative eligibility engine lives in T-SQL (sql/05_eligibility_engine.sql).
The Python version below only exists to *simulate* historical enrolment and to cross-check the SQL results.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
GENERATED = ROOT / "data" / "generated"
REJECTED = ROOT / "data" / "rejected"
CONFIG = ROOT / "config" / "eligibility_rules.json"
LOGS = ROOT / "logs"
OUTPUTS = ROOT / "outputs"
SQL = ROOT / "sql"


def load_config(path: Path = CONFIG) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def rules_frame(cfg: dict) -> pd.DataFrame:
    return pd.DataFrame(cfg["rules"])


def product_metrics(products: pd.DataFrame, order_items: pd.DataFrame, inventory: pd.DataFrame,
                    as_of: pd.Timestamp, window_days: int, valid_statuses: list[str]) -> pd.DataFrame:
    """Per-product metrics as of `as_of`. Sales and inventory are aggregated independently, then joined to products."""
    start = as_of - pd.Timedelta(days=window_days)
    oi = order_items[order_items.status.isin(valid_statuses)
                     & (order_items.created_at >= start) & (order_items.created_at < as_of)]
    sales = oi.groupby("product_id").agg(units_sold=("sale_price", "size"), revenue=("sale_price", "sum"))
    on_hand = inventory[(inventory.created_at <= as_of) & (inventory.sold_at.isna() | (inventory.sold_at > as_of))]
    inv = on_hand.groupby("product_id").size().rename("available_inventory")

    m = products.set_index("product_id")[["category", "retail_price", "cost"]].join([sales, inv])
    m[["units_sold", "revenue", "available_inventory"]] = m[["units_sold", "revenue", "available_inventory"]].fillna(0)
    # Mirror the database types (price DECIMAL(10,2), cost DECIMAL(12,4), margins DECIMAL(9,6)). Without this, binary
    # floats put products with a margin of exactly 40% at 0.39999999 and wrongly fail an inclusive >= 0.40 rule.
    m["retail_price"], m["cost"], m["revenue"] = m.retail_price.round(2), m.cost.round(4), m.revenue.round(2)
    m["asp"] = (m.revenue / m.units_sold.replace(0, np.nan)).round(2)
    m["gross_margin"] = ((m.retail_price - m.cost) / m.retail_price.replace(0, np.nan)).round(6)
    return m


def evaluate_eligibility(m: pd.DataFrame, rules: pd.DataFrame) -> pd.Series:
    """Boolean eligibility per product using the same rule definitions as the SQL engine."""
    r = m.join(rules.set_index("category"), on="category")
    asp = r.asp.fillna(r.retail_price)  # unsold products fail the sales rule; ASP falls back to list price
    pdm = ((r.gross_margin - r.discount_percentage) / (1 - r.discount_percentage)).round(6)
    return (r.category_enabled.fillna(False).astype(bool)
            & (asp >= r.minimum_asp) & (asp <= r.maximum_asp)
            & (r.gross_margin >= r.minimum_gross_margin)
            & (r.available_inventory >= r.minimum_available_inventory)
            & (r.units_sold >= r.minimum_units_sold_30d)
            & (pdm >= r.minimum_post_discount_margin))
