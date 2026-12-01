"""География публичных названий из подписки и группы для вкладки «Серверы»."""

from __future__ import annotations

import json
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any


_COUNTRIES = Path(__file__).parent / 'static/img/status-map/countries.json'
_ALIASES = {
    'AE': ['ОАЭ'],
    'BY': ['Беларусь'],
    'CD': ['ДР Конго', 'ДРК'],
    'CN': ['Китай', 'КНР'],
    'DE': ['ФРГ'],
    'GB': ['Соединённое Королевство', 'UK'],
    'HT': ['Гаити'],
    'KG': ['Кыргызстан'],
    'KP': ['Северная Корея'],
    'KR': ['Южная Корея'],
    'MD': ['Молдова'],
    'NL': ['Голландия'],
    'RU': ['РФ', 'Российская Федерация'],
    'US': ['Соединённые Штаты Америки', 'Соединённые Штаты', 'USA'],
    'ZA': ['Южно-Африканская Республика'],
}


def _key(text: str) -> str:
    text = unicodedata.normalize('NFKC', text).casefold().replace('ё', 'е')
    return ' '.join(re.findall(r'[^\W_]+', text))


@cache
def _index() -> tuple[dict, dict[str, set[str]], re.Pattern[str]]:
    countries = json.loads(_COUNTRIES.read_text(encoding='utf-8'))
    aliases: dict[str, set[str]] = defaultdict(set)
    for code, country in countries.items():
        for alias in [*country['aliases'], *_ALIASES.get(code, [])]:
            aliases[_key(alias)].add(code)
    # Обе страны встречаются под коротким названием «Конго».
    for alias in ('конго', 'congo'):
        aliases[alias].update(('CG', 'CD'))
    pattern = '|'.join(re.escape(key) for key in sorted(aliases, key=len, reverse=True))
    return countries, aliases, re.compile(rf'\b(?:{pattern})\b')


def resolve_country(name: str) -> str | None:
    words = _key(name)
    if {'нейросети', 'автовыбор'}.intersection(words.split()):
        return None
    _, aliases, pattern = _index()
    codes = {code for match in pattern.finditer(words) for code in aliases[match[0]]}
    if len(codes) != 1:
        return None
    code = codes.pop()
    flags = re.findall(r'[🇦-🇿]{2}', name)
    if any(flag != _flag(code) for flag in flags):
        return None
    return code


def _flag(code: str) -> str:
    return ''.join(chr(ord('🇦') + ord(letter) - ord('A')) for letter in code)


@dataclass
class PublicServer:
    name: str
    online: bool | None
    disabled: bool


@dataclass
class CountryGroup:
    code: str
    name: str
    flag: str = ''
    point: tuple[int, int] | None = None
    servers: list[PublicServer] = field(default_factory=list)


def group_servers(servers: list[dict[str, Any]]) -> list[CountryGroup]:
    countries, _, _ = _index()
    groups: dict[str, CountryGroup] = {}
    for server in servers:
        original = str(server.get('name') or '').strip()
        display = str(server.get('display_name') or '').strip()
        # Публичное имя может отличаться от исходного. Сохраняем флаг из имени подписки,
        # но не подмешиваем отдельно вычисленный API флаг связанных узлов.
        match = re.fullmatch(r'([🇦-🇿]{2})\s*(.*)', original)
        name = original if match and match[2] == display else display or original
        code = resolve_country(name) or ''
        if code not in groups:
            if code:
                country = countries[code]
                groups[code] = CountryGroup(code, country['name'], _flag(code), tuple(country['point']))
            else:
                groups[code] = CountryGroup('', 'Без геопривязки')
        online = server.get('is_online')
        groups[code].servers.append(
            PublicServer(
                name or 'Без названия', online if isinstance(online, bool) else None, server.get('is_disabled') is True
            )
        )
    for group in groups.values():
        group.servers.sort(key=lambda server: ({False: 0, None: 1, True: 2}[server.online], _key(server.name)))
    return sorted(groups.values(), key=lambda group: (not group.code, group.name))
