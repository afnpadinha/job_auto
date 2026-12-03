-- Runs once, on first start with an empty volume, right after schema.sql.
-- The tests wipe and reload their own database, so it must be separate from the real one.
CREATE DATABASE job_scout_test;
