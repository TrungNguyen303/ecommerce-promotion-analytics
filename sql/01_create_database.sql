/* 01_create_database.sql
   Creates the project database and its three schemas. Safe to rerun (idempotent).
     staging   - validated copies of the source files, loaded by src/etl_pipeline.py (full refresh)
     analytics - star schema, product metrics and eligibility engine
     reporting - views consumed by Power BI and the CSV export
*/
IF DB_ID(N'ecommerce_promotion_analytics') IS NULL
    CREATE DATABASE ecommerce_promotion_analytics;
GO

USE ecommerce_promotion_analytics;
GO

IF SCHEMA_ID(N'staging')   IS NULL EXEC (N'CREATE SCHEMA staging');
IF SCHEMA_ID(N'analytics') IS NULL EXEC (N'CREATE SCHEMA analytics');
IF SCHEMA_ID(N'reporting') IS NULL EXEC (N'CREATE SCHEMA reporting');
GO
