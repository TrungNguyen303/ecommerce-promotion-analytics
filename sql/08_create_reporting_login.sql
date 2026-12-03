/* 08_create_reporting_login.sql
   Least-privilege login for Power BI: SELECT on the `reporting` schema only (no staging/analytics access, no writes).
   The password is NOT stored here. src/run_pipeline.py replaces {{POWERBI_PASSWORD}} with MSSQL_POWERBI_PASSWORD
   from .env at run time. To run manually in SSMS/Azure Data Studio, replace the placeholder yourself.
*/
USE master;
GO
IF SUSER_ID(N'powerbi_reader') IS NULL
    CREATE LOGIN powerbi_reader WITH PASSWORD = N'{{POWERBI_PASSWORD}}', CHECK_POLICY = ON, DEFAULT_DATABASE = ecommerce_promotion_analytics;
ELSE
    ALTER LOGIN powerbi_reader WITH PASSWORD = N'{{POWERBI_PASSWORD}}';
GO

USE ecommerce_promotion_analytics;
GO
IF USER_ID(N'powerbi_reader') IS NULL
    CREATE USER powerbi_reader FOR LOGIN powerbi_reader WITH DEFAULT_SCHEMA = reporting;
GO
GRANT SELECT ON SCHEMA::reporting TO powerbi_reader;
-- Views are owned by dbo, so ownership chaining lets the login read the underlying analytics tables
-- through the views without any direct permission on them.
GO
