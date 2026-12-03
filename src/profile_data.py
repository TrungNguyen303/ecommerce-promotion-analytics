"""
Exploratory data profiling for the theLook e-commerce source files.

Reads the original CSVs in data/raw/ (read-only), profiles structure, data quality,
relationships and the commercial distributions needed to design eligibility rules.

Outputs
    docs/data_profile.md          human-readable profiling report
    outputs/category_profile.csv  category-level statistics

Run
    .venv/bin/python src/profile_data.py
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
DOCS = ROOT / "docs"
OUTPUTS = ROOT / "outputs"

# --- Profiling parameters -------------------------------------------------------
# Orders stop at 2024-01-17 19:46 UTC. Order-item timestamps run from 4h before to
# 4 days after their order's timestamp, so item dates are complete up to 2024-01-16.
# The analysis date is the start of 2024-01-17, and the 30-day window covers the
# 30 complete days before it (2023-12-18 .. 2024-01-16).
ANALYSIS_DATE = pd.Timestamp("2024-01-17", tz="UTC")
WINDOW_DAYS = 30
VALID_SALE_STATUSES = ["Complete", "Shipped", "Processing"]  # excludes Cancelled, Returned
DISCOUNT = 0.05

SOURCES = {
    "products": ("products.csv", "id"),
    "orders": ("orders.csv", "order_id"),
    "order_items": ("order_items.csv", "id"),
    "inventory_items": ("inventory_items.csv", "id"),
    "distribution_centers": ("distribution_centers.csv", "id"),
}
TIMESTAMP_COLS = {
    "orders": ["created_at", "returned_at", "shipped_at", "delivered_at"],
    "order_items": ["created_at", "shipped_at", "delivered_at", "returned_at"],
    "inventory_items": ["created_at", "sold_at"],
}


# --- Helpers --------------------------------------------------------------------
def md(df: pd.DataFrame, index: bool = False, floatfmt: str = ",.2f") -> str:
    return df.to_markdown(index=index, floatfmt=floatfmt)


def describe(s: pd.Series, pcts=(0.05, 0.1, 0.25, 0.5, 0.75, 0.9, 0.95)) -> pd.DataFrame:
    d = s.describe(percentiles=list(pcts))
    return d.drop("count").to_frame(s.name or "value").T


def load() -> dict[str, pd.DataFrame]:
    data = {}
    for name, (file, _) in SOURCES.items():
        df = pd.read_csv(RAW / file)
        for c in TIMESTAMP_COLS.get(name, []):
            df[c] = pd.to_datetime(df[c], utc=True, format="mixed")
        data[name] = df
    return data


# --- Profiling sections ---------------------------------------------------------
def structure_section(data) -> str:
    out = ["## 1. Dataset structure\n"]
    rows = []
    for name, df in data.items():
        rows.append({"dataset": name, "rows": len(df), "columns": df.shape[1]})
    out.append(md(pd.DataFrame(rows), floatfmt=",.0f"))
    other = sorted(p.name for p in RAW.glob("*.csv") if p.name not in {v[0] for v in SOURCES.values()})
    out.append(f"\nOther source files kept in `data/raw/` but not used: {', '.join(other)}.\n")
    for name, df in data.items():
        prof = pd.DataFrame({
            "column": df.columns,
            "dtype": [str(t) for t in df.dtypes],
            "missing": df.isna().sum().values,
            "missing_%": (df.isna().mean() * 100).round(2).values,
            "unique": df.nunique().values,
        })
        out.append(f"\n### {name}\n\n{md(prof, floatfmt=',.2f')}\n")
    return "\n".join(out)


def key_section(data) -> tuple[str, list[str]]:
    issues = []
    rows = []
    for name, (_, pk) in SOURCES.items():
        df = data[name]
        rows.append({
            "dataset": name, "primary_key": pk,
            "pk_unique": df[pk].is_unique, "pk_nulls": int(df[pk].isna().sum()),
            "exact_duplicate_rows": int(df.duplicated().sum()),
        })
    keys = pd.DataFrame(rows)

    p, o, oi, ii, dc = (data[k] for k in ["products", "orders", "order_items", "inventory_items", "distribution_centers"])
    fk = [
        ("order_items.order_id -> orders.order_id", (~oi.order_id.isin(o.order_id)).sum()),
        ("order_items.product_id -> products.id", (~oi.product_id.isin(p.id)).sum()),
        ("order_items.inventory_item_id -> inventory_items.id", (~oi.inventory_item_id.isin(ii.id)).sum()),
        ("inventory_items.product_id -> products.id", (~ii.product_id.isin(p.id)).sum()),
        ("products.distribution_center_id -> distribution_centers.id", (~p.distribution_center_id.isin(dc.id)).sum()),
        ("orders.order_id with no order_items", (~o.order_id.isin(oi.order_id)).sum()),
        ("products with no inventory_items", (~p.id.isin(ii.product_id)).sum()),
        ("products with no order_items", (~p.id.isin(oi.product_id)).sum()),
    ]
    fk = pd.DataFrame(fk, columns=["relationship / check", "orphan_or_missing_rows"])

    # Semantic check of the inventory link
    inv = ii.set_index("id")
    ref = inv.reindex(oi.inventory_item_id)
    ref_sold_null = ref.sold_at.isna().mean()
    ref_created_after_sale = int((ref.created_at.values > oi.created_at.values).sum())
    sold = ii[ii.sold_at.notna()]
    rematch = oi.merge(sold[["id", "product_id", "sold_at"]], left_on=["product_id", "created_at"],
                       right_on=["product_id", "sold_at"], how="left", suffixes=("", "_inv"))
    matched = int(rematch.id_inv.notna().sum())
    dup_matches = int(rematch.id.duplicated().sum())

    num_items_mismatch = int((o.set_index("order_id").num_of_item - oi.groupby("order_id").size()).ne(0).sum())
    oi_vs_order = oi.merge(o[["order_id", "created_at"]], on="order_id", suffixes=("", "_order"))
    lag_h = (oi_vs_order.created_at - oi_vs_order.created_at_order).dt.total_seconds() / 3600

    text = [
        "## 2. Keys, duplicates and relationships\n",
        md(keys, floatfmt=",.0f"),
        "\n### Foreign key checks (referential)\n",
        md(fk, floatfmt=",.0f"),
        "\n### Semantic check: order_items -> inventory_items\n",
        f"- Share of referenced inventory rows (`order_items.inventory_item_id`) whose `sold_at` is NULL: **{ref_sold_null:.1%}**",
        f"- Referenced inventory rows created *after* the order item was created: **{ref_created_after_sale:,}**",
        f"- Order items matching exactly one sold inventory row on `(product_id, sold_at = order_items.created_at)`: "
        f"**{matched:,} / {len(oi):,}** (duplicate matches: {dup_matches})",
        f"- `orders.num_of_item` disagreeing with the order-item count: {num_items_mismatch}",
        f"- Order-item `created_at` minus order `created_at` (hours): min {lag_h.min():.1f}, median {lag_h.median():.1f}, max {lag_h.max():.1f}",
    ]
    if ref_sold_null > 0.99:
        issues.append(
            "`order_items.inventory_item_id` passes the referential check but points to the wrong unit: the referenced inventory row "
            f"is never marked sold, and {ref_created_after_sale:,} of them were created after the sale. The sold unit can be "
            f"recovered 1:1 on `(product_id, sold_at = order_items.created_at)` ({matched:,} of {len(oi):,} matched, no duplicates). "
            "**ETL action:** derive `matched_inventory_item_id` and keep the source value for traceability."
        )
    return "\n".join(text) + "\n", issues


def pricing_section(data) -> tuple[str, list[str], pd.DataFrame]:
    p, oi, ii = data["products"], data["order_items"], data["inventory_items"]
    issues = []
    p = p.copy()
    p["gross_margin"] = (p.retail_price - p.cost) / p.retail_price.replace(0, np.nan)
    sp = oi.merge(p[["id", "retail_price"]], left_on="product_id", right_on="id", suffixes=("", "_p"))
    price_diff = int(((sp.sale_price - sp.retail_price).abs() > 0.005).sum())
    ic = ii.merge(p[["id", "cost"]], left_on="product_id", right_on="id", suffixes=("", "_p"))
    cost_diff = int(((ic.cost - ic.cost_p).abs() > 0.005).sum())
    attr_cols = [("product_category", "category"), ("product_name", "name"), ("product_brand", "brand"),
                 ("product_retail_price", "retail_price"), ("product_department", "department"), ("product_sku", "sku")]
    ia = ii.merge(p, left_on="product_id", right_on="id", suffixes=("", "_p"))
    attr_mismatch = {a: int((ia[a].fillna("~").astype(str) != ia[b].fillna("~").astype(str)).sum()) for a, b in attr_cols}

    dist = pd.concat([
        describe(p.retail_price.rename("retail_price")),
        describe(oi.sale_price.rename("sale_price (order items)")),
        describe(p.cost.rename("product_cost")),
        describe(p.gross_margin.rename("gross_margin (product)")),
    ])
    text = [
        "## 3. Prices, costs and margins\n",
        md(dist.reset_index().rename(columns={"index": "measure"}), floatfmt=",.3f"),
        f"\n- Order items where `sale_price` differs from catalogue `retail_price`: **{price_diff:,}** of {len(oi):,}",
        f"- Inventory items where `cost` differs from catalogue `cost`: **{cost_diff:,}** of {len(ii):,}",
        f"- Denormalised attribute mismatches (inventory_items vs products): {attr_mismatch}",
        f"- Products with cost >= retail price: {int((p.cost >= p.retail_price).sum())}; zero/negative price: {int((p.retail_price <= 0).sum())}",
    ]
    if price_diff == 0:
        issues.append("Every order item sells at exactly the catalogue retail price (no historical discounting). "
                      "Product ASP therefore equals `retail_price`, and gross margin is fixed per product (1 - cost/retail). "
                      "Margin rules effectively filter on catalogue economics, not on sales behaviour.")
    if cost_diff == 0:
        issues.append("Inventory-item cost always equals catalogue cost, so the item-level vs catalogue cost choice "
                      "does not change COGS. The model still uses inventory-item cost, which stays correct if costs ever diverge.")
    return "\n".join(text) + "\n", issues, p


def status_time_section(data) -> tuple[str, list[str]]:
    o, oi, ii = data["orders"], data["order_items"], data["inventory_items"]
    issues = []
    st = pd.concat([o.status.value_counts().rename("orders"), oi.status.value_counts().rename("order_items")], axis=1)
    st["order_items_%"] = (st.order_items / st.order_items.sum() * 100).round(1)
    ts_presence = oi.groupby("status")[["shipped_at", "delivered_at", "returned_at"]].apply(lambda g: g.notna().mean()).round(2)

    ranges = []
    for name, cols in TIMESTAMP_COLS.items():
        for c in cols:
            s = data[name][c]
            ranges.append({"dataset": name, "column": c, "min": s.min(), "max": s.max(), "nulls": int(s.isna().sum())})
    ranges = pd.DataFrame(ranges)

    chk = {
        "order_items: shipped_at < created_at": int((oi.shipped_at < oi.created_at).sum()),
        "order_items: delivered_at < shipped_at": int((oi.delivered_at < oi.shipped_at).sum()),
        "order_items: returned_at < delivered_at": int((oi.returned_at < oi.delivered_at).sum()),
        "orders: shipped_at < created_at": int((o.shipped_at < o.created_at).sum()),
        "inventory_items: sold_at < created_at": int((ii.sold_at < ii.created_at).sum()),
        "inventory_items: sold_at NULL (unsold - legitimate)": int(ii.sold_at.isna().sum()),
        "order_items created after last order (2024-01-17 19:46)": int((oi.created_at > o.created_at.max()).sum()),
    }
    daily = oi.groupby(oi.created_at.dt.date).size().tail(12).rename("order_items").to_frame()
    daily["orders"] = o.groupby(o.created_at.dt.date).size()
    monthly = oi.groupby(oi.created_at.dt.strftime("%Y-%m")).size()

    text = [
        "## 4. Order statuses and historical dates\n",
        md(st.reset_index().rename(columns={"index": "status"}), floatfmt=",.1f"),
        "\n**Timestamp presence by order-item status** (share non-null)\n",
        md(ts_presence.reset_index(), floatfmt=".2f"),
        "\n**Date ranges (UTC)**\n",
        md(ranges, floatfmt=",.0f"),
        "\n**Timestamp consistency checks**\n",
        md(pd.DataFrame(list(chk.items()), columns=["check", "rows"]), floatfmt=",.0f"),
        "\n**Last 12 days of activity** (by created date)\n",
        md(daily.reset_index().rename(columns={"created_at": "date"}), floatfmt=",.0f"),
        f"\n**Order items per year:** {oi.groupby(oi.created_at.dt.year).size().to_dict()}",
        f"\n**Last 6 months of order items:** {monthly.tail(6).to_dict()}\n",
    ]
    issues.append(f"{chk['order_items: shipped_at < created_at']:,} order items have `shipped_at` earlier than the item's `created_at`. "
                  "Shipping dates come from the order, and item `created_at` is offset from the order by -4h to +4 days. Not a sales-date "
                  "problem: the model uses `order_items.created_at` as the sales date (it matches inventory `sold_at` exactly).")
    issues.append(f"Orders end at {o.created_at.max():%Y-%m-%d %H:%M} UTC, but {chk['order_items created after last order (2024-01-17 19:46)']:,} "
                  "order items carry later timestamps (up to 2024-01-21), and some delivered/returned timestamps fall after the "
                  "dataset snapshot. Item dates are only complete up to 2024-01-16. **Analysis date: 2024-01-17 00:00 UTC.**")
    issues.append("Order-item volume grows strongly over time (generator behaviour): January 2024 has more items than any earlier month. "
                  "Trends reflect simulated growth, not real demand.")
    return "\n".join(text) + "\n", issues


def basket_section(data) -> tuple[str, list[str]]:
    o = data["orders"]
    b = o.num_of_item.value_counts().sort_index().rename("orders").to_frame()
    b["share_%"] = (b.orders / b.orders.sum() * 100).round(2)
    ge5 = (o.num_of_item >= 5).mean()
    text = ["## 5. Basket size (items per order)\n", md(b.reset_index(), floatfmt=(".0f", ",.0f", ".2f")),
            f"\nOrders with 5 or more items: **{ge5:.2%}**. Max basket size: {o.num_of_item.max()}.\n"]
    issues = [f"Only {ge5:.2%} of orders contain 5+ items (max {o.num_of_item.max()}). The data cannot support analysis of historical "
              "5-item promotion redemption, so the project focuses on eligibility and assortment monitoring, not uplift."]
    return "\n".join(text), issues


def product_metrics(data, p: pd.DataFrame) -> pd.DataFrame:
    """Per-product metrics as of ANALYSIS_DATE. Sales and inventory are aggregated separately and then joined."""
    oi, ii = data["order_items"], data["inventory_items"]
    start = ANALYSIS_DATE - pd.Timedelta(days=WINDOW_DAYS)
    valid = oi[oi.status.isin(VALID_SALE_STATUSES)]
    win = valid[(valid.created_at >= start) & (valid.created_at < ANALYSIS_DATE)]
    sales30 = win.groupby("product_id").agg(units_sold_30d=("id", "size"), revenue_30d=("sale_price", "sum"))
    hist = valid[valid.created_at < ANALYSIS_DATE].groupby("product_id").agg(units_sold_lifetime=("id", "size"))
    for d in (90, 180):
        w = valid[(valid.created_at >= ANALYSIS_DATE - pd.Timedelta(days=d)) & (valid.created_at < ANALYSIS_DATE)]
        hist[f"units_sold_{d}d"] = w.groupby("product_id").size()
    on_hand = ii[(ii.created_at <= ANALYSIS_DATE) & (ii.sold_at.isna() | (ii.sold_at > ANALYSIS_DATE))]
    inv = on_hand.groupby("product_id").size().rename("available_inventory")

    m = p.set_index("id").join([sales30, hist, inv])
    fill = ["units_sold_30d", "revenue_30d", "units_sold_lifetime", "units_sold_90d", "units_sold_180d", "available_inventory"]
    m[fill] = m[fill].fillna(0)
    m["asp_30d"] = m.revenue_30d / m.units_sold_30d.replace(0, np.nan)
    m["post_discount_margin"] = (m.gross_margin - DISCOUNT) / (1 - DISCOUNT)
    m["days_of_cover"] = m.available_inventory / (m.units_sold_30d / WINDOW_DAYS).replace(0, np.nan)
    return m


def product_section(m: pd.DataFrame, data) -> tuple[str, list[str]]:
    p = data["products"]
    issues = []
    dims = pd.DataFrame({
        "attribute": ["products", "SKUs", "categories", "brands", "departments", "distribution centres"],
        "distinct": [p.id.nunique(), p.sku.nunique(), p.category.nunique(), p.brand.nunique(),
                     p.department.nunique(), p.distribution_center_id.nunique()],
    })
    dept = p.groupby("department").agg(products=("id", "size"), categories=("category", "nunique"), brands=("brand", "nunique"))
    top_brands = p.brand.value_counts().head(10).rename("products").to_frame()
    act = pd.concat([
        describe(m.available_inventory.rename("available_inventory @ analysis date")),
        describe(m.units_sold_30d.rename("units_sold_30d")),
        describe(m.units_sold_90d.rename("units_sold_90d")),
        describe(m.units_sold_180d.rename("units_sold_180d")),
        describe(m.units_sold_lifetime.rename("units_sold_lifetime")),
        describe(m.days_of_cover.rename("days_of_cover (sellers only)")),
    ])
    thresholds = pd.DataFrame({
        "units >= n": [1, 2, 3],
        "30d": [(m.units_sold_30d >= n).sum() for n in (1, 2, 3)],
        "90d": [(m.units_sold_90d >= n).sum() for n in (1, 2, 3)],
        "180d": [(m.units_sold_180d >= n).sum() for n in (1, 2, 3)],
    })
    inv_t = pd.DataFrame({"available_inventory >= n": [3, 5, 8, 10],
                          "products": [(m.available_inventory >= n).sum() for n in (3, 5, 8, 10)]})
    inv_t["share_%"] = (inv_t.products / len(m) * 100).round(1)

    nulls = {
        "products.brand missing": int(p.brand.isna().sum()),
        "products.name missing": int(p.name.isna().sum()),
        "products.sku duplicated": int(p.sku.duplicated().sum()),
        "products with zero inventory at analysis date": int((m.available_inventory == 0).sum()),
        "products with no valid sale before analysis date": int((m.units_sold_lifetime == 0).sum()),
    }
    text = [
        f"## 6. Products, inventory and sales activity (as of {ANALYSIS_DATE:%Y-%m-%d}, {WINDOW_DAYS}-day window)\n",
        md(dims, floatfmt=",.0f"),
        "\n**Departments**\n", md(dept.reset_index(), floatfmt=",.0f"),
        "\n**Top 10 brands by product count**\n", md(top_brands.reset_index(), floatfmt=",.0f"),
        "\n**Per-product activity distributions**\n",
        md(act.reset_index().rename(columns={"index": "measure"}), floatfmt=",.2f"),
        "\n**Products meeting a minimum-units threshold, by window**\n", md(thresholds, floatfmt=",.0f"),
        "\n**Products meeting a minimum-inventory threshold**\n", md(inv_t, floatfmt=",.1f"),
        "\n**Product-level gaps**\n", md(pd.DataFrame(list(nulls.items()), columns=["check", "rows"]), floatfmt=",.0f"),
    ]
    issues.append(f"Sales are very sparse per product: only {(m.units_sold_30d >= 1).mean():.1%} of products sold 1+ valid unit in the "
                  f"30-day window and {(m.units_sold_30d >= 2).mean():.1%} sold 2+. A 30-day minimum above 1 unit would exclude almost the "
                  "whole catalogue.")
    issues.append(f"Inventory is a few units per product (median {m.available_inventory.median():.0f}, p90 "
                  f"{m.available_inventory.quantile(.9):.0f}). Each inventory row is one physical unit, not a daily snapshot.")
    issues.append("Cancelled and returned order items also have a sold inventory unit (`sold_at` set), and the data never puts a "
                  "unit back into stock. Available inventory is therefore a conservative, dataset-derived estimate.")
    if nulls["products.brand missing"] or nulls["products.name missing"]:
        issues.append(f"Missing product attributes: brand {nulls['products.brand missing']}, name {nulls['products.name missing']}. "
                      "ETL action: replace with 'Unknown' in dimensions, don't reject.")
    return "\n".join(text) + "\n", issues


def category_profile(m: pd.DataFrame) -> pd.DataFrame:
    g = m.groupby("category")
    cp = pd.DataFrame({
        "product_count": g.size(),
        "department_mix": g.department.agg(lambda s: "/".join(sorted(s.unique()))),
        "min_price": g.retail_price.min(),
        "p10_price": g.retail_price.quantile(0.10),
        "p25_price": g.retail_price.quantile(0.25),
        "median_price": g.retail_price.median(),
        "p75_price": g.retail_price.quantile(0.75),
        "p90_price": g.retail_price.quantile(0.90),
        "max_price": g.retail_price.max(),
        "avg_gross_margin_simple": g.gross_margin.mean(),
        "gross_margin_weighted_30d": g.apply(lambda d: 1 - (d.revenue_30d * (1 - d.gross_margin)).sum() / d.revenue_30d.sum()
                                             if d.revenue_30d.sum() else np.nan, include_groups=False),
        "share_margin_ge_25pct": g.gross_margin.apply(lambda s: (s >= 0.25).mean()),
        "median_inventory": g.available_inventory.median(),
        "avg_units_sold_30d": g.units_sold_30d.mean(),
        "share_sold_30d": g.units_sold_30d.apply(lambda s: (s >= 1).mean()),
        "avg_units_sold_90d": g.units_sold_90d.mean(),
        "revenue_30d": g.revenue_30d.sum(),
    }).sort_values("median_price")
    return cp


def main() -> None:
    started = datetime.now(timezone.utc)
    data = load()
    issues: list[str] = []
    sections = [structure_section(data)]
    for fn in (key_section,):
        t, i = fn(data); sections.append(t); issues += i
    t, i, p = pricing_section(data); sections.append(t); issues += i
    for fn in (status_time_section, basket_section):
        t, i = fn(data); sections.append(t); issues += i
    m = product_metrics(data, p)
    t, i = product_section(m, data); sections.append(t); issues += i

    cp = category_profile(m)
    OUTPUTS.mkdir(exist_ok=True)
    cp.round(4).to_csv(OUTPUTS / "category_profile.csv")
    show = cp[["product_count", "department_mix", "p25_price", "median_price", "p75_price", "max_price",
               "avg_gross_margin_simple", "median_inventory", "avg_units_sold_30d", "share_sold_30d"]]
    sections.append("## 7. Category profile\n\nFull table: `outputs/category_profile.csv`. Sorted by median retail price.\n\n"
                    + md(show.reset_index(), floatfmt=",.2f") + "\n")

    header = [
        "# Data profile - theLook e-commerce source data\n",
        f"Generated by `src/profile_data.py` on {started:%Y-%m-%d %H:%M} UTC from the original files in `data/raw/`.",
        "Source: *Looker Ecommerce BigQuery Dataset* on Kaggle (mustafakeser4/looker-ecommerce-bigquery-dataset, v1, "
        "2024-01-18), an export of Google's synthetic **theLook eCommerce** BigQuery public dataset. Kaggle lists the licence "
        "as \"Unknown\". All records are synthetic.\n",
        f"Profiling parameters: analysis date `{ANALYSIS_DATE:%Y-%m-%d}` (00:00 UTC), {WINDOW_DAYS}-day window "
        f"`{ANALYSIS_DATE - pd.Timedelta(days=WINDOW_DAYS):%Y-%m-%d}` to `{ANALYSIS_DATE - pd.Timedelta(days=1):%Y-%m-%d}`, "
        f"valid sale statuses {VALID_SALE_STATUSES}.\n",
        "## Key data quality findings\n",
        "\n".join(f"{n}. {x}" for n, x in enumerate(issues, 1)) + "\n",
    ]
    DOCS.mkdir(exist_ok=True)
    (DOCS / "data_profile.md").write_text("\n".join(header + sections), encoding="utf-8")
    print(f"Wrote docs/data_profile.md and outputs/category_profile.csv "
          f"({len(cp)} categories, {len(m):,} products) in {(datetime.now(timezone.utc) - started).total_seconds():.1f}s")


if __name__ == "__main__":
    main()
