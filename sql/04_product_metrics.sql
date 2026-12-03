/* 04_product_metrics.sql
   analytics.fn_product_metrics(@analysis_date, @window_days)
   Inline table-valued function: one row per product with commercial and inventory metrics as of
   @analysis_date 00:00 UTC. Being parameterised, it can be evaluated for any historical date.

   Definitions
     Window            [@analysis_date - @window_days, @analysis_date)  -> 30 complete days before the analysis date
     Units sold        valid order items (analytics.SaleStatus.is_valid_sale = 1) in the window; 1 item = 1 unit
     Revenue           SUM(selling_price);  COGS = SUM(product_cost of the sold unit)
     ASP               revenue / units                    (NULL when nothing sold)
     Gross margin      (revenue - COGS) / revenue         (NULL when nothing sold) - NOT "Net PPM": no vendor funding data
     Available stock   units with created_at <= ts AND (sold_at IS NULL OR sold_at > ts)
                       -> dataset-derived estimate: no reservations, damage or returns-to-stock are represented
     Days of cover     available / (units / window days)  (NULL when nothing sold: cover cannot be estimated)

   Sales and inventory are aggregated to product level in separate CTEs BEFORE joining, which avoids the
   many-to-many row multiplication of joining raw sales rows to raw inventory rows on product_id.
*/
USE ecommerce_promotion_analytics;
GO

CREATE OR ALTER FUNCTION analytics.fn_product_metrics (@analysis_date DATE, @window_days INT)
RETURNS TABLE
AS
RETURN
WITH params AS (
    SELECT CAST(@analysis_date AS DATETIME2(6))                              AS as_of_ts,
           DATEADD(DAY, -@window_days, CAST(@analysis_date AS DATETIME2(6))) AS window_start_ts
),
sales AS (   -- product-level sales in the window (all statuses scanned once, split with CASE)
    SELECT fs.product_id,
           SUM(CASE WHEN fs.is_valid_sale = 1 THEN fs.units ELSE 0 END)                     AS units_sold,
           -- SUM() returns DECIMAL(38,s); arithmetic on two DECIMAL(38,s) values exceeds 38 digits and SQL Server
           -- silently reduces the scale (rounding). Casting to a realistic precision keeps 4-decimal accuracy.
           CAST(SUM(CASE WHEN fs.is_valid_sale = 1 THEN fs.selling_price ELSE 0 END) AS DECIMAL(14,2)) AS revenue,
           CAST(SUM(CASE WHEN fs.is_valid_sale = 1 THEN fs.product_cost ELSE 0 END) AS DECIMAL(14,4))  AS cogs,
           SUM(CASE WHEN fs.order_item_status = N'Cancelled' THEN fs.units ELSE 0 END)      AS cancelled_units,
           SUM(CASE WHEN fs.order_item_status = N'Returned'  THEN fs.units ELSE 0 END)      AS returned_units
    FROM analytics.FactSales AS fs
    CROSS JOIN params AS p
    WHERE fs.created_at >= p.window_start_ts
      AND fs.created_at <  p.as_of_ts
    GROUP BY fs.product_id
),
inventory AS (   -- product-level stock position at the analysis timestamp
    SELECT fi.product_id,
           COUNT(*)                                                                          AS inventory_record_count,
           SUM(CASE WHEN fi.created_at <= p.as_of_ts
                     AND (fi.sold_at IS NULL OR fi.sold_at > p.as_of_ts) THEN 1 ELSE 0 END) AS available_inventory,
           SUM(CASE WHEN fi.created_at > p.as_of_ts THEN 1 ELSE 0 END)                       AS future_receipts_excluded
    FROM analytics.FactInventory AS fi
    CROSS JOIN params AS p
    GROUP BY fi.product_id
)
SELECT
    @analysis_date                                                       AS analysis_date,
    @window_days                                                         AS window_days,
    dp.product_id,
    dp.category,
    dp.retail_price,
    dp.product_cost,
    dp.catalogue_gross_margin,
    ISNULL(s.units_sold, 0)                                              AS units_sold_30d,
    CAST(ISNULL(s.revenue, 0) AS DECIMAL(14,2))                          AS revenue_30d,
    CAST(ISNULL(s.cogs, 0) AS DECIMAL(14,4))                             AS cogs_30d,
    CAST(ISNULL(s.revenue, 0) - ISNULL(s.cogs, 0) AS DECIMAL(14,4))     AS gross_profit_30d,
    CAST(s.revenue / NULLIF(s.units_sold, 0) AS DECIMAL(10,2))          AS asp_30d,
    CAST((s.revenue - s.cogs) / NULLIF(s.revenue, 0) AS DECIMAL(9,6))   AS gross_margin_30d,
    ISNULL(s.cancelled_units, 0)                                         AS cancelled_units_30d,
    ISNULL(s.returned_units, 0)                                          AS returned_units_30d,
    ISNULL(i.inventory_record_count, 0)                                  AS inventory_record_count,
    ISNULL(i.available_inventory, 0)                                     AS available_inventory,
    ISNULL(i.future_receipts_excluded, 0)                                AS future_receipts_excluded,
    CAST(ISNULL(s.units_sold, 0) * 1.0 / @window_days AS DECIMAL(9,4))  AS avg_daily_units_30d,
    CAST(ISNULL(i.available_inventory, 0)
         / NULLIF(ISNULL(s.units_sold, 0) * 1.0 / @window_days, 0) AS DECIMAL(10,1)) AS days_of_cover
FROM analytics.DimProduct AS dp
LEFT JOIN sales     AS s ON s.product_id = dp.product_id
LEFT JOIN inventory AS i ON i.product_id = dp.product_id;
GO
