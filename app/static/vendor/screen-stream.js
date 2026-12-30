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

  // Viewer WebRTC state
  var _viewerPc = null;
  var _viewerWs = null;
  var _hubWs = null;
  var _viewerInputDc = null;
  var _viewerSessionId = '';
  var _viewerOfferSent = false;
  var _viewerPendingIce = [];
  var _viewerStream = null;
  var _viewerAutoMuted = false;
  var _viewerStatsTimer = null;
  var _viewerHeartbeatTimer = null;
  var _viewerSeq = 1;
  var _viewerTarget = null;
  var _viewerHudVisible = true;
  var _viewerInputMode = 'abs'; // 'abs' | 'rel'
  var _viewerPrivacyPaused = false;
  var _viewerMonitors = [];
  var _viewerHeldCount = 0;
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
      gpu: ''
    };
  }

  function applyViewerPrivacyCurtain() {
    var placeholder = document.getElementById('ssViewerPlaceholder');
    var stateText = document.getElementById('ssViewerStateText');
    var stateSub = document.getElementById('ssViewerStateSub');
    var vid = document.getElementById('ssViewerVideo');
    var pBtn = document.getElementById('btnSsPrivacyPause');
    if (pBtn) {
      pBtn.classList.toggle('is-active', _viewerPrivacyPaused);
      pBtn.textContent = _viewerPrivacyPaused ? t('Resume Screen', 'Lanjutkan Layar') : t('Privacy Pause', 'Jeda Privasi');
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
    if (window.MyServerNativeAndroid) return 'My-Server Android';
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
    return '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>';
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

  function sendInputPacket(kind, payload) {
    if (!_viewerInputDc || _viewerInputDc.readyState !== 'open') return;
    try {
      _viewerInputDc.send(encodeInputPacket(kind, payload));
    } catch (_) {}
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

  function sendMouseBtn(btn, pressed) {
    var p = new Uint8Array([btn & 0xFF, pressed ? 1 : 0]);
    if (pressed) _viewerHeldCount++;
    else _viewerHeldCount = Math.max(0, _viewerHeldCount - 1);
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
    if (pressed) _viewerHeldCount++;
    else _viewerHeldCount = Math.max(0, _viewerHeldCount - 1);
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
      MetaLeft: [0x5B, true], MetaRight: [0x5C, true]
    };
    return table[code] || null;
  }

  function sendReleaseAll() {
    _viewerHeldCount = 0;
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
            '<button type="button" class="hero-pill" id="btnSsRefresh">Refresh</button>' +
          '</div>' +
          '<div class="ss-seg-bar" id="ssSegBar" role="tablist" aria-label="Screen Stream mode">' +
            '<span class="ss-seg-pill" aria-hidden="true"></span>' +
            '<button type="button" class="ss-seg-btn is-active" id="btnSsTabPc" role="tab" aria-selected="true" data-ss-tab="remote_pc">' + iconSvg('pc') + '<span id="lblSsTabPc">Remote PC</span></button>' +
            '<button type="button" class="ss-seg-btn" id="btnSsTabPhone" role="tab" aria-selected="false" data-ss-tab="mirror_hp">' + iconSvg('phone') + '<span id="lblSsTabPhone">Remote Phone</span></button>' +
          '</div>' +
          '<div id="ssHostConfirmSlot" hidden></div>' +
          '<div id="ssActiveSessionSlot" hidden></div>' +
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
            '<button type="button" class="ss-viewer-btn" id="btnSsViewerBack" aria-label="Back">Back</button>' +
            '<span class="ss-viewer-title" id="ssViewerTitle">Remote Screen</span>' +
            '<span class="ss-viewer-route-badge" id="ssViewerRouteBadge">LAN</span>' +
          '</div>' +
          '<div class="ss-viewer-top-right">' +
            '<button type="button" class="ss-viewer-btn" id="btnSsViewerUnmute" hidden>Unmute</button>' +
            '<button type="button" class="ss-viewer-btn is-active" id="btnSsViewerHudToggle">HUD</button>' +
            '<button type="button" class="ss-viewer-btn" id="btnSsViewerInputMode">Direct</button>' +
            '<button type="button" class="ss-viewer-btn is-danger" id="btnSsViewerStop">Stop</button>' +
          '</div>' +
        '</div>' +
        '<div class="ss-viewer-stage" id="ssViewerStage">' +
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
    setText('btnSsViewerBack', t('Back', 'Kembali'));
    setText('btnSsViewerStop', t('Stop', 'Berhenti'));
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

  function filteredTargets() {
    var want = _activeSubTab === 'remote_pc' ? 'pc_host' : 'android_host';
    return _targets.filter(function (item) {
      if (!item) return false;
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
        errHtml +
        '<div class="settings-btn-flex-row">' +
          (running
            ? '<button type="button" class="ss-btn-danger" id="btnSsHostStop">' + esc(t('Stop Host', 'Stop Host')) + '</button>'
            : '<button type="button" class="ss-btn-primary" id="btnSsHostStart">' + esc(t('Start Host', 'Mulai Host')) + '</button>') +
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
    var warnHtml =
      (st.secureFlagWarning
        ? '<p class="ss-feedback is-error">' + esc(t('FLAG_SECURE app detected: screen may appear black in Standard Mode.', 'Aplikasi FLAG_SECURE terdeteksi: layar bisa hitam di Mode Standar.')) + '</p>'
        : '') +
      (hostErr
        ? '<p class="ss-feedback is-error">' + esc(String(hostErr)) + '</p>'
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
        renderHostPinToggleHtml(getAndroidHostDeviceId(), 'chkSsAndroidRequirePin') +
        warnHtml +
        '<div class="settings-btn-flex-row">' +
          (running
            ? '<button type="button" class="ss-btn-secondary" id="btnSsAndroidPrivacy">' + esc(paused ? t('Resume', 'Lanjutkan') : t('Privacy Pause', 'Jeda Privasi')) + '</button>' +
              '<button type="button" class="ss-btn-danger" id="btnSsAndroidHostStop">' + esc(t('Stop Sharing', 'Berhenti')) + '</button>'
            : '<button type="button" class="ss-btn-primary" id="btnSsAndroidHostStart">' + esc(t('Start Sharing', 'Mulai Berbagi')) + '</button>') +
        '</div>' +
        setupBtns +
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
    renderDesktopHostCard();
    renderAndroidHostCard();
    renderTargets();
    renderTrustedPeers();
    renderFeedback();
  }

  function setSubTab(tab) {
    _activeSubTab = tab === 'mirror_hp' ? 'mirror_hp' : 'remote_pc';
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
          notifyToast(t('Start Failed', 'Gagal Memulai Host'), err.message, 'error');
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
          readAndroidHostStatus();
          renderAndroidHostCard();
        }
        return;
      }
      if (id === 'btnSsAndroidHostStop') {
        if (isAndroidNative() && typeof window.MyServerNativeAndroid.stopScreenHost === 'function') {
          window.MyServerNativeAndroid.stopScreenHost();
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
    var html = '';
    if (isAndroidHost) {
      html =
        '<button type="button" class="ss-viewer-btn" data-ss-nav="0">Back</button>' +
        '<button type="button" class="ss-viewer-btn" data-ss-nav="1">Home</button>' +
        '<button type="button" class="ss-viewer-btn" data-ss-nav="2">Recents</button>' +
        '<button type="button" class="ss-viewer-btn" data-ss-nav="4">Vol-</button>' +
        '<button type="button" class="ss-viewer-btn" data-ss-nav="3">Vol+</button>' +
        '<button type="button" class="ss-viewer-btn' + (_viewerPrivacyPaused ? ' is-active' : '') + '" id="btnSsPrivacyPause" title="' + esc(t('Toggle Host Privacy Pause (blackout phone screen, mute audio, and pause control on both devices)', 'Aktifkan/matikan Jeda Privasi Host (gelapkan layar HP, bisukan audio, dan jeda kontrol di kedua perangkat)')) + '" aria-label="' + esc(t('Toggle Host Privacy Pause', 'Aktifkan atau matikan Jeda Privasi Host')) + '">' + esc(_viewerPrivacyPaused ? t('Resume Screen', 'Lanjutkan Layar') : t('Privacy Pause', 'Jeda Privasi')) + '</button>';
    } else {
      var monOpts = _viewerMonitors.length
        ? _viewerMonitors.map(function (m) {
            return '<option value="' + esc(m.id) + '">' + esc(m.name || m.id) + '</option>';
          }).join('')
        : '<option value="PRIMARY">Display 1</option>';
      html =
        '<select class="ss-viewer-select" id="selSsMonitor" aria-label="Monitor">' + monOpts + '</select>' +
        '<select class="ss-viewer-select" id="selSsQuality" aria-label="Quality">' +
          '<option value="auto">Auto</option>' +
          '<option value="1080p60">1080p 60</option>' +
          '<option value="720p60">720p 60</option>' +
          '<option value="1440p60">1440p 60</option>' +
        '</select>' +
        '<button type="button" class="ss-viewer-btn" data-ss-sc="1">Esc</button>' +
        '<button type="button" class="ss-viewer-btn" data-ss-sc="91">Win</button>' +
        '<button type="button" class="ss-viewer-btn" id="btnSsAltTab">Alt+Tab</button>' +
        '<button type="button" class="ss-viewer-btn" id="btnSsReleaseAll">Release Keys</button>';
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
    set('ssHudCodec', String(_viewerLastStats.codec || 'H.264'));
  }

  function bindViewerEvents(viewer) {
    viewer.addEventListener('click', function (ev) {
      var btn = ev.target && ev.target.closest ? ev.target.closest('button') : null;
      if (!btn) return;
      if (btn.id === 'btnSsViewerBack' || btn.id === 'btnSsViewerStop') {
        closeViewer();
        return;
      }
      if (btn.id === 'btnSsViewerUnmute') {
        var uv = document.getElementById('ssViewerVideo');
        if (uv) {
          uv.muted = false;
          uv.play().catch(function () {});
        }
        _viewerAutoMuted = false;
        btn.hidden = true;
        return;
      }
      if (btn.id === 'btnSsViewerHudToggle') {
        _viewerHudVisible = !_viewerHudVisible;
        var hud = document.getElementById('ssViewerHud');
        if (hud) hud.hidden = !_viewerHudVisible;
        btn.classList.toggle('is-active', _viewerHudVisible);
        return;
      }
      if (btn.id === 'btnSsViewerInputMode') {
        _viewerInputMode = _viewerInputMode === 'abs' ? 'rel' : 'abs';
        btn.textContent = _viewerInputMode === 'abs' ? 'Direct' : 'Trackpad';
        btn.classList.toggle('is-active', _viewerInputMode === 'rel');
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
        if (!_viewerInputDc || _viewerInputDc.readyState !== 'open') return;
        if (_viewerHeldCount > 0 && ev.pointerType === 'mouse' && ev.buttons === 0) {
          sendReleaseAll();
        }
        if (_viewerInputMode === 'rel') {
          sendMoveRel(ev.movementX || 0, ev.movementY || 0);
        } else {
          var norm = resolveVideoNorm(ev);
          if (norm) sendMoveAbs(norm[0], norm[1]);
        }
      });
      video.addEventListener('pointerdown', function (ev) {
        if (_viewerInputMode === 'abs') {
          var norm = resolveVideoNorm(ev);
          if (norm) sendMoveAbs(norm[0], norm[1]);
        }
        var b = ev.button === 2 ? 1 : (ev.button === 1 ? 2 : 0);
        sendMouseBtn(b, true);
      });
      video.addEventListener('pointerup', function (ev) {
        var b = ev.button === 2 ? 1 : (ev.button === 1 ? 2 : 0);
        sendMouseBtn(b, false);
      });
      video.addEventListener('pointercancel', function () {
        if (_viewerHeldCount > 0) sendReleaseAll();
      });
      video.addEventListener('pointerleave', function () {
        if (_viewerHeldCount > 0) sendReleaseAll();
      });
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
      if (!isViewerOpen() || !_viewerInputDc || _viewerInputDc.readyState !== 'open') return;
      if (isTypingTarget(document.activeElement)) return;
      var mapped = mapKeyboardCodeToScancode(ev.code);
      if (mapped) {
        ev.preventDefault();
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
    window.addEventListener('blur', function () {
      if (isViewerOpen() && _viewerHeldCount > 0) sendReleaseAll();
    });
    document.addEventListener('visibilitychange', function () {
      if (document.hidden && isViewerOpen() && _viewerHeldCount > 0) sendReleaseAll();
    });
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
            renderTargets();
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
        var playPromise = vid.play();
        if (playPromise && typeof playPromise.catch === 'function') {
          playPromise.catch(function () {
            vid.muted = true;
            _viewerAutoMuted = true;
            if (unmuteBtn) unmuteBtn.hidden = false;
            vid.play().catch(function () {});
          });
        }
      };

      pc.oniceconnectionstatechange = function () {
        var iceState = pc.iceConnectionState;
        if (iceState === 'checking') {
          if (stateText) stateText.textContent = t('Checking peer connection (ICE)...', 'Memeriksa jalur P2P (ICE)...');
        } else if (iceState === 'connected' || iceState === 'completed') {
          if (!_viewerConnectedAt) _viewerConnectedAt = Date.now();
          if (!_viewerPrivacyPaused && stateText) {
            stateText.textContent = t('Connected — waiting for first frame...', 'Terhubung — menunggu frame pertama...');
          }
        } else if (iceState === 'disconnected') {
          if (placeholder) placeholder.hidden = false;
          if (stateText) stateText.textContent = t('Connection interrupted — recovering...', 'Koneksi terganggu — memulihkan...');
        } else if (iceState === 'failed') {
          if (placeholder) placeholder.hidden = false;
          if (stateText) stateText.textContent = t('ICE connection failed. Check LAN/ZeroTier/TURN.', 'Koneksi ICE gagal. Cek jaringan LAN/ZeroTier/TURN.');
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
        ws.onmessage = function (ev) {
          try {
            var msg = JSON.parse(ev.data);
            if (msg.type === 'ping') {
              ws.send(JSON.stringify({ type: 'pong', ts: Math.floor(Date.now() / 1000) }));
              return;
            }
            if (msg.type === 'session_ready') {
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
            } else if (msg.type === 'monitor_list' && Array.isArray(msg.monitors)) {
              _viewerMonitors = msg.monitors;
              renderViewerBottomBar();
            } else if (msg.type === 'host_confirm_request') {
              showHostConfirm(msg);
            } else if (msg.type === 'error') {
              var errMsg = msg.message || msg.detail || msg.code || t('Signaling error', 'Gangguan signaling');
              if (stateText) stateText.textContent = errMsg;
              notifyToast(t('Stream Error', 'Gangguan Stream'), errMsg, 'error');
            } else if (msg.type === 'session_revoked' || msg.type === 'session_kick') {
              closeViewer();
            }
          } catch (_) {}
        };
      } catch (_) {}

      _viewerHeartbeatTimer = setInterval(function () {
        if (_viewerHeldCount > 0) sendInputPacket(0x0A, null);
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

  function teardownViewerWebRtc() {
    sendReleaseAll();
    if (_viewerStatsTimer) { clearInterval(_viewerStatsTimer); _viewerStatsTimer = null; }
    if (_viewerHeartbeatTimer) { clearInterval(_viewerHeartbeatTimer); _viewerHeartbeatTimer = null; }
    if (_viewerInputDc) {
      try { _viewerInputDc.close(); } catch (_) {}
      _viewerInputDc = null;
    }
    if (_viewerPc) {
      try { _viewerPc.close(); } catch (_) {}
      _viewerPc = null;
    }
    if (_viewerWs) {
      if (_viewerWs.readyState === 1 && _viewerSessionId) {
        try {
          _viewerWs.send(JSON.stringify({
            type: 'session_kick',
            session_id: _viewerSessionId,
            reason: 'viewer_closed'
          }));
        } catch (_) {}
      }
      try { _viewerWs.close(); } catch (_) {}
      _viewerWs = null;
    }
    _viewerSessionId = '';
    _viewerOfferSent = false;
    _viewerPendingIce = [];
    _viewerStream = null;
    _viewerAutoMuted = false;
    _viewerPrivacyPaused = false;
    resetViewerStats();
    var vid = document.getElementById('ssViewerVideo');
    if (vid) vid.srcObject = null;
  }

  function fitDedicatedViewerWindowToVideo(vid) {
    if (!isDedicatedViewerWindow() || !isDesktopTauri()) return;
    if (!vid || !vid.videoWidth || !vid.videoHeight) return;
    var key = vid.videoWidth + 'x' + vid.videoHeight;
    if (key === _viewerLastVideoAspectKey) return;
    _viewerLastVideoAspectKey = key;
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
    var viewer = document.getElementById(VIEWER_ID);
    var titleEl = document.getElementById('ssViewerTitle');
    if (titleEl) titleEl.textContent = _viewerTarget.device_name || _viewerTarget.host_device_id || 'Remote Screen';
    _viewerHudVisible = true;
    _viewerPrivacyPaused = false;
    resetViewerStats();
    var hud = document.getElementById('ssViewerHud');
    if (hud) hud.hidden = false;
    renderViewerBottomBar();
    updateViewerHud();
    if (viewer) viewer.classList.add('active');
    var bootEl = document.getElementById('ssViewerBoot');
    if (bootEl && bootEl.parentNode) bootEl.parentNode.removeChild(bootEl);
    safeScrollLock();
    startViewerWebRtc(_viewerTarget);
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

  function closeViewer() {
    teardownViewerWebRtc();
    var viewer = document.getElementById(VIEWER_ID);
    if (viewer) viewer.classList.remove('active');
    _viewerTarget = null;
    safeScrollLock();
    if (isDedicatedViewerWindow() && isDesktopTauri()) {
      tauriInvoke('plugin:window|close', { label: 'screen-viewer' }).catch(function () {
        try {
          if (window.__TAURI__ && window.__TAURI__.window && typeof window.__TAURI__.window.getCurrentWindow === 'function') {
            window.__TAURI__.window.getCurrentWindow().close();
            return;
          }
        } catch (_) {}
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
    showHostConfirm: showHostConfirm,
    setActiveSession: setActiveSession,
    encodeInputPacket: encodeInputPacket,
    refresh: fetchData
  };
  window.openScreenStreamView = open;
  window.openScreenStreamModal = open;

  // Auto-open viewer when launched inside dedicated Tauri screen-viewer window
  try {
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
