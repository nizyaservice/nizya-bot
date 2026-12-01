import { MapViewport } from './map-viewport.js';

const root = document.querySelector('#server-status');
function initExplorer(explorer) {
  const panel = explorer.querySelector('.map-panel');
  const list = explorer.querySelector('.server-list');
  const search = explorer.querySelector('[data-search]');
  const popover = panel.querySelector('.map-popover');
  const title = popover.querySelector('.map-popover-title');
  const body = popover.querySelector('.map-popover-body');
  const groups = [...list.querySelectorAll('.server-group')].map(element => {
    const code = element.dataset.code;
    return {
      element, name: element.dataset.name, rows: [...element.querySelectorAll('.server-row')],
      marker: panel.querySelector(`.map-marker[data-code="${code}"]`),
      land: panel.querySelector(`.mapped-land[data-code="${code}"]`),
    };
  });

  let selected, preview, shown, leaveTimer;
  function positionCard() {
    if (!shown || popover.hidden) return;
    const rect = panel.getBoundingClientRect();
    const marker = shown.group.marker;
    // Если страну увели за край, карточка остаётся доступной в пределах карты.
    const anchor = marker?.style.visibility === 'visible' ? marker.getBoundingClientRect() : null;
    const cx = anchor ? anchor.left - rect.left + anchor.width / 2 : 16;
    const cy = anchor ? anchor.top - rect.top + anchor.height / 2 : rect.height / 2;
    const w = popover.offsetWidth, h = popover.offsetHeight;
    const left = Math.max(6, Math.min(rect.width - w - 6, cx - w / 2));
    const top = cy + 18 + h < rect.height ? cy + 18 : cy - 18 - h;
    popover.style.left = `${left}px`;
    popover.style.top = `${Math.max(6, Math.min(rect.height - h - 6, top))}px`;
  }

  const viewport = new MapViewport(panel, positionCard);
  const visibleRows = group => group.rows.filter(row => !row.hidden);
  function paint() {
    shown = preview || selected;
    for (const group of groups) {
      group.element.classList.toggle('is-active', shown?.group === group);
      group.land?.classList.toggle('is-selected', selected?.group === group);
      group.land?.classList.toggle('is-preview', preview?.group === group);
      group.marker?.classList.toggle('is-preview', preview?.group === group);
      group.marker?.setAttribute('aria-pressed', String(selected?.group === group));
      for (const row of group.rows) {
        row.setAttribute('aria-pressed', String(selected?.row === row));
        row.classList.toggle('is-preview', preview?.row === row);
      }
    }
    popover.hidden = !shown;
    if (!shown) return;
    const { group, row } = shown;
    title.textContent = group.element.querySelector('summary span').textContent + ' ' + group.name;
    body.replaceChildren();
    if (row) {
      body.append(...[...row.children].map(node => node.cloneNode(true)));
    } else {
      const rows = visibleRows(group);
      const count = document.createElement('span');
      count.className = 'small muted';
      count.textContent = `Серверов в стране — ${rows.length}`;
      body.append(count);
      for (const entry of rows) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'btn btn--ghost btn--sm map-option';
        button.textContent = entry.querySelector('.server-name').textContent;
        button.onclick = () => {
          select(group, entry, true);
          popover.querySelector('.map-close').focus({ preventScroll: true });
        };
        body.append(button);
      }
    }
    popover.scrollTop = 0;
    positionCard();
  }

  function reveal(group, row) {
    group.element.open = true;
    const target = (row || group.element.querySelector('summary')).getBoundingClientRect();
    const box = list.getBoundingClientRect();
    if (target.top < box.top || target.bottom > box.bottom) list.scrollTop += target.top - box.top - 6;
  }

  function select(group, row, fromMap) {
    clearTimeout(leaveTimer);
    preview = null;
    selected = { group, row };
    if (fromMap) reveal(group, row);
    if (row && group.marker) {
      viewport.focus(group.marker);
      if (!fromMap && panel.getBoundingClientRect().bottom < 60) panel.scrollIntoView({ block: 'center' });
    }
    paint();
  }

  function clearPreview() {
    clearTimeout(leaveTimer);
    if (preview) { preview = null; paint(); }
  }

  function bindTarget(element, group, getRow, fromMap) {
    const show = () => {
      clearTimeout(leaveTimer);
      preview = { group, row: getRow() };
      paint();
    };
    element.addEventListener('pointerenter', e => { if (e.pointerType === 'mouse') show(); });
    element.addEventListener('pointerleave', () => { leaveTimer = setTimeout(clearPreview, 180); });
    element.addEventListener('focus', () => { if (element.matches(':focus-visible')) show(); });
    element.addEventListener('blur', e => { if (!popover.contains(e.relatedTarget)) clearPreview(); });
    element.addEventListener('click', () => select(group, getRow(), fromMap));
  }

  for (const group of groups) {
    for (const row of group.rows) bindTarget(row, group, () => row, false);
    if (!group.marker) continue;
    bindTarget(group.marker, group, () => {
      const rows = visibleRows(group);
      return rows.length === 1 ? rows[0] : null;
    }, true);
    group.marker.addEventListener('keydown', e => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        group.marker.dispatchEvent(new Event('click'));
        popover.querySelector('.map-close').focus({ preventScroll: true });
      }
    });
  }
  popover.onpointerenter = () => clearTimeout(leaveTimer);
  popover.onpointerleave = () => { leaveTimer = setTimeout(clearPreview, 180); };
  function dismiss() {
    const restore = popover.contains(document.activeElement);
    const target = shown?.group.marker || shown?.row;
    if (restore) target?.focus({ preventScroll: true });
    selected = preview = null;
    clearTimeout(leaveTimer);
    paint();
  }
  popover.querySelector('.map-close').onclick = dismiss;
  explorer.addEventListener('keydown', e => { if (e.key === 'Escape') dismiss(); });

  const normalize = text => text.toLocaleLowerCase('ru').replaceAll('ё', 'е').trim();
  search.hidden = false;
  search.addEventListener('input', () => {
    const query = normalize(search.value);
    dismiss();
    for (const group of groups) {
      const countryMatches = normalize(group.name).includes(query);
      for (const row of group.rows) {
        row.hidden = !countryMatches && !normalize(row.querySelector('.server-name').textContent).includes(query);
      }
      const count = visibleRows(group).length;
      group.element.hidden = !count;
      if (query && count) group.element.open = true;
      group.element.querySelector('small').textContent = count;
      if (group.marker) {
        group.marker.toggleAttribute('data-filtered', !count);
        group.marker.querySelector('text').textContent = count;
        group.marker.setAttribute('aria-label', `${group.name}, серверов ${count}`);
        group.land.style.display = count ? '' : 'none';
      }
    }
    list.querySelector('[data-no-results]').hidden = groups.some(group => !group.element.hidden);
    viewport.reset(false);
  });

  function rowKey(row) {
    return row?.querySelector('.server-name').textContent;
  }
  function locate(element) {
    if (!element || !explorer.contains(element)) return null;
    const group = groups.find(g => g.element.contains(element) || g.marker === element);
    if (group) {
      return { code: group.element.dataset.code, name: rowKey(element.closest('.server-row')), marker: group.marker === element };
    }
    if (element === search) return { selector: '[data-search]' };
    if (element === panel.querySelector('.map-close')) return { selector: '.map-close' };
    if (element.dataset.mapAction) return { selector: `[data-map-action="${element.dataset.mapAction}"]` };
    return null;
  }

  return {
    snapshot() {
      return {
        query: search.value, scroll: list.scrollTop, focus: locate(document.activeElement),
        closed: groups.filter(g => !g.element.open).map(g => g.element.dataset.code),
        selected: selected && { code: selected.group.element.dataset.code, name: rowKey(selected.row) },
        camera: viewport.custom ? viewport.camera : null,
      };
    },
    restore(state) {
      search.value = state.query;
      if (search.value) search.dispatchEvent(new Event('input'));
      for (const group of groups) group.element.open = !state.closed.includes(group.element.dataset.code);
      const find = ref => groups.find(g => g.element.dataset.code === ref?.code);
      const findRow = (group, ref) => group?.rows.find(row => rowKey(row) === ref?.name);
      const group = find(state.selected);
      if (group && !group.element.hidden) {
        const row = findRow(group, state.selected);
        if (!state.selected.name || (row && !row.hidden)) selected = { group, row };
      }
      if (state.camera) viewport.move(state.camera.x, state.camera.y, state.camera.scale);
      list.scrollTop = state.scroll;
      paint();
      const focus = state.focus;
      if (focus) {
        const g = find(focus);
        const target = focus.selector ? explorer.querySelector(focus.selector) :
          focus.marker ? g?.marker : findRow(g, focus) || g?.element.querySelector('summary');
        target?.focus({ preventScroll: true });
      }
    },
    dispose() {
      clearTimeout(leaveTimer);
      viewport.resize.disconnect();
      cancelAnimationFrame(viewport.frame);
    },
  };
}

