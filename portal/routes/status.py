"""Статус серверов — публичная страница.

Открыта без входа нарочно: «работает ли сервис прямо сейчас» — первый вопрос
и у того, кто выбирает VPN, и у того, у кого он перестал подключаться. Просить
ради ответа почту незачем.

Бот отдаёт кэшированный список хостов подписки через ``/public/server-status``.
"""

from __future__ import annotations

import structlog
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from ..api import CabinetApi, CabinetApiError
from ..deps import get_api, get_session
from ..server_geography import group_servers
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
    template = '_server_status.html' if request.query_params.get('fragment') == '1' else 'status.html'
    try:
        payload = await api.server_status()
    except CabinetApiError as error:
        logger.info('Статус серверов недоступен', status_code=error.status_code)
        return render(request, template, {'unknown': True}, session=session)

    data = payload if isinstance(payload, dict) else {}
    if not data.get('enabled'):
        return render(request, template, {'disabled': True}, session=session)

    raw = data.get('servers')
    servers = [item for item in (raw if isinstance(raw, list) else []) if isinstance(item, dict)]
    groups = group_servers(servers)

    return render(
        request,
        template,
        {
            'total': int(data.get('total') or len(servers)),
            'online_count': int(data.get('online') or 0),
            'offline_count': int(data.get('offline') or 0),
            'unknown_count': int(data.get('unknown') or 0),
            'groups': groups,
            'countries': [group for group in groups if group.code],
        },
        session=session,
    )
