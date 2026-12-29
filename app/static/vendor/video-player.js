/**
 * MyServer Web Video Player (Fase 3.3 – 3.6 Full Feature)
 * - 3.3: Core controls, playlist, anti-flash seekbar, Loop, Speed, PiP, Fullscreen, DB resume.
 * - 3.4: Touch gestures (double-tap seek HUD, long-press 2x boost), keyboard shortcuts, scroll lock & back-stack.
 * - 3.5: Unified My-Server Subtitle Bottom Sheet (embedded, sidecar, local upload, 4 sizes, 3 styles, auto-lang).
 * - 3.6: Probe, Smart Hybrid ffmpeg streaming (remux/transcode_audio/transcode + auto-fallback), Audio Track Sheet.
 * Exposes `window.VideoPlayerUI = { open, close, isOpen, handleBack }`.
 */
(function () {
  'use strict';

  var SPEED_OPTIONS = [0.5, 0.75, 1, 1.25, 1.5, 1.75, 2];
  var LOOP_PREF_KEY = 'myserver_web_video_loop';
  var SUB_ENABLED_KEY = 'myserver_web_video_sub_enabled';
  var SUB_LANG_KEY = 'myserver_web_video_sub_lang';
  var SUB_SIZE_KEY = 'myserver_web_video_sub_size';
  var SUB_STYLE_KEY = 'myserver_web_video_sub_style';
  var AUTO_HIDE_MS = 3500;
  var PROGRESS_SAVE_INTERVAL_MS = 8000;
  var SUB_SIZE_LABELS = ['Small', 'Medium', 'Large', 'XL'];
  var SUB_STYLE_LABELS = ['Outline', 'Dark Box', 'Shadow'];

  var ICONS = {
    back: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 18l-6-6 6-6"/></svg>',
    close: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M18 6L6 18M6 6l12 12"/></svg>',
    subtitle: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="5" width="20" height="14" rx="2"/><path d="M7 15h4M15 15h2M7 11h2M13 11h4"/></svg>',
    audio: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>',
    more: '<svg viewBox="0 0 24 24" fill="currentColor"><circle cx="12" cy="5" r="2"/><circle cx="12" cy="12" r="2"/><circle cx="12" cy="19" r="2"/></svg>',
    prev: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M6 6h2v12H6zm3.5 6l8.5 6V6z"/></svg>',
    next: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M6 18l8.5-6L6 6v12zM16 6v12h2V6h-2z"/></svg>',
    play: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>',
    pause: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M6 19h4V5H6v14zm8-14v14h4V5h-4z"/></svg>',
    fullscreen: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M8 3H5a2 2 0 0 0-2 2v3m18 0V5a2 2 0 0 0-2-2h-3m0 18h3a2 2 0 0 0 2-2v-3M3 16v3a2 2 0 0 0 2 2h3"/></svg>',
    pip: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="4" width="20" height="16" rx="2"/><rect x="12" y="12" width="7" height="5" rx="1" fill="currentColor"/></svg>',
    loop: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 2l4 4-4 4"/><path d="M3 11v-1a4 4 0 0 1 4-4h14"/><path d="M7 22l-4-4 4-4"/><path d="M21 13v1a4 4 0 0 1-4 4H3"/></svg>',
    desktop: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/></svg>',
    speed: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 14l4-4"/><path d="M3.34 19a10 10 0 1 1 17.32 0"/></svg>',
    info: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M12 16v-4M12 8h.01"/></svg>',
    download: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>',
    share: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><line x1="8.59" y1="13.51" x2="15.42" y2="17.49"/><line x1="15.41" y1="6.51" x2="8.59" y2="10.49"/></svg>',
    trash: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6m3 0V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2"/></svg>'
  };

  var state = {
    mounted: false,
    open: false,
    inlineMode: false,
    inlineHostEl: null,
    inlineCallbacks: null,
    loadSeq: 0,
    playlist: [],
    currentIndex: 0,
    controlsVisible: true,
    moreMenuOpen: false,
    activeSheet: '', // '' | 'subtitle' | 'audio'
    sheetRafId: 0,
    isScrubbing: false,
    seekGuardUntilMs: 0,
    seekTargetSec: -1,
    loopEnabled: false,
    playbackRate: 1,
    isSpeedBoost: false,
    speedBeforeBoost: 1,
    subEnabled: true,
    preferredSubLang: '',
    subSizeIdx: 1,
    subStyleIdx: 0,
    subtitleTracks: [],
    activeSubIdx: -1,
    activeSubBlobUrl: '',
    probeInfo: null,
    audioTracks: [],
    activeAudioIdx: 0,
    streamMode: 'direct',
    hybridOffsetSec: 0,
    hybridFallbackTried: false,
    directFallbackTried: false,
    authFallbackTried: false,
    lastStreamUrl: '',
    diagAbortCtrl: null,
    knownDurationSec: 0,
    hideTimer: null,
    hudTimer: null,
    seekHudTimer: null,
    saveTimer: null,
    lastSavedSec: -1,
    singleTapTimer: null,
    lastTapTs: 0,
    lastTapSide: '',
    cumSeekDelta: 0,
    lastSeekDir: 0,
    waveRafId: 0,
    waveLastTs: 0,
    waveAmp: 0,
    wavePhase: 0,
    waveCssW: 0,
    waveResizeObs: null,
    seekProgressFrac: 0,
    els: {}
  };

  function readBoolPref(key, fallback) {
    try {
      var v = localStorage.getItem(key);
      if (v === null) return fallback;
      return v === '1';
    } catch (_) {
      return fallback;
    }
  }

  function readIntPref(key, fallback, minVal, maxVal) {
    try {
      var raw = localStorage.getItem(key);
      if (raw === null) return fallback;
      var n = parseInt(raw, 10);
      if (isNaN(n)) return fallback;
      return Math.max(minVal, Math.min(maxVal, n));
    } catch (_) {
      return fallback;
    }
  }

  function readStrPref(key) {
    try { return String(localStorage.getItem(key) || '').trim().toLowerCase(); } catch (_) { return ''; }
  }

  function writePref(key, val) {
    try { localStorage.setItem(key, String(val)); } catch (_) {}
  }

  function escapeHtml(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function formatTime(sec) {
    var total = Math.max(0, Math.floor(Number(sec) || 0));
    var h = Math.floor(total / 3600);
    var m = Math.floor((total % 3600) / 60);
    var s = total % 60;
    var mm = m < 10 ? '0' + m : '' + m;
    var ss = s < 10 ? '0' + s : '' + s;
    return h > 0 ? h + ':' + mm + ':' + ss : mm + ':' + ss;
  }

  function getBackendOrigin() {
    try {
      if (typeof backendOrigin !== 'undefined' && backendOrigin) return String(backendOrigin).replace(/\/+$/, '');
    } catch (_) {}
    return window.location.origin;
  }

  function getAuthToken() {
    try {
      if (typeof authToken !== 'undefined' && authToken) return String(authToken);
    } catch (_) {}
    return '';
  }

  function doAuthFetch(url, opts) {
    if (typeof authFetch === 'function') return authFetch(url, opts);
    var hdrs = Object.assign({}, (opts && opts.headers) || {});
    var tok = getAuthToken();
    if (tok && !hdrs.Authorization) hdrs.Authorization = 'Bearer ' + tok;
    return fetch(url, Object.assign({}, opts || {}, { headers: hdrs }));
  }

  function checkIsDesktop() {
    try {
      if (typeof isNativeDesktopApp === 'function') return Boolean(isNativeDesktopApp());
    } catch (_) {}
    return Boolean(
      window.MyServerDesktopBridge &&
      typeof window.MyServerDesktopBridge.isNativeTauri === 'function' &&
      window.MyServerDesktopBridge.isNativeTauri()
    );
  }

  function notifyScrollLock() {
    try {
      if (typeof syncOverlayScrollLock === 'function') syncOverlayScrollLock();
    } catch (_) {}
  }

  function getActiveItem() {
    return state.playlist[state.currentIndex] || null;
  }

  function isHybridMode() {
    return state.streamMode !== 'direct';
  }

  function pauseOtherMedia() {
    try {
      if (window.MusicPlayerUI && typeof window.MusicPlayerUI.onNativeMediaAction === 'function') {
        window.MusicPlayerUI.onNativeMediaAction('pause');
      }
    } catch (_) {}
    try {
      document.querySelectorAll('audio').forEach(function (a) {
        if (a && !a.paused) a.pause();
      });
    } catch (_) {}
  }

  function getEffectiveDuration() {
    var v = state.els.video;
    var vd = (v && isFinite(v.duration) && v.duration > 0) ? Number(v.duration) : 0;
    return Math.max(state.knownDurationSec || 0, vd);
  }

  function getEffectiveCurrentTime() {
    var v = state.els.video;
    var vc = (v && isFinite(v.currentTime)) ? Number(v.currentTime) : 0;
    return isHybridMode() ? (state.hybridOffsetSec + vc) : vc;
  }

  function showHud(msg, durationMs) {
    if (!state.els.hud) return;
    if (state.hudTimer) clearTimeout(state.hudTimer);
    state.els.hud.textContent = String(msg || '');
    state.els.hud.classList.add('is-visible');
    state.hudTimer = setTimeout(function () {
      if (state.els.hud) state.els.hud.classList.remove('is-visible');
    }, durationMs || 1400);
  }

  function showSeekHud(deltaSec) {
    if (!state.els.seekHud) return;
    if (state.seekHudTimer) clearTimeout(state.seekHudTimer);
    var isRight = deltaSec >= 0;
    state.els.seekHud.classList.toggle('is-right', isRight);
    state.els.seekHud.classList.toggle('is-left', !isRight);
    state.els.seekHud.textContent = (isRight ? '+' : '') + Math.round(deltaSec) + 's';
    state.els.seekHud.classList.add('is-visible');
    state.seekHudTimer = setTimeout(function () {
      if (state.els.seekHud) state.els.seekHud.classList.remove('is-visible');
      state.cumSeekDelta = 0;
      state.lastSeekDir = 0;
    }, 900);
  }

  function setLoading(flag) {
    if (state.els.overlay) state.els.overlay.classList.toggle('is-loading', Boolean(flag));
  }

  function isReducedMotion() {
    try {
      return Boolean(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    } catch (_) {
      return false;
    }
  }

  function stopWaveLoop() {
    if (state.waveRafId) {
      cancelAnimationFrame(state.waveRafId);
      state.waveRafId = 0;
    }
    state.waveLastTs = 0;
  }

  function ensureWaveResizeObserver(canvas) {
    if (!canvas || state.waveResizeObs) return;
    if (typeof ResizeObserver !== 'undefined') {
      try {
        state.waveResizeObs = new ResizeObserver(function (entries) {
          var ent = entries && entries[0];
          var w = (ent && ent.contentRect && ent.contentRect.width) ? ent.contentRect.width : 0;
          if (w > 1) {
            state.waveCssW = w;
            if (state.open && state.controlsVisible && !document.hidden) {
              drawWavySeekFrame(performance.now());
            }
          }
        });
        state.waveResizeObs.observe(canvas);
      } catch (_) {}
    }
  }

  function drawWavySeekFrame(ts) {
    state.waveRafId = 0;
    var canvas = state.els.seekCanvas;
    if (!canvas || !state.open) {
      stopWaveLoop();
      return;
    }
    var ctx = canvas.getContext('2d');
    if (!ctx) return;
    ensureWaveResizeObserver(canvas);

    var dt = state.waveLastTs ? Math.min(0.05, Math.max(0, (ts - state.waveLastTs) / 1000)) : 0.016;
    state.waveLastTs = ts;

    var r = canvas.getBoundingClientRect ? canvas.getBoundingClientRect() : null;
    if (r && r.width > 1) state.waveCssW = r.width;
    var cssW = Math.max(1, state.waveCssW || (canvas.parentElement ? canvas.parentElement.clientWidth : 240));
    var cssH = 36;
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    var cw = Math.max(1, Math.round(cssW * dpr));
    var ch = Math.max(1, Math.round(cssH * dpr));
    if (canvas.width !== cw || canvas.height !== ch) {
      canvas.width = cw;
      canvas.height = ch;
    }

    var v = state.els.video;
    var isPlaying = Boolean(v && !v.paused && !v.ended && state.open);
    var reduced = isReducedMotion();
    var targetAmp = (isPlaying && !state.isScrubbing && !reduced) ? 1 : 0;
    state.waveAmp += (targetAmp - state.waveAmp) * Math.min(1, dt * 8.5);
    if (Math.abs(targetAmp - state.waveAmp) < 0.008) state.waveAmp = targetAmp;
    if (isPlaying && !state.isScrubbing && !reduced) state.wavePhase += dt * 5.2;

    var f = Math.max(0, Math.min(1, Number(state.seekProgressFrac) || 0));
    var cy = ch / 2;
    var dotR = (state.isScrubbing ? 8.5 : 7) * dpr;
    var dotPad = 8.5 * dpr;
    var dotTx = dotPad + f * Math.max(0, cw - dotPad * 2);

    ctx.clearRect(0, 0, cw, ch);
    if (dotTx < cw - dotPad) {
      ctx.beginPath();
      ctx.moveTo(dotTx, cy);
      ctx.lineTo(cw - dotPad, cy);
      ctx.strokeStyle = 'rgba(244, 246, 248, 0.24)';
      ctx.lineWidth = 4 * dpr;
      ctx.lineCap = 'round';
      ctx.stroke();
    }
    if (dotTx > dotPad) {
      ctx.beginPath();
      var dotAmpPx = state.waveAmp * 3.5 * dpr;
      for (var dx = dotPad; dx <= dotTx; dx += 2 * dpr) {
        var dy = cy + Math.sin(dx * (Math.PI * 2 / (28 * dpr)) - state.wavePhase) * dotAmpPx;
        if (dx === dotPad) ctx.moveTo(dx, dy);
        else ctx.lineTo(dx, dy);
      }
      ctx.strokeStyle = '#A6D957';
      ctx.lineWidth = 4 * dpr;
      ctx.lineCap = 'round';
      ctx.stroke();
    }
    ctx.beginPath();
    ctx.arc(dotTx, cy, dotR, 0, Math.PI * 2);
    ctx.fillStyle = '#A6D957';
    ctx.fill();
    ctx.lineWidth = 1.5 * dpr;
    ctx.strokeStyle = '#111D04';
    ctx.stroke();

    if (state.open && state.controlsVisible && !document.hidden && ((isPlaying && !state.isScrubbing && !reduced) || Math.abs(targetAmp - state.waveAmp) >= 0.008)) {
      state.waveRafId = requestAnimationFrame(drawWavySeekFrame);
    } else {
      state.waveLastTs = 0;
    }
  }

  function kickWaveDraw() {
    if (!state.open || !state.els.seekCanvas) return;
    if (state.waveRafId) return;
    drawWavySeekFrame(performance.now());
  }

  function resetInlineControlsDragStyle() {
    if (!state.els.overlay) return;
    var ctrl = state.els.overlay.querySelector('.vp-controls');
    if (ctrl) {
      ctrl.style.transition = '';
      ctrl.style.opacity = '';
    }
    if (state.els.video) {
      state.els.video.style.transition = '';
      state.els.video.style.transform = '';
      state.els.video.style.opacity = '';
    }
    if (state.els.overlay && !state.inlineMode) {
      state.els.overlay.style.transition = '';
      state.els.overlay.style.backgroundColor = '';
    }
  }

  function setControlsVisible(visible) {
    state.controlsVisible = Boolean(visible);
    if (!state.els.overlay) return;
    resetInlineControlsDragStyle();
    state.els.overlay.classList.toggle('vp-controls-hidden', !state.controlsVisible);
    if (!state.controlsVisible) {
      setMoreMenuOpen(false);
      stopWaveLoop();
    } else {
      kickWaveDraw();
    }
  }

  function scheduleAutoHide() {
    if (state.hideTimer) clearTimeout(state.hideTimer);
    state.hideTimer = setTimeout(function () {
      var v = state.els.video;
      if (state.open && v && !v.paused && !state.isScrubbing && !state.moreMenuOpen && !state.activeSheet) {
        setControlsVisible(false);
      }
    }, AUTO_HIDE_MS);
  }

  function setMoreMenuOpen(flag) {
    state.moreMenuOpen = Boolean(flag);
    if (state.els.moreMenu) state.els.moreMenu.classList.toggle('is-open', state.moreMenuOpen);
    if (state.moreMenuOpen) {
      if (state.hideTimer) clearTimeout(state.hideTimer);
    } else {
      scheduleAutoHide();
    }
  }

  function applySubtitleAppearanceClasses() {
    var root = state.els.overlay;
    if (!root) return;
    for (var i = 0; i < 4; i++) root.classList.toggle('vp-sub-size-' + i, i === state.subSizeIdx);
    for (var j = 0; j < 3; j++) root.classList.toggle('vp-sub-style-' + j, j === state.subStyleIdx);
  }

  function openSheet(name) {
    if (state.sheetRafId) {
      cancelAnimationFrame(state.sheetRafId);
      state.sheetRafId = 0;
    }
    setMoreMenuOpen(false);
    if (state.hideTimer) clearTimeout(state.hideTimer);
    state.activeSheet = name || '';
    if (state.els.subSheet) state.els.subSheet.classList.remove('is-open');
    if (state.els.audioSheet) state.els.audioSheet.classList.remove('is-open');
    if (name === 'subtitle') renderSubtitleSheet();
    if (name === 'audio') renderAudioSheet();
    var targetSheet = name === 'subtitle' ? state.els.subSheet : (name === 'audio' ? state.els.audioSheet : null);
    if (!targetSheet) return;
    state.els.sheetBackdrop.classList.add('is-open');
    state.sheetRafId = requestAnimationFrame(function () {
      state.sheetRafId = requestAnimationFrame(function () {
        state.sheetRafId = 0;
        if (state.activeSheet === name) targetSheet.classList.add('is-open');
      });
    });
  }

  function closeSheets() {
    if (state.sheetRafId) {
      cancelAnimationFrame(state.sheetRafId);
      state.sheetRafId = 0;
    }
    state.activeSheet = '';
    if (state.els.sheetBackdrop) state.els.sheetBackdrop.classList.remove('is-open');
    if (state.els.subSheet) state.els.subSheet.classList.remove('is-open');
    if (state.els.audioSheet) state.els.audioSheet.classList.remove('is-open');
    scheduleAutoHide();
  }

  function syncPlayPauseUi() {
    var v = state.els.video;
    if (!state.els.playBtn || !v) return;
    state.els.playBtn.innerHTML = v.paused ? ICONS.play : ICONS.pause;
    state.els.playBtn.setAttribute('aria-label', v.paused ? 'Play' : 'Pause');
  }

  function syncLoopUi() {
    if (state.els.loopLabel) state.els.loopLabel.textContent = state.loopEnabled ? 'Loop Play: On' : 'Loop Play: Off';
    if (state.els.video) state.els.video.loop = state.loopEnabled;
  }

  function syncSpeedUi() {
    var r = state.playbackRate;
    if (state.els.speedLabel) state.els.speedLabel.textContent = 'Speed (' + r + 'x)';
    if (state.els.speedRow) {
      state.els.speedRow.querySelectorAll('.vp-speed-chip').forEach(function (c) {
        c.classList.toggle('is-active', Number(c.dataset.rate) === r);
      });
    }
    if (state.els.video && !state.isSpeedBoost) state.els.video.playbackRate = r;
  }

  function syncSubtitleBtnUi() {
    if (!state.els.subBtn) return;
    var active = state.subEnabled && state.activeSubIdx >= 0;
    state.els.subBtn.classList.toggle('is-active', active);
    if (state.els.subMenuLabel) {
      var cur = active ? state.subtitleTracks[state.activeSubIdx] : null;
      state.els.subMenuLabel.textContent = active && cur ? 'Subtitles: ' + (cur.language && cur.language !== 'und' ? cur.language.toUpperCase() : 'On') : 'Subtitles: Off';
    }
  }

  function syncAudioMenuUi() {
    if (!state.els.audioMenuLabel) return;
    var tr = state.audioTracks[state.activeAudioIdx];
    if (tr) {
      var lbl = tr.title || (tr.language && tr.language !== 'und' ? tr.language.toUpperCase() : 'Track ' + (tr.audio_index + 1));
      state.els.audioMenuLabel.textContent = 'Audio: ' + lbl;
    } else {
      state.els.audioMenuLabel.textContent = 'Audio Track';
    }
  }

  function updateProgressUi() {
    var v = state.els.video;
    if (!v || !state.els.seek || state.isScrubbing) return;
    var dur = getEffectiveDuration();
    var cur = getEffectiveCurrentTime();
    if (Date.now() < state.seekGuardUntilMs && state.seekTargetSec >= 0) {
      if (Math.abs(cur - state.seekTargetSec) < 2.2) {
        state.seekGuardUntilMs = 0;
        state.seekTargetSec = -1;
      } else {
        cur = state.seekTargetSec;
      }
    }
    if (state.els.elapsed) state.els.elapsed.textContent = formatTime(cur);
    if (state.els.duration) state.els.duration.textContent = dur > 0 ? formatTime(dur) : '00:00';
    var pct = dur > 0 ? Math.max(0, Math.min(100, (cur / dur) * 100)) : 0;
    state.seekProgressFrac = pct / 100;
    state.els.seek.value = String(Math.round(pct * 10));
    state.els.seek.style.setProperty('--vp-progress', pct.toFixed(2) + '%');
    kickWaveDraw();
  }

  function revokeSubBlob() {
    if (state.activeSubBlobUrl) {
      try { URL.revokeObjectURL(state.activeSubBlobUrl); } catch (_) {}
      state.activeSubBlobUrl = '';
    }
  }

  function clearVideoTracks() {
    var v = state.els.video;
    if (v) v.querySelectorAll('track').forEach(function (t) { t.remove(); });
    revokeSubBlob();
  }

  function convertSrtToVttClient(raw) {
    var text = String(raw || '').replace(/^\uFEFF/, '').replace(/\r\n/g, '\n').replace(/\r/g, '\n');
    text = text.replace(/(\d{1,2}:\d{2}:\d{2}),(\d{3})(\s*-->\s*)(\d{1,2}:\d{2}:\d{2}),(\d{3})/g, '$1.$2$3$4.$5');
    text = text.replace(/(^|\n)(\d{2}):(\d{2}),(\d{3})(\s*-->\s*)(\d{2}):(\d{2}),(\d{3})/g, '$100:$2:$3.$4$500:$6:$7.$8');
    if (text.trimStart().indexOf('WEBVTT') !== 0) text = 'WEBVTT\n\n' + text.trimStart();
    return text;
  }

  function attachVttTextToVideo(vttText, label, lang) {
    if (!state.els.video) return;
    clearVideoTracks();
    var blob = new Blob([vttText], { type: 'text/vtt;charset=utf-8' });
    var blobUrl = URL.createObjectURL(blob);
    state.activeSubBlobUrl = blobUrl;
    var trackEl = document.createElement('track');
    trackEl.kind = 'subtitles';
    trackEl.label = label || 'Subtitle';
    trackEl.srclang = (lang && lang !== 'und') ? lang : 'en';
    trackEl.src = blobUrl;
    trackEl.default = true;
    state.els.video.appendChild(trackEl);
    if (trackEl.track) trackEl.track.mode = 'showing';
  }

  function applySubtitleTrack(idx, silent) {
    clearVideoTracks();
    state.activeSubIdx = idx;
    syncSubtitleBtnUi();
    if (!state.subEnabled || idx < 0 || idx >= state.subtitleTracks.length) {
      if (state.activeSheet === 'subtitle') renderSubtitleSheet();
      if (!silent) showHud('Subtitles: Off');
      return;
    }
    var item = getActiveItem();
    var tr = state.subtitleTracks[idx];
    if (!item || !tr) return;
    if (tr.language && tr.language !== 'und') {
      state.preferredSubLang = String(tr.language).toLowerCase();
      writePref(SUB_LANG_KEY, state.preferredSubLang);
    }
    if (tr.source === 'local' && tr.vttText) {
      attachVttTextToVideo(tr.vttText, tr.label, tr.language);
      syncSubtitleBtnUi();
      if (state.activeSheet === 'subtitle') renderSubtitleSheet();
      if (!silent) showHud('Subtitle: ' + (tr.label || 'Local'));
      return;
    }
    var seq = state.loadSeq;
    var origin = getBackendOrigin();
    var vttUrl = '';
    if (tr.source === 'sidecar' && tr.relative_path) {
      vttUrl = origin + '/api/v1/video/subtitle/vtt?subtitle_path=' + encodeURIComponent(tr.relative_path);
    } else if (tr.source === 'embedded' && tr.sub_index != null) {
      vttUrl = origin + '/api/v1/video/subtitle/vtt?path=' + encodeURIComponent(item.relative_path) + '&track_index=' + encodeURIComponent(tr.sub_index);
    } else {
      return;
    }
    doAuthFetch(vttUrl)
      .then(function (res) {
        if (!res.ok) throw new Error('vtt_http_' + res.status);
        return res.text();
      })
      .then(function (vttText) {
        if (seq !== state.loadSeq || !state.els.video) return;
        attachVttTextToVideo(vttText, tr.label, tr.language);
        syncSubtitleBtnUi();
        if (state.activeSheet === 'subtitle') renderSubtitleSheet();
        if (!silent) showHud('Subtitle: ' + (tr.label || tr.language || 'On'));
      })
      .catch(function () {
        if (!silent) showHud('Failed to load subtitle');
      });
  }

  function pickPreferredSubtitleIndex(tracks) {
    if (!Array.isArray(tracks) || !tracks.length) return -1;
    var usable = [];
    for (var i = 0; i < tracks.length; i++) {
      if (!tracks[i].is_bitmap) usable.push(i);
    }
    if (!usable.length) return -1;
    var matchLang = function (codes) {
      for (var j = 0; j < usable.length; j++) {
        var idx = usable[j];
        var lang = String(tracks[idx].language || '').toLowerCase();
        if (codes.indexOf(lang) >= 0) return idx;
      }
      return -1;
    };
    if (state.preferredSubLang) {
      var prefIdx = matchLang([state.preferredSubLang]);
      if (prefIdx >= 0) return prefIdx;
    }
    var idIdx = matchLang(['id', 'ind', 'in']);
    if (idIdx >= 0) return idIdx;
    var enIdx = matchLang(['en', 'eng']);
    if (enIdx >= 0) return enIdx;
    for (var k = 0; k < usable.length; k++) {
      if (tracks[usable[k]].source === 'sidecar' && tracks[usable[k]].match_rank === 0) return usable[k];
    }
    return usable[0];
  }

  function loadSubtitlesForItem(item, seq) {
    state.subtitleTracks = [];
    state.activeSubIdx = -1;
    clearVideoTracks();
    syncSubtitleBtnUi();
    if (!item || !item.relative_path) return;
    doAuthFetch(getBackendOrigin() + '/api/v1/video/subtitles?path=' + encodeURIComponent(item.relative_path))
      .then(function (res) { return res.ok ? res.json() : null; })
      .then(function (data) {
        if (seq !== state.loadSeq || !data || !Array.isArray(data.tracks)) return;
        state.subtitleTracks = data.tracks;
        if (state.subEnabled) {
          var pick = pickPreferredSubtitleIndex(data.tracks);
          if (pick >= 0) applySubtitleTrack(pick, true);
        }
        syncSubtitleBtnUi();
        if (state.activeSheet === 'subtitle') renderSubtitleSheet();
      })
      .catch(function () {});
  }

  function saveProgress(force, useKeepalive) {
    var item = getActiveItem();
    var v = state.els.video;
    if (!item || !item.relative_path || !v) return;
    var pos = Math.max(0, getEffectiveCurrentTime());
    var dur = Math.max(0, getEffectiveDuration());
    if (!dur || !isFinite(dur)) return;
    if (!force && Math.abs(pos - state.lastSavedSec) < 2.0) return;
    state.lastSavedSec = pos;
    var opts = {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        path: item.relative_path,
        position_sec: Math.round(pos * 100) / 100,
        duration_sec: Math.round(dur * 100) / 100
      })
    };
    if (useKeepalive) opts.keepalive = true;
    doAuthFetch(getBackendOrigin() + '/api/v1/video/progress', opts).catch(function () {});
  }

  function resolvePlaybackUrl(item, mode, audioIdx, startSec, forceMainToken) {
    var isHybrid = mode && mode !== 'direct';
    var endpoint = isHybrid ? '/api/v1/video/stream-hybrid' : '/api/v1/storage/stream';
    var extra = isHybrid
      ? '&mode=' + encodeURIComponent(mode) + '&audio_index=' + encodeURIComponent(audioIdx || 0) + '&start_sec=' + encodeURIComponent(Math.max(0, Number(startSec) || 0).toFixed(2))
      : '';
    var base = getBackendOrigin() + endpoint + '?path=' + encodeURIComponent(item.relative_path) + extra;
    // Hybrid streams & auth fallbacks use the main access token directly so both updated
    // and older deployed backends accept the request without scope='stream' 403 mismatches.
    if (isHybrid || forceMainToken) {
      if (typeof withAuthToken === 'function') return Promise.resolve(withAuthToken(base));
      var mainTok = getAuthToken();
      return Promise.resolve(mainTok ? base + '&token=' + encodeURIComponent(mainTok) : base);
    }
    if (typeof resolveScopedStreamUrl === 'function') {
      return resolveScopedStreamUrl(item.relative_path, endpoint, extra);
    }
    if (typeof withAuthToken === 'function') return Promise.resolve(withAuthToken(base));
    var tok = getAuthToken();
    return Promise.resolve(tok ? base + '&token=' + encodeURIComponent(tok) : base);
  }

  function startStream(item, seq, mode, audioIdx, startSec, autoPlay, forceMainToken) {
    var v = state.els.video;
    state.streamMode = mode || 'direct';
    state.activeAudioIdx = Math.max(0, Number(audioIdx) || 0);
    state.hybridOffsetSec = state.streamMode === 'direct' ? 0 : Math.max(0, Number(startSec) || 0);
    syncAudioMenuUi();
    setLoading(true);

    resolvePlaybackUrl(item, state.streamMode, state.activeAudioIdx, startSec, forceMainToken).then(function (url) {
      if (seq !== state.loadSeq || !state.els.video) return;
      state.lastStreamUrl = url;
      v.loop = state.loopEnabled && state.streamMode === 'direct';
      v.playbackRate = state.isSpeedBoost ? 2.0 : state.playbackRate;
      if (state.streamMode === 'direct' && startSec > 0) {
        v.src = url + '#t=' + Math.floor(startSec);
        var applySeek = function () {
          if (seq !== state.loadSeq || !state.els.video) return;
          var d = getEffectiveDuration();
          if (d > 0 && startSec >= d * 0.95) return;
          state.seekTargetSec = startSec;
          state.seekGuardUntilMs = Date.now() + 1400;
          try { state.els.video.currentTime = startSec; } catch (_) {}
          showHud('Resumed at ' + formatTime(startSec), 1600);
        };
        if (v.readyState >= 1) applySeek();
        else v.addEventListener('loadedmetadata', applySeek, { once: true });
      } else {
        v.src = url;
      }
      if (autoPlay !== false) {
        pauseOtherMedia();
        v.muted = false;
        if (state.els.unmutePill) state.els.unmutePill.classList.remove('is-visible');
        var playPromise = v.play();
        if (playPromise && typeof playPromise.catch === 'function') {
          playPromise.catch(function (err) {
            var isNotAllowed = err && (err.name === 'NotAllowedError' || String(err).indexOf('NotAllowed') >= 0);
            if (isNotAllowed && state.els.video) {
              v.muted = true;
              if (state.els.unmutePill) state.els.unmutePill.classList.add('is-visible');
              v.play().catch(function () {
                setLoading(false);
                syncPlayPauseUi();
              });
            } else {
              setLoading(false);
              syncPlayPauseUi();
            }
          });
        }
      }
    });
  }

  function abortDiagFetch() {
    if (state.diagAbortCtrl) {
      try { state.diagAbortCtrl.abort(); } catch (_) {}
      state.diagAbortCtrl = null;
    }
  }

  function seekToAbsolute(targetSec, forceAutoPlay) {
    var item = getActiveItem();
    var v = state.els.video;
    if (!item || !v) return;
    var dur = getEffectiveDuration();
    var clamped = Math.max(0, dur > 0 ? Math.min(dur - 0.5, targetSec) : targetSec);
    state.seekTargetSec = clamped;
    state.seekGuardUntilMs = Date.now() + 1400;
    if (state.els.elapsed) state.els.elapsed.textContent = formatTime(clamped);
    if (isHybridMode()) {
      var shouldPlay = (typeof forceAutoPlay === 'boolean') ? forceAutoPlay : !v.paused;
      startStream(item, state.loadSeq, state.streamMode, state.activeAudioIdx, clamped, shouldPlay);
    } else {
      try { v.currentTime = clamped; } catch (_) {}
    }
  }

  function seekByDelta(deltaSec) {
    var target = getEffectiveCurrentTime() + deltaSec;
    seekToAbsolute(target);
    var dir = deltaSec >= 0 ? 1 : -1;
    if (dir !== state.lastSeekDir) {
      state.cumSeekDelta = 0;
      state.lastSeekDir = dir;
    }
    state.cumSeekDelta += deltaSec;
    showSeekHud(state.cumSeekDelta);
  }

  function loadVideoAt(index, startSecondsOverride) {
    if (index < 0 || index >= state.playlist.length) return;
    state.currentIndex = index;
    state.loadSeq += 1;
    var seq = state.loadSeq;
    var item = state.playlist[index];
    var v = state.els.video;
    state.lastSavedSec = -1;
    state.seekGuardUntilMs = 0;
    state.seekTargetSec = -1;
    state.probeInfo = null;
    state.audioTracks = [];
    state.activeAudioIdx = 0;
    state.streamMode = 'direct';
    state.hybridOffsetSec = 0;
    abortDiagFetch();
    state.hybridFallbackTried = false;
    state.directFallbackTried = false;
    state.authFallbackTried = false;
    state.lastStreamUrl = '';
    state.knownDurationSec = 0;
    state.seekProgressFrac = 0;
    state.waveAmp = 0;

    if (state.els.title) state.els.title.textContent = item.name || item.relative_path.split('/').pop() || 'Video';
    if (state.els.counter) {
      state.els.counter.textContent = (state.inlineMode && state.inlineCallbacks && state.inlineCallbacks.counterText)
        ? String(state.inlineCallbacks.counterText)
        : '';
    }
    if (state.els.prevBtn) {
      state.els.prevBtn.disabled = state.inlineMode
        ? !(state.inlineCallbacks && state.inlineCallbacks.canPrev)
        : (index <= 0);
    }
    if (state.els.nextBtn) {
      state.els.nextBtn.disabled = state.inlineMode
        ? !(state.inlineCallbacks && state.inlineCallbacks.canNext)
        : (index >= state.playlist.length - 1);
    }
    if (state.els.unmutePill) state.els.unmutePill.classList.remove('is-visible');
    if (state.els.errorCard) state.els.errorCard.classList.remove('is-visible');
    if (state.els.desktopRow) state.els.desktopRow.style.display = checkIsDesktop() ? 'none' : 'flex';
    if (state.els.pipRow) {
      state.els.pipRow.style.display = (document.pictureInPictureEnabled && v && !v.disablePictureInPicture) ? 'flex' : 'none';
    }
    if (state.els.infoRow) state.els.infoRow.style.display = (typeof openMediaInfoModal === 'function') ? 'flex' : 'none';
    if (state.els.shareRow) state.els.shareRow.style.display = (typeof openShareModal === 'function') ? 'flex' : 'none';
    if (state.els.deleteRow) {
      var canDel = (typeof openDeleteConfirm === 'function') && (typeof canManageMediaItem !== 'function' || canManageMediaItem(item));
      state.els.deleteRow.style.display = canDel ? 'flex' : 'none';
    }
    kickWaveDraw();
    syncAudioMenuUi();
    setLoading(true);
    setControlsVisible(true);
    try { v.pause(); v.removeAttribute('src'); v.load(); } catch (_) {}

    var explicitStart = Math.max(0, Number(startSecondsOverride) || 0);
    var progPromise = explicitStart > 0
      ? Promise.resolve(explicitStart)
      : doAuthFetch(getBackendOrigin() + '/api/v1/video/progress?path=' + encodeURIComponent(item.relative_path))
          .then(function (r) { return r.ok ? r.json() : null; })
          .then(function (d) {
            if (d && d.progress && !d.progress.completed && Number(d.progress.position_sec) >= 3) {
              return Number(d.progress.position_sec);
            }
            return 0;
          })
          .catch(function () { return 0; });

    var probePromise = doAuthFetch(getBackendOrigin() + '/api/v1/video/probe?path=' + encodeURIComponent(item.relative_path))
      .then(function (r) { return r.ok ? r.json() : null; })
      .catch(function () { return null; });

    Promise.all([progPromise, probePromise]).then(function (results) {
      if (seq !== state.loadSeq) return;
      var resumeSec = results[0] || 0;
      var probe = results[1];
      if (probe) {
        state.probeInfo = probe;
        state.knownDurationSec = Number(probe.duration_sec) || 0;
        state.audioTracks = Array.isArray(probe.audio_tracks) ? probe.audio_tracks : [];
        var defAudio = state.audioTracks.findIndex(function (t) { return t && t.default; });
        state.activeAudioIdx = defAudio >= 0 ? defAudio : 0;
        if (state.activeSheet === 'audio') renderAudioSheet();
      }
      var mode = (probe && probe.playback_mode) ? String(probe.playback_mode) : 'direct';
      startStream(item, seq, mode, state.activeAudioIdx, resumeSec, true);
      if (mode !== 'direct' && resumeSec >= 3) {
        showHud('Resumed at ' + formatTime(resumeSec), 1600);
      }
    });

    loadSubtitlesForItem(item, seq);
    scheduleAutoHide();
  }

  function renderSubtitleSheet() {
    if (!state.els.subSheetBody) return;
    var body = state.els.subSheetBody;
    var tracksHtml = '';
    if (!state.subtitleTracks.length) {
      tracksHtml = '<div class="vp-sheet-row" style="cursor:default;opacity:0.6;"><span class="vp-sheet-row-title">No embedded or folder subtitles found</span></div>';
    } else {
      tracksHtml = state.subtitleTracks.map(function (tr, i) {
        var selected = state.subEnabled && state.activeSubIdx === i;
        var disabledAttr = tr.is_bitmap ? ' disabled' : '';
        var badge = tr.is_bitmap ? 'BITMAP' : (tr.source === 'local' ? 'LOCAL' : (tr.source === 'sidecar' ? (tr.codec || 'FILE').toUpperCase() : (tr.codec || 'EMB').toUpperCase()));
        var subMeta = (tr.language && tr.language !== 'und' ? tr.language.toUpperCase() : 'Unknown') + (tr.is_bitmap ? ' · unsupported in browser' : (tr.source === 'sidecar' ? ' · folder' : ''));
        return '<button type="button" class="vp-sheet-row' + (selected ? ' is-selected' : '') + '" data-vp-sub-idx="' + i + '"' + disabledAttr + '>' +
          '<div class="vp-sheet-row-main"><span class="vp-sheet-row-title">' + escapeHtml(tr.label || 'Track ' + (i + 1)) + '</span>' +
          '<span class="vp-sheet-row-sub">' + escapeHtml(subMeta) + '</span></div>' +
          '<span class="vp-sheet-badge">' + escapeHtml(badge) + '</span></button>';
      }).join('');
    }
    var sizeChips = SUB_SIZE_LABELS.map(function (lbl, idx) {
      return '<button type="button" class="vp-chip' + (idx === state.subSizeIdx ? ' is-active' : '') + '" data-vp-sub-size="' + idx + '">' + lbl + '</button>';
    }).join('');
    var styleChips = SUB_STYLE_LABELS.map(function (lbl, idx) {
      return '<button type="button" class="vp-chip' + (idx === state.subStyleIdx ? ' is-active' : '') + '" data-vp-sub-style="' + idx + '">' + lbl + '</button>';
    }).join('');

    body.innerHTML =
      '<div class="vp-sheet-card is-padded">' +
      '  <div class="vp-sheet-row" style="padding:0;border:none;cursor:default;">' +
      '    <div class="vp-sheet-row-main"><span class="vp-sheet-row-title">Enable Subtitles</span>' +
      '    <span class="vp-sheet-row-sub">Auto-selects preferred language</span></div>' +
      '    <button type="button" class="vp-toggle' + (state.subEnabled ? ' is-on' : '') + '" data-vp-sub-master aria-label="Toggle subtitles"></button>' +
      '  </div>' +
      '</div>' +
      '<div><div class="vp-sheet-sec-label">Appearance</div>' +
      '  <div class="vp-sheet-card is-padded">' +
      '    <div class="vp-chip-grid cols-4">' + sizeChips + '</div>' +
      '    <div class="vp-chip-grid cols-3">' + styleChips + '</div>' +
      '  </div>' +
      '</div>' +
      '<div><div class="vp-sheet-sec-label">Tracks</div>' +
      '  <div class="vp-sheet-card">' + tracksHtml + '</div>' +
      '</div>' +
      '<button type="button" class="vp-sheet-cta" data-vp-sub-upload>Upload Local Subtitle (.srt / .vtt)</button>';

    body.querySelector('[data-vp-sub-master]').addEventListener('click', function () {
      state.subEnabled = !state.subEnabled;
      writePref(SUB_ENABLED_KEY, state.subEnabled ? '1' : '0');
      if (state.subEnabled) {
        var pick = state.activeSubIdx >= 0 ? state.activeSubIdx : pickPreferredSubtitleIndex(state.subtitleTracks);
        if (pick >= 0) applySubtitleTrack(pick, true);
      } else {
        clearVideoTracks();
        syncSubtitleBtnUi();
      }
      renderSubtitleSheet();
    });
    body.querySelectorAll('[data-vp-sub-size]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        state.subSizeIdx = Number(btn.dataset.vpSubSize);
        writePref(SUB_SIZE_KEY, state.subSizeIdx);
        applySubtitleAppearanceClasses();
        renderSubtitleSheet();
      });
    });
    body.querySelectorAll('[data-vp-sub-style]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        state.subStyleIdx = Number(btn.dataset.vpSubStyle);
        writePref(SUB_STYLE_KEY, state.subStyleIdx);
        applySubtitleAppearanceClasses();
        renderSubtitleSheet();
      });
    });
    body.querySelectorAll('[data-vp-sub-idx]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var idx = Number(btn.dataset.vpSubIdx);
        state.subEnabled = true;
        writePref(SUB_ENABLED_KEY, '1');
        applySubtitleTrack(idx, false);
        closeSheets();
      });
    });
    body.querySelector('[data-vp-sub-upload]').addEventListener('click', function () {
      if (state.els.subFileInput) state.els.subFileInput.click();
    });
  }

  function renderAudioSheet() {
    if (!state.els.audioSheetBody) return;
    var body = state.els.audioSheetBody;
    if (!state.audioTracks.length) {
      body.innerHTML = '<div class="vp-sheet-card"><div class="vp-sheet-row" style="cursor:default;opacity:0.65;"><span class="vp-sheet-row-title">No alternate audio tracks detected</span></div></div>';
      return;
    }
    var rows = state.audioTracks.map(function (tr, i) {
      var selected = i === state.activeAudioIdx;
      var title = tr.title || (tr.language && tr.language !== 'und' ? tr.language.toUpperCase() : 'Track ' + (i + 1));
      var meta = [tr.codec ? tr.codec.toUpperCase() : '', tr.channels ? tr.channels + 'ch' : '', tr.default ? 'Default' : ''].filter(Boolean).join(' · ');
      return '<button type="button" class="vp-sheet-row' + (selected ? ' is-selected' : '') + '" data-vp-audio-idx="' + i + '">' +
        '<div class="vp-sheet-row-main"><span class="vp-sheet-row-title">' + escapeHtml(title) + '</span>' +
        '<span class="vp-sheet-row-sub">' + escapeHtml(meta || 'Audio stream') + '</span></div>' +
        '<span class="vp-sheet-badge">' + escapeHtml(selected ? 'ACTIVE' : 'SELECT') + '</span></button>';
    }).join('');
    body.innerHTML = '<div class="vp-sheet-card">' + rows + '</div>';
    body.querySelectorAll('[data-vp-audio-idx]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var idx = Number(btn.dataset.vpAudioIdx);
        var item = getActiveItem();
        if (!item || idx === state.activeAudioIdx) {
          closeSheets();
          return;
        }
        var curSec = getEffectiveCurrentTime();
        var nextMode = state.streamMode === 'transcode' ? 'transcode' : 'transcode_audio';
        state.hybridFallbackTried = true;
        startStream(item, state.loadSeq, nextMode, idx, curSec, !state.els.video.paused);
        showHud('Audio Track ' + (idx + 1));
        closeSheets();
      });
    });
  }

  function togglePlayPause() {
    var v = state.els.video;
    if (!v) return;
    var dur = getEffectiveDuration();
    if (v.ended || (dur > 0 && Math.abs(getEffectiveCurrentTime() - dur) < 0.35)) {
      seekToAbsolute(0);
      v.play().catch(function () {});
    } else if (v.paused) {
      v.play().catch(function () {});
    } else {
      v.pause();
    }
    syncPlayPauseUi();
    setControlsVisible(true);
    scheduleAutoHide();
  }

  function toggleFullscreen() {
    var root = state.els.overlay;
    if (!root) return;
    if (!document.fullscreenElement) {
      if (root.requestFullscreen) {
        root.requestFullscreen().then(function () {
          try {
            if (screen.orientation && screen.orientation.lock) screen.orientation.lock('landscape').catch(function () {});
          } catch (_) {}
        }).catch(function () {});
      }
    } else if (document.exitFullscreen) {
      try {
        if (screen.orientation && screen.orientation.unlock) screen.orientation.unlock();
      } catch (_) {}
      document.exitFullscreen().catch(function () {});
    }
  }

  function togglePip() {
    var v = state.els.video;
    if (!v || !document.pictureInPictureEnabled) return;
    if (document.pictureInPictureElement) document.exitPictureInPicture().catch(function () {});
    else v.requestPictureInPicture().catch(function () { showHud('PiP unavailable'); });
  }

  function bindGestures(tapEl) {
    var downX = 0;
    var downY = 0;
    var active = false;
    var boostTimer = null;
    var swipeAxis = '';
    var isDraggingCarousel = false;
    var isVertDismissing = false;
    var lastDx = 0;
    var lastDy = 0;
    var lastMoveTs = 0;
    var vertVelocityY = 0;

    var clearBoost = function () {
      if (boostTimer) { clearTimeout(boostTimer); boostTimer = null; }
      if (state.isSpeedBoost) {
        state.isSpeedBoost = false;
        if (state.els.video) state.els.video.playbackRate = state.playbackRate;
        if (state.els.boostPill) state.els.boostPill.classList.remove('is-visible');
      }
    };

    var finishVertDismiss = function (e, cancelled) {
      var finalDx = cancelled ? lastDx : (e.clientX - downX);
      var finalDy = lastDy;
      var vy = cancelled ? 0 : vertVelocityY;
      isVertDismissing = false;
      swipeAxis = '';
      active = false;
      clearBoost();
      if (state.inlineMode && state.inlineCallbacks && typeof state.inlineCallbacks.onVertDismissEnd === 'function') {
        var shouldDismissInline = !cancelled && (Math.abs(finalDy) >= 85 || (Math.abs(finalDy) >= 36 && Math.abs(vy) >= 0.45));
        if (!shouldDismissInline) resetInlineControlsDragStyle();
        state.inlineCallbacks.onVertDismissEnd(finalDx, finalDy, vy, cancelled);
        return;
      }
      var shouldDismissStandalone = !cancelled && (Math.abs(finalDy) >= 85 || (Math.abs(finalDy) >= 36 && Math.abs(vy) >= 0.45));
      if (shouldDismissStandalone) {
        resetInlineControlsDragStyle();
        close();
      } else {
        resetInlineControlsDragStyle();
      }
    };

    tapEl.addEventListener('pointerdown', function (e) {
      if (e.button && e.button !== 0) return;
      active = true;
      downX = e.clientX;
      downY = e.clientY;
      swipeAxis = '';
      isDraggingCarousel = false;
      isVertDismissing = false;
      lastDx = 0;
      lastDy = 0;
      lastMoveTs = performance.now();
      vertVelocityY = 0;
      boostTimer = setTimeout(function () {
        boostTimer = null;
        if (!active || isDraggingCarousel || isVertDismissing || !state.open || !state.els.video || state.els.video.paused || state.activeSheet || state.moreMenuOpen) return;
        state.isSpeedBoost = true;
        state.speedBeforeBoost = state.playbackRate;
        state.els.video.playbackRate = 2.0;
        if (state.els.boostPill) state.els.boostPill.classList.add('is-visible');
      }, 420);
    });

    tapEl.addEventListener('pointermove', function (e) {
      if (!active) return;
      var dx = e.clientX - downX;
      var dy = e.clientY - downY;
      if (Math.hypot(dx, dy) > 14 && boostTimer) {
        clearTimeout(boostTimer);
        boostTimer = null;
      }
      if (!state.isSpeedBoost && !state.activeSheet && !state.moreMenuOpen && !state.isScrubbing) {
        // Horizontal carousel swipe (inline unified viewer)
        if (state.inlineMode && state.inlineCallbacks && typeof state.inlineCallbacks.onSwipeDrag === 'function') {
          if (!swipeAxis && Math.abs(dx) > Math.abs(dy) * 1.35 && Math.abs(dx) > 14) {
            swipeAxis = 'x';
            isDraggingCarousel = true;
            clearBoost();
            try { tapEl.setPointerCapture(e.pointerId); } catch (_) {}
          }
        }
        // Vertical swipe up/down to exit (YouTube-style: ONLY when HUD controls are visible)
        if (!swipeAxis && state.controlsVisible && !document.fullscreenElement && Math.abs(dy) > Math.abs(dx) * 1.25 && Math.abs(dy) > 14) {
          swipeAxis = 'y';
          isVertDismissing = true;
          clearBoost();
          try { tapEl.setPointerCapture(e.pointerId); } catch (_) {}
        }
        if (isDraggingCarousel) {
          lastDx = dx;
          state.inlineCallbacks.onSwipeDrag(dx);
          return;
        }
        if (isVertDismissing) {
          var nowTs = performance.now();
          var dtMove = Math.max(1, nowTs - (lastMoveTs || nowTs));
          vertVelocityY = (dy - lastDy) / dtMove;
          lastMoveTs = nowTs;
          lastDx = dx;
          lastDy = dy;
          var ctrl = state.els.overlay ? state.els.overlay.querySelector('.vp-controls') : null;
          if (ctrl) {
            ctrl.style.transition = 'none';
            ctrl.style.opacity = String(Math.max(0, 1 - Math.abs(dy) / 115).toFixed(3));
          }
          if (state.inlineMode && state.inlineCallbacks && typeof state.inlineCallbacks.onVertDismissDrag === 'function') {
            state.inlineCallbacks.onVertDismissDrag(dx, dy);
          } else if (state.els.video && state.els.overlay) {
            var absDy = Math.abs(dy);
            var sc = Math.max(0.76, 1 - Math.min(1, absDy / 520) * 0.24);
            var bgA = Math.max(0.15, 1 - absDy / 340);
            state.els.video.style.transition = 'none';
            state.els.video.style.transform = 'translate3d(' + (dx * 0.2).toFixed(1) + 'px,' + dy.toFixed(1) + 'px,0) scale(' + sc.toFixed(3) + ')';
            state.els.overlay.style.transition = 'none';
            state.els.overlay.style.backgroundColor = 'rgba(13,15,16,' + bgA.toFixed(3) + ')';
          }
          return;
        }
      }
    });

    tapEl.addEventListener('pointercancel', function (e) {
      if (isDraggingCarousel) {
        var finalDx = lastDx;
        isDraggingCarousel = false;
        swipeAxis = '';
        active = false;
        clearBoost();
        if (state.inlineCallbacks && typeof state.inlineCallbacks.onSwipeEnd === 'function') {
          state.inlineCallbacks.onSwipeEnd(finalDx);
        }
        return;
      }
      if (isVertDismissing) {
        finishVertDismiss(e, true);
        return;
      }
      active = false;
      clearBoost();
    });

    tapEl.addEventListener('pointerup', function (e) {
      if (isDraggingCarousel) {
        var finalDx = lastDx;
        isDraggingCarousel = false;
        swipeAxis = '';
        active = false;
        clearBoost();
        if (state.inlineCallbacks && typeof state.inlineCallbacks.onSwipeEnd === 'function') {
          state.inlineCallbacks.onSwipeEnd(finalDx);
        }
        return;
      }
      if (isVertDismissing) {
        finishVertDismiss(e, false);
        return;
      }
      var wasBoost = state.isSpeedBoost;
      active = false;
      clearBoost();
      if (wasBoost) return;
      if (Math.hypot(e.clientX - downX, e.clientY - downY) > 16) return;
      if (state.activeSheet) { closeSheets(); return; }
      if (state.moreMenuOpen) { setMoreMenuOpen(false); return; }

      var rect = tapEl.getBoundingClientRect();
      var relX = rect.width > 0 ? (e.clientX - rect.left) / rect.width : 0.5;
      var side = relX < 0.38 ? 'left' : (relX > 0.62 ? 'right' : 'center');
      var now = Date.now();

      if (side !== 'center' && side === state.lastTapSide && (now - state.lastTapTs) < 280) {
        if (state.singleTapTimer) { clearTimeout(state.singleTapTimer); state.singleTapTimer = null; }
        state.lastTapTs = now;
        seekByDelta(side === 'left' ? -10 : 10);
        return;
      }

      state.lastTapTs = now;
      state.lastTapSide = side;
      if (state.singleTapTimer) clearTimeout(state.singleTapTimer);
      state.singleTapTimer = setTimeout(function () {
        state.singleTapTimer = null;
        setControlsVisible(!state.controlsVisible);
        if (state.controlsVisible) scheduleAutoHide();
      }, 230);
    });
  }

  function mountDom() {
    if (state.mounted) return;
    state.mounted = true;

    var root = document.createElement('div');
    root.id = 'videoPlayerOverlay';
    root.className = 'vp-overlay';
    root.setAttribute('role', 'dialog');
    root.setAttribute('aria-modal', 'true');
    root.setAttribute('aria-label', 'Video Player');
    root.innerHTML = [
      '<video class="vp-video" playsinline preload="metadata"></video>',
      '<div class="vp-tap-layer"></div>',
      '<div class="vp-spinner" aria-hidden="true"></div>',
      '<div class="vp-speed-boost-pill" aria-hidden="true">2x Speed &gt;&gt;</div>',
      '<button type="button" class="vp-unmute-pill" data-vp="unmute" aria-label="Unmute video">Tap to unmute</button>',
      '<div class="vp-seek-hud" aria-hidden="true"></div>',
      '<div class="vp-hud-pill" aria-live="polite"></div>',
      '<div class="vp-error-card">',
      '  <p>Video format cannot be played directly in this browser.</p>',
      '  <div class="vp-error-detail" data-vp="error-detail"></div>',
      '  <div class="vp-error-actions">',
      '    <button type="button" class="vp-error-btn is-sec" data-vp="retry">Retry</button>',
      '    <button type="button" class="vp-error-btn" data-vp="download">Download Video</button>',
      '  </div>',
      '</div>',
      '<div class="vp-controls">',
      '  <div class="vp-topbar">',
      '    <button type="button" class="vp-icon-btn" data-vp="back" aria-label="Back">' + ICONS.back + '</button>',
      '    <div class="vp-title"></div>',
      '    <span class="vp-counter" data-vp="counter"></span>',
      '    <button type="button" class="vp-icon-btn" data-vp="sub" aria-label="Subtitles">' + ICONS.subtitle + '</button>',
      '    <button type="button" class="vp-icon-btn" data-vp="more" aria-label="More options">' + ICONS.more + '</button>',
      '  </div>',
      '  <div class="vp-more-menu" role="menu">',
      '    <button type="button" class="vp-menu-row" data-vp="loop">' + ICONS.loop + '<span data-vp="loop-label">Loop Play: Off</span></button>',
      '    <button type="button" class="vp-menu-row" data-vp="sub-menu">' + ICONS.subtitle + '<span data-vp="sub-label">Subtitles: Auto</span></button>',
      '    <button type="button" class="vp-menu-row" data-vp="audio-menu">' + ICONS.audio + '<span data-vp="audio-label">Audio Track</span></button>',
      '    <div class="vp-menu-row" style="cursor:default;">' + ICONS.speed + '<span data-vp="speed-label">Speed (1x)</span></div>',
      '    <div class="vp-speed-row"></div>',
      '    <button type="button" class="vp-menu-row" data-vp="pip">' + ICONS.pip + '<span>Picture-in-Picture</span></button>',
      '    <button type="button" class="vp-menu-row" data-vp="desktop">' + ICONS.desktop + '<span>Open on Desktop</span></button>',
      '    <button type="button" class="vp-menu-row" data-vp="fullscreen">' + ICONS.fullscreen + '<span>Fullscreen / Rotate</span></button>',
      '    <div class="vp-menu-sep"></div>',
      '    <button type="button" class="vp-menu-row" data-vp="info">' + ICONS.info + '<span>File Info</span></button>',
      '    <button type="button" class="vp-menu-row" data-vp="menu-download">' + ICONS.download + '<span>Download</span></button>',
      '    <button type="button" class="vp-menu-row" data-vp="share">' + ICONS.share + '<span>Share</span></button>',
      '    <button type="button" class="vp-menu-row is-danger" data-vp="delete">' + ICONS.trash + '<span>Delete</span></button>',
      '  </div>',
      '  <div class="vp-bottombar">',
      '    <div class="vp-time-row">',
      '      <span class="vp-time" data-vp="elapsed">00:00</span>',
      '      <div class="vp-seek-wrap">',
      '        <canvas class="vp-seek-canvas" aria-hidden="true"></canvas>',
      '        <input type="range" class="vp-seek" min="0" max="1000" value="0" aria-label="Seek">',
      '      </div>',
      '      <span class="vp-time is-duration" data-vp="duration">00:00</span>',
      '    </div>',
      '    <div class="vp-transport-row">',
      '      <div class="vp-transport-center">',
      '        <button type="button" class="vp-icon-btn" data-vp="prev" aria-label="Previous video">' + ICONS.prev + '</button>',
      '        <button type="button" class="vp-play-btn" data-vp="play" aria-label="Pause">' + ICONS.pause + '</button>',
      '        <button type="button" class="vp-icon-btn" data-vp="next" aria-label="Next video">' + ICONS.next + '</button>',
      '      </div>',
      '      <div class="vp-transport-right">',
      '        <button type="button" class="vp-icon-btn" data-vp="fs-btn" aria-label="Fullscreen">' + ICONS.fullscreen + '</button>',
      '      </div>',
      '    </div>',
      '  </div>',
      '</div>',
      '<div class="vp-sheet-backdrop"></div>',
      '<section class="vp-sheet" id="vpSubtitleSheet" role="dialog" aria-label="Subtitles">',
      '  <div class="vp-sheet-handle"></div>',
      '  <div class="vp-sheet-head"><h3 class="vp-sheet-title">Subtitles</h3><button type="button" class="vp-sheet-close" data-vp-sheet-close aria-label="Close">' + ICONS.close + '</button></div>',
      '  <div class="vp-sheet-body" data-vp-sub-body></div>',
      '</section>',
      '<section class="vp-sheet" id="vpAudioSheet" role="dialog" aria-label="Audio Tracks">',
      '  <div class="vp-sheet-handle"></div>',
      '  <div class="vp-sheet-head"><h3 class="vp-sheet-title">Audio Track</h3><button type="button" class="vp-sheet-close" data-vp-sheet-close aria-label="Close">' + ICONS.close + '</button></div>',
      '  <div class="vp-sheet-body" data-vp-audio-body></div>',
      '</section>',
      '<input type="file" accept=".srt,.vtt" style="display:none;" data-vp-sub-file>'
    ].join('');
    document.body.appendChild(root);

    state.els = {
      overlay: root,
      video: root.querySelector('.vp-video'),
      tapLayer: root.querySelector('.vp-tap-layer'),
      boostPill: root.querySelector('.vp-speed-boost-pill'),
      unmutePill: root.querySelector('[data-vp="unmute"]'),
      seekHud: root.querySelector('.vp-seek-hud'),
      hud: root.querySelector('.vp-hud-pill'),
      errorCard: root.querySelector('.vp-error-card'),
      errorDetail: root.querySelector('[data-vp="error-detail"]'),
      title: root.querySelector('.vp-title'),
      counter: root.querySelector('[data-vp="counter"]'),
      subBtn: root.querySelector('[data-vp="sub"]'),
      moreBtn: root.querySelector('[data-vp="more"]'),
      moreMenu: root.querySelector('.vp-more-menu'),
      loopLabel: root.querySelector('[data-vp="loop-label"]'),
      subMenuLabel: root.querySelector('[data-vp="sub-label"]'),
      audioMenuLabel: root.querySelector('[data-vp="audio-label"]'),
      speedLabel: root.querySelector('[data-vp="speed-label"]'),
      speedRow: root.querySelector('.vp-speed-row'),
      pipRow: root.querySelector('[data-vp="pip"]'),
      desktopRow: root.querySelector('[data-vp="desktop"]'),
      infoRow: root.querySelector('[data-vp="info"]'),
      shareRow: root.querySelector('[data-vp="share"]'),
      deleteRow: root.querySelector('[data-vp="delete"]'),
      elapsed: root.querySelector('[data-vp="elapsed"]'),
      duration: root.querySelector('[data-vp="duration"]'),
      seekWrap: root.querySelector('.vp-seek-wrap'),
      seekCanvas: root.querySelector('.vp-seek-canvas'),
      seek: root.querySelector('.vp-seek'),
      prevBtn: root.querySelector('[data-vp="prev"]'),
      playBtn: root.querySelector('[data-vp="play"]'),
      nextBtn: root.querySelector('[data-vp="next"]'),
      sheetBackdrop: root.querySelector('.vp-sheet-backdrop'),
      subSheet: root.querySelector('#vpSubtitleSheet'),
      subSheetBody: root.querySelector('[data-vp-sub-body]'),
      audioSheet: root.querySelector('#vpAudioSheet'),
      audioSheetBody: root.querySelector('[data-vp-audio-body]'),
      subFileInput: root.querySelector('[data-vp-sub-file]')
    };

    SPEED_OPTIONS.forEach(function (rate) {
      var chip = document.createElement('button');
      chip.type = 'button';
      chip.className = 'vp-speed-chip';
      chip.dataset.rate = String(rate);
      chip.textContent = rate + 'x';
      chip.addEventListener('click', function () {
        state.playbackRate = rate;
        syncSpeedUi();
        showHud('Speed: ' + rate + 'x');
        setMoreMenuOpen(false);
      });
      state.els.speedRow.appendChild(chip);
    });

    bindGestures(state.els.tapLayer);

    root.querySelector('[data-vp="back"]').addEventListener('click', close);
    state.els.unmutePill.addEventListener('click', function (ev) {
      ev.stopPropagation();
      if (!state.els.video) return;
      state.els.video.muted = false;
      state.els.unmutePill.classList.remove('is-visible');
      state.els.video.play().catch(function () {});
      showHud('Sound on');
    });
    state.els.subBtn.addEventListener('click', function () { openSheet('subtitle'); });
    root.querySelector('[data-vp="sub-menu"]').addEventListener('click', function () { openSheet('subtitle'); });
    root.querySelector('[data-vp="audio-menu"]').addEventListener('click', function () { openSheet('audio'); });
    state.els.moreBtn.addEventListener('click', function () { setMoreMenuOpen(!state.moreMenuOpen); });
    state.els.sheetBackdrop.addEventListener('click', closeSheets);
    root.querySelectorAll('[data-vp-sheet-close]').forEach(function (b) { b.addEventListener('click', closeSheets); });

    state.els.subFileInput.addEventListener('change', function () {
      var file = state.els.subFileInput.files && state.els.subFileInput.files[0];
      state.els.subFileInput.value = '';
      if (!file) return;
      file.text().then(function (txt) {
        var vtt = file.name.toLowerCase().endsWith('.srt') ? convertSrtToVttClient(txt) : txt;
        state.subtitleTracks.push({
          id: 'local:' + Date.now(),
          source: 'local',
          label: file.name,
          language: 'und',
          codec: file.name.toLowerCase().endsWith('.srt') ? 'srt' : 'vtt',
          is_bitmap: false,
          vttText: vtt
        });
        state.subEnabled = true;
        writePref(SUB_ENABLED_KEY, '1');
        applySubtitleTrack(state.subtitleTracks.length - 1, false);
        closeSheets();
      }).catch(function () { showHud('Could not read subtitle file'); });
    });

    root.querySelector('[data-vp="loop"]').addEventListener('click', function () {
      state.loopEnabled = !state.loopEnabled;
      writePref(LOOP_PREF_KEY, state.loopEnabled ? '1' : '0');
      syncLoopUi();
      showHud(state.loopEnabled ? 'Loop: On' : 'Loop: Off');
      setMoreMenuOpen(false);
    });
    state.els.pipRow.addEventListener('click', function () { setMoreMenuOpen(false); togglePip(); });
    state.els.desktopRow.addEventListener('click', function () {
      setMoreMenuOpen(false);
      var item = getActiveItem();
      if (!item) return;
      var sec = Math.max(0, Math.floor(getEffectiveCurrentTime()));
      state.els.video.pause();
      saveProgress(true, false);
      if (typeof openItemOnDesktop === 'function') openItemOnDesktop(item, sec);
    });
    root.querySelector('[data-vp="fullscreen"]').addEventListener('click', function () { setMoreMenuOpen(false); toggleFullscreen(); });
    root.querySelector('[data-vp="fs-btn"]').addEventListener('click', toggleFullscreen);
    var triggerDownloadActive = function () {
      var item = getActiveItem();
      if (!item) return;
      if (typeof downloadItem === 'function') { downloadItem(item); return; }
      var dlUrl = getBackendOrigin() + '/api/v1/storage/download?path=' + encodeURIComponent(item.relative_path);
      if (typeof withAuthToken === 'function') dlUrl = withAuthToken(dlUrl);
      window.open(dlUrl, '_blank', 'noopener');
    };
    root.querySelector('[data-vp="download"]').addEventListener('click', triggerDownloadActive);
    var retryBtn = root.querySelector('[data-vp="retry"]');
    if (retryBtn) {
      retryBtn.addEventListener('click', function () {
        var item = getActiveItem();
        if (!item) return;
        if (state.els.errorCard) state.els.errorCard.classList.remove('is-visible');
        loadVideoAt(state.currentIndex, Math.max(0, getEffectiveCurrentTime()));
      });
    }
    root.querySelector('[data-vp="menu-download"]').addEventListener('click', function () {
      setMoreMenuOpen(false);
      triggerDownloadActive();
    });
    state.els.infoRow.addEventListener('click', function () {
      setMoreMenuOpen(false);
      var item = getActiveItem();
      if (item && typeof openMediaInfoModal === 'function') {
        if (typeof pushSpaOverlayState === 'function') pushSpaOverlayState('media-info');
        openMediaInfoModal(item);
      }
    });
    state.els.shareRow.addEventListener('click', function () {
      setMoreMenuOpen(false);
      var item = getActiveItem();
      if (item && typeof openShareModal === 'function') {
        try { state.els.video.pause(); } catch (_) {}
        if (typeof pushSpaOverlayState === 'function') pushSpaOverlayState('share-modal');
        openShareModal(item);
      }
    });
    state.els.deleteRow.addEventListener('click', function () {
      setMoreMenuOpen(false);
      var item = getActiveItem();
      if (item && typeof openDeleteConfirm === 'function') {
        try { state.els.video.pause(); } catch (_) {}
        openDeleteConfirm(item);
      }
    });
    state.els.playBtn.addEventListener('click', togglePlayPause);
    state.els.prevBtn.addEventListener('click', function () {
      if (state.inlineMode && state.inlineCallbacks && typeof state.inlineCallbacks.onNavigate === 'function') {
        if (state.inlineCallbacks.canPrev) { saveProgress(true, false); state.inlineCallbacks.onNavigate(-1); }
        else showHud('First item');
        return;
      }
      if (state.currentIndex > 0) { saveProgress(true, false); loadVideoAt(state.currentIndex - 1, 0); }
      else showHud('First video in folder');
    });
    state.els.nextBtn.addEventListener('click', function () {
      if (state.inlineMode && state.inlineCallbacks && typeof state.inlineCallbacks.onNavigate === 'function') {
        if (state.inlineCallbacks.canNext) { saveProgress(true, false); state.inlineCallbacks.onNavigate(1); }
        else showHud('Last item');
        return;
      }
      if (state.currentIndex < state.playlist.length - 1) { saveProgress(true, false); loadVideoAt(state.currentIndex + 1, 0); }
      else showHud('Last video in folder');
    });

    state.els.seek.addEventListener('input', function () {
      state.isScrubbing = true;
      var dur = getEffectiveDuration();
      var pct = Number(state.els.seek.value) / 1000;
      state.seekProgressFrac = Math.max(0, Math.min(1, pct));
      state.els.seek.style.setProperty('--vp-progress', (pct * 100).toFixed(2) + '%');
      if (dur > 0 && state.els.elapsed) state.els.elapsed.textContent = formatTime(dur * pct);
      if (state.hideTimer) clearTimeout(state.hideTimer);
      kickWaveDraw();
    });
    state.els.seek.addEventListener('change', function () {
      var dur = getEffectiveDuration();
      state.isScrubbing = false;
      var pct = Number(state.els.seek.value) / 1000;
      state.seekProgressFrac = Math.max(0, Math.min(1, pct));
      if (dur > 0) seekToAbsolute(dur * pct);
      kickWaveDraw();
      scheduleAutoHide();
    });

    var v = state.els.video;
    v.addEventListener('waiting', function () { setLoading(true); });
    v.addEventListener('loadstart', function () { setLoading(true); });
    v.addEventListener('canplay', function () { setLoading(false); updateProgressUi(); });
    v.addEventListener('playing', function () { setLoading(false); syncPlayPauseUi(); kickWaveDraw(); scheduleAutoHide(); });
    v.addEventListener('pause', function () { syncPlayPauseUi(); setControlsVisible(true); kickWaveDraw(); saveProgress(true, false); });
    v.addEventListener('timeupdate', updateProgressUi);
    v.addEventListener('loadedmetadata', updateProgressUi);
    v.addEventListener('ended', function () {
      syncPlayPauseUi();
      kickWaveDraw();
      saveProgress(true, false);
      if (state.loopEnabled && isHybridMode()) {
        seekToAbsolute(0, true);
      } else if (!state.loopEnabled && state.inlineMode && state.inlineCallbacks && state.inlineCallbacks.canNext && typeof state.inlineCallbacks.onNavigate === 'function') {
        state.inlineCallbacks.onNavigate(1);
      } else if (!state.loopEnabled && state.currentIndex < state.playlist.length - 1) {
        loadVideoAt(state.currentIndex + 1, 0);
      } else {
        setControlsVisible(true);
      }
    });
    v.addEventListener('error', function () {
      if (!state.open || !v.getAttribute('src')) return;
      var item = getActiveItem();
      if (item && state.streamMode === 'direct' && !state.authFallbackTried && !state.directFallbackTried) {
        state.authFallbackTried = true;
        state.directFallbackTried = true;
        startStream(item, state.loadSeq, 'direct', state.activeAudioIdx, getEffectiveCurrentTime(), true, true);
        return;
      }
      if (item && state.streamMode !== 'transcode' && !state.hybridFallbackTried) {
        state.hybridFallbackTried = true;
        showHud('Switching to compatible stream...', 2000);
        startStream(item, state.loadSeq, 'transcode', state.activeAudioIdx, getEffectiveCurrentTime(), true, true);
        return;
      }
      if (item && state.streamMode !== 'direct' && !state.directFallbackTried) {
        state.directFallbackTried = true;
        state.authFallbackTried = true;
        showHud('Retrying direct stream...', 1800);
        startStream(item, state.loadSeq, 'direct', state.activeAudioIdx, getEffectiveCurrentTime(), true, true);
        return;
      }
      setLoading(false);
      if (state.els.errorDetail) {
        var errCode = (v.error && v.error.code) ? v.error.code : 0;
        var errNames = { 1: 'ABORTED', 2: 'NETWORK', 3: 'DECODE', 4: 'SRC_NOT_SUPPORTED' };
        var p = state.probeInfo || {};
        var aCodec = (Array.isArray(p.audio_tracks) && p.audio_tracks[0] && p.audio_tracks[0].codec) ? p.audio_tracks[0].codec : '-';
        var baseDiag = 'mode=' + state.streamMode + ' | err=' + (errNames[errCode] || errCode) +
          ' | v=' + (p.video_codec || '-') + ' a=' + aCodec +
          ' | probe=' + (p.playback_mode || '-');
        state.els.errorDetail.textContent = baseDiag;
        if (state.lastStreamUrl) {
          abortDiagFetch();
          var diagSeq = state.loadSeq;
          var diagUrl = state.lastStreamUrl;
          var diagCtrl = typeof AbortController === 'function' ? new AbortController() : null;
          state.diagAbortCtrl = diagCtrl;
          var diagOpts = { headers: { Range: 'bytes=0-1' } };
          if (diagCtrl) diagOpts.signal = diagCtrl.signal;
          fetch(diagUrl, diagOpts)
            .then(function (r) {
              var ct = r.headers.get('content-type') || '';
              if (diagSeq !== state.loadSeq || !state.els.errorDetail) {
                try { if (r.body && typeof r.body.cancel === 'function') r.body.cancel().catch(function () {}); } catch (_) {}
                if (diagCtrl) { try { diagCtrl.abort(); } catch (_) {} }
                return;
              }
              if (!r.ok) {
                return r.text().then(function (txt) {
                  if (diagSeq !== state.loadSeq || !state.els.errorDetail) return;
                  var extraMsg = '';
                  try {
                    var j = JSON.parse(txt);
                    if (j && j.detail) extraMsg = ' · ' + String(j.detail).slice(0, 120);
                  } catch (_) {}
                  state.els.errorDetail.textContent = baseDiag + ' | HTTP ' + r.status + extraMsg;
                });
              }
              state.els.errorDetail.textContent = baseDiag + ' | HTTP ' + r.status + (ct ? ' (' + ct.split(';')[0] + ')' : '');
              try { if (r.body && typeof r.body.cancel === 'function') r.body.cancel().catch(function () {}); } catch (_) {}
              if (diagCtrl) { try { diagCtrl.abort(); } catch (_) {} }
            })
            .catch(function (fe) {
              if (fe && fe.name === 'AbortError') return;
              if (diagSeq !== state.loadSeq || !state.els.errorDetail) return;
              state.els.errorDetail.textContent = baseDiag + ' | net=' + (fe && fe.message ? fe.message : 'failed');
            })
            .then(function () {
              if (state.diagAbortCtrl === diagCtrl) state.diagAbortCtrl = null;
            });
        }
      }
      if (state.els.errorCard) state.els.errorCard.classList.add('is-visible');
      setControlsVisible(true);
    });

    window.addEventListener('pagehide', function () {
      if (state.open) saveProgress(true, true);
    });
    document.addEventListener('visibilitychange', function () {
      if (document.hidden) stopWaveLoop();
      else if (state.open && state.controlsVisible) kickWaveDraw();
    });

    document.addEventListener('keydown', function (ev) {
      if (!state.open) return;
      var tag = (ev.target && ev.target.tagName) ? ev.target.tagName.toUpperCase() : '';
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
      var k = ev.key;
      if (k === 'Escape') { handleBack(); return; }
      if ((ev.shiftKey && k === 'ArrowLeft') || k === 'p' || k === 'P') {
        if (state.inlineMode && state.inlineCallbacks && state.inlineCallbacks.canPrev && typeof state.inlineCallbacks.onNavigate === 'function') {
          ev.preventDefault();
          saveProgress(true, false);
          state.inlineCallbacks.onNavigate(-1);
          return;
        }
      } else if ((ev.shiftKey && k === 'ArrowRight') || k === 'n' || k === 'N') {
        if (state.inlineMode && state.inlineCallbacks && state.inlineCallbacks.canNext && typeof state.inlineCallbacks.onNavigate === 'function') {
          ev.preventDefault();
          saveProgress(true, false);
          state.inlineCallbacks.onNavigate(1);
          return;
        }
      }
      if (k === ' ' || k === 'k' || k === 'K') { ev.preventDefault(); togglePlayPause(); }
      else if (k === 'ArrowLeft') { ev.preventDefault(); seekByDelta(-5); }
      else if (k === 'j' || k === 'J') { seekByDelta(-10); }
      else if (k === 'ArrowRight') { ev.preventDefault(); seekByDelta(5); }
      else if (k === 'l' || k === 'L') { seekByDelta(10); }
      else if (k === 'ArrowUp') { ev.preventDefault(); v.volume = Math.min(1, Math.round((v.volume + 0.1) * 10) / 10); showHud('Volume: ' + Math.round(v.volume * 100) + '%'); }
      else if (k === 'ArrowDown') { ev.preventDefault(); v.volume = Math.max(0, Math.round((v.volume - 0.1) * 10) / 10); showHud('Volume: ' + Math.round(v.volume * 100) + '%'); }
      else if (k === 'm' || k === 'M') { v.muted = !v.muted; showHud(v.muted ? 'Muted' : 'Unmuted'); }
      else if (k === 'f' || k === 'F') { toggleFullscreen(); }
      else if (k === 'c' || k === 'C') {
        state.subEnabled = !state.subEnabled;
        writePref(SUB_ENABLED_KEY, state.subEnabled ? '1' : '0');
        if (state.subEnabled) {
          var pick = state.activeSubIdx >= 0 ? state.activeSubIdx : pickPreferredSubtitleIndex(state.subtitleTracks);
          if (pick >= 0) applySubtitleTrack(pick, false);
          else showHud('No subtitles found');
        } else {
          clearVideoTracks();
          syncSubtitleBtnUi();
          showHud('Subtitles: Off');
        }
      } else if (k === '<') {
        var idxD = SPEED_OPTIONS.indexOf(state.playbackRate);
        if (idxD > 0) { state.playbackRate = SPEED_OPTIONS[idxD - 1]; syncSpeedUi(); showHud('Speed: ' + state.playbackRate + 'x'); }
      } else if (k === '>') {
        var idxU = SPEED_OPTIONS.indexOf(state.playbackRate);
        if (idxU >= 0 && idxU < SPEED_OPTIONS.length - 1) { state.playbackRate = SPEED_OPTIONS[idxU + 1]; syncSpeedUi(); showHud('Speed: ' + state.playbackRate + 'x'); }
      }
    });
  }

  function handleBack() {
    if (!state.open) return false;
    if (state.activeSheet) { closeSheets(); return true; }
    if (state.moreMenuOpen) { setMoreMenuOpen(false); return true; }
    close();
    return true;
  }

  function applyPrefsAndSync() {
    state.loopEnabled = readBoolPref(LOOP_PREF_KEY, false);
    state.subEnabled = readBoolPref(SUB_ENABLED_KEY, true);
    state.preferredSubLang = readStrPref(SUB_LANG_KEY);
    state.subSizeIdx = readIntPref(SUB_SIZE_KEY, 1, 0, 3);
    state.subStyleIdx = readIntPref(SUB_STYLE_KEY, 0, 0, 2);
    applySubtitleAppearanceClasses();
    syncLoopUi();
    syncSpeedUi();
  }

  function unmountInline() {
    if (!state.inlineMode) return;
    stopWaveLoop();
    abortDiagFetch();
    resetInlineControlsDragStyle();
    saveProgress(true, false);
    state.open = false;
    state.loadSeq += 1;
    if (state.saveTimer) { clearInterval(state.saveTimer); state.saveTimer = null; }
    if (state.hideTimer) { clearTimeout(state.hideTimer); state.hideTimer = null; }
    closeSheets();
    setMoreMenuOpen(false);
    clearVideoTracks();
    if (state.els.unmutePill) state.els.unmutePill.classList.remove('is-visible');
    if (state.els.video) {
      try { state.els.video.pause(); state.els.video.removeAttribute('src'); state.els.video.load(); } catch (_) {}
    }
    if (document.fullscreenElement && document.exitFullscreen) {
      try { document.exitFullscreen().catch(function () {}); } catch (_) {}
    }
    if (state.els.overlay) {
      state.els.overlay.classList.remove('is-inline', 'is-open');
      if (state.els.overlay.parentNode !== document.body) {
        document.body.appendChild(state.els.overlay);
      }
    }
    state.inlineMode = false;
    state.inlineHostEl = null;
    state.inlineCallbacks = null;
  }

  function mountInline(containerEl, item, opts) {
    if (!containerEl || !item || !item.relative_path) return;
    mountDom();
    if (state.inlineMode) {
      if (state.saveTimer) { clearInterval(state.saveTimer); state.saveTimer = null; }
      if (state.hideTimer) { clearTimeout(state.hideTimer); state.hideTimer = null; }
      closeSheets();
      setMoreMenuOpen(false);
      clearVideoTracks();
    }
    applyPrefsAndSync();
    state.inlineMode = true;
    state.inlineHostEl = containerEl;
    state.inlineCallbacks = opts || {};
    state.playlist = [item];
    state.open = true;
    containerEl.appendChild(state.els.overlay);
    state.els.overlay.classList.add('is-inline', 'is-open');

    if (state.saveTimer) clearInterval(state.saveTimer);
    state.saveTimer = setInterval(function () {
      if (state.open && state.els.video && !state.els.video.paused) saveProgress(false, false);
    }, PROGRESS_SAVE_INTERVAL_MS);

    loadVideoAt(0, opts && opts.startSeconds ? Number(opts.startSeconds) : 0);
  }

  function open(item, playlist, opts) {
    if (!item || !item.relative_path) return;
    mountDom();
    if (state.inlineMode) unmountInline();
    if (state.els.overlay && state.els.overlay.parentNode !== document.body) {
      document.body.appendChild(state.els.overlay);
    }
    applyPrefsAndSync();

    var list = Array.isArray(playlist) && playlist.length ? playlist.slice() : [item];
    var startIdx = list.findIndex(function (x) { return x && x.relative_path === item.relative_path; });
    if (startIdx < 0) { list.unshift(item); startIdx = 0; }
    state.playlist = list;
    state.open = true;
    state.els.overlay.classList.remove('is-inline');
    state.els.overlay.classList.add('is-open');
    document.documentElement.classList.add('is-video-player-open');
    notifyScrollLock();

    if (state.saveTimer) clearInterval(state.saveTimer);
    state.saveTimer = setInterval(function () {
      if (state.open && state.els.video && !state.els.video.paused) saveProgress(false, false);
    }, PROGRESS_SAVE_INTERVAL_MS);

    loadVideoAt(startIdx, opts && opts.startSeconds ? Number(opts.startSeconds) : 0);
  }

  function close() {
    if (!state.open) return;
    if (state.inlineMode) {
      var cb = state.inlineCallbacks && typeof state.inlineCallbacks.onClose === 'function'
        ? state.inlineCallbacks.onClose
        : null;
      if (cb) {
        cb();
        return;
      }
      unmountInline();
      return;
    }
    stopWaveLoop();
    abortDiagFetch();
    saveProgress(true, false);
    state.open = false;
    state.loadSeq += 1;
    if (state.saveTimer) { clearInterval(state.saveTimer); state.saveTimer = null; }
    if (state.hideTimer) { clearTimeout(state.hideTimer); state.hideTimer = null; }
    closeSheets();
    setMoreMenuOpen(false);
    clearVideoTracks();
    if (state.els.unmutePill) state.els.unmutePill.classList.remove('is-visible');
    if (state.els.video) {
      try { state.els.video.pause(); state.els.video.removeAttribute('src'); state.els.video.load(); } catch (_) {}
    }
    if (document.fullscreenElement && document.exitFullscreen) {
      try { document.exitFullscreen().catch(function () {}); } catch (_) {}
    }
    state.els.overlay.classList.remove('is-open');
    document.documentElement.classList.remove('is-video-player-open');
    notifyScrollLock();
  }

  function isOpen() {
    return Boolean(state.open);
  }

  window.VideoPlayerUI = {
    open: open,
    close: close,
    mountInline: mountInline,
    unmountInline: unmountInline,
    isOpen: isOpen,
    handleBack: handleBack
  };
})();
