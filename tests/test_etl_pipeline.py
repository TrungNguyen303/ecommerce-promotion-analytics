"""Unit tests for the ETL validation rules (synthetic inputs) plus checks on the generated enrolment file
and an optional database test that runs only when SQL Server is reachable."""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import etl_pipeline as etl  # noqa: E402
from common import GENERATED, RAW, load_config  # noqa: E402

TS = "2023-05-01 10:00:00+00:00"


def products(**over):
    base = {"id": ["1", "2"], "cost": ["2.5", "0"], "category": ["Socks", "Socks"], "name": ["A", None],
            "brand": ["B", None], "retail_price": ["5.949999809", "0"], "department": ["Men", "Men"],
            "sku": ["S1", "S2"], "distribution_center_id": ["1", "1"]}
    base.update(over)
    return pd.DataFrame(base)


def run_products(df):
    return etl.transform_products(df, {})


# ---------------------------------------------------------------- products
def test_products_zero_values_and_missing_attributes_are_kept():
    out, v = run_products(products())
    assert len(out) == 2 and v.stats.rejected_rows == 0
    assert out.loc[out.product_id == 2, "retail_price"].item() == 0      # valid zero preserved
    assert out.loc[out.product_id == 1, "retail_price"].item() == 5.95   # float artefact rounded
    assert out.loc[out.product_id == 2, "brand"].isna().item()           # missing brand kept


def test_exact_duplicates_removed_and_conflicting_duplicates_rejected():
    df = pd.concat([products(), products().iloc[[0]]], ignore_index=True)           # exact duplicate of id 1
    conflict = products().iloc[[1]].assign(retail_price="9.99", sku="S3")             # same id 2, different values
    out, v = run_products(pd.concat([df, conflict], ignore_index=True))
    assert v.stats.duplicate_rows == 1
    assert list(out.product_id) == [1]
    assert set(v.rejected_frame().reject_reason) == {"conflicting_duplicate_key"}


def test_negative_and_non_numeric_money_rejected():
    out, v = run_products(products(cost=["-1", "abc"]))
    assert out.empty
    assert sorted(v.rejected_frame().reject_reason) == ["invalid_number:cost", "negative_amount:cost"]


# ---------------------------------------------------------------- inventory
def inventory(**over):
    base = {"id": ["10", "11", "12"], "product_id": ["1", "1", "99"], "created_at": [TS, TS, TS],
            "sold_at": [None, "2023-04-01 00:00:00+00:00", None], "cost": ["2.5"] * 3,
            "product_category": ["Socks"] * 3, "product_name": ["A"] * 3, "product_brand": ["B"] * 3,
            "product_retail_price": ["5.95"] * 3, "product_department": ["Men"] * 3, "product_sku": ["S1"] * 3,
            "product_distribution_center_id": ["1"] * 3}
    base.update(over)
    return pd.DataFrame(base)


def test_inventory_null_sold_at_kept_but_invalid_sequence_and_orphans_rejected():
    prods, _ = run_products(products())
    out, v = etl.transform_inventory(inventory(), {}, prods)
    assert list(out.inventory_item_id) == [10]                 # unsold unit (sold_at NULL) is valid
    assert out.sold_at.isna().all()
    rej = v.rejected_frame()   # rejected rows carry the standardised column names
    reasons = dict(zip(rej.inventory_item_id.astype(int), rej.reject_reason))
    assert reasons == {11: "sold_before_created", 12: "orphan_fk:product_id->products"}


def test_invalid_timestamp_rejected_and_timezone_normalised():
    prods, _ = run_products(products())
    df = inventory(created_at=["2023-05-01 12:00:00+02:00", "not a date", TS], sold_at=[None, None, None], product_id=["1"] * 3)
    out, v = etl.transform_inventory(df, {}, prods)
    assert out.loc[out.inventory_item_id == 10, "created_at"].item() == pd.Timestamp("2023-05-01 10:00:00")  # UTC, tz-naive
    assert "invalid_timestamp:created_at" in set(v.rejected_frame().reject_reason)


# ---------------------------------------------------------------- orders / order items
def orders(status, shipped=None, delivered=None, returned=None):
    return pd.DataFrame({"order_id": ["1"], "user_id": ["5"], "status": [status], "gender": ["F"], "created_at": [TS],
                         "returned_at": [returned], "shipped_at": [shipped], "delivered_at": [delivered], "num_of_item": ["1"]})


