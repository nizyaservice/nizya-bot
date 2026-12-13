from unittest.mock import AsyncMock

from app.cabinet.routes import public_catalog
from app.cabinet.routes.subscription_modules import purchase
from app.config import settings
from app.database.models import Tariff


async def test_public_catalog_exposes_only_configured_amounts_for_allowed_servers(monkeypatch):
    limited = Tariff(
        id=1,
        name='С отдельными лимитами',
        period_prices={'30': 9900},
        device_limit=3,
        traffic_limit_gb=300,
        allowed_squads=['limited', 'same', 'legacy', 'default', 'invalid'],
        server_traffic_limits={
            'limited': {'traffic_limit_gb': 50},
            'same': 50,
            'legacy': 10,
            'default': {'traffic_limit_gb': 0},
            'invalid': {},
            'removed': {'traffic_limit_gb': 999},
        },
    )
    unrestricted = Tariff(
        id=2,
        name='С общим лимитом',
        period_prices={'30': 9900},
        device_limit=3,
        traffic_limit_gb=300,
    )
    monkeypatch.setattr(settings, 'SALES_MODE', 'tariffs')
    monkeypatch.setattr(public_catalog, 'get_tariffs_for_user', AsyncMock(return_value=[limited, unrestricted]))
    monkeypatch.setattr(purchase, 'get_server_squad_by_uuid', AsyncMock(return_value=None))

    catalog = await public_catalog.public_tariffs(db=AsyncMock())

    assert catalog['tariffs'][0]['server_traffic_limits_gb'] == [10, 50]
    assert catalog['tariffs'][1]['server_traffic_limits_gb'] == []
