/* 07_validation_queries.sql
   analytics.usp_run_validation: data-quality and business-logic checks on the analytics model.
   Returns one row per check (check_group, check_name, expected, actual, passed). Run after the engine:
       EXEC analytics.usp_run_validation;
*/
USE ecommerce_promotion_analytics;
GO

CREATE OR ALTER PROCEDURE analytics.usp_run_validation
AS
BEGIN
    SET NOCOUNT ON;

    DECLARE @analysis_date DATE, @window_days INT, @programme_id NVARCHAR(30);
    SELECT @analysis_date = analysis_date, @window_days = sales_window_days, @programme_id = programme_id
    FROM analytics.AnalysisConfig WHERE config_id = 1;
    DECLARE @ts DATETIME2(6) = CAST(@analysis_date AS DATETIME2(6));
    DECLARE @start DATETIME2(6) = DATEADD(DAY, -@window_days, @ts);

    CREATE TABLE #c (
        check_id    INT IDENTITY(1,1),
        check_group NVARCHAR(40),
        check_name  NVARCHAR(200),
        expected    DECIMAL(19,4),
        actual      DECIMAL(19,4)
    );

    /* ---------- 1. Primary key uniqueness ---------- */
    INSERT #c SELECT N'Primary keys', N'DimProduct.product_id unique', 0, COUNT(*) - COUNT(DISTINCT product_id) FROM analytics.DimProduct;
    INSERT #c SELECT N'Primary keys', N'DimDate.date_key unique', 0, COUNT(*) - COUNT(DISTINCT date_key) FROM analytics.DimDate;
    INSERT #c SELECT N'Primary keys', N'FactSales.order_item_id unique', 0, COUNT(*) - COUNT(DISTINCT order_item_id) FROM analytics.FactSales;
    INSERT #c SELECT N'Primary keys', N'FactInventory.inventory_item_id unique', 0, COUNT(*) - COUNT(DISTINCT inventory_item_id) FROM analytics.FactInventory;
    INSERT #c SELECT N'Primary keys', N'ProductEligibility.product_id unique', 0, COUNT(*) - COUNT(DISTINCT product_id) FROM analytics.ProductEligibility;
    INSERT #c SELECT N'Primary keys', N'FactSales sold unit used once', 0,
                     COUNT(inventory_item_id) - COUNT(DISTINCT inventory_item_id) FROM analytics.FactSales;

    /* ---------- 2. Foreign key integrity ---------- */
    INSERT #c SELECT N'Foreign keys', N'FactSales -> DimProduct orphans', 0, COUNT(*)
              FROM analytics.FactSales fs LEFT JOIN analytics.DimProduct dp ON dp.product_id = fs.product_id WHERE dp.product_id IS NULL;
    INSERT #c SELECT N'Foreign keys', N'FactSales -> DimDate orphans', 0, COUNT(*)
              FROM analytics.FactSales fs LEFT JOIN analytics.DimDate d ON d.date_key = fs.sales_date_key WHERE d.date_key IS NULL;
    INSERT #c SELECT N'Foreign keys', N'FactSales -> FactInventory orphans', 0, COUNT(*)
              FROM analytics.FactSales fs LEFT JOIN analytics.FactInventory fi ON fi.inventory_item_id = fs.inventory_item_id
              WHERE fs.inventory_item_id IS NOT NULL AND fi.inventory_item_id IS NULL;
    INSERT #c SELECT N'Foreign keys', N'FactInventory -> DimProduct orphans', 0, COUNT(*)
              FROM analytics.FactInventory fi LEFT JOIN analytics.DimProduct dp ON dp.product_id = fi.product_id WHERE dp.product_id IS NULL;
    INSERT #c SELECT N'Foreign keys', N'Enrolment -> DimProduct orphans', 0, COUNT(*)
              FROM staging.programme_enrolment e LEFT JOIN analytics.DimProduct dp ON dp.product_id = e.product_id WHERE dp.product_id IS NULL;

    /* ---------- 3. Source-to-target row counts ---------- */
    INSERT #c SELECT N'Row counts', N'staging.products = DimProduct', (SELECT COUNT(*) FROM staging.products), (SELECT COUNT(*) FROM analytics.DimProduct);
    INSERT #c SELECT N'Row counts', N'staging.order_items = FactSales', (SELECT COUNT(*) FROM staging.order_items), (SELECT COUNT(*) FROM analytics.FactSales);
    INSERT #c SELECT N'Row counts', N'staging.inventory_items = FactInventory', (SELECT COUNT(*) FROM staging.inventory_items), (SELECT COUNT(*) FROM analytics.FactInventory);
    INSERT #c SELECT N'Row counts', N'DimProduct = ProductEligibility', (SELECT COUNT(*) FROM analytics.DimProduct), (SELECT COUNT(*) FROM analytics.ProductEligibility);
    INSERT #c SELECT N'Row counts', N'staging.eligibility_rules = EligibilityRules', (SELECT COUNT(*) FROM staging.eligibility_rules), (SELECT COUNT(*) FROM analytics.EligibilityRules);

    /* ---------- 4. Revenue reconciliation ---------- */
    INSERT #c SELECT N'Revenue', N'Total revenue: FactSales = staging.order_items',
                     (SELECT SUM(sale_price) FROM staging.order_items), (SELECT SUM(selling_price) FROM analytics.FactSales);
    INSERT #c SELECT N'Revenue', N'30-day valid revenue: FactSales = SUM(product revenue_30d)',
                     (SELECT SUM(selling_price) FROM analytics.FactSales WHERE is_valid_sale = 1 AND created_at >= @start AND created_at < @ts),
                     (SELECT SUM(revenue_30d) FROM analytics.ProductEligibility);
    INSERT #c SELECT N'Revenue', N'30-day valid units: FactSales = SUM(product units_sold_30d)',
                     (SELECT COUNT(*) FROM analytics.FactSales WHERE is_valid_sale = 1 AND created_at >= @start AND created_at < @ts),
                     (SELECT SUM(units_sold_30d) FROM analytics.ProductEligibility);
    INSERT #c SELECT N'Revenue', N'Order items in window by status sum to all items in window',
                     (SELECT COUNT(*) FROM analytics.FactSales WHERE created_at >= @start AND created_at < @ts),
                     (SELECT SUM(units_sold_30d + cancelled_units_30d + returned_units_30d) FROM analytics.ProductEligibility);
    INSERT #c SELECT N'Revenue', N'Gross profit = revenue - COGS (product rows breaking it)', 0,
                     (SELECT COUNT(*) FROM analytics.ProductEligibility WHERE gross_profit_30d <> revenue_30d - cogs_30d);

    /* ---------- 5. Cost reconciliation ---------- */
    INSERT #c SELECT N'Cost', N'Inventory cost: FactInventory = staging.inventory_items',
                     (SELECT SUM(cost) FROM staging.inventory_items), (SELECT SUM(cost) FROM analytics.FactInventory);
    INSERT #c SELECT N'Cost', N'Sales cost = cost of the linked sold units',
                     (SELECT SUM(ii.cost) FROM staging.order_items oi JOIN staging.inventory_items ii ON ii.inventory_item_id = oi.inventory_item_id),
                     (SELECT SUM(product_cost) FROM analytics.FactSales);
    INSERT #c SELECT N'Cost', N'Sales using catalogue-cost fallback', 0, (SELECT COUNT(*) FROM analytics.FactSales WHERE cost_source <> N'Inventory item');
    INSERT #c SELECT N'Cost', N'FactSales rows where gross_profit <> price - cost', 0,
                     (SELECT COUNT(*) FROM analytics.FactSales WHERE gross_profit <> selling_price - product_cost);
    INSERT #c SELECT N'Cost', N'30-day COGS: FactSales = SUM(product cogs_30d)',
                     (SELECT SUM(product_cost) FROM analytics.FactSales WHERE is_valid_sale = 1 AND created_at >= @start AND created_at < @ts),
                     (SELECT SUM(cogs_30d) FROM analytics.ProductEligibility);

    /* ---------- 6. Inventory logic ---------- */
    -- Independent formulation: stock = units received up to ts - units sold up to ts
    INSERT #c SELECT N'Inventory', N'Available = received(<=ts) - sold(<=ts)',
                     (SELECT SUM(CASE WHEN created_at <= @ts THEN 1 ELSE 0 END) - SUM(CASE WHEN sold_at <= @ts THEN 1 ELSE 0 END)
                      FROM analytics.FactInventory),
                     (SELECT SUM(available_inventory) FROM analytics.ProductEligibility);
    INSERT #c SELECT N'Inventory', N'Units sold at or before receipt', 0, (SELECT COUNT(*) FROM analytics.FactInventory WHERE sold_at < created_at);
    INSERT #c SELECT N'Inventory', N'Products with negative available inventory', 0, (SELECT COUNT(*) FROM analytics.ProductEligibility WHERE available_inventory < 0);
    INSERT #c SELECT N'Inventory', N'Available inventory never exceeds units ever received', 0,
                     (SELECT COUNT(*) FROM analytics.ProductEligibility WHERE available_inventory > inventory_record_count);
    INSERT #c SELECT N'Inventory', N'Products without inventory records flagged as missing data',
                     (SELECT COUNT(*) FROM analytics.DimProduct dp WHERE NOT EXISTS (SELECT 1 FROM analytics.FactInventory fi WHERE fi.product_id = dp.product_id)),
                     (SELECT COUNT(*) FROM analytics.ProductEligibility WHERE has_inventory_data = 0);

    /* ---------- 7. Missing values ---------- */
    INSERT #c SELECT N'Missing values', N'ASP/margin NULL exactly when nothing sold', 0,
                     (SELECT COUNT(*) FROM analytics.ProductEligibility
                      WHERE (units_sold_30d = 0 AND (asp_30d IS NOT NULL OR gross_margin_30d IS NOT NULL))
                         OR (units_sold_30d > 0 AND (asp_30d IS NULL OR gross_margin_30d IS NULL)));
    INSERT #c SELECT N'Missing values', N'Days of cover NULL exactly when nothing sold', 0,
                     (SELECT COUNT(*) FROM analytics.ProductEligibility
                      WHERE (units_sold_30d = 0 AND days_of_cover IS NOT NULL) OR (units_sold_30d > 0 AND days_of_cover IS NULL));
    INSERT #c SELECT N'Missing values', N'Evaluated ASP / margin / post-discount margin missing', 0,
                     (SELECT COUNT(*) FROM analytics.ProductEligibility
                      WHERE evaluated_asp IS NULL OR evaluated_gross_margin IS NULL OR estimated_post_discount_margin IS NULL);
    INSERT #c SELECT N'Missing values', N'Products without brand or name shown as Unknown',
                     (SELECT COUNT(*) FROM staging.products WHERE brand IS NULL OR product_name IS NULL),
                     (SELECT COUNT(*) FROM analytics.DimProduct WHERE brand = N'Unknown' OR product_name = N'Unknown');

    /* ---------- 8. Rule flags recomputed independently from the rules table ---------- */
    WITH x AS (
        SELECT pe.*, r.category_enabled, r.minimum_asp, r.maximum_asp, r.minimum_gross_margin, r.minimum_available_inventory,
               r.minimum_units_sold_30d, r.minimum_post_discount_margin
        FROM analytics.ProductEligibility pe LEFT JOIN analytics.EligibilityRules r ON r.category = pe.category
    )
    INSERT #c (check_group, check_name, expected, actual)
    SELECT N'Rule flags', v.name, 0, SUM(v.n)     -- number of products where the stored value disagrees
    FROM x CROSS APPLY (VALUES
        (N'is_category_eligible matches rules',  CASE WHEN x.is_category_eligible <> ISNULL(x.category_enabled, 0) THEN 1 ELSE 0 END),
        (N'is_asp_eligible matches rules',       CASE WHEN x.is_asp_eligible <> CASE WHEN x.evaluated_asp >= x.minimum_asp AND x.evaluated_asp <= x.maximum_asp THEN 1 ELSE 0 END THEN 1 ELSE 0 END),
        (N'is_margin_eligible matches rules',    CASE WHEN x.is_margin_eligible <> CASE WHEN x.evaluated_gross_margin >= x.minimum_gross_margin THEN 1 ELSE 0 END THEN 1 ELSE 0 END),
        (N'is_inventory_eligible matches rules', CASE WHEN x.is_inventory_eligible <> CASE WHEN x.available_inventory >= x.minimum_available_inventory THEN 1 ELSE 0 END THEN 1 ELSE 0 END),
        (N'is_sales_eligible matches rules',     CASE WHEN x.is_sales_eligible <> CASE WHEN x.units_sold_30d >= x.minimum_units_sold_30d THEN 1 ELSE 0 END THEN 1 ELSE 0 END),
        (N'is_post_discount_margin_eligible matches rules',
                                                 CASE WHEN x.is_post_discount_margin_eligible <> CASE WHEN x.estimated_post_discount_margin >= x.minimum_post_discount_margin THEN 1 ELSE 0 END THEN 1 ELSE 0 END),
        (N'failed_rule_count = number of failed flags',
                                                 CASE WHEN x.failed_rule_count <> 6 - (CAST(x.is_category_eligible AS INT) + x.is_asp_eligible + x.is_margin_eligible
                                                      + x.is_inventory_eligible + x.is_sales_eligible + x.is_post_discount_margin_eligible) THEN 1 ELSE 0 END),
        (N'is_eligible = all flags pass and data present',
                                                 CASE WHEN x.is_eligible <> CASE WHEN x.failed_rule_count = 0 AND x.has_commercial_data = 1 AND x.has_inventory_data = 1 THEN 1 ELSE 0 END THEN 1 ELSE 0 END),
        (N'primary_exclusion_reason NULL exactly when eligible',
                                                 CASE WHEN (x.is_eligible = 1 AND x.primary_exclusion_reason IS NOT NULL)
                                                        OR (x.is_eligible = 0 AND x.primary_exclusion_reason IS NULL) THEN 1 ELSE 0 END),
        (N'post-discount margin = (GM - d) / (1 - d)',
                                                 CASE WHEN ABS(x.estimated_post_discount_margin - (x.evaluated_gross_margin - x.discount_percentage) / (1 - x.discount_percentage)) > 0.000001 THEN 1 ELSE 0 END)
    ) AS v(name, n)
    GROUP BY v.name;

    /* ---------- 9. Threshold boundaries are inclusive ---------- */
    INSERT #c SELECT N'Boundaries', N'Products exactly at minimum inventory fail the inventory rule', 0,
                     (SELECT COUNT(*) FROM analytics.ProductEligibility pe JOIN analytics.EligibilityRules r ON r.category = pe.category
                      WHERE pe.available_inventory = r.minimum_available_inventory AND pe.is_inventory_eligible = 0);
    INSERT #c SELECT N'Boundaries', N'Products exactly at minimum units sold fail the sales rule', 0,
                     (SELECT COUNT(*) FROM analytics.ProductEligibility pe JOIN analytics.EligibilityRules r ON r.category = pe.category
                      WHERE pe.units_sold_30d = r.minimum_units_sold_30d AND pe.is_sales_eligible = 0);
    INSERT #c SELECT N'Boundaries', N'Products exactly at min or max ASP fail the ASP rule', 0,
                     (SELECT COUNT(*) FROM analytics.ProductEligibility pe JOIN analytics.EligibilityRules r ON r.category = pe.category
                      WHERE pe.evaluated_asp IN (r.minimum_asp, r.maximum_asp) AND pe.is_asp_eligible = 0);
    INSERT #c SELECT N'Boundaries', N'Products one unit below minimum inventory pass the inventory rule', 0,
                     (SELECT COUNT(*) FROM analytics.ProductEligibility pe JOIN analytics.EligibilityRules r ON r.category = pe.category
                      WHERE pe.available_inventory = r.minimum_available_inventory - 1 AND pe.is_inventory_eligible = 1);

    /* ---------- 10. Recommendations ---------- */
    INSERT #c SELECT N'Recommendations', CONCAT(N'Action present: ', a.action), 1,
                     CASE WHEN EXISTS (SELECT 1 FROM analytics.ProductEligibility WHERE recommended_action = a.action) THEN 1 ELSE 0 END
              FROM (VALUES (N'ADD'), (N'KEEP'), (N'REMOVE'), (N'EXCLUDE')) AS a(action);
    INSERT #c SELECT N'Recommendations', N'Exactly one recommendation per product',
                     (SELECT COUNT(*) FROM analytics.DimProduct),
                     (SELECT COUNT(DISTINCT product_id) FROM analytics.ProductEligibility WHERE recommended_action IS NOT NULL);
    INSERT #c SELECT N'Recommendations', N'ADD + KEEP + REMOVE + EXCLUDE = total products',
                     (SELECT COUNT(*) FROM analytics.ProductEligibility),
                     (SELECT SUM(CASE WHEN recommended_action IN (N'ADD', N'KEEP', N'REMOVE', N'EXCLUDE') THEN 1 ELSE 0 END) FROM analytics.ProductEligibility);
    INSERT #c SELECT N'Recommendations', N'ADD + KEEP = eligible products',
                     (SELECT SUM(CAST(is_eligible AS INT)) FROM analytics.ProductEligibility),
                     (SELECT COUNT(*) FROM analytics.ProductEligibility WHERE recommended_action IN (N'ADD', N'KEEP'));
    INSERT #c SELECT N'Recommendations', N'KEEP + REMOVE = currently enrolled (active enrolments)',
                     (SELECT COUNT(*) FROM staging.programme_enrolment WHERE programme_id = @programme_id AND enrolment_status = N'Active' AND enrolment_date <= @analysis_date),
                     (SELECT COUNT(*) FROM analytics.ProductEligibility WHERE recommended_action IN (N'KEEP', N'REMOVE'));
    INSERT #c SELECT N'Recommendations', N'Action inconsistent with eligibility/enrolment flags', 0,
                     (SELECT COUNT(*) FROM analytics.ProductEligibility
                      WHERE recommended_action <> CASE WHEN is_eligible = 1 AND is_enrolled = 0 THEN N'ADD'
                                                       WHEN is_eligible = 1 AND is_enrolled = 1 THEN N'KEEP'
                                                       WHEN is_eligible = 0 AND is_enrolled = 1 THEN N'REMOVE'
                                                       ELSE N'EXCLUDE' END);
    INSERT #c SELECT N'Recommendations', N'Withdrawn enrolments treated as not enrolled', 0,
                     (SELECT COUNT(*) FROM analytics.ProductEligibility WHERE enrolment_status = N'Withdrawn' AND is_enrolled = 1);

    SELECT check_id, check_group, check_name, expected, actual,
           CAST(CASE WHEN expected = actual THEN 1 ELSE 0 END AS BIT) AS passed
    FROM #c
    ORDER BY check_id;
END;
GO
