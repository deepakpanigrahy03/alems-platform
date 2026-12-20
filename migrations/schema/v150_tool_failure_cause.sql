-- v150: cause class of every failed tool call (SPEC 46.18c3d, master decision 2). Derived from the stored
-- arguments; no new table, no writes. Arguments are stored from 46.18b on: earlier rows are not_recorded.
CREATE VIEW IF NOT EXISTS v_tool_failure_cause AS
SELECT oe.event_id, oe.run_id, oe.tool_name,
  CASE
    WHEN oe.tool_args_json IS NULL THEN 'not_recorded'
    WHEN TRIM(oe.tool_args_json) IN ('{}', 'null', '""', '') THEN 'empty_arguments'
    WHEN oe.tool_name = 'file_processor' AND (json_extract(oe.tool_args_json, '$.operation') IS NULL
         OR json_extract(oe.tool_args_json, '$.filename') IS NULL) THEN 'wrong_argument_name'
    WHEN oe.tool_name = 'database_query' AND json_extract(oe.tool_args_json, '$.query') IS NULL THEN 'wrong_argument_name'
    WHEN oe.tool_name = 'database_query' THEN 'invalid_sql'
    WHEN oe.tool_name = 'api_query' AND json_extract(oe.tool_args_json, '$.endpoint') IS NULL THEN 'wrong_argument_name'
    WHEN oe.tool_name = 'api_query' THEN 'stub_unreachable'
    WHEN oe.tool_name = 'calculator' AND json_extract(oe.tool_args_json, '$.expression') IS NULL THEN 'wrong_argument_name'
    ELSE 'other'
  END AS cause
FROM orchestration_events oe
WHERE oe.event_type = 'tool_call' AND oe.tool_success = 0;

INSERT INTO schema_version (version, applied_at, description)
VALUES (150, datetime('now'), 'view v_tool_failure_cause');
