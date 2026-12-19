from collections.abc import Awaitable, Callable
from time import monotonic
from typing import Any

import structlog
from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from app.states import EmailLinkStates


logger = structlog.get_logger(__name__)


class LoggingMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        start_time = monotonic()

        try:
            if isinstance(event, Message) and event.from_user:
                user_info = f'@{event.from_user.username}' if event.from_user.username else f'ID:{event.from_user.id}'
                text = event.text or event.caption or '[медиа]'
                if data.get('raw_state') in (
                    EmailLinkStates.waiting_for_email.state,
                    EmailLinkStates.waiting_for_code.state,
                ):
                    text = '[данные привязки почты скрыты]'
                logger.info('📩 Входящее сообщение', user_info=user_info, text=text)

            elif isinstance(event, CallbackQuery) and event.from_user:
                user_info = f'@{event.from_user.username}' if event.from_user.username else f'ID:{event.from_user.id}'
                callback_data = (
                    'email_link_keep:[скрыто]' if (event.data or '').startswith('email_link_keep:') else event.data
                )
                logger.info('🔘 Входящий callback', user_info=user_info, event_data=callback_data)

            result = await handler(event, data)

            execution_time = monotonic() - start_time
            if execution_time > 1.0:
                logger.warning('⏱️ Медленная операция', execution_time=round(execution_time, 2))

            return result

        except Exception as e:
            execution_time = monotonic() - start_time
            logger.exception('❌ Ошибка при обработке события', execution_time=round(execution_time, 2), error=e)
            raise
