"""Статус серверов — публичная страница.

Открыта без входа нарочно: «работает ли сервис прямо сейчас» — первый вопрос
и у того, кто выбирает VPN, и у того, у кого он перестал подключаться. Просить
ради ответа почту незачем.

Бот отдаёт кэшированный список хостов подписки через ``/public/server-status``.
"""

from __future__ import annotations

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

    return render(
        request,
        'status.html',
        {
            'total': int(data.get('total') or len(servers)),
            'online_count': int(data.get('online') or 0),
            'offline_count': int(data.get('offline') or 0),
            'unknown_count': int(data.get('unknown') or 0),
            # Недоступные — наверх: именно они и есть новость на этой странице.
            'servers': sorted(servers, key=_order),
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
