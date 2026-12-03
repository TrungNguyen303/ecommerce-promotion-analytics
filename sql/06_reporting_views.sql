/* 06_reporting_views.sql
   Reporting layer consumed by Power BI (Import mode) and src/export_recommendations.py.
   Views expose friendly, stable column names and hide staging/engine internals.

   Power BI semantic model
     vw_dim_product  1 -> * vw_fact_sales, 1 -> 1 vw_product_eligibility (on product_id)
     vw_dim_date     1 -> * vw_fact_sales (on date_key)
     vw_product_eligibility has NO date relationship: date slicers filter historical sales only and
     never change the current eligibility observation.
*/
USE ecommerce_promotion_analytics;
GO

CREATE OR ALTER VIEW reporting.vw_dim_product AS
SELECT product_id, sku, product_name, brand, category, department, retail_price, product_cost,
       catalogue_gross_margin, distribution_center_id
FROM analytics.DimProduct;
GO

CREATE OR ALTER VIEW reporting.vw_dim_date AS
-- is_before_analysis_date / is_complete_week let trend visuals exclude days at or after the analysis date:
-- order-item dates after 2024-01-16 are incomplete in the source (orders stop on 2024-01-17).
SELECT d.date_key, d.[date], d.[year], d.[quarter], d.quarter_name, d.month_number, d.month_name, d.year_month,
       d.iso_week, d.week_start_date, d.day_of_week, d.day_name, d.is_weekend,
       CAST(CASE WHEN d.[date] < c.analysis_date THEN 1 ELSE 0 END AS BIT)                           AS is_before_analysis_date,
       CAST(CASE WHEN DATEADD(DAY, 6, d.week_start_date) < c.analysis_date THEN 1 ELSE 0 END AS BIT) AS is_complete_week
FROM analytics.DimDate AS d
CROSS JOIN analytics.AnalysisConfig AS c;
GO

CREATE OR ALTER VIEW reporting.vw_fact_sales AS   -- one row per order item (unit), all statuses
SELECT fs.order_item_id, fs.order_id, fs.product_id, fs.inventory_item_id, fs.sales_date_key AS date_key, fs.sales_date,
       fs.order_item_status, ss.status_group, fs.is_valid_sale, fs.units, fs.selling_price, fs.product_cost,
       fs.gross_profit, fs.cost_source
FROM analytics.FactSales AS fs
INNER JOIN analytics.SaleStatus AS ss ON ss.order_item_status = fs.order_item_status;
GO

CREATE OR ALTER VIEW reporting.vw_fact_inventory AS   -- one row per physical unit (optional in Power BI)
SELECT inventory_item_id, product_id, created_date_key, sold_date_key, CAST(created_at AS DATE) AS created_date,
       CAST(sold_at AS DATE) AS sold_date, cost, is_sold
FROM analytics.FactInventory;
GO

CREATE OR ALTER VIEW reporting.vw_product_eligibility AS   -- one row per product, current analysis date
SELECT
    pe.analysis_date,
    pe.product_id,
    dp.sku,
    dp.product_name,
    dp.category,
    dp.brand,
    dp.department,
    dp.retail_price,
    pe.units_sold_30d,
    pe.revenue_30d,
    pe.cogs_30d,
    pe.gross_profit_30d,
    pe.asp_30d,
    pe.gross_margin_30d,
    pe.estimated_post_discount_margin,
    pe.available_inventory,
    pe.days_of_cover,
    pe.is_eligible,
    pe.is_enrolled,
    pe.failed_rule_count,
    pe.primary_exclusion_reason,
    pe.recommended_action,
    -- supporting detail
    pe.enrolment_status,
    pe.enrolment_date,
    pe.evaluated_asp,
    pe.evaluated_gross_margin,
    pe.margin_basis,
    pe.discount_percentage,
    pe.estimated_discount_exposure_30d,
    pe.cancelled_units_30d,
    pe.returned_units_30d,
    pe.inventory_status,
    pe.is_category_eligible,
    pe.is_asp_eligible,
    pe.is_margin_eligible,
    pe.is_inventory_eligible,
    pe.is_sales_eligible,
    pe.is_post_discount_margin_eligible,
    pe.has_commercial_data,
    pe.has_inventory_data,
    pe.category_revenue_rank,
    pe.category_eligibility_rate,
    CASE pe.recommended_action WHEN N'ADD' THEN 1 WHEN N'REMOVE' THEN 2 WHEN N'KEEP' THEN 3 ELSE 4 END AS action_sort_order,
    pe.refreshed_at
FROM analytics.ProductEligibility AS pe
INNER JOIN analytics.DimProduct AS dp ON dp.product_id = pe.product_id;
GO

CREATE OR ALTER VIEW reporting.vw_category_summary AS   -- one row per category; margins from aggregated totals
WITH c AS (
    SELECT pe.category,
           COUNT(*)                                                         AS total_products,
           SUM(CAST(pe.is_eligible AS INT))                                 AS eligible_products,
           SUM(CAST(pe.is_enrolled AS INT))                                 AS enrolled_products,
           SUM(CASE WHEN pe.recommended_action = N'ADD' THEN 1 ELSE 0 END)     AS add_count,
           SUM(CASE WHEN pe.recommended_action = N'KEEP' THEN 1 ELSE 0 END)    AS keep_count,
           SUM(CASE WHEN pe.recommended_action = N'REMOVE' THEN 1 ELSE 0 END)  AS remove_count,
           SUM(CASE WHEN pe.recommended_action = N'EXCLUDE' THEN 1 ELSE 0 END) AS exclude_count,
           SUM(pe.units_sold_30d)                                           AS units_sold_30d,
           SUM(pe.revenue_30d)                                              AS revenue_30d,
           SUM(pe.cogs_30d)                                                 AS cogs_30d,
           SUM(pe.gross_profit_30d)                                         AS gross_profit_30d,
           SUM(pe.estimated_discount_exposure_30d)                          AS estimated_discount_exposure_30d,
           SUM(pe.available_inventory)                                      AS available_inventory
    FROM analytics.ProductEligibility AS pe
    GROUP BY pe.category
)
SELECT c.*,
       r.category_enabled,
       r.discount_percentage,
       CAST(c.eligible_products * 1.0 / NULLIF(c.total_products, 0) AS DECIMAL(9,6))              AS eligibility_rate,
       CAST(c.revenue_30d / NULLIF(c.units_sold_30d, 0) AS DECIMAL(10,2))                         AS weighted_asp_30d,
       CAST(c.gross_profit_30d / NULLIF(c.revenue_30d, 0) AS DECIMAL(9,6))                        AS weighted_gross_margin_30d,
       CAST((c.gross_profit_30d / NULLIF(c.revenue_30d, 0) - r.discount_percentage)
            / NULLIF(1 - r.discount_percentage, 0) AS DECIMAL(9,6))                               AS estimated_post_discount_margin
FROM c
LEFT JOIN analytics.EligibilityRules AS r ON r.category = c.category;
GO

CREATE OR ALTER VIEW reporting.vw_eligibility_rules AS
SELECT category, category_enabled, minimum_asp, maximum_asp, minimum_gross_margin, minimum_available_inventory,
       minimum_units_sold_30d, minimum_post_discount_margin, discount_percentage, updated_at
FROM analytics.EligibilityRules;
GO
