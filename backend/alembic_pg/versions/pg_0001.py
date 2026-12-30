"""Bootstrap the same empty PostgreSQL baseline used by the offline importer."""

from importlib.resources import files

from alembic import op

revision = "pg_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    # The standalone importer owns these statements when bootstrapping a batch.
    # Alembic and env.py own them when creating an empty schema for future upgrades.
    ddl = files("great_agent.pg").joinpath("pg_0001.sql").read_text(encoding="utf-8")
    for statement in (
        "CREATE SCHEMA ops;",
        "CREATE TABLE ops.alembic_version(version_num varchar(32) PRIMARY KEY);",
        "INSERT INTO ops.alembic_version VALUES ('pg_0001');",
    ):
        if ddl.count(statement) != 1:
            raise RuntimeError("baseline management statement missing")
        ddl = ddl.replace(statement, "")
    op.get_bind().exec_driver_sql(ddl)
    op.execute(
        "ALTER TABLE ops.alembic_version RENAME CONSTRAINT alembic_version_pkc TO alembic_version_pkey"
    )


def downgrade():
    raise RuntimeError("restore the verified offline backup into an empty database")
