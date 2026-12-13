from aiogram import types

from app.config import settings
from app.keyboards.admin import BROADCAST_BUTTON_ROWS, get_broadcast_button_config
from app.utils.miniapp_buttons import BUTTON_KEY_TO_CABINET_PATH, build_miniapp_or_callback_button
from app.utils.screen_delivery import wrap_broadcast_callback


CABINET_MINIAPP_BUTTON_KEYS = {
    'balance',
    'referrals',
    'promocode',
    'connect',
    'subscription',
    'support',
}


def create_broadcast_keyboard(
    selected_buttons: list,
    language: str = 'ru',
    custom_buttons: list[dict] | None = None,
) -> types.InlineKeyboardMarkup | None:
    selected_buttons = selected_buttons or []
    keyboard: list[list[types.InlineKeyboardButton]] = []
    button_config_map = get_broadcast_button_config(language)

    for row in BROADCAST_BUTTON_ROWS:
        row_buttons: list[types.InlineKeyboardButton] = []
        for button_key in row:
            if button_key not in selected_buttons:
                continue
            button_config = button_config_map[button_key]
            # Метка `bc:` — чтобы экран назначения уехал новым сообщением, а
            # сама рассылка осталась в чате (app/utils/screen_delivery.py).
            callback_data = wrap_broadcast_callback(button_config['callback'])
            if settings.is_cabinet_mode() and button_key in CABINET_MINIAPP_BUTTON_KEYS:
                row_buttons.append(
                    build_miniapp_or_callback_button(
                        text=button_config['text'],
                        callback_data=callback_data,
                        cabinet_path=BUTTON_KEY_TO_CABINET_PATH.get(button_key, ''),
                    )
                )
            else:
                row_buttons.append(types.InlineKeyboardButton(text=button_config['text'], callback_data=callback_data))
        if row_buttons:
            keyboard.append(row_buttons)

    # Append custom buttons (each on its own row)
    if custom_buttons:
        for btn in custom_buttons:
            label = btn.get('label', '')
            action_type = btn.get('action_type', 'callback')
            action_value = btn.get('action_value', '')
            if not label or not action_value:
                continue
            # Необязательный custom emoji перед текстом кнопки (#3025)
            icon_emoji = btn.get('icon_custom_emoji_id') or None
            if action_type == 'url':
                keyboard.append(
                    [types.InlineKeyboardButton(text=label, url=action_value, icon_custom_emoji_id=icon_emoji)]
                )
            else:
                # callback type
                keyboard.append(
                    [
                        types.InlineKeyboardButton(
                            text=label,
                            callback_data=wrap_broadcast_callback(action_value),
                            icon_custom_emoji_id=icon_emoji,
                        )
                    ]
                )

    if not keyboard:
        return None

    return types.InlineKeyboardMarkup(inline_keyboard=keyboard)
