/* 02_create_staging_tables.sql
   Staging tables for the six validated source datasets plus an ETL run log.
   Tables are created only if missing; the ETL performs a full refresh (DELETE + INSERT in one transaction).

   Conventions
     - All timestamps are UTC, stored as DATETIME2(6) (source precision is microseconds).
     - Prices DECIMAL(10,2): source floats are float32 artefacts of 2-decimal prices (5.949999809 -> 5.95).
     - Costs DECIMAL(12,4): costs are derived values with more than two meaningful decimals.
     - Source column `id` is renamed to an explicit key name (product_id, order_item_id, ...).
*/
USE ecommerce_promotion_analytics;
GO

/* ---------- products: one row per product ---------- */
IF OBJECT_ID(N'staging.products', N'U') IS NULL
CREATE TABLE staging.products (
    product_id              INT            NOT NULL CONSTRAINT PK_stg_products PRIMARY KEY,
    sku                     NVARCHAR(50)   NOT NULL CONSTRAINT UQ_stg_products_sku UNIQUE,
    product_name            NVARCHAR(255)  NULL,      -- 2 source rows have no name (kept, shown as 'Unknown' downstream)
    brand                   NVARCHAR(100)  NULL,      -- 24 source rows have no brand (kept)
    category                NVARCHAR(100)  NOT NULL,
    department              NVARCHAR(20)   NOT NULL,
    retail_price            DECIMAL(10,2)  NOT NULL CONSTRAINT CK_stg_products_price CHECK (retail_price >= 0),
    cost                    DECIMAL(12,4)  NOT NULL CONSTRAINT CK_stg_products_cost  CHECK (cost >= 0),
    distribution_center_id  INT            NOT NULL
);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_stg_products_category')
    CREATE INDEX IX_stg_products_category ON staging.products (category);
GO

/* ---------- orders: one row per order ---------- */
IF OBJECT_ID(N'staging.orders', N'U') IS NULL
CREATE TABLE staging.orders (
    order_id      INT           NOT NULL CONSTRAINT PK_stg_orders PRIMARY KEY,
    user_id       INT           NOT NULL,
    status        NVARCHAR(20)  NOT NULL,
    gender        NCHAR(1)      NULL,
    created_at    DATETIME2(6)  NOT NULL,
    shipped_at    DATETIME2(6)  NULL,
    delivered_at  DATETIME2(6)  NULL,
    returned_at   DATETIME2(6)  NULL,
    num_of_item   SMALLINT      NOT NULL CONSTRAINT CK_stg_orders_items CHECK (num_of_item > 0)
);
GO

/* ---------- inventory_items: one row per physical unit ---------- */
IF OBJECT_ID(N'staging.inventory_items', N'U') IS NULL
CREATE TABLE staging.inventory_items (
    inventory_item_id       INT            NOT NULL CONSTRAINT PK_stg_inventory_items PRIMARY KEY,
    product_id              INT            NOT NULL CONSTRAINT FK_stg_inventory_product REFERENCES staging.products (product_id),
    created_at              DATETIME2(6)   NOT NULL,
    sold_at                 DATETIME2(6)   NULL,      -- NULL = unit not sold (legitimate)
    cost                    DECIMAL(12,4)  NOT NULL CONSTRAINT CK_stg_inventory_cost CHECK (cost >= 0),
    distribution_center_id  INT            NOT NULL,
    CONSTRAINT CK_stg_inventory_dates CHECK (sold_at IS NULL OR sold_at >= created_at)
);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_stg_inventory_product')
    CREATE INDEX IX_stg_inventory_product ON staging.inventory_items (product_id) INCLUDE (created_at, sold_at, cost);
GO

