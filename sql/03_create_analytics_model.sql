/* 03_create_analytics_model.sql
   Star-schema reporting model in the `analytics` schema, plus the procedure that (re)builds it from staging.

   Grain
     analytics.AnalysisConfig      one row: the configurable analysis date / window / programme
     analytics.SaleStatus          one row per order-item status, with its business interpretation
     analytics.EligibilityRules    one row per product category (thresholds; editable without touching queries)
     analytics.DimProduct          one row per product
     analytics.DimDate             one row per calendar date
     analytics.FactSales           one row per order item (= one unit), ALL statuses (measures filter on is_valid_sale)
     analytics.FactInventory       one row per physical inventory unit
     analytics.ProductEligibility  one row per product for the current analysis date (created in 05)

   All analytics tables are derived from staging, so this script drops and recreates them (idempotent).
*/
USE ecommerce_promotion_analytics;
GO

DROP TABLE IF EXISTS analytics.ProductEligibility;
DROP TABLE IF EXISTS analytics.FactSales;
DROP TABLE IF EXISTS analytics.FactInventory;
DROP TABLE IF EXISTS analytics.DimProduct;
DROP TABLE IF EXISTS analytics.DimDate;
DROP TABLE IF EXISTS analytics.EligibilityRules;
DROP TABLE IF EXISTS analytics.SaleStatus;
DROP TABLE IF EXISTS analytics.AnalysisConfig;
GO

/* ---------- Configuration ---------- */
CREATE TABLE analytics.AnalysisConfig (
    config_id          TINYINT       NOT NULL CONSTRAINT PK_AnalysisConfig PRIMARY KEY CONSTRAINT CK_AnalysisConfig_single CHECK (config_id = 1),
    analysis_date      DATE          NOT NULL,  -- metrics are measured at 00:00 UTC of this date
    sales_window_days  INT           NOT NULL CONSTRAINT CK_AnalysisConfig_window CHECK (sales_window_days > 0),
    programme_id       NVARCHAR(30)  NOT NULL,
    updated_at         DATETIME2(0)  NOT NULL CONSTRAINT DF_AnalysisConfig_updated DEFAULT SYSUTCDATETIME()
);

CREATE TABLE analytics.SaleStatus (
    order_item_status  NVARCHAR(20)  NOT NULL CONSTRAINT PK_SaleStatus PRIMARY KEY,
    is_valid_sale      BIT           NOT NULL,  -- counts toward units sold / revenue / COGS
    status_group       NVARCHAR(20)  NOT NULL,
    interpretation     NVARCHAR(200) NOT NULL
);
INSERT INTO analytics.SaleStatus VALUES
 (N'Complete',   1, N'Fulfilled',   N'Delivered to the customer and not returned.'),
 (N'Shipped',    1, N'Fulfilled',   N'Dispatched, awaiting delivery. A completed sale from the seller''s perspective.'),
 (N'Processing', 1, N'In progress', N'Paid and being prepared. Counted: 20% of items, excluding it would understate recent demand.'),
 (N'Cancelled',  0, N'Lost',        N'Cancelled before shipment. Excluded from completed sales.'),
 (N'Returned',   0, N'Lost',        N'Delivered then returned. Excluded from completed sales.');

CREATE TABLE analytics.EligibilityRules (
    category                      NVARCHAR(100) NOT NULL CONSTRAINT PK_EligibilityRules PRIMARY KEY,
    category_enabled              BIT           NOT NULL,
    minimum_asp                   DECIMAL(10,2) NOT NULL,
    maximum_asp                   DECIMAL(10,2) NOT NULL,
    minimum_gross_margin          DECIMAL(5,4)  NOT NULL,
    minimum_available_inventory   INT           NOT NULL,
    minimum_units_sold_30d        INT           NOT NULL,
    minimum_post_discount_margin  DECIMAL(5,4)  NOT NULL,
    discount_percentage           DECIMAL(5,4)  NOT NULL,
    updated_at                    DATETIME2(0)  NOT NULL CONSTRAINT DF_EligibilityRules_updated DEFAULT SYSUTCDATETIME(),
    CONSTRAINT CK_EligibilityRules_asp CHECK (minimum_asp <= maximum_asp),
    CONSTRAINT CK_EligibilityRules_discount CHECK (discount_percentage >= 0 AND discount_percentage < 1)
);
GO

