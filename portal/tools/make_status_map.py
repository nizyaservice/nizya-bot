"""Собирает локальную SVG-карту и справочник географии из Natural Earth 1:50m.

Источник: https://raw.githubusercontent.com/nvkelso/natural-earth-vector/v5.1.2/geojson/ne_50m_admin_0_countries.geojson
Условия: https://www.naturalearthdata.com/about/terms-of-use/ (public domain).
Запуск: python portal/tools/make_status_map.py ne_50m_admin_0_countries.geojson
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


OUTPUT = Path(__file__).resolve().parents[1] / 'static/img/status-map'


def project(lon: float, lat: float) -> tuple[int, int]:
    return round((lon + 180) * 20), round((90 - lat) * 20)


def ring_path(points: list) -> str:
    """Общая сетка 0,05° сохраняет стыки соседних границ при округлении."""
    vertices: list[tuple[int, int]] = []
    for lon, lat in points:
        p = project(lon, lat)
        if vertices and p == vertices[-1]:
            continue
        while len(vertices) >= 2:
            a, b = vertices[-2:]
            if (b[0] - a[0]) * (p[1] - b[1]) != (b[1] - a[1]) * (p[0] - b[0]):
                break
            vertices.pop()
        vertices.append(p)
    if vertices and vertices[0] == vertices[-1]:
        vertices.pop()
    if len(vertices) < 3:
        return ''
    x, y = vertices[0]
    parts = [f'M{x} {y}l']
    for px, py in vertices[1:]:
        parts.append(f'{px - x} {py - y}')
        x, y = px, py
    return ' '.join(parts) + 'z'


def build(source: Path) -> None:
    paths: dict[str, list[str]] = {}
    countries = {}
    for feature in json.loads(source.read_text(encoding='utf-8'))['features']:
        props = feature['properties']
        geometry = feature['geometry']
        polygons = geometry['coordinates'] if geometry['type'] == 'MultiPolygon' else [geometry['coordinates']]
        code = props['ISO_A2_EH']
        # У частей света без ISO-кода остаётся только нейтральный контур.
        key = code if code not in {'-99', 'XK'} else 'unassigned'
        paths.setdefault(key, []).extend(ring_path(ring) for polygon in polygons for ring in polygon)
        if key == 'unassigned' or code in countries:
            continue
        countries[code] = {
            'name': props['NAME_RU'],
            'aliases': sorted({props[k] for k in ('NAME_RU', 'NAME_EN', 'NAME_LONG', 'FORMAL_EN') if props[k]}),
            'point': project(props['LABEL_X'], props['LABEL_Y']),
        }
    world = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 7200 3600"><g id="world" fill-rule="evenodd">']
    for key, rings in sorted(paths.items()):
        world.append(f'<path id="{key}" vector-effect="non-scaling-stroke" d="{"".join(rings)}"/>')
    world.append('</g></svg>')
    (OUTPUT / 'world.svg').write_text('\n'.join(world) + '\n', encoding='utf-8')
    (OUTPUT / 'countries.json').write_text(
        json.dumps(countries, ensure_ascii=False, sort_keys=True, indent=2) + '\n', encoding='utf-8'
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    build(parser.parse_args().source)
