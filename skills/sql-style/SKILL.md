---
name: sql-style
description: SQL writing conventions for the Music Store project (PostgreSQL). Follow when adding or editing queries.
---

# SQL style for this repository

- SQL keywords in UPPERCASE (SELECT, FROM, JOIN, GROUP BY, ORDER BY, LIMIT).
- Put each main clause on its own line (SELECT / FROM / JOIN / WHERE / GROUP BY / ORDER BY / LIMIT).
- Every new query gets a block comment directly above it in the form `/* Qn: one line description */`, where n continues the existing numbering.
- Add new queries before the "source" / "Thank You" footer comments, never after them.
- Use column aliases with AS for aggregates, in snake_case (total_spending, invoice_count).
- Use explicit JOIN ... ON, never comma joins.
- Query PostgreSQL syntax only. Do not touch Music_Store_database.sql (the schema and data dump).
- End each query with a semicolon.
