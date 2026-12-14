"""Allow private general conversations before a library exists."""
from alembic import op
import sqlalchemy as sa

revision = '0013'
down_revision = '0012'
branch_labels = None
depends_on = None

TABLE = 'knowledge_conversation_bindings'


def upgrade():
    from great_agent.db.schema import _verify_reserved_extensions
    bind = op.get_bind()
    _verify_reserved_extensions(bind.engine)
    columns = sa.inspect(bind).get_columns(TABLE)
    if next(col for col in columns if col['name']=='base_id')['nullable']:
        return  # Current create_all bootstrap already uses optional library bindings.
    with op.batch_alter_table(TABLE) as batch:
        batch.alter_column('base_id',existing_type=sa.String(36),nullable=True)


def downgrade():
    if op.get_bind().exec_driver_sql('SELECT 1 FROM knowledge_conversation_bindings WHERE base_id IS NULL LIMIT 1').first():
        raise RuntimeError('Cannot downgrade a database containing unbound conversations; restore a compatible backup.')
    with op.batch_alter_table(TABLE) as batch:
        batch.alter_column('base_id',existing_type=sa.String(36),nullable=False)
