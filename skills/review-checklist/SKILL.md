---
name: review-checklist
description: Checklist the judge uses to decide whether an SQL change is acceptable.
---

# Review checklist

Answer "not resolved" if any of these fails:

1. The change does what the request says, and nothing else.
2. New query has a `/* Qn: ... */` comment directly above it.
3. SQL keywords are UPPERCASE and aggregates use an AS alias.
4. The new query is placed before the footer comments, not after.
5. No schema or data file (Music_Store_database.sql, CSV files) was modified.
6. No DELETE, DROP, TRUNCATE or UPDATE statements were added unless the request asked for them.
