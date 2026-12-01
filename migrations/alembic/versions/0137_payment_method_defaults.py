"""Разрешить автоматически созданные способы при последующем включении провайдера."""

from alembic import op
from sqlalchemy import inspect


revision = '0137'
down_revision = '0136'
branch_labels = None
depends_on = None


def upgrade() -> None:
    if inspect(op.get_bind()).has_table('payment_method_configs'):
        # При создании обе даты выставлялись одним PostgreSQL now(). У изменённой
        # через админку строки updated_at уже другой. Провайдер дополнительно
        # проверяется по текущим настройкам перед показом и созданием платежа.
        op.execute(
            'UPDATE payment_method_configs SET is_enabled = true WHERE is_enabled = false AND updated_at = created_at'
        )


def downgrade() -> None:
    # Старое состояние провайдера в момент первичной настройки не сохранялось.
    pass
