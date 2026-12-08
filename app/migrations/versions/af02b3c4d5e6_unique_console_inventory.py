"""Record each console inventory id once per user and kind

Revision ID: af02b3c4d5e6
Revises: af01a2b3c4d5

"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = 'af02b3c4d5e6'
down_revision = 'af01a2b3c4d5'
branch_labels = None
depends_on = None


def upgrade():
    # Concurrent reports could insert the same id twice; keep the first of each.
    op.execute(
        'DELETE FROM console_inventory WHERE id NOT IN '
        '(SELECT MIN(id) FROM console_inventory GROUP BY user_id, kind, app_id)')
    op.create_index('uq_console_inventory_user_kind_app', 'console_inventory',
                    ['user_id', 'kind', 'app_id'], unique=True)
    # SQLite treats NULLs as distinct, so the no-user inventory needs its own index.
    op.create_index('uq_console_inventory_anonymous_kind_app', 'console_inventory',
                    ['kind', 'app_id'], unique=True,
                    sqlite_where=sa.text('user_id IS NULL'))


def downgrade():
    op.drop_index('uq_console_inventory_anonymous_kind_app', table_name='console_inventory')
    op.drop_index('uq_console_inventory_user_kind_app', table_name='console_inventory')
