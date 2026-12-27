/**
 * MyServer Ambient Background Engine (zero-dependency HTML5 Canvas)
 *
 * Themes (9 + off):
 *   1. 'aurora'      - Soft Aurora Glow (Hero, brand green & blue, seamless vertical fade)
 *   2. 'contour'     - Contour Lines (Hero, topographic curves, seamless vertical fade)
 *   3. 'dotHorizon'  - Dot Horizon (Hero, 4-row undulating dot silhouette, seamless vertical fade)
 *   4. 'matteGrain'  - Matte Grain + Radial (Hero static, 0% idle CPU, seamless vertical fade)
 *   5. 'wavyDots'    - Nothing OS Wavy Dots (Hero, undulating dot grid w/ full overscan)
 *   6. 'heroDots'    - Nothing OS Hero Dots (Hero, radial breathing dot grid)
 *   7. 'rainRipple'  - Rain Ripple (Hero, dense 12px concentric ripples)
 *   8. 'ambient'     - Ambient Fade (Full-screen sparse binary 0/1; fontStyle + fontSize)
 *   9. 'edgeRain'    - Edge Rain (Full-screen slow binary 0/1; fontStyle + fontSize)
 *   0. 'off'         - Disabled (transparent canvas, RAF stopped)
 *
 * Performance:
 *   - Stops requestAnimationFrame completely for static themes ('off', 'matteGrain') and when paused.
 *   - Caps animated rendering to ~24 FPS (40ms frame interval) to prevent GPU & backdrop-filter contention.
 *   - Uses DPR 1 for soft gradient/grain themes and max 1.5 DPR for crisp themes.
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

  const MIN_FRAME_MS = 40; // ~24 FPS cap for smooth, low-overhead ambient motion

  function clamp(v, min, max) {
    return Math.min(max, Math.max(min, v));
  }

  function isStaticTheme(mode) {
    return mode === 'off' || mode === 'matteGrain';
  }

  function isSoftTheme(mode) {
    return mode === 'aurora' || mode === 'matteGrain' || mode === 'off';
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
    let frameTimer = 0;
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

    function applySmoothBottomFade(fadeStartY, fadeEndY) {
      const start = Math.max(0, Math.min(fadeStartY, height));
      const end = Math.max(start + 1, Math.min(fadeEndY, height));
      const prevComp = ctx.globalCompositeOperation;
      ctx.globalCompositeOperation = 'destination-in';
      const g = ctx.createLinearGradient(0, start, 0, end);
      g.addColorStop(0.0, 'rgba(0,0,0,1)');
      g.addColorStop(0.28, 'rgba(0,0,0,0.82)');
      g.addColorStop(0.55, 'rgba(0,0,0,0.44)');
      g.addColorStop(0.78, 'rgba(0,0,0,0.14)');
      g.addColorStop(0.92, 'rgba(0,0,0,0.03)');
      g.addColorStop(1.0, 'rgba(0,0,0,0)');
      ctx.fillStyle = g;
      ctx.fillRect(0, 0, width, height);
      ctx.globalCompositeOperation = prevComp;
    }

    function smoothstep(v) {
      const t = clamp(v, 0, 1);
      return t * t * (3 - 2 * t);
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
      const heroBottom = Math.min(height * 0.44, width >= 880 ? 340 : 260);
      ripples.push({
        x: width * (0.14 + Math.random() * 0.72),
        y: 28 + Math.random() * Math.max(40, heroBottom * 0.52),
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

    function desiredDpr() {
      return isSoftTheme(state.theme) ? 1 : Math.min(window.devicePixelRatio || 1, 1.5);
    }

    function resize() {
      if (destroyed) return;
      const rect = canvas.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) {
        width = 0;
        height = 0;
        return;
      }
      width = Math.max(1, Math.floor(rect.width));
      height = Math.max(1, Math.floor(rect.height));
      dpr = desiredDpr();
      canvas.width = Math.max(1, Math.floor(width * dpr));
      canvas.height = Math.max(1, Math.floor(height * dpr));
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      rebuildGrid();
      render(0);
      if (!state.paused && !isStaticTheme(state.theme) && !rafId && !frameTimer) {
        startLoop();
      }
    }

    function render(dt) {
      if (destroyed || width <= 0 || height <= 0) return;
      if (!state.paused && dt > 0) time += dt;
      ctx.clearRect(0, 0, width, height);

      const mode = state.theme;
      if (mode === 'off') return;

      const maxOpacity = clamp(Number(state.opacity) || 0.44, 0.1, 0.85);
      const activeScale = maxOpacity / 0.44;
      const pal = palette();
      const isDark = state.colorMode !== 'light';
      const isWide = width >= 880;
      const heroBottom = Math.min(height * 0.44, isWide ? 340 : 260);

      if (mode === 'aurora') {
        if (!isWide) {
          // Mobile: restore original rich vivid glow with gentle bottom fade
          const fadeEnd = Math.min(height, 440);
          const a1 = Math.min(0.42, (isDark ? 0.22 : 0.16) * activeScale);
          const a2 = Math.min(0.38, (isDark ? 0.18 : 0.14) * activeScale);

          const gx = width * (0.28 + Math.sin(time * 0.28) * 0.12);
          const gy = 88 + Math.cos(time * 0.22) * 18;
          const g1 = ctx.createRadialGradient(gx, gy, 0, gx, gy, width * 0.62);
          g1.addColorStop(0, 'rgba(' + pal.greenRgb + ',' + a1.toFixed(3) + ')');
          g1.addColorStop(1, 'rgba(' + pal.greenRgb + ',0)');
          ctx.fillStyle = g1;
          ctx.fillRect(0, 0, width, fadeEnd);

          const bx = width * (0.74 + Math.cos(time * 0.24) * 0.12);
          const by = 112 + Math.sin(time * 0.26) * 20;
          const g2 = ctx.createRadialGradient(bx, by, 0, bx, by, width * 0.58);
          g2.addColorStop(0, 'rgba(' + pal.blueRgb + ',' + a2.toFixed(3) + ')');
          g2.addColorStop(1, 'rgba(' + pal.blueRgb + ',0)');
          ctx.fillStyle = g2;
          ctx.fillRect(0, 0, width, fadeEnd);

          applySmoothBottomFade(240, fadeEnd);
          return;
        }

        // Desktop / Tablet: softer clamped glow with seamless vertical fade
        const fadeEnd = Math.min(height * 0.64, 540);
        const a1 = Math.min(0.24, (isDark ? 0.13 : 0.095) * activeScale);
        const a2 = Math.min(0.20, (isDark ? 0.10 : 0.08) * activeScale);
        const r1 = Math.min(width * 0.34, height * 0.48, 420);
        const r2 = Math.min(width * 0.32, height * 0.44, 380);

        const gx = width * (0.28 + Math.sin(time * 0.28) * 0.10);
        const gy = Math.min(110, fadeEnd * 0.24) + Math.cos(time * 0.22) * 14;
        const g1 = ctx.createRadialGradient(gx, gy, 0, gx, gy, r1);
        g1.addColorStop(0.0, 'rgba(' + pal.greenRgb + ',' + a1.toFixed(3) + ')');
        g1.addColorStop(0.34, 'rgba(' + pal.greenRgb + ',' + (a1 * 0.52).toFixed(3) + ')');
        g1.addColorStop(0.68, 'rgba(' + pal.greenRgb + ',' + (a1 * 0.14).toFixed(3) + ')');
        g1.addColorStop(1.0, 'rgba(' + pal.greenRgb + ',0)');
        ctx.fillStyle = g1;
        ctx.fillRect(0, 0, width, fadeEnd);

        const bx = width * (0.72 + Math.cos(time * 0.24) * 0.10);
        const by = Math.min(126, fadeEnd * 0.28) + Math.sin(time * 0.26) * 16;
        const g2 = ctx.createRadialGradient(bx, by, 0, bx, by, r2);
        g2.addColorStop(0.0, 'rgba(' + pal.blueRgb + ',' + a2.toFixed(3) + ')');
        g2.addColorStop(0.34, 'rgba(' + pal.blueRgb + ',' + (a2 * 0.52).toFixed(3) + ')');
        g2.addColorStop(0.68, 'rgba(' + pal.blueRgb + ',' + (a2 * 0.14).toFixed(3) + ')');
        g2.addColorStop(1.0, 'rgba(' + pal.blueRgb + ',0)');
        ctx.fillStyle = g2;
        ctx.fillRect(0, 0, width, fadeEnd);

        applySmoothBottomFade(fadeEnd * 0.14, fadeEnd);
        return;
      }

      if (mode === 'contour') {
        const lines = 6;
        const spanY = heroBottom * 0.76;
        ctx.lineWidth = 1.05;
        for (let l = 0; l < lines; l++) {
          const baseY = 26 + (l / Math.max(1, lines - 1)) * spanY;
          const vWeight = Math.pow(1 - l / lines, 1.45);
          const alpha = Math.min(0.55, (0.09 + vWeight * 0.24) * activeScale);
          ctx.strokeStyle = glyphColor(alpha);
          ctx.beginPath();
          for (let x = -8; x <= width + 8; x += 8) {
            const nx = x / Math.max(1, width);
            const wave = Math.sin(nx * 5.2 + time * 0.42 + l * 0.72) * 13
                       + Math.cos(nx * 2.8 - time * 0.28 + l * 0.45) * 8;
            const y = baseY + wave;
            if (x === -8) ctx.moveTo(x, y);
            else ctx.lineTo(x, y);
          }
          ctx.stroke();
        }
        applySmoothBottomFade(heroBottom * 0.38, heroBottom + 16);
        return;
      }

      if (mode === 'dotHorizon') {
        const step = 18;
        const nCols = Math.ceil(width / step) + 2;
        const startX = (width - (nCols - 1) * step) * 0.5;
        const rowWeights = [1.0, 0.64, 0.34, 0.14];
        const rowGap = Math.max(22, Math.min(30, heroBottom * 0.11));
        const topBase = Math.max(58, heroBottom * 0.24);
        for (let r = 0; r < 4; r++) {
          const baseY = topBase + r * rowGap;
          const rowAlpha = rowWeights[r] * 0.38 * activeScale;
          for (let c = -3; c <= nCols + 2; c++) {
            const x = startX + c * step;
            const wave = Math.sin(c * 0.34 - time * 0.9 + r * 0.55) * 11
                       + Math.cos(c * 0.16 + time * 0.45) * 5.5;
            const y = baseY + wave;
            const crest = (wave + 16.5) / 33;
            const rad = 0.95 + crest * 1.05;
            const alpha = Math.min(0.75, rowAlpha * (0.45 + 0.55 * crest));
            if (alpha < 0.018) continue;
            ctx.fillStyle = glyphColor(alpha);
            ctx.beginPath();
            ctx.arc(x, y, rad, 0, Math.PI * 2);
            ctx.fill();
          }
        }
        applySmoothBottomFade(heroBottom * 0.32, heroBottom);
        return;
      }

      if (mode === 'matteGrain') {
        if (!isWide) {
          // Mobile: restore original rich matte grain with gentle bottom fade
          const fadeEnd = Math.min(height, 360);
          const peak = Math.min(0.24, (isDark ? 0.11 : 0.06) * activeScale);
          const grad = ctx.createRadialGradient(width * 0.85, 24, 0, width * 0.85, 24, width * 0.85);
          grad.addColorStop(0, 'rgba(' + pal.glyphRgb + ',' + peak.toFixed(3) + ')');
          grad.addColorStop(1, 'rgba(' + pal.glyphRgb + ',0)');
          ctx.fillStyle = grad;
          ctx.fillRect(0, 0, width, fadeEnd);

          const grainH = Math.min(height * 0.36, 260);
          const count = 260;
          const baseDotAlpha = Math.min(0.35, 0.16 * activeScale);
          for (let i = 0; i < count; i++) {
            const s1 = Math.sin(i * 12.9898) * 43758.5453;
            const s2 = Math.sin(i * 78.233) * 24634.6345;
            const rx = (s1 - Math.floor(s1)) * width;
            const ry = (s2 - Math.floor(s2)) * grainH;
            const tail = 1 - Math.max(0, (ry - grainH * 0.55) / Math.max(1, grainH * 0.45));
            ctx.fillStyle = glyphColor(baseDotAlpha * tail);
            ctx.fillRect(rx, ry, 1.2, 1.2);
          }

          applySmoothBottomFade(200, fadeEnd);
          return;
        }

        // Desktop / Tablet: subtle clamped matte grain with seamless vertical fade
        const fadeEnd = Math.min(height * 0.54, 440);
        const r = Math.min(width * 0.36, height * 0.46, 400);
        const peak = Math.min(0.12, (isDark ? 0.06 : 0.034) * activeScale);
        const grad = ctx.createRadialGradient(width * 0.82, 24, 0, width * 0.82, 24, r);
        grad.addColorStop(0.0, 'rgba(' + pal.glyphRgb + ',' + peak.toFixed(3) + ')');
        grad.addColorStop(0.36, 'rgba(' + pal.glyphRgb + ',' + (peak * 0.48).toFixed(3) + ')');
        grad.addColorStop(0.72, 'rgba(' + pal.glyphRgb + ',' + (peak * 0.12).toFixed(3) + ')');
        grad.addColorStop(1.0, 'rgba(' + pal.glyphRgb + ',0)');
        ctx.fillStyle = grad;
        ctx.fillRect(0, 0, width, fadeEnd);

        const grainH = Math.min(height * 0.44, 340);
        const count = 260;
        const baseDotAlpha = Math.min(0.22, (isDark ? 0.12 : 0.085) * activeScale);
        for (let i = 0; i < count; i++) {
          const s1 = Math.sin(i * 12.9898) * 43758.5453;
          const s2 = Math.sin(i * 78.233) * 24634.6345;
          const rx = (s1 - Math.floor(s1)) * width;
          const ry = (s2 - Math.floor(s2)) * grainH;
          const v = 1 - ry / Math.max(1, grainH);
          const a = baseDotAlpha * v * v;
          if (a < 0.01) continue;
          ctx.fillStyle = glyphColor(a);
          ctx.fillRect(rx, ry, 1.2, 1.2);
        }

        applySmoothBottomFade(fadeEnd * 0.14, fadeEnd);
        return;
      }

      if (mode === 'wavyDots') {
        const step = 22;
        const nCols = Math.ceil(width / step) + 1;
        const nRows = Math.ceil(heroBottom / step) + 1;
        const startX = (width - (nCols - 1) * step) * 0.5;
        const startY = 4;
        const baseAlpha = isDark ? 0.13 : 0.11;

        for (let r = -4; r <= nRows + 1; r++) {
          const baseY = startY + r * step;
          if (baseY > heroBottom) continue;
          const ss = smoothstep(1 - Math.max(0, baseY) / heroBottom);
          const vCurve = Math.pow(ss, 1.35);

          for (let c = -4; c <= nCols + 3; c++) {
            const x = startX + c * step;
            const wave = Math.sin(c * 0.42 - time * 1.15 + r * 0.32);
            const crest = wave * 0.5 + 0.5;
            const y = baseY + wave * 4.5 * ss;
            if (y < -step || y > heroBottom) continue;

            const intensity = Math.pow(crest, 2.2);
            const alpha = Math.min(0.8, (baseAlpha + intensity * 0.34) * vCurve * activeScale);
            if (alpha < 0.015) continue;
            const rad = 1.0 + intensity * 0.9;

            ctx.fillStyle = glyphColor(alpha);
            ctx.beginPath();
            ctx.arc(x, y, rad, 0, Math.PI * 2);
            ctx.fill();
          }
        }
        applySmoothBottomFade(heroBottom * 0.38, heroBottom + 16);
        return;
      }

      if (mode === 'heroDots') {
        const step = 22;
        const nCols = Math.ceil(width / step) + 1;
        const nRows = Math.ceil(heroBottom / step) + 1;
        const startX = (width - (nCols - 1) * step) * 0.5;
        const startY = 8;
        const baseAlpha = isDark ? 0.13 : 0.11;

        for (let r = -2; r <= nRows; r++) {
          const y = startY + r * step;
          if (y > heroBottom) continue;
          const ss = smoothstep(1 - Math.max(0, y) / heroBottom);
          const vCurve = Math.pow(ss, 1.35);

          for (let c = -2; c <= nCols + 1; c++) {
            const x = startX + c * step;
            const nx = x / Math.max(1, width) - 0.5;
            const ny = y / Math.max(1, heroBottom) - 0.35;
            const dist = Math.hypot(nx * 1.15, ny * 0.95);
            const wave = Math.sin(dist * 6.5 - time * 0.85) * 0.5 + 0.5;
            const breath = Math.sin(c * 0.32 + r * 0.24 + time * 0.42) * 0.5 + 0.5;
            const intensity = Math.pow(wave * 0.65 + breath * 0.35, 2.8);

            const alpha = Math.min(0.8, (baseAlpha + intensity * 0.36) * vCurve * activeScale);
            if (alpha < 0.015) continue;
            const rad = 1.0 + intensity * 0.95;

            ctx.fillStyle = glyphColor(alpha);
            ctx.beginPath();
            ctx.arc(x, y, rad, 0, Math.PI * 2);
            ctx.fill();
          }
        }
        applySmoothBottomFade(heroBottom * 0.38, heroBottom + 16);
        return;
      }

      if (mode === 'rainRipple') {
        const step = 12;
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
          const ss = smoothstep(1 - y / heroBottom);
          const vCurve = Math.pow(ss, 1.35);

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
            const alpha = clamp(shade * vCurve * activeScale, 0.012, 0.85);
            if (alpha < 0.018) continue;

            ctx.fillStyle = glyphColor(alpha);
            ctx.beginPath();
            ctx.arc(x, y, rad, 0, Math.PI * 2);
            ctx.fill();
          }
        }
        applySmoothBottomFade(heroBottom * 0.38, heroBottom + 16);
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

    function stopLoop() {
      if (frameTimer) {
        clearTimeout(frameTimer);
        frameTimer = 0;
      }
      if (rafId) {
        cancelAnimationFrame(rafId);
        rafId = 0;
      }
    }

    function scheduleNextFrame(waitMs) {
      if (destroyed || state.paused || isStaticTheme(state.theme)) return;
      if (waitMs > 1) {
        frameTimer = setTimeout(() => {
          frameTimer = 0;
          if (destroyed || state.paused || isStaticTheme(state.theme)) return;
          rafId = requestAnimationFrame(loop);
        }, waitMs);
      } else {
        rafId = requestAnimationFrame(loop);
      }
    }

    function startLoop() {
      if (destroyed || state.paused || isStaticTheme(state.theme)) return;
      if (rafId || frameTimer) return;
      if (width <= 0 || height <= 0) {
        resize();
        if (width <= 0 || height <= 0) return;
      }
      lastFrame = performance.now();
      rafId = requestAnimationFrame(loop);
    }

    function loop(now) {
      rafId = 0;
      if (destroyed || state.paused || isStaticTheme(state.theme)) return;
      if (width <= 0 || height <= 0) return;
      const elapsed = now - lastFrame;
      if (elapsed < MIN_FRAME_MS) {
        scheduleNextFrame(Math.max(1, Math.ceil(MIN_FRAME_MS - elapsed)));
        return;
      }
      const dt = Math.min(0.08, elapsed / 1000);
      lastFrame = now;
      render(dt);
      scheduleNextFrame(MIN_FRAME_MS);
    }

    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => resize()) : null;
    if (ro) ro.observe(canvas);
    window.addEventListener('resize', resize);

    resize();
    startLoop();

    return {
      THEMES,
      setOptions(next) {
        const prevFontSize = state.fontSize;
        const prevTheme = state.theme;
        const prevSoft = isSoftTheme(prevTheme);
        Object.assign(state, next || {});
        const nextSoft = isSoftTheme(state.theme);
        if (next && next.fontSize !== undefined && next.fontSize !== prevFontSize) {
          rebuildGrid();
        }
        if (prevSoft !== nextSoft) {
          resize();
        } else {
          render(0);
        }
        if (state.paused || isStaticTheme(state.theme)) {
          stopLoop();
        } else {
          startLoop();
        }
      },
      pause() {
        state.paused = true;
        stopLoop();
      },
      resume() {
        state.paused = false;
        if (width <= 0 || height <= 0) {
          resize();
          if (width <= 0 || height <= 0) return;
        }
        if (isStaticTheme(state.theme)) {
          render(0);
          stopLoop();
        } else {
          startLoop();
        }
      },
      destroy() {
        destroyed = true;
        stopLoop();
        if (ro) ro.disconnect();
        window.removeEventListener('resize', resize);
      }
    };
  }

  return { THEMES, mount };
});
