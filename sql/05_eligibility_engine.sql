/* 05_eligibility_engine.sql
   analytics.ProductEligibility   one row per product: current eligibility observation for the analysis date
   analytics.EligibilityRunLog    one row per engine run (monitoring history)
   analytics.usp_refresh_product_eligibility  evaluates every product against analytics.EligibilityRules

   Thresholds are read from analytics.EligibilityRules at run time: changing a rule is a data change
   (UPDATE the table, or edit config/eligibility_rules.json and rerun the pipeline), never a query change.

   Evaluation basis
     ASP          30-day ASP; falls back to retail price when nothing sold (the sales rule fails those anyway,
                  but the fallback keeps the other flags informative)
     Gross margin 30-day gross margin; falls back to catalogue margin when nothing sold
     Post-discount margin (hypothetical, retailer-funded, costs unchanged) = (GM - d) / (1 - d)
     Discount exposure (full-redemption scenario, not actual spend)       = revenue_30d * d

   Recommended action:  ADD = eligible & not enrolled   KEEP = eligible & enrolled
                        REMOVE = ineligible & enrolled  EXCLUDE = ineligible & not enrolled
*/
USE ecommerce_promotion_analytics;
GO

DROP TABLE IF EXISTS analytics.ProductEligibility;
GO
CREATE TABLE analytics.ProductEligibility (
    analysis_date                      DATE           NOT NULL,
    product_id                         INT            NOT NULL CONSTRAINT PK_ProductEligibility PRIMARY KEY
                                                      CONSTRAINT FK_ProductEligibility_Product REFERENCES analytics.DimProduct (product_id),
    category                           NVARCHAR(100)  NOT NULL,
    -- commercial metrics (30-day window)
    units_sold_30d                     INT            NOT NULL,
    revenue_30d                        DECIMAL(14,2)  NOT NULL,
    cogs_30d                           DECIMAL(14,4)  NOT NULL,
    gross_profit_30d                   DECIMAL(14,4)  NOT NULL,
    asp_30d                            DECIMAL(10,2)  NULL,
    gross_margin_30d                   DECIMAL(9,6)   NULL,
    cancelled_units_30d                INT            NOT NULL,
    returned_units_30d                 INT            NOT NULL,
    -- values the rules were evaluated on
    evaluated_asp                      DECIMAL(10,2)  NULL,
    evaluated_gross_margin             DECIMAL(9,6)   NULL,
    margin_basis                       NVARCHAR(30)   NOT NULL,
    discount_percentage                DECIMAL(5,4)   NULL,
    estimated_post_discount_margin     DECIMAL(9,6)   NULL,
    estimated_discount_exposure_30d    DECIMAL(14,2)  NULL,
    -- inventory
    inventory_record_count             INT            NOT NULL,
    available_inventory                INT            NOT NULL,
    days_of_cover                      DECIMAL(10,1)  NULL,
    inventory_status                   NVARCHAR(20)   NOT NULL,
    -- rule flags
    has_commercial_data                BIT            NOT NULL,
    has_inventory_data                 BIT            NOT NULL,
    is_category_eligible               BIT            NOT NULL,
    is_asp_eligible                    BIT            NOT NULL,
    is_margin_eligible                 BIT            NOT NULL,
    is_inventory_eligible              BIT            NOT NULL,
    is_sales_eligible                  BIT            NOT NULL,
    is_post_discount_margin_eligible   BIT            NOT NULL,
    is_eligible                        BIT            NOT NULL,
    failed_rule_count                  TINYINT        NOT NULL,
    primary_exclusion_reason           NVARCHAR(50)   NULL,      -- NULL when eligible
    -- programme participation (simulated)
    enrolment_status                   NVARCHAR(20)   NOT NULL,  -- Active / Withdrawn / Not enrolled
    enrolment_date                     DATE           NULL,
    is_enrolled                        BIT            NOT NULL,
    recommended_action                 NVARCHAR(10)   NOT NULL CONSTRAINT CK_ProductEligibility_action
                                                      CHECK (recommended_action IN (N'ADD', N'KEEP', N'REMOVE', N'EXCLUDE')),
    -- context (window functions)
    category_revenue_rank              INT            NOT NULL,
    category_eligibility_rate          DECIMAL(9,6)   NOT NULL,
    refreshed_at                       DATETIME2(0)   NOT NULL
);
CREATE INDEX IX_ProductEligibility_action ON analytics.ProductEligibility (recommended_action) INCLUDE (category, is_eligible, is_enrolled);
GO

