"""Install the BM25 tables and backfill existing canonical versions atomically."""

from importlib.resources import files

from alembic import op
from great_agent.pg.lexical_index import bootstrap_lexical

revision = "pg_0002"
down_revision = "pg_0001"
branch_labels = None
depends_on = None


def upgrade():
    ddl = files("great_agent.pg").joinpath("pg_0002.sql").read_text(encoding="utf-8")
    stamp = "UPDATE ops.alembic_version SET version_num='pg_0002' WHERE version_num='pg_0001';"
    if ddl.count(stamp) != 1:
        raise RuntimeError("lexical revision management statement missing")
    connection = op.get_bind()
    connection.exec_driver_sql(ddl.replace(stamp, ""))
    bootstrap_lexical(connection.connection.driver_connection)


def downgrade():
    raise RuntimeError("restore the verified offline backup into an empty database")
