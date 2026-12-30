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
COMMIT;
