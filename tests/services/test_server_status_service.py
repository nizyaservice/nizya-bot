"""Разбор метрик xray-checker для страницы статуса серверов."""

from app.services.server_status_service import ServerStatusService


METRICS = '\n'.join(
    [
        '# HELP xray_proxy_status Proxy status',
        'xray_proxy_status{protocol="vless",address="de.example.com:443",name="🇩🇪 Германия",'
        'stable_id="a1",sub_name="Nizya",group_name=""} 1',
        'xray_proxy_latency_ms{protocol="vless",address="de.example.com:443",name="🇩🇪 Германия",'
        'stable_id="a1",sub_name="Nizya",group_name=""} 42',
        'xray_proxy_status{protocol="vless",address="nl.example.com:443",name="🇳🇱 Нидерланды",'
        'stable_id="b2",sub_name="Nizya",group_name=""} 0',
        'xray_proxy_latency_ms{protocol="vless",address="nl.example.com:443",name="🇳🇱 Нидерланды",'
        'stable_id="b2",sub_name="Nizya",group_name=""} 0',
        # Те же узлы внутри балансировщика из JSON-подписки Remnawave.
        'xray_proxy_status{protocol="vless",address="de.example.com:443",name="⚡️ АВТО | 🇩🇪 Германия",'
        'stable_id="c3",sub_name="Nizya",group_name="⚡️ АВТО"} 1',
        'xray_proxy_latency_ms{protocol="vless",address="de.example.com:443",name="⚡️ АВТО | 🇩🇪 Германия",'
        'stable_id="c3",sub_name="Nizya",group_name="⚡️ АВТО"} 40',
    ]
)


def test_balancer_members_are_not_listed_twice():
    servers = ServerStatusService()._parse_metrics(METRICS)

    assert [server.display_name for server in servers] == ['Германия', 'Нидерланды']


def test_status_latency_and_flag_are_parsed():
    servers = {server.display_name: server for server in ServerStatusService()._parse_metrics(METRICS)}

    germany = servers['Германия']
    assert germany.flag == '🇩🇪'
    assert germany.is_online is True
    assert germany.latency_ms == 42

    assert servers['Нидерланды'].is_online is False
