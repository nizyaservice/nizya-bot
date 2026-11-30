from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING

from app.config import settings
from app.external.remnawave_errors import RemnaWaveAPIError


if TYPE_CHECKING:
    from app.external.remnawave_api import RemnaWaveHost, RemnaWaveNode


STATUS_CACHE_SECONDS = 20.0


@dataclass(frozen=True)
class ServerStatusEntry:
    name: str
    flag: str | None
    country_codes: tuple[str, ...]
    display_name: str
    is_online: bool | None
    is_disabled: bool


class ServerStatusError(Exception):
    """Не удалось загрузить хосты или узлы Remnawave."""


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
                    hosts = await api.get_all_hosts()

                servers = tuple(
                    self._from_host(host, self._nodes_for_host(host, nodes))
                    for host in sorted(hosts, key=lambda host: host.view_position)
                    if not host.is_hidden and not host.is_disabled and host.remark.strip()
                )
                self._cache = (monotonic(), servers)
                return servers
        except (RemnaWaveConfigurationError, RemnaWaveAPIError, TimeoutError, KeyError, TypeError, ValueError) as error:
            raise ServerStatusError('Не удалось получить статус узлов Remnawave') from error

    @staticmethod
    def _nodes_for_host(host: RemnaWaveHost, nodes: list[RemnaWaveNode]) -> list[RemnaWaveNode]:
        if host.node_uuids:
            assigned = set(host.node_uuids)
            return [node for node in nodes if node.uuid in assigned]

        inbound_matches = [node for node in nodes if host.config_profile_inbound_uuid in node.active_inbound_uuids]
        address = host.address.casefold().rstrip('.')
        if not address:
            return inbound_matches

        address_matches = [
            node
            for node in inbound_matches or nodes
            if node.address.casefold().rstrip('.') == address
            or any(isinstance(ip, dict) and str(ip.get('ip') or '').casefold() == address for ip in node.ips)
        ]
        return address_matches or inbound_matches

    def _from_host(self, host: RemnaWaveHost, nodes: list[RemnaWaveNode]) -> ServerStatusEntry:
        name = host.remark.strip()
        match = self._FLAG_PATTERN.match(name)
        display_name = match[2].strip() if match else name
        flag = match[1] if match else None

        countries = {(node.country_code or '').strip().upper() for node in nodes}
        country = next(iter(countries)) if len(countries) == 1 else ''
        if not flag and re.fullmatch('[A-Z]{2}', country) and country not in {'XX', 'ZZ'}:
            flag = ''.join(chr(0x1F1E6 + ord(letter) - ord('A')) for letter in country)

        states = {bool(node.is_connected and not node.is_disabled) for node in nodes}
        return ServerStatusEntry(
            name=name,
            country_codes=tuple(
                sorted(code for code in countries if re.fullmatch('[A-Z]{2}', code) and code not in {'XX', 'ZZ'})
            ),
            flag=flag,
            display_name=display_name or name,
            is_online=next(iter(states)) if len(states) == 1 else None,
            is_disabled=bool(nodes) and all(node.is_disabled for node in nodes),
        )


server_status_service = ServerStatusService()
