# Architecture

## Runtime topology on this machine

Mac (Apple Silicon) plus a Windows 11 ARM VM in Parallels:

- **SQL Server 2022 Developer** runs in **Docker Desktop on the Mac** (`mcr.microsoft.com/mssql/server:2022-latest`, x86-64 under Rosetta). SQL Server can't be installed on Windows on ARM, so it can't run inside the VM.
- **Python ETL** runs on the Mac (`.venv`), using SQLAlchemy, pyodbc and Microsoft ODBC Driver 18 from Homebrew. It connects to `127.0.0.1,1433` (`localhost` adds about 10 s per login while the driver tries IPv6).
- **Power BI Desktop** runs in the Windows 11 VM and connects to the Mac's SQL Server through the Parallels host address (for example `10.211.55.2,1433`) in Import mode.

```mermaid
flowchart LR
    subgraph Mac
        RAW[data/raw/*.csv<br/>theLook, synthetic] --> PROF[profile_data.py]
        CFG[config/eligibility_rules.json] --> ETL
        GEN[generate_programme_data.py] --> ENR[data/generated/<br/>programme_enrolment.csv]
        RAW --> ETL[etl_pipeline.py<br/>validate · reject · load]
        ENR --> ETL
        ETL --> REJ[data/rejected/]
        ETL --> LOG[logs/]
        subgraph Docker["Docker: SQL Server 2022"]
            STG[(staging)] --> ANA[(analytics<br/>star schema +<br/>eligibility engine)]
            ANA --> REP[(reporting views)]
        end
        ETL -->|pyodbc, full refresh| STG
        REP --> EXP[export_recommendations.py] --> CSV[outputs/programme_recommendations.csv]
    end
    subgraph VM["Windows 11 VM"]
        PBI[Power BI Desktop<br/>Import mode]
    end
    REP -->|TCP 1433| PBI
```

## Data model

```mermaid
erDiagram
    DimDate ||--o{ FactSales : "date_key"
    DimProduct ||--o{ FactSales : "product_id"
    DimProduct ||--|| ProductEligibility : "product_id"
    DimProduct ||--o{ FactInventory : "product_id"
    EligibilityRules ||--o{ ProductEligibility : "category"
```

| Table | Grain |
|---|---|
| DimProduct | One row per product (29,120) |
| DimDate | One row per calendar day, 2018-11-01 to 2024-01-31 |
| FactSales | One row per order item, which is one unit (181,759 before filtering). Status is kept, so cancelled and returned items stay in the table and measures filter on them. |
| FactInventory | One row per physical inventory unit (490,705) |
| ProductEligibility | One row per product for the configured analysis date |
| EligibilityRules | One row per category |

Sales and inventory are each aggregated to product level **before** being joined to ProductEligibility. Raw order items are never joined to inventory rows, which avoids many-to-many fan-out.

`ProductEligibility` relates to `DimProduct` only, not to `DimDate`. Date slicers therefore filter historical sales and never change current eligibility.

## SQL layer (implemented)

| Script | Creates | Key technique |
|---|---|---|
| `03_create_analytics_model.sql` | Config tables, `DimProduct`, `DimDate`, `FactSales`, `FactInventory`, `analytics.usp_load_star_schema` | One transaction with `XACT_ABORT`. `DimDate` comes from a `ROW_NUMBER()` tally, with no loops. `FactSales` takes cost from the sold unit (`LEFT JOIN` with a `COALESCE` fallback to catalogue cost). |
| `04_product_metrics.sql` | `analytics.fn_product_metrics(@analysis_date, @window_days)` | Inline table-valued function. Sales and inventory are aggregated in separate CTEs before joining (no fan-out). `NULLIF` guards every division. `DATEADD` defines the window. |
| `05_eligibility_engine.sql` | `ProductEligibility`, `EligibilityRunLog`, `analytics.usp_refresh_product_eligibility` | A chain of CTEs (metrics → evaluated → scenario → flags → decided). Thresholds are joined from `EligibilityRules`. `CASE` builds the flags, reason and action. Window functions give category rank and eligibility rate. |
| `06_reporting_views.sql` | `reporting.vw_*` | A stable interface for Power BI. `vw_category_summary` computes margins from summed totals, not by averaging percentages. |
| `07_validation_queries.sql` | `analytics.usp_run_validation` | 59 checks in 10 groups, each returning expected vs actual. |

**Precision note:** `SUM()` of a DECIMAL returns DECIMAL(38,s). Subtracting two of those overflows the 38-digit limit, and SQL Server silently cuts the scale, which rounded gross profit to 2 decimals. The fix is to cast sums to DECIMAL(14,2) or (14,4) before doing arithmetic on them. One of the validation checks catches this.
