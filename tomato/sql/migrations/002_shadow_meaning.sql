-- How a shadow reply was scored. Rows from before meaning scoring stay NULL and are left out of the report.
ALTER TABLE shadow_results ADD COLUMN IF NOT EXISTS scored_by TEXT;
