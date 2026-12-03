# E-commerce Promotion Analytics
An end-to-end analytics project combining Python, SQL Server and Power BI to decide which products should join a promotional programme, and to monitor it in a dashboard.

<p align="center">
  <img src="docs/images/page1_programme_overview.png" alt="Programme Overview dashboard" width="800"/>
</p>

## 📌 Project Overview
An online marketplace runs a **"Buy 5, save 5%"** promotion. Checking thousands of products by hand is slow, and products keep moving in and out of eligibility as prices, margins, stock and sales change.

Using **Python, SQL Server and Power BI**, I built a pipeline that checks all **29,120 products** against business rules and recommends one action for each:
- **ADD**: eligible but not enrolled
- **KEEP**: eligible and enrolled
- **REMOVE**: enrolled but no longer eligible
- **EXCLUDE**: not eligible and not enrolled

---

## ⚙️ Tools & Technologies
- **Python (Pandas, SQLAlchemy)**: data profiling, cleaning and loading
- **SQL Server (T-SQL)**: star schema, business rules and validation
- **Power BI (DAX)**: semantic model and dashboard
- **Git**: version control

---

## 🔄 Project Workflow

1. **Data Profiling (Python)**
   - Explored 830,000+ records (products, orders, order items, inventory)
   - Found a broken link between sales and inventory and rebuilt it for all 181,759 sales

2. **Data Loading (Python → SQL Server)**
   - Validated keys, missing values, dates and amounts
   - Loaded everything into SQL Server in one safe, repeatable step

3. **Business Logic (SQL)**
   - Built a star schema (products, dates, sales, inventory)
   - Calculated 30-day sales, ASP, gross margin and available stock for every product
   - Checked each product against the rules (category, price $5–$50, margin ≥ 40%, stock ≥ 5, at least 1 sale in 30 days) using CTEs, CASE and window functions
   - Verified the results with 59 SQL validation checks

4. **Visualization (Power BI)**
   - Built a two-page dashboard: Programme Overview and Product Selection
   - Wrote DAX measures (`CALCULATE`, `DIVIDE`, `REMOVEFILTERS`) for eligibility rate, coverage, margin and stock KPIs
   - Added an exportable product table with colour-coded actions

---

## 📊 Key Insights

- 🎯 **Eligible Products**
  Only **3,816 of 29,120 products (13%)** meet every rule

- 📉 **Main Blocker: Sales**
  In every promotion category only **30–41% of products** sold anything in the last 30 days, so sales is the rule that excludes the most products

- ➕ **Products to Add**
  **2,981** eligible products are not in the programme yet: only **22%** of eligible products are enrolled

- ➖ **Products to Remove**
  **2,262** enrolled products no longer qualify, and **87%** of them had no sales in the last 30 days

- 🏷️ **Category Gap**
  Eligibility ranges from **9.6% (Leggings)** to **38.2% (Underwear)**. Low margins hold back Socks and Leggings

---

## 📈 Dashboard Preview

<p align="center">
  <img src="docs/images/page2_product_selection.png" alt="Product Selection dashboard" width="800"/>
</p>

---

**Data:** the synthetic [theLook e-commerce dataset](https://www.kaggle.com/datasets/mustafakeser4/looker-ecommerce-bigquery-dataset) from Kaggle. The promotion and the product enrolment are simulated for this project.
