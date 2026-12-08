from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING, Any

import structlog

from app.config import settings
from app.external.remnawave_errors import RemnaWaveAPIError


if TYPE_CHECKING:
    from app.external.remnawave_api import RemnaWaveAPI, RemnaWaveHost, RemnaWaveNode


STATUS_CACHE_SECONDS = 20.0
TEMPLATE_CACHE_SECONDS = 300.0
logger = structlog.get_logger(__name__)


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
        self._templates: dict[str, tuple[float, dict[str, Any] | None]] = {}

    async def get_servers(self) -> tuple[ServerStatusEntry, ...]:
        from app.services.remnawave_service import RemnaWaveConfigurationError, RemnaWaveService

        try:
            async with asyncio.timeout(settings.get_server_status_request_timeout()) as budget, self._lock:
                if self._cache is not None and monotonic() - self._cache[0] < STATUS_CACHE_SECONDS:
                    return self._cache[1]

                async with RemnaWaveService().get_api_client() as api:
                    nodes = await api.get_all_nodes()
                    hosts = await api.get_all_hosts()
                    visible = sorted(
                        (host for host in hosts if not host.is_hidden and not host.is_disabled and host.remark.strip()),
                        key=lambda host: host.view_position,
                    )
                    # Отдаём уже известные статусы, даже если на чтение шаблонов не хватило времени.
                    deadline = budget.when()
                    budget.reschedule(None)
                    await self._refresh_templates(api, visible, deadline)

                servers = tuple(
                    self._from_host(
                        host, [self._nodes_for_host(member, nodes) for member in self._outbounds(host, hosts)]
                    )
                    for host in visible
                )
                self._cache = (monotonic(), servers)
                return servers
        except (RemnaWaveConfigurationError, RemnaWaveAPIError, TimeoutError, KeyError, TypeError, ValueError) as error:
            raise ServerStatusError('Не удалось получить статус узлов Remnawave') from error

    async def _refresh_templates(self, api: RemnaWaveAPI, visible: list[RemnaWaveHost], deadline: float | None) -> None:
        template_ids = {host.xray_json_template_uuid for host in visible if host.xray_json_template_uuid}
        self._templates = {
            uuid: cached
            for uuid, cached in self._templates.items()
            if uuid in template_ids and monotonic() - cached[0] < TEMPLATE_CACHE_SECONDS
        }
        try:
            async with asyncio.timeout_at(deadline):
                await asyncio.gather(
                    *(self._load_template(api, uuid) for uuid in template_ids - self._templates.keys())
                )
        except TimeoutError:
            logger.warning('Истекло время чтения шаблонов статуса Remnawave')

    async def _load_template(self, api: RemnaWaveAPI, uuid: str) -> None:
        try:
            directives = await api.get_xray_host_directives(uuid)
        except (RemnaWaveAPIError, TimeoutError, KeyError, TypeError, ValueError) as error:
            logger.warning('Шаблон статуса хостов Remnawave недоступен', template_uuid=uuid, error=str(error))
            return
        self._templates[uuid] = (monotonic(), directives)

    def _outbounds(self, host: RemnaWaveHost, hosts: list[RemnaWaveHost]) -> list[RemnaWaveHost]:
        if not host.xray_json_template_uuid:
            return [host]
        cached = self._templates.get(host.xray_json_template_uuid)
        if cached is None:
            return []
        directives = cached[1]
        if directives is None:
            return [host]

        try:
            return self._injected_members(host, hosts, directives)
        except (AttributeError, KeyError, TypeError, re.PatternError) as error:
            logger.warning(
                'Некорректная директива хостов Xray', template_uuid=host.xray_json_template_uuid, error=str(error)
            )
            return []

    def _injected_members(
        self, host: RemnaWaveHost, hosts: list[RemnaWaveHost], directives: dict[str, Any]
    ) -> list[RemnaWaveHost]:
        members = {host.uuid: host} if directives.get('addVirtualHostAsOutbound') else {}
        for group in directives.get('injectHosts') or []:
            source = group.get('selectFrom', 'HIDDEN')
            candidates = [
                member
                for member in hosts
                if member.uuid != host.uuid
                and not member.is_disabled
                and (source == 'ALL' or source == ('HIDDEN' if member.is_hidden else 'NOT_HIDDEN'))
            ]
            for member in self._select_members(host, candidates, group['selector']):
                members[member.uuid] = member
        return list(members.values())

    @staticmethod
    def _select_members(
        host: RemnaWaveHost, candidates: list[RemnaWaveHost], selector: dict[str, Any]
    ) -> list[RemnaWaveHost]:
        kind = selector.get('type')
        if kind == 'uuids':
            return [member for member in candidates if member.uuid in selector['values']]
        if kind == 'sameTagAsRecipient':
            return [member for member in candidates if set(host.tags).intersection(member.tags)]
        if kind in {'tagRegex', 'remarkRegex'}:
            pattern = re.compile(selector['pattern'])
            if kind == 'remarkRegex':
                return [member for member in candidates if pattern.search(member.remark)]
            return [member for member in candidates if any(pattern.search(tag) for tag in member.tags)]
        return []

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

    def _from_host(self, host: RemnaWaveHost, outbounds: list[list[RemnaWaveNode]]) -> ServerStatusEntry:
        name = host.remark.strip()
        match = self._FLAG_PATTERN.match(name)
        display_name = match[2].strip() if match else name
        flag = match[1] if match else None

        countries = {(node.country_code or '').strip().upper() for nodes in outbounds for node in nodes}
        country = next(iter(countries)) if len(countries) == 1 else ''
        if not flag and re.fullmatch('[A-Z]{2}', country) and country not in {'XX', 'ZZ'}:
            flag = ''.join(chr(0x1F1E6 + ord(letter) - ord('A')) for letter in country)

        # Один outbound с неоднозначной привязкой сохраняет статус «нет данных».
        # Для пула достаточно одного заведомо доступного участника.
        states = []
        for nodes in outbounds:
            candidates = {bool(node.is_connected and not node.is_disabled) for node in nodes}
            states.append(candidates.pop() if len(candidates) == 1 else None)
        online = None
        if True in states:
            online = True
        elif states and None not in states:
            online = False
        return ServerStatusEntry(
            name=name,
            country_codes=tuple(
                sorted(code for code in countries if re.fullmatch('[A-Z]{2}', code) and code not in {'XX', 'ZZ'})
            ),
            flag=flag,
            display_name=display_name or name,
            is_online=online,
            is_disabled=bool(outbounds)
            and all(nodes and all(node.is_disabled for node in nodes) for nodes in outbounds),
        )


server_status_service = ServerStatusService()