@pytest.mark.parametrize("status,shipped,delivered,accepted", [
    ("Processing", None, None, True),            # missing ship/delivery dates are legitimate
    ("Cancelled", None, None, True),
    ("Shipped", "2023-05-02 00:00:00+00:00", None, True),
    ("Complete", "2023-05-02 00:00:00+00:00", None, False),   # complete but never delivered -> invalid
    ("Shipped", None, None, False),
])
def test_order_lifecycle_missing_values(status, shipped, delivered, accepted):
    out, _ = etl.transform_orders(orders(status, shipped, delivered), {})
    assert (len(out) == 1) is accepted


def test_order_item_relinked_to_sold_unit_and_orphans_rejected():
    prods, _ = run_products(products())
    inv, _ = etl.transform_inventory(inventory(id=["10", "11", "12"], product_id=["1", "1", "1"],
                                               created_at=["2023-01-01 00:00:00+00:00"] * 3,
                                               sold_at=[None, TS, None]), {}, prods)
    ords, _ = etl.transform_orders(orders("Processing"), {})
    items = pd.DataFrame({"id": ["100", "101"], "order_id": ["1", "2"], "user_id": ["5", "5"], "product_id": ["1", "1"],
                          "inventory_item_id": ["12", "12"], "status": ["Processing"] * 2, "created_at": [TS, TS],
                          "shipped_at": [None, None], "delivered_at": [None, None], "returned_at": [None, None],
                          "sale_price": ["5.95", "5.95"]})
    out, v = etl.transform_order_items(items, {}, ords, prods, inv)
    assert list(out.order_item_id) == [100]
    assert out.source_inventory_item_id.item() == 12      # source value kept for traceability
    assert out.inventory_item_id.item() == 11             # re-derived sold unit (product + sold_at = created_at)
    assert v.rejected_frame().reject_reason.item() == "orphan_fk:order_id->orders"


def test_invalid_rules_config_is_fatal():
    prods, _ = run_products(products())
    cfg = load_config()
    cfg["rules"][0]["minimum_asp"], cfg["rules"][0]["maximum_asp"] = 60, 50
    with pytest.raises(ValueError, match="minimum_asp > maximum_asp"):
        etl.transform_rules(cfg, {}, prods)


# ---------------------------------------------------------------- generated data and config
def test_rules_config_matches_source_categories():
    cfg = load_config()
    cats = set(pd.read_csv(RAW / "products.csv", usecols=["category"]).category)
    assert {r["category"] for r in cfg["rules"]} == cats
    assert sum(r["category_enabled"] for r in cfg["rules"]) == 14


def test_generated_enrolment_file_is_valid():
    enr = pd.read_csv(GENERATED / "programme_enrolment.csv")
    assert not enr.duplicated(["programme_id", "product_id"]).any()
    assert set(enr.enrolment_status) <= {"Active", "Withdrawn"}
    assert (enr.discount_percentage == 0.05).all()
    assert enr.product_id.isin(pd.read_csv(RAW / "products.csv", usecols=["id"]).id).all()


# ---------------------------------------------------------------- database (skipped when SQL Server is unavailable)
@pytest.fixture(scope="module")
def engine():
    try:
        from db import get_engine
        from sqlalchemy import text
        e = get_engine()
        with e.connect() as c:
            c.execute(text("SELECT 1"))
        return e
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"SQL Server not reachable: {exc}")


def test_staging_matches_source_row_counts(engine):
    from sqlalchemy import text
    expected = {"products": RAW / "products.csv", "orders": RAW / "orders.csv", "order_items": RAW / "order_items.csv",
                "inventory_items": RAW / "inventory_items.csv", "programme_enrolment": GENERATED / "programme_enrolment.csv"}
    with engine.connect() as c:
        for table, path in expected.items():
            loaded = c.execute(text(f"SELECT COUNT(*) FROM staging.{table}")).scalar_one()
            assert loaded == sum(1 for _ in open(path)) - 1, table   # no rows rejected for this dataset


def test_staging_inventory_link_is_one_to_one(engine):
    from sqlalchemy import text
    with engine.connect() as c:
        row = c.execute(text("""
            SELECT COUNT(*) AS items, COUNT(DISTINCT oi.inventory_item_id) AS units,
                   SUM(CASE WHEN i.sold_at = oi.created_at AND i.product_id = oi.product_id THEN 1 ELSE 0 END) AS consistent
            FROM staging.order_items oi JOIN staging.inventory_items i ON i.inventory_item_id = oi.inventory_item_id""")).one()
    assert row.items == row.units == row.consistent