/* ---------- Dimensions ---------- */
CREATE TABLE analytics.DimProduct (
    product_id              INT            NOT NULL CONSTRAINT PK_DimProduct PRIMARY KEY,
    sku                     NVARCHAR(50)   NOT NULL,
    product_name            NVARCHAR(255)  NOT NULL,
    brand                   NVARCHAR(100)  NOT NULL,
    category                NVARCHAR(100)  NOT NULL,
    department              NVARCHAR(20)   NOT NULL,
    retail_price            DECIMAL(10,2)  NOT NULL,
    product_cost            DECIMAL(12,4)  NOT NULL,
    catalogue_gross_margin  DECIMAL(9,6)   NULL,     -- (retail - cost) / retail
    distribution_center_id  INT            NOT NULL
);
CREATE INDEX IX_DimProduct_category ON analytics.DimProduct (category);

CREATE TABLE analytics.DimDate (
    date_key          INT           NOT NULL CONSTRAINT PK_DimDate PRIMARY KEY,  -- yyyymmdd
    [date]            DATE          NOT NULL CONSTRAINT UQ_DimDate_date UNIQUE,
    [year]            SMALLINT      NOT NULL,
    [quarter]         TINYINT       NOT NULL,
    quarter_name      NCHAR(2)      NOT NULL,
    month_number      TINYINT       NOT NULL,
    month_name        NVARCHAR(10)  NOT NULL,
    year_month        NCHAR(7)      NOT NULL,     -- 2024-01
    iso_week          TINYINT       NOT NULL,
    week_start_date   DATE          NOT NULL,     -- Monday of the week
    day_of_week       TINYINT       NOT NULL,     -- 1 = Monday ... 7 = Sunday (independent of @@DATEFIRST)
    day_name          NVARCHAR(10)  NOT NULL,
    is_weekend        BIT           NOT NULL
);
GO

/* ---------- Facts ---------- */
CREATE TABLE analytics.FactSales (
    order_item_id       INT            NOT NULL CONSTRAINT PK_FactSales PRIMARY KEY,
    order_id            INT            NOT NULL,
    product_id          INT            NOT NULL CONSTRAINT FK_FactSales_Product REFERENCES analytics.DimProduct (product_id),
    inventory_item_id   INT            NULL,
    sales_date_key      INT            NOT NULL CONSTRAINT FK_FactSales_Date REFERENCES analytics.DimDate (date_key),
    sales_date          DATE           NOT NULL,
    created_at          DATETIME2(6)   NOT NULL,
    order_item_status   NVARCHAR(20)   NOT NULL CONSTRAINT FK_FactSales_Status REFERENCES analytics.SaleStatus (order_item_status),
    is_valid_sale       BIT            NOT NULL,
    units               TINYINT        NOT NULL CONSTRAINT DF_FactSales_units DEFAULT 1,  -- verified: one order item = one unit
    selling_price       DECIMAL(10,2)  NOT NULL,
    product_cost        DECIMAL(12,4)  NOT NULL,
    gross_profit        DECIMAL(12,4)  NOT NULL,
    cost_source         NVARCHAR(20)   NOT NULL   -- 'Inventory item' or 'Catalogue' (fallback when the unit link is missing)
);
CREATE INDEX IX_FactSales_product_date ON analytics.FactSales (product_id, created_at) INCLUDE (is_valid_sale, selling_price, product_cost);
CREATE INDEX IX_FactSales_date ON analytics.FactSales (sales_date_key);

CREATE TABLE analytics.FactInventory (
    inventory_item_id  INT            NOT NULL CONSTRAINT PK_FactInventory PRIMARY KEY,
    product_id         INT            NOT NULL CONSTRAINT FK_FactInventory_Product REFERENCES analytics.DimProduct (product_id),
    created_date_key   INT            NOT NULL CONSTRAINT FK_FactInventory_Created REFERENCES analytics.DimDate (date_key),
    sold_date_key      INT            NULL     CONSTRAINT FK_FactInventory_Sold    REFERENCES analytics.DimDate (date_key),
    created_at         DATETIME2(6)   NOT NULL,
    sold_at            DATETIME2(6)   NULL,
    cost               DECIMAL(12,4)  NOT NULL,
    is_sold            BIT            NOT NULL
);
CREATE INDEX IX_FactInventory_product ON analytics.FactInventory (product_id) INCLUDE (created_at, sold_at);
GO

