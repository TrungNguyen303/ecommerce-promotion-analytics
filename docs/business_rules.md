# Business rules - programme eligibility

Values are stored in `config/eligibility_rules.json` (one row per category) and loaded to `staging.eligibility_rules`.
Evidence: `docs/data_profile.md`, `outputs/category_profile.csv`. Analysis date 2024-01-17, 30-day window 2023-12-18 to 2024-01-16.

## Programme

Customers get a **5%** discount when they buy five qualifying items. The programme is fictional, and the retailer funds the discount in full.

## Thresholds (same values for every enabled category)

| Rule | Value | Starting assumption | Why this value |
|---|---|---|---|
| `category_enabled` | 14 categories with median retail price **< $40** | Affordable categories | Accessories, Active, Intimates, Jumpsuits & Rompers, Leggings, Maternity, Plus, Shorts, Skirts, Sleep & Lounge, Socks, Socks & Hosiery, Tops & Tees, Underwear. Coats, suits, jeans, dresses etc. (median $50-$123) are disabled. These are existing source categories; none are invented. |
| `minimum_asp` | **$5.00** | - | Excludes near-zero catalogue prices (min $0.02) that are almost certainly data artefacts. Removes about 1% of products in enabled categories. |
| `maximum_asp` | **$50.00** | Low-priced products | About the p75-p80 price of the affordable categories. A 5-item basket stays under about $250. Removes 21% of products in enabled categories. |
| `minimum_gross_margin` | **40%** | ~25% | No product has a margin below 33% (median 51%), so a 25% floor would filter nothing. 40% sits near the catalogue p10 (41.4%). It removes 8.8% of products in enabled categories, mainly in the structurally low-margin Socks, Leggings and Tops & Tees. |
| `minimum_post_discount_margin` | **35%** | ~15% | Estimated as (GM - 0.05) / 0.95. A 15% floor would filter nothing (the lowest possible value is 29.5%). At a 5% discount, 35% is slightly looser than the 40% GM rule, so it never fails alone. It's kept as a **guardrail**: if `discount_percentage` rises to about 10%, it becomes the binding rule. |
| `minimum_available_inventory` | **5 units** | Based on distribution | Median on-hand is 10 units and p10 is 5. Five units is enough to fill one full 5-item basket of a single product. Removes 9.3% of products in enabled categories. A 100-unit rule would exclude every product. |
| `minimum_units_sold_30d` | **1 unit** | Based on observed activity | Sales are sparse: 64% of products sold nothing in the window, 35.8% sold 1+, 7.4% sold 2+, 1.2% sold 3+. Any threshold above 1 would empty the programme. This is the strictest rule (it removes 65%). |
| `discount_percentage` | **0.05** | 5% | Programme definition. |

### Result at these values (first Python estimate)

- **3,810 eligible products**: 13.1% of the 29,120 products and 23.6% of the 16,166 products in enabled categories.
- Products in enabled categories by number of failed rules: 0 failed: 3,810 · 1: 8,014 · 2: 3,423 · 3: 774 · 4+: 145. There are enough multi-rule failures to make the exclusion-reason analysis meaningful.
- Eligibility rate by category ranges from 9.6% (Leggings) to 38.2% (Underwear).
- Eligible products have a median of 12 units on hand, a median ASP of $25.00 and a median gross margin of 51.6%.

### Alternative considered: 90-day sales window with 2+ units

This gives 2,690 eligible products (16.6% of enabled categories). It's a more stable demand signal. I kept the 30-day window because the programme reviews eligibility monthly, but the metrics function takes the window as a parameter, so switching later is a config change.

## Definitions the rules depend on

- **Valid sale:** an order item with status `Complete`, `Shipped` or `Processing`. `Cancelled` and `Returned` are excluded. `Processing` is included because 20% of items are in that state, and excluding it would understate the most recent days of the window.
- **Sales date:** `order_items.created_at`. It equals the sold unit's `inventory_items.sold_at` exactly.
- **ASP:** revenue / units in the window. In this dataset it always equals `retail_price`, because no item ever sold below list. Products with no sales in the window have no ASP. They fail the sales rule, and the ASP rule then falls back to `retail_price` so their other rule flags are still informative.
- **Available inventory:** inventory rows with `created_at <= analysis timestamp` and (`sold_at` NULL or `> analysis timestamp`). This is an estimate: cancelled and returned units never go back into stock in the source data.

## Primary-exclusion-reason priority

The first failing rule in this order becomes the primary reason: Excluded category → Missing commercial data → Missing inventory data → ASP below minimum → ASP above maximum → Insufficient gross margin → Insufficient post-discount margin → Insufficient historical sales → Insufficient inventory.

Structural reasons (category, data, price, margin) come before operational ones (sales, stock). A product that is too expensive won't become eligible by selling more next month, so price is the more useful reason to report. All individual rule flags and `failed_rule_count` are kept for products that fail several rules.

At 2024-01-17 the engine (T-SQL) finds **3,816 eligible products**. That's 6 more than the earlier Python estimate of 3,810: those 6 have a margin of exactly 40.0%, and binary floating point had wrongly failed them against the inclusive ≥ 40% rule. Python now rounds the same way as the database's DECIMAL types.

## Simulated programme enrolment (assumptions)

The source data has no promotional programme. `src/generate_programme_data.py` creates `data/generated/programme_enrolment.csv` (seed 20240117):

- **Launch review:** the same rules are evaluated as of **2023-10-01** (30-day window before it) using only original source data. 1,936 products were eligible then.
- **Enrolment probability:** 80% if eligible at launch · 10% if the category is enabled but the product was ineligible (e.g. vendor opt-in or manual override) · 2% if the category is disabled (mis-enrolment).
- **Enrolment dates** are spread uniformly from 2023-10-01 to 2023-12-31. 5% of enrolments are `Withdrawn`, and only `Active` counts as currently enrolled.
- **Result:** 3,241 enrolment rows, 3,097 of them Active. Compared with eligibility at 2024-01-17, the T-SQL engine gives ADD 2,981 · KEEP 835 · REMOVE 2,262 · EXCLUDE 23,042, and the independent Python check matches it product for product. REMOVE is large mainly because the 30-day sales rule is volatile when products sell under one unit a month. That's a real property of this dataset, and the dashboard presents it as such.
- Original sales, product and inventory records are never modified.
