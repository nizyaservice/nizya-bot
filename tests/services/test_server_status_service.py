"""Публичный статус узлов из панели Remnawave."""

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.cabinet.routes import public_catalog
from app.config import Settings, settings
from app.external.remnawave_api import RemnaWaveAPI
from app.external.remnawave_errors import RemnaWaveAPIError
from app.services.remnawave_service import RemnaWaveService
from app.services.server_status_service import ServerStatusService
from app.services.system_settings_service import BotConfigurationService


@pytest.fixture
def panel_request(monkeypatch):
    api = RemnaWaveAPI(base_url='https://panel.invalid', api_key='test')
    request = AsyncMock()
    monkeypatch.setattr(api, '_make_request', request)

    @asynccontextmanager
    async def client(_service):
        yield api

    monkeypatch.setattr(RemnaWaveService, 'get_api_client', client)
    monkeypatch.setattr(settings, 'SERVER_STATUS_MODE', 'remnawave')
    monkeypatch.setattr(public_catalog, 'server_status_service', ServerStatusService())
    return request


def _node(name, country, *, connected, disabled=False):
    return {
        'uuid': f'uuid-{country}',
        'name': name,
        'address': '192.0.2.1',
        'countryCode': country,
        'isConnected': connected,
        'isDisabled': disabled,
    }


async def test_public_status_uses_panel_status_and_country(panel_request):
    panel_request.return_value = {
        'response': [
            _node('🇷🇺 Москва', 'RU', connected=True),
            _node('Финляндия', 'FI', connected=False),
            _node('Германия', 'DE', connected=True, disabled=True),
        ]
    }

    status, cached = await asyncio.gather(public_catalog.public_server_status(), public_catalog.public_server_status())

    panel_request.assert_awaited_once_with('GET', '/api/nodes')
    assert status == cached
    assert status['enabled'] is True
    assert (status['total'], status['online'], status['offline']) == (3, 1, 2)
    assert status['servers'] == [
        {
            'name': '🇷🇺 Москва',
            'display_name': 'Москва',
            'flag': '🇷🇺',
            'latency_ms': None,
            'is_online': True,
            'is_disabled': False,
        },
        {
            'name': 'Финляндия',
            'display_name': 'Финляндия',
            'flag': '🇫🇮',
            'latency_ms': None,
            'is_online': False,
            'is_disabled': False,
        },
        {
            'name': 'Германия',
            'display_name': 'Германия',
            'flag': '🇩🇪',
            'latency_ms': None,
            'is_online': False,
            'is_disabled': True,
        },
    ]


async def test_public_status_reports_panel_failure(panel_request):
    panel_request.side_effect = RemnaWaveAPIError('Panel unavailable', 503)

    with pytest.raises(HTTPException) as error:
        await public_catalog.public_server_status()

    assert error.value.status_code == 503


def test_legacy_status_mode_works_from_environment_and_database(monkeypatch):
    monkeypatch.setenv('SERVER_STATUS_MODE', 'xray')
    assert Settings(_env_file=None).get_server_status_mode() == 'remnawave'

    monkeypatch.setattr(settings, 'SERVER_STATUS_MODE', 'disabled')
    monkeypatch.setattr(BotConfigurationService, '_env_override_keys', set())
    BotConfigurationService._apply_to_settings('SERVER_STATUS_MODE', 'xray')
    assert settings.get_server_status_mode() == 'remnawave'
