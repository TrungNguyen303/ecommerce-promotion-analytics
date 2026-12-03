# DAX measures

All measures live in a dedicated `_Measures` table, organised in display folders by reporting period. Table and column names match the `reporting` views.

## Three reporting periods: don't mix them

| Display folder | Source | Reporting period | Reacts to date slicers? | Reacts to product / eligibility slicers? |
|---|---|---|---|---|
| **1 Programme (current)** | `ProductEligibility` | Snapshot at the analysis date (2024-01-17 00:00 UTC) | **No** | Yes |
| **2 Current 30-day window** | `ProductEligibility` | Fixed window 2023-12-18 to 2024-01-16, measured as of the analysis date | **No** | Yes |
| **3 Historical sales** | `FactSales` | Whatever `DimDate` selects; all history if nothing is selected | **Yes** | Yes |

Rules that apply throughout:
- **Valid sale** means `Complete`, `Shipped` or `Processing`. Cancelled and returned items are excluded in every sales measure. One order item is one unit.
- **ASP and margins** always come from aggregated totals (`DIVIDE(SUM, SUM)`), never from averaging product-level percentages.
- **Post-discount margin and discount exposure** are hypothetical. They assume a 5% discount, funded entirely by the retailer, with costs unchanged and every sale redeemed. They are not observed promotional results.
- **Historical sales** of enrolled products describe past demand. They aren't promotional revenue and don't show any causal effect of the programme.

---

## 1 Programme (current)

```dax
Analysis Date =
-- Snapshot date of the eligibility evaluation. Use in titles: "Eligibility as of ..."
MAX ( ProductEligibility[analysis_date] )
```
Format `yyyy-mm-dd`.

```dax
Programme Discount =
-- Discount rate from the rules table (5%). EligibilityRules is not filtered by product slicers
-- (relationship is single-direction EligibilityRules -> DimProduct), so this stays constant.
MAX ( EligibilityRules[discount_percentage] )
```
Format percentage, 1 decimal.

```dax
Total Products =
-- Products in the current filter context (one ProductEligibility row per product).
COUNTROWS ( ProductEligibility )
```
Format whole number `#,0`.

```dax
Eligible Products =
CALCULATE ( [Total Products], ProductEligibility[is_eligible] = TRUE () )
```

```dax
Enrolled Products =
-- Currently enrolled = Active enrolment on or before the analysis date (Withdrawn counts as not enrolled).
CALCULATE ( [Total Products], ProductEligibility[is_enrolled] = TRUE () )
```

```dax
Eligible and Enrolled Products =
CALCULATE (
    [Total Products],
    ProductEligibility[is_eligible] = TRUE (),
    ProductEligibility[is_enrolled] = TRUE ()
)
```

```dax
Eligibility Rate =
-- Share of products in context that meet every rule.
DIVIDE ( [Eligible Products], [Total Products] )
```
Format percentage, 1 decimal.

```dax
Eligible Assortment Coverage =
-- Share of eligible products that are already enrolled (how much of the eligible assortment the programme covers).
DIVIDE ( [Eligible and Enrolled Products], [Eligible Products] )
```
Format percentage, 1 decimal.

```dax
Enrolled Assortment Compliance =
-- Share of enrolled products that still meet every rule (KEEP / enrolled).
DIVIDE ( [Eligible and Enrolled Products], [Enrolled Products] )
```
Format percentage, 1 decimal.

```dax
Enrolled Assortment Compliance (All Actions) =
-- Same as Enrolled Assortment Compliance, but ignores the Recommended action slicer.
-- Used on page 2, whose action slicer defaults to ADD + REMOVE (that selection contains no KEEP products,
-- so the plain measure would read 0%).
CALCULATE ( [Enrolled Assortment Compliance], REMOVEFILTERS ( ProductEligibility[recommended_action] ) )
```
Format percentage, 1 decimal.

```dax
Products to Add =
CALCULATE ( [Total Products], ProductEligibility[recommended_action] = "ADD" )
```

```dax
Products to Keep =
CALCULATE ( [Total Products], ProductEligibility[recommended_action] = "KEEP" )
```

```dax
Products to Remove =
CALCULATE ( [Total Products], ProductEligibility[recommended_action] = "REMOVE" )
```

