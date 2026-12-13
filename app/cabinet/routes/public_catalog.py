"""Публичные ручки витрины: каталог тарифов и статус серверов.

Нарочно без авторизации. Портал (``portal/``) показывает тарифы и статус
серверов тому, кто ещё не вошёл: решение «брать или нет» человек принимает до
регистрации, и требовать почту ради прайс-листа — лишний рубеж на входе.

Ответ общий для всех. Для портала витрина показывает предложение на первую
покупку. После входа ``/subscription/purchase-options`` проверяет право
аккаунта на него и рассчитывает персональные скидки.

Статус серверов берётся из общего кэша ответов панели Remnawave.
"""

from __future__ import annotations

from typing import Any

import structlog
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.cabinet.dependencies import get_cabinet_db
from app.config import settings
from app.database.crud.tariff import get_tariffs_for_user
from app.services.server_status_service import ServerStatusError, server_status_service


logger = structlog.get_logger(__name__)

router = APIRouter(prefix='/public', tags=['Cabinet:Public'])


@router.get('/tariffs', summary='Каталог тарифов без авторизации')
async def public_tariffs(
    db: AsyncSession = Depends(get_cabinet_db),
    language: str = 'ru',
    portal: bool = False,
) -> dict[str, Any]:
    """Базовый прайс-лист: тарифы без ограничений по промогруппам.

    Тарифы, доступные только отдельным промогруппам, сюда не попадают —
    ``get_tariffs_for_user(db, None)`` их отсеивает. Показать их анониму
    значило бы пообещать цену, которую он не сможет оформить.
    """
    if not settings.is_tariffs_mode():
        # Классический режим продаж (сроки и опции по отдельности) витриной не
        # оформляется: пустой список честнее половины воронки.
        return {'sales_mode': settings.get_sales_mode(), 'tariffs': []}

    # Импорт внутри функции: модуль покупки тянет пол-бота, а эта ручка
    # вызывается редко — на старте приложения платить за это незачем.
    from app.cabinet.routes.subscription_modules.purchase import (
        _build_tariff_response,
        _portal_first_purchase_discounts,
    )

    tariffs = await get_tariffs_for_user(db, None)

    portal_discounts = await _portal_first_purchase_discounts(db, None) if portal else None
    items: list[dict[str, Any]] = []
    for tariff in tariffs:
        if getattr(tariff, 'is_daily', False):
            # Суточные тарифы оформляются своей воронкой, на витрине их нет.
            continue
        built = await _build_tariff_response(db, tariff, language=language, portal_discounts=portal_discounts)
        items.append(built)

    return {'sales_mode': 'tariffs', 'tariffs': items}


@router.get('/server-status', summary='Статус серверов без авторизации')
async def public_server_status() -> dict[str, Any]:
    """Хосты подписки и состояние их узлов по данным Remnawave.

    ``enabled=false`` означает выключенную интеграцию. Код 503 означает, что
    панель временно не отдала данные.
    """
    if settings.get_server_status_mode() != 'remnawave':
        return {'enabled': False, 'servers': [], 'total': 0, 'online': 0, 'offline': 0, 'unknown': 0}

    try:
        servers = await server_status_service.get_servers()
    except ServerStatusError as error:
        logger.info('Публичный статус серверов недоступен', error=str(error))
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail='Server status is temporarily unavailable',
        ) from error

    return {
        'enabled': True,
        'total': len(servers),
        'online': sum(server.is_online is True for server in servers),
        'offline': sum(server.is_online is False for server in servers),
        'unknown': sum(server.is_online is None for server in servers),
        'servers': [
            {
                'name': server.name,
                'display_name': server.display_name,
                'flag': server.flag,
                'country_codes': list(server.country_codes),
                'latency_ms': None,  # Поле для клиентов старой версии API.
                'is_online': server.is_online,
                'is_disabled': server.is_disabled,
            }
            for server in servers
        ],
    }