/* ---------- order_items: one row per order item (= one unit) ---------- */
IF OBJECT_ID(N'staging.order_items', N'U') IS NULL
CREATE TABLE staging.order_items (
    order_item_id             INT            NOT NULL CONSTRAINT PK_stg_order_items PRIMARY KEY,
    order_id                  INT            NOT NULL CONSTRAINT FK_stg_order_items_order   REFERENCES staging.orders (order_id),
    user_id                   INT            NOT NULL,
    product_id                INT            NOT NULL CONSTRAINT FK_stg_order_items_product REFERENCES staging.products (product_id),
    source_inventory_item_id  INT            NOT NULL,  -- value as delivered; points to an unsold unit (see docs/data_profile.md)
    inventory_item_id         INT            NULL CONSTRAINT FK_stg_order_items_inventory REFERENCES staging.inventory_items (inventory_item_id),
                                                         -- re-derived sold unit: same product_id and sold_at = created_at
    status                    NVARCHAR(20)   NOT NULL,
    created_at                DATETIME2(6)   NOT NULL,
    shipped_at                DATETIME2(6)   NULL,
    delivered_at              DATETIME2(6)   NULL,
    returned_at               DATETIME2(6)   NULL,
    sale_price                DECIMAL(10,2)  NOT NULL CONSTRAINT CK_stg_order_items_price CHECK (sale_price >= 0)
);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_stg_order_items_product_date')
    CREATE INDEX IX_stg_order_items_product_date ON staging.order_items (product_id, created_at) INCLUDE (status, sale_price, inventory_item_id);
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_stg_order_items_order')
    CREATE INDEX IX_stg_order_items_order ON staging.order_items (order_id);
GO

/* ---------- programme_enrolment: simulated, one row per enrolled product ---------- */
IF OBJECT_ID(N'staging.programme_enrolment', N'U') IS NULL
CREATE TABLE staging.programme_enrolment (
    programme_id         NVARCHAR(30)  NOT NULL,
    product_id           INT           NOT NULL CONSTRAINT FK_stg_enrolment_product REFERENCES staging.products (product_id),
    enrolment_date       DATE          NOT NULL,
    enrolment_status     NVARCHAR(20)  NOT NULL CONSTRAINT CK_stg_enrolment_status CHECK (enrolment_status IN (N'Active', N'Withdrawn')),
    discount_percentage  DECIMAL(5,4)  NOT NULL CONSTRAINT CK_stg_enrolment_discount CHECK (discount_percentage BETWEEN 0 AND 1),
    CONSTRAINT PK_stg_programme_enrolment PRIMARY KEY (programme_id, product_id)
);
GO

/* ---------- eligibility_rules: one row per category (from config/eligibility_rules.json) ---------- */
IF OBJECT_ID(N'staging.eligibility_rules', N'U') IS NULL
CREATE TABLE staging.eligibility_rules (
    category                      NVARCHAR(100) NOT NULL CONSTRAINT PK_stg_eligibility_rules PRIMARY KEY,
    category_enabled              BIT           NOT NULL,
    minimum_asp                   DECIMAL(10,2) NOT NULL,
    maximum_asp                   DECIMAL(10,2) NOT NULL,
    minimum_gross_margin          DECIMAL(5,4)  NOT NULL,
    minimum_available_inventory   INT           NOT NULL,
    minimum_units_sold_30d        INT           NOT NULL,
    minimum_post_discount_margin  DECIMAL(5,4)  NOT NULL,
    discount_percentage           DECIMAL(5,4)  NOT NULL,
    CONSTRAINT CK_stg_rules_asp CHECK (minimum_asp <= maximum_asp)
);
GO

/* ---------- etl_run_log: one row per table per pipeline run ---------- */
IF OBJECT_ID(N'staging.etl_run_log', N'U') IS NULL
CREATE TABLE staging.etl_run_log (
    run_log_id        INT IDENTITY(1,1) CONSTRAINT PK_stg_etl_run_log PRIMARY KEY,
    run_id            NVARCHAR(40)   NOT NULL,
    source_table      NVARCHAR(50)   NOT NULL,
    started_at        DATETIME2(3)   NOT NULL,
    finished_at       DATETIME2(3)   NULL,
    input_rows        INT            NULL,
    duplicate_rows    INT            NULL,
    rejected_rows     INT            NULL,
    accepted_rows     INT            NULL,
    loaded_rows       INT            NULL,
    status            NVARCHAR(20)   NOT NULL,
    error_details     NVARCHAR(MAX)  NULL
);
GO
