-- For a fresh lab database. Roles must already exist. Never run with API credentials.
\set ON_ERROR_STOP on
BEGIN;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA app,authn,skill,ops TO great_api;
GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA app,authn,skill TO great_api;
GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA app,authn,skill TO great_api;
GRANT SELECT ON ops.site,ops.alembic_version,ops.gates TO great_api;
GRANT UPDATE ON ops.gates TO great_api;
REVOKE UPDATE,DELETE,INSERT ON app.alembic_version,app.connector_schema_version,app.tool_schema,app.cloud_model_schema FROM great_api;
GRANT USAGE ON SCHEMA app,authn,skill,ops TO great_backup;
GRANT SELECT ON ALL TABLES IN SCHEMA app,authn,skill,ops TO great_backup;
GRANT SELECT ON ALL SEQUENCES IN SCHEMA app,authn,skill,ops TO great_backup;
-- Fail the entire grant transaction on over-privileged or incomplete restores.
DO $verify$
BEGIN
  IF (SELECT count(*) FROM ops.site WHERE NOT writable) <> 1
    OR EXISTS (SELECT FROM pg_roles WHERE rolname IN ('great_api','great_backup')
      AND (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls OR NOT rolcanlogin))
    OR EXISTS (SELECT FROM pg_class c JOIN pg_namespace n ON c.relnamespace=n.oid
      WHERE n.nspname IN ('ops','app','authn','skill') AND c.relkind IN ('r','p')
      AND (NOT has_table_privilege('great_backup', c.oid, 'SELECT')
      OR has_table_privilege('great_backup', c.oid, 'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')
      OR (n.nspname='ops' AND c.relname<>'gates'
        AND has_table_privilege('great_api', c.oid, 'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER'))))
    OR NOT has_table_privilege('great_api','app.knowledge_chunks','SELECT')
    OR NOT has_table_privilege('great_api','ops.gates','UPDATE')
    OR NOT has_table_privilege('great_api','ops.site','SELECT')
  THEN
    RAISE EXCEPTION 'Restored roles or site state invalid';
  END IF;
END
$verify$;
COMMIT;
