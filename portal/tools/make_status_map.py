"""Собрать карту портала из Natural Earth 1:50m (Admin 0 Countries) и flag-icons.

Исходники: Natural Earth v5.1.2 (public domain), flag-icons v7.3.2 (MIT).
https://github.com/nvkelso/natural-earth-vector/tree/v5.1.2/geojson
https://github.com/lipis/flag-icons/tree/v7.3.2/flags/4x3
Запуск: python portal/tools/make_status_map.py COUNTRIES.geojson FLAGS/4x3
Для сборки нужны Pillow и rsvg-convert. На сервере используются готовые файлы.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import subprocess
from collections import defaultdict
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageOps


PORTAL = Path(__file__).resolve().parents[1]
SIZE = (1800, 1280)
CENTER_LAT = math.radians(54)
CENTER_LON = 16
SCALE = 1980
ATLAS_WIDTH = 2304
GUTTER = 2

type Point = tuple[int, int]
type Ring = list[Point]
type Polygon = list[Ring]
type Box = tuple[int, int, int, int]


def project(longitude: float, latitude: float) -> Point:
    """Ортографическая проекция с центром в Европе."""
    lat = math.radians(latitude)
    lon = math.radians(longitude - CENTER_LON)
    x = math.cos(lat) * math.sin(lon)
    y = math.cos(CENTER_LAT) * math.sin(lat) - math.sin(CENTER_LAT) * math.cos(lat) * math.cos(lon)
    return round(SIZE[0] / 2 + x * SCALE), round(SIZE[1] / 2 - y * SCALE)


def bounds(rings: list[Ring]) -> Box:
    xs, ys = zip(*(point for ring in rings for point in ring), strict=True)
    return min(xs), min(ys), max(xs) + 1, max(ys) + 1


def fit_flag(flag: Image.Image, mask: Image.Image) -> Image.Image:
    """Поместить рисунок флага в широкую часть узкой изогнутой страны."""
    width, height = mask.size
    if min(mask.size) < 20 or mask.histogram()[255] >= width * height * 0.3:
        return flag.resize(mask.size, Image.Resampling.LANCZOS)

    core = mask.copy()
    core.thumbnail((96, 96))
    scale = width / core.width
    scale_y = height / core.height
    core = ImageOps.expand(core, border=1)
    radius = 1
    while (smaller := core.filter(ImageFilter.MinFilter(3))).getbbox():
        core = smaller
        radius += 1
    box = core.getbbox()
    if box is None:
        return flag.resize(mask.size, Image.Resampling.LANCZOS)
    cx, cy = next((x, y) for y in range(box[1], box[3]) for x in range(box[0], box[2]) if core.getpixel((x, y)))
    cx = (cx - 0.5) * scale
    cy = (cy - 0.5) * scale_y
    half = radius * scale * 2
    # Растягиваем крайние пиксели флага до границ остальных частей полигона.
    xs = (0, max(0, round(cx - half)), min(width, round(cx + half)), width)
    ys = (0, max(0, round(cy - half * 0.75)), min(height, round(cy + half * 0.75)), height)
    src_x = (0, 1, flag.width - 1, flag.width)
    src_y = (0, 1, flag.height - 1, flag.height)
    result = Image.new('RGBA', mask.size)
    for i in range(3):
        for j in range(3):
            size = xs[i + 1] - xs[i], ys[j + 1] - ys[j]
            if min(size) > 0:
                tile = flag.resize(size, Image.Resampling.LANCZOS, (src_x[i], src_y[j], src_x[i + 1], src_y[j + 1]))
                result.paste(tile, (xs[i], ys[j]))
    return result


def flag_patch(polygons: list[Polygon], flag_path: Path, converter: str) -> tuple[Box, Image.Image] | None:
    png = subprocess.check_output(  # noqa: S603 — локальный конвертер, без shell
        [converter, '-w', '320', '-h', '240', str(flag_path)],
    )
    with Image.open(BytesIO(png)) as source:
        flag = source.convert('RGBA')

    patch = Image.new('RGBA', SIZE)
    for polygon in polygons:
        x0, y0, x1, y1 = bounds([polygon[0]])
        left, top = max(x0, 0), max(y0, 0)
        right, bottom = min(x1, SIZE[0]), min(y1, SIZE[1])
        if left >= right or top >= bottom:
            continue
        size = right - left, bottom - top
        mask = Image.new('L', size)
        draw = ImageDraw.Draw(mask)
        for index, ring in enumerate(polygon):
            points = [(x - left, y - top) for x, y in ring]
            draw.polygon(points, fill=0 if index else 255)
        clipped = fit_flag(flag, mask)
        clipped.putalpha(mask)
        patch.alpha_composite(clipped, (left, top))
    box = patch.getbbox()
    return (box, patch.crop(box)) if box else None


def write_atlas(out: Path, patches: dict[str, tuple[Box, Image.Image]]) -> None:
    """Уложить фрагменты рядами и связать координаты карты и атласа через CSS."""
    positions = {}
    x = y = GUTTER
    row_height = 0
    for code, (_, patch) in sorted(patches.items(), key=lambda item: (-item[1][1].height, item[0])):
        if x + patch.width + GUTTER > ATLAS_WIDTH:
            x = GUTTER
            y += row_height + GUTTER
            row_height = 0
        positions[code] = x, y
        row_height = max(row_height, patch.height)
        x += patch.width + GUTTER

    atlas = Image.new('RGBA', (ATLAS_WIDTH, y + row_height + GUTTER))
    for code, (_, patch) in patches.items():
        atlas.paste(patch, positions[code])
    atlas.save(out / 'flags.webp', lossless=True, method=6)

    width, height = SIZE
    rules = [
        '/* Generated by portal/tools/make_status_map.py. */',
        '.status-map__flag { background-image: url("flags.webp"); }',
    ]
    for code, ((left, top, _, _), patch) in sorted(patches.items()):
        x, y = positions[code]
        # CSS задаёт смещение фона в процентах от разницы размеров элемента и картинки.
        rules.append(
            f'.status-map__flag--{code} {{ '
            f'left: {left / width:.6%}; top: {top / height:.6%}; '
            f'width: {patch.width / width:.6%}; height: {patch.height / height:.6%}; '
            f'background-size: {atlas.width / patch.width:.6%} {atlas.height / patch.height:.6%}; '
            f'background-position: {x / (atlas.width - patch.width):.6%} {y / (atlas.height - patch.height):.6%}; '
            '}',
        )
    (out / 'flags.css').write_text('\n'.join(rules) + '\n', encoding='utf-8')


def build(countries_path: Path, flags: Path, converter: str) -> None:
    outline = Image.new('RGBA', SIZE)
    draw = ImageDraw.Draw(outline)
    polygons_by_country: dict[str, list[Polygon]] = defaultdict(list)
    names = {}
    countries = json.loads(countries_path.read_text(encoding='utf-8'))
    for feature in countries['features']:
        props = feature['properties']
        geometry = feature['geometry']
        coordinates = geometry['coordinates']
        if geometry['type'] == 'Polygon':
            coordinates = [coordinates]

        # Исключаем обратную сторону земного шара и заморские территории.
        polygons = [
            [[project(*point) for point in ring] for ring in polygon]
            for polygon in coordinates
            if any(-42 < lon < 90 and 24 < lat < 83 for lon, lat in polygon[0])
        ]
        if not polygons:
            continue
        for polygon in polygons:
            for ring in polygon:
                draw.line(ring, fill=(117, 133, 155, 220), width=2)

        code = props['ISO_A2_EH'].lower()
        if not re.fullmatch(r'[a-z]{2}', code) or not (flags / f'{code}.svg').is_file():
            continue

        polygons_by_country[code].extend(polygons)
        aliases = {props.get(key) for key in ('NAME_RU', 'NAME_EN', 'NAME', 'NAME_LONG', 'FORMAL_EN', 'NAME_ALT')}
        anchor = project(props['LABEL_X'], props['LABEL_Y'])
        names[code] = props['NAME_RU'] or props['NAME_EN'], sorted(name for name in aliases if name), anchor

    out = PORTAL / 'static/img/status-map'
    outline.save(out / 'outlines.webp', lossless=True, method=6)
    patches = {}
    for code, polygons in polygons_by_country.items():
        patch = flag_patch(polygons, flags / f'{code}.svg', converter)
        if patch is None:
            del names[code]
            continue
        patches[code] = patch
        box, image = patch
        name, aliases, (x, y) = names[code]
        if not (box[0] <= x < box[2] and box[1] <= y < box[3] and image.getpixel((x - box[0], y - box[1]))[3]):
            # В частности, центр России лежит за правой границей европейской карты.
            sample = image.getchannel('A').resize((64, 64), Image.Resampling.BOX)
            candidates = [(i, j) for j in range(64) for i in range(64) if sample.getpixel((i, j))]
            if candidates:
                i, j = min(candidates, key=lambda point: (point[0] - 31.5) ** 2 + (point[1] - 31.5) ** 2)
                x = box[0] + int((i + 0.5) * image.width / 64)
                y = box[1] + int((j + 0.5) * image.height / 64)
            names[code] = name, aliases, (x, y)
    write_atlas(out, patches)
    (out / 'countries.json').write_text(
        json.dumps(names, ensure_ascii=False, sort_keys=True, indent=2) + '\n',
        encoding='utf-8',
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('countries', type=Path)
    parser.add_argument('flags', type=Path)
    args = parser.parse_args()
    converter = shutil.which('rsvg-convert')
    if converter is None:
        parser.error('Нужен rsvg-convert')
    build(args.countries, args.flags, converter)