```dax
Products to Exclude =
CALCULATE ( [Total Products], ProductEligibility[recommended_action] = "EXCLUDE" )
```

```dax
Ineligible Enrolled Products =
-- Same population as REMOVE, phrased as a risk KPI for page 2.
CALCULATE (
    [Total Products],
    ProductEligibility[is_eligible] = FALSE (),
    ProductEligibility[is_enrolled] = TRUE ()
)
```
All counts: format whole number `#,0`.

```dax
Recommendation Check =
-- Should always return 0: ADD + KEEP + REMOVE + EXCLUDE must equal Total Products in any context.
[Products to Add] + [Products to Keep] + [Products to Remove] + [Products to Exclude] - [Total Products]
```

---

### Rule pass rates (folder 1, used by the page 2 matrix)

```dax
Category Rule Pass Rate =
DIVIDE ( CALCULATE ( [Total Products], ProductEligibility[is_category_eligible] = TRUE () ), [Total Products] )
```

```dax
ASP Rule Pass Rate =
DIVIDE ( CALCULATE ( [Total Products], ProductEligibility[is_asp_eligible] = TRUE () ), [Total Products] )
```

```dax
Margin Rule Pass Rate =
-- Gross margin and post-discount margin rules together (the second is a guardrail at a 5% discount).
DIVIDE (
    CALCULATE (
        [Total Products],
        ProductEligibility[is_margin_eligible] = TRUE (),
        ProductEligibility[is_post_discount_margin_eligible] = TRUE ()
    ),
    [Total Products]
)
```

```dax
Sales Rule Pass Rate =
DIVIDE ( CALCULATE ( [Total Products], ProductEligibility[is_sales_eligible] = TRUE () ), [Total Products] )
```

```dax
Inventory Rule Pass Rate =
DIVIDE ( CALCULATE ( [Total Products], ProductEligibility[is_inventory_eligible] = TRUE () ), [Total Products] )
```
All five: format percentage, 0 decimals.

---

## 2 Current 30-day window (2023-12-18 to 2024-01-16, from ProductEligibility)

```dax
Units Sold 30D =
SUM ( ProductEligibility[units_sold_30d] )
```
Format `#,0`.

```dax
Sales Revenue 30D =
SUM ( ProductEligibility[revenue_30d] )
```
Format currency `$#,0`.

```dax
Cost of Goods Sold 30D =
SUM ( ProductEligibility[cogs_30d] )
```

```dax
Gross Product Profit 30D =
[Sales Revenue 30D] - [Cost of Goods Sold 30D]
```

```dax
Weighted ASP 30D =
DIVIDE ( [Sales Revenue 30D], [Units Sold 30D] )
```
Format currency, 2 decimals.

```dax
Weighted Gross Product Margin 30D =
-- Revenue-weighted: (revenue - COGS) / revenue over all products in context.
DIVIDE ( [Gross Product Profit 30D], [Sales Revenue 30D] )
```
Format percentage, 1 decimal.

```dax
Estimated Post-Discount Margin 30D =
-- Hypothetical: the programme discount applied to the 30-day weighted margin, with unchanged costs.
-- (GM - d) / (1 - d). Not observed promotional profitability.
VAR GM = [Weighted Gross Product Margin 30D]
VAR d = [Programme Discount]
RETURN
    IF ( NOT ISBLANK ( GM ), DIVIDE ( GM - d, 1 - d ) )
```
Format percentage, 1 decimal.

```dax
Estimated Discount Exposure 30D =
-- Full-redemption scenario: 5% of 30-day revenue. Not actual promotional spend.
SUM ( ProductEligibility[estimated_discount_exposure_30d] )
```
Format currency `$#,0`.

```dax
Available Inventory =
-- Units on hand at the analysis date (dataset-derived estimate: received, not yet sold).
SUM ( ProductEligibility[available_inventory] )
```
Format `#,0`.

```dax
Low-Stock Products =
-- In stock but below the category's minimum inventory rule (1 to 4 units with current rules).
CALCULATE ( [Total Products], ProductEligibility[inventory_status] = "Low stock" )
```

