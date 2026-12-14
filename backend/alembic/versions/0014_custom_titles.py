"""Persist display titles independently of generated content."""
from alembic import op
import sqlalchemy as sa

revision = '0014'
down_revision = '0013'
branch_labels = None
depends_on = None

TABLES = (
    'experiments', 'task_attempts', 'conversations', 'conversation_messages',
    'research_sessions', 'research_reports',
)


def upgrade():
    schema = sa.inspect(op.get_bind())
    for table in TABLES:
        # Some older revisions create their tables through current ORM metadata.
        existing = next((column for column in schema.get_columns(table) if column['name'] == 'custom_title'), None)
        if existing is None:
            op.add_column(table, sa.Column('custom_title', sa.Text(), nullable=True))
        elif existing['type']._type_affinity is not sa.Text()._type_affinity or not existing['nullable']:
            raise RuntimeError(f'Incompatible reserved column {table}.custom_title')


def downgrade():
    for table in reversed(TABLES):
        op.drop_column(table, 'custom_title')
