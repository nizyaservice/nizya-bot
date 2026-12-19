"""Отзыв сессий кабинета при административной отвязке почты."""

import sqlalchemy as sa
from alembic import op


revision = '0138'
down_revision = '0137'
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table('users') and 'cabinet_auth_version' not in {
        column['name'] for column in inspector.get_columns('users')
    }:
        op.add_column('users', sa.Column('cabinet_auth_version', sa.Integer(), nullable=False, server_default='0'))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table('users') and 'cabinet_auth_version' in {
        column['name'] for column in inspector.get_columns('users')
    }:
        op.drop_column('users', 'cabinet_auth_version')
