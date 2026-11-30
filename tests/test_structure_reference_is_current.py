"""Правила формирования индекса структуры. Актуальность файла проверяет Lint."""

from __future__ import annotations

from pathlib import Path, PureWindowsPath

from scripts.generate_structure_reference import OUTPUT, REPO_ROOT, render, render_entries, tracked_paths


def test_only_tracked_files_are_listed() -> None:
    """Документ не должен зависеть от мусора в рабочей копии.

    Иначе `.env`, кеши и локальные заметки попадали бы в него по-разному у
    каждого, и проверка выше срабатывала бы случайным образом.

    Смотрим только на строки перечисления («- `путь`»): те же слова
    встречаются в пересказанных документом докстрингах — так проверка краснела
    из-за фразы «`.env` портала оператор создаёт рядом с compose», где никакого
    лишнего файла в документе нет.
    """
    tracked = {path.as_posix() for path in tracked_paths()}
    document = OUTPUT.read_text(encoding='utf-8')
    listed = [line for line in document.splitlines() if line.startswith('- `')]

    for stray in ('.env`', 'venv/`', '__pycache__/`', '.ruff_cache/`'):
        found = [line for line in listed if stray in line]
        assert not found, f'в документе оказался неотслеживаемый путь: {stray} ({found[0]})'

    assert 'app/config.py' in tracked
    assert '`app/config.py`' in document


def test_generator_is_deterministic() -> None:
    """Порядок входных путей не меняет содержимое индекса."""
    paths = [Path('Zeta.md'), Path('docs/setup.md'), Path('docs/guide/intro.md'), Path('alpha.md')]

    assert render(paths) == render(paths[::-1])


def test_payment_mixins_are_documented() -> None:
    """Ровно та дыра, из-за которой всё это затевалось."""
    document = OUTPUT.read_text(encoding='utf-8')
    mixins = sorted(Path('app/services/payment').glob('*.py'))
    missing = [m.name for m in mixins if m.name != '__init__.py' and f'`{m.as_posix()}`' not in document]
    assert not missing, f'платёжные миксины не попали в документ: {missing}'


def test_order_does_not_depend_on_platform_case_folding() -> None:
    """WindowsPath сравнивается без учёта регистра, PosixPath — байтово.

    Без явного ключа сортировки пересборка на Windows ставила `.github/ISSUE_TEMPLATE`
    после `dependabot.yml`, и `--check` в CI краснел. Порядок обязан быть один везде,
    поэтому на вход идут именно Windows-пути.
    """
    lines = render_entries([PureWindowsPath('Zeta.md'), PureWindowsPath('alpha.md')], REPO_ROOT)
    assert lines == ['- `Zeta.md` — файл', '- `alpha.md` — файл']