IF OBJECT_ID(N'analytics.EligibilityRunLog', N'U') IS NULL
CREATE TABLE analytics.EligibilityRunLog (
    run_id              INT IDENTITY(1,1) CONSTRAINT PK_EligibilityRunLog PRIMARY KEY,
    run_at              DATETIME2(0)  NOT NULL,
    analysis_date       DATE          NOT NULL,
    window_days         INT           NOT NULL,
    total_products      INT           NOT NULL,
    eligible_products   INT           NOT NULL,
    enrolled_products   INT           NOT NULL,
    add_count           INT           NOT NULL,
    keep_count          INT           NOT NULL,
    remove_count        INT           NOT NULL,
    exclude_count       INT           NOT NULL
);
GO

CREATE OR ALTER PROCEDURE analytics.usp_refresh_product_eligibility
    @analysis_date DATE = NULL,   -- defaults to analytics.AnalysisConfig
    @window_days   INT  = NULL
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    DECLARE @programme_id NVARCHAR(30);
    SELECT @analysis_date = COALESCE(@analysis_date, analysis_date),
           @window_days   = COALESCE(@window_days, sales_window_days),
           @programme_id  = programme_id
    FROM analytics.AnalysisConfig
    WHERE config_id = 1;

    IF @analysis_date IS NULL OR @window_days IS NULL
        THROW 50001, 'analytics.AnalysisConfig is empty: set the analysis date before running the engine.', 1;

    BEGIN TRANSACTION;
    DELETE FROM analytics.ProductEligibility;

    WITH metrics AS (
        SELECT * FROM analytics.fn_product_metrics(@analysis_date, @window_days)
    ),
    enrolment AS (
        SELECT product_id, enrolment_status, enrolment_date
        FROM staging.programme_enrolment
        WHERE programme_id = @programme_id
    ),
    evaluated AS (   -- the values each rule is evaluated on
        SELECT m.*,
               r.category_enabled, r.minimum_asp, r.maximum_asp, r.minimum_gross_margin, r.minimum_available_inventory,
               r.minimum_units_sold_30d, r.minimum_post_discount_margin, r.discount_percentage,
               COALESCE(m.asp_30d, m.retail_price)                                    AS evaluated_asp,
               COALESCE(m.gross_margin_30d, m.catalogue_gross_margin)                 AS evaluated_gross_margin,
               CASE WHEN m.gross_margin_30d IS NOT NULL THEN N'30-day sales'
                    ELSE N'Catalogue (no 30-day sales)' END                           AS margin_basis,
               CASE WHEN m.retail_price > 0 AND m.product_cost IS NOT NULL THEN 1 ELSE 0 END AS has_commercial_data,
               CASE WHEN m.inventory_record_count > 0 THEN 1 ELSE 0 END               AS has_inventory_data,
               e.enrolment_status, e.enrolment_date
        FROM metrics AS m
        LEFT JOIN analytics.EligibilityRules AS r ON r.category = m.category   -- no rule => category not enabled
        LEFT JOIN enrolment AS e ON e.product_id = m.product_id
    ),
    scenario AS (
        SELECT ev.*,
               CAST((ev.evaluated_gross_margin - ev.discount_percentage) / NULLIF(1 - ev.discount_percentage, 0)
                    AS DECIMAL(9,6))                                                   AS estimated_post_discount_margin
        FROM evaluated AS ev
    ),
    flags AS (
        SELECT s.*,
               CAST(ISNULL(s.category_enabled, 0) AS BIT)                                                    AS is_category_eligible,
               CASE WHEN s.evaluated_asp < s.minimum_asp THEN 1 ELSE 0 END                                   AS asp_below_min,
               CASE WHEN s.evaluated_asp > s.maximum_asp THEN 1 ELSE 0 END                                   AS asp_above_max,
               CASE WHEN s.evaluated_asp BETWEEN s.minimum_asp AND s.maximum_asp THEN 1 ELSE 0 END           AS is_asp_eligible,
               CASE WHEN s.evaluated_gross_margin >= s.minimum_gross_margin THEN 1 ELSE 0 END                AS is_margin_eligible,
               CASE WHEN s.available_inventory >= s.minimum_available_inventory THEN 1 ELSE 0 END            AS is_inventory_eligible,
               CASE WHEN s.units_sold_30d >= s.minimum_units_sold_30d THEN 1 ELSE 0 END                      AS is_sales_eligible,
               CASE WHEN s.estimated_post_discount_margin >= s.minimum_post_discount_margin THEN 1 ELSE 0 END AS is_pdm_eligible,
               CASE WHEN s.enrolment_status = N'Active' AND s.enrolment_date <= @analysis_date THEN 1 ELSE 0 END AS is_enrolled
        FROM scenario AS s
    ),
    decided AS (
        SELECT f.*,
               6 - (CAST(f.is_category_eligible AS INT) + f.is_asp_eligible + f.is_margin_eligible
                    + f.is_inventory_eligible + f.is_sales_eligible + f.is_pdm_eligible)         AS failed_rule_count,
               CASE WHEN f.is_category_eligible = 1 AND f.is_asp_eligible = 1 AND f.is_margin_eligible = 1
                     AND f.is_inventory_eligible = 1 AND f.is_sales_eligible = 1 AND f.is_pdm_eligible = 1
                     AND f.has_commercial_data = 1 AND f.has_inventory_data = 1 THEN 1 ELSE 0 END  AS is_eligible,
               /* Priority: structural reasons (category, data, price, margin) before operational ones (sales, stock),
                  because structural failures will not resolve themselves next month. */
               CASE WHEN f.is_category_eligible = 0      THEN N'Excluded category'
                    WHEN f.has_commercial_data = 0       THEN N'Missing commercial data'
                    WHEN f.has_inventory_data = 0        THEN N'Missing inventory data'
                    WHEN f.asp_below_min = 1             THEN N'ASP below minimum'
                    WHEN f.asp_above_max = 1             THEN N'ASP above maximum'
                    WHEN f.is_margin_eligible = 0        THEN N'Insufficient gross margin'
                    WHEN f.is_pdm_eligible = 0           THEN N'Insufficient post-discount margin'
                    WHEN f.is_sales_eligible = 0         THEN N'Insufficient historical sales'
                    WHEN f.is_inventory_eligible = 0     THEN N'Insufficient inventory'
               END                                                                                AS primary_exclusion_reason
        FROM flags AS f
    )
    INSERT INTO analytics.ProductEligibility
    SELECT
        @analysis_date, d.product_id, d.category,
        d.units_sold_30d, d.revenue_30d, d.cogs_30d, d.gross_profit_30d, d.asp_30d, d.gross_margin_30d,
        d.cancelled_units_30d, d.returned_units_30d,
        d.evaluated_asp, d.evaluated_gross_margin, d.margin_basis, d.discount_percentage,
        d.estimated_post_discount_margin,
        CAST(d.revenue_30d * d.discount_percentage AS DECIMAL(14,2)),
        d.inventory_record_count, d.available_inventory, d.days_of_cover,
        CASE WHEN d.has_inventory_data = 0 THEN N'No inventory data'
             WHEN d.available_inventory = 0 THEN N'Out of stock'
             WHEN d.available_inventory < ISNULL(d.minimum_available_inventory, 0) THEN N'Low stock'
             ELSE N'In stock' END,
        d.has_commercial_data, d.has_inventory_data,
        d.is_category_eligible, d.is_asp_eligible, d.is_margin_eligible, d.is_inventory_eligible,
        d.is_sales_eligible, d.is_pdm_eligible, d.is_eligible,
        d.failed_rule_count,
        CASE WHEN d.is_eligible = 1 THEN NULL ELSE d.primary_exclusion_reason END,
        ISNULL(d.enrolment_status, N'Not enrolled'), d.enrolment_date, d.is_enrolled,
        CASE WHEN d.is_eligible = 1 AND d.is_enrolled = 0 THEN N'ADD'
             WHEN d.is_eligible = 1 AND d.is_enrolled = 1 THEN N'KEEP'
             WHEN d.is_eligible = 0 AND d.is_enrolled = 1 THEN N'REMOVE'
             ELSE N'EXCLUDE' END,
        DENSE_RANK() OVER (PARTITION BY d.category ORDER BY d.revenue_30d DESC),
        AVG(CAST(d.is_eligible AS DECIMAL(9,6))) OVER (PARTITION BY d.category),
        SYSUTCDATETIME()
    FROM decided AS d;

    INSERT INTO analytics.EligibilityRunLog (run_at, analysis_date, window_days, total_products, eligible_products,
           enrolled_products, add_count, keep_count, remove_count, exclude_count)
    SELECT SYSUTCDATETIME(), @analysis_date, @window_days, COUNT(*), SUM(CAST(is_eligible AS INT)), SUM(CAST(is_enrolled AS INT)),
           SUM(CASE WHEN recommended_action = N'ADD' THEN 1 ELSE 0 END),
           SUM(CASE WHEN recommended_action = N'KEEP' THEN 1 ELSE 0 END),
           SUM(CASE WHEN recommended_action = N'REMOVE' THEN 1 ELSE 0 END),
           SUM(CASE WHEN recommended_action = N'EXCLUDE' THEN 1 ELSE 0 END)
    FROM analytics.ProductEligibility;

    COMMIT TRANSACTION;

    SELECT TOP (1) * FROM analytics.EligibilityRunLog ORDER BY run_id DESC;
END;
GO