/* ---------- Build procedure ---------- */
CREATE OR ALTER PROCEDURE analytics.usp_load_star_schema
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;   -- any error rolls back the whole transaction

    BEGIN TRANSACTION;

    IF OBJECT_ID(N'analytics.ProductEligibility', N'U') IS NOT NULL   -- created in 05; references DimProduct
        DELETE FROM analytics.ProductEligibility;
    DELETE FROM analytics.FactSales;
    DELETE FROM analytics.FactInventory;
    DELETE FROM analytics.DimProduct;
    DELETE FROM analytics.DimDate;
    DELETE FROM analytics.EligibilityRules;

    /* Rules: config/eligibility_rules.json -> staging -> analytics */
    INSERT INTO analytics.EligibilityRules (category, category_enabled, minimum_asp, maximum_asp, minimum_gross_margin,
           minimum_available_inventory, minimum_units_sold_30d, minimum_post_discount_margin, discount_percentage)
    SELECT category, category_enabled, minimum_asp, maximum_asp, minimum_gross_margin,
           minimum_available_inventory, minimum_units_sold_30d, minimum_post_discount_margin, discount_percentage
    FROM staging.eligibility_rules;

    /* DimDate: one row per day covering every inventory and sales timestamp (whole months). */
    DECLARE @first DATE, @last DATE;
    SELECT @first = DATEFROMPARTS(YEAR(MIN(d)), MONTH(MIN(d)), 1), @last = EOMONTH(MAX(d))
    FROM (SELECT CAST(created_at AS DATE) FROM staging.inventory_items
          UNION ALL SELECT CAST(sold_at AS DATE) FROM staging.inventory_items
          UNION ALL SELECT CAST(created_at AS DATE) FROM staging.order_items) AS x(d);

    WITH n AS (   -- tally of 0..N built from a system view (no loops, no recursion limit)
        SELECT TOP (DATEDIFF(DAY, @first, @last) + 1) ROW_NUMBER() OVER (ORDER BY (SELECT NULL)) - 1 AS i
        FROM sys.all_objects a CROSS JOIN sys.all_objects b
    ), d AS (
        SELECT DATEADD(DAY, i, @first) AS [date] FROM n
    ), dw AS (
        SELECT [date], (DATEDIFF(DAY, '19000101', [date]) % 7) + 1 AS dow FROM d   -- 1900-01-01 was a Monday
    )
    INSERT INTO analytics.DimDate
    SELECT CONVERT(INT, CONVERT(CHAR(8), [date], 112)), [date], YEAR([date]), DATEPART(QUARTER, [date]),
           CONCAT(N'Q', DATEPART(QUARTER, [date])), MONTH([date]), DATENAME(MONTH, [date]), CONVERT(NCHAR(7), [date], 126),
           DATEPART(ISO_WEEK, [date]), DATEADD(DAY, 1 - dow, [date]), dow, DATENAME(WEEKDAY, [date]),
           CASE WHEN dow IN (6, 7) THEN 1 ELSE 0 END
    FROM dw;

    INSERT INTO analytics.DimProduct
    SELECT product_id, sku, ISNULL(product_name, N'Unknown'), ISNULL(brand, N'Unknown'), category, department,
           retail_price, cost, (retail_price - cost) / NULLIF(retail_price, 0), distribution_center_id
    FROM staging.products;

    INSERT INTO analytics.FactInventory
    SELECT inventory_item_id, product_id,
           CONVERT(INT, CONVERT(CHAR(8), created_at, 112)),
           CASE WHEN sold_at IS NOT NULL THEN CONVERT(INT, CONVERT(CHAR(8), sold_at, 112)) END,
           created_at, sold_at, cost, CASE WHEN sold_at IS NULL THEN 0 ELSE 1 END
    FROM staging.inventory_items;

    /* Cost comes from the sold inventory unit when the (re-derived) link exists, otherwise from the catalogue. */
    INSERT INTO analytics.FactSales (order_item_id, order_id, product_id, inventory_item_id, sales_date_key, sales_date,
           created_at, order_item_status, is_valid_sale, units, selling_price, product_cost, gross_profit, cost_source)
    SELECT oi.order_item_id, oi.order_id, oi.product_id, oi.inventory_item_id,
           CONVERT(INT, CONVERT(CHAR(8), oi.created_at, 112)), CAST(oi.created_at AS DATE), oi.created_at,
           oi.status, s.is_valid_sale, 1, oi.sale_price,
           COALESCE(ii.cost, p.cost),
           oi.sale_price - COALESCE(ii.cost, p.cost),
           CASE WHEN ii.inventory_item_id IS NOT NULL THEN N'Inventory item' ELSE N'Catalogue' END
    FROM staging.order_items AS oi
    INNER JOIN analytics.SaleStatus AS s ON s.order_item_status = oi.status
    INNER JOIN staging.products AS p ON p.product_id = oi.product_id
    LEFT JOIN staging.inventory_items AS ii ON ii.inventory_item_id = oi.inventory_item_id;

    COMMIT TRANSACTION;
END;
GO
