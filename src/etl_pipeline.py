"""
ETL pipeline: source CSV/JSON files -> validated DataFrames -> SQL Server staging schema.

Extract   products, orders, order_items, inventory_items (data/raw), programme_enrolment (data/generated),
          eligibility_rules (config/eligibility_rules.json)
Transform column standardisation, type conversion, UTC timestamp normalisation, exact-duplicate removal,
          conflicting-duplicate / PK / FK / missing-value / monetary / timestamp validation,
          re-derivation of the sold inventory unit for each order item.
          Invalid rows go to data/rejected/<table>_rejected.csv with a reject_reason.
Load      full refresh of staging.* inside ONE transaction (DELETE children->parents, INSERT parents->children,
          row-count verification before COMMIT). Rerunning never duplicates rows; a failure rolls back completely.
          Incremental loading is NOT implemented.

Run:  .venv/bin/python src/etl_pipeline.py            (transform + load)
      .venv/bin/python src/etl_pipeline.py --dry-run  (transform + validation only, no database)
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

import numpy as np
import pandas as pd
from sqlalchemy import text

from common import CONFIG, GENERATED, LOGS, RAW, REJECTED, load_config

log = logging.getLogger("etl")

LOAD_ORDER = ["products", "orders", "inventory_items", "order_items", "programme_enrolment", "eligibility_rules"]
VALID_STATUSES = {"Complete", "Shipped", "Processing", "Cancelled", "Returned"}
CHUNK = 20_000


# ----------------------------------------------------------------------------------------------
# Bookkeeping
# ----------------------------------------------------------------------------------------------
@dataclass
class TableStats:
    source_table: str
    started_at: str = ""
    finished_at: str = ""
    input_rows: int = 0
    duplicate_rows: int = 0
    rejected_rows: int = 0
    accepted_rows: int = 0
    loaded_rows: int = 0
    warnings: list[str] = field(default_factory=list)


class Validator:
    """Splits a DataFrame into accepted rows and rejected rows (first failing reason wins)."""

    def __init__(self, table: str, stats: TableStats):
        self.table, self.stats = table, stats
        self.rejected: list[pd.DataFrame] = []

    def reject(self, df: pd.DataFrame, mask: pd.Series, reason: str) -> pd.DataFrame:
        mask = mask.fillna(False).astype(bool)
        n = int(mask.sum())
        if n:
            bad = df[mask].copy()
            bad.insert(0, "reject_reason", reason)
            self.rejected.append(bad)
            log.warning("%s: rejected %s rows (%s)", self.table, f"{n:,}", reason)
        return df[~mask]

    def warn(self, message: str) -> None:
        self.stats.warnings.append(message)
        log.warning("%s: %s", self.table, message)

    def rejected_frame(self) -> pd.DataFrame:
        return pd.concat(self.rejected, ignore_index=True) if self.rejected else pd.DataFrame()


# ----------------------------------------------------------------------------------------------
# Generic transformation steps
# ----------------------------------------------------------------------------------------------
def standardise_columns(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [re.sub(r"[^0-9a-z]+", "_", c.strip().lower()).strip("_") for c in df.columns]
    return df


def drop_exact_duplicates(df: pd.DataFrame, v: Validator) -> pd.DataFrame:
    n = int(df.duplicated().sum())
    v.stats.duplicate_rows = n
    if n:
        log.warning("%s: removed %s exact duplicate rows", v.table, f"{n:,}")
    return df.drop_duplicates()


def validate_keys(df: pd.DataFrame, pk: list[str], v: Validator) -> pd.DataFrame:
    df = v.reject(df, df[pk].isna().any(axis=1), "missing_primary_key")
    # After exact duplicates are gone, any repeated key has conflicting attribute values: reject every copy,
    # because there is no reliable way to choose the correct version.
    return v.reject(df, df.duplicated(pk, keep=False), "conflicting_duplicate_key")


def to_numeric(df: pd.DataFrame, cols: list[str], v: Validator, integer: bool = False) -> pd.DataFrame:
    df = df.copy()
    for c in cols:
        raw = df[c]
        conv = pd.to_numeric(raw, errors="coerce")
        df = v.reject(df.assign(**{c: conv}), raw.notna() & conv.isna(), f"invalid_number:{c}")
        if integer:
            frac = df[c].notna() & (df[c] % 1 != 0)
            df = v.reject(df, frac, f"non_integer:{c}")
            df[c] = df[c].astype("Int64")
    return df


def to_utc_timestamp(df: pd.DataFrame, cols: list[str], v: Validator) -> pd.DataFrame:
    """Parse ISO timestamps (mixed precision, +00:00 offsets), normalise to UTC, store tz-naive for DATETIME2."""
    df = df.copy()
    for c in cols:
        raw = df[c]
        conv = pd.to_datetime(raw, utc=True, errors="coerce", format="mixed")
        df = v.reject(df.assign(**{c: conv}), raw.notna() & conv.isna(), f"invalid_timestamp:{c}")
        df[c] = df[c].dt.tz_convert("UTC").dt.tz_localize(None)
    return df


def require(df: pd.DataFrame, cols: list[str], v: Validator) -> pd.DataFrame:
    for c in cols:
        df = v.reject(df, df[c].isna() | (df[c].astype(str).str.strip() == ""), f"missing_required:{c}")
    return df


def validate_money(df: pd.DataFrame, cols: dict[str, int], v: Validator) -> pd.DataFrame:
    """Reject negative amounts; zero is a valid value and is preserved. Round float artefacts."""
    df = df.copy()
    for c, decimals in cols.items():
        df = v.reject(df, df[c] < 0, f"negative_amount:{c}")
        df[c] = df[c].round(decimals)
    return df


def validate_fk(df: pd.DataFrame, col: str, parent_keys: pd.Series, parent: str, v: Validator) -> pd.DataFrame:
    return v.reject(df, df[col].notna() & ~df[col].isin(parent_keys), f"orphan_fk:{col}->{parent}")


def finish(df: pd.DataFrame, v: Validator) -> pd.DataFrame:
    v.stats.rejected_rows = sum(len(r) for r in v.rejected)
    v.stats.accepted_rows = len(df)
    v.stats.finished_at = _now()
    log.info("%s: input=%s duplicates=%s rejected=%s accepted=%s", v.table, f"{v.stats.input_rows:,}",
             f"{v.stats.duplicate_rows:,}", f"{v.stats.rejected_rows:,}", f"{v.stats.accepted_rows:,}")
    return df.reset_index(drop=True)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _start(name: str, df: pd.DataFrame, stats: dict[str, TableStats]) -> Validator:
    st = TableStats(name, started_at=_now(), input_rows=len(df))
    stats[name] = st
    return Validator(name, st)


# ----------------------------------------------------------------------------------------------
# Extract
# ----------------------------------------------------------------------------------------------
def extract() -> dict[str, object]:
    files = {
        "products": RAW / "products.csv",
        "orders": RAW / "orders.csv",
        "order_items": RAW / "order_items.csv",
        "inventory_items": RAW / "inventory_items.csv",
        "programme_enrolment": GENERATED / "programme_enrolment.csv",
    }
    data: dict[str, object] = {}
    for name, path in files.items():
        if not path.exists():
            raise FileNotFoundError(f"Missing source file {path}")
        # Read as text: type conversion happens in Transform so invalid values can be detected and rejected.
        data[name] = pd.read_csv(path, dtype=str, keep_default_na=True)
        log.info("extract %s: %s rows from %s", name, f"{len(data[name]):,}", path.relative_to(path.parents[2]))
    data["eligibility_rules"] = load_config(CONFIG)
    log.info("extract eligibility_rules: %s rules from config/eligibility_rules.json", len(data["eligibility_rules"]["rules"]))
    return data


# ----------------------------------------------------------------------------------------------
# Transform - table specific
# ----------------------------------------------------------------------------------------------
def transform_products(df, stats):
    v = _start("products", df, stats)
    df = standardise_columns(df).rename(columns={"id": "product_id", "name": "product_name"})
    df = drop_exact_duplicates(df, v)
    df = to_numeric(df, ["product_id", "distribution_center_id"], v, integer=True)
    df = to_numeric(df, ["retail_price", "cost"], v)
    df = validate_keys(df, ["product_id"], v)
    df = require(df, ["sku", "category", "department", "retail_price", "cost", "distribution_center_id"], v)
    df = v.reject(df, df.sku.duplicated(keep=False), "duplicate_sku")
    df = validate_money(df, {"retail_price": 2, "cost": 4}, v)
    for c in ["product_name", "brand"]:   # legitimately missing descriptive attributes: keep the product
        if df[c].isna().any():
            v.warn(f"{int(df[c].isna().sum())} products without {c} kept (non-critical attribute)")
    cols = ["product_id", "sku", "product_name", "brand", "category", "department", "retail_price", "cost", "distribution_center_id"]
    return finish(df[cols], v), v


def transform_orders(df, stats):
    v = _start("orders", df, stats)
    df = standardise_columns(df)
    df = drop_exact_duplicates(df, v)
    df = to_numeric(df, ["order_id", "user_id", "num_of_item"], v, integer=True)
    df = validate_keys(df, ["order_id"], v)
    df = to_utc_timestamp(df, ["created_at", "shipped_at", "delivered_at", "returned_at"], v)
    df = require(df, ["user_id", "status", "created_at", "num_of_item"], v)
    df = v.reject(df, ~df.status.isin(VALID_STATUSES), "invalid_status")
    df = v.reject(df, df.num_of_item <= 0, "invalid_num_of_item")
    df = _validate_lifecycle(df, v)
    df = v.reject(df, df.shipped_at < df.created_at, "shipped_before_created")
    cols = ["order_id", "user_id", "status", "gender", "created_at", "shipped_at", "delivered_at", "returned_at", "num_of_item"]
    return finish(df[cols], v), v


def _validate_lifecycle(df: pd.DataFrame, v: Validator) -> pd.DataFrame:
    """NULL shipped/delivered/returned dates are legitimate for orders that have not reached that stage.
    They are invalid only when the status says the stage happened (or the dates are out of sequence)."""
    needs_ship = df.status.isin(["Shipped", "Complete", "Returned"])
    df = v.reject(df, needs_ship & df.shipped_at.isna(), "status_without_shipped_at")
    needs_delivery = df.status.isin(["Complete", "Returned"])
    df = v.reject(df, needs_delivery & df.delivered_at.isna(), "status_without_delivered_at")
    df = v.reject(df, (df.status == "Returned") & df.returned_at.isna(), "status_without_returned_at")
    df = v.reject(df, df.delivered_at < df.shipped_at, "delivered_before_shipped")
    return v.reject(df, df.returned_at < df.delivered_at, "returned_before_delivered")


def transform_inventory(df, stats, products):
    v = _start("inventory_items", df, stats)
    df = standardise_columns(df).rename(columns={"id": "inventory_item_id", "product_distribution_center_id": "distribution_center_id"})
    df = drop_exact_duplicates(df, v)
    df = to_numeric(df, ["inventory_item_id", "product_id", "distribution_center_id"], v, integer=True)
    df = to_numeric(df, ["cost", "product_retail_price"], v)
    df = validate_keys(df, ["inventory_item_id"], v)
    df = to_utc_timestamp(df, ["created_at", "sold_at"], v)   # sold_at NULL = unsold unit, kept
    df = require(df, ["product_id", "created_at", "cost", "distribution_center_id"], v)
    df = validate_money(df, {"cost": 4}, v)
    df = v.reject(df, df.sold_at < df.created_at, "sold_before_created")
    df = validate_fk(df, "product_id", products.product_id, "products", v)

    # The denormalised product_* attributes are checked against products, then dropped (products is the master).
    chk = df.merge(products, on="product_id", suffixes=("", "_p"))
    pairs = {"product_category": "category", "product_sku": "sku", "product_department": "department"}
    mism = {a: int((chk[a].astype(str) != chk[b].astype(str)).sum()) for a, b in pairs.items()}
    mism["product_retail_price"] = int((chk.product_retail_price.round(2) != chk.retail_price).sum())
    if any(mism.values()):
        v.warn(f"denormalised attribute mismatches vs products: {mism}")
    cols = ["inventory_item_id", "product_id", "created_at", "sold_at", "cost", "distribution_center_id"]
    return finish(df[cols], v), v


def transform_order_items(df, stats, orders, products, inventory):
    v = _start("order_items", df, stats)
    df = standardise_columns(df).rename(columns={"id": "order_item_id", "inventory_item_id": "source_inventory_item_id"})
    df = drop_exact_duplicates(df, v)
    df = to_numeric(df, ["order_item_id", "order_id", "user_id", "product_id", "source_inventory_item_id"], v, integer=True)
    df = to_numeric(df, ["sale_price"], v)
    df = validate_keys(df, ["order_item_id"], v)
    df = to_utc_timestamp(df, ["created_at", "shipped_at", "delivered_at", "returned_at"], v)
    df = require(df, ["order_id", "user_id", "product_id", "source_inventory_item_id", "status", "created_at", "sale_price"], v)
    df = v.reject(df, ~df.status.isin(VALID_STATUSES), "invalid_status")
    df = validate_money(df, {"sale_price": 2}, v)
    df = _validate_lifecycle(df, v)
    df = validate_fk(df, "order_id", orders.order_id, "orders", v)
    df = validate_fk(df, "product_id", products.product_id, "products", v)
    df = validate_fk(df, "source_inventory_item_id", inventory.inventory_item_id, "inventory_items", v)

    # Known generator quirk: shipped_at is taken from the order, while item created_at is offset from it.
    early = int((df.shipped_at < df.created_at).sum())
    if early:
        v.warn(f"{early:,} items have shipped_at before item created_at (order-level ship date); kept")

    # Re-derive the sold unit: the source inventory_item_id points to an unsold unit (see docs/data_profile.md).
    sold = inventory.loc[inventory.sold_at.notna(), ["inventory_item_id", "product_id", "sold_at"]]
    sold = sold[~sold.duplicated(["product_id", "sold_at"], keep=False)]   # ambiguous matches are not used
    df = df.merge(sold, left_on=["product_id", "created_at"], right_on=["product_id", "sold_at"], how="left").drop(columns="sold_at")
    df["inventory_item_id"] = df.inventory_item_id.astype("Int64")
    dup_link = df.inventory_item_id.notna() & df.inventory_item_id.duplicated(keep=False)
    df.loc[dup_link, "inventory_item_id"] = pd.NA
    unmatched = int(df.inventory_item_id.isna().sum())
    pointing_to_sold = int(df.source_inventory_item_id.isin(sold.inventory_item_id).sum())
    log.info("order_items: re-derived sold inventory unit for %s of %s items (%s unmatched); "
             "source inventory_item_id points to a sold unit for %s items",
             f"{len(df) - unmatched:,}", f"{len(df):,}", f"{unmatched:,}", f"{pointing_to_sold:,}")
    if unmatched:
        v.warn(f"{unmatched:,} items without a uniquely matching sold inventory unit (inventory_item_id NULL)")

    n_items = df.groupby("order_id").size()
    mism = int((orders.set_index("order_id").num_of_item.reindex(n_items.index) != n_items).sum())
    if mism:
        v.warn(f"{mism:,} orders where num_of_item differs from the number of order items")
    cols = ["order_item_id", "order_id", "user_id", "product_id", "source_inventory_item_id", "inventory_item_id", "status",
            "created_at", "shipped_at", "delivered_at", "returned_at", "sale_price"]
    return finish(df[cols], v), v


def transform_enrolment(df, stats, products):
    v = _start("programme_enrolment", df, stats)
    df = standardise_columns(df)
    df = drop_exact_duplicates(df, v)
    df = to_numeric(df, ["product_id"], v, integer=True)
    df = to_numeric(df, ["discount_percentage"], v)
    df = validate_keys(df, ["programme_id", "product_id"], v)
    raw_date = df.enrolment_date
    parsed = pd.to_datetime(raw_date, errors="coerce", format="%Y-%m-%d")
    df = v.reject(df.assign(enrolment_date=parsed), raw_date.notna() & parsed.isna(), "invalid_date:enrolment_date")
    df = require(df, ["programme_id", "enrolment_date", "enrolment_status", "discount_percentage"], v)
    df = v.reject(df, ~df.enrolment_status.isin(["Active", "Withdrawn"]), "invalid_enrolment_status")
    df = v.reject(df, ~df.discount_percentage.between(0, 1), "invalid_discount_percentage")
    df = validate_fk(df, "product_id", products.product_id, "products", v)
    df["enrolment_date"] = df.enrolment_date.dt.date
    cols = ["programme_id", "product_id", "enrolment_date", "enrolment_status", "discount_percentage"]
    return finish(df[cols], v), v


def transform_rules(cfg: dict, stats, products):
    """Rules are configuration: any invalid rule is a fatal error rather than a rejected row."""
    df = pd.DataFrame(cfg["rules"])
    v = _start("eligibility_rules", df, stats)
    expected = ["category", "category_enabled", "minimum_asp", "maximum_asp", "minimum_gross_margin",
                "minimum_available_inventory", "minimum_units_sold_30d", "minimum_post_discount_margin", "discount_percentage"]
    missing = [c for c in expected if c not in df.columns]
    errors = []
    if missing:
        errors.append(f"missing fields {missing}")
    else:
        if df.category.duplicated().any():
            errors.append("duplicate categories")
        if (df.minimum_asp > df.maximum_asp).any():
            errors.append("minimum_asp > maximum_asp")
        for c in ["minimum_gross_margin", "minimum_post_discount_margin", "discount_percentage"]:
            if not df[c].between(0, 1).all():
                errors.append(f"{c} outside 0..1")
        for c in ["minimum_available_inventory", "minimum_units_sold_30d", "minimum_asp"]:
            if (df[c] < 0).any():
                errors.append(f"negative {c}")
    if errors:
        raise ValueError(f"Invalid config/eligibility_rules.json: {'; '.join(errors)}")
    unknown = sorted(set(df.category) - set(products.category))
    absent = sorted(set(products.category) - set(df.category))
    if unknown:
        v.warn(f"rules for categories not in products: {unknown}")
    if absent:
        v.warn(f"product categories without a rule (treated as not enabled): {absent}")
    return finish(df[expected], v), v


def transform(data: dict) -> tuple[dict[str, pd.DataFrame], dict[str, TableStats]]:
    stats: dict[str, TableStats] = {}
    out: dict[str, pd.DataFrame] = {}
    validators: list[Validator] = []
    out["products"], v = transform_products(data["products"], stats); validators.append(v)
    out["orders"], v = transform_orders(data["orders"], stats); validators.append(v)
    out["inventory_items"], v = transform_inventory(data["inventory_items"], stats, out["products"]); validators.append(v)
    out["order_items"], v = transform_order_items(data["order_items"], stats, out["orders"], out["products"],
                                                  out["inventory_items"]); validators.append(v)
    out["programme_enrolment"], v = transform_enrolment(data["programme_enrolment"], stats, out["products"]); validators.append(v)
    out["eligibility_rules"], v = transform_rules(data["eligibility_rules"], stats, out["products"]); validators.append(v)

    REJECTED.mkdir(parents=True, exist_ok=True)
    for f in REJECTED.glob("*_rejected.csv"):   # full refresh: rejects reflect the latest run only
        f.unlink()
    for v in validators:
        rej = v.rejected_frame()
        if len(rej):
            rej.to_csv(REJECTED / f"{v.table}_rejected.csv", index=False)
    return out, stats


# ----------------------------------------------------------------------------------------------
# Load
# ----------------------------------------------------------------------------------------------
def load(frames: dict[str, pd.DataFrame], stats: dict[str, TableStats]) -> None:
    from db import get_engine

    engine = get_engine()
    try:
        with engine.begin() as conn:  # one transaction: commit only if every table loads and verifies
            for name in reversed(LOAD_ORDER):
                conn.execute(text(f"DELETE FROM staging.{name}"))
            log.info("load: cleared staging tables (full refresh)")
            for name in LOAD_ORDER:
                t0 = time.perf_counter()
                df = frames[name].astype(object).where(frames[name].notna(), None)
                df.to_sql(name, conn, schema="staging", if_exists="append", index=False, chunksize=CHUNK)
                loaded = conn.execute(text(f"SELECT COUNT_BIG(*) FROM staging.{name}")).scalar_one()
                if loaded != len(frames[name]):
                    raise RuntimeError(f"row count mismatch for staging.{name}: expected {len(frames[name])}, loaded {loaded}")
                stats[name].loaded_rows = int(loaded)
                log.info("load %s: %s rows in %.1fs", name, f"{loaded:,}", time.perf_counter() - t0)
    finally:
        engine.dispose()


def write_run_log(run_id: str, stats: dict[str, TableStats], status: str, error: str | None) -> None:
    """Persist the run summary in SQL Server (best effort: a logging failure must not hide the real error)."""
    try:
        from db import get_engine

        engine = get_engine()
        rows = [{"run_id": run_id, "source_table": s.source_table, "started_at": s.started_at[:19].replace("T", " "),
                 "finished_at": (s.finished_at or _now())[:19].replace("T", " "), "input_rows": s.input_rows,
                 "duplicate_rows": s.duplicate_rows, "rejected_rows": s.rejected_rows, "accepted_rows": s.accepted_rows,
                 "loaded_rows": s.loaded_rows, "status": status, "error_details": error} for s in stats.values()]
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO staging.etl_run_log (run_id, source_table, started_at, finished_at, input_rows, duplicate_rows, "
                "rejected_rows, accepted_rows, loaded_rows, status, error_details) VALUES (:run_id, :source_table, :started_at, "
                ":finished_at, :input_rows, :duplicate_rows, :rejected_rows, :accepted_rows, :loaded_rows, :status, :error_details)"),
                rows)
        engine.dispose()
    except Exception as exc:  # noqa: BLE001
        log.error("could not write staging.etl_run_log: %s", exc)


# ----------------------------------------------------------------------------------------------
# Orchestration
# ----------------------------------------------------------------------------------------------
def setup_logging(run_id: str) -> None:
    LOGS.mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in list(root.handlers):
        root.removeHandler(h)
    for h in (logging.FileHandler(LOGS / f"etl_{run_id}.log", encoding="utf-8"), logging.StreamHandler(sys.stdout)):
        h.setFormatter(fmt)
        root.addHandler(h)


def run(dry_run: bool = False) -> dict:
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    setup_logging(run_id)
    started, t0 = _now(), time.perf_counter()
    log.info("ETL run %s started (%s)", run_id, "dry run, no load" if dry_run else "full refresh")
    stats: dict[str, TableStats] = {}
    status, error = "Succeeded", None
    try:
        frames, stats = transform(extract())
        if not dry_run:
            load(frames, stats)
    except Exception as exc:  # noqa: BLE001
        status, error = "Failed", f"{type(exc).__name__}: {exc}"
        log.exception("ETL run %s failed", run_id)
    duration = round(time.perf_counter() - t0, 1)
    summary = {"run_id": run_id, "status": status, "dry_run": dry_run, "started_at": started, "finished_at": _now(),
               "duration_seconds": duration, "error": error, "tables": [asdict(s) for s in stats.values()]}
    (LOGS / f"etl_{run_id}_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    if not dry_run:
        write_run_log(run_id, stats, status, error)
    log.info("ETL run %s %s in %.1fs", run_id, status.lower(), duration)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="transform and validate only; do not touch the database")
    summary = run(parser.parse_args().dry_run)
    sys.exit(0 if summary["status"] == "Succeeded" else 1)


if __name__ == "__main__":
    main()
