const WORLD = { width: 7200, height: 3600 };
const SVG = 'http://www.w3.org/2000/svg';
const clamp = (n, low, high) => Math.min(high, Math.max(low, n));

// Камера измеряется в координатах карты, маркеры и выноски — в пикселях экрана.
export class MapViewport {
  constructor(panel, onDraw) {
    this.canvas = panel.querySelector('.map-canvas');
    this.land = panel.querySelector('[data-geography]');
    this.markers = [...panel.querySelectorAll('.map-marker')];
    this.leaders = panel.querySelector('.map-leaders');
    this.onDraw = onDraw;
    this.lines = this.markers.map(() => this.leaders.appendChild(document.createElementNS(SVG, 'line')));
    this.reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
    this.resize = new ResizeObserver(() => {
      if (this.width !== this.canvas.clientWidth || this.height !== this.canvas.clientHeight) this.reset(false);
    });
    this.resize.observe(panel);
    this.reset(false);

    panel.querySelector('.map-controls').hidden = false;
    for (const button of panel.querySelectorAll('[data-map-action]')) {
      button.onclick = () => {
        const action = button.dataset.mapAction;
        if (action === 'reset') this.reset(true);
        else this.zoom(action === 'in' ? 1.65 : 1 / 1.65);
      };
    }
    const panToggle = panel.querySelector('.map-pan-toggle');
    panToggle.onclick = () => panToggle.setAttribute('aria-pressed', String(this.canvas.classList.toggle('touch-pan')));
    this.bindNavigation();
  }

  reset(animate) {
    this.width = this.canvas.clientWidth;
    this.height = this.canvas.clientHeight;
    if (!this.width || !this.height) return;
    this.minScale = Math.min(this.width / WORLD.width, this.height / WORLD.height);
    this.maxScale = this.minScale * 100;
    const points = this.markers.filter(m => !m.hasAttribute('data-filtered'));
    if (!points.length) {
      this.move(WORLD.width / 2, WORLD.height / 2, this.minScale, animate);
      this.custom = false;
      return;
    }
    const xs = points.map(m => Number(m.dataset.x));
    const ys = points.map(m => Number(m.dataset.y));
    const left = Math.min(...xs), right = Math.max(...xs);
    const top = Math.min(...ys), bottom = Math.max(...ys);
    const scale = Math.min((this.width - 80) / Math.max(260, right - left),
      (this.height - 138) / Math.max(220, bottom - top));
    this.move((left + right) / 2, (top + bottom) / 2, scale, animate);
    this.custom = false;
  }

  move(x, y, scale, animate = false) {
    cancelAnimationFrame(this.frame);
    this.custom = true;
    scale = clamp(scale, this.minScale, this.maxScale);
    const dx = Math.min(WORLD.width / 2, this.width / scale / 2);
    const dy = Math.min(WORLD.height / 2, this.height / scale / 2);
    const target = { x: clamp(x, dx, WORLD.width - dx), y: clamp(y, dy, WORLD.height - dy), scale };
    if (!animate || !this.camera || this.reducedMotion.matches) {
      this.camera = target;
      this.draw();
      return;
    }
    const start = this.camera;
    const began = performance.now();
    const tick = time => {
      const t = 1 - (1 - clamp((time - began) / 280, 0, 1)) ** 3;
      this.camera = {
        x: start.x + (target.x - start.x) * t,
        y: start.y + (target.y - start.y) * t,
        scale: start.scale + (target.scale - start.scale) * t,
      };
      this.draw();
      if (t < 1) this.frame = requestAnimationFrame(tick);
    };
    this.frame = requestAnimationFrame(tick);
  }

  draw() {
    const { x, y, scale } = this.camera;
    const w = this.width / scale, h = this.height / scale;
    this.land.setAttribute('viewBox', [x - w / 2, y - h / 2, w, h].join(' '));
    const placed = [];
    this.markers.forEach((marker, index) => {
      const px = (Number(marker.dataset.x) - x) * scale + this.width / 2;
      const py = (Number(marker.dataset.y) - y) * scale + this.height / 2;
      const visible = !marker.hasAttribute('data-filtered') && px >= 0 && px <= this.width && py >= 0 && py <= this.height;
      marker.style.visibility = visible ? 'visible' : 'hidden';
      const line = this.lines[index];
      line.style.display = 'none';
      if (!visible) return;

      // Для близких стран отводим маркер к свободному месту, оставляя линию к стране.
      let mx = clamp(px, 16, this.width - 16), my = clamp(py, 16, this.height - 16);
      for (let step = 1; placed.some(p => Math.hypot(p.x - mx, p.y - my) < 31) && step <= 3000; step++) {
        const radius = 7 * Math.sqrt(step);
        mx = clamp(px + radius * Math.cos(step * 2.4), 16, this.width - 16);
        my = clamp(py + radius * Math.sin(step * 2.4), 16, this.height - 16);
      }
      placed.push({ x: mx, y: my });
      marker.setAttribute('transform', `translate(${mx} ${my})`);
      if (Math.hypot(mx - px, my - py) > 14) {
        for (const [key, value] of Object.entries({ x1: px, y1: py, x2: mx, y2: my })) line.setAttribute(key, value);
        line.style.display = '';
      }
    });
    this.onDraw();
  }

  focus(marker) {
    this.move(+marker.dataset.x, +marker.dataset.y, Math.max(this.camera.scale, this.minScale * 9), true);
  }

  zoom(factor) {
    this.move(this.camera.x, this.camera.y, this.camera.scale * factor, true);
  }

  bindNavigation() {
    const canvas = this.canvas;
    let drag;
    canvas.addEventListener('pointerdown', e => {
      if (e.button !== 0 || !e.isPrimary || e.target.closest('.map-marker')) return;
      cancelAnimationFrame(this.frame);
      drag = { start: this.camera, x: e.clientX, y: e.clientY };
      canvas.setPointerCapture(e.pointerId);
      canvas.classList.add('is-dragging');
    });
    canvas.addEventListener('pointermove', e => {
      if (!drag || !e.isPrimary) return;
      const { start, x, y } = drag;
      this.move(start.x - (e.clientX - x) / start.scale, start.y - (e.clientY - y) / start.scale, start.scale);
    });
    canvas.addEventListener('lostpointercapture', () => {
      drag = null;
      canvas.classList.remove('is-dragging');
    });
    canvas.addEventListener('keydown', e => {
      const { x, y, scale } = this.camera;
      const delta = 80 / scale;
      switch (e.key) {
        case 'ArrowLeft': this.move(x - delta, y, scale); break;
        case 'ArrowRight': this.move(x + delta, y, scale); break;
        case 'ArrowUp': this.move(x, y - delta, scale); break;
        case 'ArrowDown': this.move(x, y + delta, scale); break;
        case '+': case '=': this.zoom(1.65); break;
        case '-': this.zoom(1 / 1.65); break;
        case 'Home': this.reset(true); break;
        default: return;
      }
      e.preventDefault();
    });
  }
}
