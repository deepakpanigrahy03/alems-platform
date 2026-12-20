-- v151 (46.18): goal_attempt.abort_reason, ADD COLUMN only.
-- Set when an attempt was interrupted (heat stop, sensor loss, crash, kill)
-- and never finished. When it is set, outcome and run_id carry no meaning
-- (they keep the start placeholders 'failure' and -1). Analysis reads
-- v_goal_attempt (v152), which excludes these rows.
ALTER TABLE goal_attempt ADD COLUMN abort_reason TEXT
    CHECK(abort_reason IS NULL OR abort_reason IN ('heat_stop','sensor_loss','crash','killed'));
