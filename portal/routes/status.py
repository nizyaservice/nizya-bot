"""Статус серверов — публичная страница.

Открыта без входа нарочно: «работает ли сервис прямо сейчас» — первый вопрос
и у того, кто выбирает VPN, и у того, у кого он перестал подключаться. Просить
ради ответа почту незачем.

Бот отдаёт кэшированный список хостов подписки через ``/public/server-status``.
"""

from __future__ import annotations

import json
import re
import unicodedata
from functools import cache
from pathlib import Path
from typing import Any

import structlog
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from ..api import CabinetApi, CabinetApiError
from ..deps import get_api, get_session
from ..sessions import Session
from ..templating import render


logger = structlog.get_logger(__name__)

router = APIRouter()

COUNTRIES_PATH = Path(__file__).resolve().parents[1] / 'static/img/status-map/countries.json'


def _country_key(name: str) -> str:
    name = unicodedata.normalize('NFKC', name).casefold().replace('ё', 'е')
    return ' '.join(re.findall(r'[^\W_]+', name))


@cache
def _map_index() -> tuple[dict[str, Any], dict[str, str]]:
    countries = json.loads(COUNTRIES_PATH.read_text(encoding='utf-8'))
    aliases = {_country_key(alias): code for code, (_, names, _) in countries.items() for alias in names}
    return countries, aliases


def _map_labels(hosts_by_code: dict[str, list], geography: dict) -> list[dict]:
    """Разнести подписи по высоте на каждом краю карты, сохраняя порядок выносок."""
    labels = []
    for code, hosts in hosts_by_code.items():
        name, _, (x, y) = geography[code]
        labels.append({'code': code, 'name': name, 'x': x, 'y': y, 'hosts': hosts})

    for left in (True, False):
        column = sorted((item for item in labels if (item['x'] < 900) == left), key=lambda item: item['y'])
        spacing = min(66, 1160 // max(1, len(column) - 1))
        previous = 0
        for index, item in enumerate(column):
            bottom = 1220 - (len(column) - index - 1) * spacing
            item['label_y'] = min(bottom, max(60, item['y'], previous + spacing))
            previous = item['label_y']
    return sorted(labels, key=lambda item: item['name'])


@router.get('/status', response_class=HTMLResponse)
async def server_status(
    request: Request,
    session: Session | None = Depends(get_session),
    api: CabinetApi = Depends(get_api),
) -> HTMLResponse:
    try:
        payload = await api.server_status()
    except CabinetApiError as error:
        logger.info('Статус серверов недоступен', status_code=error.status_code)
        return render(request, 'status.html', {'unknown': True}, session=session)

    data = payload if isinstance(payload, dict) else {}
    if not data.get('enabled'):
        return render(request, 'status.html', {'disabled': True}, session=session)

    raw = data.get('servers')
    servers = [item for item in (raw if isinstance(raw, list) else []) if isinstance(item, dict)]
    geography, aliases = _map_index()
    by_country: dict[str, list[dict[str, Any]]] = {}
    other_servers = []
    for server in sorted(servers, key=_order):
        name = str(server.get('display_name') or server.get('name') or '')
        location = re.split(r'\s+[—–-]\s+|[|•(\[]', name, maxsplit=1)[0]
        named_country = aliases.get(re.sub(r' \d+$', '', _country_key(location)))
        # Название определяет тип хоста, географию дают связанные ноды панели.
        node_codes = {str(code).lower() for code in server.get('country_codes') or []}
        location_codes = node_codes or {named_country}
        visible = location_codes.intersection(geography)
        for code in visible:
            by_country.setdefault(code, []).append(server)
        if not named_country or not visible:
            other_servers.append(server)

    return render(
        request,
        'status.html',
        {
            'total': int(data.get('total') or len(servers)),
            'online_count': int(data.get('online') or 0),
            'offline_count': int(data.get('offline') or 0),
            'unknown_count': int(data.get('unknown') or 0),
            'countries': _map_labels(by_country, geography),
            'other_servers': other_servers,
        },
        session=session,
    )


def _order(server: dict[str, Any]) -> tuple[int, str]:
    """Сначала хосты вне сети, затем хосты с неизвестным статусом."""
    state_order = {False: 0, None: 1, True: 2}
    return (
        state_order.get(server.get('is_online'), 1),
        str(server.get('display_name') or server.get('name') or ''),
    )
