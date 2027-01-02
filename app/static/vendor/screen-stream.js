/* =====================================================================
   My-Server Screen Stream (Remote PC & Remote Phone)
   Full-Page Workspace View (#screenStreamView) + WebRTC Viewer
   Matches #docScannerView / #backupView / Tools (ZERO bottom sheets).
   100% isolated from legacy Python Remote Control (#remoteTouchpadModal).
   ===================================================================== */
(function () {
  'use strict';

  var VIEW_ID = 'screenStreamView';
  var VIEWER_ID = 'screenStreamViewer';
  var ARMED_MS = 2400;
  var PIN_TTL_DEFAULT = 180;
  var CONFIRM_TTL_DEFAULT = 45;

  var _mounted = false;
  var _activeSubTab = 'remote_pc'; // 'remote_pc' | 'mirror_hp'
  var _targets = [];
  var _trustedPeers = [];
  var _pinTimer = null;
  var _pinExpiresAt = 0;
  var _pinValue = '';
  var _pinMode = 'view_only';
  var _pinKind = 'guest';
  var _confirmTimer = null;
  var _pendingConfirm = null;
  var _activeSession = null;
  var _hostStatus = null;
  var _androidHostStatus = null;
  var _hostSettingsMap = {}; // host_device_id -> { require_pin_every_session, allow_guest_pin, ... }
  var _inlinePinTargetId = '';
  var _inlinePinError = '';
  var _targetsError = '';
  var _pollTimer = null;
  var _armedKey = '';
  var _armedTimer = null;
  var _feedback = { text: '', tone: '' };
  var _guestWaiting = false;

  // Multi-Window App Picker state (Remote Phone Turbo Mode)
  var _appsPhoneId = '';
  var _appsPhoneName = '';
  var _appsList = [];
  var _appsIcons = {}; // packageName -> base64 PNG
  var _appsSearch = '';
  var _appsLoading = false;
  var _appsError = '';
  var _appsRequestId = '';
  var _appsIconQueue = [];
  var _appsIconInFlight = false;
  var _appsLaunchingPkg = '';
  var _appsLaunchStreamId = '';
  var _appsLaunchTimer = null;

  // Viewer WebRTC state
  var _viewerPc = null;
  var _viewerWs = null;
  var _hubWs = null;
  var _viewerInputDc = null;
  var _viewerInputReliableDc = null;
  var _viewerTelemetryDc = null;
  var _viewerSessionId = '';
  var _viewerOfferSent = false;
  var _viewerPendingIce = [];
  var _viewerWsReconnectTimer = null;
  var _viewerWsReconnectAttempts = 0;
  var _viewerIceRestartTimer = null;
  var _viewerIceRestartAttempts = 0;
  var _viewerLastIceRestartAt = 0;
  var _viewerStream = null;
  var _viewerAutoMuted = false;
  var _viewerAudioEnabled = true;
  var _viewerErrorBanner = '';
  var _viewerResizeMode = 'fit'; // 'fit' (default, matches main phone window) | 'flex' (send display_resize)
  var _viewerResizeObserver = null;
  var _viewerResizeWindowListener = null;
  var _viewerResizeDebounceTimer = null;
  var _viewerInitialAutoFitDone = false;
  var _viewerSuppressResizeUntil = 0;
  var _viewerLastSentResizeKey = '';
  var _viewerStatsTimer = null;
  var _viewerHeartbeatTimer = null;
  var _viewerSeq = 1;
  var _viewerTarget = null;
  var _viewerHudVisible = true;
  var _viewerChromeHidden = false;
  var _viewerInputMode = 'abs'; // 'abs' | 'rel'
  var _viewerPrivacyPaused = false;
  var _viewerPhoneScreenOff = false;
  var _viewerMonitors = [];
  var _viewerSelectedMonitorId = '';
  var _viewerHeldMouse = {};
  var _viewerHeldKeys = {};
  var _viewerHeldTouches = {};
  var MAX_VIEWER_TOUCHES = 10;
  var _viewerIsFullscreen = false;
  var _viewerPointerLocked = false;
  var _viewerManualUnlock = false;
  var _viewerPointerLockAt = 0;
  var _viewerHintTimer = null;
  var JS_LOG_MAX = 150;
  var JS_LOG_STORAGE_KEY = 'myserver_screen_stream_logs_v1';
  var _desktopClearedLogsSnapshot = [];
  var _viewerLastCaptureLogged = null;

  function loadPersistedClientLogs() {
    try {
      if (typeof window === 'undefined' || !window.localStorage) return [];
      var raw = window.localStorage.getItem(JS_LOG_STORAGE_KEY);
      if (!raw) return [];
      var parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) return [];
      var out = parsed.filter(function (item) { return typeof item === 'string' && item.trim().length > 0; });
      if (out.length > JS_LOG_MAX) out = out.slice(out.length - JS_LOG_MAX);
      return out;
    } catch (_) {
      return [];
    }
  }

  function savePersistedClientLogs(list) {
    try {
      if (typeof window === 'undefined' || !window.localStorage) return;
      var trimmed = Array.isArray(list) ? list.slice(-JS_LOG_MAX) : [];
      window.localStorage.setItem(JS_LOG_STORAGE_KEY, JSON.stringify(trimmed));
    } catch (_) {}
  }

  var _jsLogs = loadPersistedClientLogs();

  function pushClientLog(tag, msg) {
    try {
      var d = new Date();
      var pad = function (n, w) {
        var s = String(n);
        while (s.length < w) s = '0' + s;
        return s;
      };
      var ts = pad(d.getHours(), 2) + ':' + pad(d.getMinutes(), 2) + ':' + pad(d.getSeconds(), 2) + '.' + pad(d.getMilliseconds(), 3);
      var clean = String(msg == null ? '' : msg).replace(/[\r\n]+/g, ' ').trim().slice(0, 420);
      if (!clean) return;
      var merged = loadPersistedClientLogs();
      if (!merged.length && _jsLogs.length) merged = _jsLogs.slice();
      merged.push('[' + ts + '] [js:' + tag + '] ' + clean);
      if (merged.length > JS_LOG_MAX) merged.splice(0, merged.length - JS_LOG_MAX);
      _jsLogs = merged;
      savePersistedClientLogs(_jsLogs);
    } catch (_) {}
  }

  function getRemotePhoneShortcuts() {
    return [
      { keys: 'Alt + H', label: t('Home', 'Beranda (Home)') },
      { keys: 'Alt + B', label: t('Back', 'Kembali (Back)') },
      { keys: 'Alt + S', label: t('App Switch / Recents', 'Aplikasi Terbaru') },
      { keys: 'Alt + M', label: t('Menu Key', 'Tombol Menu') },
      { keys: 'Alt + ↑', label: t('Volume Up', 'Volume Naik') },
      { keys: 'Alt + ↓', label: t('Volume Down', 'Volume Turun') },
      { keys: 'Alt + Shift + M', label: t('Mute / Unmute Volume', 'Bisukan Volume') },
      { keys: 'Alt + Space', label: t('Play / Pause Media', 'Putar / Jeda Media') },
      { keys: 'Alt + P', label: t('Power Button', 'Tombol Daya') },
      { keys: 'Alt + O', label: t('Screen Off / On', 'Matikan / Nyalakan Layar') },
      { keys: 'Alt + N', label: t('Expand Notifications', 'Buka Notifikasi') },
      { keys: 'Alt + Shift + N', label: t('Quick Settings Panel', 'Panel Pengaturan Cepat') },
      { keys: 'Alt + Shift + C', label: t('Collapse Panels', 'Tutup Panel') },
      { keys: 'Alt + R', label: t('Rotate Device', 'Putar Layar') },
      { keys: 'Alt + Shift + P', label: t('Privacy Pause', 'Jeda Privasi') },
      { keys: 'Alt + Shift + A', label: t('Audio Stream On/Off', 'Audio Stream Nyala/Mati') },
      { keys: 'Alt + F / F11', label: t('Hide / Show Controls', 'Sembunyikan / Tampilkan Kontrol') },
      { keys: 'Alt + Shift + H', label: t('Toggle HUD Stats', 'Tampilkan / Sembunyikan HUD') },
      { keys: 'Alt + /', label: t('Shortcuts Help', 'Daftar Shortcut') }
    ];
  }

  function getRemotePcShortcuts() {
    return [
      { keys: 'Ctrl + Alt + Shift + Q', label: t('Exit stream & unlock cursor', 'Keluar stream & lepas kursor') },
      { keys: 'Ctrl + Alt + Shift + Z', label: t('Lock / unlock cursor & keyboard', 'Kunci / lepas kursor & keyboard') },
      { keys: 'Ctrl + Alt + Shift + F', label: t('Toggle true fullscreen', 'Mode layar penuh penuh') },
      { keys: 'Ctrl + Alt + Shift + H', label: t('Toggle HUD stats', 'Tampilkan / sembunyikan HUD') },
      { keys: 'Alt + F / F11', label: t('Controls toggle (when unlocked)', 'Tampil / sembunyi kontrol (saat tidak terkunci)') },
      { keys: 'Alt + Shift + H', label: t('Toggle HUD Stats', 'Tampilkan / Sembunyikan HUD') },
      { keys: 'Alt + /', label: t('Shortcuts Help', 'Daftar Shortcut') },
      { keys: 'Esc / Win / Alt+Tab / Alt+F4', label: t('Forwarded to PC (Desktop app when locked)', 'Diteruskan ke PC (Desktop saat terkunci)') }
    ];
  }
  var _viewerPrevBytes = 0;
  var _viewerPrevStatsTs = 0;
  var _viewerPrevFrames = 0;
  var _viewerConnectedAt = 0;
  var _viewerLastVideoAspectKey = '';
  var _viewerLastStats = {
    route_tier: 'lan',
    fps: 0,
    net_rtt_ms: 0,
    jitter_ms: 0,
    packet_loss_pct: 0,
    bitrate_kbps: 0,
    codec: 'H.264',
    host_codec: '',
    capture_ms: 0,
    encode_ms: 0,
    gpu: ''
  };

  function resetViewerStats() {
    _viewerPrevBytes = 0;
    _viewerPrevStatsTs = 0;
    _viewerPrevFrames = 0;
    _viewerConnectedAt = 0;
    _viewerLastVideoAspectKey = '';
    _viewerLastStats = {
      route_tier: 'lan',
      fps: 0,
      net_rtt_ms: 0,
      jitter_ms: 0,
      packet_loss_pct: 0,
      bitrate_kbps: 0,
      codec: 'H.264',
      host_codec: '',
      capture_ms: 0,
      encode_ms: 0,
      gpu: ''
    };
  }

  function viewerIcon(kind) {
    var s = 'width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"';
    if (kind === 'back') return '<svg ' + s + '><path d="m15 18-6-6 6-6"/></svg>';
    if (kind === 'home') return '<svg ' + s + '><circle cx="12" cy="12" r="7"/></svg>';
    if (kind === 'recents') return '<svg ' + s + '><rect x="5" y="5" width="14" height="14" rx="2.5"/></svg>';
    if (kind === 'vol_down') return '<svg ' + s + '><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/></svg>';
    if (kind === 'vol_up') return '<svg ' + s + '><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/><path d="M19.1 5a10 10 0 0 1 0 14"/></svg>';
    if (kind === 'audio_off') return '<svg ' + s + '><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><line x1="22" y1="9" x2="16" y2="15"/><line x1="16" y1="9" x2="22" y2="15"/></svg>';
    if (kind === 'fit') return '<svg ' + s + '><polyline points="4 14 10 14 10 20"/><polyline points="20 10 14 10 14 4"/><line x1="14" y1="10" x2="21" y2="3"/><line x1="3" y1="21" x2="10" y2="14"/></svg>';
    if (kind === 'flex') return '<svg ' + s + '><polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><line x1="21" y1="3" x2="14" y2="10"/><line x1="3" y1="21" x2="10" y2="14"/></svg>';
    if (kind === 'screen_off') return '<svg ' + s + '><rect x="6.5" y="2.5" width="11" height="19" rx="2.5"/><line x1="12" y1="18" x2="12.01" y2="18"/><line x1="3" y1="3" x2="21" y2="21"/></svg>';
    if (kind === 'screen_on') return '<svg ' + s + '><rect x="6.5" y="2.5" width="11" height="19" rx="2.5"/><line x1="12" y1="18" x2="12.01" y2="18"/></svg>';
    if (kind === 'privacy_off') return '<svg ' + s + '><path d="M17.94 17.94A10.94 10.94 0 0 1 12 20C7 20 2.73 16.11 1 12c.74-1.76 1.91-3.36 3.38-4.62"/><path d="M9.9 4.24A9.12 9.12 0 0 1 12 4c5 0 9.27 3.89 11 8a18.5 18.5 0 0 1-2.16 3.19"/><path d="m1 1 22 22"/><path d="M14.12 14.12a3 3 0 1 1-4.24-4.24"/></svg>';
    if (kind === 'privacy_on') return '<svg ' + s + '><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>';
    if (kind === 'hud') return '<svg ' + s + '><polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/></svg>';
    if (kind === 'direct') return '<svg ' + s + '><path d="m4 4 7.07 17 2.51-7.39L21 11.07z"/></svg>';
    if (kind === 'trackpad') return '<svg ' + s + '><rect x="3" y="4" width="18" height="16" rx="2.5"/><line x1="3" y1="15" x2="21" y2="15"/><line x1="12" y1="15" x2="12" y2="20"/></svg>';
    if (kind === 'stop') return '<svg ' + s + '><rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor" stroke="none"/></svg>';
    if (kind === 'chrome_hide') return '<svg ' + s + '><path d="M8 3H5a2 2 0 0 0-2 2v3"/><path d="M21 8V5a2 2 0 0 0-2-2h-3"/><path d="M3 16v3a2 2 0 0 0 2 2h3"/><path d="M16 21h3a2 2 0 0 0 2-2v-3"/></svg>';
    if (kind === 'chrome_show') return '<svg ' + s + '><rect x="3" y="4" width="18" height="16" rx="2.5"/><line x1="3" y1="9" x2="21" y2="9"/><line x1="3" y1="15" x2="21" y2="15"/></svg>';
    if (kind === 'menu') return '<svg ' + s + '><line x1="4" y1="7" x2="20" y2="7"/><line x1="4" y1="12" x2="20" y2="12"/><line x1="4" y1="17" x2="20" y2="17"/></svg>';
    if (kind === 'bell') return '<svg ' + s + '><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg>';
    if (kind === 'rotate') return '<svg ' + s + '><path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/></svg>';
    if (kind === 'power') return '<svg ' + s + '><path d="M12 2v10"/><path d="M18.36 6.64a9 9 0 1 1-12.73 0"/></svg>';
    if (kind === 'keyboard') return '<svg ' + s + '><rect x="2" y="5" width="20" height="14" rx="2.5"/><line x1="6" y1="9" x2="6.01" y2="9"/><line x1="10" y1="9" x2="10.01" y2="9"/><line x1="14" y1="9" x2="14.01" y2="9"/><line x1="18" y1="9" x2="18.01" y2="9"/><line x1="6" y1="13" x2="6.01" y2="13"/><line x1="18" y1="13" x2="18.01" y2="13"/><line x1="8" y1="15" x2="16" y2="15"/></svg>';
    if (kind === 'esc') return '<svg ' + s + '><rect x="2" y="5" width="20" height="14" rx="3"/><text x="12" y="14.6" font-family="ui-monospace,SFMono-Regular,Menlo,monospace" font-size="6.8" font-weight="800" text-anchor="middle" fill="currentColor" stroke="none" letter-spacing="0.2">ESC</text></svg>';
    if (kind === 'win') return '<svg ' + s + '><rect x="3" y="3" width="8" height="8" rx="1.5"/><rect x="13" y="3" width="8" height="8" rx="1.5"/><rect x="3" y="13" width="8" height="8" rx="1.5"/><rect x="13" y="13" width="8" height="8" rx="1.5"/></svg>';
    if (kind === 'alttab') return '<svg ' + s + '><rect x="3" y="7" width="13" height="11" rx="2"/><path d="M8 7V5a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-3"/></svg>';
    if (kind === 'release') return '<svg ' + s + '><rect x="3" y="11" width="18" height="10" rx="2"/><path d="M7 11V7a5 5 0 0 1 9.9-1"/></svg>';
    if (kind === 'fullscreen_enter') return '<svg ' + s + '><polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><line x1="21" y1="3" x2="14" y2="10"/><line x1="3" y1="21" x2="10" y2="14"/></svg>';
    if (kind === 'fullscreen_exit') return '<svg ' + s + '><polyline points="4 14 10 14 10 20"/><polyline points="20 10 14 10 14 4"/><line x1="14" y1="10" x2="21" y2="3"/><line x1="3" y1="21" x2="10" y2="14"/></svg>';
    if (kind === 'lock') return '<svg ' + s + '><rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg>';
    if (kind === 'unlock') return '<svg ' + s + '><rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 7.9-1"/></svg>';
    return '';
  }

  function applyViewerChromeHidden() {
    var viewer = document.getElementById(VIEWER_ID);
    if (viewer) viewer.classList.toggle('is-chrome-hidden', _viewerChromeHidden);
    var restoreBtn = document.getElementById('btnSsViewerChromeRestore');
    if (restoreBtn) restoreBtn.hidden = !_viewerChromeHidden;
    var hideBtn = document.getElementById('btnSsViewerChromeToggle');
    if (hideBtn) {
      hideBtn.setAttribute('aria-pressed', _viewerChromeHidden ? 'true' : 'false');
      var cLabel = _viewerChromeHidden ? t('Show controls (Alt+F)', 'Tampilkan tombol kontrol (Alt+F)') : t('Hide controls (Alt+F)', 'Sembunyikan tombol kontrol (Alt+F)');
      hideBtn.title = cLabel;
      hideBtn.setAttribute('aria-label', cLabel);
      hideBtn.innerHTML = viewerIcon(_viewerChromeHidden ? 'chrome_show' : 'chrome_hide');
    }
    var restoreTitle = t('Show controls (Alt+F)', 'Tampilkan tombol kontrol (Alt+F)');
    if (restoreBtn) {
      restoreBtn.title = restoreTitle;
      restoreBtn.setAttribute('aria-label', restoreTitle);
    }
  }

  function applyViewerDisplayPowerUi() {
    var btn = document.getElementById('btnSsDisplayPower');
    if (!btn) return;
    btn.classList.toggle('is-active', _viewerPhoneScreenOff);
    btn.setAttribute('aria-pressed', _viewerPhoneScreenOff ? 'true' : 'false');
    var label = _viewerPhoneScreenOff ? t('Screen On (Alt+O)', 'Nyalakan Layar (Alt+O)') : t('Screen Off (Alt+O)', 'Matikan Layar (Alt+O)');
    btn.title = label;
    btn.setAttribute('aria-label', label);
    btn.innerHTML = viewerIcon(_viewerPhoneScreenOff ? 'screen_on' : 'screen_off');
  }

  function setViewerPhoneScreenOff(off) {
    _viewerPhoneScreenOff = Boolean(off);
    applyViewerDisplayPowerUi();
    var sid = _viewerSessionId || (_activeSession && _activeSession.session_id) || '';
    if (_viewerWs && _viewerWs.readyState === 1 && sid) {
      try {
        _viewerWs.send(JSON.stringify({
          type: 'display_power',
          session_id: sid,
          on: !_viewerPhoneScreenOff
        }));
      } catch (_) {}
    }
  }

  function restorePhoneScreenIfOff() {
    if (!_viewerPhoneScreenOff) return;
    var sid = _viewerSessionId || (_activeSession && _activeSession.session_id) || '';
    _viewerPhoneScreenOff = false;
    applyViewerDisplayPowerUi();
    if (_viewerWs && _viewerWs.readyState === 1 && sid) {
      try {
        _viewerWs.send(JSON.stringify({
          type: 'display_power',
          session_id: sid,
          on: true
        }));
      } catch (_) {}
    }
  }

  function applyViewerPrivacyCurtain() {
    var placeholder = document.getElementById('ssViewerPlaceholder');
    var stateText = document.getElementById('ssViewerStateText');
    var stateSub = document.getElementById('ssViewerStateSub');
    var vid = document.getElementById('ssViewerVideo');
    var pBtn = document.getElementById('btnSsPrivacyPause');
    if (pBtn) {
      pBtn.classList.toggle('is-active', _viewerPrivacyPaused);
      pBtn.setAttribute('aria-pressed', _viewerPrivacyPaused ? 'true' : 'false');
      var pLabel = _viewerPrivacyPaused ? t('Resume Screen', 'Lanjutkan Layar') : t('Privacy Pause', 'Jeda Privasi');
      pBtn.title = pLabel;
      pBtn.setAttribute('aria-label', pLabel);
      pBtn.innerHTML = viewerIcon(_viewerPrivacyPaused ? 'privacy_on' : 'privacy_off');
    }
    if (_viewerPrivacyPaused) {
      if (placeholder) placeholder.hidden = false;
      if (stateText) stateText.textContent = t('Privacy Pause Active', 'Jeda Privasi Aktif');
      if (stateSub) stateSub.textContent = t('Phone screen, audio, and remote control are paused.', 'Layar, audio, dan kontrol jarak jauh ponsel dijeda.');
      return;
    }
    if (vid && vid.videoWidth > 0 && vid.videoHeight > 0) {
      if (placeholder) placeholder.hidden = true;
    } else if (stateText) {
      stateText.textContent = t('Waiting for video frame...', 'Menunggu frame video...');
      if (stateSub) stateSub.textContent = t('Waiting for H.264 keyframe over DTLS-SRTP', 'Menunggu keyframe H.264 lewat DTLS-SRTP');
    }
  }

  function isIdLang() {
    try {
      if (typeof window.currentLang !== 'undefined' && window.currentLang === 'id') return true;
      return localStorage.getItem('myserver_lang') === 'id';
    } catch (_) {
      return false;
    }
  }

  function t(en, id) {
    return isIdLang() ? id : en;
  }

  function esc(val) {
    return String(val == null ? '' : val)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function isLoopbackUrl(raw) {
    if (!raw) return true;
    try {
      var u = new URL(raw);
      var h = (u.hostname || '').toLowerCase();
      return h === '127.0.0.1' || h === 'localhost' || h === '::1' || h === '[::1]';
    } catch (_) {
      return /^https?:\/\/(127\.0\.0\.1|localhost|\[?::1\]?)(:\d+)?(\/|$)/i.test(String(raw));
    }
  }

  function getApiBase() {
    try {
      if (window.__MYSERVER_SCREEN_VIEWER_BOOTSTRAP__ && window.__MYSERVER_SCREEN_VIEWER_BOOTSTRAP__.apiBase) {
        return String(window.__MYSERVER_SCREEN_VIEWER_BOOTSTRAP__.apiBase).replace(/\/+$/, '');
      }
      if (typeof window.backendOrigin === 'string' && window.backendOrigin.trim()) {
        return window.backendOrigin.replace(/\/+$/, '');
      }
      if (typeof backendOrigin === 'string' && backendOrigin.trim()) {
        return backendOrigin.replace(/\/+$/, '');
      }
    } catch (_) {}
    return (window.location && window.location.origin) ? window.location.origin.replace(/\/+$/, '') : '';
  }

  function getSignalingWsBase() {
    try {
      if (window.__MYSERVER_SCREEN_VIEWER_BOOTSTRAP__ && window.__MYSERVER_SCREEN_VIEWER_BOOTSTRAP__.wsBase) {
        var bWs = String(window.__MYSERVER_SCREEN_VIEWER_BOOTSTRAP__.wsBase).trim().replace(/\/+$/, '');
        if (bWs && !isLoopbackUrl(bWs)) return bWs;
      }
      var direct = (typeof window.__MYSERVER_ACTIVE_SERVER_URL__ === 'string')
        ? window.__MYSERVER_ACTIVE_SERVER_URL__.trim().replace(/\/+$/, '')
        : '';
      if (direct && !isLoopbackUrl(direct)) {
        return direct;
      }
    } catch (_) {}
    return getApiBase();
  }

  function getAuthToken() {
    try {
      if (window.__MYSERVER_SCREEN_VIEWER_BOOTSTRAP__ && window.__MYSERVER_SCREEN_VIEWER_BOOTSTRAP__.token) {
        return String(window.__MYSERVER_SCREEN_VIEWER_BOOTSTRAP__.token);
      }
      if (typeof window.authToken === 'string' && window.authToken) return window.authToken;
      if (typeof authToken === 'string' && authToken) return authToken;
      return localStorage.getItem('myserver_auth_token') ||
        localStorage.getItem('myserver_token') ||
        localStorage.getItem('token') || '';
    } catch (_) {
      return '';
    }
  }

  function getDeviceId() {
    try {
      if (window.__MYSERVER_SCREEN_VIEWER_BOOTSTRAP__ && window.__MYSERVER_SCREEN_VIEWER_BOOTSTRAP__.deviceId) {
        return String(window.__MYSERVER_SCREEN_VIEWER_BOOTSTRAP__.deviceId);
      }
      var id = localStorage.getItem('myserver_screen_device_id');
      if (!id) {
        id = 'web_' + Math.random().toString(36).slice(2, 10) + Date.now().toString(36).slice(-4);
        localStorage.setItem('myserver_screen_device_id', id);
      }
      return id;
    } catch (_) {
      return 'web_guest_01';
    }
  }

  function getDeviceName() {
    if (window.__MYSERVER_SCREEN_VIEWER_BOOTSTRAP__ && window.__MYSERVER_SCREEN_VIEWER_BOOTSTRAP__.deviceName) {
      return String(window.__MYSERVER_SCREEN_VIEWER_BOOTSTRAP__.deviceName);
    }
    if (window.__MYSERVER_DESKTOP_SHELL__) return 'My-Server Desktop';
    if (window.MyServerNativeAndroid) {
      try {
        if (typeof window.MyServerNativeAndroid.getDeviceName === 'function') {
          var n = String(window.MyServerNativeAndroid.getDeviceName() || '').trim();
          if (n) return n;
        }
      } catch (_) {}
      return 'My-Server Android';
    }
    return 'Web Browser';
  }

  function getAndroidHostDeviceId() {
    try {
      var id = localStorage.getItem('myserver_android_host_device_id');
      if (!id) {
        id = 'and_host_' + getDeviceId().replace(/^web_/, '').slice(0, 24);
        localStorage.setItem('myserver_android_host_device_id', id);
      }
      return id;
    } catch (_) {
      return 'and_host_01';
    }
  }

  function getClientPubkeyB64() {
    try {
      var existing = localStorage.getItem('myserver_screen_client_pubkey');
      if (existing && existing.length >= 16) return existing;
      var bytes = new Uint8Array(32);
      if (window.crypto && typeof window.crypto.getRandomValues === 'function') {
        window.crypto.getRandomValues(bytes);
      } else {
        for (var i = 0; i < bytes.length; i++) bytes[i] = Math.floor(Math.random() * 256);
      }
      var bin = '';
      for (var j = 0; j < bytes.length; j++) bin += String.fromCharCode(bytes[j]);
      var b64 = btoa(bin);
      localStorage.setItem('myserver_screen_client_pubkey', b64);
      return b64;
    } catch (_) {
      return 'd2ViLWNsaWVudC1wdWJrZXktMDAwMDAwMDAwMDAw';
    }
  }

  function isDesktopTauri() {
    return Boolean(window.__MYSERVER_DESKTOP_SHELL__ && (window.__TAURI_INTERNALS__ || window.__TAURI__));
  }

  function tauriInvoke(cmd, args) {
    try {
      if (window.__TAURI_INTERNALS__ && typeof window.__TAURI_INTERNALS__.invoke === 'function') {
        return window.__TAURI_INTERNALS__.invoke(cmd, args || {});
      }
      if (window.__TAURI__ && window.__TAURI__.core && typeof window.__TAURI__.core.invoke === 'function') {
        return window.__TAURI__.core.invoke(cmd, args || {});
      }
    } catch (_) {}
    return Promise.reject(new Error('Tauri invoke unavailable'));
  }

  function prefersReducedMotion() {
    try {
      return window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    } catch (_) {
      return false;
    }
  }

  function apiFetch(path, options) {
    var opts = options || {};
    var headers = Object.assign({ 'Content-Type': 'application/json' }, opts.headers || {});
    var tok = getAuthToken();
    if (tok) headers.Authorization = 'Bearer ' + tok;
    var url = getApiBase() + path;
    return fetch(url, {
      method: opts.method || 'GET',
      headers: headers,
      body: opts.body ? JSON.stringify(opts.body) : undefined
    }).then(function (resp) {
      return resp.json().catch(function () { return {}; }).then(function (data) {
        if (!resp.ok) {
          var err = new Error(data.detail || data.message || ('HTTP ' + resp.status));
          err.status = resp.status;
          err.payload = data;
          throw err;
        }
        return data;
      });
    });
  }

  function formatMmSs(sec) {
    var s = Math.max(0, Math.floor(sec));
    var m = Math.floor(s / 60);
    var r = s % 60;
    return (m < 10 ? '0' : '') + m + ':' + (r < 10 ? '0' : '') + r;
  }

  function safeScrollLock() {
    try {
      if (typeof window.syncOverlayScrollLock === 'function') window.syncOverlayScrollLock();
    } catch (_) {}
    try {
      if (typeof syncOverlayScrollLock === 'function') syncOverlayScrollLock();
    } catch (_) {}
  }

  function notifyToast(title, msg, variant) {
    try {
      if (typeof window.showToast === 'function') {
        window.showToast(title, msg || '', variant || 'info');
      } else if (typeof showToast === 'function') {
        showToast(title, msg || '', variant || 'info');
      }
    } catch (_) {}
  }

  function iconSvg(kind) {
    if (kind === 'pc') {
      return '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="3" width="20" height="14" rx="2.5"/><path d="M8 21h8"/><path d="M12 17v4"/></svg>';
    }
    if (kind === 'phone') {
      return '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="6" y="2" width="12" height="20" rx="3"/><line x1="12" y1="18" x2="12.01" y2="18"/></svg>';
    }
    if (kind === 'shield') {
      return '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>';
    }
    if (kind === 'apps') {
      return '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/></svg>';
    }
    if (kind === 'search') {
      return '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>';
    }
    if (kind === 'log') {
      return '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>';
    }
    if (kind === 'close') {
      return '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';
    }
    return '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>';
  }

  function hashShort(str) {
    var h = 2166136261 >>> 0;
    var s = String(str || '');
    for (var i = 0; i < s.length; i++) {
      h ^= s.charCodeAt(i);
      h = Math.imul(h, 16777619) >>> 0;
    }
    return h.toString(36).slice(0, 7);
  }

  function buildAppStreamId(pkg) {
    var clean = String(pkg || '').replace(/[^A-Za-z0-9]/g, '').slice(-10).toLowerCase() || 'app';
    return 'app_' + clean + '_' + hashShort(pkg).slice(0, 5);
  }

  function buildAppWindowLabel(pkg) {
    var slug = String(pkg || '').replace(/[^A-Za-z0-9_-]/g, '_').slice(0, 22) || 'app';
    var full = 'screen-viewer-app-' + slug + '_' + hashShort(pkg).slice(0, 5);
    return full.slice(0, 48);
  }

  function formatVirtualError(code, reason) {
    var c = String(code || '').toLowerCase();
    if (c === 'max_streams_reached') {
      return t('Maximum 3 concurrent screens reached. Close an open app window first.', 'Batas maksimal 3 layar bersamaan tercapai. Tutup jendela aplikasi yang terbuka terlebih dahulu.');
    }
    if (c === 'encoder_init_failed') {
      return t('Phone hardware encoder is full or unavailable for another window.', 'Encoder video ponsel penuh atau tidak tersedia untuk jendela tambahan.');
    }
    if (c === 'turbo_required') {
      return t('Multi-window virtual display requires Turbo Mode (Shizuku or Root).', 'Multi-window virtual display memerlukan Mode Turbo (Shizuku atau Root).');
    }
    if (c === 'invalid_package') {
      return t('This app cannot be launched in a virtual display.', 'Aplikasi ini tidak dapat dibuka di layar virtual.');
    }
    return reason ? String(reason) : t('Failed to start virtual app display.', 'Gagal membuka layar virtual aplikasi.');
  }

  // Binary codec matching Rust crate myserver-stream-proto v1
  function encodeInputPacket(kind, payload) {
    var seq = (_viewerSeq++) >>> 0;
    var extra = payload ? payload.length : 0;
    var buf = new Uint8Array(6 + extra);
    var dv = new DataView(buf.buffer);
    dv.setUint8(0, 1); // version
    dv.setUint8(1, kind);
    dv.setUint32(2, seq, false);
    if (extra > 0) {
      buf.set(payload, 6);
    }
    return buf;
  }

  function hasOpenInputChannel() {
    return Boolean(
      (_viewerInputDc && _viewerInputDc.readyState === 'open') ||
      (_viewerInputReliableDc && _viewerInputReliableDc.readyState === 'open')
    );
  }

  function sendInputPacket(kind, payload) {
    var isReliable = (kind === 0x03 || kind === 0x05 || kind === 0x06 || kind === 0x07 || kind === 0x08 || kind === 0x0B);
    var dc = (isReliable && _viewerInputReliableDc && _viewerInputReliableDc.readyState === 'open')
      ? _viewerInputReliableDc
      : _viewerInputDc;
    if (!dc || dc.readyState !== 'open') return;
    try {
      dc.send(encodeInputPacket(kind, payload));
    } catch (_) {}
  }

  function sendTouchPoint(pointerId, action, xNorm, yNorm, pressure) {
    var p = new Uint8Array(7);
    var dv = new DataView(p.buffer);
    var xn = (typeof xNorm === 'number' && !isNaN(xNorm)) ? xNorm : 0;
    var yn = (typeof yNorm === 'number' && !isNaN(yNorm)) ? yNorm : 0;
    var pb = (typeof pressure === 'number' && !isNaN(pressure) && pressure > 0)
      ? Math.max(1, Math.min(255, Math.round(pressure * 255)))
      : 0;
    p[0] = pointerId & 0xFF;
    p[1] = Math.max(0, Math.min(3, Math.round(action || 0)));
    dv.setUint16(2, Math.max(0, Math.min(65535, Math.round(xn * 65535))), false);
    dv.setUint16(4, Math.max(0, Math.min(65535, Math.round(yn * 65535))), false);
    p[6] = pb;
    sendInputPacket(0x07, p);
  }

  function allocateViewerTouchSlot() {
    var used = {};
    var keys = Object.keys(_viewerHeldTouches);
    for (var i = 0; i < keys.length; i++) {
      var entry = _viewerHeldTouches[keys[i]];
      if (entry && typeof entry.slot === 'number') used[entry.slot] = true;
    }
    for (var slot = 0; slot < MAX_VIEWER_TOUCHES; slot++) {
      if (!used[slot]) return slot;
    }
    return -1;
  }

  function isNativeTouchPointer(ev) {
    return Boolean(
      ev &&
      (ev.pointerType === 'touch' || ev.pointerType === 'pen') &&
      isPcViewer() &&
      !_viewerPointerLocked &&
      _viewerInputMode === 'abs'
    );
  }

  function releaseHeldTouches() {
    var keys = Object.keys(_viewerHeldTouches);
    for (var i = 0; i < keys.length; i++) {
      var entry = _viewerHeldTouches[keys[i]];
      if (entry) {
        sendTouchPoint(entry.slot, 3, entry.nx, entry.ny, 0);
      }
    }
    _viewerHeldTouches = {};
  }

  function sendMoveAbs(xNorm, yNorm) {
    var p = new Uint8Array(4);
    var dv = new DataView(p.buffer);
    dv.setUint16(0, Math.max(0, Math.min(65535, Math.round(xNorm * 65535))), false);
    dv.setUint16(2, Math.max(0, Math.min(65535, Math.round(yNorm * 65535))), false);
    sendInputPacket(0x02, p);
  }

  function sendMoveRel(dx, dy) {
    var p = new Uint8Array(4);
    var dv = new DataView(p.buffer);
    dv.setInt16(0, Math.max(-2000, Math.min(2000, Math.round(dx))), false);
    dv.setInt16(2, Math.max(-2000, Math.min(2000, Math.round(dy))), false);
    sendInputPacket(0x01, p);
  }

  function hasAnyHeldInput() {
    for (var mk in _viewerHeldMouse) {
      if (Object.prototype.hasOwnProperty.call(_viewerHeldMouse, mk)) return true;
    }
    for (var kk in _viewerHeldKeys) {
      if (Object.prototype.hasOwnProperty.call(_viewerHeldKeys, kk)) return true;
    }
    for (var tk in _viewerHeldTouches) {
      if (Object.prototype.hasOwnProperty.call(_viewerHeldTouches, tk)) return true;
    }
    return false;
  }

  function clearHeldInputsLocal() {
    _viewerHeldMouse = {};
    _viewerHeldKeys = {};
    _viewerHeldTouches = {};
  }

  function releaseHeldMouseButtons() {
    var keys = Object.keys(_viewerHeldMouse);
    for (var i = 0; i < keys.length; i++) {
      var btn = Number(keys[i]);
      delete _viewerHeldMouse[keys[i]];
      sendInputPacket(0x03, new Uint8Array([btn & 0xFF, 0]));
    }
  }

  function mapMouseButton(btn) {
    if (btn === 0) return 0;
    if (btn === 2) return 1;
    if (btn === 1) return 2;
    if (btn === 3) return 3;
    if (btn === 4) return 4;
    return -1;
  }

  function isPcViewer() {
    return Boolean(_viewerTarget && !(_viewerTarget.target_kind === 'android_host' || _viewerTarget.platform === 'android'));
  }

  function canUsePointerLock() {
    return Boolean(typeof document !== 'undefined' && document.documentElement && typeof document.documentElement.requestPointerLock === 'function');
  }

  function isModifierCode(code) {
    return code === 'ControlLeft' || code === 'ControlRight' ||
      code === 'AltLeft' || code === 'AltRight' ||
      code === 'ShiftLeft' || code === 'ShiftRight' ||
      code === 'MetaLeft' || code === 'MetaRight';
  }

  function hideViewerLockHint() {
    if (_viewerHintTimer) {
      clearTimeout(_viewerHintTimer);
      _viewerHintTimer = null;
    }
    var hintEl = document.getElementById('ssViewerLockHint');
    if (hintEl) {
      hintEl.classList.remove('is-visible');
      hintEl.hidden = true;
    }
  }

  function showViewerLockHint(msg) {
    var hintEl = document.getElementById('ssViewerLockHint');
    if (!hintEl) return;
    if (_viewerHintTimer) {
      clearTimeout(_viewerHintTimer);
      _viewerHintTimer = null;
    }
    hintEl.textContent = msg;
    hintEl.hidden = false;
    requestAnimationFrame(function () {
      hintEl.classList.add('is-visible');
    });
    _viewerHintTimer = setTimeout(function () {
      _viewerHintTimer = null;
      hintEl.classList.remove('is-visible');
      setTimeout(function () {
        if (!_viewerHintTimer && hintEl) hintEl.hidden = true;
      }, prefersReducedMotion() ? 0 : 220);
    }, 3500);
  }

  function shouldCaptureDesktopInput() {
    return Boolean(
      isViewerOpen() &&
      isPcViewer() &&
      (!_viewerTarget || _viewerTarget.mode !== 'view_only') &&
      isDedicatedViewerWindow() &&
      isDesktopTauri() &&
      !_viewerManualUnlock
    );
  }

  function syncDesktopInputCapture(enabled) {
    if (!isDedicatedViewerWindow() || !isDesktopTauri()) return;
    var flag = Boolean(enabled);
    if (flag !== _viewerLastCaptureLogged) {
      _viewerLastCaptureLogged = flag;
      pushClientLog('viewer', 'input capture -> ' + flag);
    }
    tauriInvoke('screen_viewer_set_input_capture', { enabled: flag }).catch(function (err) {
      pushClientLog('viewer', 'input capture(' + flag + ') failed: ' + (err && err.message ? err.message : String(err || 'unknown')));
    });
  }

  function syncViewerPcControlsVisibility() {
    var lockBtn = document.getElementById('btnSsViewerPointerLock');
    if (lockBtn) {
      var showLock = isPcViewer() && canUsePointerLock();
      lockBtn.hidden = !showLock;
      lockBtn.classList.toggle('is-active', _viewerPointerLocked);
      lockBtn.setAttribute('aria-pressed', _viewerPointerLocked ? 'true' : 'false');
      var lLabel = _viewerPointerLocked
        ? t('Unlock cursor (Ctrl+Alt+Shift+Z)', 'Lepas kursor (Ctrl+Alt+Shift+Z)')
        : t('Lock cursor & keyboard (Ctrl+Alt+Shift+Z)', 'Kunci kursor & keyboard (Ctrl+Alt+Shift+Z)');
      lockBtn.title = lLabel;
      lockBtn.setAttribute('aria-label', lLabel);
      lockBtn.innerHTML = viewerIcon(_viewerPointerLocked ? 'lock' : 'unlock');
    }
    var fsBtn = document.getElementById('btnSsViewerFullscreen');
    if (fsBtn) {
      fsBtn.classList.toggle('is-active', _viewerIsFullscreen);
      fsBtn.setAttribute('aria-pressed', _viewerIsFullscreen ? 'true' : 'false');
      var fLabel = _viewerIsFullscreen
        ? t('Exit fullscreen (Ctrl+Alt+Shift+F)', 'Keluar layar penuh (Ctrl+Alt+Shift+F)')
        : t('Fullscreen (Ctrl+Alt+Shift+F)', 'Layar penuh (Ctrl+Alt+Shift+F)');
      fsBtn.title = fLabel;
      fsBtn.setAttribute('aria-label', fLabel);
      fsBtn.innerHTML = viewerIcon(_viewerIsFullscreen ? 'fullscreen_exit' : 'fullscreen_enter');
    }
  }

  function unlockBrowserKeyboard() {
    try {
      if (navigator.keyboard && typeof navigator.keyboard.unlock === 'function') {
        navigator.keyboard.unlock();
      }
    } catch (_) {}
  }

  function setViewerFullscreen(wantFs) {
    var targetFs = Boolean(wantFs);
    var viewer = document.getElementById(VIEWER_ID);
    if (isDedicatedViewerWindow() && isDesktopTauri()) {
      _viewerIsFullscreen = targetFs;
      _viewerChromeHidden = targetFs;
      applyViewerChromeHidden();
      syncViewerPcControlsVisibility();
      if (targetFs && isPcViewer()) {
        _viewerManualUnlock = false;
        syncDesktopInputCapture(shouldCaptureDesktopInput());
        try {
          if (navigator.keyboard && typeof navigator.keyboard.lock === 'function') {
            var fsKeyLock = navigator.keyboard.lock(['Escape']);
            if (fsKeyLock && typeof fsKeyLock.catch === 'function') fsKeyLock.catch(function () {});
          }
        } catch (_) {}
      } else if (!targetFs) {
        syncDesktopInputCapture(shouldCaptureDesktopInput());
        unlockBrowserKeyboard();
      }
      try {
        var tw = window.__TAURI__ && window.__TAURI__.window;
        if (tw && typeof tw.getCurrentWindow === 'function') {
          var win = tw.getCurrentWindow();
          if (win && typeof win.setFullscreen === 'function') {
            Promise.resolve(win.setFullscreen(targetFs))
              .then(function () {
                if (isViewerOpen()) syncDesktopInputCapture(shouldCaptureDesktopInput());
              })
              .catch(function () {});
          }
        }
      } catch (_) {}
      return;
    }
    if (targetFs) {
      var reqFs = viewer && (viewer.requestFullscreen || viewer.webkitRequestFullscreen);
      if (typeof reqFs === 'function') {
        try {
          var fsRes = reqFs.call(viewer);
          if (fsRes && typeof fsRes.catch === 'function') {
            fsRes.catch(function () {
              _viewerIsFullscreen = false;
              _viewerChromeHidden = true;
              applyViewerChromeHidden();
              syncViewerPcControlsVisibility();
            });
          }
          return;
        } catch (_) {}
      }
      _viewerChromeHidden = true;
      applyViewerChromeHidden();
      syncViewerPcControlsVisibility();
    } else {
      var fsEl = document.fullscreenElement || document.webkitFullscreenElement;
      if (fsEl) {
        var exitFs = document.exitFullscreen || document.webkitExitFullscreen;
        if (typeof exitFs === 'function') {
          try {
            var exRes = exitFs.call(document);
            if (exRes && typeof exRes.catch === 'function') exRes.catch(function () {});
          } catch (_) {}
        }
      } else if (_viewerIsFullscreen) {
        _viewerIsFullscreen = false;
        _viewerChromeHidden = false;
        applyViewerChromeHidden();
        syncViewerPcControlsVisibility();
      }
      unlockBrowserKeyboard();
    }
  }

  function enterPointerLock() {
    if (!isViewerOpen() || !isPcViewer() || !canUsePointerLock()) return;
    _viewerManualUnlock = false;
    if (shouldCaptureDesktopInput()) syncDesktopInputCapture(true);
    var vid = document.getElementById('ssViewerVideo');
    if (!vid || typeof vid.requestPointerLock !== 'function') return;
    try {
      var res = vid.requestPointerLock({ unadjustedMovement: true });
      if (res && typeof res.catch === 'function') {
        res.catch(function () {
          try {
            var fb = vid.requestPointerLock();
            if (fb && typeof fb.catch === 'function') fb.catch(function () {});
          } catch (_) {}
        });
      }
    } catch (_) {
      try {
        var fb2 = vid.requestPointerLock();
        if (fb2 && typeof fb2.catch === 'function') fb2.catch(function () {});
      } catch (_) {}
    }
  }

  function exitPointerLock(skipReleaseAll) {
    if (!skipReleaseAll) sendReleaseAll();
    syncDesktopInputCapture(false);
    unlockBrowserKeyboard();
    try {
      if (document.pointerLockElement && typeof document.exitPointerLock === 'function') {
        document.exitPointerLock();
      }
    } catch (_) {}
    if (_viewerPointerLocked) {
      _viewerPointerLocked = false;
      var viewer = document.getElementById(VIEWER_ID);
      if (viewer) viewer.classList.remove('is-pointer-locked');
      syncViewerPcControlsVisibility();
    }
  }

  function handleViewerShortcutAction(action) {
    sendReleaseAll();
    if (action === 'quit') {
      _viewerManualUnlock = false;
      exitPointerLock(true);
      setViewerFullscreen(false);
      closeViewer();
      return;
    }
    if (action === 'toggle_lock') {
      if (_viewerPointerLocked) {
        _viewerManualUnlock = true;
        exitPointerLock(true);
        showViewerLockHint(t('Cursor & shortcuts unlocked · Ctrl+Alt+Shift+Z to lock again', 'Kursor & shortcut dilepas · Ctrl+Alt+Shift+Z untuk kunci lagi'));
      } else {
        _viewerManualUnlock = false;
        if (shouldCaptureDesktopInput()) syncDesktopInputCapture(true);
        enterPointerLock();
      }
      return;
    }
    if (action === 'toggle_fullscreen') {
      setViewerFullscreen(!_viewerIsFullscreen);
      return;
    }
    if (action === 'toggle_hud') {
      _viewerHudVisible = !_viewerHudVisible;
      var hudEl = document.getElementById('ssViewerHud');
      if (hudEl) hudEl.hidden = !_viewerHudVisible;
      var hudBtn = document.getElementById('btnSsViewerHudToggle');
      if (hudBtn) hudBtn.classList.toggle('is-active', _viewerHudVisible);
    }
  }

  function sendMouseBtn(btn, pressed) {
    if (btn < 0) return;
    var p = new Uint8Array([btn & 0xFF, pressed ? 1 : 0]);
    if (pressed) _viewerHeldMouse[btn] = true;
    else delete _viewerHeldMouse[btn];
    sendInputPacket(0x03, p);
  }

  function sendScroll(dx, dy) {
    var p = new Uint8Array(4);
    var dv = new DataView(p.buffer);
    dv.setInt16(0, Math.max(-1200, Math.min(1200, Math.round(dx))), false);
    dv.setInt16(2, Math.max(-1200, Math.min(1200, Math.round(dy))), false);
    sendInputPacket(0x04, p);
  }

  function sendKeyScancode(scancode, pressed, extended) {
    var p = new Uint8Array(3);
    var dv = new DataView(p.buffer);
    dv.setUint16(0, scancode & 0xFFFF, false);
    dv.setUint8(2, (pressed ? 1 : 0) | (extended ? 2 : 0));
    var keyId = scancode + ':' + (extended ? 1 : 0);
    if (pressed) _viewerHeldKeys[keyId] = true;
    else delete _viewerHeldKeys[keyId];
    sendInputPacket(0x05, p);
  }

  function sendUnicodeText(text) {
    if (!text) return;
    var clean = String(text).replace(/[\x00-\x1F\x7F]/g, '');
    if (!clean) return;
    var encoded;
    try {
      encoded = new TextEncoder().encode(clean);
    } catch (_) {
      var arr = [];
      for (var i = 0; i < clean.length; i++) {
        var c = clean.charCodeAt(i);
        if (c < 128) arr.push(c);
      }
      encoded = new Uint8Array(arr);
    }
    if (!encoded.length) return;
    if (encoded.length > 120) encoded = encoded.slice(0, 120);
    var p = new Uint8Array(1 + encoded.length);
    p[0] = encoded.length;
    p.set(encoded, 1);
    sendInputPacket(0x06, p);
  }

  function sendAndroidNav(actionCode) {
    sendInputPacket(0x08, new Uint8Array([actionCode & 0xFF]));
  }

  function mapKeyboardCodeToScancode(code) {
    var table = {
      Escape: [0x01, false],
      Digit1: [0x02, false], Digit2: [0x03, false], Digit3: [0x04, false], Digit4: [0x05, false],
      Digit5: [0x06, false], Digit6: [0x07, false], Digit7: [0x08, false], Digit8: [0x09, false],
      Digit9: [0x0A, false], Digit0: [0x0B, false], Minus: [0x0C, false], Equal: [0x0D, false],
      Backspace: [0x0E, false], Tab: [0x0F, false],
      KeyQ: [0x10, false], KeyW: [0x11, false], KeyE: [0x12, false], KeyR: [0x13, false],
      KeyT: [0x14, false], KeyY: [0x15, false], KeyU: [0x16, false], KeyI: [0x17, false],
      KeyO: [0x18, false], KeyP: [0x19, false], BracketLeft: [0x1A, false], BracketRight: [0x1B, false],
      Enter: [0x1C, false], ControlLeft: [0x1D, false],
      KeyA: [0x1E, false], KeyS: [0x1F, false], KeyD: [0x20, false], KeyF: [0x21, false],
      KeyG: [0x22, false], KeyH: [0x23, false], KeyJ: [0x24, false], KeyK: [0x25, false],
      KeyL: [0x26, false], Semicolon: [0x27, false], Quote: [0x28, false], Backquote: [0x29, false],
      ShiftLeft: [0x2A, false], Backslash: [0x2B, false],
      KeyZ: [0x2C, false], KeyX: [0x2D, false], KeyC: [0x2E, false], KeyV: [0x2F, false],
      KeyB: [0x30, false], KeyN: [0x31, false], KeyM: [0x32, false], Comma: [0x33, false],
      Period: [0x34, false], Slash: [0x35, false], ShiftRight: [0x36, false],
      AltLeft: [0x38, false], Space: [0x39, false], CapsLock: [0x3A, false],
      F1: [0x3B, false], F2: [0x3C, false], F3: [0x3D, false], F4: [0x3E, false],
      F5: [0x3F, false], F6: [0x40, false], F7: [0x41, false], F8: [0x42, false],
      F9: [0x43, false], F10: [0x44, false], F11: [0x57, false], F12: [0x58, false],
      ArrowUp: [0x48, true], ArrowDown: [0x50, true], ArrowLeft: [0x4B, true], ArrowRight: [0x4D, true],
      Home: [0x47, true], End: [0x4F, true], PageUp: [0x49, true], PageDown: [0x51, true],
      Insert: [0x52, true], Delete: [0x53, true],
      ControlRight: [0x1D, true], AltRight: [0x38, true],
      MetaLeft: [0x5B, true], MetaRight: [0x5C, true],
      ContextMenu: [0x5D, true],
      PrintScreen: [0x37, true], ScrollLock: [0x46, false], Pause: [0x45, true],
      NumLock: [0x45, false], NumpadDivide: [0x35, true], NumpadMultiply: [0x37, false],
      NumpadSubtract: [0x4A, false], NumpadAdd: [0x4E, false], NumpadEnter: [0x1C, true],
      Numpad7: [0x47, false], Numpad8: [0x48, false], Numpad9: [0x49, false],
      Numpad4: [0x4B, false], Numpad5: [0x4C, false], Numpad6: [0x4D, false],
      Numpad1: [0x4F, false], Numpad2: [0x50, false], Numpad3: [0x51, false],
      Numpad0: [0x52, false], NumpadDecimal: [0x53, false]
    };
    return table[code] || null;
  }

  function sendReleaseAll() {
    releaseHeldTouches();
    clearHeldInputsLocal();
    sendInputPacket(0x0B, null);
  }

  function ensureViewContainer() {
    var el = document.getElementById(VIEW_ID);
    if (!el) {
      el = document.createElement('div');
      el.id = VIEW_ID;
      el.className = 'workspace-view';
      el.style.display = 'none';
      var host = document.querySelector('.main-area') || document.body;
      host.appendChild(el);
    }
    return el;
  }

  function mountDom() {
    var viewEl = ensureViewContainer();
    if (_mounted && document.getElementById('ssPageWrap') && document.getElementById(VIEWER_ID)) {
      return;
    }

    if (!document.getElementById('ssPageWrap')) {
      viewEl.innerHTML =
        '<div class="ss-page-wrap" id="ssPageWrap">' +
          '<div class="hero-header">' +
            '<div class="hero-title-wrap">' +
              '<div class="ss-hero-title-row">' +
                '<h1 class="hero-title" id="ssPageTitle">Screen Stream</h1>' +
                '<span class="ss-count-pill" id="ssTargetCountPill">0</span>' +
              '</div>' +
              '<p class="hero-sub" id="ssPageSub">Remote PC &amp; Remote Phone</p>' +
            '</div>' +
            '<div class="ss-hero-actions">' +
              '<button type="button" class="hero-pill ss-hero-log-btn" id="btnSsOpenLogs" aria-label="Logs">' + iconSvg('log') + '<span id="lblSsOpenLogs">Logs</span></button>' +
              '<button type="button" class="hero-pill" id="btnSsRefresh">Refresh</button>' +
            '</div>' +
          '</div>' +
          '<div class="ss-seg-bar" id="ssSegBar" role="tablist" aria-label="Screen Stream mode">' +
            '<span class="ss-seg-pill" aria-hidden="true"></span>' +
            '<button type="button" class="ss-seg-btn is-active" id="btnSsTabPc" role="tab" aria-selected="true" data-ss-tab="remote_pc">' + iconSvg('pc') + '<span id="lblSsTabPc">Remote PC</span></button>' +
            '<button type="button" class="ss-seg-btn" id="btnSsTabPhone" role="tab" aria-selected="false" data-ss-tab="mirror_hp">' + iconSvg('phone') + '<span id="lblSsTabPhone">Remote Phone</span></button>' +
          '</div>' +
          '<div id="ssHostConfirmSlot" hidden></div>' +
          '<div id="ssActiveSessionSlot" hidden></div>' +
          '<div id="ssAppsPanelSlot" hidden></div>' +
          '<div class="ss-main-grid">' +
            '<div class="ss-col">' +
              '<div id="ssDesktopHostSlot" hidden></div>' +
              '<div id="ssAndroidHostSlot" hidden></div>' +
              '<div class="ss-sec-head">' +
                '<span class="ss-sec-label" id="lblSsTargetsHeading">Available PCs</span>' +
                '<span class="ss-sec-meta" id="lblSsTargetsMeta">WebRTC P2P</span>' +
              '</div>' +
              '<div class="ss-device-list" id="ssTargetsList"></div>' +
              '<div class="ss-sec-head">' +
                '<span class="ss-sec-label" id="lblSsTrustedHeading">Trusted Devices</span>' +
                '<span class="ss-count-pill" id="ssTrustedCountPill">0</span>' +
              '</div>' +
              '<div class="ss-card ss-list-card" id="ssTrustedList"></div>' +
            '</div>' +
            '<div class="ss-col">' +
              '<div class="ss-sec-head">' +
                '<span class="ss-sec-label" id="lblSsGuestHeading">Cross-Account PIN</span>' +
                '<span class="ss-sec-meta" id="lblSsGuestMeta">Zero Enumeration</span>' +
              '</div>' +
              '<div class="ss-card" id="ssGuestCard">' +
                '<div class="ss-row-sub" id="lblSsGuestDesc">Enter the 6 to 8 character one-time PIN generated on the host device (characters 0, 1, I, O are excluded).</div>' +
                '<div class="select-pill-wrap settings-select-full">' +
                  '<select id="selSsRedeemKind" aria-label="PIN Purpose">' +
                    '<option value="guest">Guest Access (Cross-Account)</option>' +
                    '<option value="pair">Pair Trusted Device (Same Account)</option>' +
                  '</select>' +
                  '<span class="ss-select-chevron" aria-hidden="true">' + iconSvg('chevron') + '</span>' +
                '</div>' +
                '<input type="text" class="ss-input ss-pin-input" id="ssGuestPinInput" maxlength="10" autocomplete="off" spellcheck="false" placeholder="K7M4P9X2" aria-label="One-time PIN">' +
                '<div class="settings-btn-flex-row">' +
                  '<button type="button" class="ss-btn-primary" id="btnSsResolvePin">Connect with PIN</button>' +
                '</div>' +
                '<p class="ss-feedback" id="ssGuestFeedback" hidden></p>' +
              '</div>' +
              '<div class="ss-sec-head">' +
                '<span class="ss-sec-label" id="lblSsPinGenHeading">Host PIN Generator</span>' +
                '<span class="ss-sec-meta">TTL 3m</span>' +
              '</div>' +
              '<div class="ss-card" id="ssPinGenCard">' +
                '<div class="ss-field-grid">' +
                  '<div>' +
                    '<label class="ss-field-label" for="selSsPinKind" id="lblSsPinKind">PIN Type</label>' +
                    '<div class="select-pill-wrap settings-select-full">' +
                      '<select id="selSsPinKind">' +
                        '<option value="guest">Guest</option>' +
                        '<option value="pair">Pair</option>' +
                      '</select>' +
                      '<span class="ss-select-chevron" aria-hidden="true">' + iconSvg('chevron') + '</span>' +
                    '</div>' +
                  '</div>' +
                  '<div>' +
                    '<label class="ss-field-label" for="selSsPinMode" id="lblSsPinMode">Permission</label>' +
                    '<div class="select-pill-wrap settings-select-full">' +
                      '<select id="selSsPinMode">' +
                        '<option value="view_only">View-Only</option>' +
                        '<option value="control">Control</option>' +
                      '</select>' +
                      '<span class="ss-select-chevron" aria-hidden="true">' + iconSvg('chevron') + '</span>' +
                    '</div>' +
                  '</div>' +
                '</div>' +
                '<div class="settings-btn-flex-row">' +
                  '<button type="button" class="ss-btn-secondary" id="btnSsGeneratePin">Generate PIN</button>' +
                  '<button type="button" class="ss-btn-primary" id="btnSsCopyPin" hidden>Copy PIN</button>' +
                '</div>' +
                '<div class="ss-pin-box" id="ssPinBox" hidden>' +
                  '<span class="ss-pin-code" id="ssPinCode">------</span>' +
                  '<span class="ss-pin-ttl" id="ssPinTtl">03:00</span>' +
                '</div>' +
              '</div>' +
            '</div>' +
          '</div>' +
        '</div>';
      bindViewEvents(viewEl);
    }

    if (!document.getElementById(VIEWER_ID)) {
      var viewer = document.createElement('div');
      viewer.id = VIEWER_ID;
      viewer.setAttribute('role', 'dialog');
      viewer.setAttribute('aria-modal', 'true');
      viewer.setAttribute('aria-label', 'Screen Stream Viewer');
      viewer.innerHTML =
        '<div class="ss-viewer-topbar">' +
          '<div class="ss-viewer-top-left">' +
            '<span class="ss-viewer-title" id="ssViewerTitle">Remote Screen</span>' +
            '<span class="ss-viewer-route-badge" id="ssViewerRouteBadge">LAN</span>' +
          '</div>' +
          '<div class="ss-viewer-top-right">' +
            '<button type="button" class="ss-viewer-btn is-icon-only" id="btnSsViewerUnmute" aria-label="Unmute" title="Unmute" hidden>' + viewerIcon('audio_off') + '</button>' +
            '<button type="button" class="ss-viewer-btn is-icon-only is-active" id="btnSsViewerHudToggle" aria-label="Toggle HUD (Alt+Shift+H)" title="Toggle HUD (Alt+Shift+H)">' + viewerIcon('hud') + '</button>' +
            '<button type="button" class="ss-viewer-btn is-icon-only" id="btnSsViewerInputMode" aria-label="Input mode: Direct" title="Direct / Trackpad input">' + viewerIcon('direct') + '</button>' +
            '<button type="button" class="ss-viewer-btn is-icon-only" id="btnSsViewerPointerLock" aria-label="Lock cursor &amp; keyboard (Ctrl+Alt+Shift+Z)" title="Lock cursor &amp; keyboard (Ctrl+Alt+Shift+Z)" hidden>' + viewerIcon('unlock') + '</button>' +
            '<button type="button" class="ss-viewer-btn is-icon-only" id="btnSsViewerFullscreen" aria-label="Fullscreen (Ctrl+Alt+Shift+F)" title="Fullscreen (Ctrl+Alt+Shift+F)">' + viewerIcon('fullscreen_enter') + '</button>' +
            '<button type="button" class="ss-viewer-btn is-icon-only" id="btnSsViewerShortcuts" aria-label="Shortcuts (Alt+/)" title="Shortcuts (Alt+/)">' + viewerIcon('keyboard') + '</button>' +
            '<button type="button" class="ss-viewer-btn is-icon-only" id="btnSsViewerChromeToggle" aria-label="Hide controls (Alt+F)" title="Hide controls (Alt+F)">' + viewerIcon('chrome_hide') + '</button>' +
            '<button type="button" class="ss-viewer-btn is-icon-only is-danger" id="btnSsViewerStop" aria-label="Stop" title="Stop">' + viewerIcon('stop') + '</button>' +
          '</div>' +
        '</div>' +
        '<div class="ss-viewer-stage" id="ssViewerStage">' +
          '<button type="button" class="ss-viewer-restore-btn" id="btnSsViewerChromeRestore" aria-label="Show controls (Alt+F)" title="Show controls (Alt+F)" hidden>' + viewerIcon('chrome_show') + '</button>' +
          '<div class="ss-viewer-lock-hint" id="ssViewerLockHint" role="status" aria-live="polite" hidden></div>' +
          '<div class="ss-viewer-error-banner" id="ssViewerErrorBanner" role="alert" hidden>' +
            '<span id="ssViewerErrorText"></span>' +
            '<button type="button" class="ss-viewer-err-close" id="btnSsViewerErrDismiss" aria-label="Dismiss">&times;</button>' +
          '</div>' +
          '<video id="ssViewerVideo" autoplay playsinline></video>' +
          '<div class="ss-viewer-placeholder" id="ssViewerPlaceholder">' +
            '<strong id="ssViewerStateText">Connecting WebRTC...</strong>' +
            '<span id="ssViewerStateSub">Waiting for video frames over DTLS-SRTP</span>' +
          '</div>' +
          '<div class="ss-viewer-hud" id="ssViewerHud">' +
            '<div class="ss-viewer-hud-row"><span class="ss-viewer-hud-label">FPS</span><span id="ssHudFps">0</span></div>' +
            '<div class="ss-viewer-hud-row"><span class="ss-viewer-hud-label">RTT</span><span id="ssHudRtt">0 ms</span></div>' +
            '<div class="ss-viewer-hud-row"><span class="ss-viewer-hud-label">LOSS</span><span id="ssHudLoss">0.0%</span></div>' +
            '<div class="ss-viewer-hud-row"><span class="ss-viewer-hud-label">BITRATE</span><span id="ssHudBitrate">0 kbps</span></div>' +
            '<div class="ss-viewer-hud-row"><span class="ss-viewer-hud-label">CODEC</span><span id="ssHudCodec">H.264</span></div>' +
            '<div class="ss-viewer-hud-row" id="ssHudHostRow" hidden><span class="ss-viewer-hud-label">CAP/ENC</span><span id="ssHudHostMs">0 / 0 ms</span></div>' +
          '</div>' +
        '</div>' +
        '<div class="ss-viewer-bottombar" id="ssViewerBottomBar"></div>';
      document.body.appendChild(viewer);
      bindViewerEvents(viewer);
    }

    _mounted = true;
    applyStaticLabels();
    renderAll();
  }

  function applyStaticLabels() {
    var setText = function (id, text) {
      var el = document.getElementById(id);
      if (el) el.textContent = text;
    };
    setText('ssPageTitle', t('Screen Stream', 'Screen Stream'));
    setText('ssPageSub', t('Remote PC & Remote Phone', 'Remote PC & Remote Phone'));
    setText('lblSsTabPc', t('Remote PC', 'Remote PC'));
    setText('lblSsTabPhone', t('Remote Phone', 'Remote Phone'));
    setText('lblSsTargetsHeading', _activeSubTab === 'remote_pc' ? t('Available PCs', 'Perangkat PC') : t('Available Phones', 'Perangkat Ponsel'));
    setText('btnSsRefresh', t('Refresh', 'Segarkan'));
    setText('lblSsOpenLogs', t('Logs', 'Log'));
    setText('lblSsGuestHeading', t('Redeem One-Time PIN', 'Masukkan PIN Sekali Pakai'));
    setText('lblSsGuestMeta', t('Zero Enumeration', 'Tanpa Enumerasi'));
    setText('lblSsGuestDesc', t('Enter the 6 to 8 character one-time PIN generated on the host device (characters 0, 1, I, O are excluded).', 'Masukkan PIN sekali pakai 6 sampai 8 karakter dari perangkat Host (tanpa huruf/angka 0, 1, I, O).'));
    setText('btnSsResolvePin', t('Connect with PIN', 'Sambungkan dengan PIN'));
    setText('lblSsPinGenHeading', t('Host PIN Generator', 'Generator PIN Host'));
    setText('lblSsPinKind', t('PIN Type', 'Jenis PIN'));
    setText('lblSsPinMode', t('Permission', 'Izin Akses'));
    setText('btnSsGeneratePin', t('Generate PIN', 'Buat PIN'));
    setText('btnSsCopyPin', t('Copy PIN', 'Salin PIN'));
    setText('lblSsTrustedHeading', t('Trusted Devices', 'Perangkat Tepercaya'));
    var setAriaTitle = function (id, text) {
      var el = document.getElementById(id);
      if (el) {
        el.setAttribute('aria-label', text);
        el.title = text;
      }
    };
    setAriaTitle('btnSsViewerStop', t('Stop', 'Berhenti'));
  }

  function armDanger(key, rerenderFn) {
    if (_armedTimer) {
      clearTimeout(_armedTimer);
      _armedTimer = null;
    }
    _armedKey = key;
    if (typeof rerenderFn === 'function') rerenderFn();
    _armedTimer = setTimeout(function () {
      _armedKey = '';
      _armedTimer = null;
      if (typeof rerenderFn === 'function') rerenderFn();
    }, ARMED_MS);
  }

  function clearArmed() {
    if (_armedTimer) {
      clearTimeout(_armedTimer);
      _armedTimer = null;
    }
    _armedKey = '';
  }

  function popCountPill(id, val) {
    var el = document.getElementById(id);
    if (!el) return;
    var next = String(val);
    if (el.textContent !== next) {
      el.textContent = next;
      if (!prefersReducedMotion()) {
        el.classList.remove('is-popping');
        void el.offsetWidth;
        el.classList.add('is-popping');
      }
    }
  }

  function normalizeBaseDeviceId(raw) {
    var val = String(raw || '').trim();
    if (!val) return '';
    if (val.endsWith('_screen-viewer')) val = val.slice(0, -'_screen-viewer'.length);
    if (val.endsWith('_hub')) val = val.slice(0, -'_hub'.length);
    var sIdx = val.indexOf('_s_');
    if (sIdx > 0) val = val.slice(0, sIdx);
    return val;
  }

  function getSelfDeviceIds() {
    var ids = [];
    var push = function (raw) {
      var v = String(raw || '').trim();
      var b = normalizeBaseDeviceId(v);
      if (v && ids.indexOf(v) === -1) ids.push(v);
      if (b && ids.indexOf(b) === -1) ids.push(b);
    };
    push(getDeviceId());
    if (isAndroidNative()) push(getAndroidHostDeviceId());
    if (_hostStatus && _hostStatus.device_id) push(_hostStatus.device_id);
    try {
      var savedPcId = localStorage.getItem('myserver_desktop_host_device_id');
      if (savedPcId) push(savedPcId);
    } catch (_) {}
    return ids;
  }

  function filteredTargets() {
    var want = _activeSubTab === 'remote_pc' ? 'pc_host' : 'android_host';
    var selfIds = getSelfDeviceIds();
    return _targets.filter(function (item) {
      if (!item) return false;
      var devId = String(item.device_id || '').trim();
      var baseId = normalizeBaseDeviceId(devId);
      if (devId && (selfIds.indexOf(devId) !== -1 || (baseId && selfIds.indexOf(baseId) !== -1))) {
        return false;
      }
      var kind = String(item.target_kind || '').toLowerCase();
      if (kind === want) return true;
      var plat = String(item.platform || '').toLowerCase();
      return want === 'pc_host' ? plat === 'windows' : plat === 'android';
    });
  }

  function renderTargets() {
    var listEl = document.getElementById('ssTargetsList');
    if (!listEl) return;
    var items = filteredTargets();
    popCountPill('ssTargetCountPill', items.length);

    if (!items.length) {
      var emptyMsg = _targetsError
        ? t('Failed to load devices: ', 'Gagal memuat perangkat: ') + _targetsError
        : (_activeSubTab === 'remote_pc'
            ? t('No PC hosts online on this account yet.', 'Belum ada PC host online di akun ini.')
            : t('No phone hosts online on this account yet.', 'Belum ada HP host online di akun ini.'));
      listEl.innerHTML =
        '<div class="ss-card"><div class="ss-empty' + (_targetsError ? ' is-error' : '') + '">' +
        esc(emptyMsg) +
        '</div></div>';
      return;
    }

    listEl.innerHTML = items.map(function (item) {
      var isPc = _activeSubTab === 'remote_pc';
      var online = item.online !== false;
      var engineLabel = '';
      if (!isPc) {
        engineLabel = item.turbo_mode
          ? '<span class="ss-badge is-online">Turbo Shizuku</span>'
          : '<span class="ss-badge is-blue">Standard Mode</span>';
      }
      var trustBadge = item.trusted
        ? '<span class="ss-badge is-online">' + esc(t('Trusted', 'Tepercaya')) + '</span>'
        : (item.require_pin_every_session
            ? '<span class="ss-badge is-blue">' + esc(t('PIN Required', 'Wajib PIN')) + '</span>'
            : '<span class="ss-badge is-online">' + esc(t('Direct', 'Langsung')) + '</span>');
      var strictBadge = (item.trusted && item.require_pin_every_session)
        ? '<span class="ss-badge is-blue">' + esc(t('PIN Strict', 'PIN Ketat')) + '</span>'
        : '';
      var showInlinePin = _inlinePinTargetId && _inlinePinTargetId === item.device_id;
      var inlinePinHtml = showInlinePin
        ? '<div class="ss-inline-pin-wrap">' +
            '<input type="text" class="ss-input ss-pin-input" id="ssInlinePinInput" maxlength="10" autocomplete="off" spellcheck="false" placeholder="' + esc(t('Enter host PIN', 'Masukkan PIN host')) + '" aria-label="Session PIN">' +
            (_inlinePinError ? '<p class="ss-feedback is-error">' + esc(_inlinePinError) + '</p>' : '') +
            '<div class="settings-btn-flex-row">' +
              '<button type="button" class="ss-btn-secondary" data-ss-inline-pin-cancel="1">' + esc(t('Cancel', 'Batal')) + '</button>' +
              '<button type="button" class="ss-btn-primary" data-ss-inline-pin-submit="' + esc(item.device_id) + '">' + esc(t('Join with PIN', 'Masuk dengan PIN')) + '</button>' +
            '</div>' +
          '</div>'
        : '';

      var appsBtnHtml = (!isPc && item.turbo_mode)
        ? '<button type="button" class="ss-btn-secondary' + (_appsPhoneId === item.device_id ? ' is-active' : '') + '" data-ss-apps-open="' + esc(item.device_id) + '"' + (online ? '' : ' disabled') + '>' +
            iconSvg('apps') + '<span>' + esc(t('Apps', 'Aplikasi')) + '</span>' +
          '</button>'
        : '';

      return '<div class="ss-device-card">' +
        '<div class="ss-device-head">' +
          '<span class="ss-row-icon ' + (online ? (isPc ? '' : 'is-blue') : 'is-offline') + '">' + iconSvg(isPc ? 'pc' : 'phone') + '</span>' +
          '<div class="ss-row-text">' +
            '<span class="ss-row-title">' + esc(item.device_name || item.device_id || 'Host') + '</span>' +
            '<span class="ss-row-sub">' + esc(online ? t('Ready for WebRTC stream', 'Siap streaming WebRTC') : t('Offline', 'Offline')) + '</span>' +
            '<div class="ss-row-badges">' + trustBadge + strictBadge + engineLabel + '</div>' +
          '</div>' +
        '</div>' +
        inlinePinHtml +
        '<div class="settings-btn-flex-row">' +
          appsBtnHtml +
          '<button type="button" class="ss-btn-primary" data-ss-connect="' + esc(item.device_id) + '"' + (online ? '' : ' disabled') + '>' +
            esc(t('Connect', 'Sambung')) +
          '</button>' +
        '</div>' +
      '</div>';
    }).join('');
  }

  function renderTrustedPeers() {
    var listEl = document.getElementById('ssTrustedList');
    if (!listEl) return;
    popCountPill('ssTrustedCountPill', _trustedPeers.length);

    if (!_trustedPeers.length) {
      listEl.innerHTML = '<div class="ss-empty">' + esc(t('No paired trusted devices yet.', 'Belum ada perangkat tepercaya yang dipasangkan.')) + '</div>';
      return;
    }

    listEl.innerHTML = _trustedPeers.map(function (peer) {
      var pid = String(peer.id);
      var key = 'revoke:' + pid;
      var armed = _armedKey === key;
      return '<div class="ss-row">' +
        '<div class="ss-row-main">' +
          '<span class="ss-row-icon is-blue">' + iconSvg('shield') + '</span>' +
          '<div class="ss-row-text">' +
            '<span class="ss-row-title">' + esc(peer.client_name || peer.client_device_id || 'Device') + '</span>' +
            '<span class="ss-row-sub">' + esc(t('Host: ', 'Host: ') + (peer.host_device_id || '-')) + '</span>' +
          '</div>' +
        '</div>' +
        '<button type="button" class="ss-row-action ss-btn-danger' + (armed ? ' is-armed shake-error' : '') + '" data-ss-revoke="' + esc(pid) + '">' +
          esc(armed ? t('Confirm', 'Yakin?') : t('Revoke', 'Cabut')) +
        '</button>' +
      '</div>';
    }).join('');
  }

  function getLocalHostDeviceId() {
    if (isDesktopTauri()) {
      if (_hostStatus && _hostStatus.device_id) return String(_hostStatus.device_id);
      return '';
    }
    if (isAndroidNative()) {
      return getAndroidHostDeviceId();
    }
    return '';
  }

  function loadHostSettingsFor(hostDevId) {
    if (!hostDevId || !getAuthToken()) return Promise.resolve(null);
    return apiFetch('/api/v1/screen-stream/host-settings?host_device_id=' + encodeURIComponent(hostDevId))
      .then(function (data) {
        if (data && data.settings) {
          _hostSettingsMap[hostDevId] = data.settings;
        }
        return _hostSettingsMap[hostDevId] || null;
      })
      .catch(function () { return null; });
  }

  function renderHostPinToggleHtml(hostDevId, inputId) {
    if (!hostDevId) return '';
    var st = _hostSettingsMap[hostDevId] || {};
    var checked = Boolean(st.require_pin_every_session);
    return '<label class="ss-toggle-row" for="' + esc(inputId) + '">' +
      '<div class="ss-row-text">' +
        '<span class="ss-toggle-title">' + esc(t('Require PIN every session', 'Wajib PIN setiap sesi')) + '</span>' +
        '<span class="ss-row-sub">' + esc(t('Off by default: your own devices connect directly without a PIN.', 'Default mati: perangkat akun sendiri langsung konek tanpa PIN.')) + '</span>' +
      '</div>' +
      '<input type="checkbox" class="ss-toggle-check" id="' + esc(inputId) + '" data-ss-host-pin-toggle="' + esc(hostDevId) + '"' + (checked ? ' checked' : '') + '>' +
    '</label>';
  }

  function renderDesktopHostCard() {
    var slot = document.getElementById('ssDesktopHostSlot');
    if (!slot) return;
    if (!isDesktopTauri() || _activeSubTab !== 'remote_pc') {
      slot.hidden = true;
      slot.innerHTML = '';
      return;
    }
    var running = Boolean(_hostStatus && _hostStatus.running);
    var wsOnline = Boolean(_hostStatus && _hostStatus.signaling_connected);
    var sessState = (_hostStatus && _hostStatus.session_state) ? String(_hostStatus.session_state) : 'idle';
    var lastErr = (_hostStatus && _hostStatus.last_error) ? String(_hostStatus.last_error) : '';
    var pidText = running
      ? ((_hostStatus.pid ? ('PID ' + _hostStatus.pid + ' · ') : '') + (wsOnline ? 'WS Online' : 'WS Offline') + (sessState && sessState !== 'idle' ? (' · ' + sessState) : ''))
      : t('Sidecar stopped', 'Sidecar berhenti');
    var errHtml = lastErr
      ? '<p class="ss-feedback is-error">' + esc(lastErr) + '</p>'
      : '';
    var hostDevId = getLocalHostDeviceId();
    var alwaysOn = Boolean(_hostStatus && _hostStatus.always_on);
    var alwaysOnHtml =
      '<label class="ss-toggle-row" for="chkSsDesktopAlwaysOn">' +
        '<div class="ss-row-text">' +
          '<span class="ss-toggle-title">' + esc(t('Always On (Background Host)', 'Selalu Aktif (Host Latar)')) + '</span>' +
          '<span class="ss-row-sub">' + esc(t('Auto-start PC host silently in tray with My-Server so you can stream anytime.', 'Otomatis aktifkan host PC diam-diam di tray saat My-Server berjalan agar bisa di-stream kapan saja.')) + '</span>' +
        '</div>' +
        '<input type="checkbox" class="ss-toggle-check" id="chkSsDesktopAlwaysOn" data-ss-desktop-always-on="1"' + (alwaysOn ? ' checked' : '') + '>' +
      '</label>';
    slot.hidden = false;
    slot.innerHTML =
      '<div class="ss-card">' +
        '<div class="ss-banner-main">' +
          '<div class="ss-row-text">' +
            '<span class="ss-row-title">' + esc(t('This PC Host Sidecar', 'Host Sidecar PC Ini')) + '</span>' +
            '<span class="ss-row-sub">' + esc(pidText) + '</span>' +
          '</div>' +
          '<span class="ss-badge ' + (running && wsOnline ? 'is-online' : (running ? 'is-blue' : '')) + '">' + esc(running ? (wsOnline ? t('Online', 'Online') : t('Connecting', 'Konek')) : t('Idle', 'Mati')) + '</span>' +
        '</div>' +
        renderHostPinToggleHtml(hostDevId, 'chkSsDesktopRequirePin') +
        alwaysOnHtml +
        errHtml +
        '<div class="settings-btn-flex-row">' +
          (running
            ? '<button type="button" class="ss-btn-danger" id="btnSsHostStop">' + esc(t('Stop Host', 'Stop Host')) + '</button>'
            : '<button type="button" class="ss-btn-primary" id="btnSsHostStart">' + esc(t('Start Host', 'Mulai Host')) + '</button>') +
          '<button type="button" class="ss-btn-secondary ss-btn-icon-label" id="btnSsDesktopLogs">' + iconSvg('log') + '<span>' + esc(t('Logs', 'Log')) + '</span></button>' +
        '</div>' +
      '</div>';
  }

  function isAndroidNative() {
    return Boolean(window.MyServerNativeAndroid && typeof window.MyServerNativeAndroid.getScreenHostStatusJson === 'function');
  }

  function readAndroidHostStatus() {
    if (!isAndroidNative()) return null;
    try {
      var raw = window.MyServerNativeAndroid.getScreenHostStatusJson();
      _androidHostStatus = raw ? JSON.parse(raw) : null;
      var pc = _androidHostStatus && _androidHostStatus.hostState && _androidHostStatus.hostState.pending_confirm;
      if (pc && pc.session_id) {
        if (!_pendingConfirm || _pendingConfirm.session_id !== pc.session_id) {
          showHostConfirm(pc);
        }
      }
    } catch (_) {
      _androidHostStatus = null;
    }
    return _androidHostStatus;
  }

  function renderAndroidHostCard() {
    var slot = document.getElementById('ssAndroidHostSlot');
    if (!slot) return;
    if (!isAndroidNative() || _activeSubTab !== 'mirror_hp') {
      slot.hidden = true;
      slot.innerHTML = '';
      return;
    }
    var st = _androidHostStatus || readAndroidHostStatus() || {};
    var running = Boolean(st.running);
    var paused = Boolean(st.privacyPaused);
    var turbo = Boolean(st.turboAvailable);
    var a11yOk = Boolean(st.accessibilityEnabled);
    var engineBadge = running
      ? (st.engine === 'shizuku' || st.engine === 'root'
          ? '<span class="ss-badge is-online">Turbo ' + esc(String(st.engine).toUpperCase()) + '</span>'
          : '<span class="ss-badge is-blue">Standard Mode</span>')
      : (turbo
          ? '<span class="ss-badge is-online">' + esc(t('Turbo Ready', 'Turbo Siap')) + '</span>'
          : '<span class="ss-badge is-blue">' + esc(t('Standard Mode', 'Mode Standar')) + '</span>');
    var hs = (st.hostState && typeof st.hostState === 'object') ? st.hostState : {};
    var hsState = hs.state ? String(hs.state) : (running ? 'starting' : 'idle');
    var hostErr = hs.last_error || st.scrcpyLastError || '';
    var hostErrStr = String(hostErr || '');
    var isUhidErrText = /uhid|controller error|eacces|errnoexception/i.test(hostErrStr);
    var statusSub = running
      ? (paused
          ? t('Privacy pause active (blackout)', 'Jeda privasi aktif (layar gelap)')
          : (hsState === 'ws_connected' || hsState === 'ready'
              ? t('Online on signaling · waiting for viewer', 'Online di signaling · menunggu viewer')
              : (hsState === 'streaming'
                  ? t('Streaming live over WebRTC', 'Streaming aktif lewat WebRTC')
                  : (hsState === 'error'
                      ? t('Signaling error', 'Gangguan signaling')
                      : t('Starting host: ', 'Menyalakan host: ') + hsState))))
      : t('Share this phone screen to PC or Web', 'Bagikan layar ponsel ini ke PC atau Web');
    var audioErrStr = (running && String(st.audioStatus || '') === 'error' && st.audioError) ? String(st.audioError) : '';
    var warnHtml =
      (st.secureFlagWarning
        ? '<p class="ss-feedback is-error">' + esc(t('FLAG_SECURE app detected: screen may appear black in Standard Mode.', 'Aplikasi FLAG_SECURE terdeteksi: layar bisa hitam di Mode Standar.')) + '</p>'
        : '') +
      (audioErrStr
        ? '<p class="ss-feedback is-warn">' + esc(t('Audio capture issue: ', 'Kendala audio stream: ') + audioErrStr) + '</p>'
        : '') +
      (hostErrStr
        ? (isUhidErrText
            ? '<p class="ss-feedback is-warn">' + esc(t('External USB keyboard (UHID) was denied by Android SELinux on this mode. Screen mirroring & Fallback Keyboard still work.', 'Keyboard eksternal (UHID) ditolak SELinux Android pada mode ini. Mirroring layar & Keyboard Fallback tetap berjalan normal.')) + '</p>'
            : '<p class="ss-feedback is-error">' + esc(hostErrStr) + '</p>')
        : '');
    var setupBtns = '';
    if (!turbo || !a11yOk) {
      setupBtns =
        '<div class="settings-btn-flex-row">' +
          (!a11yOk
            ? '<button type="button" class="ss-btn-secondary" id="btnSsAndroidA11y">' + esc(t('Enable Control', 'Aktifkan Kontrol')) + '</button>'
            : '') +
          (!turbo
            ? '<button type="button" class="ss-btn-secondary" id="btnSsAndroidShizuku">' + esc(t('Enable Shizuku', 'Aktifkan Shizuku')) + '</button>'
            : '') +
        '</div>';
    }
    var androidAlwaysOn = Boolean(st.alwaysOn);
    var androidAlwaysOnHtml =
      '<label class="ss-toggle-row" for="chkSsAndroidAlwaysOn">' +
        '<div class="ss-row-text">' +
          '<span class="ss-toggle-title">' + esc(t('Always On (Background Host)', 'Selalu Aktif (Host Latar)')) + '</span>' +
          '<span class="ss-row-sub">' + esc(turbo
            ? t('Auto-start phone host after reboot or app restart without opening My-Server.', 'Otomatis aktifkan host ponsel setelah reboot atau restart aplikasi tanpa perlu membuka My-Server.')
            : t('Requires Turbo Mode (Shizuku or Root).', 'Memerlukan Mode Turbo (Shizuku atau Root).')) + '</span>' +
        '</div>' +
        '<input type="checkbox" class="ss-toggle-check" id="chkSsAndroidAlwaysOn" data-ss-android-always-on="1"' + (androidAlwaysOn ? ' checked' : '') + (turbo ? '' : ' disabled') + '>' +
      '</label>';
    var keyboardMode = String(st.keyboardMode || 'idle');
    var uhidDisabled = Boolean(st.uhidDisabled);
    var uhidDisabledShizuku = Boolean(st.uhidDisabledShizuku);
    var uhidDisabledRoot = Boolean(st.uhidDisabledRoot);
    var hasRootAvail = Boolean(st.rootAvailable);
    var uhidErrText = String(st.uhidError || '').trim();
    var activeIsRoot = String(st.engine || '') === 'root';
    var keyboardRowHtml = '';
    if (turbo && ((running && (st.engine === 'shizuku' || st.engine === 'root')) || uhidDisabled || uhidDisabledShizuku || uhidDisabledRoot)) {
      var kbIsUhid = running && keyboardMode === 'uhid';
      var kbBadge = kbIsUhid
        ? '<span class="ss-badge is-online">' + esc(t('UHID Active', 'UHID Aktif')) + '</span>'
        : ((uhidDisabled || uhidDisabledRoot)
            ? '<span class="ss-badge is-warn">' + esc(t('Fallback', 'Fallback')) + '</span>'
            : '<span class="ss-badge is-blue">' + esc(t('Fallback', 'Fallback')) + '</span>');
      var kbSub = kbIsUhid
        ? t('External physical keyboard active with full shortcuts.', 'Keyboard fisik eksternal aktif dengan shortcut penuh.')
        : ((activeIsRoot || uhidDisabledRoot)
            ? (uhidErrText
                ? t('UHID unavailable on Root: ', 'UHID tidak tersedia di Root: ') + uhidErrText
                : t('UHID unavailable on Root (needs supplementary group uhid). Using Fallback Keyboard.', 'UHID tidak tersedia di Root (butuh grup tambahan uhid). Menggunakan Keyboard Fallback.'))
            : (uhidDisabled || uhidDisabledShizuku)
                ? (hasRootAvail && !uhidDisabledRoot
                    ? t('Blocked on Shizuku. Tap Retry UHID to probe with Root.', 'Diblokir di Shizuku. Tekan Coba Ulang UHID untuk mencoba via Root.')
                    : t('UHID denied by ROM SELinux. Using Fallback Keyboard.', 'UHID diblokir SELinux ROM. Menggunakan Keyboard Fallback.'))
                : t('Using Fallback Keyboard. Tap Retry UHID to re-probe /dev/uhid.', 'Memakai Keyboard Fallback. Tekan Coba Ulang UHID untuk deteksi /dev/uhid.'));
      var kbRetryBtn = (!kbIsUhid && typeof window.MyServerNativeAndroid.retryUhidKeyboard === 'function')
        ? '<div class="settings-btn-flex-row">' +
            '<button type="button" class="ss-btn-secondary" id="btnSsAndroidRetryUhid">' +
              '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/></svg>' +
              '<span>' + esc(t('Retry UHID', 'Coba Ulang UHID')) + '</span>' +
            '</button>' +
          '</div>'
        : '';
      keyboardRowHtml =
        '<div class="ss-kb-card">' +
          '<div class="ss-kb-head">' +
            '<div class="ss-row-text">' +
              '<span class="ss-kb-title">' + esc(t('Keyboard Mode', 'Mode Keyboard')) + '</span>' +
              '<span class="ss-kb-sub">' + esc(kbSub) + '</span>' +
            '</div>' +
            kbBadge +
          '</div>' +
          kbRetryBtn +
        '</div>';
    }
    slot.hidden = false;
    slot.innerHTML =
      '<div class="ss-card">' +
        '<div class="ss-banner-main">' +
          '<div class="ss-row-text">' +
            '<span class="ss-row-title">' + esc(t('Remote Phone Host', 'Host Remote Phone')) + '</span>' +
            '<span class="ss-row-sub">' + esc(statusSub) + '</span>' +
          '</div>' +
          engineBadge +
        '</div>' +
        keyboardRowHtml +
        renderHostPinToggleHtml(getAndroidHostDeviceId(), 'chkSsAndroidRequirePin') +
        androidAlwaysOnHtml +
        warnHtml +
        '<div class="settings-btn-flex-row">' +
          (running
            ? '<button type="button" class="ss-btn-secondary" id="btnSsAndroidPrivacy">' + esc(paused ? t('Resume', 'Lanjutkan') : t('Privacy Pause', 'Jeda Privasi')) + '</button>' +
              '<button type="button" class="ss-btn-danger" id="btnSsAndroidHostStop">' + esc(t('Stop Sharing', 'Berhenti')) + '</button>'
            : '<button type="button" class="ss-btn-primary" id="btnSsAndroidHostStart">' + esc(t('Start Sharing', 'Mulai Berbagi')) + '</button>') +
        '</div>' +
        setupBtns +
        '<div class="settings-btn-flex-row">' +
          '<button type="button" class="ss-btn-secondary ss-btn-icon-label" id="btnSsAndroidLogs">' + iconSvg('log') + '<span>' + esc(t('Logs', 'Log')) + '</span></button>' +
        '</div>' +
      '</div>';
  }

  function renderHostConfirm() {
    var slot = document.getElementById('ssHostConfirmSlot');
    if (!slot) return;
    if (!_pendingConfirm) {
      slot.hidden = true;
      slot.innerHTML = '';
      return;
    }
    var rem = Math.max(0, Math.ceil((_pendingConfirm.expiresAt - Date.now()) / 1000));
    var modeLabel = _pendingConfirm.mode === 'control'
      ? t('Full Control', 'Kontrol Penuh')
      : t('View-Only', 'Lihat Saja');
    slot.hidden = false;
    slot.innerHTML =
      '<div class="ss-card ss-confirm-card" id="ssHostConfirmCard">' +
        '<div class="ss-confirm-main">' +
          '<div class="ss-row-text">' +
            '<span class="ss-row-title">' + esc(t('Incoming Access Request', 'Permintaan Akses Masuk')) + '</span>' +
            '<span class="ss-row-sub">' + esc((_pendingConfirm.client_name || _pendingConfirm.client_device_id || 'Client') + ' (' + modeLabel + ')') + '</span>' +
          '</div>' +
          '<span class="ss-confirm-timer" id="ssConfirmTimer">' + formatMmSs(rem) + '</span>' +
        '</div>' +
        '<div class="settings-btn-flex-row">' +
          '<button type="button" class="ss-btn-danger" id="btnSsConfirmDecline">' + esc(t('Decline', 'Tolak')) + '</button>' +
          '<button type="button" class="ss-btn-primary" id="btnSsConfirmAllow">' + esc(t('Allow', 'Izinkan')) + '</button>' +
        '</div>' +
      '</div>';
  }

  function renderActiveSession() {
    var slot = document.getElementById('ssActiveSessionSlot');
    if (!slot) return;
    if (!_activeSession) {
      slot.hidden = true;
      slot.innerHTML = '';
      return;
    }
    var armed = _armedKey === 'kick_active';
    slot.hidden = false;
    slot.innerHTML =
      '<div class="ss-card ss-card-banner">' +
        '<div class="ss-banner-main">' +
          '<div class="ss-row-text">' +
            '<span class="ss-row-title">' + esc(t('Active Session', 'Sesi Aktif') + ': ' + (_activeSession.peer_name || _activeSession.session_id)) + '</span>' +
            '<span class="ss-row-sub">' + esc(String(_activeSession.route_tier || 'LAN').toUpperCase()) + '</span>' +
          '</div>' +
          '<button type="button" class="ss-row-action ss-btn-danger' + (armed ? ' is-armed shake-error' : '') + '" id="btnSsKickActive">' +
            esc(armed ? t('Confirm Kick', 'Yakin Putus?') : t('Kick / Stop', 'Putus')) +
          '</button>' +
        '</div>' +
      '</div>';
  }

  function renderFeedback() {
    var el = document.getElementById('ssGuestFeedback');
    if (!el) return;
    if (!_feedback.text) {
      el.hidden = true;
      el.textContent = '';
      el.className = 'ss-feedback';
      return;
    }
    el.hidden = false;
    el.textContent = _feedback.text;
    el.className = 'ss-feedback' + (_feedback.tone ? ' is-' + _feedback.tone : '');
  }

  function filteredApps() {
    var q = String(_appsSearch || '').trim().toLowerCase();
    if (!q) return _appsList;
    return _appsList.filter(function (a) {
      if (!a) return false;
      var lbl = String(a.label || '').toLowerCase();
      var pkg = String(a.packageName || '').toLowerCase();
      return lbl.indexOf(q) !== -1 || pkg.indexOf(q) !== -1;
    });
  }

  function renderAppsGridOnly() {
    var grid = document.getElementById('ssAppsGrid');
    var countEl = document.getElementById('ssAppsCountPill');
    var errEl = document.getElementById('ssAppsErrorBanner');
    var statusEl = document.getElementById('ssAppsStatusText');
    if (errEl) {
      errEl.hidden = !_appsError;
      errEl.textContent = _appsError || '';
    }
    var items = filteredApps();
    if (countEl) popCountPill('ssAppsCountPill', items.length);
    if (statusEl) {
      statusEl.textContent = _appsLoading
        ? t('Loading installed apps...', 'Memuat aplikasi terpasang...')
        : (_appsLaunchingPkg
            ? t('Opening virtual display...', 'Membuka layar virtual...')
            : t('Open an app in a separate Remote Phone window', 'Buka aplikasi di jendela Remote Phone terpisah'));
    }
    if (!grid) return;
    if (_appsLoading && !_appsList.length) {
      grid.innerHTML = '<div class="ss-apps-empty">' + esc(t('Loading apps from phone...', 'Memuat daftar aplikasi dari ponsel...')) + '</div>';
      return;
    }
    if (!items.length) {
      grid.innerHTML = '<div class="ss-apps-empty">' + esc(_appsSearch ? t('No matching apps found.', 'Tidak ada aplikasi yang cocok.') : t('No launchable apps returned yet.', 'Belum ada aplikasi yang dapat dibuka.')) + '</div>';
      return;
    }
    grid.innerHTML = items.map(function (app) {
      var pkg = String(app.packageName || '');
      var lbl = String(app.label || pkg);
      var iconB64 = _appsIcons[pkg] || '';
      var isBusy = _appsLaunchingPkg === pkg;
      var mono = (lbl.trim().charAt(0) || '?').toUpperCase();
      var iconHtml = iconB64
        ? '<img class="ss-app-icon" src="data:image/png;base64,' + esc(iconB64) + '" alt="" width="44" height="44" decoding="async">'
        : '<span class="ss-app-icon ss-app-monogram" aria-hidden="true">' + esc(mono) + '</span>';
      return '<button type="button" class="ss-app-tile' + (isBusy ? ' is-launching' : '') + '" data-ss-launch-app="' + esc(pkg) + '" data-ss-launch-label="' + esc(lbl) + '"' + (_appsLaunchingPkg && !isBusy ? ' disabled' : '') + ' title="' + esc(lbl + ' (' + pkg + ')') + '">' +
        iconHtml +
        '<span class="ss-app-label">' + esc(lbl) + '</span>' +
        (isBusy ? '<span class="ss-app-busy">' + esc(t('Opening...', 'Membuka...')) + '</span>' : '') +
      '</button>';
    }).join('');
  }

  function renderAppsPanel() {
    var slot = document.getElementById('ssAppsPanelSlot');
    if (!slot) return;
    if (_activeSubTab !== 'mirror_hp' || !_appsPhoneId) {
      slot.hidden = true;
      slot.innerHTML = '';
      return;
    }
    slot.hidden = false;
    var existingCard = document.getElementById('ssAppsCard');
    var existingSearch = document.getElementById('ssAppsSearchInput');
    if (existingCard && existingSearch && existingCard.getAttribute('data-phone-id') === _appsPhoneId) {
      var subEl = document.getElementById('ssAppsSub');
      if (subEl) subEl.textContent = _appsPhoneName || _appsPhoneId;
      renderAppsGridOnly();
      return;
    }
    slot.innerHTML =
      '<div class="ss-card ss-apps-card" id="ssAppsCard" data-phone-id="' + esc(_appsPhoneId) + '">' +
        '<div class="ss-apps-head">' +
          '<div class="ss-apps-title-wrap">' +
            '<div class="ss-hero-title-row">' +
              '<span class="ss-apps-title">' + esc(t('Remote Phone Apps', 'Aplikasi Remote Phone')) + '</span>' +
              '<span class="ss-count-pill" id="ssAppsCountPill">0</span>' +
            '</div>' +
            '<span class="ss-row-sub" id="ssAppsSub">' + esc(_appsPhoneName || _appsPhoneId) + '</span>' +
          '</div>' +
          '<div class="ss-apps-head-actions">' +
            '<button type="button" class="ss-row-action ss-btn-secondary" id="btnSsAppsRefresh">' + esc(t('Refresh', 'Segarkan')) + '</button>' +
            '<button type="button" class="ss-row-action ss-btn-secondary" id="btnSsAppsClose">' + esc(t('Close', 'Tutup')) + '</button>' +
          '</div>' +
        '</div>' +
        '<div class="ss-apps-search-wrap">' +
          '<span class="ss-apps-search-ico" aria-hidden="true">' + iconSvg('search') + '</span>' +
          '<input type="search" class="ss-input ss-apps-search-input" id="ssAppsSearchInput" value="' + esc(_appsSearch) + '" placeholder="' + esc(t('Search apps...', 'Cari aplikasi...')) + '" aria-label="' + esc(t('Search Remote Phone apps', 'Cari aplikasi Remote Phone')) + '">' +
        '</div>' +
        '<div class="ss-apps-error-banner" id="ssAppsErrorBanner" role="alert" hidden></div>' +
        '<p class="ss-feedback" id="ssAppsStatusText"></p>' +
        '<div class="ss-apps-grid" id="ssAppsGrid"></div>' +
      '</div>';
    var searchEl = document.getElementById('ssAppsSearchInput');
    if (searchEl) {
      searchEl.addEventListener('input', function () {
        _appsSearch = this.value;
        renderAppsGridOnly();
        scheduleAppsIconBatch();
      });
    }
    renderAppsGridOnly();
  }

  function clearAppsLaunchTimer() {
    if (_appsLaunchTimer) {
      clearTimeout(_appsLaunchTimer);
      _appsLaunchTimer = null;
    }
  }

  function ensureHubWsReady(cb) {
    if (_hubWs && _hubWs.readyState === 1) {
      cb(_hubWs);
      return;
    }
    connectHubWs();
    var deadline = Date.now() + 5000;
    var wait = function () {
      if (_hubWs && _hubWs.readyState === 1) {
        cb(_hubWs);
        return;
      }
      if (Date.now() >= deadline) {
        _appsLoading = false;
        _appsError = t('Signaling connection unavailable. Please refresh.', 'Koneksi signaling tidak tersedia. Silakan segarkan.');
        renderAppsGridOnly();
        return;
      }
      setTimeout(wait, 120);
    };
    wait();
  }

  function scheduleAppsIconBatch() {
    if (_appsIconInFlight || !_appsPhoneId) return;
    var want = filteredApps()
      .map(function (a) { return a && a.packageName; })
      .filter(function (pkg) { return pkg && !_appsIcons[pkg] && _appsIconQueue.indexOf(pkg) === -1; });
    if (want.length) {
      _appsIconQueue = _appsIconQueue.concat(want.slice(0, 60));
    }
    if (!_appsIconQueue.length) return;
    var batch = _appsIconQueue.splice(0, 10);
    _appsIconInFlight = true;
    var reqId = _appsRequestId;
    var phoneId = _appsPhoneId;
    ensureHubWsReady(function (ws) {
      if (!phoneId || phoneId !== _appsPhoneId) {
        _appsIconInFlight = false;
        return;
      }
      try {
        ws.send(JSON.stringify({
          type: 'app_catalog_request',
          target_device_id: phoneId,
          host_device_id: phoneId,
          request_id: reqId,
          include_icons: true,
          packages: batch
        }));
      } catch (_) {
        _appsIconInFlight = false;
      }
    });
  }

  function requestAppCatalog(phoneId, forceRefresh) {
    if (!phoneId) return;
    _appsLoading = true;
    _appsError = '';
    _appsIconQueue = [];
    _appsIconInFlight = false;
    _appsRequestId = 'cat_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 6);
    if (forceRefresh) {
      _appsList = [];
      _appsIcons = {};
    }
    renderAppsPanel();
    var reqId = _appsRequestId;
    ensureHubWsReady(function (ws) {
      try {
        ws.send(JSON.stringify({
          type: 'app_catalog_request',
          target_device_id: phoneId,
          host_device_id: phoneId,
          request_id: reqId,
          include_icons: false,
          force_refresh: Boolean(forceRefresh),
          offset: 0,
          limit: 200
        }));
      } catch (_) {
        _appsLoading = false;
        _appsError = t('Failed to request app list from phone.', 'Gagal meminta daftar aplikasi dari ponsel.');
        renderAppsGridOnly();
      }
    });
    setTimeout(function () {
      if (_appsRequestId === reqId && _appsLoading && !_appsList.length) {
        _appsLoading = false;
        _appsError = t('Phone did not return app list. Make sure Remote Phone host is running in Turbo Mode.', 'Ponsel tidak merespons daftar aplikasi. Pastikan Host Remote Phone aktif dalam Mode Turbo.');
        renderAppsGridOnly();
      }
    }, 10000);
  }

  function openAppsPicker(phoneId) {
    var phone = _targets.find(function (x) { return x && x.device_id === phoneId; });
    if (!phone) return;
    if (_appsPhoneId === phoneId) {
      closeAppsPicker();
      return;
    }
    _appsPhoneId = phoneId;
    _appsPhoneName = phone.device_name || phoneId;
    _appsSearch = '';
    _appsList = [];
    _appsIcons = {};
    _appsError = '';
    renderTargets();
    requestAppCatalog(phoneId, false);
  }

  function closeAppsPicker() {
    clearAppsLaunchTimer();
    _appsPhoneId = '';
    _appsPhoneName = '';
    _appsList = [];
    _appsIcons = {};
    _appsSearch = '';
    _appsLoading = false;
    _appsError = '';
    _appsLaunchingPkg = '';
    _appsLaunchStreamId = '';
    _appsIconQueue = [];
    _appsIconInFlight = false;
    renderAppsPanel();
    renderTargets();
  }

  function launchVirtualApp(pkg, label) {
    if (!pkg || !_appsPhoneId) return;
    if (_appsLaunchingPkg) return;
    var streamId = buildAppStreamId(pkg);
    var phoneId = _appsPhoneId;
    _appsError = '';
    _appsLaunchingPkg = pkg;
    _appsLaunchStreamId = streamId;
    renderAppsGridOnly();
    clearAppsLaunchTimer();
    _appsLaunchTimer = setTimeout(function () {
      if (_appsLaunchingPkg === pkg) {
        _appsLaunchingPkg = '';
        _appsLaunchStreamId = '';
        _appsError = t('Timed out waiting for virtual display. Check Shizuku/Root permission on your phone.', 'Waktu habis menunggu layar virtual. Periksa izin Shizuku/Root di ponsel.');
        renderAppsGridOnly();
      }
    }, 15000);
    ensureHubWsReady(function (ws) {
      try {
        ws.send(JSON.stringify({
          type: 'virtual_display_request',
          target_device_id: phoneId,
          host_device_id: phoneId,
          stream_id: streamId,
          app_package: pkg,
          app_label: label || pkg,
          width: 720,
          height: 1280,
          dpi: 320,
          audio_enabled: false,
          force_stop: true,
          system_decorations: false,
          ime_policy: 'hide'
        }));
      } catch (_) {
        clearAppsLaunchTimer();
        _appsLaunchingPkg = '';
        _appsLaunchStreamId = '';
        _appsError = t('Failed to send app launch request.', 'Gagal mengirim permintaan buka aplikasi.');
        renderAppsGridOnly();
      }
    });
  }

  function renderViewerErrorBanner() {
    var banner = document.getElementById('ssViewerErrorBanner');
    var textEl = document.getElementById('ssViewerErrorText');
    if (_viewerErrorBanner) pushClientLog('viewer-err', _viewerErrorBanner);
    if (!banner || !textEl) return;
    banner.hidden = !_viewerErrorBanner;
    textEl.textContent = _viewerErrorBanner || '';
  }

  function getVisibleDesktopLogs() {
    var recent = (_hostStatus && Array.isArray(_hostStatus.recent_logs)) ? _hostStatus.recent_logs : [];
    if (!recent.length) {
      _desktopClearedLogsSnapshot = [];
      return [];
    }
    if (_desktopClearedLogsSnapshot.length > 0) {
      var isPrefix = recent.length >= _desktopClearedLogsSnapshot.length;
      if (isPrefix) {
        for (var i = 0; i < _desktopClearedLogsSnapshot.length; i++) {
          if (recent[i] !== _desktopClearedLogsSnapshot[i]) {
            isPrefix = false;
            break;
          }
        }
      }
      if (isPrefix) {
        return recent.slice(_desktopClearedLogsSnapshot.length);
      }
      _desktopClearedLogsSnapshot = [];
    }
    return recent;
  }

  function buildCombinedLogsPayload() {
    var nativeObj = null;
    if (isAndroidNative() && typeof window.MyServerNativeAndroid.getScreenHostLogsJson === 'function') {
      try {
        var raw = window.MyServerNativeAndroid.getScreenHostLogsJson();
        nativeObj = raw ? JSON.parse(raw) : null;
      } catch (_) {
        nativeObj = null;
      }
    }
    var persisted = loadPersistedClientLogs();
    if (typeof window !== 'undefined' && window.localStorage) {
      _jsLogs = persisted;
    }
    var lines = [];
    if (nativeObj && Array.isArray(nativeObj.lines)) {
      lines = lines.concat(nativeObj.lines);
    }
    if (isDesktopTauri()) {
      var desktopLines = getVisibleDesktopLogs();
      if (desktopLines.length) {
        lines = lines.concat(desktopLines);
      }
    }
    if (_jsLogs.length) {
      lines = lines.concat(_jsLogs);
    }
    return {
      native: nativeObj,
      lines: lines,
      text: lines.join('\n')
    };
  }

  function ensureLogsModal() {
    var existing = document.getElementById('ssLogsModal');
    if (existing) return existing;
    var wrap = document.createElement('div');
    wrap.id = 'ssLogsModal';
    wrap.className = 'ss-sheet-overlay';
    wrap.hidden = true;
    wrap.setAttribute('role', 'dialog');
    wrap.setAttribute('aria-modal', 'true');
    wrap.setAttribute('aria-labelledby', 'ssLogsModalTitle');
    wrap.innerHTML =
      '<div class="ss-sheet-panel">' +
        '<span class="ss-sheet-handle" aria-hidden="true"></span>' +
        '<div class="ss-sheet-head">' +
          '<div class="ss-sheet-title-wrap">' +
            '<h2 class="ss-sheet-title" id="ssLogsModalTitle">' + esc(t('Host & Stream Logs', 'Log Host & Stream')) + '</h2>' +
            '<span class="ss-sheet-count-pill" id="ssLogsCountPill">0</span>' +
          '</div>' +
          '<button type="button" class="ss-sheet-close" id="btnSsLogsClose" aria-label="' + esc(t('Close', 'Tutup')) + '">' + iconSvg('close') + '</button>' +
        '</div>' +
        '<div class="ss-sheet-body">' +
          '<div class="ss-log-summary" id="ssLogsSummary"></div>' +
          '<div class="ss-log-card">' +
            '<pre class="ss-log-pre" id="ssLogsPre"></pre>' +
          '</div>' +
          '<div class="ss-sheet-actions">' +
            '<button type="button" class="ss-sheet-btn is-secondary" id="btnSsLogsRefresh">' + esc(t('Refresh', 'Segarkan')) + '</button>' +
            '<button type="button" class="ss-sheet-btn is-primary" id="btnSsLogsCopy">' + esc(t('Copy Logs', 'Salin Log')) + '</button>' +
            '<button type="button" class="ss-sheet-btn is-danger" id="btnSsLogsClear">' + esc(t('Clear', 'Hapus')) + '</button>' +
          '</div>' +
        '</div>' +
      '</div>';
    document.body.appendChild(wrap);
    wrap.addEventListener('click', function (ev) {
      if (ev.target === wrap) { closeLogsModal(); return; }
      var btn = ev.target && ev.target.closest ? ev.target.closest('button') : null;
      if (!btn) return;
      if (btn.id === 'btnSsLogsClose') { closeLogsModal(); return; }
      if (btn.id === 'btnSsLogsRefresh') {
        if (isDesktopTauri()) {
          tauriInvoke('screen_host_status').then(function (st) {
            if (st) _hostStatus = st;
            renderLogsModalContent();
          }).catch(function () {
            renderLogsModalContent();
          });
        } else {
          renderLogsModalContent();
        }
        return;
      }
      if (btn.id === 'btnSsLogsCopy') {
        var payload = buildCombinedLogsPayload();
        var txt = payload.text || t('No logs recorded yet.', 'Belum ada log yang tercatat.');
        if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
          navigator.clipboard.writeText(txt).then(function () {
            notifyToast(t('Copied', 'Disalin'), t('Logs copied to clipboard.', 'Log disalin ke clipboard.'), 'ok');
          }).catch(function () {});
        }
        return;
      }
      if (btn.id === 'btnSsLogsClear') {
        if (_armedKey !== 'clear_logs') {
          armDanger('clear_logs', renderLogsModalContent);
          return;
        }
        clearArmed();
        _jsLogs = [];
        try {
          if (typeof window !== 'undefined' && window.localStorage) {
            window.localStorage.removeItem(JS_LOG_STORAGE_KEY);
          }
        } catch (_) {}
        _desktopClearedLogsSnapshot = (_hostStatus && Array.isArray(_hostStatus.recent_logs))
          ? _hostStatus.recent_logs.slice()
          : [];
        if (isAndroidNative() && typeof window.MyServerNativeAndroid.clearScreenHostLogs === 'function') {
          try { window.MyServerNativeAndroid.clearScreenHostLogs(); } catch (_) {}
        }
        renderLogsModalContent();
      }
    });
    return wrap;
  }

  function renderLogsModalContent() {
    var payload = buildCombinedLogsPayload();
    var countEl = document.getElementById('ssLogsCountPill');
    if (countEl) countEl.textContent = String(payload.lines.length);
    var sumEl = document.getElementById('ssLogsSummary');
    if (sumEl) {
      var n = payload.native || {};
      var chips = [];
      if (n.engine) chips.push('<span class="ss-log-chip is-accent">' + esc('Engine: ' + n.engine) + '</span>');
      if (n.keyboardMode) chips.push('<span class="ss-log-chip">' + esc('KB: ' + n.keyboardMode) + '</span>');
      if (n.audioStatus) chips.push('<span class="ss-log-chip' + (n.audioStatus === 'error' ? ' is-err' : '') + '">' + esc('Audio: ' + n.audioStatus) + '</span>');
      if (n.controlStatus) chips.push('<span class="ss-log-chip' + (n.controlStatus === 'error' ? ' is-err' : '') + '">' + esc('Ctrl: ' + n.controlStatus) + '</span>');
      if (n.lastStopReason) chips.push('<span class="ss-log-chip">' + esc('Stop: ' + n.lastStopReason) + '</span>');
      if (n.lastError) chips.push('<span class="ss-log-chip is-err">' + esc(String(n.lastError).slice(0, 120)) + '</span>');
      if (n.uhidError) chips.push('<span class="ss-log-chip is-warn">' + esc('UHID: ' + String(n.uhidError).slice(0, 120)) + '</span>');
      if (!chips.length && isDesktopTauri()) {
        var hostRunning = Boolean(_hostStatus && _hostStatus.running);
        chips.push('<span class="ss-log-chip' + (hostRunning ? ' is-accent' : '') + '">' + esc(hostRunning ? t('Desktop Host: Running', 'Host Desktop: Berjalan') : t('Desktop Host: Stopped', 'Host Desktop: Berhenti')) + '</span>');
        if (_hostStatus && _hostStatus.latest_stats && _hostStatus.latest_stats.active_codec) {
          var codecLabel = String(_hostStatus.latest_stats.active_codec);
          if (_hostStatus.latest_stats.active_gpu) {
            codecLabel += ' (' + String(_hostStatus.latest_stats.active_gpu).slice(0, 48) + ')';
          }
          chips.push('<span class="ss-log-chip">' + esc(codecLabel) + '</span>');
        }
        if (_hostStatus && _hostStatus.last_error) {
          chips.push('<span class="ss-log-chip is-err">' + esc(String(_hostStatus.last_error).slice(0, 120)) + '</span>');
        }
      }
      if (!chips.length && _hostStatus && _hostStatus.last_error) {
        chips.push('<span class="ss-log-chip is-err">' + esc(String(_hostStatus.last_error).slice(0, 120)) + '</span>');
      }
      if (!chips.length) {
        chips.push('<span class="ss-log-chip">' + esc(isAndroidNative() ? t('Android Host Ready', 'Host Android Siap') : t('Client Event Log', 'Log Event Klien')) + '</span>');
      }
      sumEl.innerHTML = chips.join('');
    }
    var preEl = document.getElementById('ssLogsPre');
    if (preEl) {
      preEl.textContent = payload.lines.length
        ? payload.text
        : t('No logs yet. Start Remote Phone Host or connect a viewer to capture events.', 'Belum ada log. Mulai Host Remote Phone atau sambungkan viewer untuk merekam log.');
      preEl.scrollTop = preEl.scrollHeight;
    }
    var clrBtn = document.getElementById('btnSsLogsClear');
    if (clrBtn) {
      var armed = _armedKey === 'clear_logs';
      clrBtn.classList.toggle('is-armed', armed);
      clrBtn.textContent = armed ? t('Confirm Clear', 'Yakin Hapus?') : t('Clear', 'Hapus');
    }
  }

  function openLogsModal() {
    var modal = ensureLogsModal();
    renderLogsModalContent();
    modal.hidden = false;
    requestAnimationFrame(function () {
      requestAnimationFrame(function () {
        modal.classList.add('is-open');
      });
    });
    if (isDesktopTauri()) {
      tauriInvoke('screen_host_status').then(function (st) {
        if (st) {
          _hostStatus = st;
          renderLogsModalContent();
        }
      }).catch(function () {});
    }
  }

  function closeLogsModal() {
    var modal = document.getElementById('ssLogsModal');
    if (!modal) return;
    if (_armedKey === 'clear_logs') clearArmed();
    modal.classList.remove('is-open');
    setTimeout(function () {
      if (!modal.classList.contains('is-open')) modal.hidden = true;
    }, prefersReducedMotion() ? 0 : 280);
  }

  function ensureShortcutsModal() {
    var existing = document.getElementById('ssShortcutsModal');
    if (existing) return existing;
    var wrap = document.createElement('div');
    wrap.id = 'ssShortcutsModal';
    wrap.className = 'ss-sheet-overlay is-dark-stage';
    wrap.hidden = true;
    wrap.setAttribute('role', 'dialog');
    wrap.setAttribute('aria-modal', 'true');
    wrap.setAttribute('aria-labelledby', 'ssShortcutsTitle');
    wrap.innerHTML =
      '<div class="ss-sheet-panel">' +
        '<span class="ss-sheet-handle" aria-hidden="true"></span>' +
        '<div class="ss-sheet-head">' +
          '<div class="ss-sheet-title-wrap">' +
            '<h2 class="ss-sheet-title" id="ssShortcutsTitle">' + esc(t('Keyboard Shortcuts', 'Pintasan Keyboard')) + '</h2>' +
            '<span class="ss-sheet-count-pill" id="ssShortcutsCountPill">0</span>' +
          '</div>' +
          '<button type="button" class="ss-sheet-close" id="btnSsShortcutsClose" aria-label="' + esc(t('Close', 'Tutup')) + '">' + iconSvg('close') + '</button>' +
        '</div>' +
        '<div class="ss-sheet-body">' +
          '<div class="ss-shortcut-list" id="ssShortcutsList"></div>' +
        '</div>' +
      '</div>';
    document.body.appendChild(wrap);
    wrap.addEventListener('click', function (ev) {
      if (ev.target === wrap) { closeShortcutsModal(); return; }
      var btn = ev.target && ev.target.closest ? ev.target.closest('button') : null;
      if (btn && btn.id === 'btnSsShortcutsClose') closeShortcutsModal();
    });
    return wrap;
  }

  function openShortcutsModal() {
    var modal = ensureShortcutsModal();
    var isAndroidHost = Boolean(_viewerTarget && (_viewerTarget.target_kind === 'android_host' || _viewerTarget.platform === 'android'));
    var items = isAndroidHost ? getRemotePhoneShortcuts() : getRemotePcShortcuts();
    var countEl = document.getElementById('ssShortcutsCountPill');
    if (countEl) countEl.textContent = String(items.length);
    var listEl = document.getElementById('ssShortcutsList');
    if (listEl) {
      listEl.innerHTML = items.map(function (it) {
        return '<div class="ss-shortcut-row">' +
          '<span class="ss-shortcut-label">' + esc(it.label) + '</span>' +
          '<kbd class="ss-kbd">' + esc(it.keys) + '</kbd>' +
        '</div>';
      }).join('');
    }
    modal.hidden = false;
    requestAnimationFrame(function () {
      requestAnimationFrame(function () {
        modal.classList.add('is-open');
      });
    });
  }

  function closeShortcutsModal() {
    var modal = document.getElementById('ssShortcutsModal');
    if (!modal) return;
    modal.classList.remove('is-open');
    setTimeout(function () {
      if (!modal.classList.contains('is-open')) modal.hidden = true;
    }, prefersReducedMotion() ? 0 : 280);
  }

  function renderAll() {
    var segBar = document.getElementById('ssSegBar');
    var btnPc = document.getElementById('btnSsTabPc');
    var btnPhone = document.getElementById('btnSsTabPhone');
    if (segBar) segBar.classList.toggle('pos-1', _activeSubTab === 'mirror_hp');
    if (btnPc) {
      btnPc.classList.toggle('is-active', _activeSubTab === 'remote_pc');
      btnPc.setAttribute('aria-selected', _activeSubTab === 'remote_pc' ? 'true' : 'false');
    }
    if (btnPhone) {
      btnPhone.classList.toggle('is-active', _activeSubTab === 'mirror_hp');
      btnPhone.setAttribute('aria-selected', _activeSubTab === 'mirror_hp' ? 'true' : 'false');
    }
    applyStaticLabels();
    renderHostConfirm();
    renderActiveSession();
    renderAppsPanel();
    renderDesktopHostCard();
    renderAndroidHostCard();
    renderTargets();
    renderTrustedPeers();
    renderFeedback();
  }

  function setSubTab(tab) {
    _activeSubTab = tab === 'mirror_hp' ? 'mirror_hp' : 'remote_pc';
    if (_activeSubTab !== 'mirror_hp' && _appsPhoneId) {
      closeAppsPicker();
      return;
    }
    renderAll();
  }

  function fetchData() {
    var tasks = [];
    if (getAuthToken()) {
      tasks.push(
        apiFetch('/api/v1/screen-stream/targets?client_device_id=' + encodeURIComponent(getDeviceId())).then(function (data) {
          _targetsError = '';
          _targets = Array.isArray(data.targets) ? data.targets : (Array.isArray(data) ? data : []);
        }).catch(function (err) {
          _targetsError = (err && err.message) ? err.message : 'Network error';
        })
      );
      tasks.push(
        apiFetch('/api/v1/screen-stream/trusted-peers').then(function (data) {
          if (Array.isArray(data.trusted_peers)) _trustedPeers = data.trusted_peers;
          else if (Array.isArray(data.peers)) _trustedPeers = data.peers;
          else if (Array.isArray(data)) _trustedPeers = data;
          else _trustedPeers = [];
        }).catch(function () {})
      );
    }
    if (isDesktopTauri()) {
      tasks.push(
        tauriInvoke('screen_host_status').then(function (st) {
          _hostStatus = st;
          if (st && st.device_id) {
            try { localStorage.setItem('myserver_desktop_host_device_id', String(st.device_id)); } catch (_) {}
            return loadHostSettingsFor(String(st.device_id));
          }
        }).catch(function () {})
      );
    }
    if (isAndroidNative()) {
      readAndroidHostStatus();
      tasks.push(loadHostSettingsFor(getAndroidHostDeviceId()));
    }
    return Promise.all(tasks).then(function () {
      renderAll();
    });
  }

  function startPinCountdown(pin, ttlSec) {
    if (_pinTimer) clearInterval(_pinTimer);
    _pinValue = pin;
    _pinExpiresAt = Date.now() + (Math.max(10, Number(ttlSec) || PIN_TTL_DEFAULT) * 1000);
    var box = document.getElementById('ssPinBox');
    var codeEl = document.getElementById('ssPinCode');
    var ttlEl = document.getElementById('ssPinTtl');
    var copyBtn = document.getElementById('btnSsCopyPin');
    if (box) box.hidden = false;
    if (copyBtn) copyBtn.hidden = false;
    if (codeEl) codeEl.textContent = pin;
    var update = function () {
      var rem = Math.max(0, Math.ceil((_pinExpiresAt - Date.now()) / 1000));
      if (ttlEl) ttlEl.textContent = formatMmSs(rem);
      if (rem <= 0) {
        clearInterval(_pinTimer);
        _pinTimer = null;
        if (codeEl) codeEl.textContent = t('EXPIRED', 'HABIS');
      }
    };
    update();
    _pinTimer = setInterval(update, 1000);
  }

  function handleGeneratePin() {
    var kindSel = document.getElementById('selSsPinKind');
    var modeSel = document.getElementById('selSsPinMode');
    _pinKind = kindSel ? kindSel.value : 'guest';
    _pinMode = modeSel ? modeSel.value : 'view_only';

    if (isDesktopTauri()) {
      tauriInvoke('screen_host_generate_pin', {
        request: { kind: _pinKind, mode: _pinMode, ttl_sec: PIN_TTL_DEFAULT }
      }).then(function (res) {
        startPinCountdown(res.pin || res.pin_code || '------', res.ttl_sec || PIN_TTL_DEFAULT);
      }).catch(function (err) {
        notifyToast(t('PIN Failed', 'Gagal Membuat PIN'), err.message, 'error');
      });
      return;
    }

    var hostDevId = isAndroidNative() ? getAndroidHostDeviceId() : getDeviceId();
    if (!isAndroidNative()) {
      var tabTargets = filteredTargets().filter(function (item) { return item && item.online !== false && item.device_id; });
      if (tabTargets.length > 0) hostDevId = tabTargets[0].device_id;
    }
    var endpoint = _pinKind === 'pair' ? '/api/v1/screen-stream/pair-pin' : '/api/v1/screen-stream/guest-pin';
    var body = { host_device_id: hostDevId, ttl_sec: PIN_TTL_DEFAULT };
    if (_pinKind === 'guest') body.mode = _pinMode;
    apiFetch(endpoint, { method: 'POST', body: body }).then(function (res) {
      startPinCountdown(res.pin || res.pin_code || '------', res.ttl_sec || PIN_TTL_DEFAULT);
    }).catch(function (err) {
      notifyToast(t('PIN Failed', 'Gagal Membuat PIN'), err.message, 'error');
    });
  }

  function handleResolveGuestPin() {
    var input = document.getElementById('ssGuestPinInput');
    var card = document.getElementById('ssGuestCard');
    var kindSel = document.getElementById('selSsRedeemKind');
    var redeemKind = kindSel ? kindSel.value : 'guest';
    var raw = input ? input.value.replace(/[\s-]/g, '').toUpperCase() : '';
    if (raw.length < 6 || raw.length > 8) {
      _feedback = { text: t('PIN must be 6 to 8 characters.', 'PIN harus 6 sampai 8 karakter.'), tone: 'error' };
      renderFeedback();
      if (card && !prefersReducedMotion()) {
        card.classList.remove('shake-error');
        void card.offsetWidth;
        card.classList.add('shake-error');
      }
      return;
    }

    if (redeemKind === 'pair') {
      _feedback = { text: t('Pairing trusted device...', 'Memasangkan perangkat tepercaya...'), tone: 'info' };
      renderFeedback();
      apiFetch('/api/v1/screen-stream/pair-complete', {
        method: 'POST',
        body: {
          pin_code: raw,
          client_device_id: getDeviceId(),
          client_name: getDeviceName(),
          client_pubkey_b64: getClientPubkeyB64()
        }
      }).then(function (res) {
        if (input) input.value = '';
        var pairedHost = (res && res.host_device_id) ? res.host_device_id : 'Host';
        _feedback = {
          text: t('Paired with ' + pairedHost + '!', 'Berhasil dipasangkan dengan ' + pairedHost + '!'),
          tone: 'ok'
        };
        renderFeedback();
        notifyToast(t('Device Paired', 'Perangkat Dipasangkan'), pairedHost, 'ok');
        fetchData();
      }).catch(function (err) {
        _feedback = { text: err.message || t('Invalid or expired pairing PIN.', 'PIN pairing tidak valid atau kedaluwarsa.'), tone: 'error' };
        renderFeedback();
        if (card && !prefersReducedMotion()) {
          card.classList.remove('shake-error');
          void card.offsetWidth;
          card.classList.add('shake-error');
        }
      });
      return;
    }

    _feedback = { text: t('Checking PIN...', 'Memeriksa PIN...'), tone: 'info' };
    renderFeedback();
    apiFetch('/api/v1/screen-stream/guest-pin/resolve', {
      method: 'POST',
      body: { pin_code: raw, client_device_id: getDeviceId(), client_name: getDeviceName() }
    }).then(function (res) {
      var hostObj = (res && res.host && typeof res.host === 'object') ? res.host : {};
      var hostDevId = hostObj.device_id || (res && res.host_device_id) || '';
      var hostDevName = hostObj.device_name || (res && res.host_device_name) || t('Guest Host', 'Host Tamu');
      var targetKind = hostObj.target_kind || (res && res.target_kind) || (_activeSubTab === 'remote_pc' ? 'pc_host' : 'android_host');
      var platform = hostObj.platform || (targetKind === 'android_host' ? 'android' : 'windows');
      _guestWaiting = true;
      if (res && res.host_online === false) {
        _feedback = {
          text: t('Host is currently offline. Waiting up to 45s for host to appear...', 'Host sedang offline. Menunggu hingga 45 detik sampai Host aktif...'),
          tone: 'info'
        };
      } else {
        _feedback = {
          text: t('Waiting for host confirmation...', 'Menunggu konfirmasi dari Host...'),
          tone: 'ok'
        };
      }
      renderFeedback();
      if (hostDevId) {
        openViewer({
          host_device_id: hostDevId,
          device_name: hostDevName,
          platform: platform,
          target_kind: targetKind,
          guest_ticket: (res && res.guest_ticket) || null,
          mode: (res && res.mode) || 'view_only'
        });
      }
    }).catch(function (err) {
      _guestWaiting = false;
      _feedback = { text: err.message || t('Invalid or expired PIN.', 'PIN tidak valid atau kedaluwarsa.'), tone: 'error' };
      renderFeedback();
      if (card && !prefersReducedMotion()) {
        card.classList.remove('shake-error');
        void card.offsetWidth;
        card.classList.add('shake-error');
      }
    });
  }

  function showHostConfirm(payload) {
    mountDom();
    if (!payload) {
      _pendingConfirm = null;
      if (_confirmTimer) { clearInterval(_confirmTimer); _confirmTimer = null; }
      renderHostConfirm();
      return;
    }
    _pendingConfirm = {
      session_id: payload.session_id,
      client_device_id: payload.client_device_id || '',
      client_name: payload.client_name || 'Guest',
      mode: payload.mode || 'view_only',
      expiresAt: Date.now() + ((Number(payload.timeout_sec) || CONFIRM_TTL_DEFAULT) * 1000)
    };
    renderHostConfirm();
    if (_confirmTimer) clearInterval(_confirmTimer);
    _confirmTimer = setInterval(function () {
      if (!_pendingConfirm) {
        clearInterval(_confirmTimer);
        _confirmTimer = null;
        return;
      }
      var rem = Math.max(0, Math.ceil((_pendingConfirm.expiresAt - Date.now()) / 1000));
      var timerEl = document.getElementById('ssConfirmTimer');
      if (timerEl) timerEl.textContent = formatMmSs(rem);
      if (rem <= 0) {
        _pendingConfirm = null;
        clearInterval(_confirmTimer);
        _confirmTimer = null;
        renderHostConfirm();
      }
    }, 1000);
  }

  function decideHostConfirm(accepted) {
    if (!_pendingConfirm) return;
    var req = _pendingConfirm;
    _pendingConfirm = null;
    if (_confirmTimer) { clearInterval(_confirmTimer); _confirmTimer = null; }
    renderHostConfirm();

    if (isDesktopTauri()) {
      tauriInvoke('screen_host_decide_session', {
        sessionId: req.session_id,
        accepted: Boolean(accepted),
        grantedMode: req.mode,
        reason: accepted ? null : 'host_declined'
      }).catch(function () {});
    }
    if (window.MyServerNativeAndroid && typeof window.MyServerNativeAndroid.decideScreenHostSession === 'function') {
      try {
        window.MyServerNativeAndroid.decideScreenHostSession(
          String(req.session_id || ''),
          Boolean(accepted),
          accepted ? '' : 'host_declined'
        );
      } catch (_) {}
    }
    var activeDecisionWs = (_viewerWs && _viewerWs.readyState === 1) ? _viewerWs : ((_hubWs && _hubWs.readyState === 1) ? _hubWs : null);
    if (activeDecisionWs && req.session_id) {
      try {
        activeDecisionWs.send(JSON.stringify({
          type: 'host_decision',
          session_id: req.session_id,
          accepted: Boolean(accepted),
          granted_mode: req.mode || 'view_only',
          reason: accepted ? null : 'host_declined'
        }));
      } catch (_) {}
    }
  }

  function bindViewEvents(viewEl) {
    viewEl.addEventListener('click', function (ev) {
      var btn = ev.target && ev.target.closest ? ev.target.closest('button') : null;
      if (!btn) return;
      var id = btn.id;
      if (id === 'btnSsRefresh') { fetchData(); return; }
      if (id === 'btnSsOpenLogs' || id === 'btnSsAndroidLogs' || id === 'btnSsDesktopLogs') { openLogsModal(); return; }
      if (id === 'btnSsAppsRefresh') { requestAppCatalog(_appsPhoneId, true); return; }
      if (id === 'btnSsAppsClose') { closeAppsPicker(); return; }
      if (id === 'btnSsGeneratePin') { handleGeneratePin(); return; }
      if (id === 'btnSsResolvePin') { handleResolveGuestPin(); return; }
      if (id === 'btnSsCopyPin') {
        if (_pinValue && navigator.clipboard) {
          navigator.clipboard.writeText(_pinValue).then(function () {
            notifyToast(t('Copied', 'Disalin'), _pinValue, 'ok');
          }).catch(function () {});
        }
        return;
      }
      if (id === 'btnSsConfirmAllow') { decideHostConfirm(true); return; }
      if (id === 'btnSsConfirmDecline') { decideHostConfirm(false); return; }
      if (id === 'btnSsHostStart') {
        var activeSrvUrl = (typeof window.__MYSERVER_ACTIVE_SERVER_URL__ === 'string') ? window.__MYSERVER_ACTIVE_SERVER_URL__.trim() : '';
        tauriInvoke('screen_host_start', {
          options: {
            bearer_token: getAuthToken(),
            backend_base_url: activeSrvUrl
          }
        }).then(function (st) {
          _hostStatus = st;
          if (st && st.device_id) loadHostSettingsFor(String(st.device_id)).then(renderDesktopHostCard);
          renderDesktopHostCard();
        }).catch(function (err) {
          notifyToast(t('Start Failed', 'Gagal Memulai Host'), (err && err.message) ? err.message : String(err || ''), 'error');
        });
        return;
      }
      if (id === 'btnSsHostStop') {
        tauriInvoke('screen_host_stop').then(function (st) {
          _hostStatus = st;
          renderDesktopHostCard();
        }).catch(function () {});
        return;
      }
      if (id === 'btnSsAndroidHostStart') {
        if (isAndroidNative() && typeof window.MyServerNativeAndroid.startScreenHost === 'function') {
          var ok = window.MyServerNativeAndroid.startScreenHost(JSON.stringify({
            backendOrigin: getApiBase(),
            authToken: getAuthToken(),
            deviceId: getAndroidHostDeviceId(),
            deviceName: getDeviceName(),
            platform: 'android'
          }));
          if (!ok) notifyToast(t('Start Failed', 'Gagal Memulai Host'), '', 'error');
          pushClientLog('android-host', 'startScreenHost -> ' + ok);
          readAndroidHostStatus();
          renderAndroidHostCard();
        }
        return;
      }
      if (id === 'btnSsAndroidHostStop') {
        if (isAndroidNative() && typeof window.MyServerNativeAndroid.stopScreenHost === 'function') {
          window.MyServerNativeAndroid.stopScreenHost();
          pushClientLog('android-host', 'stopScreenHost');
          readAndroidHostStatus();
          renderAndroidHostCard();
        }
        return;
      }
      if (id === 'btnSsAndroidPrivacy') {
        if (isAndroidNative() && typeof window.MyServerNativeAndroid.setScreenHostPrivacyPause === 'function') {
          var nextPaused = !(_androidHostStatus && _androidHostStatus.privacyPaused);
          window.MyServerNativeAndroid.setScreenHostPrivacyPause(nextPaused);
          readAndroidHostStatus();
          renderAndroidHostCard();
        }
        return;
      }
      if (id === 'btnSsAndroidA11y') {
        if (isAndroidNative() && typeof window.MyServerNativeAndroid.openScreenControlAccessibilitySettings === 'function') {
          window.MyServerNativeAndroid.openScreenControlAccessibilitySettings();
        }
        return;
      }
      if (id === 'btnSsAndroidShizuku') {
        if (isAndroidNative() && typeof window.MyServerNativeAndroid.requestShizukuForScreenHost === 'function') {
          window.MyServerNativeAndroid.requestShizukuForScreenHost();
        }
        return;
      }
      if (id === 'btnSsAndroidRetryUhid') {
        if (isAndroidNative() && typeof window.MyServerNativeAndroid.retryUhidKeyboard === 'function') {
          window.MyServerNativeAndroid.retryUhidKeyboard();
          pushClientLog('android-host', 'retryUhidKeyboard');
          notifyToast(t('Retrying UHID', 'Mencoba ulang UHID'), t('Re-probing /dev/uhid for external keyboard mode.', 'Memeriksa ulang /dev/uhid untuk mode keyboard eksternal.'), 'info');
          setTimeout(function () {
            readAndroidHostStatus();
            renderAndroidHostCard();
          }, 350);
        }
        return;
      }
      if (id === 'btnSsKickActive') {
        if (_armedKey !== 'kick_active') {
          armDanger('kick_active', renderActiveSession);
          return;
        }
        clearArmed();
        var kicked = _activeSession;
        _activeSession = null;
        renderActiveSession();
        if (isDesktopTauri() && kicked) {
          tauriInvoke('screen_host_kick_session', { sessionId: kicked.session_id }).catch(function () {});
        }
        closeViewer();
        return;
      }

      var tab = btn.getAttribute('data-ss-tab');
      if (tab) { setSubTab(tab); return; }

      var inlineCancel = btn.getAttribute('data-ss-inline-pin-cancel');
      if (inlineCancel) {
        _inlinePinTargetId = '';
        _inlinePinError = '';
        renderTargets();
        return;
      }

      var inlineSubmitId = btn.getAttribute('data-ss-inline-pin-submit');
      if (inlineSubmitId) {
        var pinInp = document.getElementById('ssInlinePinInput');
        var rawPin = pinInp ? pinInp.value.replace(/[\s-]/g, '').toUpperCase() : '';
        if (rawPin.length < 6 || rawPin.length > 8) {
          _inlinePinError = t('PIN must be 6 to 8 characters.', 'PIN harus 6 sampai 8 karakter.');
          renderTargets();
          return;
        }
        var pinTarget = _targets.find(function (x) { return x && x.device_id === inlineSubmitId; });
        if (pinTarget) {
          _inlinePinTargetId = '';
          _inlinePinError = '';
          var withPin = Object.assign({}, pinTarget, { pin_code: rawPin });
          renderTargets();
          openViewer(withPin);
        }
        return;
      }

      var appsOpenId = btn.getAttribute('data-ss-apps-open');
      if (appsOpenId) {
        openAppsPicker(appsOpenId);
        return;
      }

      var launchPkg = btn.getAttribute('data-ss-launch-app');
      if (launchPkg) {
        launchVirtualApp(launchPkg, btn.getAttribute('data-ss-launch-label') || launchPkg);
        return;
      }

      var connectId = btn.getAttribute('data-ss-connect');
      if (connectId) {
        var found = _targets.find(function (x) { return x && x.device_id === connectId; });
        if (found) {
          if (found.require_pin_every_session && !found.pin_code) {
            _inlinePinTargetId = found.device_id;
            _inlinePinError = '';
            renderTargets();
            setTimeout(function () {
              var inp = document.getElementById('ssInlinePinInput');
              if (inp) inp.focus();
            }, 30);
            return;
          }
          openViewer(found);
        }
        return;
      }

      var revokeId = btn.getAttribute('data-ss-revoke');
      if (revokeId) {
        var key = 'revoke:' + revokeId;
        if (_armedKey !== key) {
          armDanger(key, renderTrustedPeers);
          return;
        }
        clearArmed();
        apiFetch('/api/v1/screen-stream/trusted-peers/' + encodeURIComponent(revokeId), {
          method: 'DELETE'
        }).then(function () {
          _trustedPeers = _trustedPeers.filter(function (p) { return String(p.id) !== revokeId; });
          renderTrustedPeers();
          notifyToast(t('Revoked', 'Akses Dicabut'), '', 'ok');
        }).catch(function (err) {
          notifyToast(t('Revoke Failed', 'Gagal Mencabut'), err.message, 'error');
        });
      }
    });

    viewEl.addEventListener('change', function (ev) {
      var el = ev.target;
      if (!el || !el.getAttribute) return;
      if (el.getAttribute('data-ss-desktop-always-on')) {
        var deskOn = Boolean(el.checked);
        var deskUrl = (typeof window.__MYSERVER_ACTIVE_SERVER_URL__ === 'string') ? window.__MYSERVER_ACTIVE_SERVER_URL__.trim() : '';
        tauriInvoke('screen_host_set_always_on', {
          enabled: deskOn,
          options: {
            bearer_token: getAuthToken(),
            backend_base_url: deskUrl
          }
        }).then(function (st) {
          _hostStatus = st;
          renderDesktopHostCard();
          notifyToast(
            t('Always On Updated', 'Selalu Aktif Diperbarui'),
            deskOn
              ? t('PC host will run silently in background with My-Server.', 'Host PC akan aktif diam-diam di latar belakang bersama My-Server.')
              : t('PC host will only start manually.', 'Host PC hanya akan aktif secara manual.'),
            'ok'
          );
        }).catch(function (err) {
          el.checked = !deskOn;
          notifyToast(t('Update Failed', 'Gagal Memperbarui'), (err && err.message) ? err.message : String(err || ''), 'error');
        });
        return;
      }
      if (el.getAttribute('data-ss-android-always-on')) {
        var phoneOn = Boolean(el.checked);
        if (window.MyServerNativeAndroid && typeof window.MyServerNativeAndroid.setScreenHostAlwaysOn === 'function') {
          var savedOk = window.MyServerNativeAndroid.setScreenHostAlwaysOn(phoneOn, JSON.stringify({
            backendOrigin: getApiBase(),
            authToken: getAuthToken(),
            deviceId: getAndroidHostDeviceId(),
            deviceName: getDeviceName(),
            platform: 'android'
          }));
          if (!savedOk) {
            el.checked = !phoneOn;
            notifyToast(t('Update Failed', 'Gagal Memperbarui'), t('Requires Turbo Mode (Shizuku or Root).', 'Memerlukan Mode Turbo (Shizuku atau Root).'), 'error');
            return;
          }
          readAndroidHostStatus();
          renderAndroidHostCard();
          notifyToast(
            t('Always On Updated', 'Selalu Aktif Diperbarui'),
            phoneOn
              ? t('Phone host will auto-start silently without opening My-Server.', 'Host ponsel akan otomatis aktif diam-diam tanpa membuka My-Server.')
              : t('Phone host will only start manually.', 'Host ponsel hanya akan aktif secara manual.'),
            'ok'
          );
        }
        return;
      }
      var hostId = el.getAttribute('data-ss-host-pin-toggle');
      if (!hostId) return;
      var checked = Boolean(el.checked);
      apiFetch('/api/v1/screen-stream/host-settings', {
        method: 'PUT',
        body: { host_device_id: hostId, require_pin_every_session: checked }
      }).then(function (data) {
        if (data && data.settings) {
          _hostSettingsMap[hostId] = data.settings;
        }
        notifyToast(
          t('Host Security Updated', 'Keamanan Host Diperbarui'),
          checked
            ? t('One-time PIN is now required every session.', 'PIN sekali pakai wajib untuk setiap sesi.')
            : t('Same-account devices can connect directly without PIN.', 'Perangkat akun sendiri bisa konek langsung tanpa PIN.'),
          'ok'
        );
      }).catch(function (err) {
        el.checked = !checked;
        notifyToast(t('Update Failed', 'Gagal Memperbarui'), err.message, 'error');
      });
    });

    var pinInput = document.getElementById('ssGuestPinInput');
    if (pinInput) {
      pinInput.addEventListener('input', function () {
        var upper = this.value.toUpperCase();
        var filtered = upper.replace(/[^2-9A-HJ-NP-Z]/g, '').slice(0, 8);
        if (upper.replace(/[\s-]/g, '').length !== filtered.length && /[01IO]/.test(upper)) {
          _feedback = {
            text: t('Characters 0, 1, I, and O are not used in PIN codes.', 'Karakter 0, 1, I, dan O tidak dipakai pada kode PIN.'),
            tone: 'info'
          };
          renderFeedback();
        }
        this.value = filtered;
      });
    }
  }

  function renderViewerBottomBar() {
    var bar = document.getElementById('ssViewerBottomBar');
    if (!bar) return;
    var isAndroidHost = _viewerTarget && (_viewerTarget.target_kind === 'android_host' || _viewerTarget.platform === 'android');
    var isVirtual = Boolean(_viewerTarget && _viewerTarget.display_mode === 'virtual');
    var html = '';
    if (isAndroidHost) {
      var audioBtn = '<button type="button" class="ss-viewer-btn is-icon-only' + (_viewerAudioEnabled ? ' is-active' : '') + '" id="btnSsViewerAudioToggle" aria-pressed="' + (_viewerAudioEnabled ? 'true' : 'false') + '" aria-label="' + esc(_viewerAudioEnabled ? t('Audio On', 'Audio Nyala') : t('Audio Off', 'Audio Mati')) + '" title="' + esc(_viewerAudioEnabled ? t('Audio On (focused window)', 'Audio Nyala (jendela aktif)') : t('Audio Off', 'Audio Mati')) + '">' + viewerIcon(_viewerAudioEnabled ? 'vol_up' : 'audio_off') + '</button>';
      var resizeBtn = isVirtual
        ? '<button type="button" class="ss-viewer-btn is-icon-only' + (_viewerResizeMode === 'flex' ? ' is-active' : '') + '" id="btnSsViewerResizeMode" aria-pressed="' + (_viewerResizeMode === 'flex' ? 'true' : 'false') + '" aria-label="' + esc(_viewerResizeMode === 'flex' ? 'Flex' : 'Fit') + '" title="' + esc(_viewerResizeMode === 'flex' ? t('Flex: app layout follows window size', 'Flex: tata letak aplikasi ikut ukuran jendela') : t('Fit: window follows app size', 'Fit: jendela ikut rasio aplikasi')) + '">' + viewerIcon(_viewerResizeMode === 'flex' ? 'flex' : 'fit') + '</button>'
        : '';
      var volBtns = isVirtual
        ? ''
        : '<button type="button" class="ss-viewer-btn is-icon-only" data-ss-nav="4" aria-label="Volume Down" title="Volume Down">' + viewerIcon('vol_down') + '</button>' +
          '<button type="button" class="ss-viewer-btn is-icon-only" data-ss-nav="3" aria-label="Volume Up" title="Volume Up">' + viewerIcon('vol_up') + '</button>';
      var screenOffLabel = _viewerPhoneScreenOff ? t('Screen On (Alt+O)', 'Nyalakan Layar (Alt+O)') : t('Screen Off (Alt+O)', 'Matikan Layar (Alt+O)');
      var screenOffBtn =
        '<button type="button" class="ss-viewer-btn is-icon-only' + (_viewerPhoneScreenOff ? ' is-active' : '') + '" id="btnSsDisplayPower" aria-pressed="' + (_viewerPhoneScreenOff ? 'true' : 'false') + '" aria-label="' + esc(screenOffLabel) + '" title="' + esc(screenOffLabel) + '">' + viewerIcon(_viewerPhoneScreenOff ? 'screen_on' : 'screen_off') + '</button>';
      var privacyLabel = _viewerPrivacyPaused ? t('Resume Screen', 'Lanjutkan Layar') : t('Privacy Pause', 'Jeda Privasi');
      html =
        '<button type="button" class="ss-viewer-btn is-icon-only" data-ss-nav="0" aria-label="Back (Alt+B)" title="Back (Alt+B)">' + viewerIcon('back') + '</button>' +
        '<button type="button" class="ss-viewer-btn is-icon-only" data-ss-nav="1" aria-label="Home (Alt+H)" title="Home (Alt+H)">' + viewerIcon('home') + '</button>' +
        '<button type="button" class="ss-viewer-btn is-icon-only" data-ss-nav="2" aria-label="Recents (Alt+S)" title="Recents (Alt+S)">' + viewerIcon('recents') + '</button>' +
        '<button type="button" class="ss-viewer-btn is-icon-only" data-ss-nav="7" aria-label="Notifications (Alt+N)" title="Notifications (Alt+N)">' + viewerIcon('bell') + '</button>' +
        '<button type="button" class="ss-viewer-btn is-icon-only" data-ss-nav="10" aria-label="Rotate (Alt+R)" title="Rotate (Alt+R)">' + viewerIcon('rotate') + '</button>' +
        audioBtn +
        resizeBtn +
        volBtns +
        screenOffBtn +
        '<button type="button" class="ss-viewer-btn is-icon-only" data-ss-nav="5" aria-label="Power (Alt+P)" title="Power (Alt+P)">' + viewerIcon('power') + '</button>' +
        '<button type="button" class="ss-viewer-btn is-icon-only' + (_viewerPrivacyPaused ? ' is-active' : '') + '" id="btnSsPrivacyPause" aria-pressed="' + (_viewerPrivacyPaused ? 'true' : 'false') + '" title="' + esc(privacyLabel) + '" aria-label="' + esc(privacyLabel) + '">' + viewerIcon(_viewerPrivacyPaused ? 'privacy_on' : 'privacy_off') + '</button>';
    } else {
      var displays = [];
      var appWindows = [];
      _viewerMonitors.forEach(function (m) {
        if (!m || !m.id) return;
        if (String(m.id).indexOf('win:') === 0) appWindows.push(m);
        else displays.push(m);
      });
      var renderOpt = function (m) {
        var sel = _viewerSelectedMonitorId && m.id === _viewerSelectedMonitorId ? ' selected' : '';
        return '<option value="' + esc(m.id) + '"' + sel + '>' + esc(m.name || m.id) + '</option>';
      };
      var monOpts = '';
      if (displays.length && appWindows.length) {
        monOpts =
          '<optgroup label="' + esc(t('Displays', 'Layar')) + '">' + displays.map(renderOpt).join('') + '</optgroup>' +
          '<optgroup label="' + esc(t('App Windows', 'Jendela Aplikasi')) + '">' + appWindows.map(renderOpt).join('') + '</optgroup>';
      } else if (_viewerMonitors.length) {
        monOpts = _viewerMonitors.map(renderOpt).join('');
      } else {
        monOpts = '<option value="PRIMARY">Display 1</option>';
      }
      html =
        '<div class="ss-viewer-select-wrap">' +
          '<select class="ss-viewer-select" id="selSsMonitor" aria-label="Monitor / Window">' + monOpts + '</select>' +
          '<span class="ss-viewer-select-chevron" aria-hidden="true">' + iconSvg('chevron') + '</span>' +
        '</div>' +
        '<div class="ss-viewer-select-wrap">' +
          '<select class="ss-viewer-select" id="selSsQuality" aria-label="Quality">' +
            '<option value="auto">Auto</option>' +
            '<option value="1080p60">1080p 60</option>' +
            '<option value="720p60">720p 60</option>' +
            '<option value="1440p60">1440p 60</option>' +
          '</select>' +
          '<span class="ss-viewer-select-chevron" aria-hidden="true">' + iconSvg('chevron') + '</span>' +
        '</div>' +
        '<button type="button" class="ss-viewer-btn is-icon-only" data-ss-sc="1" aria-label="Esc" title="Esc">' + viewerIcon('esc') + '</button>' +
        '<button type="button" class="ss-viewer-btn is-icon-only" data-ss-sc="91" aria-label="Win / Start" title="Win / Start">' + viewerIcon('win') + '</button>' +
        '<button type="button" class="ss-viewer-btn is-icon-only" id="btnSsAltTab" aria-label="Alt+Tab" title="Alt+Tab">' + viewerIcon('alttab') + '</button>' +
        '<button type="button" class="ss-viewer-btn is-icon-only" id="btnSsReleaseAll" aria-label="' + esc(t('Release stuck keys', 'Lepas semua tombol')) + '" title="' + esc(t('Release stuck keys', 'Lepas semua tombol')) + '">' + viewerIcon('release') + '</button>';
    }
    bar.innerHTML = html;
  }

  function updateViewerHud() {
    var badge = document.getElementById('ssViewerRouteBadge');
    if (badge) {
      var tier = String(_viewerLastStats.route_tier || 'lan').toLowerCase();
      badge.textContent = tier.toUpperCase();
      badge.className = 'ss-viewer-route-badge' + (tier === 'p2p' ? ' is-p2p' : (tier === 'relay' ? ' is-relay' : ''));
    }
    var set = function (id, val) {
      var el = document.getElementById(id);
      if (el) el.textContent = val;
    };
    set('ssHudFps', Math.round(_viewerLastStats.fps || 0) + ' fps');
    set('ssHudRtt', Math.round(_viewerLastStats.net_rtt_ms || 0) + ' ms');
    set('ssHudLoss', Number(_viewerLastStats.packet_loss_pct || 0).toFixed(1) + '%');
    set('ssHudBitrate', Math.round(_viewerLastStats.bitrate_kbps || 0) + ' kbps');
    set('ssHudCodec', String(_viewerLastStats.host_codec || _viewerLastStats.codec || 'H.264'));
    var capMs = Number(_viewerLastStats.capture_ms || 0);
    var encMs = Number(_viewerLastStats.encode_ms || 0);
    var hostRow = document.getElementById('ssHudHostRow');
    if (hostRow) hostRow.hidden = !(capMs > 0 || encMs > 0);
    set('ssHudHostMs', capMs.toFixed(1) + ' / ' + encMs.toFixed(1) + ' ms');
  }

  function bindViewerEvents(viewer) {
    viewer.addEventListener('click', function (ev) {
      var btn = ev.target && ev.target.closest ? ev.target.closest('button') : null;
      if (!btn) return;
      if (btn.id === 'btnSsViewerStop') {
        closeViewer();
        return;
      }
      if (btn.id === 'btnSsViewerErrDismiss') {
        _viewerErrorBanner = '';
        renderViewerErrorBanner();
        return;
      }
      if (btn.id === 'btnSsViewerAudioToggle') {
        _viewerAudioEnabled = !_viewerAudioEnabled;
        var av = document.getElementById('ssViewerVideo');
        if (av) {
          av.muted = !_viewerAudioEnabled;
          if (_viewerAudioEnabled) av.play().catch(function () {});
        }
        sendAudioFocus(_viewerAudioEnabled, true);
        renderViewerBottomBar();
        return;
      }
      if (btn.id === 'btnSsViewerResizeMode') {
        _viewerResizeMode = _viewerResizeMode === 'flex' ? 'fit' : 'flex';
        if (_viewerResizeMode === 'fit') {
          if (_viewerResizeDebounceTimer) {
            clearTimeout(_viewerResizeDebounceTimer);
            _viewerResizeDebounceTimer = null;
          }
          _viewerLastVideoAspectKey = '';
          var fv = document.getElementById('ssViewerVideo');
          if (fv && fv.videoWidth > 0 && fv.videoHeight > 0) {
            fitDedicatedViewerWindowToVideo(fv);
          }
        } else {
          _viewerLastSentResizeKey = '';
          scheduleVirtualDisplayResize();
        }
        renderViewerBottomBar();
        return;
      }
      if (btn.id === 'btnSsViewerUnmute') {
        _viewerAudioEnabled = true;
        var uv = document.getElementById('ssViewerVideo');
        if (uv) {
          uv.muted = false;
          uv.play().catch(function () {});
        }
        _viewerAutoMuted = false;
        btn.hidden = true;
        sendAudioFocus(true, true);
        renderViewerBottomBar();
        return;
      }
      if (btn.id === 'btnSsViewerHudToggle') {
        _viewerHudVisible = !_viewerHudVisible;
        var hud = document.getElementById('ssViewerHud');
        if (hud) hud.hidden = !_viewerHudVisible;
        btn.classList.toggle('is-active', _viewerHudVisible);
        return;
      }
      if (btn.id === 'btnSsViewerChromeToggle' || btn.id === 'btnSsViewerChromeRestore') {
        _viewerChromeHidden = !_viewerChromeHidden;
        applyViewerChromeHidden();
        return;
      }
      if (btn.id === 'btnSsViewerPointerLock') {
        if (_viewerPointerLocked) {
          _viewerManualUnlock = true;
          exitPointerLock(false);
        } else {
          _viewerManualUnlock = false;
          enterPointerLock();
        }
        return;
      }
      if (btn.id === 'btnSsViewerFullscreen') {
        var nextFs = !_viewerIsFullscreen;
        if (nextFs && isPcViewer()) enterPointerLock();
        setViewerFullscreen(nextFs);
        return;
      }
      if (btn.id === 'btnSsViewerShortcuts') {
        openShortcutsModal();
        return;
      }
      if (btn.id === 'btnSsViewerInputMode') {
        if (hasAnyHeldInput()) sendReleaseAll();
        _viewerInputMode = _viewerInputMode === 'abs' ? 'rel' : 'abs';
        btn.innerHTML = viewerIcon(_viewerInputMode === 'abs' ? 'direct' : 'trackpad');
        var mLabel = _viewerInputMode === 'abs' ? t('Input mode: Direct', 'Mode input: Langsung') : t('Input mode: Trackpad', 'Mode input: Trackpad');
        btn.setAttribute('aria-label', mLabel);
        btn.title = mLabel;
        btn.classList.toggle('is-active', _viewerInputMode === 'rel');
        return;
      }
      if (btn.id === 'btnSsDisplayPower') {
        setViewerPhoneScreenOff(!_viewerPhoneScreenOff);
        return;
      }
      if (btn.id === 'btnSsPrivacyPause') {
        _viewerPrivacyPaused = !_viewerPrivacyPaused;
        applyViewerPrivacyCurtain();
        var sid = _viewerSessionId || (_activeSession && _activeSession.session_id) || '';
        if (_viewerWs && _viewerWs.readyState === 1 && sid) {
          _viewerWs.send(JSON.stringify({ type: 'privacy_pause', session_id: sid, paused: _viewerPrivacyPaused }));
        }
        return;
      }
      if (btn.id === 'btnSsAltTab') {
        sendKeyScancode(0x38, true, false);
        sendKeyScancode(0x0F, true, false);
        setTimeout(function () {
          sendKeyScancode(0x0F, false, false);
          sendKeyScancode(0x38, false, false);
        }, 40);
        return;
      }
      if (btn.id === 'btnSsReleaseAll') {
        sendReleaseAll();
        return;
      }
      var nav = btn.getAttribute('data-ss-nav');
      if (nav !== null) {
        sendAndroidNav(Number(nav));
        return;
      }
      var sc = btn.getAttribute('data-ss-sc');
      if (sc !== null) {
        var code = Number(sc);
        sendKeyScancode(code, true, code === 91);
        setTimeout(function () { sendKeyScancode(code, false, code === 91); }, 30);
      }
    });

    viewer.addEventListener('change', function (ev) {
      var targetEl = ev.target;
      if (!targetEl) return;
      var sid = _viewerSessionId || (_activeSession && _activeSession.session_id) || '';
      if (targetEl.id === 'selSsMonitor') {
        _viewerSelectedMonitorId = targetEl.value;
        if (_viewerWs && _viewerWs.readyState === 1 && sid) {
          _viewerWs.send(JSON.stringify({
            type: 'monitor_select',
            session_id: sid,
            monitor_id: targetEl.value
          }));
        }
      } else if (targetEl.id === 'selSsQuality') {
        if (_viewerWs && _viewerWs.readyState === 1 && sid) {
          _viewerWs.send(JSON.stringify({
            type: 'quality_select',
            session_id: sid,
            preset: targetEl.value
          }));
        }
      }
    });

    var video = document.getElementById('ssViewerVideo');
    if (video) {
      var resolveVideoNorm = function (ev) {
        var rect = video.getBoundingClientRect();
        if (!rect || rect.width <= 0 || rect.height <= 0) return null;
        var vw = video.videoWidth || rect.width;
        var vh = video.videoHeight || rect.height;
        var vidAspect = vw / Math.max(1, vh);
        var boxAspect = rect.width / Math.max(1, rect.height);
        var contentW, contentH, contentLeft, contentTop;
        if (vidAspect > boxAspect) {
          contentW = rect.width;
          contentH = rect.width / vidAspect;
          contentLeft = rect.left;
          contentTop = rect.top + (rect.height - contentH) * 0.5;
        } else {
          contentH = rect.height;
          contentW = rect.height * vidAspect;
          contentLeft = rect.left + (rect.width - contentW) * 0.5;
          contentTop = rect.top;
        }
        var nx = Math.max(0, Math.min(1, (ev.clientX - contentLeft) / Math.max(1, contentW)));
        var ny = Math.max(0, Math.min(1, (ev.clientY - contentTop) / Math.max(1, contentH)));
        return [nx, ny];
      };
      video.addEventListener('pointermove', function (ev) {
        if (!hasOpenInputChannel()) return;
        var pidKey = String(ev.pointerId);
        var activeTouch = _viewerHeldTouches[pidKey];
        if (activeTouch) {
          ev.preventDefault();
          var tNorm = resolveVideoNorm(ev);
          if (!tNorm) return;
          var qx = Math.max(0, Math.min(65535, Math.round(tNorm[0] * 65535)));
          var qy = Math.max(0, Math.min(65535, Math.round(tNorm[1] * 65535)));
          if (qx === activeTouch.qx && qy === activeTouch.qy) return;
          activeTouch.nx = tNorm[0];
          activeTouch.ny = tNorm[1];
          activeTouch.qx = qx;
          activeTouch.qy = qy;
          sendTouchPoint(activeTouch.slot, 1, tNorm[0], tNorm[1], ev.pressure);
          return;
        }
        if (isNativeTouchPointer(ev)) return;
        if (ev.pointerType === 'mouse' && ev.buttons === 0) {
          releaseHeldMouseButtons();
        }
        if (_viewerPointerLocked) {
          var dx = ev.movementX || 0;
          var dy = ev.movementY || 0;
          if (dx === 0 && dy === 0) return;
          if ((Date.now() - _viewerPointerLockAt) < 100 && (Math.abs(dx) > 400 || Math.abs(dy) > 400)) return;
          sendMoveRel(dx, dy);
        } else if (_viewerInputMode === 'rel') {
          sendMoveRel(ev.movementX || 0, ev.movementY || 0);
        } else {
          var norm = resolveVideoNorm(ev);
          if (norm) sendMoveAbs(norm[0], norm[1]);
        }
      });
      video.addEventListener('pointerdown', function (ev) {
        if (ev.button === 3 || ev.button === 4) ev.preventDefault();
        if (isNativeTouchPointer(ev)) {
          ev.preventDefault();
          if (!hasOpenInputChannel()) return;
          var pidKey = String(ev.pointerId);
          var tNorm = resolveVideoNorm(ev);
          if (!tNorm) return;
          var qx = Math.max(0, Math.min(65535, Math.round(tNorm[0] * 65535)));
          var qy = Math.max(0, Math.min(65535, Math.round(tNorm[1] * 65535)));
          var existingTouch = _viewerHeldTouches[pidKey];
          if (existingTouch) {
            existingTouch.nx = tNorm[0];
            existingTouch.ny = tNorm[1];
            existingTouch.qx = qx;
            existingTouch.qy = qy;
            sendTouchPoint(existingTouch.slot, 1, tNorm[0], tNorm[1], ev.pressure);
            return;
          }
          var slot = allocateViewerTouchSlot();
          if (slot < 0) return;
          _viewerHeldTouches[pidKey] = {
            slot: slot,
            nx: tNorm[0],
            ny: tNorm[1],
            qx: qx,
            qy: qy
          };
          try {
            if (typeof video.setPointerCapture === 'function') {
              video.setPointerCapture(ev.pointerId);
            }
          } catch (_) {}
          sendTouchPoint(slot, 0, tNorm[0], tNorm[1], ev.pressure);
          return;
        }
        if (isPcViewer() && ev.pointerType === 'mouse' && _viewerIsFullscreen && !_viewerPointerLocked && ev.button === 0) {
          enterPointerLock();
        }
        if (!_viewerPointerLocked && _viewerInputMode === 'abs') {
          var norm = resolveVideoNorm(ev);
          if (norm) sendMoveAbs(norm[0], norm[1]);
        }
        var b = mapMouseButton(ev.button);
        if (b >= 0) sendMouseBtn(b, true);
      });
      video.addEventListener('pointerup', function (ev) {
        if (ev.button === 3 || ev.button === 4) ev.preventDefault();
        var pidKey = String(ev.pointerId);
        var activeTouch = _viewerHeldTouches[pidKey];
        if (activeTouch) {
          ev.preventDefault();
          delete _viewerHeldTouches[pidKey];
          try {
            if (typeof video.releasePointerCapture === 'function') {
              video.releasePointerCapture(ev.pointerId);
            }
          } catch (_) {}
          var upNorm = resolveVideoNorm(ev) || [activeTouch.nx, activeTouch.ny];
          sendTouchPoint(activeTouch.slot, 2, upNorm[0], upNorm[1], 0);
          return;
        }
        if (isNativeTouchPointer(ev)) return;
        var b = mapMouseButton(ev.button);
        if (b >= 0) sendMouseBtn(b, false);
      });
      video.addEventListener('auxclick', function (ev) {
        if (ev.button === 3 || ev.button === 4) ev.preventDefault();
      });
      video.addEventListener('pointercancel', function (ev) {
        var pidKey = ev ? String(ev.pointerId) : '';
        var activeTouch = pidKey ? _viewerHeldTouches[pidKey] : null;
        if (activeTouch) {
          delete _viewerHeldTouches[pidKey];
          try {
            if (typeof video.releasePointerCapture === 'function') {
              video.releasePointerCapture(ev.pointerId);
            }
          } catch (_) {}
          sendTouchPoint(activeTouch.slot, 3, activeTouch.nx, activeTouch.ny, 0);
          return;
        }
        if (hasAnyHeldInput()) sendReleaseAll();
      });
      video.addEventListener('pointerleave', function (ev) {
        if (ev && ev.pointerType === 'mouse' && hasAnyHeldInput() && !_viewerPointerLocked) releaseHeldMouseButtons();
      });
      video.addEventListener('gesturestart', function (ev) {
        if (isPcViewer() && _viewerInputMode === 'abs') ev.preventDefault();
      }, { passive: false });
      video.addEventListener('wheel', function (ev) {
        if (!_viewerInputDc || _viewerInputDc.readyState !== 'open') return;
        ev.preventDefault();
        sendScroll(-ev.deltaX, -ev.deltaY);
      }, { passive: false });
      video.addEventListener('contextmenu', function (ev) { ev.preventDefault(); });
    }

    var isTypingTarget = function (el) {
      if (!el || !el.tagName) return false;
      var tag = el.tagName.toUpperCase();
      return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || el.isContentEditable;
    };
    window.addEventListener('keydown', function (ev) {
      var logsModal = document.getElementById('ssLogsModal');
      var scModal = document.getElementById('ssShortcutsModal');
      if (ev.key === 'Escape') {
        if (scModal && scModal.classList.contains('is-open')) {
          ev.preventDefault();
          closeShortcutsModal();
          return;
        }
        if (logsModal && logsModal.classList.contains('is-open')) {
          ev.preventDefault();
          closeLogsModal();
          return;
        }
      }
      if (!isViewerOpen()) return;
      if (isTypingTarget(document.activeElement)) return;
      var kLow = ev.key ? ev.key.toLowerCase() : '';
      // PC-to-PC & viewer control prefix (works even when pointer is locked)
      if (!ev.repeat && ev.ctrlKey && ev.altKey && ev.shiftKey && !ev.metaKey) {
        if (ev.code === 'KeyQ' || kLow === 'q') { ev.preventDefault(); handleViewerShortcutAction('quit'); return; }
        if (ev.code === 'KeyZ' || kLow === 'z') { ev.preventDefault(); handleViewerShortcutAction('toggle_lock'); return; }
        if (ev.code === 'KeyF' || kLow === 'f') { ev.preventDefault(); handleViewerShortcutAction('toggle_fullscreen'); return; }
        if (ev.code === 'KeyH' || kLow === 'h') { ev.preventDefault(); handleViewerShortcutAction('toggle_hud'); return; }
      }
      // Legacy viewer shortcuts (paused while locked so F11 / Alt+F forward to PC host)
      if (!_viewerPointerLocked) {
        if (!ev.repeat && (
          (ev.code === 'F11' && !ev.ctrlKey && !ev.altKey && !ev.metaKey) ||
          (ev.altKey && !ev.ctrlKey && !ev.metaKey && !ev.shiftKey && (ev.code === 'KeyF' || kLow === 'f'))
        )) {
          ev.preventDefault();
          _viewerChromeHidden = !_viewerChromeHidden;
          applyViewerChromeHidden();
          return;
        }
        if (ev.altKey && ev.shiftKey && !ev.ctrlKey && !ev.metaKey && !ev.repeat && (ev.code === 'KeyH' || kLow === 'h')) {
          ev.preventDefault();
          _viewerHudVisible = !_viewerHudVisible;
          var hudEl = document.getElementById('ssViewerHud');
          if (hudEl) hudEl.hidden = !_viewerHudVisible;
          var hudBtn = document.getElementById('btnSsViewerHudToggle');
          if (hudBtn) hudBtn.classList.toggle('is-active', _viewerHudVisible);
          return;
        }
        if (ev.altKey && !ev.ctrlKey && !ev.metaKey && !ev.repeat && (ev.code === 'Slash' || ev.key === '?' || ev.key === '/')) {
          ev.preventDefault();
          if (scModal && scModal.classList.contains('is-open')) closeShortcutsModal();
          else openShortcutsModal();
          return;
        }
      }
      var isAndroidViewer = Boolean(_viewerTarget && (_viewerTarget.target_kind === 'android_host' || _viewerTarget.platform === 'android'));
      if (isAndroidViewer && ev.altKey && !ev.ctrlKey && !ev.metaKey && !ev.repeat) {
        if (!ev.shiftKey) {
          if (ev.code === 'KeyO' || kLow === 'o') {
            ev.preventDefault();
            setViewerPhoneScreenOff(!_viewerPhoneScreenOff);
            return;
          }
          if (ev.code === 'KeyH' || kLow === 'h') { ev.preventDefault(); sendAndroidNav(1); return; }
          if (ev.code === 'KeyB' || kLow === 'b') { ev.preventDefault(); sendAndroidNav(0); return; }
          if (ev.code === 'KeyS' || kLow === 's') { ev.preventDefault(); sendAndroidNav(2); return; }
          if (ev.code === 'KeyM' || kLow === 'm') { ev.preventDefault(); sendAndroidNav(6); return; }
          if (ev.code === 'ArrowUp' || ev.key === 'ArrowUp') { ev.preventDefault(); sendAndroidNav(3); return; }
          if (ev.code === 'ArrowDown' || ev.key === 'ArrowDown') { ev.preventDefault(); sendAndroidNav(4); return; }
          if (ev.code === 'KeyP' || kLow === 'p') { ev.preventDefault(); sendAndroidNav(5); return; }
          if (ev.code === 'KeyN' || kLow === 'n') { ev.preventDefault(); sendAndroidNav(7); return; }
          if (ev.code === 'KeyR' || kLow === 'r') { ev.preventDefault(); sendAndroidNav(10); return; }
          if (ev.code === 'Space' || ev.key === ' ') { ev.preventDefault(); sendAndroidNav(12); return; }
        } else {
          if (ev.code === 'KeyN' || kLow === 'n') { ev.preventDefault(); sendAndroidNav(8); return; }
          if (ev.code === 'KeyC' || kLow === 'c') { ev.preventDefault(); sendAndroidNav(9); return; }
          if (ev.code === 'KeyM' || kLow === 'm') { ev.preventDefault(); sendAndroidNav(11); return; }
          if (ev.code === 'KeyP' || kLow === 'p') {
            ev.preventDefault();
            _viewerPrivacyPaused = !_viewerPrivacyPaused;
            applyViewerPrivacyCurtain();
            var pSid = _viewerSessionId || (_activeSession && _activeSession.session_id) || '';
            if (_viewerWs && _viewerWs.readyState === 1 && pSid) {
              _viewerWs.send(JSON.stringify({ type: 'privacy_pause', session_id: pSid, paused: _viewerPrivacyPaused }));
            }
            return;
          }
          if (ev.code === 'KeyA' || kLow === 'a') {
            ev.preventDefault();
            _viewerAudioEnabled = !_viewerAudioEnabled;
            var aVid = document.getElementById('ssViewerVideo');
            if (aVid) {
              aVid.muted = !_viewerAudioEnabled;
              if (_viewerAudioEnabled) aVid.play().catch(function () {});
            }
            sendAudioFocus(_viewerAudioEnabled, true);
            renderViewerBottomBar();
            return;
          }
        }
      }
      if (!_viewerInputDc || _viewerInputDc.readyState !== 'open') return;
      var mapped = mapKeyboardCodeToScancode(ev.code);
      if (mapped) {
        ev.preventDefault();
        if (ev.repeat && isModifierCode(ev.code)) return;
        sendKeyScancode(mapped[0], true, mapped[1]);
      } else if (ev.key && ev.key.length === 1 && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
        ev.preventDefault();
        sendUnicodeText(ev.key);
      }
    });
    window.addEventListener('keyup', function (ev) {
      if (!isViewerOpen() || !_viewerInputDc || _viewerInputDc.readyState !== 'open') return;
      if (isTypingTarget(document.activeElement)) return;
      var mapped = mapKeyboardCodeToScancode(ev.code);
      if (mapped) {
        ev.preventDefault();
        sendKeyScancode(mapped[0], false, mapped[1]);
      }
    });
    window.addEventListener('myserver:viewer-hook-event', function (ev) {
      if (!isViewerOpen()) return;
      var detail = ev && ev.detail;
      if (!detail) return;
      if (detail.kind === 'shortcut' && detail.action) {
        handleViewerShortcutAction(String(detail.action));
      } else if (detail.kind === 'key' && typeof detail.scancode === 'number') {
        if (detail.scancode === 1 && detail.pressed) {
          var scModal = document.getElementById('ssShortcutsModal');
          var logsModal = document.getElementById('ssLogsModal');
          if (scModal && scModal.classList.contains('is-open')) { closeShortcutsModal(); return; }
          if (logsModal && logsModal.classList.contains('is-open')) { closeLogsModal(); return; }
        }
        sendKeyScancode(detail.scancode, Boolean(detail.pressed), Boolean(detail.extended));
      }
    });
    var onPointerLockChange = function () {
      var vidEl = document.getElementById('ssViewerVideo');
      var locked = Boolean(vidEl && document.pointerLockElement === vidEl);
      if (locked === _viewerPointerLocked) return;
      _viewerPointerLocked = locked;
      var viewerEl = document.getElementById(VIEWER_ID);
      if (viewerEl) viewerEl.classList.toggle('is-pointer-locked', locked);
      if (locked) {
        _viewerPointerLockAt = Date.now();
        _viewerManualUnlock = false;
        syncDesktopInputCapture(shouldCaptureDesktopInput());
        if ((isDesktopTauri() || document.fullscreenElement || document.webkitFullscreenElement) &&
            navigator.keyboard && typeof navigator.keyboard.lock === 'function') {
          try {
            var kLock = navigator.keyboard.lock(['Escape']);
            if (kLock && typeof kLock.catch === 'function') kLock.catch(function () {});
          } catch (_) {}
        }
        showViewerLockHint(t('Cursor locked · Ctrl+Alt+Shift+Z to unlock · Ctrl+Alt+Shift+Q to exit', 'Kursor terkunci · Ctrl+Alt+Shift+Z lepas · Ctrl+Alt+Shift+Q keluar'));
      } else {
        sendReleaseAll();
        syncDesktopInputCapture(shouldCaptureDesktopInput());
        unlockBrowserKeyboard();
      }
      syncViewerPcControlsVisibility();
    };
    document.addEventListener('pointerlockchange', onPointerLockChange);
    var onBrowserFullscreenChange = function () {
      if (isDedicatedViewerWindow() && isDesktopTauri()) return;
      var fsEl = document.fullscreenElement || document.webkitFullscreenElement;
      var viewerEl = document.getElementById(VIEWER_ID);
      var active = Boolean(fsEl && fsEl === viewerEl);
      _viewerIsFullscreen = active;
      _viewerChromeHidden = active;
      applyViewerChromeHidden();
      syncViewerPcControlsVisibility();
      if (!active) unlockBrowserKeyboard();
    };
    document.addEventListener('fullscreenchange', onBrowserFullscreenChange);
    document.addEventListener('webkitfullscreenchange', onBrowserFullscreenChange);
    window.addEventListener('focus', function () {
      if (isViewerOpen()) {
        if (_viewerAudioEnabled) sendAudioFocus(true, true);
        if (shouldCaptureDesktopInput()) syncDesktopInputCapture(true);
      }
    });
    window.addEventListener('blur', function () {
      if (isViewerOpen() && hasAnyHeldInput()) {
        sendReleaseAll();
      }
    });
    window.addEventListener('pagehide', function () {
      if (isViewerOpen()) sendAudioFocus(false, true);
    });
    document.addEventListener('visibilitychange', function () {
      if (document.hidden && isViewerOpen()) {
        if (hasAnyHeldInput()) sendReleaseAll();
      } else if (!document.hidden && isViewerOpen()) {
        if (_viewerAudioEnabled) sendAudioFocus(true, true);
        if (shouldCaptureDesktopInput()) syncDesktopInputCapture(true);
      }
    });
    document.addEventListener('pointerdown', function () {
      if (isViewerOpen() && _viewerAudioEnabled) sendAudioFocus(true, false);
    }, true);
  }

  function buildSignalingWsUrl(tok, role, overrideDeviceId) {
    var base = getSignalingWsBase();
    var wsBase = base.replace(/^https:/i, 'wss:').replace(/^http:/i, 'ws:');
    var devId = overrideDeviceId || getDeviceId();
    return wsBase + '/api/v1/screen-stream/ws?token=' + encodeURIComponent(tok) +
      '&device_id=' + encodeURIComponent(devId) +
      '&device_name=' + encodeURIComponent(getDeviceName()) +
      '&platform=' + encodeURIComponent(isDesktopTauri() ? 'windows' : (isAndroidNative() ? 'android' : 'web')) +
      '&role=' + encodeURIComponent(role || 'client');
  }

  function disconnectHubWs() {
    if (_hubWs) {
      try { _hubWs.close(); } catch (_) {}
      _hubWs = null;
    }
  }

  function connectHubWs() {
    if (isViewerOpen() || !getAuthToken() || typeof WebSocket === 'undefined') return;
    if (window.location && window.location.search && window.location.search.indexOf('window=screen-viewer') !== -1) return;
    if (_hubWs && (_hubWs.readyState === 0 || _hubWs.readyState === 1)) return;
    // Use dedicated '_hub' suffix so Main Window never collides with screen-viewer _viewerWs.
    var hubDeviceId = getDeviceId() + '_hub';
    try {
      var ws = new WebSocket(buildSignalingWsUrl(getAuthToken(), 'client', hubDeviceId));
      _hubWs = ws;
      ws.onopen = function () {
        ws.send(JSON.stringify({
          type: 'hello',
          device_id: hubDeviceId,
          device_name: getDeviceName(),
          platform: isDesktopTauri() ? 'windows' : (isAndroidNative() ? 'android' : 'web'),
          protocol_version: 1,
          host_ready: false
        }));
      };
      ws.onmessage = function (ev) {
        try {
          var msg = JSON.parse(ev.data);
          if (msg.type === 'ping') {
            ws.send(JSON.stringify({ type: 'pong', ts: Math.floor(Date.now() / 1000) }));
          } else if (msg.type === 'host_confirm_request') {
            showHostConfirm(msg);
          } else if (msg.type === 'devices_update' && Array.isArray(msg.targets)) {
            _targets = msg.targets;
            if (_appsPhoneId && !_targets.some(function (x) { return x && x.device_id === _appsPhoneId && x.online !== false; })) {
              closeAppsPicker();
            } else {
              renderTargets();
            }
          } else if (msg.type === 'app_catalog_response') {
            if (msg.request_id && _appsRequestId && msg.request_id !== _appsRequestId) return;
            if (Array.isArray(msg.apps)) {
              if (msg.icons_only) {
                msg.apps.forEach(function (a) {
                  if (a && a.packageName && a.iconBase64) _appsIcons[a.packageName] = a.iconBase64;
                });
                _appsIconInFlight = false;
                renderAppsGridOnly();
                if (_appsIconQueue.length) {
                  setTimeout(scheduleAppsIconBatch, 40);
                }
              } else {
                var offset = Number(msg.offset || 0);
                if (offset === 0) {
                  _appsList = msg.apps.slice();
                } else {
                  var seen = {};
                  _appsList.forEach(function (x) { if (x && x.packageName) seen[x.packageName] = true; });
                  msg.apps.forEach(function (x) {
                    if (x && x.packageName && !seen[x.packageName]) {
                      seen[x.packageName] = true;
                      _appsList.push(x);
                    }
                  });
                }
                msg.apps.forEach(function (a) {
                  if (a && a.packageName && a.iconBase64) _appsIcons[a.packageName] = a.iconBase64;
                });
                if (msg.done !== false) {
                  _appsLoading = false;
                }
                renderAppsGridOnly();
                setTimeout(scheduleAppsIconBatch, 30);
              }
            } else {
              _appsLoading = false;
              _appsIconInFlight = false;
              renderAppsGridOnly();
            }
          } else if (msg.type === 'virtual_display_ready') {
            clearAppsLaunchTimer();
            var readyPkg = String(msg.app_package || _appsLaunchingPkg || '');
            var readyLabel = String(msg.app_label || readyPkg || 'App');
            var readyPhoneId = String(msg.parent_host_device_id || _appsPhoneId || '');
            var readyPhoneName = _appsPhoneName || readyPhoneId || 'Remote Phone';
            _appsLaunchingPkg = '';
            _appsLaunchStreamId = '';
            _appsError = '';
            renderAppsGridOnly();
            openViewer({
              host_device_id: msg.host_device_id,
              parent_host_device_id: readyPhoneId,
              stream_id: msg.stream_id,
              display_mode: 'virtual',
              app_package: readyPkg,
              app_label: readyLabel,
              device_name: readyLabel + ' (' + readyPhoneName + ')',
              platform: 'android',
              target_kind: 'android_host',
              audio_enabled: Boolean(msg.audio_enabled),
              window_label: buildAppWindowLabel(readyPkg)
            });
          } else if (msg.type === 'virtual_display_error') {
            clearAppsLaunchTimer();
            _appsLaunchingPkg = '';
            _appsLaunchStreamId = '';
            var vdErr = formatVirtualError(msg.error, msg.reason);
            _appsError = vdErr;
            renderAppsGridOnly();
            notifyToast(t('App Window Failed', 'Gagal Membuka Aplikasi'), vdErr, 'error');
          } else if (msg.type === 'virtual_display_closed') {
            if (_appsLaunchingPkg && msg.app_package === _appsLaunchingPkg) {
              clearAppsLaunchTimer();
              _appsLaunchingPkg = '';
              _appsLaunchStreamId = '';
              renderAppsGridOnly();
            }
          } else if (msg.type === 'session_kick' || msg.type === 'session_revoked') {
            _activeSession = null;
            renderActiveSession();
          }
        } catch (_) {}
      };
      ws.onclose = function () {
        if (_hubWs === ws) _hubWs = null;
      };
    } catch (_) {}
  }

  function flushPendingIceCandidates() {
    if (!_viewerWs || _viewerWs.readyState !== 1 || !_viewerSessionId || !_viewerPendingIce.length) return;
    var queued = _viewerPendingIce.splice(0, _viewerPendingIce.length);
    for (var i = 0; i < queued.length; i++) {
      var c = queued[i];
      try {
        _viewerWs.send(JSON.stringify({
          type: 'ice_candidate',
          session_id: _viewerSessionId,
          candidate: c.candidate,
          sdp_mid: c.sdpMid,
          sdp_mline_index: c.sdpMLineIndex
        }));
      } catch (_) {}
    }
  }

  function startViewerWebRtc(target) {
    disconnectHubWs();
    teardownViewerWebRtc();
    var stateText = document.getElementById('ssViewerStateText');
    var stateSub = document.getElementById('ssViewerStateSub');
    var placeholder = document.getElementById('ssViewerPlaceholder');
    var unmuteBtn = document.getElementById('btnSsViewerUnmute');
    if (unmuteBtn) unmuteBtn.hidden = true;
    if (placeholder) placeholder.hidden = false;
    if (stateText) stateText.textContent = t('Negotiating ICE & DTLS-SRTP...', 'Menegosiasikan ICE & DTLS-SRTP...');
    if (stateSub) stateSub.textContent = t('Waiting for video frames over DTLS-SRTP', 'Menunggu frame video lewat DTLS-SRTP');

    var tok = getAuthToken();
    if (!tok || typeof RTCPeerConnection === 'undefined') {
      if (stateText) stateText.textContent = t('Waiting for authentication or WebRTC...', 'Menunggu autentikasi atau WebRTC...');
      return;
    }

    var targetHostId = target.host_device_id || target.device_id || '';
    if (!targetHostId) {
      if (stateText) stateText.textContent = t('No target device selected.', 'Belum ada perangkat tujuan dipilih.');
      return;
    }

    apiFetch('/api/v1/screen-stream/ice-config').catch(function () {
      return { ice_servers: [] };
    }).then(function (iceCfg) {
      var pc = new RTCPeerConnection({ iceServers: iceCfg.ice_servers || [] });
      _viewerPc = pc;
      _viewerStream = new MediaStream();
      _viewerAutoMuted = false;
      pc.addTransceiver('video', { direction: 'recvonly' });
      pc.addTransceiver('audio', { direction: 'recvonly' });

      var inputDc = pc.createDataChannel('input', { ordered: false, maxRetransmits: 0 });
      inputDc.binaryType = 'arraybuffer';
      _viewerInputDc = inputDc;
      var inputReliableDc = pc.createDataChannel('input_reliable', { ordered: true });
      inputReliableDc.binaryType = 'arraybuffer';
      _viewerInputReliableDc = inputReliableDc;
      var telemetryDc = pc.createDataChannel('telemetry', { ordered: false, maxRetransmits: 0 });
      _viewerTelemetryDc = telemetryDc;
      telemetryDc.onmessage = function (ev) {
        if (!ev || typeof ev.data !== 'string') return;
        try {
          var snap = JSON.parse(ev.data);
          if (snap && typeof snap === 'object') {
            if (snap.active_codec) _viewerLastStats.host_codec = String(snap.active_codec);
            if (typeof snap.capture_ms === 'number' && isFinite(snap.capture_ms)) _viewerLastStats.capture_ms = snap.capture_ms;
            if (typeof snap.encode_ms === 'number' && isFinite(snap.encode_ms)) _viewerLastStats.encode_ms = snap.encode_ms;
            if (snap.active_gpu) _viewerLastStats.gpu = String(snap.active_gpu);
            updateViewerHud();
          }
        } catch (_) {}
      };

      var requestViewerIceRestart = function (reason) {
        if (pc !== _viewerPc || !_viewerWs || _viewerWs.readyState !== 1 || !_viewerSessionId) return;
        var nowMs = Date.now();
        if (nowMs - _viewerLastIceRestartAt < 4000 || _viewerIceRestartAttempts >= 3) return;
        _viewerLastIceRestartAt = nowMs;
        _viewerIceRestartAttempts++;
        if (stateText) stateText.textContent = t('Recovering connection (ICE restart)...', 'Memulihkan koneksi (ICE restart)...');
        try {
          _viewerWs.send(JSON.stringify({
            type: 'ice_restart',
            session_id: _viewerSessionId,
            reason: reason || 'ice_disconnected'
          }));
        } catch (_) {}
        pc.createOffer({ iceRestart: true }).then(function (offer) {
          if (pc !== _viewerPc) return null;
          return pc.setLocalDescription(offer).then(function () {
            if (pc === _viewerPc && _viewerWs && _viewerWs.readyState === 1 && _viewerSessionId) {
              _viewerWs.send(JSON.stringify({
                type: 'sdp_offer',
                session_id: _viewerSessionId,
                sdp: offer.sdp
              }));
            }
          });
        }).catch(function () {});
      };

      var hidePlaceholderWhenReady = function () {
        var vid = document.getElementById('ssViewerVideo');
        if (vid && vid.videoWidth > 0 && vid.videoHeight > 0) {
          fitDedicatedViewerWindowToVideo(vid);
        }
        if (_viewerPrivacyPaused) return;
        if (vid && vid.videoWidth > 0 && vid.videoHeight > 0) {
          if (placeholder) placeholder.hidden = true;
        }
      };

      pc.ontrack = function (ev) {
        var vid = document.getElementById('ssViewerVideo');
        if (!vid) return;
        if (ev.track && ev.receiver) {
          try {
            if (ev.track.kind === 'video') {
              if ('jitterBufferTarget' in ev.receiver) {
                ev.receiver.jitterBufferTarget = 0;
              } else if ('playoutDelayHint' in ev.receiver) {
                ev.receiver.playoutDelayHint = 0;
              }
            } else if (ev.track.kind === 'audio') {
              if ('jitterBufferTarget' in ev.receiver) {
                ev.receiver.jitterBufferTarget = 20;
              } else if ('playoutDelayHint' in ev.receiver) {
                ev.receiver.playoutDelayHint = 0.02;
              }
            }
          } catch (_) {}
        }
        if (!_viewerStream) _viewerStream = new MediaStream();
        if (ev.track && _viewerStream.getTracks().indexOf(ev.track) === -1) {
          _viewerStream.addTrack(ev.track);
        }
        if (ev.streams && ev.streams[0]) {
          ev.streams[0].getTracks().forEach(function (tr) {
            if (_viewerStream.getTracks().indexOf(tr) === -1) {
              _viewerStream.addTrack(tr);
            }
          });
        }
        if (vid.srcObject !== _viewerStream) {
          vid.srcObject = _viewerStream;
        }
        vid.onloadeddata = hidePlaceholderWhenReady;
        vid.onplaying = hidePlaceholderWhenReady;
        vid.onresize = hidePlaceholderWhenReady;
        if (!_viewerAudioEnabled) {
          vid.muted = true;
          if (unmuteBtn) unmuteBtn.hidden = true;
        }
        var playPromise = vid.play();
        if (playPromise && typeof playPromise.catch === 'function') {
          playPromise.catch(function () {
            vid.muted = true;
            _viewerAutoMuted = _viewerAudioEnabled;
            if (unmuteBtn && _viewerAudioEnabled) unmuteBtn.hidden = false;
            vid.play().catch(function () {});
          });
        }
      };

      pc.oniceconnectionstatechange = function () {
        if (pc !== _viewerPc) return;
        var iceState = pc.iceConnectionState;
        if (iceState === 'checking') {
          if (stateText) stateText.textContent = t('Checking peer connection (ICE)...', 'Memeriksa jalur P2P (ICE)...');
        } else if (iceState === 'connected' || iceState === 'completed') {
          if (_viewerIceRestartTimer) { clearTimeout(_viewerIceRestartTimer); _viewerIceRestartTimer = null; }
          _viewerIceRestartAttempts = 0;
          if (!_viewerConnectedAt) _viewerConnectedAt = Date.now();
          if (_viewerAudioEnabled) sendAudioFocus(true, true);
          if (!_viewerPrivacyPaused && stateText) {
            stateText.textContent = t('Connected — waiting for first frame...', 'Terhubung — menunggu frame pertama...');
          }
        } else if (iceState === 'disconnected') {
          if (placeholder) placeholder.hidden = false;
          if (stateText) stateText.textContent = t('Connection interrupted — recovering...', 'Koneksi terganggu — memulihkan...');
          if (_viewerIceRestartTimer) clearTimeout(_viewerIceRestartTimer);
          _viewerIceRestartTimer = setTimeout(function () {
            _viewerIceRestartTimer = null;
            if (pc === _viewerPc && pc.iceConnectionState === 'disconnected') {
              requestViewerIceRestart('ice_disconnected');
            }
          }, 3000);
        } else if (iceState === 'failed') {
          if (_viewerIceRestartTimer) { clearTimeout(_viewerIceRestartTimer); _viewerIceRestartTimer = null; }
          if (placeholder) placeholder.hidden = false;
          if (stateText) stateText.textContent = t('ICE connection failed. Check LAN/ZeroTier/TURN.', 'Koneksi ICE gagal. Cek jaringan LAN/ZeroTier/TURN.');
          requestViewerIceRestart('ice_failed');
        }
      };

      pc.onconnectionstatechange = function () {
        if (pc.connectionState === 'failed' && stateText) {
          if (placeholder) placeholder.hidden = false;
          stateText.textContent = t('WebRTC peer connection failed.', 'Koneksi WebRTC gagal.');
        }
      };

      pc.onicecandidate = function (ev) {
        if (!ev || !ev.candidate || !ev.candidate.candidate) return;
        // Ignore mDNS .local candidates that non-mDNS Rust ICE agents cannot resolve
        if (ev.candidate.candidate.indexOf('.local') !== -1) return;
        var entry = {
          candidate: ev.candidate.candidate,
          sdpMid: ev.candidate.sdpMid,
          sdpMLineIndex: ev.candidate.sdpMLineIndex
        };
        if (!_viewerWs || _viewerWs.readyState !== 1 || !_viewerSessionId) {
          _viewerPendingIce.push(entry);
          return;
        }
        try {
          _viewerWs.send(JSON.stringify({
            type: 'ice_candidate',
            session_id: _viewerSessionId,
            candidate: entry.candidate,
            sdp_mid: entry.sdpMid,
            sdp_mline_index: entry.sdpMLineIndex
          }));
        } catch (_) {}
      };

      var sendViewerSdpOffer = function () {
        if (_viewerOfferSent || !pc || !_viewerWs || _viewerWs.readyState !== 1 || !_viewerSessionId) return;
        _viewerOfferSent = true;
        if (stateText) stateText.textContent = t('Sending WebRTC offer...', 'Mengirim WebRTC offer...');
        pc.createOffer().then(function (offer) {
          return pc.setLocalDescription(offer).then(function () {
            if (_viewerWs && _viewerWs.readyState === 1 && _viewerSessionId) {
              _viewerWs.send(JSON.stringify({
                type: 'sdp_offer',
                session_id: _viewerSessionId,
                sdp: offer.sdp
              }));
              flushPendingIceCandidates();
            }
          });
        }).catch(function (err) {
          _viewerOfferSent = false;
          if (stateText) stateText.textContent = t('Failed to create WebRTC offer: ', 'Gagal membuat WebRTC offer: ') + (err && err.message ? err.message : '');
        });
      };

      var wsUrl = buildSignalingWsUrl(tok, 'client', getDeviceId());

      try {
        var ws = new WebSocket(wsUrl);
        _viewerWs = ws;
        ws.onopen = function () {
          ws.send(JSON.stringify({
            type: 'hello',
            device_id: getDeviceId(),
            device_name: getDeviceName(),
            platform: isDesktopTauri() ? 'windows' : (isAndroidNative() ? 'android' : 'web'),
            protocol_version: 1,
            host_ready: false
          }));
          ws.send(JSON.stringify({
            type: 'session_request',
            host_device_id: targetHostId,
            client_device_id: getDeviceId(),
            client_name: getDeviceName(),
            mode: target.mode || 'control',
            pin_code: target.pin_code || null,
            guest_ticket: target.guest_ticket || null
          }));
        };
        ws.onerror = function () {
          if (stateText) stateText.textContent = t('Signaling WebSocket error.', 'Gangguan WebSocket signaling.');
        };
        ws.onclose = function () {
          if (_viewerWs !== ws) return;
          _viewerWs = null;
          if (!isViewerOpen() || !_viewerTarget) return;
          var delays = [1000, 2000, 4000, 6000, 8000];
          if (_viewerWsReconnectAttempts >= delays.length) {
            if (stateText) stateText.textContent = t('Signaling disconnected. Close and reconnect.', 'Signaling terputus. Tutup lalu sambungkan ulang.');
            return;
          }
          var waitMs = delays[_viewerWsReconnectAttempts++];
          if (stateText) stateText.textContent = t('Signaling lost — reconnecting...', 'Signaling terputus — menyambung ulang...');
          if (_viewerWsReconnectTimer) clearTimeout(_viewerWsReconnectTimer);
          _viewerWsReconnectTimer = setTimeout(function () {
            _viewerWsReconnectTimer = null;
            if (isViewerOpen() && _viewerTarget && !_viewerWs) {
              var retryTarget = _viewerTarget;
              var savedAttempts = _viewerWsReconnectAttempts;
              startViewerWebRtc(retryTarget);
              _viewerWsReconnectAttempts = savedAttempts;
            }
          }, waitMs);
        };
        ws.onmessage = function (ev) {
          try {
            var msg = JSON.parse(ev.data);
            if (msg.type === 'ping') {
              ws.send(JSON.stringify({ type: 'pong', ts: Math.floor(Date.now() / 1000) }));
              return;
            }
            if (msg.type === 'session_ready') {
              _viewerWsReconnectAttempts = 0;
              if (msg.session_id) {
                _viewerSessionId = String(msg.session_id);
                _activeSession = {
                  session_id: _viewerSessionId,
                  peer_name: target.device_name || msg.host_device_id || 'Host',
                  route_tier: _viewerLastStats.route_tier
                };
                renderActiveSession();
              }
              sendViewerSdpOffer();
              flushPendingIceCandidates();
            } else if (msg.type === 'host_confirm_pending' || msg.type === 'session_pending') {
              if (msg.session_id) _viewerSessionId = String(msg.session_id);
              if (stateText) {
                stateText.textContent = msg.host_online === false
                  ? t('Waiting for host to come online...', 'Menunggu Host aktif kembali...')
                  : t('Waiting for host approval...', 'Menunggu persetujuan Host...');
              }
            } else if (msg.type === 'host_decision') {
              if (msg.accepted) {
                _viewerWsReconnectAttempts = 0;
                if (msg.session_id) {
                  _viewerSessionId = String(msg.session_id);
                  _activeSession = {
                    session_id: _viewerSessionId,
                    peer_name: target.device_name || 'Host',
                    route_tier: _viewerLastStats.route_tier
                  };
                  renderActiveSession();
                }
                sendViewerSdpOffer();
                flushPendingIceCandidates();
              } else {
                var declineMsg = msg.reason || t('Host declined the connection.', 'Host menolak koneksi.');
                notifyToast(t('Connection Declined', 'Koneksi Ditolak'), declineMsg, 'error');
                closeViewer();
              }
            } else if (msg.type === 'sdp_answer' && pc) {
              pc.setRemoteDescription({ type: 'answer', sdp: msg.sdp }).catch(function (err) {
                if (stateText) stateText.textContent = t('SDP answer rejected: ', 'SDP answer ditolak: ') + (err && err.message ? err.message : '');
              });
            } else if (msg.type === 'ice_candidate' && pc && msg.candidate) {
              pc.addIceCandidate({ candidate: msg.candidate, sdpMid: msg.sdp_mid, sdpMLineIndex: msg.sdp_mline_index }).catch(function () {});
            } else if (msg.type === 'privacy_pause') {
              _viewerPrivacyPaused = Boolean(msg.paused);
              applyViewerPrivacyCurtain();
            } else if (msg.type === 'display_power') {
              _viewerPhoneScreenOff = !Boolean(msg.on);
              applyViewerDisplayPowerUi();
            } else if (msg.type === 'monitor_list' && Array.isArray(msg.monitors)) {
              _viewerMonitors = msg.monitors;
              renderViewerBottomBar();
            } else if (msg.type === 'host_confirm_request') {
              showHostConfirm(msg);
            } else if (msg.type === 'virtual_display_error') {
              var vErrText = formatVirtualError(msg.error, msg.reason);
              _viewerErrorBanner = vErrText;
              renderViewerErrorBanner();
              if (stateText) stateText.textContent = vErrText;
            } else if (msg.type === 'virtual_display_closed') {
              closeViewer();
            } else if (msg.type === 'error') {
              var errMsg = msg.message || msg.detail || msg.code || t('Signaling error', 'Gangguan signaling');
              _viewerErrorBanner = errMsg;
              renderViewerErrorBanner();
              if (stateText) stateText.textContent = errMsg;
              notifyToast(t('Stream Error', 'Gangguan Stream'), errMsg, 'error');
            } else if (msg.type === 'session_revoked' || msg.type === 'session_kick') {
              closeViewer();
            }
          } catch (_) {}
        };
      } catch (_) {}

      _viewerHeartbeatTimer = setInterval(function () {
        if (hasAnyHeldInput()) sendInputPacket(0x0A, null);
      }, 150);

      _viewerStatsTimer = setInterval(function () {
        if (!_viewerPc || typeof _viewerPc.getStats !== 'function') return;
        _viewerPc.getStats().then(function (reports) {
          var codecMap = {};
          var candMap = {};
          var activePair = null;
          var videoIn = null;
          reports.forEach(function (r) {
            if (r.type === 'codec') codecMap[r.id] = r;
            else if (r.type === 'local-candidate' || r.type === 'remote-candidate') candMap[r.id] = r;
            else if (r.type === 'candidate-pair' && (r.nominated || r.state === 'succeeded')) {
              if (!activePair || r.nominated) activePair = r;
            } else if (r.type === 'inbound-rtp' && r.kind === 'video') {
              videoIn = r;
            }
          });
          var nowTs = Date.now();
          if (videoIn) {
            var bytes = Number(videoIn.bytesReceived || 0);
            var decoded = Number(videoIn.framesDecoded || 0);
            var lost = Number(videoIn.packetsLost || 0);
            var recvd = Number(videoIn.packetsReceived || 0);
            var dtSec = _viewerPrevStatsTs > 0 ? Math.max(0.25, (nowTs - _viewerPrevStatsTs) / 1000) : 0;
            if (dtSec > 0 && bytes >= _viewerPrevBytes) {
              _viewerLastStats.bitrate_kbps = ((bytes - _viewerPrevBytes) * 8) / dtSec / 1000;
            }
            if (typeof videoIn.framesPerSecond === 'number' && videoIn.framesPerSecond >= 0) {
              _viewerLastStats.fps = videoIn.framesPerSecond;
            } else if (dtSec > 0 && decoded >= _viewerPrevFrames) {
              _viewerLastStats.fps = (decoded - _viewerPrevFrames) / dtSec;
            }
            _viewerPrevBytes = bytes;
            _viewerPrevFrames = decoded;
            _viewerPrevStatsTs = nowTs;
            _viewerLastStats.jitter_ms = Number(videoIn.jitter || 0) * 1000;
            _viewerLastStats.packet_loss_pct = (recvd + lost) > 0 ? (lost / (recvd + lost)) * 100 : 0;
            if (videoIn.codecId && codecMap[videoIn.codecId] && codecMap[videoIn.codecId].mimeType) {
              _viewerLastStats.codec = String(codecMap[videoIn.codecId].mimeType).replace(/^video\//i, '').toUpperCase();
            }
            var vid = document.getElementById('ssViewerVideo');
            if (vid && vid.videoWidth > 0 && vid.videoHeight > 0) {
              fitDedicatedViewerWindowToVideo(vid);
            }
            if (!_viewerPrivacyPaused) {
              if (decoded > 0 && vid && vid.videoWidth > 0 && vid.videoHeight > 0) {
                if (placeholder) placeholder.hidden = true;
              } else if (_viewerConnectedAt > 0 && (nowTs - _viewerConnectedAt) >= 2000 && stateSub) {
                stateSub.textContent =
                  'RX ' + Math.round(_viewerLastStats.bitrate_kbps) + ' kbps · ' +
                  'decoded ' + decoded + ' · ' +
                  (bytes === 0
                    ? t('waiting for host video stream...', 'menunggu aliran video dari host...')
                    : t('waiting for decodable H.264 keyframe...', 'menunggu keyframe H.264 yang valid...'));
              }
            }
          }
          if (activePair) {
            if (typeof activePair.currentRoundTripTime === 'number') {
              _viewerLastStats.net_rtt_ms = activePair.currentRoundTripTime * 1000;
            }
            var lc = candMap[activePair.localCandidateId];
            var rc = candMap[activePair.remoteCandidateId];
            var lType = lc ? String(lc.candidateType || '') : '';
            var rType = rc ? String(rc.candidateType || '') : '';
            var rAddr = rc ? String(rc.address || rc.ip || '') : '';
            if (lType === 'relay' || rType === 'relay') {
              _viewerLastStats.route_tier = 'relay';
            } else if (lType === 'srflx' || rType === 'srflx' || /^100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\./.test(rAddr)) {
              _viewerLastStats.route_tier = 'p2p';
            } else {
              _viewerLastStats.route_tier = 'lan';
            }
          }
          updateViewerHud();
        }).catch(function () {});
      }, 1000);
    });
  }

  function detachVirtualResizeObserver() {
    if (_viewerResizeDebounceTimer) {
      clearTimeout(_viewerResizeDebounceTimer);
      _viewerResizeDebounceTimer = null;
    }
    if (_viewerResizeObserver) {
      try { _viewerResizeObserver.disconnect(); } catch (_) {}
      _viewerResizeObserver = null;
    }
    if (_viewerResizeWindowListener) {
      try { window.removeEventListener('resize', _viewerResizeWindowListener); } catch (_) {}
      _viewerResizeWindowListener = null;
    }
  }

  function computeVirtualResizeDimensions() {
    var stage = document.getElementById('ssViewerStage');
    var cssW = (stage && stage.clientWidth) || window.innerWidth || 0;
    var cssH = (stage && stage.clientHeight) || 0;
    if (cssW < 120 || cssH < 120) return null;
    var dpr = Math.min(2, Math.max(1, window.devicePixelRatio || 1));
    var w = cssW * dpr;
    var h = cssH * dpr;
    // Virtual display DPI is fixed at 320 (2px = 1dp). Keep shorter side >= 720px
    // so logical width stays >= 360dp and mobile apps never zoom or clip in Flex mode.
    var minShort = 720;
    var shortSide = Math.min(w, h);
    if (shortSide < minShort) {
      var upScale = minShort / Math.max(1, shortSide);
      w *= upScale;
      h *= upScale;
    }
    var maxSide = Math.max(w, h);
    if (maxSide > 1920) {
      var downScale = 1920 / maxSide;
      w *= downScale;
      h *= downScale;
    }
    var safeW = Math.max(320, Math.min(1920, Math.round(w))) & ~1;
    var safeH = Math.max(320, Math.min(1920, Math.round(h))) & ~1;
    return { width: safeW, height: safeH };
  }

  function sendVirtualDisplayResizeNow() {
    if (!isDedicatedViewerWindow()) return;
    if (!_viewerTarget || _viewerTarget.display_mode !== 'virtual') return;
    if (_viewerResizeMode !== 'flex') return;
    if (Date.now() < _viewerSuppressResizeUntil) return;
    if (!_viewerWs || _viewerWs.readyState !== 1 || !_viewerSessionId) return;
    var dims = computeVirtualResizeDimensions();
    if (!dims) return;
    var key = dims.width + 'x' + dims.height;
    if (key === _viewerLastSentResizeKey) return;
    _viewerLastSentResizeKey = key;
    try {
      _viewerWs.send(JSON.stringify({
        type: 'display_resize',
        session_id: _viewerSessionId,
        width: dims.width,
        height: dims.height
      }));
    } catch (_) {}
  }

  function scheduleVirtualDisplayResize() {
    if (!isDedicatedViewerWindow()) return;
    if (!_viewerTarget || _viewerTarget.display_mode !== 'virtual') return;
    if (_viewerResizeMode !== 'flex') return;
    if (Date.now() < _viewerSuppressResizeUntil) return;
    if (_viewerResizeDebounceTimer) clearTimeout(_viewerResizeDebounceTimer);
    _viewerResizeDebounceTimer = setTimeout(function () {
      _viewerResizeDebounceTimer = null;
      sendVirtualDisplayResizeNow();
    }, 400);
  }

  function attachVirtualResizeObserver() {
    detachVirtualResizeObserver();
    if (!isDedicatedViewerWindow()) return;
    if (!_viewerTarget || _viewerTarget.display_mode !== 'virtual') return;
    var stage = document.getElementById('ssViewerStage');
    if (typeof ResizeObserver === 'function' && stage) {
      _viewerResizeObserver = new ResizeObserver(function () {
        scheduleVirtualDisplayResize();
      });
      _viewerResizeObserver.observe(stage);
    }
    _viewerResizeWindowListener = function () {
      scheduleVirtualDisplayResize();
    };
    window.addEventListener('resize', _viewerResizeWindowListener);
  }

  function teardownViewerWebRtc() {
    detachVirtualResizeObserver();
    hideViewerLockHint();
    exitPointerLock(true);
    restorePhoneScreenIfOff();
    sendReleaseAll();
    if (_viewerWsReconnectTimer) { clearTimeout(_viewerWsReconnectTimer); _viewerWsReconnectTimer = null; }
    if (_viewerIceRestartTimer) { clearTimeout(_viewerIceRestartTimer); _viewerIceRestartTimer = null; }
    if (_viewerStatsTimer) { clearInterval(_viewerStatsTimer); _viewerStatsTimer = null; }
    if (_viewerHeartbeatTimer) { clearInterval(_viewerHeartbeatTimer); _viewerHeartbeatTimer = null; }
    if (_viewerInputReliableDc) {
      try { _viewerInputReliableDc.close(); } catch (_) {}
      _viewerInputReliableDc = null;
    }
    if (_viewerTelemetryDc) {
      try { _viewerTelemetryDc.close(); } catch (_) {}
      _viewerTelemetryDc = null;
    }
    if (_viewerInputDc) {
      try { _viewerInputDc.close(); } catch (_) {}
      _viewerInputDc = null;
    }
    if (_viewerPc) {
      try { _viewerPc.close(); } catch (_) {}
      _viewerPc = null;
    }
    if (_viewerWs) {
      var closingWs = _viewerWs;
      _viewerWs = null;
      if (closingWs.readyState === 1 && _viewerSessionId) {
        try {
          closingWs.send(JSON.stringify({
            type: 'session_kick',
            session_id: _viewerSessionId,
            reason: 'viewer_closed'
          }));
        } catch (_) {}
      }
      try { closingWs.close(); } catch (_) {}
    }
    _viewerSessionId = '';
    _viewerSelectedMonitorId = '';
    _viewerOfferSent = false;
    _viewerPendingIce = [];
    _viewerWsReconnectAttempts = 0;
    _viewerIceRestartAttempts = 0;
    _viewerLastIceRestartAt = 0;
    _viewerStream = null;
    _viewerAutoMuted = false;
    _viewerPrivacyPaused = false;
    _viewerPhoneScreenOff = false;
    _viewerChromeHidden = false;
    applyViewerChromeHidden();
    _viewerErrorBanner = '';
    _viewerInitialAutoFitDone = false;
    _viewerSuppressResizeUntil = 0;
    _viewerLastSentResizeKey = '';
    renderViewerErrorBanner();
    resetViewerStats();
    var vid = document.getElementById('ssViewerVideo');
    if (vid) vid.srcObject = null;
  }

  function fitDedicatedViewerWindowToVideo(vid) {
    if (_viewerIsFullscreen) return;
    if (!isDedicatedViewerWindow() || !isDesktopTauri()) return;
    if (!vid || !vid.videoWidth || !vid.videoHeight) return;
    var isVirtual = Boolean(_viewerTarget && _viewerTarget.display_mode === 'virtual');
    if (isVirtual && _viewerResizeMode === 'flex' && _viewerInitialAutoFitDone) return;
    var key = vid.videoWidth + 'x' + vid.videoHeight;
    if (key === _viewerLastVideoAspectKey) return;
    _viewerLastVideoAspectKey = key;
    if (isVirtual) _viewerInitialAutoFitDone = true;
    try {
      var tw = window.__TAURI__ && window.__TAURI__.window;
      if (!tw || typeof tw.getCurrentWindow !== 'function' || typeof tw.LogicalSize !== 'function') return;
      var win = tw.getCurrentWindow();
      var vw = vid.videoWidth;
      var vh = vid.videoHeight;
      var isPortrait = vh > vw;
      var topBar = document.querySelector('#screenStreamViewer .ss-viewer-topbar');
      var botBar = document.querySelector('#screenStreamViewer .ss-viewer-bottombar');
      var chromeH = Math.max(88, ((topBar && topBar.offsetHeight) || 56) + ((botBar && botBar.offsetHeight) || 52));
      var availW = Math.max(360, ((window.screen && window.screen.availWidth) || 1280) * 0.88);
      var availH = Math.max(480, ((window.screen && window.screen.availHeight) || 800) * 0.88);
      var maxStageH = Math.max(240, availH - chromeH);
      var stageW, stageH;
      if (isPortrait) {
        stageH = Math.min(760, maxStageH);
        stageW = stageH * (vw / vh);
        if (stageW > availW) {
          stageW = availW;
          stageH = stageW * (vh / vw);
        }
        stageW = Math.max(360, stageW);
      } else {
        var isAndroidHost = _viewerTarget && (_viewerTarget.target_kind === 'android_host' || _viewerTarget.platform === 'android');
        stageW = Math.min(isAndroidHost ? 960 : 1120, availW);
        stageH = stageW * (vh / vw);
        if (stageH > maxStageH) {
          stageH = maxStageH;
          stageW = stageH * (vw / vh);
        }
      }
      var minW = isPortrait ? 280 : 480;
      var minH = isPortrait ? 480 : 300;
      var targetW = Math.max(minW, Math.round(stageW));
      var targetH = Math.max(minH, Math.round(stageH + chromeH));
      _viewerSuppressResizeUntil = Date.now() + 700;
      Promise.resolve(win.setMinSize(new tw.LogicalSize(minW, minH)))
        .catch(function () {})
        .then(function () {
          return win.setSize(new tw.LogicalSize(targetW, targetH));
        })
        .catch(function () {});
    } catch (_) {}
  }

  function openInlineViewer(target) {
    mountDom();
      _viewerTarget = target || { device_name: 'Remote Screen', target_kind: 'pc_host' };
    pushClientLog('viewer', 'open ' + (_viewerTarget.target_kind || _viewerTarget.platform || 'pc') + ' id=' + (_viewerTarget.device_id || _viewerTarget.host_device_id || ''));
    var titleEl = document.getElementById('ssViewerTitle');
    if (titleEl) titleEl.textContent = _viewerTarget.device_name || _viewerTarget.host_device_id || 'Remote Screen';
    _viewerHudVisible = true;
    _viewerChromeHidden = false;
    _viewerManualUnlock = false;
    _viewerPrivacyPaused = false;
    _viewerPhoneScreenOff = false;
    clearHeldInputsLocal();
    applyViewerChromeHidden();
    _viewerErrorBanner = '';
    _viewerResizeMode = 'fit';
    _viewerInitialAutoFitDone = false;
    _viewerSuppressResizeUntil = 0;
    _viewerLastSentResizeKey = '';
    _viewerAudioEnabled = true;
    var vidEl = document.getElementById('ssViewerVideo');
    if (vidEl) vidEl.muted = !_viewerAudioEnabled;
    resetViewerStats();
    renderViewerErrorBanner();
    var hud = document.getElementById('ssViewerHud');
    if (hud) hud.hidden = false;
    renderViewerBottomBar();
    updateViewerHud();
    syncViewerPcControlsVisibility();
    var viewer = document.getElementById(VIEWER_ID);
    if (viewer) viewer.classList.add('active');
    var bootEl = document.getElementById('ssViewerBoot');
    if (bootEl && bootEl.parentNode) bootEl.parentNode.removeChild(bootEl);
    safeScrollLock();
    startViewerWebRtc(_viewerTarget);
    if (shouldCaptureDesktopInput()) syncDesktopInputCapture(true);
    attachVirtualResizeObserver();
  }

  function openViewer(target) {
    var tgt = target || { device_name: 'Remote Screen', target_kind: 'pc_host' };
    var isAndroidHost = tgt.target_kind === 'android_host' || tgt.platform === 'android';
    if (!isAndroidHost && window.MyServerNativeAndroid && typeof window.MyServerNativeAndroid.openNativeRemoteScreen === 'function') {
      try {
        var launched = window.MyServerNativeAndroid.openNativeRemoteScreen(JSON.stringify({
          backendOrigin: getApiBase(),
          authToken: getAuthToken(),
          deviceId: getDeviceId(),
          deviceName: getDeviceName(),
          hostDeviceId: tgt.host_device_id || tgt.device_id || '',
          hostDeviceName: tgt.device_name || 'Remote PC',
          mode: tgt.mode || 'control',
          guestTicket: tgt.guest_ticket || null,
          pinCode: tgt.pin_code || null
        }));
        if (launched) {
          _activeSession = {
            session_id: 'native_' + Date.now(),
            peer_name: tgt.device_name || tgt.host_device_id || 'Remote PC',
            route_tier: 'lan'
          };
          renderActiveSession();
          return;
        }
      } catch (_) {}
    }
    if (isDesktopTauri() && !isDedicatedViewerWindow()) {
      tauriInvoke('open_screen_viewer_window', { params: tgt }).then(function () {
        _activeSession = {
          session_id: 'win_' + Date.now(),
          peer_name: tgt.device_name || tgt.host_device_id || 'Remote Screen',
          route_tier: 'lan'
        };
        renderActiveSession();
      }).catch(function (err) {
        notifyToast(
          t('Opening Inline Viewer', 'Membuka Viewer Langsung'),
          (err && err.message) ? err.message : t('Dedicated window unavailable.', 'Jendela terpisah tidak tersedia.'),
          'info'
        );
        openInlineViewer(tgt);
      });
      return;
    }
    openInlineViewer(tgt);
  }

  function isDedicatedViewerWindow() {
    return Boolean(window.location && window.location.search && window.location.search.indexOf('window=screen-viewer') !== -1);
  }

  var _lastAudioFocusSentAt = 0;

  function sendAudioFocus(focused, force) {
    if (!_viewerWs || _viewerWs.readyState !== 1 || !_viewerSessionId) return;
    var isAndroidHost = _viewerTarget && (_viewerTarget.target_kind === 'android_host' || _viewerTarget.platform === 'android');
    if (!isAndroidHost) return;
    var nowMs = Date.now();
    if (!force && nowMs - _lastAudioFocusSentAt < 800) return;
    _lastAudioFocusSentAt = nowMs;
    try {
      _viewerWs.send(JSON.stringify({
        type: 'audio_focus',
        session_id: _viewerSessionId,
        stream_id: (_viewerTarget && _viewerTarget.stream_id) || 'main',
        focused: Boolean(focused),
        muted: !_viewerAudioEnabled
      }));
    } catch (_) {}
  }

  function closeViewer() {
    pushClientLog('viewer', 'close');
    hideViewerLockHint();
    exitPointerLock(false);
    setViewerFullscreen(false);
    sendAudioFocus(false, true);
    restorePhoneScreenIfOff();
    if (_viewerTarget && _viewerTarget.display_mode === 'virtual' && _viewerWs && _viewerWs.readyState === 1) {
      var parentId = _viewerTarget.parent_host_device_id || '';
      if (parentId) {
        try {
          _viewerWs.send(JSON.stringify({
            type: 'virtual_display_close',
            target_device_id: parentId,
            host_device_id: parentId,
            stream_id: _viewerTarget.stream_id || '',
            app_package: _viewerTarget.app_package || '',
            reason: 'viewer_closed'
          }));
        } catch (_) {}
      }
    }
    teardownViewerWebRtc();
    var viewer = document.getElementById(VIEWER_ID);
    if (viewer) viewer.classList.remove('active');
    _viewerTarget = null;
    safeScrollLock();
    if (isDedicatedViewerWindow() && isDesktopTauri()) {
      var ownLabel = (window.__MYSERVER_SCREEN_VIEWER_BOOTSTRAP__ && window.__MYSERVER_SCREEN_VIEWER_BOOTSTRAP__.windowLabel) || window.__MYSERVER_SCREEN_VIEWER_LABEL__ || 'screen-viewer';
      try {
        if (window.__TAURI__ && window.__TAURI__.window && typeof window.__TAURI__.window.getCurrentWindow === 'function') {
          window.__TAURI__.window.getCurrentWindow().close();
          return;
        }
      } catch (_) {}
      tauriInvoke('plugin:window|close', { label: ownLabel }).catch(function () {
        try { window.close(); } catch (_) {}
      });
      return;
    }
    if (isOpen()) connectHubWs();
  }

  function startPolling() {
    stopPolling();
    _pollTimer = setInterval(function () {
      if (!isOpen() || isViewerOpen()) return;
      fetchData();
    }, 6000);
  }

  function stopPolling() {
    if (_pollTimer) {
      clearInterval(_pollTimer);
      _pollTimer = null;
    }
  }

  function open(initialTab) {
    mountDom();
    if (initialTab === 'mirror_hp' || initialTab === 'remote_pc') {
      _activeSubTab = initialTab;
    }
    var viewEl = document.getElementById(VIEW_ID);
    if (typeof setActiveView === 'function') {
      setActiveView('screen-stream');
    } else if (viewEl) {
      viewEl.style.display = 'flex';
    }
    renderAll();
    fetchData();
    connectHubWs();
    startPolling();
  }

  function close() {
    clearArmed();
    stopPolling();
    if (isViewerOpen()) closeViewer();
    disconnectHubWs();
    if (typeof openToolsView === 'function') {
      openToolsView(true);
    } else {
      var viewEl = document.getElementById(VIEW_ID);
      if (viewEl) viewEl.style.display = 'none';
    }
  }

  function isOpen() {
    if (typeof activeView !== 'undefined') return activeView === 'screen-stream';
    var viewEl = document.getElementById(VIEW_ID);
    return Boolean(viewEl && viewEl.style.display !== 'none');
  }

  function isViewerOpen() {
    var viewer = document.getElementById(VIEWER_ID);
    return Boolean(viewer && viewer.classList.contains('active'));
  }

  function handleBack() {
    var scModal = document.getElementById('ssShortcutsModal');
    if (scModal && scModal.classList.contains('is-open')) {
      closeShortcutsModal();
      return true;
    }
    var logsModal = document.getElementById('ssLogsModal');
    if (logsModal && logsModal.classList.contains('is-open')) {
      closeLogsModal();
      return true;
    }
    if (isViewerOpen()) {
      closeViewer();
      return true;
    }
    return false;
  }

  function setActiveSession(session) {
    _activeSession = session || null;
    mountDom();
    renderActiveSession();
  }

  // Listen for Desktop Tauri sidecar events & Android native viewer close
  try {
    window.addEventListener('myserver:screen-host-event', function (ev) {
      var detail = ev && ev.detail;
      if (!detail) return;
      if (detail.event === 'host_confirm_request') {
        showHostConfirm(detail);
      } else if (detail.event === 'stats' && detail.snapshot) {
        if (!isViewerOpen()) {
          _viewerLastStats = Object.assign({}, _viewerLastStats, detail.snapshot);
          updateViewerHud();
        }
      } else if (detail.event === 'signaling_state') {
        if (_hostStatus) _hostStatus.signaling_connected = Boolean(detail.connected);
        renderDesktopHostCard();
        if (detail.connected) fetchData();
      } else if (detail.event === 'error' && detail.message) {
        if (_hostStatus) _hostStatus.last_error = String(detail.message);
        renderDesktopHostCard();
        notifyToast(t('Host Sidecar Error', 'Error Host Sidecar'), String(detail.message), 'error');
      } else if (detail.event === 'session_state') {
        if (detail.state === 'idle' || detail.state === 'revoked') {
          _activeSession = null;
        } else if (detail.session_id) {
          _activeSession = {
            session_id: detail.session_id,
            peer_name: detail.peer_name,
            route_tier: _viewerLastStats.route_tier
          };
        }
        renderActiveSession();
      }
    });
    window.addEventListener('myserver:screen-viewer-open', function (ev) {
      if (ev && ev.detail) openViewer(ev.detail);
    });
    window.addEventListener('myserver:native-screen-closed', function () {
      _activeSession = null;
      renderActiveSession();
    });
    window.addEventListener('myserver:screen-host-status-changed', function () {
      readAndroidHostStatus();
      renderAndroidHostCard();
    });
  } catch (_) {}

  window.ScreenStreamUI = {
    open: open,
    close: close,
    handleBack: handleBack,
    isOpen: isOpen,
    isViewerOpen: isViewerOpen,
    setSubTab: setSubTab,
    openViewer: openViewer,
    closeViewer: closeViewer,
    openLogsModal: openLogsModal,
    closeLogsModal: closeLogsModal,
    openShortcutsModal: openShortcutsModal,
    closeShortcutsModal: closeShortcutsModal,
    showHostConfirm: showHostConfirm,
    setActiveSession: setActiveSession,
    encodeInputPacket: encodeInputPacket,
    refresh: fetchData
  };
  window.openScreenStreamView = open;
  window.openScreenStreamModal = open;

  // Auto-open viewer when launched inside dedicated Tauri screen-viewer window
  try {
    window.addEventListener('pagehide', function () {
      if (!isDedicatedViewerWindow()) return;
      hideViewerLockHint();
      exitPointerLock(true);
      restorePhoneScreenIfOff();
      if (hasAnyHeldInput()) sendReleaseAll();
      if (_viewerTarget && _viewerTarget.display_mode === 'virtual' && _viewerWs && _viewerWs.readyState === 1 && _viewerTarget.parent_host_device_id) {
        try {
          _viewerWs.send(JSON.stringify({
            type: 'virtual_display_close',
            target_device_id: _viewerTarget.parent_host_device_id,
            host_device_id: _viewerTarget.parent_host_device_id,
            stream_id: _viewerTarget.stream_id || '',
            app_package: _viewerTarget.app_package || '',
            reason: 'window_unloaded'
          }));
        } catch (_) {}
      }
      teardownViewerWebRtc();
    });
    if (isDedicatedViewerWindow()) {
      var bootDedicatedViewer = function () {
        try {
          document.documentElement.style.background = '#0D0F10';
          if (document.body) document.body.style.background = '#0D0F10';
        } catch (_) {}
        mountDom();
        var viewer = document.getElementById(VIEWER_ID);
        if (viewer) viewer.classList.add('active');
        var stateText = document.getElementById('ssViewerStateText');
        if (stateText) stateText.textContent = t('Preparing secure connection...', 'Menyiapkan koneksi aman...');
        var bootEl = document.getElementById('ssViewerBoot');
        if (bootEl && bootEl.parentNode) bootEl.parentNode.removeChild(bootEl);
        var deadline = Date.now() + 5000;
        var waitForBootstrap = function () {
          var params = (window.__MYSERVER_SCREEN_VIEWER_PARAMS__ && typeof window.__MYSERVER_SCREEN_VIEWER_PARAMS__ === 'object')
            ? window.__MYSERVER_SCREEN_VIEWER_PARAMS__
            : {};
          var tok = getAuthToken();
          var wsBase = getSignalingWsBase();
          var ready = Boolean(tok && (!isDesktopTauri() || (wsBase && !isLoopbackUrl(wsBase))));
          if (ready || Date.now() >= deadline) {
            openViewer(params);
            return;
          }
          setTimeout(waitForBootstrap, 80);
        };
        waitForBootstrap();
      };
      if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', bootDedicatedViewer);
      } else {
        bootDedicatedViewer();
      }
    }
  } catch (_) {}
})();