```dax
Out-of-Stock Products =
-- Products with inventory history but 0 units available at the analysis date.
CALCULATE ( [Total Products], ProductEligibility[inventory_status] = "Out of stock" )
```

```dax
Products Without Inventory Data =
-- Products with no inventory records at all (never stocked).
CALCULATE ( [Total Products], ProductEligibility[inventory_status] = "No inventory data" )
```

---

## 3 Historical sales (FactSales, follows DimDate)

```dax
Units Sold =
-- Valid units in the selected dates (all history when no date filter is applied).
CALCULATE ( SUM ( FactSales[units] ), FactSales[is_valid_sale] = TRUE () )
```
Format `#,0`.

```dax
Sales Revenue =
CALCULATE ( SUM ( FactSales[selling_price] ), FactSales[is_valid_sale] = TRUE () )
```
Format currency `$#,0`.

```dax
Cost of Goods Sold =
-- Cost of the sold inventory unit (all 181,759 items are linked to a unit; catalogue cost is only a fallback).
CALCULATE ( SUM ( FactSales[product_cost] ), FactSales[is_valid_sale] = TRUE () )
```
Format currency `$#,0`.

```dax
Gross Product Profit =
[Sales Revenue] - [Cost of Goods Sold]
```
Format currency `$#,0`.

```dax
Weighted ASP =
DIVIDE ( [Sales Revenue], [Units Sold] )
```
Format currency, 2 decimals.

```dax
Weighted Gross Product Margin =
DIVIDE ( [Gross Product Profit], [Sales Revenue] )
```
Format percentage, 1 decimal.

```dax
Estimated Post-Discount Margin =
-- Hypothetical scenario on historical sales in the selected period (see the definition above).
VAR GM = [Weighted Gross Product Margin]
VAR d = [Programme Discount]
RETURN
    IF ( NOT ISBLANK ( GM ), DIVIDE ( GM - d, 1 - d ) )
```
Format percentage, 1 decimal.

```dax
Estimated Discount Exposure =
-- Full-redemption scenario on historical revenue in the selected period.
[Sales Revenue] * [Programme Discount]
```
Format currency `$#,0`.

```dax
Sales Revenue (Enrolled Assortment) =
-- Historical revenue of products that are enrolled TODAY. The filter flows
-- ProductEligibility -> DimProduct (1:1, both) -> FactSales. This is past demand for the current assortment,
-- not promotional revenue: products were enrolled from Oct-Dec 2023, and earlier sales pre-date enrolment.
CALCULATE ( [Sales Revenue], ProductEligibility[is_enrolled] = TRUE () )
```

```dax
Units Sold (Enrolled Assortment) =
CALCULATE ( [Units Sold], ProductEligibility[is_enrolled] = TRUE () )
```

```dax
Cancelled and Returned Units =
-- Units excluded from completed sales in the selected dates.
CALCULATE ( SUM ( FactSales[units] ), FactSales[is_valid_sale] = FALSE () )
```

---

## 4 Formatting helpers (conditional formatting)

The palette was checked with a colour-vision validator. All action pairs separate for deuteranopia, protanopia and
tritanopia (worst ΔE 13.3; target ≥ 8). A first pure red/green version failed at ΔE 4.2.
Colour is never the only cue: the action name is always shown as text.

| Role | Mark colour (charts) | Cell tint (tables, with dark text) |
|---|---|---|
| ADD | `#4CA35A` | `#E3F1E5` |
| KEEP | `#1F5FA8` | `#E2EBF6` |
| REMOVE | `#B3261E` | `#F7E0DE` |
| EXCLUDE | `#B4BAC2` (neutral, recedes) | `#F0F2F4` |
| Warning (amber) | `#E8A200` | `#FCEFCF` |

```dax
Action Colour =
-- Mark colour for bars and columns split by action.
SWITCH (
    SELECTEDVALUE ( ProductEligibility[recommended_action] ),
    "ADD", "#4CA35A",
    "KEEP", "#1F5FA8",
    "REMOVE", "#B3261E",
    "EXCLUDE", "#B4BAC2"
)
```

```dax
Action Background =
-- Light tint behind the action text in tables; the text stays dark (#1B2A41) for readable contrast.
SWITCH (
    SELECTEDVALUE ( ProductEligibility[recommended_action] ),
    "ADD", "#E3F1E5",
    "KEEP", "#E2EBF6",
    "REMOVE", "#F7E0DE",
    "EXCLUDE", "#F0F2F4"
)
```