function watchStatus() {
  const content = root.querySelector('[data-status-content]');
  const feedback = root.querySelector('[data-feedback]');
  const mount = () => {
    const explorer = content.querySelector('.server-explorer');
    return explorer ? initExplorer(explorer) : null;
  };
  let snapshot = content.innerHTML.trim();
  let ui = mount();
  let busy = false;
  let lastRequest = Date.now();
  const interval = 60000;

  async function update(manual) {
    if (busy) return;
    busy = true;
    lastRequest = Date.now();
    const button = content.querySelector('[data-refresh] span');
    if (manual && button) button.textContent = 'Обновляем…';
    content.setAttribute('aria-busy', 'true');
    try {
      const response = await fetch('/status?fragment=1', { cache: 'no-store' });
      if (!response.ok) throw new Error();
      const fragment = document.createElement('template');
      fragment.innerHTML = (await response.text()).trim();
      if (fragment.content.querySelector('[data-status-unavailable]')) throw new Error();
      const next = fragment.innerHTML;
      if (next !== snapshot) {
        const state = ui?.snapshot();
        const focusRefresh = document.activeElement?.closest('[data-refresh]');
        ui?.dispose();
        content.replaceChildren(fragment.content);
        snapshot = next;
        ui = mount();
        if (state && ui) ui.restore(state);
        if (focusRefresh) content.querySelector('[data-refresh]')?.focus({ preventScroll: true });
      }
      feedback.textContent = manual ? 'Список обновлён' : '';
    } catch {
      feedback.textContent = ui ? 'Не удалось обновить список. Показаны последние полученные данные.' :
        'Не удалось обновить статус серверов.';
    } finally {
      if (button) button.textContent = 'Обновить';
      content.removeAttribute('aria-busy');
      busy = false;
    }
  }

  root.addEventListener('click', event => {
    if (event.target.closest('[data-refresh]') && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
      event.preventDefault();
      update(true);
    }
  });
  const refreshIfDue = () => {
    if (!document.hidden && Date.now() - lastRequest >= interval) update(false);
  };
  setInterval(refreshIfDue, interval);
  document.addEventListener('visibilitychange', refreshIfDue);
}
if (root) watchStatus();
