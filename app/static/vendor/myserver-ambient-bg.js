/**
 * MyServer Ambient Background Engine (zero-dependency HTML5 Canvas)
 *
 * Themes (9 + off):
 *   1. 'aurora'      - Soft Aurora Glow (Hero, brand green & blue)
 *   2. 'contour'     - Contour Lines (Hero, topographic curves)
 *   3. 'dotHorizon'  - Dot Horizon (Hero, 4-row undulating dot silhouette)
 *   4. 'matteGrain'  - Matte Grain + Radial (Hero, subtle radial + micro-grain)
 *   5. 'wavyDots'    - Nothing OS Wavy Dots (Hero, undulating dot grid w/ full overscan)
 *   6. 'heroDots'    - Nothing OS Hero Dots (Hero, radial breathing dot grid)
 *   7. 'rainRipple'  - Rain Ripple (Hero, dense 12px concentric ripples)
 *   8. 'ambient'     - Ambient Fade (Full-screen sparse binary 0/1; fontStyle + fontSize)
 *   9. 'edgeRain'    - Edge Rain (Full-screen slow binary 0/1; fontStyle + fontSize)
 *   0. 'off'         - Disabled (transparent canvas)
 *
 * Usage:
 *   const bg = MyServerAmbientBg.mount(document.getElementById('bgCanvas'), {
 *     theme: 'aurora',     // one of the IDs above
 *     colorMode: 'dark',   // 'dark' | 'light'
 *     opacity: 0.44,       // 0.10 .. 0.85
 *     fontStyle: 'doto',   // 'doto' | 'mono' (used by 'ambient' & 'edgeRain')
 *     fontSize: 13,        // 10 .. 20 px (used by 'ambient' & 'edgeRain')
 *     paused: false
 *   });
 *   bg.setOptions({ theme: 'edgeRain', fontStyle: 'mono', fontSize: 14 });
 *   bg.destroy();
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    root.MyServerAmbientBg = factory();
  }
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  const THEMES = [
    { id: 'off', label: 'Off', hasFontOptions: false },
    { id: 'aurora', label: 'Soft Aurora Glow', hasFontOptions: false },
    { id: 'contour', label: 'Contour Lines', hasFontOptions: false },
    { id: 'dotHorizon', label: 'Dot Horizon', hasFontOptions: false },
    { id: 'matteGrain', label: 'Matte Grain + Radial', hasFontOptions: false },
    { id: 'wavyDots', label: 'Nothing OS Wavy', hasFontOptions: false },
    { id: 'heroDots', label: 'Nothing OS Hero Dots', hasFontOptions: false },
    { id: 'rainRipple', label: 'Rain Ripple', hasFontOptions: false },
    { id: 'ambient', label: 'Ambient Fade (0/1)', hasFontOptions: true },
    { id: 'edgeRain', label: 'Edge Rain (0/1)', hasFontOptions: true }
  ];

  // Crisp 5x7 dot-matrix glyphs matching Doto's circular dot aesthetic
  // (works immediately without waiting for webfont load; also accepts real Doto woff2 in mono mode if desired)
  const DOTO_GLYPHS = {
    '0': [
      [1, 0], [2, 0], [3, 0],
      [0, 1], [4, 1],
      [0, 2], [4, 2],
      [0, 3], [4, 3],
      [0, 4], [4, 4],
      [0, 5], [4, 5],
      [1, 6], [2, 6], [3, 6]
    ],
    '1': [
      [2, 0],
      [1, 1], [2, 1],
      [2, 2],
      [2, 3],
      [2, 4],
      [2, 5],
      [1, 6], [2, 6], [3, 6]
    ]
  };

  const PALETTE = {
    dark: {
      glyphRgb: '244,246,248',   // #F4F6F8
      greenRgb: '166,217,87',    // #A6D957
      blueRgb: '88,166,216'      // #58A6D8
    },
    light: {
      glyphRgb: '20,22,25',      // #141619
      greenRgb: '78,122,18',     // #4E7A12
      blueRgb: '47,111,149'      // #2F6F95
    }
  };

  function clamp(v, min, max) {
    return Math.min(max, Math.max(min, v));
  }

  function mount(canvas, initialOptions) {
    if (!canvas) throw new Error('MyServerAmbientBg.mount requires a <canvas> element');
    const ctx = canvas.getContext('2d');
    const reducedMotionQuery = typeof window !== 'undefined' && window.matchMedia
      ? window.matchMedia('(prefers-reduced-motion: reduce)')
      : null;

    const state = {
      theme: 'aurora',
      colorMode: 'dark',
      opacity: 0.44,
      fontStyle: 'doto',
      fontSize: 13,
      paused: Boolean(reducedMotionQuery && reducedMotionQuery.matches)
    };
    Object.assign(state, initialOptions || {});

    let width = 0;
    let height = 0;
    let dpr = 1;
    let cols = 0;
    let rows = 0;
    let time = 0;
    let lastFrame = performance.now();
    let rafId = 0;
    let destroyed = false;

    const CELL_X = 32;
    const CELL_Y = 38;
    let ambientSlots = [];
    let rainDrops = [];
    let ripples = [];
    let rippleTimer = 0.2;

    function palette() {
      return state.colorMode === 'light' ? PALETTE.light : PALETTE.dark;
    }

    function glyphColor(alpha) {
      return 'rgba(' + palette().glyphRgb + ',' + alpha.toFixed(3) + ')';
    }

    function edgeMask(x, y) {
      const nx = (x - width * 0.5) / Math.max(1, width * 0.5);
      const ny = (y - height * 0.5) / Math.max(1, height * 0.5);
      const dist = Math.hypot(nx * 0.92, ny * 0.95);
      return clamp((dist - 0.1) / 0.85, 0.16, 1);
    }

    function drawGlyph(bit, x, y, depthScale, color) {
      const baseSize = clamp(Number(state.fontSize) || 13, 10, 20);
      if (state.fontStyle === 'doto') {
        const scale = (baseSize / 13) * depthScale;
        const dots = DOTO_GLYPHS[bit];
        const pitch = 2.6 * scale;
        const dotR = 0.88 * scale;
        const startX = x - 2 * pitch;
        const startY = y - 3 * pitch;
        ctx.fillStyle = color;
        ctx.beginPath();
        for (let i = 0; i < dots.length; i++) {
          const dx = startX + dots[i][0] * pitch;
          const dy = startY + dots[i][1] * pitch;
          ctx.moveTo(dx + dotR, dy);
          ctx.arc(dx, dy, dotR, 0, Math.PI * 2);
        }
        ctx.fill();
      } else {
        const px = Math.round(baseSize * depthScale);
        ctx.font = '500 ' + px + 'px ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillStyle = color;
        ctx.fillText(bit, x, y);
      }
    }

    function createAmbientSlot(c, r, randomPhase) {
      return {
        c, r,
        bit: Math.random() > 0.5 ? '1' : '0',
        scale: 0.78 + Math.random() * 0.48,
        duration: 3.4 + Math.random() * 3.8,
        cooldown: randomPhase ? Math.random() * 6.0 : 2.2 + Math.random() * 11.0,
        active: randomPhase ? Math.random() < 0.24 : false,
        progress: randomPhase ? Math.random() : 0
      };
    }

    function createRainDrop(c, randomStart) {
      return {
        col: c,
        y: randomStart ? -Math.random() * rows * 1.1 : -1.5,
        speed: 0.65 + Math.random() * 1.2,
        length: 2 + Math.floor(Math.random() * 3),
        scale: 0.78 + Math.random() * 0.46,
        wait: randomStart ? Math.random() * 4.0 : 1.8 + Math.random() * 6.5,
        active: randomStart ? Math.random() < 0.42 : false,
        bits: Array.from({ length: 6 }, () => (Math.random() > 0.5 ? '1' : '0')),
        flipTimer: 0.9 + Math.random() * 1.8
      };
    }

    function spawnRipple() {
      const heroBottom = Math.min(height * 0.36, 256);
      ripples.push({
        x: width * (0.14 + Math.random() * 0.72),
        y: 28 + Math.random() * Math.max(40, heroBottom * 0.56),
        age: 0,
        life: 3.4 + Math.random() * 1.4,
        speed: 52 + Math.random() * 18,
        strength: 0.75 + Math.random() * 0.35
      });
      if (ripples.length > 4) ripples.shift();
    }

    function rebuildGrid() {
      const stepX = Math.max(CELL_X, (Number(state.fontSize) || 13) * 2.2);
      const stepY = Math.max(CELL_Y, (Number(state.fontSize) || 13) * 2.7);
      cols = Math.max(1, Math.ceil(width / stepX));
      rows = Math.max(1, Math.ceil(height / stepY));
      ambientSlots = [];
      for (let r = 0; r < rows; r++) {
        for (let c = 0; c < cols; c++) {
          ambientSlots.push(createAmbientSlot(c, r, true));
        }
      }
      rainDrops = [];
      for (let c = 0; c < cols; c++) {
        rainDrops.push(createRainDrop(c, true));
      }
    }

    function resize() {
      if (destroyed) return;
      const rect = canvas.getBoundingClientRect();
      width = Math.max(1, Math.floor(rect.width || window.innerWidth));
      height = Math.max(1, Math.floor(rect.height || window.innerHeight));
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = width * dpr;
      canvas.height = height * dpr;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      rebuildGrid();
      render(0);
    }

    function render(dt) {
      if (destroyed) return;
      if (!state.paused && dt > 0) time += dt;
      ctx.clearRect(0, 0, width, height);

      const mode = state.theme;
      if (mode === 'off') return;

      const maxOpacity = clamp(Number(state.opacity) || 0.44, 0.1, 0.85);
      const activeScale = maxOpacity / 0.44;
      const pal = palette();
      const isDark = state.colorMode !== 'light';

      if (mode === 'aurora') {
        const a1 = Math.min(0.42, (isDark ? 0.22 : 0.16) * activeScale);
        const a2 = Math.min(0.38, (isDark ? 0.18 : 0.14) * activeScale);
        const h = Math.min(height, 340);

        const gx = width * (0.28 + Math.sin(time * 0.28) * 0.12);
        const gy = 88 + Math.cos(time * 0.22) * 18;
        const g1 = ctx.createRadialGradient(gx, gy, 0, gx, gy, width * 0.62);
        g1.addColorStop(0, 'rgba(' + pal.greenRgb + ',' + a1.toFixed(3) + ')');
        g1.addColorStop(1, 'rgba(' + pal.greenRgb + ',0)');
        ctx.fillStyle = g1;
        ctx.fillRect(0, 0, width, h);

        const bx = width * (0.74 + Math.cos(time * 0.24) * 0.12);
        const by = 112 + Math.sin(time * 0.26) * 20;
        const g2 = ctx.createRadialGradient(bx, by, 0, bx, by, width * 0.58);
        g2.addColorStop(0, 'rgba(' + pal.blueRgb + ',' + a2.toFixed(3) + ')');
        g2.addColorStop(1, 'rgba(' + pal.blueRgb + ',0)');
        ctx.fillStyle = g2;
        ctx.fillRect(0, 0, width, h);
        return;
      }

      if (mode === 'contour') {
        const heroBottom = Math.min(height * 0.36, 260);
        const lines = 6;
        ctx.lineWidth = 1.1;
        for (let l = 0; l < lines; l++) {
          const baseY = 34 + l * 30;
          const vFade = Math.max(0, 1 - baseY / heroBottom);
          const alpha = Math.min(0.65, (0.12 + vFade * 0.26) * activeScale);
          ctx.strokeStyle = glyphColor(alpha);
          ctx.beginPath();
          for (let x = -8; x <= width + 8; x += 6) {
            const nx = x / Math.max(1, width);
            const wave = Math.sin(nx * 5.2 + time * 0.42 + l * 0.72) * 14
                       + Math.cos(nx * 2.8 - time * 0.28 + l * 0.45) * 9;
            const y = baseY + wave;
            if (x === -8) ctx.moveTo(x, y);
            else ctx.lineTo(x, y);
          }
          ctx.stroke();
        }
        return;
      }

      if (mode === 'dotHorizon') {
        const step = 18;
        const nCols = Math.ceil(width / step) + 2;
        const startX = (width - (nCols - 1) * step) * 0.5;
        for (let r = 0; r < 4; r++) {
          const baseY = 76 + r * 26;
          const rowAlpha = (1 - r * 0.2) * 0.42 * activeScale;
          for (let c = -3; c <= nCols + 2; c++) {
            const x = startX + c * step;
            const wave = Math.sin(c * 0.34 - time * 0.9 + r * 0.55) * 12
                       + Math.cos(c * 0.16 + time * 0.45) * 6;
            const y = baseY + wave;
            const crest = (wave + 18) / 36;
            const rad = 1.0 + crest * 1.1;
            const alpha = Math.min(0.85, rowAlpha * (0.45 + 0.55 * crest));
            if (alpha < 0.02) continue;
            ctx.fillStyle = glyphColor(alpha);
            ctx.beginPath();
            ctx.arc(x, y, rad, 0, Math.PI * 2);
            ctx.fill();
          }
        }
        return;
      }

      if (mode === 'matteGrain') {
        const grad = ctx.createRadialGradient(width * 0.85, 24, 0, width * 0.85, 24, width * 0.85);
        grad.addColorStop(0, 'rgba(' + pal.glyphRgb + ',' + Math.min(0.24, (isDark ? 0.11 : 0.06) * activeScale).toFixed(3) + ')');
        grad.addColorStop(1, 'rgba(' + pal.glyphRgb + ',0)');
        ctx.fillStyle = grad;
        ctx.fillRect(0, 0, width, Math.min(height, 300));

        const heroBottom = Math.min(height * 0.34, 240);
        const count = 260;
        ctx.fillStyle = glyphColor(Math.min(0.35, 0.16 * activeScale));
        for (let i = 0; i < count; i++) {
          const s1 = Math.sin(i * 12.9898) * 43758.5453;
          const s2 = Math.sin(i * 78.233) * 24634.6345;
          const rx = (s1 - Math.floor(s1)) * width;
          const ry = (s2 - Math.floor(s2)) * heroBottom;
          ctx.fillRect(rx, ry, 1.2, 1.2);
        }
        return;
      }

      if (mode === 'wavyDots') {
        const step = 22;
        const heroBottom = Math.min(height * 0.36, 256);
        const nCols = Math.ceil(width / step) + 1;
        const nRows = Math.ceil(heroBottom / step) + 1;
        const startX = (width - (nCols - 1) * step) * 0.5;
        const startY = 4;
        const baseAlpha = isDark ? 0.14 : 0.12;

        for (let r = -4; r <= nRows + 1; r++) {
          const baseY = startY + r * step;
          if (baseY > heroBottom) continue;
          const vFade = clamp(1 - Math.max(0, baseY) / heroBottom, 0, 1);
          const vCurve = vFade * vFade;

          for (let c = -4; c <= nCols + 3; c++) {
            const x = startX + c * step;
            const wave = Math.sin(c * 0.42 - time * 1.15 + r * 0.32);
            const crest = wave * 0.5 + 0.5;
            const y = baseY + wave * 4.5 * vFade;
            if (y < -step || y > heroBottom) continue;

            const intensity = Math.pow(crest, 2.2);
            const alpha = Math.min(0.85, (baseAlpha + intensity * 0.36) * vCurve * activeScale);
            if (alpha < 0.015) continue;
            const rad = 1.0 + intensity * 0.9;

            ctx.fillStyle = glyphColor(alpha);
            ctx.beginPath();
            ctx.arc(x, y, rad, 0, Math.PI * 2);
            ctx.fill();
          }
        }
        return;
      }

      if (mode === 'heroDots') {
        const step = 22;
        const heroBottom = Math.min(height * 0.36, 256);
        const nCols = Math.ceil(width / step) + 1;
        const nRows = Math.ceil(heroBottom / step) + 1;
        const startX = (width - (nCols - 1) * step) * 0.5;
        const startY = 8;
        const baseAlpha = isDark ? 0.14 : 0.12;

        for (let r = -2; r <= nRows; r++) {
          const y = startY + r * step;
          if (y > heroBottom) continue;
          const vFade = clamp(1 - Math.max(0, y) / heroBottom, 0, 1);
          const vCurve = vFade * vFade;

          for (let c = -2; c <= nCols + 1; c++) {
            const x = startX + c * step;
            const nx = x / Math.max(1, width) - 0.5;
            const ny = y / Math.max(1, heroBottom) - 0.35;
            const dist = Math.hypot(nx * 1.15, ny * 0.95);
            const wave = Math.sin(dist * 6.5 - time * 0.85) * 0.5 + 0.5;
            const breath = Math.sin(c * 0.32 + r * 0.24 + time * 0.42) * 0.5 + 0.5;
            const intensity = Math.pow(wave * 0.65 + breath * 0.35, 2.8);

            const alpha = Math.min(0.85, (baseAlpha + intensity * 0.38) * vCurve * activeScale);
            if (alpha < 0.015) continue;
            const rad = 1.0 + intensity * 0.95;

            ctx.fillStyle = glyphColor(alpha);
            ctx.beginPath();
            ctx.arc(x, y, rad, 0, Math.PI * 2);
            ctx.fill();
          }
        }
        return;
      }

      if (mode === 'rainRipple') {
        const step = 12;
        const heroBottom = Math.min(height * 0.36, 256);
        const nCols = Math.ceil(width / step) + 1;
        const nRows = Math.ceil(heroBottom / step) + 1;
        const startX = (width - (nCols - 1) * step) * 0.5;
        const startY = 8;

        if (!state.paused && dt > 0) {
          rippleTimer -= dt;
          if (rippleTimer <= 0 || ripples.length === 0) {
            spawnRipple();
            rippleTimer = 1.6 + Math.random() * 1.4;
          }
          for (let i = ripples.length - 1; i >= 0; i--) {
            ripples[i].age += dt;
            if (ripples[i].age >= ripples[i].life) ripples.splice(i, 1);
          }
        } else if (ripples.length === 0) {
          spawnRipple();
        }

        const baseAlpha = isDark ? 0.08 : 0.07;

        for (let r = 0; r < nRows; r++) {
          const y = startY + r * step;
          if (y > heroBottom) continue;
          const vFade = clamp(1 - y / heroBottom, 0, 1);
          const vCurve = Math.pow(vFade, 1.35);

          for (let c = 0; c < nCols; c++) {
            const x = startX + c * step;
            let z = 0;

            for (let k = 0; k < ripples.length; k++) {
              const rp = ripples[k];
              const dx = x - rp.x;
              const dy = (y - rp.y) * 1.15;
              const dist = Math.hypot(dx, dy);
              const radius = rp.age * rp.speed;
              const delta = dist - radius;
              if (Math.abs(delta) < 56) {
                const env = Math.exp(-(delta * delta) / (2 * 18 * 18));
                const lifeFade = Math.max(0, 1 - rp.age / rp.life);
                z += Math.cos(delta * 0.22) * env * lifeFade * rp.strength;
              }
            }

            const heightVal = clamp(z, -0.5, 1.1);
            const rad = Math.max(0.55, 0.9 + Math.max(0, heightVal) * 1.05);
            const shade = heightVal >= 0
              ? baseAlpha + heightVal * 0.56
              : baseAlpha * Math.max(0.25, 1 + heightVal * 0.7);
            const alpha = clamp(shade * vCurve * activeScale, 0.012, 0.88);
            if (alpha < 0.018) continue;

            ctx.fillStyle = glyphColor(alpha);
            ctx.beginPath();
            ctx.arc(x, y, rad, 0, Math.PI * 2);
            ctx.fill();
          }
        }
        return;
      }

      // Binary 0/1 themes (use fontStyle & fontSize)
      const stepX = Math.max(CELL_X, (Number(state.fontSize) || 13) * 2.2);
      const stepY = Math.max(CELL_Y, (Number(state.fontSize) || 13) * 2.7);
      const offsetX = (width - (cols - 1) * stepX) * 0.5;
      const offsetY = (height - (rows - 1) * stepY) * 0.5;

      if (mode === 'ambient') {
        for (let i = 0; i < ambientSlots.length; i++) {
          const s = ambientSlots[i];
          if (!state.paused && dt > 0) {
            if (!s.active) {
              s.cooldown -= dt;
              if (s.cooldown <= 0) {
                s.active = true;
                s.progress = 0;
                s.bit = Math.random() > 0.5 ? '1' : '0';
                s.duration = 3.4 + Math.random() * 3.8;
              }
            } else {
              s.progress += dt / s.duration;
              if (s.progress >= 1) {
                s.active = false;
                s.progress = 0;
                s.cooldown = 2.5 + Math.random() * 12.0;
              }
            }
          }
          if (!s.active) continue;
          const x = offsetX + s.c * stepX;
          const y = offsetY + s.r * stepY;
          const energy = Math.pow(Math.sin(s.progress * Math.PI), 2);
          const alpha = energy * (0.45 + 0.55 * edgeMask(x, y)) * maxOpacity;
          if (alpha < 0.025) continue;
          drawGlyph(s.bit, x, y, s.scale, glyphColor(alpha));
        }
        return;
      }

      if (mode === 'edgeRain') {
        for (let c = 0; c < rainDrops.length; c++) {
          const d = rainDrops[c];
          if (!state.paused && dt > 0) {
            if (!d.active) {
              d.wait -= dt;
              if (d.wait <= 0) {
                d.active = true;
                d.y = -1;
                d.speed = 0.65 + Math.random() * 1.2;
                d.length = 2 + Math.floor(Math.random() * 3);
              }
            } else {
              d.y += d.speed * dt;
              d.flipTimer -= dt;
              if (d.flipTimer <= 0) {
                const idx = Math.floor(Math.random() * d.bits.length);
                d.bits[idx] = d.bits[idx] === '1' ? '0' : '1';
                d.flipTimer = 1.0 + Math.random() * 2.0;
              }
              if (d.y - d.length > rows + 1) {
                rainDrops[c] = createRainDrop(c, false);
              }
            }
          }
          if (!d.active) continue;
          const x = offsetX + d.col * stepX;
          for (let k = 0; k <= d.length; k++) {
            const r = Math.floor(d.y) - k;
            if (r < 0 || r >= rows) continue;
            const y = offsetY + r * stepY;
            const fade = Math.max(0, 1 - (d.y - r) / (d.length + 0.6));
            const alpha = fade * (0.35 + 0.65 * edgeMask(x, y)) * maxOpacity * (k === 0 ? 1.15 : 0.72);
            if (alpha < 0.025) continue;
            drawGlyph(d.bits[k % d.bits.length], x, y, d.scale, glyphColor(Math.min(0.9, alpha)));
          }
        }
      }
    }

    function loop(now) {
      if (destroyed) return;
      const dt = Math.min(0.05, (now - lastFrame) / 1000);
      lastFrame = now;
      render(dt);
      rafId = requestAnimationFrame(loop);
    }

    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => resize()) : null;
    if (ro) ro.observe(canvas);
    window.addEventListener('resize', resize);

    resize();
    rafId = requestAnimationFrame(loop);

    return {
      THEMES,
      setOptions(next) {
        const prevFontSize = state.fontSize;
        Object.assign(state, next || {});
        if (next && next.fontSize !== undefined && next.fontSize !== prevFontSize) {
          rebuildGrid();
        }
        render(0);
      },
      pause() {
        state.paused = true;
      },
      resume() {
        state.paused = false;
        lastFrame = performance.now();
      },
      destroy() {
        destroyed = true;
        cancelAnimationFrame(rafId);
        if (ro) ro.disconnect();
        window.removeEventListener('resize', resize);
      }
    };
  }

  return { THEMES, mount };
});