```dax
Margin Risk Background =
-- Red tint when the product's post-discount margin is below its category minimum.
-- Amber tint when it is within 3 points of the minimum.
-- Filters do not flow DimProduct -> EligibilityRules (single direction), so the threshold is looked up explicitly.
VAR m = SELECTEDVALUE ( ProductEligibility[estimated_post_discount_margin] )
VAR minimum =
    LOOKUPVALUE (
        EligibilityRules[minimum_post_discount_margin],
        EligibilityRules[category], SELECTEDVALUE ( DimProduct[category] )
    )
RETURN
    SWITCH (
        TRUE (),
        ISBLANK ( m ) || ISBLANK ( minimum ), BLANK (),
        m < minimum, "#F7E0DE",
        m < minimum + 0.03, "#FCEFCF",
        BLANK ()
    )
```
Use this in a table that has one product per row (e.g. `DimProduct[sku]`). On total rows it returns blank.

```dax
Inventory Risk Background =
SWITCH (
    SELECTEDVALUE ( ProductEligibility[inventory_status] ),
    "Out of stock", "#F7E0DE",
    "No inventory data", "#F7E0DE",
    "Low stock", "#FCEFCF",
    BLANK ()
)
```

```dax
Report Subtitle =
-- Dynamic page subtitle stating the reporting periods.
"Eligibility as of " & FORMAT ( [Analysis Date], "d mmm yyyy" )
    & "  ·  30-day window 18 Dec 2023 – 16 Jan 2024  ·  enrolment and programme are simulated"
```

---

## Measure index

| # | Measure | Name in model | Folder |
|---|---|---|---|
| 1 | Total Products | Total Products | 1 |
| 2 | Eligible Products | Eligible Products | 1 |
| 3 | Enrolled Products | Enrolled Products | 1 |
| 4 | Eligible and Enrolled Products | Eligible and Enrolled Products | 1 |
| 5 | Eligibility Rate | Eligibility Rate | 1 |
| 6 | Eligible Assortment Coverage | Eligible Assortment Coverage | 1 |
| 7-10 | Products to Add / Keep / Remove / Exclude | same names | 1 |
| 11 | Units Sold | Units Sold (historical) · Units Sold 30D (current) | 3 · 2 |
| 12 | Sales Revenue | Sales Revenue · Sales Revenue 30D | 3 · 2 |
| 13 | Cost of Goods Sold | Cost of Goods Sold · Cost of Goods Sold 30D | 3 · 2 |
| 14 | Gross Product Profit | Gross Product Profit · Gross Product Profit 30D | 3 · 2 |
| 15 | Weighted ASP | Weighted ASP · Weighted ASP 30D | 3 · 2 |
| 16 | Weighted Gross Product Margin | Weighted Gross Product Margin · ... 30D | 3 · 2 |
| 17 | Estimated Post-Discount Margin | Estimated Post-Discount Margin · ... 30D | 3 · 2 |
| 18 | Estimated Discount Exposure | Estimated Discount Exposure · ... 30D | 3 · 2 |
| 19 | Available Inventory | Available Inventory | 2 |
| 20 | Low-Stock Products | Low-Stock Products | 2 |
| 21 | Out-of-Stock Products | Out-of-Stock Products | 2 |
| + | Extras | Analysis Date, Programme Discount, Enrolled Assortment Compliance, Ineligible Enrolled Products, Recommendation Check, Products Without Inventory Data, Sales Revenue / Units Sold (Enrolled Assortment), Cancelled and Returned Units, Action Colour, Action Background, Margin Risk Background, Inventory Risk Background, Report Subtitle | 1-4 |

Where they're used:
- **Page 1 Programme Overview**: folder 1, plus `Sales Revenue (Enrolled Assortment)` for the trend.
- **Page 2 Product Selection**: folder 1 and `Estimated Post-Discount Margin 30D`.
- **Planned page 3 Monitoring**: folder 2 for the KPI cards and folder 3 for the weekly trends, with a page filter `ProductEligibility[is_enrolled] = True`.
