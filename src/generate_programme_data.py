"""
Simulate programme enrolment (the source data has no promotional programme).

Method (historically informed, fixed seed):
  1. Evaluate every product against the configured rules at a past review date
     (LAUNCH_REVIEW_DATE, 30-day window before it), using only the original source data.
  2. Enrol products with a probability that depends on that historical result:
        eligible at launch                      -> ENROL_P_ELIGIBLE
        enabled category but ineligible         -> ENROL_P_ENABLED_INELIGIBLE  (e.g. vendor opt-in, manual override)
        disabled category                       -> ENROL_P_DISABLED            (rare mis-enrolment)
  3. Enrolment dates are spread across the launch quarter; a small share of enrolments is later Withdrawn.
Because sales, inventory and the rules evolve between the launch review and the analysis date,
the simulation naturally produces all four eligibility/enrolment combinations.

Output: data/generated/programme_enrolment.csv  (one row per product ever enrolled)
Original sales, product and inventory records are read only and never modified.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from common import GENERATED, RAW, evaluate_eligibility, load_config, product_metrics, rules_frame

SEED = 20240117
LAUNCH_REVIEW_DATE = pd.Timestamp("2023-10-01", tz="UTC")
ENROLMENT_WINDOW_END = pd.Timestamp("2023-12-31", tz="UTC")
ENROL_P_ELIGIBLE = 0.80
ENROL_P_ENABLED_INELIGIBLE = 0.10
ENROL_P_DISABLED = 0.02
WITHDRAWN_SHARE = 0.05


def load_sources() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    p = pd.read_csv(RAW / "products.csv").rename(columns={"id": "product_id"})
    oi = pd.read_csv(RAW / "order_items.csv", usecols=["product_id", "status", "created_at", "sale_price"])
    ii = pd.read_csv(RAW / "inventory_items.csv", usecols=["product_id", "created_at", "sold_at"])
    oi["created_at"] = pd.to_datetime(oi.created_at, utc=True, format="mixed")
    ii["created_at"] = pd.to_datetime(ii.created_at, utc=True, format="mixed")
    ii["sold_at"] = pd.to_datetime(ii.sold_at, utc=True, format="mixed")
    return p, oi, ii


def main() -> None:
    cfg = load_config()
    rules = rules_frame(cfg)
    a = cfg["analysis"]
    p, oi, ii = load_sources()

    hist = product_metrics(p, oi, ii, LAUNCH_REVIEW_DATE, a["sales_window_days"], a["valid_sale_statuses"])
    hist_eligible = evaluate_eligibility(hist, rules)
    enabled = hist.category.map(rules.set_index("category").category_enabled).fillna(False).astype(bool)

    prob = np.where(hist_eligible, ENROL_P_ELIGIBLE, np.where(enabled, ENROL_P_ENABLED_INELIGIBLE, ENROL_P_DISABLED))
    rng = np.random.default_rng(SEED)
    enrolled_ids = hist.index[rng.random(len(hist)) < prob]

    n = len(enrolled_ids)
    span_days = (ENROLMENT_WINDOW_END - LAUNCH_REVIEW_DATE).days
    enrol = pd.DataFrame({
        "product_id": enrolled_ids,
        "programme_id": cfg["programme"]["programme_id"],
        "enrolment_date": (LAUNCH_REVIEW_DATE + pd.to_timedelta(rng.integers(0, span_days + 1, n), unit="D")).strftime("%Y-%m-%d"),
        "enrolment_status": np.where(rng.random(n) < WITHDRAWN_SHARE, "Withdrawn", "Active"),
        "discount_percentage": rules.discount_percentage.iloc[0],
    }).sort_values("product_id")

    GENERATED.mkdir(parents=True, exist_ok=True)
    enrol.to_csv(GENERATED / "programme_enrolment.csv", index=False)

    # Sanity check against *current* eligibility: all four quadrants must exist.
    now = product_metrics(p, oi, ii, pd.Timestamp(a["analysis_date"], tz="UTC"), a["sales_window_days"], a["valid_sale_statuses"])
    current = evaluate_eligibility(now, rules)
    active = set(enrol.loc[enrol.enrolment_status == "Active", "product_id"])
    is_enrolled = current.index.isin(list(active))
    quadrants = pd.crosstab(pd.Series(current.values, name="eligible_now"), pd.Series(is_enrolled, name="enrolled_active"))
    print(f"Historical review {LAUNCH_REVIEW_DATE:%Y-%m-%d}: {int(hist_eligible.sum()):,} eligible products")
    print(f"Wrote {len(enrol):,} enrolment rows ({enrol.enrolment_status.value_counts().to_dict()}) "
          f"to data/generated/programme_enrolment.csv")
    print("Current eligibility vs active enrolment (Python preview):\n", quadrants)
    assert quadrants.shape == (2, 2) and (quadrants.values > 0).all(), "simulation must cover all four quadrants"


if __name__ == "__main__":
    main()
