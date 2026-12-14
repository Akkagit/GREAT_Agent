"""Register immutable machine output without rewriting existing version or citation rows."""
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade():
    from great_agent.db.models import Base
    from great_agent.db.schema import _verify_reserved_extensions
    from great_agent.db.knowledge_schema import ARTIFACT_TABLE_ORDER, create_knowledge_fts
    bind = op.get_bind()
    _verify_reserved_extensions(bind.engine)
    for name in ARTIFACT_TABLE_ORDER:
        Base.metadata.tables[name].create(bind, checkfirst=True)
    create_knowledge_fts(bind)


def downgrade():
    from great_agent.db.knowledge_schema import ARTIFACT_TABLE_ORDER, _OLD_TRIGGERS
    bind = op.get_bind()
    if bind.exec_driver_sql("SELECT 1 FROM knowledge_artifact_bindings LIMIT 1").first():
        raise RuntimeError("Registered knowledge artifacts require restoring the pre-migration backup.")
    for name in reversed(ARTIFACT_TABLE_ORDER):
        bind.exec_driver_sql(f"DROP TABLE {name}")
    for name, ddl in _OLD_TRIGGERS.items():
        bind.exec_driver_sql(f"DROP TRIGGER {name}")
        bind.exec_driver_sql(ddl)
