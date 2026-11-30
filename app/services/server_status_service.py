from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING

from app.config import settings
from app.external.remnawave_errors import RemnaWaveAPIError


if TYPE_CHECKING:
    from app.external.remnawave_api import RemnaWaveNode


STATUS_CACHE_SECONDS = 20.0


@dataclass(frozen=True)
class ServerStatusEntry:
    name: str
    flag: str | None
    display_name: str
    is_online: bool
    is_disabled: bool


class ServerStatusError(Exception):
    """Панель Remnawave не вернула список узлов."""


class ServerStatusService:
    _FLAG_PATTERN = re.compile(r'^([\U0001F1E6-\U0001F1FF]{2})\s*(.*)$')

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._cache: tuple[float, tuple[ServerStatusEntry, ...]] | None = None

    async def get_servers(self) -> tuple[ServerStatusEntry, ...]:
        from app.services.remnawave_service import RemnaWaveConfigurationError, RemnaWaveService

        try:
            async with asyncio.timeout(settings.get_server_status_request_timeout()), self._lock:
                if self._cache is not None and monotonic() - self._cache[0] < STATUS_CACHE_SECONDS:
                    return self._cache[1]

                async with RemnaWaveService().get_api_client() as api:
                    nodes = await api.get_all_nodes()

                servers = tuple(self._from_node(node) for node in nodes)
                self._cache = (monotonic(), servers)
                return servers
        except (RemnaWaveConfigurationError, RemnaWaveAPIError, TimeoutError, KeyError, TypeError, ValueError) as error:
            raise ServerStatusError('Не удалось получить статус узлов Remnawave') from error

    def _from_node(self, node: RemnaWaveNode) -> ServerStatusEntry:
        name = node.name.strip()
        match = self._FLAG_PATTERN.match(name)
        display_name = match[2].strip() if match else name
        flag = match[1] if match else None

        country = (node.country_code or '').strip().upper()
        if re.fullmatch('[A-Z]{2}', country) and country not in {'XX', 'ZZ'}:
            flag = ''.join(chr(0x1F1E6 + ord(letter) - ord('A')) for letter in country)

        return ServerStatusEntry(
            name=name,
            flag=flag,
            display_name=display_name or name,
            is_online=bool(node.is_connected and not node.is_disabled),
            is_disabled=bool(node.is_disabled),
        )


server_status_service = ServerStatusService()
