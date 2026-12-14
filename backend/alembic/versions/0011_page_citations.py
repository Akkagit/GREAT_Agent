"""Support real page spans alongside immutable legacy chunk citations."""
from alembic import op
import sqlalchemy as sa

revision = '0011'
down_revision = '0010'
branch_labels = None
depends_on = None

_TABLE = 'knowledge_message_citations'
_CHECK = "(source_kind = 'chunk' AND chunk_id IS NOT NULL AND page_id IS NULL) OR (source_kind = 'page' AND page_id IS NOT NULL AND chunk_id IS NULL)"


def upgrade():
    from great_agent.db.schema import _verify_reserved_extensions
    bind = op.get_bind()
    _verify_reserved_extensions(bind.engine)
    columns = {column['name'] for column in sa.inspect(bind).get_columns(_TABLE)}
    if 'source_kind' in columns:
        return  # Verified create_all bootstrap already has the new shape.
    with op.batch_alter_table(_TABLE) as batch:
        batch.alter_column('chunk_id', existing_type=sa.String(36), nullable=True)
        batch.add_column(sa.Column('source_kind', sa.String(16), nullable=False, server_default='chunk'))
        batch.add_column(sa.Column('page_id', sa.String(36), nullable=True))
        batch.create_foreign_key('fk_knowledge_citation_page', 'knowledge_pages', ['page_id'], ['id'])
        batch.create_check_constraint('ck_knowledge_citation_source_kind', _CHECK)


def downgrade():
    bind = op.get_bind()
    if bind.execute(sa.text(f"SELECT 1 FROM {_TABLE} WHERE source_kind='page' LIMIT 1")).first():
        raise RuntimeError('Cannot downgrade a database containing page citations; restore a compatible backup instead.')
    page_fk = next(fk['name'] for fk in sa.inspect(bind).get_foreign_keys(_TABLE)
                   if fk['constrained_columns'] == ['page_id'])
    # create_all may use an unnamed FK; a naming convention makes that reflected
    # constraint addressable without rewriting or discarding any citation rows.
    convention = {'fk': 'fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s'}
    with op.batch_alter_table(_TABLE, naming_convention=convention) as batch:
        batch.drop_constraint('ck_knowledge_citation_source_kind', type_='check')
        batch.drop_constraint(page_fk or 'fk_knowledge_message_citations_page_id_knowledge_pages', type_='foreignkey')
        batch.drop_column('page_id')
        batch.drop_column('source_kind')
        batch.alter_column('chunk_id', existing_type=sa.String(36), nullable=False)
