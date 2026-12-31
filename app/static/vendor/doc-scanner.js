/* =====================================================================
   My-Server Document Scanner - Full-Page Workspace View Module
   Follows My-Server Design System (Backup / File Manager / Gallery / Tools):
   - Full-page sub-views inside #docScannerView (NO bottom sheets).
   - Shared .v3-topbar Back navigation & Floating Dock (Tools active).
   - Desktop Windows Native Tauri Save / Folder Picker / Open Folder.
   - Android APK Native Save / Folder Picker.
   - Web / Safari iPadOS clean Share / Download fallback.
   - Real-time Live Edge Tracking in #dsLiveOverlayRoot viewfinder.
   - Optional server-side OCR toggle (default OFF, ind+eng).
   ===================================================================== */
(function () {
  'use strict';

  var MAX_PAGES = 30;
  var PREVIEW_MAX_DIM = 1200;
  var DEFAULT_LOCAL_DIR = '/storage/emulated/0/Documents/MyServer Scans';
  var LOCAL_PREFS_PREFIX = 'myserver_doc_scanner_v1_';
  var IMAGE_EXT_RE = /\.(jpe?g|png|webp|heic|heif|bmp)$/i;

  var FILTER_DEFS = [
    { id: 'original', label: 'Original' },
    { id: 'magic', label: 'Magic Color' },
    { id: 'document', label: 'Document' },
    { id: 'grayscale', label: 'Grayscale' },
    { id: 'bw', label: 'B&W' }
  ];

  var rootEl = null;
  var liveEl = null;
  var discardModalEl = null;
  var initialized = false;
  var isLiveOpen = false;
  var curPage = 'home'; // home | editor | export | success | settings | picker
  var settingsReturnPage = 'home';
  var pickerReturnPage = 'settings';
  var editorTab = 'crop'; // crop | filter
  var addMenuOpen = false;
  var pages = [];
  var activePageIdx = 0;
  var toastTimer = null;
  var liveToastTimer = null;
  var liveFlashTimer = null;
  var liveStream = null;
  var liveDetectTimer = null;
  var liveRafId = 0;
  var liveLastDetectTs = 0;
  var liveLastVideoTime = -1;
  var liveCamSeq = 0;
  var liveScratchCanvas = null;
  var liveCaptureCanvas = null;
  var liveThumbCanvas = null;
  var liveDetectedQuad = null;
  var liveDisplayQuad = null;
  var liveMissCount = 0;
  var liveStableFrames = 0;
  var liveTracker = null;
  var liveLastViewport = null;
  var isLiveCapturing = false;
  var livePausedForCapture = false;
  var liveCapturePromise = null;
  var liveWorker = null;
  var liveWorkerBlobUrl = null;
  var liveWorkerBusy = false;
  var liveWorkerFailed = false;
  var liveWorkerSeq = 0;
  var liveFacing = 'environment';
  var liveTorchOn = false;
  var liveTorchSupported = false;
  var liveFocusResumeTimer = null;
  var liveFocusHideTimer = null;
  var dsBufPool = { n: 0 };
  var lastExportResult = null;
  var isExporting = false;
  var pickerMode = 'server'; // server | local | import
  var pickerPath = '';
  var pickerSeq = 0;
  var draggingCornerIdx = -1;
  var canvasDisplayMetrics = null;
  var pageSeq = 1;
  var sliderRenderTimer = null;
  var desktopDefaultDirLoaded = false;

  var state = {
    serverFolder: 'Scans',
    localFolder: DEFAULT_LOCAL_DIR,
    saveMode: 'server',
    format: 'pdf',
    pageSize: 'auto',
    quality: 'balanced',
    defaultFilter: 'magic',
    ocrEnabled: false,
    ocrLang: 'ind+eng',
    ocrAvailable: false,
    ocrCanAutoInstall: false,
    ocrInstalling: false,
    ocrLangs: [],
    history: []
  };

  function $(id) { return document.getElementById(id); }

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function formatBytes(b) {
    var n = Math.max(0, Number(b) || 0);
    if (n < 1024) return n + ' B';
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
    return (n / (1024 * 1024)).toFixed(2) + ' MB';
  }

  function defaultDocName() {
    var d = new Date();
    var pad = function (v) { return v < 10 ? '0' + v : String(v); };
    return 'Scan_' + d.getFullYear() + pad(d.getMonth() + 1) + pad(d.getDate()) + '_' + pad(d.getHours()) + pad(d.getMinutes());
  }

  function getDeviceKey() {
    try {
      if (window.MyServerDesktopBridge && typeof window.MyServerDesktopBridge.getStableDeviceId === 'function') {
        var did = window.MyServerDesktopBridge.getStableDeviceId();
        if (did) return did;
      }
      var id = localStorage.getItem('myserver_desktop_device_id') || '';
      if (!id) {
        id = 'dev_' + Math.random().toString(36).slice(2, 10);
        localStorage.setItem('myserver_desktop_device_id', id);
      }
      return id;
    } catch (_) {
      return 'default';
    }
  }

  function getAccountTag() {
    try {
      if (typeof currentUser !== 'undefined' && currentUser) return String(currentUser).trim().toLowerCase();
      if (window.currentUser) return String(window.currentUser).trim().toLowerCase();
    } catch (_) {}
    return 'anon';
  }

  function getLocalPrefsKey() {
    return LOCAL_PREFS_PREFIX + getAccountTag() + '_' + getDeviceKey();
  }

  function isAndroidNativeSaveAvailable() {
    return Boolean(
      window.MyServerNativeAndroid &&
      typeof window.MyServerNativeAndroid.saveLocalBase64File === 'function' &&
      window.MyServerAndroidBridge &&
      window.MyServerAndroidBridge.localFiles &&
      typeof window.MyServerAndroidBridge.localFiles.saveBase64File === 'function'
    );
  }

  function isDesktopNativeSaveAvailable() {
    return Boolean(
      window.MyServerDesktopBridge &&
      typeof window.MyServerDesktopBridge.isNativeTauri === 'function' &&
      window.MyServerDesktopBridge.isNativeTauri() &&
      typeof window.MyServerDesktopBridge.saveLocalBase64File === 'function'
    );
  }

  function hasDirectLocalSave() {
    return isAndroidNativeSaveAvailable() || isDesktopNativeSaveAvailable();
  }

  function isLiveCameraSupported() {
    return Boolean(navigator.mediaDevices && typeof navigator.mediaDevices.getUserMedia === 'function');
  }

  function isNativeMlKitScannerAvailable() {
    try {
      return Boolean(
        window.MyServerNativeAndroid &&
        typeof window.MyServerNativeAndroid.isNativeDocScannerAvailable === 'function' &&
        typeof window.MyServerNativeAndroid.startNativeDocScanner === 'function' &&
        typeof window.MyServerNativeAndroid.readNativeDocScanFileBase64 === 'function' &&
        window.MyServerNativeAndroid.isNativeDocScannerAvailable()
      );
    } catch (_) {
      return false;
    }
  }

  function canCallBackend() {
    return Boolean(typeof authFetch === 'function' && typeof backendOrigin !== 'undefined' && backendOrigin);
  }

  function getLocalPathDisplay() {
    if (isDesktopNativeSaveAvailable() || isAndroidNativeSaveAvailable()) {
      return state.localFolder || DEFAULT_LOCAL_DIR;
    }
    return 'Browser Share / Download';
  }

  function getFolderFromFilePath(fp) {
    var s = String(fp || '').replace(/\\/g, '/');
    var idx = s.lastIndexOf('/');
    return idx > 0 ? s.slice(0, idx) : '';
  }

  function loadLocalPrefs() {
    var hadSavedLocalDir = false;
    try {
      var raw = localStorage.getItem(getLocalPrefsKey());
      if (raw) {
        var p = JSON.parse(raw);
        if (p && typeof p === 'object') {
          if (typeof p.localFolder === 'string' && p.localFolder.trim()) {
            state.localFolder = p.localFolder.trim();
            hadSavedLocalDir = true;
          }
          if (p.saveMode === 'server' || p.saveMode === 'local' || p.saveMode === 'both') state.saveMode = p.saveMode;
          if (p.format === 'pdf' || p.format === 'jpg' || p.format === 'png') state.format = p.format;
          if (p.pageSize === 'auto' || p.pageSize === 'a4' || p.pageSize === 'letter') state.pageSize = p.pageSize;
          if (p.quality === 'compact' || p.quality === 'balanced' || p.quality === 'high') state.quality = p.quality;
          if (typeof p.ocrEnabled === 'boolean') state.ocrEnabled = p.ocrEnabled;
          if (p.ocrLang === 'ind+eng' || p.ocrLang === 'eng' || p.ocrLang === 'ind') state.ocrLang = p.ocrLang;
        }
      }
    } catch (_) {}

    if (isDesktopNativeSaveAvailable() && !hadSavedLocalDir && !desktopDefaultDirLoaded && typeof window.MyServerDesktopBridge.getDefaultScanDir === 'function') {
      desktopDefaultDirLoaded = true;
      window.MyServerDesktopBridge.getDefaultScanDir().then(function (dir) {
        if (dir && typeof dir === 'string') {
          state.localFolder = dir.trim();
          renderHome();
          if (curPage === 'settings') syncSettingsUi();
          if (curPage === 'export') syncExportUi();
        }
      }).catch(function () {});
    } else if (!isDesktopNativeSaveAvailable() && !hadSavedLocalDir) {
      state.localFolder = DEFAULT_LOCAL_DIR;
    }
  }

  function saveLocalPrefs() {
    try {
      localStorage.setItem(getLocalPrefsKey(), JSON.stringify({
        localFolder: state.localFolder,
        saveMode: state.saveMode,
        format: state.format,
        pageSize: state.pageSize,
        quality: state.quality,
        ocrEnabled: state.ocrEnabled,
        ocrLang: state.ocrLang
      }));
    } catch (_) {}
  }

  function toast(msg, durationMs) {
    var text = String(msg || '');
    if (isLiveOpen) {
      var liveToastEl = $('dsLiveToast');
      if (liveToastEl) {
        liveToastEl.textContent = text;
        liveToastEl.classList.add('is-show');
        if (liveToastTimer) clearTimeout(liveToastTimer);
        liveToastTimer = setTimeout(function () {
          var lt = $('dsLiveToast');
          if (lt) lt.classList.remove('is-show');
        }, durationMs || 1600);
        return;
      }
    }
    if (!rootEl) return;
    var el = $('dsToast');
    if (!el) return;
    el.textContent = text;
    el.classList.add('is-show');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(function () {
      el.classList.remove('is-show');
    }, durationMs || 2400);
  }

  async function apiFetch(subPath, opts) {
    if (!canCallBackend()) return null;
    try {
      var url = String(backendOrigin).replace(/\/+$/, '') + '/api/v1/doc-scanner' + subPath;
      var res = await authFetch(url, opts || {});
      if (!res || !res.ok) return null;
      return await res.json();
    } catch (_) {
      return null;
    }
  }

  async function syncServerConfig() {
    var data = await apiFetch('/config');
    if (!data || data.status !== 'ok') {
      renderHome();
      return;
    }
    var prefs = data.prefs || {};
    if (typeof prefs.server_folder === 'string') state.serverFolder = prefs.server_folder || 'Scans';
    if (prefs.default_save_mode) state.saveMode = prefs.default_save_mode;
    if (prefs.default_format) state.format = prefs.default_format;
    if (prefs.default_page_size) state.pageSize = prefs.default_page_size;
    if (prefs.default_quality) state.quality = prefs.default_quality;
    if (prefs.default_filter) state.defaultFilter = prefs.default_filter;
    if (typeof prefs.ocr_enabled === 'boolean') state.ocrEnabled = prefs.ocr_enabled;
    if (prefs.ocr_lang) state.ocrLang = prefs.ocr_lang;
    var ocr = data.ocr || {};
    state.ocrAvailable = Boolean(ocr.available);
    state.ocrCanAutoInstall = Boolean(ocr.can_auto_install);
    state.ocrLangs = Array.isArray(ocr.langs) ? ocr.langs : [];
    state.history = Array.isArray(data.history) ? data.history : [];
    renderHome();
    if (curPage === 'export') syncExportUi();
    if (curPage === 'settings') syncSettingsUi();
  }

  async function pushServerPrefs(patch) {
    saveLocalPrefs();
    if (!canCallBackend()) return;
    var data = await apiFetch('/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch)
    });
    if (data && data.prefs && typeof data.prefs.server_folder === 'string') {
      state.serverFolder = data.prefs.server_folder;
    }
  }

  // ===================== DOM CONSTRUCTION =====================
  function buildDom() {
    if (initialized && rootEl) return;
    rootEl = $('docScannerView');
    if (!rootEl) {
      rootEl = document.createElement('div');
      rootEl.id = 'docScannerView';
      rootEl.className = 'workspace-view';
      rootEl.style.display = 'none';
      var main = document.querySelector('.main-area') || document.body;
      main.appendChild(rootEl);
    }

    rootEl.innerHTML = [
      '<input type="file" id="dsCameraInput" class="ds-sr-file-input" accept="image/*" capture="environment" tabindex="-1" aria-hidden="true" />',
      '<input type="file" id="dsGalleryInput" class="ds-sr-file-input" accept="image/*" multiple tabindex="-1" aria-hidden="true" />',
      '<div class="ds-page-wrap">',

      // SUB-PAGE 1: HOME
      '  <section class="ds-subpage" id="dsPageHome">',
      '    <div class="hero-header">',
      '      <div class="hero-title-wrap">',
      '        <h1 class="hero-title">Document Scanner</h1>',
      '        <p class="hero-sub">Capture, crop &amp; export PDF/JPG/PNG</p>',
      '      </div>',
      '      <button type="button" class="hero-pill" id="btnDsOpenSettings">Paths</button>',
      '    </div>',

      '    <div class="ds-capture-grid" id="dsCaptureGrid">',
      '      <button type="button" class="ds-action-card is-hero" id="btnDsNativeScan" hidden>',
      '        <div class="ds-action-top">',
      '          <span class="ds-action-ico"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7V5a2 2 0 0 1 2-2h2M20 7V5a2 2 0 0 0-2-2h-2M4 17v2a2 2 0 0 0 2 2h2M20 17v2a2 2 0 0 1-2 2h-2"/><path d="M7 12h10"/></svg></span>',
      '          <span class="ds-status-chip is-green">ML Kit</span>',
      '        </div>',
      '        <div><div class="ds-action-title">AI Scan</div><div class="ds-action-desc">Native auto-capture &amp; clean</div></div>',
      '      </button>',

      '      <button type="button" class="ds-action-card is-hero" id="btnDsOsCamera">',
      '        <div class="ds-action-top">',
      '          <span class="ds-action-ico"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z"/><circle cx="12" cy="13" r="4"/></svg></span>',
      '          <span class="ds-status-chip">HDR</span>',
      '        </div>',
      '        <div><div class="ds-action-title">Camera</div><div class="ds-action-desc">Sharp native OS camera</div></div>',
      '      </button>',

      '      <button type="button" class="ds-action-card" id="btnDsLiveCam" hidden>',
      '        <div class="ds-action-top">',
      '          <span class="ds-action-ico tone-blue"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 8V6a2 2 0 0 1 2-2h2M20 8V6a2 2 0 0 0-2-2h-2M4 16v2a2 2 0 0 0 2 2h2M20 16v2a2 2 0 0 1-2 2h-2"/><rect x="8" y="8" width="8" height="8" rx="1.5"/></svg></span>',
      '          <span class="ds-status-chip is-blue">Live</span>',
      '        </div>',
      '        <div><div class="ds-action-title">Live View</div><div class="ds-action-desc">Real-time edge tracking</div></div>',
      '      </button>',

      '      <button type="button" class="ds-action-card" id="btnDsGallery">',
      '        <div class="ds-action-top">',
      '          <span class="ds-action-ico tone-green"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/></svg></span>',
      '          <span class="ds-status-chip">Multi</span>',
      '        </div>',
      '        <div><div class="ds-action-title">Gallery</div><div class="ds-action-desc">Import one or more photos</div></div>',
      '      </button>',

      '      <button type="button" class="ds-action-card" id="btnDsServerImport">',
      '        <div class="ds-action-top">',
      '          <span class="ds-action-ico tone-blue"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg></span>',
      '          <span class="ds-status-chip is-blue">Server</span>',
      '        </div>',
      '        <div><div class="ds-action-title">File Manager</div><div class="ds-action-desc">Pick images on server</div></div>',
      '      </button>',
      '    </div>',

      '    <div class="ds-home-grid">',
      '      <section class="ds-card" aria-label="Save destinations">',
      '        <div class="ds-card-head"><h2 class="ds-card-title">Save Destinations</h2><button type="button" class="ds-pill-btn" id="btnDsEditPaths">Edit Paths</button></div>',
      '        <div class="ds-hairline-list">',
      '          <div class="ds-row"><span class="ds-row-lbl">Default Mode</span><span class="ds-status-chip is-green" id="dsHomeSaveMode">Server Only</span></div>',
      '          <div class="ds-row"><span class="ds-row-lbl">Server Path</span><span class="ds-row-val" id="dsHomeServerPath">/Scans</span></div>',
      '          <div class="ds-row"><span class="ds-row-lbl" id="dsHomeLocalLbl">Local Path</span><span class="ds-row-val" id="dsHomeLocalPath">Browser Share / Download</span></div>',
      '          <div class="ds-row"><span class="ds-row-lbl">Server OCR</span><span class="ds-status-chip" id="dsHomeOcrBadge">Off</span></div>',
      '        </div>',
      '      </section>',

      '      <section class="ds-card" aria-label="Recent scans">',
      '        <div class="ds-card-head"><h2 class="ds-card-title">Recent Scans</h2><button type="button" class="ds-pill-btn" id="btnDsClearHist" hidden>Clear</button></div>',
      '        <div class="ds-hairline-list" id="dsHistList"></div>',
      '      </section>',
      '    </div>',
      '  </section>',

      // SUB-PAGE 2: STUDIO EDITOR (Crop & Filters)
      '  <section class="ds-subpage" id="dsPageEditor" hidden>',
      '    <div class="hero-header">',
      '      <div class="hero-title-wrap">',
      '        <h1 class="hero-title" id="dsPageCounter">1 / 1</h1>',
      '        <p class="hero-sub">Crop, rotate &amp; enhance</p>',
      '      </div>',
      '      <button type="button" class="hero-pill is-primary" id="btnDsOpenExport">Next: Export</button>',
      '    </div>',

      '    <div class="ds-editor-grid">',
      '      <section class="ds-card ds-stage-card" aria-label="Document preview">',
      '        <div class="ds-editor-stage" id="dsEditorStage">',
      '          <div class="ds-canvas-wrap" id="dsCanvasWrap">',
      '            <canvas class="ds-editor-canvas" id="dsEditorCanvas"></canvas>',
      '            <svg class="ds-crop-svg" id="dsCropSvg" aria-hidden="true"><polygon id="dsCropPoly" fill="rgba(166,217,87,0.16)" stroke="#A6D957" stroke-width="2.5"/></svg>',
      '            <div class="ds-corner-handle" data-ds-corner="0" hidden></div>',
      '            <div class="ds-corner-handle" data-ds-corner="1" hidden></div>',
      '            <div class="ds-corner-handle" data-ds-corner="2" hidden></div>',
      '            <div class="ds-corner-handle" data-ds-corner="3" hidden></div>',
      '          </div>',
      '          <div class="ds-loupe" id="dsLoupe" hidden><canvas id="dsLoupeCanvas" width="104" height="104"></canvas></div>',
      '        </div>',
      '      </section>',

      '      <section class="ds-card" aria-label="Editing controls">',
      '        <div class="ds-seg-bar" id="dsEditorTabBar">',
      '          <div class="ds-seg-pill-bg" aria-hidden="true"></div>',
      '          <button type="button" class="ds-seg-btn is-active" id="btnDsTabCrop">Crop &amp; Rotate</button>',
      '          <button type="button" class="ds-seg-btn" id="btnDsTabFilter">Filters &amp; Tune</button>',
      '        </div>',

      '        <div id="dsCropTools" class="ds-tool-row">',
      '          <button type="button" class="ds-pill-btn" id="btnDsAutoDetect">Auto Detect</button>',
      '          <button type="button" class="ds-pill-btn" id="btnDsFullPage">Full Page</button>',
      '          <button type="button" class="ds-pill-btn" id="btnDsRotate">Rotate 90&deg;</button>',
      '          <button type="button" class="ds-pill-btn" id="btnDsMoveLeft" aria-label="Move page left">&larr; Move</button>',
      '          <button type="button" class="ds-pill-btn" id="btnDsMoveRight" aria-label="Move page right">Move &rarr;</button>',
      '          <button type="button" class="ds-pill-btn is-danger" id="btnDsDeletePage">Delete</button>',
      '        </div>',

      '        <div id="dsFilterTools" class="ds-filter-tools" hidden>',
      '          <div class="ds-filter-strip" id="dsFilterStrip"></div>',
      '          <div class="ds-tune-grid">',
      '            <div class="ds-slider-box"><div class="ds-slider-head"><span>Bright</span><span id="dsValBri">0</span></div><input type="range" class="ds-slider" id="dsRngBri" min="-100" max="100" value="0" /></div>',
      '            <div class="ds-slider-box"><div class="ds-slider-head"><span>Contrast</span><span id="dsValCon">0</span></div><input type="range" class="ds-slider" id="dsRngCon" min="-100" max="100" value="0" /></div>',
      '            <div class="ds-slider-box"><div class="ds-slider-head"><span>Sharp</span><span id="dsValShp">0</span></div><input type="range" class="ds-slider" id="dsRngShp" min="-100" max="100" value="0" /></div>',
      '          </div>',
      '          <div class="ds-tool-row is-full"><button type="button" class="ds-pill-btn" id="btnDsApplyAll">Apply to All Pages</button></div>',
      '        </div>',

      '        <div class="ds-card-head" style="padding-top:6px;border-top:1px solid var(--ds-hairline)">',
      '          <h2 class="ds-card-title">Pages</h2>',
      '          <span class="ds-card-meta" id="dsPagesMeta">1 / 30 max</span>',
      '        </div>',
      '        <div class="ds-filmstrip" id="dsFilmstrip"></div>',

      '        <div class="ds-acc-panel" id="dsAddAccPanel">',
      '          <div class="ds-acc-inner">',
      '            <div class="ds-add-row">',
      '              <button type="button" class="ds-pill-btn" id="btnDsAddNativeScan" hidden>AI Scan</button>',
      '              <button type="button" class="ds-pill-btn" id="btnDsAddOsCam">Camera</button>',
      '              <button type="button" class="ds-pill-btn" id="btnDsAddLiveCam" hidden>Live View</button>',
      '              <button type="button" class="ds-pill-btn" id="btnDsAddGallery">Gallery</button>',
      '              <button type="button" class="ds-pill-btn" id="btnDsAddServer">File Manager</button>',
      '            </div>',
      '          </div>',
      '        </div>',
      '      </section>',
      '    </div>',
      '  </section>',

      // SUB-PAGE 3: FULL-PAGE SAVE & EXPORT
      '  <section class="ds-subpage" id="dsPageExport" hidden>',
      '    <div class="hero-header">',
      '      <div class="hero-title-wrap">',
      '        <h1 class="hero-title">Save &amp; Export</h1>',
      '        <p class="hero-sub">Choose format, OCR text layer &amp; destination</p>',
      '      </div>',
      '      <span class="ds-status-chip is-green" id="dsExportPageCount">1 page</span>',
      '    </div>',

      '    <div class="ds-form-grid">',
      '      <section class="ds-card">',
      '        <div class="ds-card-head"><h2 class="ds-card-title">File &amp; Format</h2></div>',
      '        <label class="ds-row-lbl" for="dsFilenameInput">File Name</label>',
      '        <input class="ds-input" id="dsFilenameInput" type="text" maxlength="96" />',
      '        <div class="ds-row-lbl">Format</div>',
      '        <div class="ds-seg-bar is-3" data-ds-seg="format" id="dsSegFormat"><div class="ds-seg-pill-bg" aria-hidden="true"></div><button type="button" class="ds-seg-btn" data-val="pdf">PDF</button><button type="button" class="ds-seg-btn" data-val="jpg">JPG</button><button type="button" class="ds-seg-btn" data-val="png">PNG</button></div>',
      '        <div id="dsPageSizeWrap" style="display:flex;flex-direction:column;gap:8px">',
      '          <div class="ds-row-lbl">PDF Page Size</div>',
      '          <div class="ds-seg-bar is-3" data-ds-seg="pageSize" id="dsSegPageSize"><div class="ds-seg-pill-bg" aria-hidden="true"></div><button type="button" class="ds-seg-btn" data-val="auto">Auto Fit</button><button type="button" class="ds-seg-btn" data-val="a4">A4</button><button type="button" class="ds-seg-btn" data-val="letter">Letter</button></div>',
      '        </div>',
      '        <div class="ds-row-lbl">Quality</div>',
      '        <div class="ds-seg-bar is-3" data-ds-seg="quality" id="dsSegQuality"><div class="ds-seg-pill-bg" aria-hidden="true"></div><button type="button" class="ds-seg-btn" data-val="compact">Compact</button><button type="button" class="ds-seg-btn" data-val="balanced">Balanced</button><button type="button" class="ds-seg-btn" data-val="high">High</button></div>',
      '      </section>',

      '      <section class="ds-card">',
      '        <div class="ds-card-head"><h2 class="ds-card-title">OCR &amp; Destination</h2></div>',
      '        <div class="ds-switch-row">',
      '          <div style="min-width:0"><div class="ds-switch-title">OCR Text Layer</div><div class="ds-switch-sub" id="dsOcrHint">Optional server-side Searchable PDF</div></div>',
      '          <button type="button" class="ds-toggle-pill" id="btnDsOcrToggle" role="switch" aria-checked="false">Off</button>',
      '        </div>',
      '        <div class="ds-acc-panel" id="dsOcrLangPanel">',
      '          <div class="ds-acc-inner" style="padding-top:8px">',
      '            <div class="ds-seg-bar is-3" data-ds-seg="ocrLang" id="dsSegOcrLang"><div class="ds-seg-pill-bg" aria-hidden="true"></div><button type="button" class="ds-seg-btn" data-val="ind+eng">ID + EN</button><button type="button" class="ds-seg-btn" data-val="eng">EN</button><button type="button" class="ds-seg-btn" data-val="ind">ID</button></div>',
      '          </div>',
      '        </div>',
      '        <div style="border-top:1px solid var(--ds-hairline);padding-top:12px;display:flex;flex-direction:column;gap:8px">',
      '          <div class="ds-row-lbl">Save To</div>',
      '          <div class="ds-seg-bar is-3" data-ds-seg="saveMode" id="dsSegSaveMode"><div class="ds-seg-pill-bg" aria-hidden="true"></div><button type="button" class="ds-seg-btn" data-val="server">Server</button><button type="button" class="ds-seg-btn" data-val="local">Local</button><button type="button" class="ds-seg-btn" data-val="both">Both</button></div>',
      '          <div class="ds-switch-sub" id="dsExportPathSummary"></div>',
      '          <button type="button" class="ds-btn-sec" id="btnDsExportEditPaths" style="width:100%;margin-top:4px">Change Save Paths</button>',
      '        </div>',
      '      </section>',
      '    </div>',

      '    <section class="ds-card">',
      '      <div class="ds-action-strip">',
      '        <button type="button" class="ds-btn-sec" id="btnDsExportBack">Back to Edit</button>',
      '        <button type="button" class="ds-btn-pri" id="btnDsConfirmExport">Save Document</button>',
      '      </div>',
      '    </section>',
      '  </section>',

      // SUB-PAGE 4: FULL-PAGE SETTINGS & PATHS
      '  <section class="ds-subpage" id="dsPageSettings" hidden>',
      '    <div class="hero-header">',
      '      <div class="hero-title-wrap">',
      '        <h1 class="hero-title">Scanner Paths</h1>',
      '        <p class="hero-sub">Per-account server folder &amp; per-device local folder</p>',
      '      </div>',
      '      <button type="button" class="hero-pill is-primary" id="btnDsSettingsDone">Done</button>',
      '    </div>',

      '    <div class="ds-form-grid">',
      '      <section class="ds-card">',
      '        <div class="ds-card-head"><h2 class="ds-card-title">Server Path (Account)</h2><span class="ds-status-chip is-green">Synced</span></div>',
      '        <div class="ds-row-val is-wrap" id="dsSetServerPath" style="text-align:left">/Scans</div>',
      '        <div class="ds-switch-sub">Stored per user account on My-Server backend and enforced by folder ACL permissions.</div>',
      '        <div class="ds-action-strip"><button type="button" class="ds-btn-sec" id="btnDsPickServerPath">Choose Server Folder</button></div>',
      '      </section>',

      '      <section class="ds-card">',
      '        <div class="ds-card-head"><h2 class="ds-card-title">Local Path (Device)</h2><span class="ds-status-chip is-blue" id="dsSetLocalBadge">Web</span></div>',
      '        <div class="ds-row-val is-wrap" id="dsSetLocalPath" style="text-align:left"></div>',
      '        <div class="ds-switch-sub" id="dsSetLocalHint"></div>',
      '        <div class="ds-action-strip" id="dsSetLocalBtnRow"><button type="button" class="ds-btn-sec" id="btnDsPickLocalPath">Choose Local Folder</button><button type="button" class="ds-btn-sec" id="btnDsOpenLocalDir" hidden>Open Folder</button></div>',
      '      </section>',
      '    </div>',
      '  </section>',

      // SUB-PAGE 5: FULL-PAGE FOLDER / SERVER IMAGE PICKER
      '  <section class="ds-subpage" id="dsPagePicker" hidden>',
      '    <div class="hero-header">',
      '      <div class="hero-title-wrap">',
      '        <h1 class="hero-title" id="dsPickerTitle">Choose Folder</h1>',
      '        <p class="hero-sub" id="dsPickerCur">/</p>',
      '      </div>',
      '      <button type="button" class="hero-pill is-primary" id="btnDsPickerSelect">Use Folder</button>',
      '    </div>',

      '    <section class="ds-card">',
      '      <div class="ds-card-head">',
      '        <button type="button" class="ds-pill-btn" id="btnDsPickerUp">&larr; Parent Folder</button>',
      '        <button type="button" class="ds-pill-btn" id="btnDsPickerCancel">Cancel</button>',
      '      </div>',
      '      <div class="ds-hairline-list" id="dsPickerList"></div>',
      '    </section>',
      '  </section>',

      // SUB-PAGE 6: FULL-PAGE POST-SAVE SUMMARY
      '  <section class="ds-subpage" id="dsPageSuccess" hidden>',
      '    <div class="hero-header">',
      '      <div class="hero-title-wrap">',
      '        <h1 class="hero-title">Document Saved</h1>',
      '        <p class="hero-sub">Ready in your selected destination</p>',
      '      </div>',
      '      <button type="button" class="hero-pill" id="btnDsScanNewTop">Home</button>',
      '    </div>',

      '    <div class="ds-home-grid" id="dsSuccessGrid"></div>',

      '    <section class="ds-card">',
      '        <div class="ds-action-strip" style="display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px">',
      '          <button type="button" class="ds-btn-sec" id="btnDsOpenFm">Server Folder</button>',
      '          <button type="button" class="ds-btn-sec" id="btnDsOpenSavedLocal" hidden>Local Folder</button>',
      '          <button type="button" class="ds-btn-sec" id="btnDsShareRes">Share</button>',
      '          <button type="button" class="ds-btn-pri" id="btnDsScanNew" style="grid-column:1 / -1">Scan New Document</button>',
      '        </div>',
      '    </section>',
      '  </section>',

      '</div>',
      '<div class="ds-toast" id="dsToast" role="status" aria-live="polite"></div>'
    ].join('');

    // Fullscreen Live Viewfinder overlay (only fullscreen element; true camera UX)
    liveEl = $('dsLiveOverlayRoot');
    if (!liveEl) {
      liveEl = document.createElement('div');
      liveEl.id = 'dsLiveOverlayRoot';
      liveEl.hidden = true;
      liveEl.innerHTML = [
        '<video class="ds-live-video" id="dsLiveVideo" playsinline autoplay muted></video>',
        '<canvas class="ds-live-overlay" id="dsLiveOverlay"></canvas>',
        '<div class="ds-live-top">',
        '  <button type="button" class="ds-live-circle-btn" id="btnDsLiveBack" aria-label="Close camera"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M18 6 6 18M6 6l12 12"/></svg></button>',
        '  <span class="ds-live-status" id="dsLiveStatus">Align document in frame</span>',
        '  <div class="ds-live-top-actions">',
        '    <button type="button" class="ds-live-circle-btn" id="btnDsLiveFlash" aria-label="Toggle flash" aria-pressed="false" hidden><svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg></button>',
        '    <button type="button" class="ds-live-circle-btn" id="btnDsLiveFlip" aria-label="Switch camera"><svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/><path d="M16 16h5v5"/></svg></button>',
        '  </div>',
        '</div>',
        '<div class="ds-live-focus-ring" id="dsLiveFocusRing" aria-hidden="true"><span></span></div>',
        '<div class="ds-live-flash" id="dsLiveFlash" aria-hidden="true"></div>',
        '<div class="ds-live-toast" id="dsLiveToast" role="status" aria-live="polite"></div>',
        '<div class="ds-live-bottom">',
        '  <button type="button" class="ds-live-pill ds-live-count-btn" id="btnDsLiveCount"><span class="ds-live-count-thumb" id="dsLiveThumbWrap" hidden><img id="dsLiveThumbImg" alt="" /></span><span id="dsLiveCountText">0 pages</span></button>',
        '  <button type="button" class="ds-shutter-btn" id="btnDsShutter" aria-label="Capture page"></button>',
        '  <button type="button" class="ds-live-pill is-primary" id="btnDsLiveDone">Done</button>',
        '</div>'
      ].join('');
      document.body.appendChild(liveEl);
    }

    // Canonical My-Server harmonized bottom sheet (mobile) / centered dialog (desktop >= 861px)
    discardModalEl = $('dsDiscardModal');
    if (!discardModalEl) {
      discardModalEl = document.createElement('div');
      discardModalEl.id = 'dsDiscardModal';
      discardModalEl.hidden = true;
      discardModalEl.setAttribute('role', 'dialog');
      discardModalEl.setAttribute('aria-modal', 'true');
      discardModalEl.setAttribute('aria-labelledby', 'dsDiscardTitle');
      discardModalEl.innerHTML = [
        '<div class="ds-modal-sheet" role="document">',
        '  <div class="ds-sheet-handle" aria-hidden="true"></div>',
        '  <div class="ds-modal-head">',
        '    <h3 class="ds-modal-title" id="dsDiscardTitle">Discard Pages?</h3>',
        '    <button type="button" class="ds-modal-close" id="btnDsCloseDiscard" aria-label="Close">',
        '      <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>',
        '    </button>',
        '  </div>',
        '  <div class="ds-modal-card">',
        '    <p class="ds-modal-msg">You have unsaved scanned pages. Leaving the editor will clear this draft.</p>',
        '  </div>',
        '  <div class="ds-modal-actions">',
        '    <button type="button" class="ds-modal-btn is-sec" id="btnDsCancelDiscard">Keep Editing</button>',
        '    <button type="button" class="ds-modal-btn is-danger" id="btnDsConfirmDiscard">Discard</button>',
        '  </div>',
        '</div>'
      ].join('');
      document.body.appendChild(discardModalEl);
    }

    var strip = $('dsFilterStrip');
    if (strip) {
      strip.innerHTML = FILTER_DEFS.map(function (f) {
        return '<button type="button" class="ds-chip" data-ds-filter="' + f.id + '">' + esc(f.label) + '</button>';
      }).join('');
    }
    bindEvents();
    initialized = true;
  }

  // ===================== PAGE NAVIGATION =====================
  function setSegBarPos(barEl, val) {
    if (!barEl) return;
    var btns = Array.prototype.slice.call(barEl.querySelectorAll('.ds-seg-btn'));
    var activeIdx = 0;
    btns.forEach(function (b, idx) {
      var active = b.dataset.val === val;
      b.classList.toggle('is-active', active);
      if (active) activeIdx = idx;
    });
    barEl.classList.remove('pos-0', 'pos-1', 'pos-2');
    barEl.classList.add('pos-' + activeIdx);
  }

  var discardCloseTimer = null;
  var discardOpenRaf = 0;

  function showDiscardModal(show) {
    if (!discardModalEl) return;
    if (discardCloseTimer) { clearTimeout(discardCloseTimer); discardCloseTimer = null; }
    if (discardOpenRaf) { cancelAnimationFrame(discardOpenRaf); discardOpenRaf = 0; }
    var reduced = Boolean(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    if (show) {
      discardModalEl.hidden = false;
      var titleEl = $('dsDiscardTitle');
      if (titleEl) {
        titleEl.classList.remove('text-reveal');
        void titleEl.offsetWidth;
        titleEl.classList.add('text-reveal');
      }
      if (reduced) {
        discardModalEl.classList.add('active');
      } else {
        discardOpenRaf = requestAnimationFrame(function () {
          discardOpenRaf = requestAnimationFrame(function () {
            discardOpenRaf = 0;
            if (discardModalEl && !discardModalEl.hidden) discardModalEl.classList.add('active');
          });
        });
      }
    } else {
      discardModalEl.classList.remove('active');
      if (reduced) {
        discardModalEl.hidden = true;
      } else {
        discardCloseTimer = setTimeout(function () {
          discardCloseTimer = null;
          if (discardModalEl && !discardModalEl.classList.contains('active')) {
            discardModalEl.hidden = true;
          }
        }, 280);
      }
    }
  }

  function setPage(nextPage) {
    curPage = nextPage;
    var map = {
      home: 'dsPageHome',
      editor: 'dsPageEditor',
      export: 'dsPageExport',
      settings: 'dsPageSettings',
      picker: 'dsPagePicker',
      success: 'dsPageSuccess'
    };
    Object.keys(map).forEach(function (k) {
      var el = $(map[k]);
      if (el) el.hidden = k !== nextPage;
    });
    try { window.scrollTo({ top: 0, behavior: 'auto' }); } catch (_) { window.scrollTo(0, 0); }

    if (nextPage === 'home') renderHome();
    else if (nextPage === 'editor') requestAnimationFrame(renderEditor);
    else if (nextPage === 'export') syncExportUi();
    else if (nextPage === 'settings') syncSettingsUi();

    var activeSec = $(map[nextPage]);
    if (activeSec) {
      var h = activeSec.querySelector('h1');
      if (h) {
        h.classList.remove('text-reveal');
        void h.offsetWidth;
        h.classList.add('text-reveal');
      }
    }
  }

  function renderHome() {
    var hasLive = isLiveCameraSupported();
    var hasNativeMl = isNativeMlKitScannerAvailable();
    if ($('btnDsNativeScan')) $('btnDsNativeScan').hidden = !hasNativeMl;
    if ($('btnDsAddNativeScan')) $('btnDsAddNativeScan').hidden = !hasNativeMl;
    if ($('btnDsOsCamera')) $('btnDsOsCamera').classList.toggle('is-hero', !hasNativeMl);
    if ($('btnDsLiveCam')) $('btnDsLiveCam').hidden = !hasLive;
    if ($('btnDsAddLiveCam')) $('btnDsAddLiveCam').hidden = !hasLive;
    if ($('dsCaptureGrid')) {
      $('dsCaptureGrid').classList.toggle('has-live', hasLive);
      $('dsCaptureGrid').classList.toggle('has-native', hasNativeMl);
    }

    var modeLabel = state.saveMode === 'both' ? 'Server + Local' : (state.saveMode === 'local' ? 'Local Only' : 'Server Only');
    if ($('dsHomeSaveMode')) $('dsHomeSaveMode').textContent = modeLabel;
    if ($('dsHomeServerPath')) $('dsHomeServerPath').textContent = '/' + String(state.serverFolder || 'Scans').replace(/^\/+/, '');
    if ($('dsHomeLocalLbl')) {
      $('dsHomeLocalLbl').textContent = isDesktopNativeSaveAvailable()
        ? 'Local Path (Windows)'
        : (isAndroidNativeSaveAvailable() ? 'Local Path (Phone)' : 'Local Save');
    }
    if ($('dsHomeLocalPath')) $('dsHomeLocalPath').textContent = getLocalPathDisplay();

    var ocrBadge = $('dsHomeOcrBadge');
    if (ocrBadge) {
      if (state.ocrInstalling) {
        ocrBadge.textContent = 'Installing...';
        ocrBadge.className = 'ds-status-chip is-blue';
      } else if (!state.ocrAvailable && canCallBackend() && !state.ocrCanAutoInstall) {
        ocrBadge.textContent = 'Unavailable';
        ocrBadge.className = 'ds-status-chip';
      } else if (state.ocrEnabled) {
        ocrBadge.textContent = 'On (' + state.ocrLang.toUpperCase() + ')';
        ocrBadge.className = 'ds-status-chip is-blue';
      } else {
        ocrBadge.textContent = 'Off';
        ocrBadge.className = 'ds-status-chip';
      }
    }

    var hist = state.history || [];
    var histList = $('dsHistList');
    if ($('btnDsClearHist')) $('btnDsClearHist').hidden = hist.length === 0;
    if (histList) {
      if (!hist.length) {
        histList.innerHTML = '<div class="ds-empty">No recent scans yet. Tap Camera, Gallery, or File Manager to start.</div>';
      } else {
        histList.innerHTML = hist.map(function (h) {
          var meta = (h.page_count || 1) + (h.page_count === 1 ? ' page' : ' pages') + ' \u00B7 ' + formatBytes(h.total_bytes || 0);
          if (h.ocr_used) meta += ' \u00B7 OCR';
          var srvDir = '';
          if (Array.isArray(h.server_paths) && h.server_paths.length) {
            srvDir = getFolderFromFilePath(h.server_paths[0]);
          }
          var fmtClass = String(h.format || 'pdf').toLowerCase() === 'pdf' ? 'ds-hist-fmt' : 'ds-hist-fmt is-blue';
          return '<div class="ds-hist-row">' +
            '<span class="' + fmtClass + '">' + esc(h.format || 'pdf') + '</span>' +
            '<div class="ds-hist-copy"><div class="ds-hist-name">' + esc(h.title || 'Scan') + '</div><div class="ds-hist-meta">' + esc(meta) + '</div></div>' +
            (srvDir ? '<button type="button" class="ds-pill-btn" data-ds-open-dir="' + esc(srvDir) + '">Open</button>' : '') +
            (h.id != null ? '<button type="button" class="ds-hist-del-btn" data-ds-del-hist="' + esc(String(h.id)) + '" aria-label="Delete scan history item" title="Delete">&times;</button>' : '') +
          '</div>';
        }).join('');
      }
    }
  }

  // ===================== MULTI-CUE DOCUMENT BOUNDARY DETECTION =====================
  function fullQuad() {
    return [{ x: 0, y: 0 }, { x: 1, y: 0 }, { x: 1, y: 1 }, { x: 0, y: 1 }];
  }

  function dsMedian(arr) {
    if (!arr.length) return 0;
    var s = arr.slice().sort(function (a, b) { return a - b; });
    return s[Math.floor(s.length / 2)];
  }

  function dsOtsuThreshold(hist, total) {
    if (total <= 0) return 0;
    var sum = 0;
    for (var i = 0; i < 256; i++) sum += i * hist[i];
    var sumB = 0, wB = 0, maxVar = -1, bestT = 0;
    for (var t = 0; t < 256; t++) {
      wB += hist[t];
      if (wB === 0) continue;
      var wF = total - wB;
      if (wF === 0) break;
      sumB += t * hist[t];
      var mB = sumB / wB;
      var mF = (sum - sumB) / wF;
      var diff = mB - mF;
      var between = wB * wF * diff * diff;
      if (between > maxVar) { maxVar = between; bestT = t; }
    }
    return bestT;
  }

  function dsGetBuffers(n) {
    if (dsBufPool.n === n) return dsBufPool;
    dsBufPool = {
      n: n,
      gray: new Float32Array(n),
      blurL: new Float32Array(n),
      gx: new Float32Array(n),
      gy: new Float32Array(n),
      mag: new Float32Array(n),
      distArr: new Uint8Array(n),
      maskDist: new Uint8Array(n),
      maskBright: new Uint8Array(n),
      maskGrow: new Uint8Array(n),
      tmpGrow: new Uint8Array(n),
      bestGrow: new Uint8Array(n),
      dil: new Uint8Array(n),
      closed: new Uint8Array(n),
      visited: new Uint8Array(n),
      queue: new Int32Array(n),
      nms: new Float32Array(n),
      hist256: new Int32Array(256),
      edgeValsBuf: new Float32Array(64),
      cR: new Float32Array(n),
      cB: new Float32Array(n),
      bR: new Float32Array(n),
      bB: new Float32Array(n),
      wcLum: new Float32Array(n),
      wcSat: new Float32Array(n),
      wcGrid: new Float32Array(0),
      wcDs: new Uint8ClampedArray(0)
    };
    return dsBufPool;
  }

  function dsMorphOpenR(mask, w, h, r, buf) {
    // Fast separable square morph open (erode H -> erode V -> dilate H -> dilate V)
    var n = w * h;
    var tmp1 = (buf && buf.dil && buf.dil.length === n) ? buf.dil : new Uint8Array(n);
    var tmp2 = (buf && buf.closed && buf.closed.length === n) ? buf.closed : new Uint8Array(n);
    var tmp3 = (buf && buf.tmpGrow && buf.tmpGrow.length === n) ? buf.tmpGrow : new Uint8Array(n);
    // Horizontal erode
    for (var y = 0; y < h; y++) {
      var ro = y * w;
      for (var x = 0; x < w; x++) {
        var x0 = x - r; if (x0 < 0) x0 = 0;
        var x1 = x + r; if (x1 >= w) x1 = w - 1;
        var all = 1;
        for (var xx = x0; xx <= x1; xx++) { if (!mask[ro + xx]) { all = 0; break; } }
        tmp1[ro + x] = all;
      }
    }
    // Vertical erode
    for (var y2 = 0; y2 < h; y2++) {
      var y0 = y2 - r; if (y0 < 0) y0 = 0;
      var y1 = y2 + r; if (y1 >= h) y1 = h - 1;
      for (var x2 = 0; x2 < w; x2++) {
        var all2 = 1;
        for (var yy = y0; yy <= y1; yy++) { if (!tmp1[yy * w + x2]) { all2 = 0; break; } }
        tmp2[y2 * w + x2] = all2;
      }
    }
    // Horizontal dilate
    for (var y3 = 0; y3 < h; y3++) {
      var ro3 = y3 * w;
      for (var x3 = 0; x3 < w; x3++) {
        var dx0 = x3 - r; if (dx0 < 0) dx0 = 0;
        var dx1 = x3 + r; if (dx1 >= w) dx1 = w - 1;
        var hit = 0;
        for (var dxx = dx0; dxx <= dx1; dxx++) { if (tmp2[ro3 + dxx]) { hit = 1; break; } }
        tmp3[ro3 + x3] = hit;
      }
    }
    // Vertical dilate (write into maskGrow so caller never aliases dil/closed/tmpGrow inside dsMorphClose3x3)
    var out = (buf && buf.maskGrow && buf.maskGrow.length === n) ? buf.maskGrow : new Uint8Array(n);
    for (var y4 = 0; y4 < h; y4++) {
      var dy0 = y4 - r; if (dy0 < 0) dy0 = 0;
      var dy1 = y4 + r; if (dy1 >= h) dy1 = h - 1;
      for (var x4 = 0; x4 < w; x4++) {
        var hit2 = 0;
        for (var dyy = dy0; dyy <= dy1; dyy++) { if (tmp3[dyy * w + x4]) { hit2 = 1; break; } }
        out[y4 * w + x4] = hit2;
      }
    }
    return out;
  }

  function dsBuildPaperScoreBlurred(data, sw, sh, r, buf) {
    // 7x7 separable box-blurred (luminance - 0.55 * saturation):
    // collapses striped/patterned fabrics & penalizes colored floral blankets/desks
    // while keeping slightly tinted/glossy cream or white documents solid & bright.
    var n = sw * sh;
    var rawS = (buf && buf.gray && buf.gray.length === n) ? buf.gray : new Float32Array(n);
    var tmp = (buf && buf.blurL && buf.blurL.length === n) ? buf.blurL : new Float32Array(n);
    var out = (buf && buf.distArr && buf.distArr.length === n) ? buf.distArr : new Uint8Array(n);
    var hist = (buf && buf.hist256) ? buf.hist256 : new Int32Array(256);
    for (var i = 0; i < n; i++) {
      var o = i * 4, R = data[o], G = data[o + 1], B = data[o + 2];
      var lum = 0.299 * R + 0.587 * G + 0.114 * B;
      var mx = R > G ? (R > B ? R : B) : (G > B ? G : B);
      var mn = R < G ? (R < B ? R : B) : (G < B ? G : B);
      var s = lum - (mx - mn) * 0.55;
      rawS[i] = s < 0 ? 0 : (s > 255 ? 255 : s);
    }
    var win = 2 * r + 1;
    // Horizontal sliding sum
    for (var y = 0; y < sh; y++) {
      var ro = y * sw;
      var sum = rawS[ro] * (r + 1);
      for (var k = 1; k <= r; k++) sum += rawS[ro + (k < sw ? k : sw - 1)];
      for (var x = 0; x < sw; x++) {
        tmp[ro + x] = sum / win;
        var dropX = x - r; if (dropX < 0) dropX = 0;
        var addX = x + r + 1; if (addX >= sw) addX = sw - 1;
        sum += rawS[ro + addX] - rawS[ro + dropX];
      }
    }
    hist.fill(0);
    // Vertical sliding sum
    for (var x2 = 0; x2 < sw; x2++) {
      var sum2 = tmp[x2] * (r + 1);
      for (var k2 = 1; k2 <= r; k2++) sum2 += tmp[(k2 < sh ? k2 : sh - 1) * sw + x2];
      for (var y2 = 0; y2 < sh; y2++) {
        var v = (sum2 / win + 0.5) | 0;
        if (v < 0) v = 0; else if (v > 255) v = 255;
        out[y2 * sw + x2] = v;
        hist[v]++;
        var dropY = y2 - r; if (dropY < 0) dropY = 0;
        var addY = y2 + r + 1; if (addY >= sh) addY = sh - 1;
        sum2 += tmp[addY * sw + x2] - tmp[dropY * sw + x2];
      }
    }
    return { scores: out, otsu: dsOtsuThreshold(hist, n) };
  }

  function dsMorphOpen3x3(mask, w, h, buf) {
    var n = w * h;
    var ero = (buf && buf.dil && buf.dil.length === n) ? buf.dil : new Uint8Array(n);
    var out = (buf && buf.closed && buf.closed.length === n) ? buf.closed : new Uint8Array(n);
    for (var y = 0; y < h; y++) {
      var y0 = y > 0 ? y - 1 : 0, y1 = y < h - 1 ? y + 1 : h - 1;
      for (var x = 0; x < w; x++) {
        var x0 = x > 0 ? x - 1 : 0, x1 = x < w - 1 ? x + 1 : w - 1;
        var all = 1;
        for (var yy = y0; yy <= y1 && all; yy++) {
          var ro = yy * w;
          for (var xx = x0; xx <= x1; xx++) {
            if (!mask[ro + xx]) { all = 0; break; }
          }
        }
        ero[y * w + x] = all;
      }
    }
    for (var dy = 0; dy < h; dy++) {
      var dy0 = dy > 0 ? dy - 1 : 0, dy1 = dy < h - 1 ? dy + 1 : h - 1;
      for (var dx = 0; dx < w; dx++) {
        var dx0 = dx > 0 ? dx - 1 : 0, dx1 = dx < w - 1 ? dx + 1 : w - 1;
        var hit = 0;
        for (var dyy = dy0; dyy <= dy1 && !hit; dyy++) {
          var dro = dyy * w;
          for (var dxx = dx0; dxx <= dx1; dxx++) {
            if (ero[dro + dxx]) { hit = 1; break; }
          }
        }
        out[dy * w + dx] = hit;
      }
    }
    return out;
  }

  function dsMorphClose3x3(mask, w, h, buf) {
    var n = w * h;
    var dil = (buf && buf.dil && buf.dil.length === n) ? buf.dil : new Uint8Array(n);
    var out = (buf && buf.closed && buf.closed.length === n) ? buf.closed : new Uint8Array(n);
    for (var y = 0; y < h; y++) {
      var y0 = y > 0 ? y - 1 : 0, y1 = y < h - 1 ? y + 1 : h - 1;
      for (var x = 0; x < w; x++) {
        var x0 = x > 0 ? x - 1 : 0, x1 = x < w - 1 ? x + 1 : w - 1;
        var hit = 0;
        for (var yy = y0; yy <= y1 && !hit; yy++) {
          var ro = yy * w;
          for (var xx = x0; xx <= x1; xx++) {
            if (mask[ro + xx]) { hit = 1; break; }
          }
        }
        dil[y * w + x] = hit;
      }
    }
    for (var ey = 0; ey < h; ey++) {
      var ey0 = ey > 0 ? ey - 1 : 0, ey1 = ey < h - 1 ? ey + 1 : h - 1;
      for (var ex = 0; ex < w; ex++) {
        var ex0 = ex > 0 ? ex - 1 : 0, ex1 = ex < w - 1 ? ex + 1 : w - 1;
        var all = 1;
        for (var eyy = ey0; eyy <= ey1 && all; eyy++) {
          var ero = eyy * w;
          for (var exx = ex0; exx <= ex1; exx++) {
            if (!dil[ero + exx]) { all = 0; break; }
          }
        }
        out[ey * w + ex] = all;
      }
    }
    return out;
  }

  function dsConvexHull(points) {
    if (points.length <= 3) return points.slice();
    var pts = points.slice().sort(function (a, b) {
      return a.x === b.x ? a.y - b.y : a.x - b.x;
    });
    var cross = function (o, a, b) {
      return (a.x - o.x) * (b.y - o.y) - (a.y - o.y) * (b.x - o.x);
    };
    var lower = [];
    for (var i = 0; i < pts.length; i++) {
      while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], pts[i]) <= 0) lower.pop();
      lower.push(pts[i]);
    }
    var upper = [];
    for (var j = pts.length - 1; j >= 0; j--) {
      while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], pts[j]) <= 0) upper.pop();
      upper.push(pts[j]);
    }
    lower.pop();
    upper.pop();
    return lower.concat(upper);
  }

  function dsPolyArea(pts) {
    var a = 0;
    for (var i = 0; i < pts.length; i++) {
      var p1 = pts[i], p2 = pts[(i + 1) % pts.length];
      a += p1.x * p2.y - p2.x * p1.y;
    }
    return Math.abs(a) * 0.5;
  }

  function dsLineIntersect(p1, p2, p3, p4) {
    var d1x = p2.x - p1.x, d1y = p2.y - p1.y;
    var d2x = p4.x - p3.x, d2y = p4.y - p3.y;
    var det = d1x * d2y - d1y * d2x;
    if (Math.abs(det) < 1e-6) return null;
    var t = ((p3.x - p1.x) * d2y - (p3.y - p1.y) * d2x) / det;
    return { x: p1.x + t * d1x, y: p1.y + t * d1y };
  }

  function dsOrderCorners(pts) {
    var cx = 0, cy = 0;
    for (var i = 0; i < 4; i++) { cx += pts[i].x; cy += pts[i].y; }
    cx /= 4; cy /= 4;
    var sorted = pts.slice().sort(function (a, b) {
      return Math.atan2(a.y - cy, a.x - cx) - Math.atan2(b.y - cy, b.x - cx);
    });
    var tlIdx = 0, bestSum = 1e9;
    for (var j = 0; j < 4; j++) {
      var s = sorted[j].x + sorted[j].y;
      if (s < bestSum) { bestSum = s; tlIdx = j; }
    }
    return [sorted[tlIdx], sorted[(tlIdx + 1) % 4], sorted[(tlIdx + 2) % 4], sorted[(tlIdx + 3) % 4]];
  }

  function dsValidateQuad(pts, minArea, maxArea, minDeg, maxDeg, minSide) {
    if (!pts || pts.length !== 4) return null;
    var q = dsOrderCorners(pts);
    var area = dsPolyArea(q);
    if (area < minArea || area > maxArea) return null;
    var crossSign = 0;
    for (var i = 0; i < 4; i++) {
      var pPrev = q[(i + 3) % 4], pCur = q[i], pNext = q[(i + 1) % 4];
      var v1x = pPrev.x - pCur.x, v1y = pPrev.y - pCur.y;
      var v2x = pNext.x - pCur.x, v2y = pNext.y - pCur.y;
      var l1 = Math.hypot(v1x, v1y), l2 = Math.hypot(v2x, v2y);
      if (l1 < minSide || l2 < minSide) return null;
      var cr = v1x * v2y - v1y * v2x;
      if (Math.abs(cr) < 1e-6) return null;
      var sgn = cr > 0 ? 1 : -1;
      if (crossSign === 0) crossSign = sgn;
      else if (crossSign !== sgn) return null;
      var cosA = Math.max(-1, Math.min(1, (v1x * v2x + v1y * v2y) / (l1 * l2)));
      var deg = Math.acos(cosA) * 180 / Math.PI;
      if (deg < minDeg || deg > maxDeg) return null;
    }
    return q;
  }

  function dsRdpClosed(pts, eps) {
    if (!pts || pts.length <= 4) return pts ? pts.slice() : [];
    var n = pts.length;
    // Find two farthest points to split closed hull into two open chains
    var aIdx = 0, bIdx = Math.floor(n * 0.5), maxD = -1;
    for (var i = 0; i < n; i++) {
      var opp = (i + Math.floor(n * 0.5)) % n;
      var d = Math.hypot(pts[i].x - pts[opp].x, pts[i].y - pts[opp].y);
      if (d > maxD) { maxD = d; aIdx = i; bIdx = opp; }
    }
    var rdpOpen = function (chain) {
      if (chain.length <= 2) return chain;
      var first = chain[0], last = chain[chain.length - 1];
      var dx = last.x - first.x, dy = last.y - first.y;
      var len = Math.hypot(dx, dy) || 1e-6;
      var far = -1, fIdx = 0;
      for (var k = 1; k < chain.length - 1; k++) {
        var dist = Math.abs((chain[k].x - first.x) * dy - (chain[k].y - first.y) * dx) / len;
        if (dist > far) { far = dist; fIdx = k; }
      }
      if (far > eps) {
        var left = rdpOpen(chain.slice(0, fIdx + 1));
        var right = rdpOpen(chain.slice(fIdx));
        return left.slice(0, -1).concat(right);
      }
      return [first, last];
    };
    var c1 = [], c2 = [];
    for (var p = aIdx; ; p = (p + 1) % n) { c1.push(pts[p]); if (p === bIdx) break; }
    for (var q = bIdx; ; q = (q + 1) % n) { c2.push(pts[q]); if (q === aIdx) break; }
    var s1 = rdpOpen(c1);
    var s2 = rdpOpen(c2);
    return s1.slice(0, -1).concat(s2.slice(0, -1));
  }

  function dsSimplifyHullToQuads(hull, sw, sh) {
    var out = [];
    if (hull.length < 4) return out;
    var norm = hull.map(function (p) { return { x: p.x / sw, y: p.y / sh }; });

    // Reduce tiny noise vertices down to max 8 first
    var pruned = norm.slice();
    var pruneOnce = function (arr) {
      var minLoss = 1e9, minIdx = 0;
      for (var i = 0; i < arr.length; i++) {
        var a = arr[(i + arr.length - 1) % arr.length], b = arr[i], c = arr[(i + 1) % arr.length];
        var loss = Math.abs((b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x));
        if (loss < minLoss) { minLoss = loss; minIdx = i; }
      }
      arr.splice(minIdx, 1);
    };
    while (pruned.length > 8) pruneOnce(pruned);

    // Candidate 1: intersect the 4 longest edges (handles clipped/finger-occluded corners cleanly)
    if (pruned.length >= 5 && pruned.length <= 8) {
      var edges = [];
      for (var e = 0; e < pruned.length; e++) {
        var ep1 = pruned[e], ep2 = pruned[(e + 1) % pruned.length];
        edges.push({ idx: e, p1: ep1, p2: ep2, len: Math.hypot(ep2.x - ep1.x, ep2.y - ep1.y) });
      }
      edges.sort(function (a, b) { return b.len - a.len; });
      var chosen = edges.slice(0, 4).sort(function (a, b) { return a.idx - b.idx; });
      var inter = [];
      var ok = true;
      for (var k = 0; k < 4; k++) {
        var eA = chosen[k], eB = chosen[(k + 1) % 4];
        var pt = dsLineIntersect(eA.p1, eA.p2, eB.p1, eB.p2);
        if (!pt || pt.x < -0.05 || pt.x > 1.05 || pt.y < -0.05 || pt.y > 1.05) { ok = false; break; }
        inter.push({ x: Math.max(0, Math.min(1, pt.x)), y: Math.max(0, Math.min(1, pt.y)) });
      }
      if (ok && inter.length === 4) out.push(inter);
    }

    // Candidate 2: iterative min-area-loss pruning straight down to 4 vertices
    var exact4 = pruned.slice();
    while (exact4.length > 4) pruneOnce(exact4);
    if (exact4.length === 4) out.push(exact4);

    // Candidate 3: Ramer-Douglas-Peucker simplification (handles rounded-corner cards & curved receipts)
    var perim = 0;
    for (var pi = 0; pi < norm.length; pi++) {
      var pa = norm[pi], pb = norm[(pi + 1) % norm.length];
      perim += Math.hypot(pb.x - pa.x, pb.y - pa.y);
    }
    if (perim > 0.2) {
      var rdp = dsRdpClosed(norm, perim * 0.035);
      while (rdp.length > 4) pruneOnce(rdp);
      if (rdp.length === 4) out.push(rdp);
    }
    return out;
  }

  function dsScoreQuadEdges(quad, gx, gy, sw, sh, areaBonus, extentBonus, data, mag) {
    var samplesPerEdge = 28;
    var totalSupport = 0;
    var minEdgeSupport = 1e9;
    var totalCov = 0;
    var minEdgeCov = 1e9;
    var qcx = (quad[0].x + quad[1].x + quad[2].x + quad[3].x) * 0.25;
    var qcy = (quad[0].y + quad[1].y + quad[2].y + quad[3].y) * 0.25;
    var posStepCount = 0;
    var negStepCount = 0;
    var stepBonus = 0;
    var deepSameEdges = 0;
    var shadowCutEdges = 0;
    var shadowBandEdges = 0;
    var contPenalty = 0;
    var inLumSum = 0, inLumCnt = 0;
    var inSatSum = 0;
    var outLumSum = 0, outLumCnt = 0;
    var deepSpan = Math.max(5, Math.min(11, Math.round(Math.min(sw, sh) * 0.055)));
    for (var e = 0; e < 4; e++) {
      var p1 = quad[e], p2 = quad[(e + 1) % 4];
      var ex = (p2.x - p1.x) * sw, ey = (p2.y - p1.y) * sh;
      var elen = Math.sqrt(ex * ex + ey * ey);
      if (elen < 10) return -1;
      var nx = -ey / elen, ny = ex / elen;
      // Ensure (inx, iny) points inward toward quad centroid
      var midX = (p1.x + p2.x) * 0.5, midY = (p1.y + p2.y) * 0.5;
      var inSign = ((qcx - midX) * nx + (qcy - midY) * ny) >= 0 ? 1 : -1;
      var inx = nx * inSign, iny = ny * inSign;
      var edgeVals = [];
      var cov = 0;
      var lumaStepSum = 0;
      var chromaStepSum = 0;
      var ratioDiffSum = 0;
      var deepShadowSum = 0, deepShadowCnt = 0;
      var stepSamples = 0;
      var deepDiffs = [];
      var shadowBandHits = 0;
      var rimMismatchHits = 0;
      var moatInOff = Math.max(2, Math.min(4, Math.round(Math.min(sw, sh) * 0.02)));
      var moatDeepOff = Math.max(9, Math.min(18, Math.round(Math.min(sw, sh) * 0.095)));
      var moatOutOff = Math.max(3, Math.min(6, Math.round(Math.min(sw, sh) * 0.03)));
      for (var s = 0; s < samplesPerEdge; s++) {
        var t = 0.07 + (s / (samplesPerEdge - 1)) * 0.86;
        var sx = p1.x * (sw - 1) + (p2.x - p1.x) * (sw - 1) * t;
        var sy = p1.y * (sh - 1) + (p2.y - p1.y) * (sh - 1) * t;
        var best = 0;
        for (var d = -2; d <= 2; d++) {
          var px = Math.round(sx + nx * d);
          var py = Math.round(sy + ny * d);
          if (px < 1 || px >= sw - 1 || py < 1 || py >= sh - 1) continue;
          var idx = py * sw + px;
          var align = Math.abs(gx[idx] * nx + gy[idx] * ny) * 0.25;
          if (mag && mag[idx] > align * 1.15) {
            var mBoost = mag[idx] * 0.35 + align * 0.65;
            if (mBoost > align) align = mBoost;
          }
          if (align > best) best = align;
        }
        edgeVals.push(best);
        if (best >= 4.2) cov++;
        if (data) {
          var ix = Math.round(sx + inx * 3);
          var iy = Math.round(sy + iny * 3);
          var ox = Math.round(sx - inx * 3);
          var oy = Math.round(sy - iny * 3);
          if (ix >= 0 && ix < sw && iy >= 0 && iy < sh && ox >= 0 && ox < sw && oy >= 0 && oy < sh) {
            var io = (iy * sw + ix) * 4;
            var oo = (oy * sw + ox) * 4;
            var ir = data[io], ig = data[io + 1], ib = data[io + 2];
            var or = data[oo], og = data[oo + 1], ob = data[oo + 2];
            var li = 0.299 * ir + 0.587 * ig + 0.114 * ib;
            var lo = 0.299 * or + 0.587 * og + 0.114 * ob;
            var dr = ir - or, dg = ig - og, db = ib - ob;
            lumaStepSum += (li - lo);
            chromaStepSum += Math.sqrt(dr * dr + dg * dg + db * db);
            // Illumination-invariant normalized RGB chromaticity difference (catches cast shadow cutting across paper!)
            var isum = ir + ig + ib;
            var osum = or + og + ob;
            if (isum > 90 && osum > 90) {
              ratioDiffSum += Math.abs(ir / isum - or / osum) + Math.abs(ig / isum - og / osum) + Math.abs(ib / isum - ob / osum);
            }
            stepSamples++;
            var imax = ir > ig ? (ir > ib ? ir : ib) : (ig > ib ? ig : ib);
            var imin = ir < ig ? (ir < ib ? ir : ib) : (ig < ib ? ig : ib);
            inLumSum += li;
            inSatSum += (imax - imin);
            inLumCnt++;
            outLumSum += lo;
            outLumCnt++;
          }
          // Cue 1: Deep interior vs deep exterior RGB contrast (kills ceramic tiles surrounded by identical tiles)
          if ((s & 1) === 0) {
            var dix = Math.round(sx + inx * deepSpan);
            var diy = Math.round(sy + iny * deepSpan);
            var dox = Math.round(sx - inx * (deepSpan + 1));
            var doy = Math.round(sy - iny * (deepSpan + 1));
            if (dix >= 0 && dix < sw && diy >= 0 && diy < sh && dox >= 0 && dox < sw && doy >= 0 && doy < sh) {
              var dio = (diy * sw + dix) * 4;
              var doo = (doy * sw + dox) * 4;
              var ddr = data[dio] - data[doo], ddg = data[dio + 1] - data[doo + 1], ddb = data[dio + 2] - data[doo + 2];
              deepDiffs.push(Math.sqrt(ddr * ddr + ddg * ddg + ddb * ddb));
              var dIS = data[dio] + data[dio + 1] + data[dio + 2];
              var dOS = data[doo] + data[doo + 1] + data[doo + 2];
              if (dIS > dOS * 1.28 && dOS > 150) {
                var dRD = Math.abs(data[dio] / dIS - data[doo] / dOS) +
                  Math.abs(data[dio + 1] / dIS - data[doo + 1] / dOS) +
                  Math.abs(data[dio + 2] / dIS - data[doo + 2] / dOS);
                deepShadowSum += dRD;
                deepShadowCnt++;
              }
            }
            // Cue 5: Dark drop-shadow moat just inside the edge (kills snapping onto outer edge of paper shadow!)
            var mix = Math.round(sx + inx * moatInOff), miy = Math.round(sy + iny * moatInOff);
            var mdx = Math.round(sx + inx * moatDeepOff), mdy = Math.round(sy + iny * moatDeepOff);
            var mox = Math.round(sx - inx * moatOutOff), moy = Math.round(sy - iny * moatOutOff);
            if (mix >= 0 && mix < sw && miy >= 0 && miy < sh && mdx >= 0 && mdx < sw && mdy >= 0 && mdy < sh && mox >= 0 && mox < sw && moy >= 0 && moy < sh) {
              var mio = (miy * sw + mix) * 4, mdo = (mdy * sw + mdx) * 4, moo = (moy * sw + mox) * 4;
              var mNear = 0.299 * data[mio] + 0.587 * data[mio + 1] + 0.114 * data[mio + 2];
              var mDeep = 0.299 * data[mdo] + 0.587 * data[mdo + 1] + 0.114 * data[mdo + 2];
              var mOut = 0.299 * data[moo] + 0.587 * data[moo + 1] + 0.114 * data[moo + 2];
              if (mOut > mNear + 25 && mDeep > mNear + 40 && mNear < 145) {
                shadowBandHits++;
              } else if (mDeep > mNear + 50 && mOut < mDeep - 45 && mNear < mDeep - 50) {
                rimMismatchHits++;
              }
            }
          }
        }
      }
      edgeVals.sort(function (a, b) { return a - b; });
      // Trim extremes (25th..80th percentile avg) so single occluding finger doesn't ruin score
      var loIdx = Math.floor(edgeVals.length * 0.25);
      var hiIdx = Math.floor(edgeVals.length * 0.80);
      var acc = 0, cnt = 0;
      for (var vi = loIdx; vi <= hiIdx; vi++) { acc += edgeVals[vi]; cnt++; }
      var eSupp = cnt > 0 ? acc / cnt : 0;
      var eCov = cov / samplesPerEdge;
      totalSupport += eSupp;
      totalCov += eCov;
      if (eSupp < minEdgeSupport) minEdgeSupport = eSupp;
      if (eCov < minEdgeCov) minEdgeCov = eCov;
      if (stepSamples >= 6) {
        var avgLS = lumaStepSum / stepSamples;
        var avgCS = chromaStepSum / stepSamples;
        var avgRD = ratioDiffSum / stepSamples;
        if (avgLS > 8) posStepCount++;
        else if (avgLS < -8) negStepCount++;
        stepBonus += Math.min(3.5, avgCS / 24);
        // Strong brightness step with virtually identical chromaticity => likely a cast shadow line inside the sheet
        if ((avgLS > 35 && avgRD < 0.028) || (deepShadowCnt >= 5 && (deepShadowSum / deepShadowCnt) < 0.032)) shadowCutEdges++;
      }
      if (deepDiffs.length >= 5) {
        deepDiffs.sort(function (a, b) { return a - b; });
        if (deepDiffs[Math.floor(deepDiffs.length * 0.5)] < 16) {
          deepSameEdges++;
        }
      }
      if (shadowBandHits >= 4 || rimMismatchHits >= 7) shadowBandEdges++;
      // Cue 2: Corner edge-continuation penalty (grout/grid/plank lines run straight past corners!)
      var extAcc = 0, extCnt = 0;
      var extTs = [-0.18, -0.14, -0.10, -0.06, 1.06, 1.10, 1.14, 1.18];
      for (var xi = 0; xi < extTs.length; xi++) {
        var xt = extTs[xi];
        var exx = p1.x * (sw - 1) + (p2.x - p1.x) * (sw - 1) * xt;
        var exy = p1.y * (sh - 1) + (p2.y - p1.y) * (sh - 1) * xt;
        if (exx < 2 || exx >= sw - 2 || exy < 2 || exy >= sh - 2) continue;
        var eBest = 0;
        for (var ed = -1; ed <= 1; ed++) {
          var epx = Math.round(exx + nx * ed);
          var epy = Math.round(exy + ny * ed);
          if (epx < 1 || epx >= sw - 1 || epy < 1 || epy >= sh - 1) continue;
          var eidx = epy * sw + epx;
          var eal = Math.abs(gx[eidx] * nx + gy[eidx] * ny) * 0.25;
          if (eal > eBest) eBest = eal;
        }
        extAcc += eBest;
        extCnt++;
      }
      if (extCnt >= 3 && eSupp > 2.5) {
        var extRatio = (extAcc / extCnt) / eSupp;
        if (extRatio > 0.55) {
          contPenalty += Math.min(9, (extRatio - 0.55) * 18);
        }
      }
    }
    var avgSupp = totalSupport * 0.25;
    var avgCov = totalCov * 0.25;
    var area = dsPolyArea(quad);
    if (area < 0.10) {
      // Stricter edge requirement for small cards/KTP/receipts so noise blobs never pass
      if (minEdgeCov < 0.36 || minEdgeSupport < 3.8) return -1;
    } else if (minEdgeCov < 0.25 || minEdgeSupport < 2.8) {
      return -1;
    }
    // Reject obvious interior tile / repeating-grid squares where inside matches outside on >= 3 edges
    if (deepSameEdges >= 3) return -1;
    var tilePenalty = (deepSameEdges === 2) ? 14 : 0;
    // Cue 3: Interior margin uniformity vs exterior texture contrast
    var textureBonus = 0;
    var avgInMag = 0;
    var hasInMag = false;
    if (mag) {
      var inMag = 0, inN = 0, outMag = 0, outN = 0;
      for (var te = 0; te < 4; te++) {
        var tp1 = quad[te], tp2 = quad[(te + 1) % 4];
        var tdx = tp2.x - tp1.x, tdy = tp2.y - tp1.y;
        var tMidX = (tp1.x + tp2.x) * 0.5, tMidY = (tp1.y + tp2.y) * 0.5;
        var vInX = qcx - tMidX, vInY = qcy - tMidY;
        var vLen = Math.hypot(vInX, vInY) || 1;
        var ux = vInX / vLen, uy = vInY / vLen;
        for (var ts = 0; ts < 6; ts++) {
          var tt = 0.20 + ts * 0.12;
          var bx = (tp1.x + tdx * tt) * (sw - 1);
          var by = (tp1.y + tdy * tt) * (sh - 1);
          var inOff = Math.max(6, Math.min(18, Math.round(Math.min(sw, sh) * 0.08)));
          var outOff = Math.max(7, Math.min(20, Math.round(Math.min(sw, sh) * 0.09)));
          var ix2 = Math.round(bx + ux * inOff), iy2 = Math.round(by + uy * inOff);
          var ox2 = Math.round(bx - ux * outOff), oy2 = Math.round(by - uy * outOff);
          if (ix2 >= 1 && ix2 < sw - 1 && iy2 >= 1 && iy2 < sh - 1) { inMag += mag[iy2 * sw + ix2]; inN++; }
          if (ox2 >= 1 && ox2 < sw - 1 && oy2 >= 1 && oy2 < sh - 1) { outMag += mag[oy2 * sw + ox2]; outN++; }
        }
      }
      if (inN >= 8 && outN >= 8) {
        avgInMag = inMag / inN;
        hasInMag = true;
        var avgOut = outMag / outN;
        if (avgOut > avgInMag + 2.5) textureBonus = Math.min(6, (avgOut - avgInMag) * 0.45);
        else if (avgInMag > avgOut + 5.0) textureBonus = -Math.min(6, (avgInMag - avgOut) * 0.35);
      }
    }
    // Cue 4: Industry soft paper-likelihood prior (favors brighter/neutral paper over dark boxes/frames)
    var avgInLum = inLumCnt > 0 ? (inLumSum / inLumCnt) : 128;
    var avgInSat = inLumCnt > 0 ? (inSatSum / inLumCnt) : 0;
    var avgOutLum = outLumCnt > 0 ? (outLumSum / outLumCnt) : 128;
    var paperPrior = 0;
    if (inLumCnt >= 12) {
      if (avgInLum >= 165 && avgInSat <= 44) paperPrior += 12;
      else if (avgInLum >= 138 && avgInSat <= 60) paperPrior += 6;
      else if (avgInLum >= 115 && avgInLum > avgOutLum + 18) paperPrior += 4;
      // Soft penalty for dark matte boxes/mousepads/frames surrounded by lighter table
      if (avgInLum < 82 && avgOutLum > avgInLum + 25) {
        paperPrior -= 22;
        // Reject featureless dark frame/pad on bright background (no document strokes inside)
        if (negStepCount >= 3 && avgInLum < 78 && avgOutLum > avgInLum + 38 && (!hasInMag || avgInMag < 6.0)) {
          return -1;
        }
      }
    }
    // Asymmetric polarity bonus: bright-inside beats dark-inside (soft prior, never blocks valid bright-edged cards)
    var polarityBonus = 0;
    if (posStepCount === 4) polarityBonus = 14;
    else if (posStepCount === 3) polarityBonus = 6;
    else if (negStepCount === 4) polarityBonus = 1;
    var borderHug = 0;
    for (var bi = 0; bi < 4; bi++) {
      var bp = quad[bi];
      if (bp.x < 0.015 || bp.x > 0.985 || bp.y < 0.015 || bp.y > 0.985) borderHug++;
    }
    if (borderHug >= 4 && area < 0.92 && (posStepCount < 2 && negStepCount < 2)) return -1;
    return Math.min(18, avgSupp) * 1.2
      + avgCov * 32
      + Math.min(1, area / 0.58) * 6.5
      + polarityBonus
      + paperPrior
      + stepBonus
      + textureBonus
      + (areaBonus || 0)
      + (extentBonus || 0)
      - borderHug * 2.2
      - tilePenalty
      - contPenalty
      - shadowCutEdges * 18
      - shadowBandEdges * 22;
  }

  function dsFitLineTLS(pts) {
    if (!pts || pts.length < 4) return null;
    var mx = 0, my = 0;
    for (var i = 0; i < pts.length; i++) { mx += pts[i].x; my += pts[i].y; }
    mx /= pts.length; my /= pts.length;
    var sxx = 0, syy = 0, sxy = 0;
    for (var j = 0; j < pts.length; j++) {
      var dx = pts[j].x - mx, dy = pts[j].y - my;
      sxx += dx * dx; syy += dy * dy; sxy += dx * dy;
    }
    var theta = 0.5 * Math.atan2(2 * sxy, sxx - syy);
    var nx = -Math.sin(theta), ny = Math.cos(theta);
    return { a: nx, b: ny, c: nx * mx + ny * my };
  }

  function dsRefineQuadEdges(quad, gx, gy, mag, data, sw, sh, rawScore) {
    if (!quad || quad.length !== 4) return quad;
    var lines = [];
    var searchR = Math.max(4, Math.min(7, Math.round(Math.min(sw, sh) * 0.045)));
    var samples = 24;
    var vals = (dsBufPool.edgeValsBuf && dsBufPool.edgeValsBuf.length >= searchR * 2 + 1)
      ? dsBufPool.edgeValsBuf
      : new Float32Array(searchR * 2 + 1);
    var qcx = (quad[0].x + quad[1].x + quad[2].x + quad[3].x) * 0.25;
    var qcy = (quad[0].y + quad[1].y + quad[2].y + quad[3].y) * 0.25;
    for (var e = 0; e < 4; e++) {
      var p1 = quad[e], p2 = quad[(e + 1) % 4];
      var x1 = p1.x * (sw - 1), y1 = p1.y * (sh - 1);
      var x2 = p2.x * (sw - 1), y2 = p2.y * (sh - 1);
      var ex = x2 - x1, ey = y2 - y1;
      var elen = Math.sqrt(ex * ex + ey * ey);
      if (elen < 12) return quad;
      var nx = -ey / elen, ny = ex / elen;
      var midX = (p1.x + p2.x) * 0.5, midY = (p1.y + p2.y) * 0.5;
      var inSign = ((qcx - midX) * nx + (qcy - midY) * ny) >= 0 ? 1 : -1;
      var inx = nx * inSign, iny = ny * inSign;
      // Estimate expected signed gradient polarity along this edge (prevents snapping to text/shadows)
      var polSign = 0;
      if (data) {
        var polSum = 0, polCnt = 0;
        for (var ps = 0; ps < 10; ps++) {
          var pt = 0.15 + (ps / 9) * 0.70;
          var px0 = x1 + ex * pt, py0 = y1 + ey * pt;
          var pix = Math.round(px0 + inx * 3), piy = Math.round(py0 + iny * 3);
          var pox = Math.round(px0 - inx * 3), poy = Math.round(py0 - iny * 3);
          if (pix < 0 || pix >= sw || piy < 0 || piy >= sh || pox < 0 || pox >= sw || poy < 0 || poy >= sh) continue;
          var pio = (piy * sw + pix) * 4, poo = (poy * sw + pox) * 4;
          var pli = 0.299 * data[pio] + 0.587 * data[pio + 1] + 0.114 * data[pio + 2];
          var plo = 0.299 * data[poo] + 0.587 * data[poo + 1] + 0.114 * data[poo + 2];
          polSum += (pli - plo);
          polCnt++;
        }
        if (polCnt >= 5) {
          var pAvg = polSum / polCnt;
          if (pAvg > 10) polSign = 1;
          else if (pAvg < -10) polSign = -1;
        }
      }
      var hits = [];
      for (var s = 0; s < samples; s++) {
        var t = 0.10 + (s / (samples - 1)) * 0.80;
        var sx = x1 + ex * t;
        var sy = y1 + ey * t;
        var bestD = 0, bestV = 0;
        for (var d = -searchR; d <= searchR; d++) {
          var px = Math.round(sx + nx * d);
          var py = Math.round(sy + ny * d);
          if (px < 1 || px >= sw - 1 || py < 1 || py >= sh - 1) {
            vals[d + searchR] = 0;
            continue;
          }
          var idx = py * sw + px;
          var signedG = (gx[idx] * inx + gy[idx] * iny) * 0.25;
          var align = Math.abs(signedG);
          // Penalize opposite-polarity gradients (e.g. dark text strokes inside white paper)
          if (polSign !== 0 && signedG * polSign < -1.5) align *= 0.22;
          var v = mag ? (align * 0.78 + mag[idx] * 0.22) : align;
          vals[d + searchR] = v;
          if (v > bestV) { bestV = v; bestD = d; }
        }
        if (bestV >= 3.2) {
          // Parabolic sub-pixel interpolation around peak
          var bi = bestD + searchR;
          var sub = 0;
          if (bi > 0 && bi < searchR * 2) {
            var vl = vals[bi - 1], vc = vals[bi], vr = vals[bi + 1];
            var denom = (vl - 2 * vc + vr);
            if (Math.abs(denom) > 1e-4) {
              sub = 0.5 * (vl - vr) / denom;
              if (sub < -0.5) sub = -0.5;
              if (sub > 0.5) sub = 0.5;
            }
          }
          var dSub = bestD + sub;
          hits.push({ d: dSub, x: sx + nx * dSub, y: sy + ny * dSub });
        }
      }
      if (hits.length < 8) {
        lines.push({ a: nx, b: ny, c: nx * x1 + ny * y1 });
        continue;
      }
      // Trim top/bottom 20% offset outliers (fingers, clipped corner shadows)
      hits.sort(function (u, v) { return u.d - v.d; });
      var trim = Math.floor(hits.length * 0.20);
      var inliers = hits.slice(trim, hits.length - trim);
      var fit = dsFitLineTLS(inliers.length >= 5 ? inliers : hits);
      lines.push(fit || { a: nx, b: ny, c: nx * x1 + ny * y1 });
    }
    var inter = function (l1, l2) {
      var det = l1.a * l2.b - l2.a * l1.b;
      if (Math.abs(det) < 0.12) return null;
      return {
        x: (l1.c * l2.b - l2.c * l1.b) / (det * (sw - 1)),
        y: (l1.a * l2.c - l2.a * l1.c) / (det * (sh - 1))
      };
    };
    var pts = [
      inter(lines[3], lines[0]),
      inter(lines[0], lines[1]),
      inter(lines[1], lines[2]),
      inter(lines[2], lines[3])
    ];
    for (var pi = 0; pi < 4; pi++) {
      if (!pts[pi] || pts[pi].x < -0.04 || pts[pi].x > 1.04 || pts[pi].y < -0.04 || pts[pi].y > 1.04) return quad;
      var clamped = { x: Math.max(0, Math.min(1, pts[pi].x)), y: Math.max(0, Math.min(1, pts[pi].y)) };
      // Guard against edge refiner jumping a corner onto an interior line/shadow
      if (Math.hypot(clamped.x - quad[pi].x, clamped.y - quad[pi].y) > 0.065) return quad;
      pts[pi] = clamped;
    }
    var valid = dsValidateQuad(pts, 0.045, 0.96, 40, 148, 0.10);
    if (!valid) return quad;
    var refScore = dsScoreQuadEdges(valid, gx, gy, sw, sh, 0, 0, data, mag);
    if (refScore < 0) return quad;
    var baseRaw = typeof rawScore === 'number' ? rawScore : dsScoreQuadEdges(quad, gx, gy, sw, sh, 0, 0, data, mag);
    return refScore >= baseRaw * 0.95 ? valid : quad;
  }

  function dsBlobCandidates(mask, sw, sh, gx, gy, mag, data, outCands, buf, useOpenFirst) {
    var srcMask = useOpenFirst ? dsMorphOpen3x3(mask, sw, sh, buf) : mask;
    var closed = dsMorphClose3x3(srcMask, sw, sh, buf);
    var n = sw * sh;
    var visited = (buf && buf.visited && buf.visited.length === n) ? buf.visited : new Uint8Array(n);
    visited.fill(0);
    var queue = (buf && buf.queue && buf.queue.length === n) ? buf.queue : new Int32Array(n);
    var minArea = n * 0.045;
    var maxArea = n * 0.95;
    var perimTotal = 2 * (sw + sh) - 4;

    for (var i = 0; i < n; i++) {
      if (!closed[i] || visited[i]) continue;
      var head = 0, tail = 0;
      queue[tail++] = i;
      visited[i] = 1;
      var borderTouch = 0;
      var boundary = [];
      while (head < tail) {
        var cur = queue[head++];
        var cx = cur % sw, cy = (cur - cx) / sw;
        var isEdge = (cx === 0 || cx === sw - 1 || cy === 0 || cy === sh - 1);
        if (isEdge) borderTouch++;
        var isBnd = isEdge;
        if (cx > 0) { var l = cur - 1; if (closed[l]) { if (!visited[l]) { visited[l] = 1; queue[tail++] = l; } } else isBnd = true; }
        if (cx < sw - 1) { var r = cur + 1; if (closed[r]) { if (!visited[r]) { visited[r] = 1; queue[tail++] = r; } } else isBnd = true; }
        if (cy > 0) { var u = cur - sw; if (closed[u]) { if (!visited[u]) { visited[u] = 1; queue[tail++] = u; } } else isBnd = true; }
        if (cy < sh - 1) { var d = cur + sw; if (closed[d]) { if (!visited[d]) { visited[d] = 1; queue[tail++] = d; } } else isBnd = true; }
        if (isBnd && (((cx + cy) & 1) === 0 || isEdge)) boundary.push({ x: cx, y: cy });
      }
      var area = tail;
      if (area < minArea || area > maxArea) continue;
      if (borderTouch / perimTotal > 0.72) continue;
      if (boundary.length < 16) continue;
      var hull = dsConvexHull(boundary);
      var rawQuads = dsSimplifyHullToQuads(hull, sw, sh);
      for (var qIdx = 0; qIdx < rawQuads.length; qIdx++) {
        var valid = dsValidateQuad(rawQuads[qIdx], 0.045, 0.96, 40, 148, 0.10);
        if (!valid) continue;
        var qArea = dsPolyArea(valid);
        var extent = (area / n) / Math.max(1e-4, qArea);
        if (extent < 0.70) continue;
        var score = dsScoreQuadEdges(valid, gx, gy, sw, sh, (extent >= 0.85 ? 18 : 8), Math.min(12, extent * 10), data, mag);
        if (score > 0) outCands.push({ quad: valid, score: score });
      }
    }
  }

  function dsHoughCandidates(gx, gy, mag, nms, data, sw, sh, outCands) {
    var hist = dsBufPool.hist256 || new Int32Array(256);
    hist.fill(0);
    var nz = 0;
    var n = sw * sh;
    for (var i = 0; i < n; i++) {
      var v = nms[i];
      if (v > 0.5) {
        var bi = v > 255 ? 255 : (v + 0.5) | 0;
        hist[bi]++;
        nz++;
      }
    }
    if (nz < 36) return;
    var need = Math.floor(nz * 0.14);
    var accN = 0, edgeThresh = 14;
    for (var hi = 255; hi >= 0; hi--) {
      accN += hist[hi];
      if (accN >= need) { edgeThresh = hi; break; }
    }
    if (edgeThresh < 5) edgeThresh = 5;
    if (edgeThresh > 34) edgeThresh = 34;

    var diag = Math.ceil(Math.sqrt(sw * sw + sh * sh));
    var rhoStep = 2;
    var rhoBins = Math.ceil((2 * diag) / rhoStep) + 1;
    var midRho = diag;

    var buildFamily = function (degStart, degEnd, isHoriz) {
      var degStep = 2;
      var nA = Math.floor((degEnd - degStart) / degStep) + 1;
      var cosT = new Float32Array(nA), sinT = new Float32Array(nA);
      for (var ai = 0; ai < nA; ai++) {
        var rad = (degStart + ai * degStep) * Math.PI / 180;
        cosT[ai] = Math.cos(rad);
        sinT[ai] = Math.sin(rad);
      }
      var grid = new Float32Array(nA * rhoBins);
      for (var y = 3; y < sh - 3; y++) {
        var ro = y * sw;
        for (var x = 3 + (y & 1); x < sw - 3; x += 2) {
          var idx = ro + x;
          var nv = nms[idx];
          if (nv < edgeThresh) continue;
          var agx = Math.abs(gx[idx]), agy = Math.abs(gy[idx]);
          if (isHoriz ? (agy < agx * 0.72) : (agx < agy * 0.72)) continue;
          var w = nv > 20 ? 20 : nv;
          for (var a = 0; a < nA; a++) {
            var rho = x * cosT[a] + y * sinT[a];
            var rb = Math.round((rho + midRho) / rhoStep);
            if (rb >= 0 && rb < rhoBins) grid[a * rhoBins + rb] += w;
          }
        }
      }
      var peaks = [];
      for (var pa = 0; pa < nA; pa++) {
        var base = pa * rhoBins;
        for (var pr = 2; pr < rhoBins - 2; pr++) {
          var val = grid[base + pr];
          if (val < 52) continue;
          var isMax = true;
          for (var da = -2; da <= 2 && isMax; da++) {
            var aa = pa + da;
            if (aa < 0 || aa >= nA) continue;
            var abase = aa * rhoBins;
            for (var dr = -3; dr <= 3; dr++) {
              if (da === 0 && dr === 0) continue;
              var rr = pr + dr;
              if (rr < 0 || rr >= rhoBins) continue;
              if (grid[abase + rr] > val) { isMax = false; break; }
            }
          }
          if (isMax) {
            var rhoVal = pr * rhoStep - midRho;
            peaks.push({ c: cosT[pa], s: sinT[pa], rho: rhoVal, val: val });
          }
        }
      }
      peaks.sort(function (a, b) { return b.val - a.val; });
      return peaks.slice(0, 14);
    };

    var hPeaks = buildFamily(45, 135, true);
    var vPeaks = buildFamily(-45, 45, false);
    var topL = [], botL = [], leftL = [], rightL = [];
    for (var hi2 = 0; hi2 < hPeaks.length; hi2++) {
      var hl = hPeaks[hi2];
      var yMid = (hl.rho - (sw * 0.5) * hl.c) / (Math.abs(hl.s) > 1e-4 ? hl.s : 1e-4);
      var yn = yMid / sh;
      if (yn > 0.01 && yn < 0.52 && topL.length < 2) topL.push(hl);
      if (yn > 0.48 && yn < 0.99 && botL.length < 2) botL.push(hl);
    }
    for (var vi2 = 0; vi2 < vPeaks.length; vi2++) {
      var vl = vPeaks[vi2];
      var xMid = (vl.rho - (sh * 0.5) * vl.s) / (Math.abs(vl.c) > 1e-4 ? vl.c : 1e-4);
      var xn = xMid / sw;
      if (xn > 0.01 && xn < 0.52 && leftL.length < 2) leftL.push(vl);
      if (xn > 0.48 && xn < 0.99 && rightL.length < 2) rightL.push(vl);
    }

    var interLine = function (l1, l2) {
      var det = l1.c * l2.s - l2.c * l1.s;
      if (Math.abs(det) < 0.14) return null;
      return {
        x: (l1.rho * l2.s - l2.rho * l1.s) / (det * sw),
        y: (l1.c * l2.rho - l2.c * l1.rho) / (det * sh)
      };
    };

    for (var ti = 0; ti < topL.length; ti++) {
      for (var bi = 0; bi < botL.length; bi++) {
        for (var li = 0; li < leftL.length; li++) {
          for (var ri = 0; ri < rightL.length; ri++) {
            var tl = interLine(topL[ti], leftL[li]);
            var tr = interLine(topL[ti], rightL[ri]);
            var br = interLine(botL[bi], rightL[ri]);
            var bl = interLine(botL[bi], leftL[li]);
            if (!tl || !tr || !br || !bl) continue;
            var pts = [tl, tr, br, bl];
            var inBounds = true;
            for (var pk = 0; pk < 4; pk++) {
              if (pts[pk].x < -0.04 || pts[pk].x > 1.04 || pts[pk].y < -0.04 || pts[pk].y > 1.04) { inBounds = false; break; }
              pts[pk] = { x: Math.max(0, Math.min(1, pts[pk].x)), y: Math.max(0, Math.min(1, pts[pk].y)) };
            }
            if (!inBounds) continue;
            var valid = dsValidateQuad(pts, 0.05, 0.95, 40, 148, 0.11);
            if (!valid) continue;
            var score = dsScoreQuadEdges(valid, gx, gy, sw, sh, 0, 0, data, mag);
            if (score > 0) outCands.push({ quad: valid, score: score });
          }
        }
      }
    }
  }

  function dsGrowPaperMask(data, blurL, mag, sw, sh, bgR, bgG, bgB, buf) {
    var n = sw * sh;
    var out = (buf && buf.maskGrow && buf.maskGrow.length === n) ? buf.maskGrow : new Uint8Array(n);
    out.fill(0);
    // Sample 5x5 patch grid inside the central 50% of the frame to find clean paper seeds
    var seeds = [];
    for (var gy = 0; gy < 5; gy++) {
      for (var gx = 0; gx < 5; gx++) {
        var cx = Math.round(sw * (0.28 + gx * 0.11));
        var cy = Math.round(sh * (0.28 + gy * 0.11));
        var sr = 0, sg = 0, sb = 0, sl = 0, sm = 0, cnt = 0;
        for (var dy = -2; dy <= 2; dy++) {
          var py = cy + dy;
          if (py < 2 || py >= sh - 2) continue;
          for (var dx = -2; dx <= 2; dx++) {
            var px = cx + dx;
            if (px < 2 || px >= sw - 2) continue;
            var pi = py * sw + px;
            var po = pi * 4;
            sr += data[po]; sg += data[po + 1]; sb += data[po + 2];
            sl += blurL[pi]; sm += mag[pi]; cnt++;
          }
        }
        if (cnt < 9) continue;
        sr /= cnt; sg /= cnt; sb /= cnt; sl /= cnt; sm /= cnt;
        var bgDiff = Math.sqrt((sr - bgR) * (sr - bgR) + (sg - bgG) * (sg - bgG) + (sb - bgB) * (sb - bgB));
        // Favor smooth (low-edge) bright/distinct patches over textured/grout background
        var score = bgDiff + (sl > 165 ? 18 : 0) - sm * 2.2;
        seeds.push({ x: cx, y: cy, r: sr, g: sg, b: sb, l: sl, m: sm, bgDiff: bgDiff, score: score });
      }
    }
    if (!seeds.length) return null;
    seeds.sort(function (a, b) { return b.score - a.score; });
    var chosen = [];
    for (var si = 0; si < seeds.length && chosen.length < 2; si++) {
      var sd = seeds[si];
      if (sd.bgDiff < 14 && sd.m > 10) continue;
      if (chosen.length === 1) {
        var c0 = chosen[0];
        var sameCol = Math.abs(sd.r - c0.r) + Math.abs(sd.g - c0.g) + Math.abs(sd.b - c0.b);
        if (sameCol < 28) continue;
      }
      chosen.push(sd);
    }
    if (!chosen.length) chosen.push(seeds[0]);
    var visited = (buf && buf.visited && buf.visited.length === n) ? buf.visited : new Uint8Array(n);
    var queue = (buf && buf.queue && buf.queue.length === n) ? buf.queue : new Int32Array(n);
    var tmp = (buf && buf.tmpGrow && buf.tmpGrow.length === n) ? buf.tmpGrow : new Uint8Array(n);
    var bestMask = (buf && buf.bestGrow && buf.bestGrow.length === n) ? buf.bestGrow : new Uint8Array(n);
    var hasBestMask = false;
    var bestValidArea = 0;
    for (var ci = 0; ci < chosen.length; ci++) {
      var seed = chosen[ci];
      visited.fill(0);
      tmp.fill(0);
      var head = 0, tail = 0;
      var sIdx = seed.y * sw + seed.x;
      visited[sIdx] = 1;
      tmp[sIdx] = 1;
      queue[tail++] = sIdx;
      var tolCol = Math.max(30, Math.min(58, seed.m * 2.0 + 28));
      var tolLum = Math.max(26, Math.min(48, seed.m * 1.6 + 24));
      var seedSat = Math.max(seed.r, seed.g, seed.b) - Math.min(seed.r, seed.g, seed.b);
      var isNeutralSeed = seedSat < 34 && seed.l > 110;
      while (head < tail) {
        var cur = queue[head++];
        var x = cur % sw, y = (cur - x) / sw;
        var curL = blurL[cur];
        // Unrolled 4-neighbor expansion (zero per-pixel array allocation)
        for (var dir = 0; dir < 4; dir++) {
          var nb = -1;
          if (dir === 0) { if (x > 0) nb = cur - 1; }
          else if (dir === 1) { if (x < sw - 1) nb = cur + 1; }
          else if (dir === 2) { if (y > 0) nb = cur - sw; }
          else { if (y < sh - 1) nb = cur + sw; }
          if (nb < 0 || visited[nb]) continue;
          var nbL = blurL[nb];
          var dStep = nbL - curL;
          if (dStep < 0) dStep = -dStep;
          var no = nb * 4;
          var nr = data[no], ng = data[no + 1], nbB = data[no + 2];
          var dr = nr - seed.r, dg = ng - seed.g, db = nbB - seed.b;
          var dcolSq = dr * dr + dg * dg + db * db;
          var nbMax = nr > ng ? (nr > nbB ? nr : nbB) : (ng > nbB ? ng : nbB);
          var nbMin = nr < ng ? (nr < nbB ? nr : nbB) : (ng < nbB ? ng : nbB);
          var nbSat = nbMax - nbMin;
          // Stop across sharp paper-edge / grout barriers
          var passSeed = (dcolSq <= tolCol * tolCol && Math.abs(nbL - seed.l) <= tolLum);
          // Shadow-tolerant continuation for neutral paper (allows crossing smooth diagonal shadows while stopping at colored desks/grout)
          var passShadow = isNeutralSeed && !passSeed && nbSat < 32 && nbL >= 75 && dStep <= 10 && mag[nb] < 16;
          if (mag[nb] > 24 && Math.abs(nbL - seed.l) > tolLum * 0.65 && !passShadow) {
            visited[nb] = 1;
            continue;
          }
          if (passSeed || passShadow) {
            visited[nb] = 1;
            tmp[nb] = 1;
            queue[tail++] = nb;
          } else {
            visited[nb] = 1;
          }
        }
      }
      var frac = tail / n;
      if (frac >= 0.12 && frac <= 0.88 && tail > bestValidArea) {
        bestValidArea = tail;
        bestMask.set(tmp);
        hasBestMask = true;
      }
    }
    if (!hasBestMask) return null;
    // Open then close to erase stray grout lines & fill text holes inside the grown paper region
    var opened = dsMorphOpen3x3(bestMask, sw, sh, buf);
    out.set(opened);
    return out;
  }

  function dsWeberChromaQuad(data, sw, sh, buf) {
    // Shadow-invariant log-luminance (Weber contrast) + RGB chromaticity edge Hough detector.
    // Cuts straight through hard phone/hand shadows, striped/floral bedsheets, and white grid mats!
    var scale = 1, src = data, w = sw, h = sh;
    if (Math.max(sw, sh) > 192) {
      scale = 192 / Math.max(sw, sh);
      w = Math.round(sw * scale);
      h = Math.round(sh * scale);
      var dsLen = w * h * 4;
      if (buf && buf.wcDs && buf.wcDs.length >= dsLen) {
        src = buf.wcDs;
      } else {
        src = new Uint8ClampedArray(dsLen);
        if (buf) buf.wcDs = src;
      }
      var xr = sw / w, yr = sh / h;
      for (var dy0 = 0; dy0 < h; dy0++) {
        var ys0 = Math.floor(dy0 * yr), ys1 = Math.min(sh, Math.ceil((dy0 + 1) * yr));
        for (var dx0 = 0; dx0 < w; dx0++) {
          var xs0 = Math.floor(dx0 * xr), xs1 = Math.min(sw, Math.ceil((dx0 + 1) * xr));
          var sr = 0, sg = 0, sb = 0, sc0 = 0;
          for (var yy0 = ys0; yy0 < ys1; yy0++) {
            var yro = yy0 * sw;
            for (var xx0 = xs0; xx0 < xs1; xx0++) {
              var sio0 = (yro + xx0) * 4;
              sr += data[sio0]; sg += data[sio0 + 1]; sb += data[sio0 + 2]; sc0++;
            }
          }
          var dio0 = (dy0 * w + dx0) * 4;
          var invC = sc0 > 0 ? 1 / sc0 : 1;
          src[dio0] = sr * invC; src[dio0 + 1] = sg * invC; src[dio0 + 2] = sb * invC; src[dio0 + 3] = 255;
        }
      }
    }
    var n = w * h, hw = w * 0.5, hh = h * 0.5;
    var logL = (buf && buf.gray && buf.gray.length >= n) ? buf.gray : new Float32Array(n);
    var lum = (buf && buf.wcLum && buf.wcLum.length >= n) ? buf.wcLum : new Float32Array(n);
    var sat = (buf && buf.wcSat && buf.wcSat.length >= n) ? buf.wcSat : new Float32Array(n);
    var cR = (buf && buf.cR && buf.cR.length >= n) ? buf.cR : new Float32Array(n);
    var cB = (buf && buf.cB && buf.cB.length >= n) ? buf.cB : new Float32Array(n);
    var bL = (buf && buf.blurL && buf.blurL.length >= n) ? buf.blurL : new Float32Array(n);
    var bR = (buf && buf.bR && buf.bR.length >= n) ? buf.bR : new Float32Array(n);
    var bB = (buf && buf.bB && buf.bB.length >= n) ? buf.bB : new Float32Array(n);
    var gx = (buf && buf.gx && buf.gx.length >= n) ? buf.gx : new Float32Array(n);
    var gy = (buf && buf.gy && buf.gy.length >= n) ? buf.gy : new Float32Array(n);
    var mag = (buf && buf.mag && buf.mag.length >= n) ? buf.mag : new Float32Array(n);
    var nms = (buf && buf.nms && buf.nms.length >= n) ? buf.nms : new Float32Array(n);

    for (var i = 0; i < n; i++) {
      var o = i * 4, r = src[o], g = src[o + 1], b = src[o + 2];
      var lv = 0.299 * r + 0.587 * g + 0.114 * b;
      lum[i] = lv;
      var mx = r > g ? (r > b ? r : b) : (g > b ? g : b);
      var mn = r < g ? (r < b ? r : b) : (g < b ? g : b);
      sat[i] = mx - mn;
      logL[i] = Math.log(lv + 18) * 32;
      var sum = r + g + b + 45;
      cR[i] = (r / sum) * 140;
      cB[i] = (b / sum) * 140;
    }
    for (var by = 0; by < h; by++) {
      var y0 = by > 0 ? by - 1 : 0, y1 = by < h - 1 ? by + 1 : h - 1;
      var rU = y0 * w, rM = by * w, rD = y1 * w;
      for (var bx = 0; bx < w; bx++) {
        var x0 = bx > 0 ? bx - 1 : 0, x1 = bx < w - 1 ? bx + 1 : w - 1;
        var idxB = rM + bx;
        bL[idxB] = (logL[rU + x0] + 2 * logL[rU + bx] + logL[rU + x1] + 2 * logL[rM + x0] + 4 * logL[idxB] + 2 * logL[rM + x1] + logL[rD + x0] + 2 * logL[rD + bx] + logL[rD + x1]) * 0.0625;
        bR[idxB] = (cR[rU + x0] + 2 * cR[rU + bx] + cR[rU + x1] + 2 * cR[rM + x0] + 4 * cR[idxB] + 2 * cR[rM + x1] + cR[rD + x0] + 2 * cR[rD + bx] + cR[rD + x1]) * 0.0625;
        bB[idxB] = (cB[rU + x0] + 2 * cB[rU + bx] + cB[rU + x1] + 2 * cB[rM + x0] + 4 * cB[idxB] + 2 * cB[rM + x1] + cB[rD + x0] + 2 * cB[rD + bx] + cB[rD + x1]) * 0.0625;
      }
    }
    mag.fill(0, 0, n);
    nms.fill(0, 0, n);
    for (var sy = 1; sy < h - 1; sy++) {
      var r0 = (sy - 1) * w, r1 = sy * w, r2 = (sy + 1) * w;
      for (var sx = 1; sx < w - 1; sx++) {
        var si = r1 + sx;
        var gxv = (-bL[r0 + sx - 1] + bL[r0 + sx + 1] - 2 * bL[r1 + sx - 1] + 2 * bL[r1 + sx + 1] - bL[r2 + sx - 1] + bL[r2 + sx + 1]) * 0.25;
        var gyv = (-bL[r0 + sx - 1] - 2 * bL[r0 + sx] - bL[r0 + sx + 1] + bL[r2 + sx - 1] + 2 * bL[r2 + sx] + bL[r2 + sx + 1]) * 0.25;
        var rxv = (-bR[r0 + sx - 1] + bR[r0 + sx + 1] - 2 * bR[r1 + sx - 1] + 2 * bR[r1 + sx + 1] - bR[r2 + sx - 1] + bR[r2 + sx + 1]) * 0.25;
        var ryv = (-bR[r0 + sx - 1] - 2 * bR[r0 + sx] - bR[r0 + sx + 1] + bR[r2 + sx - 1] + 2 * bR[r2 + sx] + bR[r2 + sx + 1]) * 0.25;
        var bxv = (-bB[r0 + sx - 1] + bB[r0 + sx + 1] - 2 * bB[r1 + sx - 1] + 2 * bB[r1 + sx + 1] - bB[r2 + sx - 1] + bB[r2 + sx + 1]) * 0.25;
        var byv = (-bB[r0 + sx - 1] - 2 * bB[r0 + sx] - bB[r0 + sx + 1] + bB[r2 + sx - 1] + 2 * bB[r2 + sx] + bB[r2 + sx + 1]) * 0.25;
        var lM = Math.sqrt(gxv * gxv + gyv * gyv);
        var cM = Math.sqrt(rxv * rxv + ryv * ryv) + Math.sqrt(bxv * bxv + byv * byv);
        // Sign-aligned blend of Weber log-luma and RGB chromaticity gradient normals
        var srS = (rxv * gxv + ryv * gyv >= 0) ? 1 : -1;
        var sbS = (bxv * gxv + byv * gyv >= 0) ? 1 : -1;
        gx[si] = gxv * 0.55 + (rxv * srS + bxv * sbS) * 1.15;
        gy[si] = gyv * 0.55 + (ryv * srS + byv * sbS) * 1.15;
        // Suppress pure cast-shadow edges (high brightness step, almost zero chromaticity change)
        mag[si] = (cM < 1.2 && lM > 4.0) ? lM * 0.25 : (lM * 0.55 + cM * 1.15);
      }
    }
    var RAD2DEG = 180 / Math.PI;
    for (var ny = 2; ny < h - 2; ny++) {
      var nr = ny * w;
      for (var nx = 2; nx < w - 2; nx++) {
        var ni = nr + nx, m = mag[ni];
        if (m < 2.2) continue;
        var ang = Math.atan2(gy[ni], gx[ni]) * RAD2DEG;
        if (ang < 0) ang += 180;
        var m1, m2;
        if (ang < 22.5 || ang >= 157.5) { m1 = mag[ni - 1]; m2 = mag[ni + 1]; }
        else if (ang < 67.5) { m1 = mag[ni - w + 1]; m2 = mag[ni + w - 1]; }
        else if (ang < 112.5) { m1 = mag[ni - w]; m2 = mag[ni + w]; }
        else { m1 = mag[ni - w - 1]; m2 = mag[ni + w + 1]; }
        if (m >= m1 && m >= m2) nms[ni] = m;
      }
    }
    // Centered origin (x - hw, y - hh) eliminates angle-rho coupling so internal lines
    // cannot suppress nearby real paper edges during peak non-maximum suppression.
    var maxR = Math.ceil(Math.sqrt(hw * hw + hh * hh)) + 2;
    var rhoStep = 2;
    var rhoBins = Math.ceil((2 * maxR) / rhoStep) + 1;
    var midRho = maxR;
    var halfW = 4; // +-8 deg gradient-directed voting: ~3.5x faster and far less texture clutter
    var fam = function (d0, d1, isH) {
      var nA = Math.floor((d1 - d0) / 2) + 1;
      var cT = new Float32Array(nA), sT = new Float32Array(nA);
      for (var a = 0; a < nA; a++) {
        var rd = (d0 + a * 2) * Math.PI / 180;
        cT[a] = Math.cos(rd);
        sT[a] = Math.sin(rd);
      }
      var gLen = nA * rhoBins;
      var grid;
      if (buf && buf.wcGrid && buf.wcGrid.length >= gLen) {
        grid = buf.wcGrid;
        grid.fill(0, 0, gLen);
      } else {
        grid = new Float32Array(gLen);
        if (buf) buf.wcGrid = grid;
      }
      for (var y = 3; y < h - 3; y++) {
        var ro = y * w, yc = y - hh;
        for (var x = 3; x < w - 3; x++) {
          var idx = ro + x, nv = nms[idx];
          if (nv < 3.2) continue;
          var gxi = gx[idx], gyi = gy[idx];
          var ax = gxi < 0 ? -gxi : gxi, ay = gyi < 0 ? -gyi : gyi;
          if (isH ? (ay < ax * 0.7) : (ax < ay * 0.7)) continue;
          var degN = Math.atan2(gyi, gxi) * RAD2DEG;
          if (isH) {
            if (degN < 0) degN += 180;
          } else {
            if (degN > 90) degN -= 180;
            else if (degN < -90) degN += 180;
          }
          var centerA = ((degN - d0) * 0.5 + 0.5) | 0;
          var aStart = centerA - halfW; if (aStart < 0) aStart = 0;
          var aEnd = centerA + halfW; if (aEnd >= nA) aEnd = nA - 1;
          if (aStart > aEnd) continue;
          var wt = nv > 10 ? 10 : nv;
          var xc = x - hw;
          for (var ai = aStart; ai <= aEnd; ai++) {
            var rb = ((xc * cT[ai] + yc * sT[ai] + midRho) * 0.5 + 0.5) | 0;
            if (rb >= 0 && rb < rhoBins) grid[ai * rhoBins + rb] += wt;
          }
        }
      }
      var peaks = [];
      for (var pa = 0; pa < nA; pa++) {
        var base = pa * rhoBins;
        for (var pr = 2; pr < rhoBins - 2; pr++) {
          var val = grid[base + pr];
          if (val < 110) continue;
          var ok = true;
          for (var da = -3; da <= 3 && ok; da++) {
            var aa = pa + da;
            if (aa < 0 || aa >= nA) continue;
            var ab = aa * rhoBins;
            for (var dr = -2; dr <= 2; dr++) {
              if (!da && !dr) continue;
              var rr = pr + dr;
              if (rr >= 0 && rr < rhoBins && grid[ab + rr] > val) { ok = false; break; }
            }
          }
          if (ok) peaks.push({ deg: d0 + pa * 2, c: cT[pa], s: sT[pa], rho: pr * rhoStep - midRho, val: val });
        }
      }
      peaks.sort(function (u, v) { return v.val - u.val; });
      return peaks.slice(0, 28);
    };
    var hp = fam(65, 115, true);
    var vp = fam(-25, 25, false);
    var topL = [], botL = [], leftL = [], rightL = [];
    var cap = 7;
    for (var hi = 0; hi < hp.length; hi++) {
      var hLine = hp[hi];
      var yn = (hh + hLine.rho / (Math.abs(hLine.s) > 1e-4 ? hLine.s : 1e-4)) / h;
      if (yn > 0.03 && yn < 0.45 && topL.length < cap) topL.push(hLine);
      if (yn > 0.55 && yn < 0.97 && botL.length < cap) botL.push(hLine);
    }
    for (var vi = 0; vi < vp.length; vi++) {
      var vLine = vp[vi];
      var xn = (hw + vLine.rho / (Math.abs(vLine.c) > 1e-4 ? vLine.c : 1e-4)) / w;
      if (xn > 0.03 && xn < 0.45 && leftL.length < cap) leftL.push(vLine);
      if (xn > 0.55 && xn < 0.97 && rightL.length < cap) rightL.push(vLine);
    }
    var inter = function (l1, l2) {
      var det = l1.c * l2.s - l2.c * l1.s;
      if (Math.abs(det) < 0.35) return null;
      return {
        x: (hw + (l1.rho * l2.s - l2.rho * l1.s) / det) / w,
        y: (hh + (l1.c * l2.rho - l2.c * l1.rho) / det) / h
      };
    };
    var best = null, bestS = -1e9;
    for (var ti = 0; ti < topL.length; ti++) {
      var tl = topL[ti];
      for (var bi = 0; bi < botL.length; bi++) {
        var bl = botL[bi];
        var hDiff = Math.abs(tl.deg - bl.deg);
        if (hDiff > 16) continue;
        for (var li = 0; li < leftL.length; li++) {
          var ll = leftL[li];
          for (var ri = 0; ri < rightL.length; ri++) {
            var rl = rightL[ri];
            var vDiff = Math.abs(ll.deg - rl.deg);
            if (vDiff > 16) continue;
            var q = [inter(tl, ll), inter(tl, rl), inter(bl, rl), inter(bl, ll)];
            var inB = true;
            for (var pk = 0; pk < 4; pk++) {
              if (!q[pk] || q[pk].x < 0.01 || q[pk].x > 0.99 || q[pk].y < 0.01 || q[pk].y > 0.99) { inB = false; break; }
            }
            if (!inB) continue;
            var badAng = false;
            for (var ai2 = 0; ai2 < 4; ai2++) {
              var pa2 = q[(ai2 + 3) % 4], pb2 = q[ai2], pc2 = q[(ai2 + 1) % 4];
              var v1x = (pa2.x - pb2.x) * w, v1y = (pa2.y - pb2.y) * h;
              var v2x = (pc2.x - pb2.x) * w, v2y = (pc2.y - pb2.y) * h;
              var l1sq = v1x * v1x + v1y * v1y, l2sq = v2x * v2x + v2y * v2y;
              if (l1sq < 484 || l2sq < 484) { badAng = true; break; }
              var deg = Math.acos(Math.max(-1, Math.min(1, (v1x * v2x + v1y * v2y) / Math.sqrt(l1sq * l2sq)))) * RAD2DEG;
              if (deg < 68 || deg > 112) { badAng = true; break; }
            }
            if (badAng) continue;
            var area = dsPolyArea(q);
            if (area < 0.14 || area > 0.88) continue;
            var paraBonus = Math.max(0, 30 - (hDiff + vDiff) * 1.8);
            var houghBonus = (Math.min(1, tl.val / 900) + Math.min(1, bl.val / 900) + Math.min(1, ll.val / 700) + Math.min(1, rl.val / 700)) * 8;
            var cx = (q[0].x + q[1].x + q[2].x + q[3].x) * 0.25;
            var cy = (q[0].y + q[1].y + q[2].y + q[3].y) * 0.25;
            var score = paraBonus + houghBonus;
            var bad = false, posPol = 0, contHits = 0;
            for (var e = 0; e < 4; e++) {
              // Exact branch-and-bound: max edge gain <= 138.2 (incl. oSat-mSat<=63.75), interior <= 54
              if (best && score + (4 - e) * 140 + 55 < bestS) { bad = true; break; }
              var p1 = q[e], p2 = q[(e + 1) % 4];
              var dx = (p2.x - p1.x) * w, dy = (p2.y - p1.y) * h;
              var elen = Math.sqrt(dx * dx + dy * dy);
              var enx = -dy / elen, eny = dx / elen;
              if ((cx - (p1.x + p2.x) * 0.5) * enx + (cy - (p1.y + p2.y) * 0.5) * eny < 0) { enx = -enx; eny = -eny; }
              var cov = 0, sup = 0, inLumS = 0, outLumS = 0, inSatS = 0, outSatS = 0, inLogS = 0, outLogS = 0, sc = 0, bgD = 0, rimClean = 0;
              var S = 20;
              for (var s = 0; s < S; s++) {
                var t = 0.08 + (s / (S - 1)) * 0.84;
                var ex0 = (p1.x + (p2.x - p1.x) * t) * (w - 1);
                var ey0 = (p1.y + (p2.y - p1.y) * t) * (h - 1);
                var bm = 0;
                for (var d = -2; d <= 2; d++) {
                  var px = Math.round(ex0 + enx * d), py = Math.round(ey0 + eny * d);
                  if (px >= 1 && px < w - 1 && py >= 1 && py < h - 1 && mag[py * w + px] > bm) bm = mag[py * w + px];
                }
                sup += bm > 14 ? 14 : bm;
                if (bm >= 2.8) cov++;
                if (cov + (S - 1 - s) < 11) { bad = true; break; }
                var ix = Math.round(ex0 + enx * 3), iy = Math.round(ey0 + eny * 3);
                var ox = Math.round(ex0 - enx * 5), oy = Math.round(ey0 - eny * 5);
                if (ix >= 0 && ix < w && iy >= 0 && iy < h && ox >= 0 && ox < w && oy >= 0 && oy < h) {
                  var ii = iy * w + ix, oi = oy * w + ox;
                  inLumS += lum[ii]; outLumS += lum[oi];
                  inSatS += sat[ii]; outSatS += sat[oi];
                  inLogS += logL[ii]; outLogS += logL[oi];
                  sc++;
                  if (lum[oi] < 72) bgD++;
                  if (lum[ii] >= 70 && sat[ii] <= 34) rimClean++;
                }
              }
              if (bad || cov / S < 0.55) { bad = true; break; }
              var dL = sc ? (inLumS - outLumS) / sc : 0;
              var dLog = sc ? (inLogS - outLogS) / sc : 0;
              var mSat = sc ? inSatS / sc : 0, oSat = sc ? outSatS / sc : 0;
              var bgFrac = sc ? bgD / sc : 0, rcFrac = sc ? rimClean / sc : 0;
              if (dLog > 2.0 || dL > 8) posPol++;
              // Continuation penalty with capped eb (matches capped avgSup=14 so clutter lines
              // past a corner cannot falsely blow up extRatio above 1.0)
              var extSum = 0, extC = 0;
              var extTs = [-0.18, -0.12, -0.07, 1.07, 1.12, 1.18];
              for (var xi = 0; xi < extTs.length; xi++) {
                var xt = extTs[xi];
                var xx = (p1.x + (p2.x - p1.x) * xt) * (w - 1);
                var yy = (p1.y + (p2.y - p1.y) * xt) * (h - 1);
                if (xx < 2 || xx >= w - 2 || yy < 2 || yy >= h - 2) continue;
                var eb = 0;
                for (var ed = -1; ed <= 1; ed++) {
                  var epx = Math.round(xx + enx * ed), epy = Math.round(yy + eny * ed);
                  if (epx >= 1 && epx < w - 1 && epy >= 1 && epy < h - 1 && mag[epy * w + epx] > eb) eb = mag[epy * w + epx];
                }
                extSum += eb > 14 ? 14 : eb;
                extC++;
              }
              var avgSup = sup / S;
              var extRatio = (extC >= 2 && avgSup > 2) ? (extSum / extC) / avgSup : 0;
              if (extRatio > 0.72) contHits++;
              var extPen = extRatio > 0.65 ? (extRatio - 0.65) * 24 : 0;
              score += avgSup * 1.3 + (cov / S) * 12 + Math.max(-18, Math.min(26, dL * 0.30)) + bgFrac * 8 + rcFrac * 10 + Math.max(0, oSat - mSat) * 0.25 - extPen;
            }
            if (bad || posPol < 2 || (contHits >= 3 && posPol <= 2)) continue;
            // 4x4 interior paper uniformity check (rejects enclosing dark shelves, plants & monitors)
            var intPaper = 0, intDark = 0, intSat = 0, lumSum = 0, lumSq = 0;
            for (var gu = 0; gu < 4; gu++) {
              for (var gv = 0; gv < 4; gv++) {
                var u = (gu + 0.5) * 0.25, v = (gv + 0.5) * 0.25;
                var qx = (q[0].x * (1 - u) + q[1].x * u) * (1 - v) + (q[3].x * (1 - u) + q[2].x * u) * v;
                var qy = (q[0].y * (1 - u) + q[1].y * u) * (1 - v) + (q[3].y * (1 - u) + q[2].y * u) * v;
                var gix = Math.max(0, Math.min(w - 1, Math.round(qx * (w - 1))));
                var giy = Math.max(0, Math.min(h - 1, Math.round(qy * (h - 1))));
                var gidx = giy * w + gix, lv0 = lum[gidx], sv0 = sat[gidx];
                lumSum += lv0; lumSq += lv0 * lv0;
                if (lv0 < 55) intDark++;
                if (sv0 > 65) intSat++;
                if (lv0 >= 75 && sv0 <= 58) intPaper++;
              }
            }
            var meanL = lumSum * 0.0625;
            var stdL = Math.sqrt(Math.max(0, lumSq * 0.0625 - meanL * meanL));
            score += (intPaper * 0.0625) * 30 - (intDark * 0.0625) * 56 - (intSat * 0.0625) * 24 - Math.max(0, stdL - 30) * 0.45 + posPol * 6;
            if (score > bestS) { bestS = score; best = q; }
          }
        }
      }
    }
    if (!best || bestS < 145) return null;
    return { quad: best, score: bestS };
  }

  function dsSalientCardQuad(data, sw, sh) {
    // Color-agnostic center-object detector for small ID cards, banknotes, & portrait photos
    // (area ~3%-24% of frame) even when handheld over clutter, keyboards, white mats, or glare.
    var scale = 1, src = data, w = sw, h = sh;
    if (Math.max(sw, sh) > 160) {
      scale = 160 / Math.max(sw, sh);
      w = Math.round(sw * scale);
      h = Math.round(sh * scale);
      src = new Uint8Array(w * h * 4);
      var xr = sw / w, yr = sh / h;
      for (var dy0 = 0; dy0 < h; dy0++) {
        var ys0 = Math.floor(dy0 * yr), ys1 = Math.min(sh, Math.ceil((dy0 + 1) * yr));
        for (var dx0 = 0; dx0 < w; dx0++) {
          var xs0 = Math.floor(dx0 * xr), xs1 = Math.min(sw, Math.ceil((dx0 + 1) * xr));
          var sr = 0, sg = 0, sb = 0, sc0 = 0;
          for (var yy0 = ys0; yy0 < ys1; yy0++) {
            var yro = yy0 * sw;
            for (var xx0 = xs0; xx0 < xs1; xx0++) {
              var sio0 = (yro + xx0) * 4;
              sr += data[sio0]; sg += data[sio0 + 1]; sb += data[sio0 + 2]; sc0++;
            }
          }
          var dio0 = (dy0 * w + dx0) * 4;
          var invC = sc0 > 0 ? 1 / sc0 : 1;
          src[dio0] = sr * invC; src[dio0 + 1] = sg * invC; src[dio0 + 2] = sb * invC; src[dio0 + 3] = 255;
        }
      }
    }
    var n = w * h, hw = w * 0.5, hh = h * 0.5;
    var L = new Float32Array(n), A = new Float32Array(n), B = new Float32Array(n), sat = new Float32Array(n);
    var nA = new Float32Array(n), nB = new Float32Array(n);
    for (var i = 0; i < n; i++) {
      var o = i * 4, r = src[o], g = src[o + 1], b = src[o + 2];
      L[i] = 0.299 * r + 0.587 * g + 0.114 * b;
      A[i] = r - g;
      B[i] = 0.5 * (r + g) - b;
      var sum = r + g + b + 40;
      nA[i] = ((r - g) / sum) * 200;
      nB[i] = ((0.5 * (r + g) - b) / sum) * 200;
      var mx = r > g ? (r > b ? r : b) : (g > b ? g : b);
      var mn = r < g ? (r < b ? r : b) : (g < b ? g : b);
      sat[i] = mx - mn;
    }
    var bL = new Float32Array(n), bA = new Float32Array(n), bB = new Float32Array(n);
    var bnA = new Float32Array(n), bnB = new Float32Array(n);
    for (var by = 0; by < h; by++) {
      var y0 = by > 0 ? by - 1 : 0, y1 = by < h - 1 ? by + 1 : h - 1;
      var rU = y0 * w, rM = by * w, rD = y1 * w;
      for (var bx = 0; bx < w; bx++) {
        var x0 = bx > 0 ? bx - 1 : 0, x1 = bx < w - 1 ? bx + 1 : w - 1, k = rM + bx;
        bL[k] = (L[rU + x0] + 2 * L[rU + bx] + L[rU + x1] + 2 * L[rM + x0] + 4 * L[k] + 2 * L[rM + x1] + L[rD + x0] + 2 * L[rD + bx] + L[rD + x1]) * 0.0625;
        bA[k] = (A[rU + x0] + 2 * A[rU + bx] + A[rU + x1] + 2 * A[rM + x0] + 4 * A[k] + 2 * A[rM + x1] + A[rD + x0] + 2 * A[rD + bx] + A[rD + x1]) * 0.0625;
        bB[k] = (B[rU + x0] + 2 * B[rU + bx] + B[rU + x1] + 2 * B[rM + x0] + 4 * B[k] + 2 * B[rM + x1] + B[rD + x0] + 2 * B[rD + bx] + B[rD + x1]) * 0.0625;
        bnA[k] = (nA[rU + x0] + 2 * nA[rU + bx] + nA[rU + x1] + 2 * nA[rM + x0] + 4 * nA[k] + 2 * nA[rM + x1] + nA[rD + x0] + 2 * nA[rD + bx] + nA[rD + x1]) * 0.0625;
        bnB[k] = (nB[rU + x0] + 2 * nB[rU + bx] + nB[rU + x1] + 2 * nB[rM + x0] + 4 * nB[k] + 2 * nB[rM + x1] + nB[rD + x0] + 2 * nB[rD + bx] + nB[rD + x1]) * 0.0625;
      }
    }
    var gx = new Float32Array(n), gy = new Float32Array(n), mag = new Float32Array(n), nms = new Float32Array(n);
    for (var sy = 1; sy < h - 1; sy++) {
      var r0 = (sy - 1) * w, r1 = sy * w, r2 = (sy + 1) * w;
      for (var sx = 1; sx < w - 1; sx++) {
        var si = r1 + sx;
        var lX = (-bL[r0 + sx - 1] + bL[r0 + sx + 1] - 2 * bL[r1 + sx - 1] + 2 * bL[r1 + sx + 1] - bL[r2 + sx - 1] + bL[r2 + sx + 1]) * 0.25;
        var lY = (-bL[r0 + sx - 1] - 2 * bL[r0 + sx] - bL[r0 + sx + 1] + bL[r2 + sx - 1] + 2 * bL[r2 + sx] + bL[r2 + sx + 1]) * 0.25;
        var aX = (-bA[r0 + sx - 1] + bA[r0 + sx + 1] - 2 * bA[r1 + sx - 1] + 2 * bA[r1 + sx + 1] - bA[r2 + sx - 1] + bA[r2 + sx + 1]) * 0.25;
        var aY = (-bA[r0 + sx - 1] - 2 * bA[r0 + sx] - bA[r0 + sx + 1] + bA[r2 + sx - 1] + 2 * bA[r2 + sx] + bA[r2 + sx + 1]) * 0.25;
        var bX = (-bB[r0 + sx - 1] + bB[r0 + sx + 1] - 2 * bB[r1 + sx - 1] + 2 * bB[r1 + sx + 1] - bB[r2 + sx - 1] + bB[r2 + sx + 1]) * 0.25;
        var bY = (-bB[r0 + sx - 1] - 2 * bB[r0 + sx] - bB[r0 + sx + 1] + bB[r2 + sx - 1] + 2 * bB[r2 + sx] + bB[r2 + sx + 1]) * 0.25;
        var sA = (aX * lX + aY * lY >= 0) ? 1 : -1;
        var sB = (bX * lX + bY * lY >= 0) ? 1 : -1;
        gx[si] = lX * 0.55 + (aX * sA + bX * sB) * 0.9;
        gy[si] = lY * 0.55 + (aY * sA + bY * sB) * 0.9;
        mag[si] = Math.hypot(lX, lY) * 0.55 + (Math.hypot(aX, aY) + Math.hypot(bX, bY)) * 0.9;
      }
    }
    var R2D = 180 / Math.PI;
    for (var ny = 2; ny < h - 2; ny++) {
      var nr = ny * w;
      for (var nx = 2; nx < w - 2; nx++) {
        var ni = nr + nx, m = mag[ni];
        if (m < 5) continue;
        var ang = Math.atan2(gy[ni], gx[ni]) * R2D;
        if (ang < 0) ang += 180;
        var m1, m2;
        if (ang < 22.5 || ang >= 157.5) { m1 = mag[ni - 1]; m2 = mag[ni + 1]; }
        else if (ang < 67.5) { m1 = mag[ni - w + 1]; m2 = mag[ni + w - 1]; }
        else if (ang < 112.5) { m1 = mag[ni - w]; m2 = mag[ni + w]; }
        else { m1 = mag[ni - w - 1]; m2 = mag[ni + w + 1]; }
        if (m >= m1 && m >= m2) nms[ni] = m;
      }
    }
    var mTmp1 = new Uint8Array(n), mTmp2 = new Uint8Array(n);
    var dilate = function (srcM, r, outM) {
      for (var y = 0; y < h; y++) {
        var ro = y * w;
        for (var x = 0; x < w; x++) {
          var on = 0, x0 = x - r < 0 ? 0 : x - r, x1 = x + r >= w ? w - 1 : x + r;
          for (var xx = x0; xx <= x1; xx++) if (srcM[ro + xx]) { on = 1; break; }
          mTmp1[ro + x] = on;
        }
      }
      for (var y2 = 0; y2 < h; y2++) {
        var y0 = y2 - r < 0 ? 0 : y2 - r, y1 = y2 + r >= h ? h - 1 : y2 + r;
        for (var x2 = 0; x2 < w; x2++) {
          var on2 = 0;
          for (var yy = y0; yy <= y1; yy++) if (mTmp1[yy * w + x2]) { on2 = 1; break; }
          outM[y2 * w + x2] = on2;
        }
      }
    };
    var erode = function (srcM, r, outM) {
      for (var y = 0; y < h; y++) {
        var ro = y * w;
        for (var x = 0; x < w; x++) {
          var all = 1, x0 = x - r < 0 ? 0 : x - r, x1 = x + r >= w ? w - 1 : x + r;
          for (var xx = x0; xx <= x1; xx++) if (!srcM[ro + xx]) { all = 0; break; }
          mTmp1[ro + x] = all;
        }
      }
      for (var y2 = 0; y2 < h; y2++) {
        var y0 = y2 - r < 0 ? 0 : y2 - r, y1 = y2 + r >= h ? h - 1 : y2 + r;
        for (var x2 = 0; x2 < w; x2++) {
          var all2 = 1;
          for (var yy = y0; yy <= y1; yy++) if (!mTmp1[yy * w + x2]) { all2 = 0; break; }
          outM[y2 * w + x2] = all2;
        }
      }
    };
    var closeM = function (srcM, r, outM) { dilate(srcM, r, mTmp2); erode(mTmp2, r, outM); return outM; };
    var openM = function (srcM, r, outM) { erode(srcM, r, mTmp2); dilate(mTmp2, r, outM); return outM; };
    var minAreaQuad = function (pts) {
      var H = dsConvexHull(pts);
      if (!H || H.length < 4) return null;
      var bestA = 1e18, bestQ = null;
      for (var i = 0; i < H.length; i++) {
        var a = H[i], b = H[(i + 1) % H.length];
        var dx = b.x - a.x, dy = b.y - a.y, l = Math.hypot(dx, dy);
        if (l < 1e-4) continue;
        var ux = dx / l, uy = dy / l, vx = -uy, vy = ux;
        var mnU = 1e9, mxU = -1e9, mnV = 1e9, mxV = -1e9;
        for (var j = 0; j < H.length; j++) {
          var u = H[j].x * ux + H[j].y * uy, v = H[j].x * vx + H[j].y * vy;
          if (u < mnU) mnU = u; if (u > mxU) mxU = u;
          if (v < mnV) mnV = v; if (v > mxV) mxV = v;
        }
        var area = (mxU - mnU) * (mxV - mnV);
        if (area < bestA) {
          bestA = area;
          bestQ = [
            { x: mnU * ux + mnV * vx, y: mnU * uy + mnV * vy },
            { x: mxU * ux + mnV * vx, y: mxU * uy + mnV * vy },
            { x: mxU * ux + mxV * vx, y: mxU * uy + mxV * vy },
            { x: mnU * ux + mxV * vx, y: mnU * uy + mxV * vy }
          ];
        }
      }
      if (!bestQ) return null;
      return dsOrderCorners(bestQ.map(function (p) {
        return { x: Math.max(0, Math.min(1, p.x / w)), y: Math.max(0, Math.min(1, p.y / h)) };
      }));
    };

    var bgLS = [], bgNAS = [], bgNBS = [];
    for (var gy0 = 0; gy0 < h; gy0 += 2) {
      for (var gx0 = 0; gx0 < w; gx0 += 2) {
        if (gy0 >= 6 && gy0 < h - 6 && gx0 >= 6 && gx0 < w - 6) continue;
        var gk = gy0 * w + gx0;
        bgLS.push(bL[gk]); bgNAS.push(bnA[gk]); bgNBS.push(bnB[gk]);
      }
    }
    var bgL = dsMedian(bgLS), bgNA = dsMedian(bgNAS), bgNB = dsMedian(bgNBS);
    var visited = new Uint8Array(n), queue = new Int32Array(n);
    var best = null, bestSolid = null, solidList = [];

    var scoreQuad = function (q, kind, fill) {
      var qArea = dsPolyArea(q);
      if (qArea < 0.025 || qArea > 0.56) return null;
      var w1 = Math.hypot((q[1].x - q[0].x) * w, (q[1].y - q[0].y) * h);
      var h1 = Math.hypot((q[2].x - q[1].x) * w, (q[2].y - q[1].y) * h);
      var ar = Math.max(w1, h1) / Math.max(1, Math.min(w1, h1));
      if (ar > 3.1) return null;
      var hug = 0;
      for (var i = 0; i < 4; i++) {
        if (q[i].x < 0.02 || q[i].x > 0.98 || q[i].y < 0.02 || q[i].y > 0.98) hug++;
      }
      if (hug >= 2) return null;
      var qcx = (q[0].x + q[1].x + q[2].x + q[3].x) * 0.25;
      var qcy = (q[0].y + q[1].y + q[2].y + q[3].y) * 0.25;
      var centerDist = Math.hypot(qcx - 0.5, qcy - 0.5);
      if (centerDist > 0.24) return null;
      var eCov = 0, minECov = 1, eSup = 0, dColSum = 0, tileSame = 0, extHits = 0;
      for (var e = 0; e < 4; e++) {
        var p1 = q[e], p2 = q[(e + 1) % 4];
        var dx = (p2.x - p1.x) * w, dy = (p2.y - p1.y) * h, el = Math.hypot(dx, dy) || 1;
        var nx = -dy / el, ny = dx / el;
        if ((qcx - (p1.x + p2.x) * 0.5) * nx + (qcy - (p1.y + p2.y) * 0.5) * ny < 0) { nx = -nx; ny = -ny; }
        var c = 0, same = 0, tot = 0, edgeDc = 0, es = 0;
        for (var s = 0; s < 16; s++) {
          var t = 0.08 + (s / 15) * 0.84;
          var px0 = (p1.x + (p2.x - p1.x) * t) * (w - 1), py0 = (p1.y + (p2.y - p1.y) * t) * (h - 1);
          var bm = 0;
          for (var d = -2; d <= 2; d++) {
            var px = Math.round(px0 + nx * d), py = Math.round(py0 + ny * d);
            if (px >= 1 && px < w - 1 && py >= 1 && py < h - 1 && mag[py * w + px] > bm) bm = mag[py * w + px];
          }
          es += bm > 24 ? 24 : bm;
          if (bm >= 7) c++;
          if (c + (15 - s) < 8) return null;
          var ix = Math.round(px0 + nx * 3), iy = Math.round(py0 + ny * 3);
          var ox = Math.round(px0 - nx * 4), oy = Math.round(py0 - ny * 4);
          if (ix >= 0 && ix < w && iy >= 0 && iy < h && ox >= 0 && ox < w && oy >= 0 && oy < h) {
            var ii = iy * w + ix, oi = oy * w + ox;
            var dc = Math.abs(bL[ii] - bL[oi]) * 0.5 + Math.abs(bA[ii] - bA[oi]) + Math.abs(bB[ii] - bB[oi]);
            edgeDc += dc;
            if (dc < 12) same++;
            tot++;
          }
        }
        var ec = c / 16;
        if (ec < minECov) minECov = ec;
        eCov += ec; eSup += es / 16;
        if (tot) dColSum += edgeDc / tot;
        if (tot >= 8 && same >= tot * 0.5) tileSame++;
        var extSum = 0, extC = 0, extTs = [-0.20, -0.12, 1.12, 1.20];
        for (var xi = 0; xi < extTs.length; xi++) {
          var xt = extTs[xi];
          var xx = (p1.x + (p2.x - p1.x) * xt) * (w - 1), yy = (p1.y + (p2.y - p1.y) * xt) * (h - 1);
          if (xx < 2 || xx >= w - 2 || yy < 2 || yy >= h - 2) continue;
          var eb = 0;
          for (var ed = -1; ed <= 1; ed++) {
            var epx = Math.round(xx + nx * ed), epy = Math.round(yy + ny * ed);
            if (epx >= 1 && epx < w - 1 && epy >= 1 && epy < h - 1 && mag[epy * w + epx] > eb) eb = mag[epy * w + epx];
          }
          extSum += eb > 24 ? 24 : eb; extC++;
        }
        if (extC >= 2 && (es / 16) > 5 && (extSum / extC) / (es / 16) > 0.72) extHits++;
      }
      eCov /= 4; eSup /= 4; dColSum /= 4;
      if (tileSame >= 3 || eCov < 0.72 || minECov < 0.48) return null;
      var dSum = 0, lumSum = 0, lumSq = 0, satSum = 0, dCnt = 0;
      for (var gu = 1; gu <= 4; gu++) {
        for (var gv = 1; gv <= 4; gv++) {
          var u = gu * 0.2, v = gv * 0.2;
          var qx = Math.round(((q[0].x * (1 - u) + q[1].x * u) * (1 - v) + (q[3].x * (1 - u) + q[2].x * u) * v) * (w - 1));
          var qy = Math.round(((q[0].y * (1 - u) + q[1].y * u) * (1 - v) + (q[3].y * (1 - u) + q[2].y * u) * v) * (h - 1));
          if (qx >= 1 && qx < w - 1 && qy >= 1 && qy < h - 1) {
            var qk = qy * w + qx;
            dSum += mag[qk]; lumSum += bL[qk]; lumSq += bL[qk] * bL[qk]; satSum += sat[qk]; dCnt++;
          }
        }
      }
      var detail = dCnt ? dSum / dCnt : 0;
      var avgLum = dCnt ? lumSum / dCnt : 0;
      var avgSat = dCnt ? satSum / dCnt : 0;
      var stdL = dCnt ? Math.sqrt(Math.max(0, lumSq / dCnt - avgLum * avgLum)) : 0;
      // Reject featureless dark boxes/mousepads & blank glare spots
      if (avgLum < 78 && avgSat < 18 && detail < 6) return null;
      if (detail < 6.0) return null;
      var score = fill * 38 + eCov * 32 + minECov * 14 + Math.min(1, eSup / 18) * 16 +
        Math.min(1, dColSum / 38) * 14 + Math.min(1, detail / 14) * 14 -
        centerDist * 58 + Math.min(1, qArea / 0.11) * 10 - extHits * 10 - Math.max(0, stdL - 48) * 0.25;
      var res = { kind: kind, quad: q, score: score, fill: fill, eCov: eCov, dColSum: dColSum, detail: detail, qArea: qArea, centerDist: centerDist };
      if (kind !== 'houghCard') {
        if (res.fill >= 0.68 && res.eCov >= 0.96 && res.score >= 76 && res.qArea <= 0.14) solidList.push(res);
        if (res.fill >= 0.82 && res.eCov >= 0.94 && (!bestSolid || res.score > bestSolid.score)) bestSolid = res;
        if (!best || res.score > best.score) best = res;
      }
      return res;
    };

    var evalMask = function (mask, kind) {
      visited.fill(0);
      for (var y = Math.floor(h * 0.22); y < Math.ceil(h * 0.78); y += 3) {
        for (var x = Math.floor(w * 0.20); x < Math.ceil(w * 0.80); x += 3) {
          var sIdx = y * w + x;
          if (!mask[sIdx] || visited[sIdx]) continue;
          var head = 0, tail = 0;
          visited[sIdx] = 1; queue[tail++] = sIdx;
          var hug = 0;
          while (head < tail) {
            var cur = queue[head++], cy = (cur / w) | 0, cx = cur - cy * w;
            if (cx <= 1 || cx >= w - 2 || cy <= 1 || cy >= h - 2) hug++;
            if (cx > 0 && mask[cur - 1] && !visited[cur - 1]) { visited[cur - 1] = 1; queue[tail++] = cur - 1; }
            if (cx < w - 1 && mask[cur + 1] && !visited[cur + 1]) { visited[cur + 1] = 1; queue[tail++] = cur + 1; }
            if (cy > 0 && mask[cur - w] && !visited[cur - w]) { visited[cur - w] = 1; queue[tail++] = cur - w; }
            if (cy < h - 1 && mask[cur + w] && !visited[cur + w]) { visited[cur + w] = 1; queue[tail++] = cur + w; }
          }
          var frac = tail / n;
          if (frac < 0.024 || frac > 0.56 || hug > 10) continue;
          var pts = [];
          for (var qi = 0; qi < tail; qi++) {
            var qcur = queue[qi], qy0 = (qcur / w) | 0, qx0 = qcur - qy0 * w;
            if (((qx0 + qy0) & 1) === 0) pts.push({ x: qx0, y: qy0 });
          }
          if (pts.length < 18) continue;
          var q = minAreaQuad(pts);
          if (!q) continue;
          var fill = tail / Math.max(1, dsPolyArea(q) * n);
          if (fill < 0.58) continue;
          scoreQuad(q, kind, fill);
        }
      }
    };

    var mWork = new Uint8Array(n), mOut = new Uint8Array(n);
    // Cue 1: General illumination-invariant chroma-distinct object mask (any color vs border)
    for (var i1 = 0; i1 < n; i1++) {
      var dN1 = Math.abs(bnA[i1] - bgNA) + Math.abs(bnB[i1] - bgNB);
      mWork[i1] = (dN1 > 20 && sat[i1] >= 18 && bL[i1] >= 40 && bL[i1] <= 238) ? 1 : 0;
    }
    evalMask(closeM(mWork, 2, mOut), 'chroma');

    // Cue 2: Center-seeded illumination-invariant chromaticity clusters (ZERO hardcoded colors)
    var seeds = [];
    for (var sgy = 0; sgy < 5; sgy++) {
      for (var sgx = 0; sgx < 5; sgx++) {
        var scx = Math.round(w * (0.30 + sgx * 0.10)), scy = Math.round(h * (0.30 + sgy * 0.10));
        var sL = 0, sNA = 0, sNB = 0, sSat = 0, sMag = 0, scnt = 0;
        for (var sdy = -2; sdy <= 2; sdy++) {
          for (var sdx = -2; sdx <= 2; sdx++) {
            var spx = scx + sdx, spy = scy + sdy;
            if (spx < 1 || spx >= w - 1 || spy < 1 || spy >= h - 1) continue;
            var sk = spy * w + spx;
            sL += bL[sk]; sNA += bnA[sk]; sNB += bnB[sk]; sSat += sat[sk]; sMag += mag[sk]; scnt++;
          }
        }
        if (scnt < 9) continue;
        sL /= scnt; sNA /= scnt; sNB /= scnt; sSat /= scnt; sMag /= scnt;
        var dBg = Math.abs(sNA - bgNA) + Math.abs(sNB - bgNB);
        var cd = Math.hypot(scx / w - 0.5, scy / h - 0.5);
        if (sSat >= 16 && sL >= 42 && sL <= 235) {
          seeds.push({ sL: sL, sNA: sNA, sNB: sNB, pri: dBg * 0.65 + sSat * 0.4 + Math.min(20, sMag) * 0.65 - cd * 42 });
        }
      }
    }
    seeds.sort(function (u, v) { return v.pri - u.pri; });
    var chosen = [];
    for (var si0 = 0; si0 < seeds.length && chosen.length < 3; si0++) {
      var candS = seeds[si0], dup = false;
      for (var ci0 = 0; ci0 < chosen.length; ci0++) {
        if (Math.abs(candS.sNA - chosen[ci0].sNA) + Math.abs(candS.sNB - chosen[ci0].sNB) < 16) { dup = true; break; }
      }
      if (!dup) chosen.push(candS);
    }
    for (var sci = 0; sci < chosen.length; sci++) {
      var sd = chosen[sci];
      for (var i2 = 0; i2 < n; i2++) {
        var dN2 = Math.abs(bnA[i2] - sd.sNA) + Math.abs(bnB[i2] - sd.sNB);
        mWork[i2] = (dN2 <= 22 && Math.abs(bL[i2] - sd.sL) <= 68 && sat[i2] >= 12 && bL[i2] >= 40 && bL[i2] <= 236) ? 1 : 0;
      }
      evalMask(closeM(mWork, 2, mOut), 'seed');
      openM(mWork, 1, mOut);
      evalMask(closeM(mOut, 3, mWork), 'seed');
      // Tight Euclidean perceptual radius passes sever bridges into touching hands/wood
      for (var i2t = 0; i2t < n; i2t++) {
        var daT = bnA[i2t] - sd.sNA, dbT = bnB[i2t] - sd.sNB;
        mWork[i2t] = (daT * daT + dbT * dbT <= 100 && Math.abs(bL[i2t] - sd.sL) <= 44 && sat[i2t] >= 12 && bL[i2t] >= 40 && bL[i2t] <= 236) ? 1 : 0;
      }
      openM(mWork, 1, mOut);
      evalMask(closeM(mOut, 3, mWork), 'seed');
      for (var i2t2 = 0; i2t2 < n; i2t2++) {
        var daT2 = bnA[i2t2] - sd.sNA, dbT2 = bnB[i2t2] - sd.sNB;
        mWork[i2t2] = (daT2 * daT2 + dbT2 * dbT2 <= 144 && Math.abs(bL[i2t2] - sd.sL) <= 50 && sat[i2t2] >= 12 && bL[i2t2] >= 40 && bL[i2t2] <= 236) ? 1 : 0;
      }
      evalMask(closeM(mWork, 2, mOut), 'seed');
    }

    // Cue 3: Neutral bright card/photo rescue on dark/textured bg (open removes stripes, close fills portrait)
    if (bgL < 145) {
      var thrN = Math.max(138, bgL + 38);
      for (var i3 = 0; i3 < n; i3++) mWork[i3] = (bL[i3] >= thrN && sat[i3] <= 32) ? 1 : 0;
      openM(mWork, 2, mOut);
      evalMask(closeM(mOut, 3, mWork), 'neutral');
    }

    // Cue 3b: Touching two-tone / folded card union (e.g. dark portrait suit + bright frame, or folded banknote halves)
    if (solidList.length >= 2) {
      solidList.sort(function (u, v) { return v.score - u.score; });
      var uLim = Math.min(solidList.length, 16);
      for (var ua = 0; ua < uLim; ua++) {
        var sa = solidList[ua], qa = sa.quad;
        var aMinX = Math.min(qa[0].x, qa[1].x, qa[2].x, qa[3].x), aMaxX = Math.max(qa[0].x, qa[1].x, qa[2].x, qa[3].x);
        var aMinY = Math.min(qa[0].y, qa[1].y, qa[2].y, qa[3].y), aMaxY = Math.max(qa[0].y, qa[1].y, qa[2].y, qa[3].y);
        var aW = aMaxX - aMinX, aH = aMaxY - aMinY;
        for (var ub = ua + 1; ub < uLim; ub++) {
          var sb = solidList[ub], qb = sb.quad;
          var bMinX = Math.min(qb[0].x, qb[1].x, qb[2].x, qb[3].x), bMaxX = Math.max(qb[0].x, qb[1].x, qb[2].x, qb[3].x);
          var bMinY = Math.min(qb[0].y, qb[1].y, qb[2].y, qb[3].y), bMaxY = Math.max(qb[0].y, qb[1].y, qb[2].y, qb[3].y);
          var bW = bMaxX - bMinX, bH = bMaxY - bMinY;
          var ox = Math.max(0, Math.min(aMaxX, bMaxX) - Math.max(aMinX, bMinX));
          var oy = Math.max(0, Math.min(aMaxY, bMaxY) - Math.max(aMinY, bMinY));
          var xOv = ox / Math.max(1e-4, Math.min(aW, bW));
          var yOv = oy / Math.max(1e-4, Math.min(aH, bH));
          var yGap = Math.max(aMinY - bMaxY, bMinY - aMaxY);
          var xGap = Math.max(aMinX - bMaxX, bMinX - aMaxX);
          var vTouch = (xOv >= 0.72 && Math.max(aW, bW) / Math.max(1e-4, Math.min(aW, bW)) <= 1.38 && yGap <= 0.035 && yGap >= -0.07);
          var hTouch = (yOv >= 0.72 && Math.max(aH, bH) / Math.max(1e-4, Math.min(aH, bH)) <= 1.38 && xGap <= 0.035 && xGap >= -0.07);
          if (!vTouch && !hTouch) continue;
          var uPts = [];
          for (var up = 0; up < 4; up++) {
            uPts.push({ x: qa[up].x * w, y: qa[up].y * h });
            uPts.push({ x: qb[up].x * w, y: qb[up].y * h });
          }
          var uq = minAreaQuad(uPts);
          if (!uq) continue;
          var uArea = dsPolyArea(uq);
          if (uArea > 0.22 || uArea < Math.max(sa.qArea, sb.qArea) * 1.18) continue;
          var uFill = Math.min(0.95, (sa.qArea * sa.fill + sb.qArea * sb.fill) / Math.max(1e-4, uArea));
          var uAreaCov = (sa.qArea + sb.qArea) / Math.max(1e-4, uArea);
          var uOk = (sa.kind === sb.kind) ? (uAreaCov >= 0.62) : (uFill >= 0.68);
          if (uOk) {
            var uRes = scoreQuad(uq, 'union', Math.min(0.95, Math.max(0.76, uFill + 0.06)));
            if (uRes && uRes.eCov >= 0.96 && uRes.dColSum >= 36) {
              uRes.score += (uRes.eCov >= 0.98 && uRes.centerDist <= 0.14 && uRes.qArea >= 0.06 ? 26 : 12);
              if (!best || uRes.score > best.score) best = uRes;
              if (uRes.eCov >= 0.96 && uRes.dColSum >= 44 && (!bestSolid || uRes.score > bestSolid.score)) bestSolid = uRes;
            }
          }
        }
      }
    }

    // Cue 4: Small-centered rectangle Hough (catches pas foto, folded banknotes, cards in cluttered scenes)
    var maxR = Math.ceil(Math.hypot(hw, hh)) + 2, rhoStep = 2, rhoBins = Math.ceil((2 * maxR) / rhoStep) + 1, midRho = maxR;
    var sharedGrid = new Float32Array(24 * rhoBins);
    var fam = function (d0, d1, isH) {
      var nA2 = Math.floor((d1 - d0) / 2) + 1;
      var cT = new Float32Array(nA2), sT = new Float32Array(nA2);
      for (var a = 0; a < nA2; a++) {
        var rd = (d0 + a * 2) * Math.PI / 180;
        cT[a] = Math.cos(rd); sT[a] = Math.sin(rd);
      }
      var gNeed = nA2 * rhoBins;
      if (sharedGrid.length < gNeed) sharedGrid = new Float32Array(gNeed);
      else sharedGrid.fill(0, 0, gNeed);
      var grid = sharedGrid;
      for (var y = 3; y < h - 3; y++) {
        var ro = y * w, yc = y - hh;
        for (var x = 3; x < w - 3; x++) {
          var idx = ro + x, nv = nms[idx];
          if (nv < 7) continue;
          var gxi = gx[idx], gyi = gy[idx], ax = gxi < 0 ? -gxi : gxi, ay = gyi < 0 ? -gyi : gyi;
          if (isH ? (ay < ax * 0.7) : (ax < ay * 0.7)) continue;
          var degN = Math.atan2(gyi, gxi) * R2D;
          if (isH) { if (degN < 0) degN += 180; }
          else { if (degN > 90) degN -= 180; else if (degN < -90) degN += 180; }
          var cA = ((degN - d0) * 0.5 + 0.5) | 0;
          var a0 = cA - 4; if (a0 < 0) a0 = 0;
          var a1 = cA + 4; if (a1 >= nA2) a1 = nA2 - 1;
          if (a0 > a1) continue;
          var wt = nv > 20 ? 20 : nv, xc = x - hw;
          for (var ai = a0; ai <= a1; ai++) {
            var rb = ((xc * cT[ai] + yc * sT[ai] + midRho) * 0.5 + 0.5) | 0;
            if (rb >= 0 && rb < rhoBins) grid[ai * rhoBins + rb] += wt;
          }
        }
      }
      var peaks = [];
      for (var pa = 0; pa < nA2; pa++) {
        var base = pa * rhoBins;
        for (var pr = 2; pr < rhoBins - 2; pr++) {
          var val = grid[base + pr];
          if (val < 180) continue;
          var ok = true;
          for (var da = -2; da <= 2 && ok; da++) {
            var aa = pa + da; if (aa < 0 || aa >= nA2) continue;
            var ab = aa * rhoBins;
            for (var dr = -2; dr <= 2; dr++) {
              if (!da && !dr) continue;
              var rr = pr + dr;
              if (rr >= 0 && rr < rhoBins && grid[ab + rr] > val) { ok = false; break; }
            }
          }
          if (ok) peaks.push({ deg: d0 + pa * 2, c: cT[pa], s: sT[pa], rho: pr * rhoStep - midRho, val: val });
        }
      }
      peaks.sort(function (u, v) { return v.val - u.val; });
      return peaks.slice(0, 26);
    };
    var hp = fam(68, 112, true), vp = fam(-22, 22, false);
    var tL = [], bL2 = [], lL = [], rL = [];
    for (var hi = 0; hi < hp.length; hi++) {
      var hl = hp[hi], yn = (hh + hl.rho / (Math.abs(hl.s) > 1e-4 ? hl.s : 1e-4)) / h;
      if (yn > 0.14 && yn < 0.50 && tL.length < 7) tL.push(hl);
      if (yn > 0.50 && yn < 0.86 && bL2.length < 7) bL2.push(hl);
    }
    for (var vi = 0; vi < vp.length; vi++) {
      var vl = vp[vi], xn = (hw + vl.rho / (Math.abs(vl.c) > 1e-4 ? vl.c : 1e-4)) / w;
      if (xn > 0.12 && xn < 0.50 && lL.length < 7) lL.push(vl);
      if (xn > 0.50 && xn < 0.88 && rL.length < 7) rL.push(vl);
    }
    var inter = function (l1, l2) {
      var det = l1.c * l2.s - l2.c * l1.s;
      return Math.abs(det) < 0.35 ? null : {
        x: (hw + (l1.rho * l2.s - l2.rho * l1.s) / det) / w,
        y: (hh + (l1.c * l2.rho - l2.c * l1.rho) / det) / h
      };
    };
    for (var ti = 0; ti < tL.length; ti++) {
      var tl = tL[ti];
      for (var bi = 0; bi < bL2.length; bi++) {
        var bl = bL2[bi], hD = Math.abs(tl.deg - bl.deg);
        if (hD > 10) continue;
        for (var li = 0; li < lL.length; li++) {
          var ll = lL[li];
          for (var ri = 0; ri < rL.length; ri++) {
            var rl = rL[ri], vD = Math.abs(ll.deg - rl.deg);
            if (vD > 10) continue;
            var q = [inter(tl, ll), inter(tl, rl), inter(bl, rl), inter(bl, ll)];
            var qOk = true;
            for (var pk = 0; pk < 4; pk++) {
              if (!q[pk] || q[pk].x < 0.05 || q[pk].x > 0.95 || q[pk].y < 0.05 || q[pk].y > 0.95) { qOk = false; break; }
            }
            if (!qOk) continue;
            var qa = dsPolyArea(q);
            if (qa < 0.032 || qa > 0.20) continue;
            if (bestSolid && bestSolid.score >= 104 && qa > bestSolid.qArea * 1.25) continue;
            var hcx = (q[0].x + q[1].x + q[2].x + q[3].x) * 0.25;
            var hcy = (q[0].y + q[1].y + q[2].y + q[3].y) * 0.25;
            var hcd = Math.hypot(hcx - 0.5, hcy - 0.5);
            if (hcd > 0.24) continue;
            if (best && (122.1 + Math.min(1, qa / 0.11) * 10 - hcd * 58) <= best.score) continue;
            var badC = false;
            for (var ai2 = 0; ai2 < 4; ai2++) {
              var pa2 = q[(ai2 + 3) % 4], pb2 = q[ai2], pc2 = q[(ai2 + 1) % 4];
              var v1x = (pa2.x - pb2.x) * w, v1y = (pa2.y - pb2.y) * h;
              var v2x = (pc2.x - pb2.x) * w, v2y = (pc2.y - pb2.y) * h;
              var l1sq = v1x * v1x + v1y * v1y, l2sq = v2x * v2x + v2y * v2y;
              if (l1sq < 324 || l2sq < 324) { badC = true; break; }
              var cdeg = Math.acos(Math.max(-1, Math.min(1, (v1x * v2x + v1y * v2y) / Math.sqrt(l1sq * l2sq)))) * R2D;
              if (cdeg < 76 || cdeg > 104) { badC = true; break; }
            }
            if (badC) continue;
            // Use conservative synthetic fill=0.58 so tight measured chroma/seed cards beat loose multi-object Hough boxes
            var hRes = scoreQuad(q, 'houghCard', 0.58);
            var hBlockedBySolid = bestSolid && bestSolid.score >= 104 && hRes && (hRes.eCov < 0.94 || hRes.qArea > bestSolid.qArea * 1.25);
            if (hRes && hRes.dColSum >= 24 && !hBlockedBySolid) {
              var hPara = Math.max(0, 10 - (hD + vD) * 0.8);
              hRes.score += (hRes.eCov >= 0.95 ? hPara : hPara * hRes.eCov * hRes.eCov * 0.5);
              if (!best || hRes.score > best.score) best = hRes;
            }
          }
        }
      }
    }
    return best;
  }

  function detectQuadFromImageData(data, sw, sh, threshold) {
    if (!data || sw < 24 || sh < 24) return null;
    var n = sw * sh;
    var buf = dsGetBuffers(n);
    var gray = buf.gray;
    for (var i = 0; i < n; i++) {
      var o = i * 4;
      gray[i] = 0.299 * data[o] + 0.587 * data[o + 1] + 0.114 * data[o + 2];
    }

    // 1. 3x3 Gaussian blur to suppress sensor noise and desk wood/fabric texture
    var blurL = buf.blurL;
    for (var by = 0; by < sh; by++) {
      var yUp = by > 0 ? by - 1 : 0, yDn = by < sh - 1 ? by + 1 : sh - 1;
      for (var bx = 0; bx < sw; bx++) {
        var xLt = bx > 0 ? bx - 1 : 0, xRt = bx < sw - 1 ? bx + 1 : sw - 1;
        blurL[by * sw + bx] = (
          gray[yUp * sw + xLt] + 2 * gray[yUp * sw + bx] + gray[yUp * sw + xRt] +
          2 * gray[by * sw + xLt] + 4 * gray[by * sw + bx] + 2 * gray[by * sw + xRt] +
          gray[yDn * sw + xLt] + 2 * gray[yDn * sw + bx] + gray[yDn * sw + xRt]
        ) * 0.0625;
      }
    }

    // 2. Color-channel-aware Sobel gradients & magnitude (catches colored sheets on similar-brightness desks)
    var gx = buf.gx;
    var gy = buf.gy;
    var mag = buf.mag;
    mag.fill(0);
    var maxMag = 0;
    for (var sy = 1; sy < sh - 1; sy++) {
      var r0 = (sy - 1) * sw, r1 = sy * sw, r2 = (sy + 1) * sw;
      for (var sx = 1; sx < sw - 1; sx++) {
        var gxv = -blurL[r0 + sx - 1] + blurL[r0 + sx + 1]
          - 2 * blurL[r1 + sx - 1] + 2 * blurL[r1 + sx + 1]
          - blurL[r2 + sx - 1] + blurL[r2 + sx + 1];
        var gyv = -blurL[r0 + sx - 1] - 2 * blurL[r0 + sx] - blurL[r0 + sx + 1]
          + blurL[r2 + sx - 1] + 2 * blurL[r2 + sx] + blurL[r2 + sx + 1];
        var idx = r1 + sx;
        gx[idx] = gxv;
        gy[idx] = gyv;
        var m = Math.sqrt(gxv * gxv + gyv * gyv) * 0.25;
        // Boost with local RGB channel difference for colored documents/cards
        var oL = (r1 + sx - 1) * 4, oR = (r1 + sx + 1) * 4;
        var oU = (r0 + sx) * 4, oD = (r2 + sx) * 4;
        var dChR = Math.abs(data[oR] - data[oL]) + Math.abs(data[oD] - data[oU]);
        var dChG = Math.abs(data[oR + 1] - data[oL + 1]) + Math.abs(data[oD + 1] - data[oU + 1]);
        var dChB = Math.abs(data[oR + 2] - data[oL + 2]) + Math.abs(data[oD + 2] - data[oU + 2]);
        var maxCh = (dChR > dChG ? (dChR > dChB ? dChR : dChB) : (dChG > dChB ? dChG : dChB)) * 0.25;
        if (maxCh > m) m = m * 0.5 + maxCh * 0.5;
        mag[idx] = m;
        if (m > maxMag) maxMag = m;
      }
    }
    if (maxMag < 9) return null;

    var candidates = [];

    // 3. Strategy A: Dual-cue background estimation (outer 4% border ring + 4 corner patches)
    var bR = [], bG = [], bB = [], bL = [];
    var ringY = Math.max(2, Math.floor(sh * 0.04));
    var ringX = Math.max(2, Math.floor(sw * 0.04));
    var cPatch = Math.max(4, Math.floor(Math.min(sw, sh) * 0.06));
    for (var ry = 0; ry < sh; ry += 2) {
      for (var rx = 0; rx < sw; rx += 2) {
        var inCorner = (rx < cPatch || rx >= sw - cPatch) && (ry < cPatch || ry >= sh - cPatch);
        if (!inCorner && ry >= ringY && ry < sh - ringY && rx >= ringX && rx < sw - ringX) continue;
        var bi = ry * sw + rx;
        var bo = bi * 4;
        bR.push(data[bo]); bG.push(data[bo + 1]); bB.push(data[bo + 2]); bL.push(blurL[bi]);
      }
    }
    var sortedL = bL.slice().sort(function (a, b) { return a - b; });
    var bgLP25 = sortedL[Math.floor(sortedL.length * 0.25)] || 0;
    var bgLMed = sortedL[Math.floor(sortedL.length * 0.5)] || 0;
    var bgLP75 = sortedL[Math.floor(sortedL.length * 0.75)] || 0;
    var bgR = dsMedian(bR), bgG = dsMedian(bG), bgB = dsMedian(bB);
    var bgL = (bgLP75 - bgLP25 > 38) ? bgLP25 : bgLMed;
    if (bgLP75 - bgLP25 > 38) {
      var darkR = [], darkG = [], darkB = [];
      for (var ki = 0; ki < bL.length; ki++) {
        if (bL[ki] <= bgLMed) { darkR.push(bR[ki]); darkG.push(bG[ki]); darkB.push(bB[ki]); }
      }
      if (darkR.length >= 6) {
        bgR = dsMedian(darkR); bgG = dsMedian(darkG); bgB = dsMedian(darkB);
      }
    }

    var isBimodalBg = (bgLP75 - bgLP25 > 38);
    var isBusyBg = isBimodalBg || (bgLP75 - bgLP25 > 22);
    if (!isBusyBg) {
      var bMagSum = 0, bMagCnt = 0;
      for (var bmy = 2; bmy < sh - 2; bmy += 4) {
        bMagSum += mag[bmy * sw + 3] + mag[bmy * sw + (sw - 4)];
        bMagCnt += 2;
      }
      for (var bmx = 2; bmx < sw - 2; bmx += 4) {
        bMagSum += mag[3 * sw + bmx] + mag[(sh - 4) * sw + bmx];
        bMagCnt += 2;
      }
      if (bMagCnt > 0 && (bMagSum / bMagCnt) > 8.5) isBusyBg = true;
    }

    // Fast-path: Mask 1 — Brighter-than-background paper prior FIRST (wins speed + defeats dark boxes)
    var bestBrightScore = 0;
    var bestBrightHugs = false;
    var lumHist = buf.hist256;
    if (bgL <= 220) {
      lumHist.fill(0);
      for (var li = 0; li < n; li++) {
        var lv = blurL[li];
        var ql = lv > 255 ? 255 : (lv < 0 ? 0 : (lv + 0.5) | 0);
        lumHist[ql]++;
      }
      var otsuL = dsOtsuThreshold(lumHist, n);
      if (otsuL - bgL >= 8) {
        var maskBright = buf.maskBright;
        for (var mb = 0; mb < n; mb++) maskBright[mb] = blurL[mb] >= otsuL ? 1 : 0;
        dsBlobCandidates(maskBright, sw, sh, gx, gy, mag, data, candidates, buf);
        for (var bi0 = 0; bi0 < candidates.length; bi0++) {
          if (candidates[bi0].score > bestBrightScore) {
            bestBrightScore = candidates[bi0].score;
            var bcq = candidates[bi0].quad;
            var bhc = 0;
            for (var bhh = 0; bhh < 4; bhh++) {
              if (bcq[bhh].x < 0.015 || bcq[bhh].x > 0.985 || bcq[bhh].y < 0.015 || bcq[bhh].y > 0.985) bhc++;
            }
            bestBrightHugs = bhc >= 2;
          }
        }
      }
    }

    // Two-tone / busy-background / drop-shadow rescue: isolate center paper color cleanly
    if (isBusyBg) {
      // Industry-grade textured-fabric rescue: 7x7 separable (lum - 0.55*sat) + separable open(r=3)
      // Destroys black/white stripes, floral prints, and colorful blankets while preserving glossy/tinted paper!
      var psData = dsBuildPaperScoreBlurred(data, sw, sh, 3, buf);
      var psScores = psData.scores;
      var psMask = buf.maskDist;
      var psThreshs = [Math.min(220, psData.otsu + 16), psData.otsu];
      for (var pti = 0; pti < psThreshs.length; pti++) {
        var thrP = psThreshs[pti];
        var cntP = 0;
        for (var pmi = 0; pmi < n; pmi++) {
          var keepP = psScores[pmi] >= thrP ? 1 : 0;
          psMask[pmi] = keepP;
          if (keepP) cntP++;
        }
        if (cntP >= n * 0.045 && cntP <= n * 0.85) {
          var openedP = dsMorphOpenR(psMask, sw, sh, pti === 0 ? 3 : 2, buf);
          dsBlobCandidates(openedP, sw, sh, gx, gy, mag, data, candidates, buf, false);
        }
      }
      // Restore blurL/gray since dsBuildPaperScoreBlurred reused them for speed
      for (var rg = 0; rg < n; rg++) {
        var rgo = rg * 4;
        buf.gray[rg] = 0.299 * data[rgo] + 0.587 * data[rgo + 1] + 0.114 * data[rgo + 2];
      }
      for (var rby = 0; rby < sh; rby++) {
        var ryUp = rby > 0 ? rby - 1 : 0, ryDn = rby < sh - 1 ? rby + 1 : sh - 1;
        for (var rbx = 0; rbx < sw; rbx++) {
          var rxLt = rbx > 0 ? rbx - 1 : 0, rxRt = rbx < sw - 1 ? rbx + 1 : sw - 1;
          buf.blurL[rby * sw + rbx] = (
            buf.gray[ryUp * sw + rxLt] + 2 * buf.gray[ryUp * sw + rbx] + buf.gray[ryUp * sw + rxRt] +
            2 * buf.gray[rby * sw + rxLt] + 4 * buf.gray[rby * sw + rbx] + 2 * buf.gray[rby * sw + rxRt] +
            buf.gray[ryDn * sw + rxLt] + 2 * buf.gray[ryDn * sw + rbx] + buf.gray[ryDn * sw + rxRt]
          ) * 0.0625;
        }
      }
      for (var bsi = 0; bsi < candidates.length; bsi++) {
        if (candidates[bsi].score > bestBrightScore) {
          bestBrightScore = candidates[bsi].score;
          var bsq = candidates[bsi].quad;
          var bsh = 0;
          for (var bsk = 0; bsk < 4; bsk++) {
            if (bsq[bsk].x < 0.015 || bsq[bsk].x > 0.985 || bsq[bsk].y < 0.015 || bsq[bsk].y > 0.985) bsh++;
          }
          bestBrightHugs = bsh >= 2;
        }
      }
    }
    if ((isBusyBg || bgL >= 135) && (bestBrightScore < 105 || bestBrightHugs)) {
      // Sample bright, low-saturation paper pixels in central 44% of frame
      var cLums = [], cSats = [];
      for (var cy0 = Math.floor(sh * 0.28); cy0 < Math.ceil(sh * 0.72); cy0 += 2) {
        for (var cx0 = Math.floor(sw * 0.28); cx0 < Math.ceil(sw * 0.72); cx0 += 2) {
          var ci0 = cy0 * sw + cx0;
          var co0 = ci0 * 4;
          var cr0 = data[co0], cg0 = data[co0 + 1], cb0 = data[co0 + 2];
          var cMx = cr0 > cg0 ? (cr0 > cb0 ? cr0 : cb0) : (cg0 > cb0 ? cg0 : cb0);
          var cMn = cr0 < cg0 ? (cr0 < cb0 ? cr0 : cb0) : (cg0 < cb0 ? cg0 : cb0);
          if ((cMx - cMn) <= 28 && blurL[ci0] >= 150) {
            cLums.push(blurL[ci0]);
            cSats.push(cMx - cMn);
          }
        }
      }
      if (cLums.length >= 20) {
        cLums.sort(function (a, b) { return a - b; });
        cSats.sort(function (a, b) { return a - b; });
        var pRefL = cLums[Math.floor(cLums.length * 0.78)];
        var pRefSat = cSats[Math.floor(cSats.length * 0.65)];
        var lumFloor = Math.max(155, pRefL - 18);
        var satCeil = Math.max(11, Math.min(30, pRefSat + 6));
        var maskPaper = buf.maskBright;
        var paperPx = 0;
        for (var mpi = 0; mpi < n; mpi++) {
          var mpo = mpi * 4;
          var mpr = data[mpo], mpg = data[mpo + 1], mpb = data[mpo + 2];
          var mpMax = mpr > mpg ? (mpr > mpb ? mpr : mpb) : (mpg > mpb ? mpg : mpb);
          var mpMin = mpr < mpg ? (mpr < mpb ? mpr : mpb) : (mpg < mpb ? mpg : mpb);
          var mpKeep = (blurL[mpi] >= lumFloor && (mpMax - mpMin) <= satCeil) ? 1 : 0;
          maskPaper[mpi] = mpKeep;
          if (mpKeep) paperPx++;
        }
        if (paperPx >= n * 0.045 && paperPx <= n * 0.85) {
          dsBlobCandidates(maskPaper, sw, sh, gx, gy, mag, data, candidates, buf, isBusyBg);
          for (var bpi = 0; bpi < candidates.length; bpi++) {
            if (candidates[bpi].score > bestBrightScore) {
              bestBrightScore = candidates[bpi].score;
              var bpq = candidates[bpi].quad;
              var bph = 0;
              for (var bpk = 0; bpk < 4; bpk++) {
                if (bpq[bpk].x < 0.015 || bpq[bpk].x > 0.985 || bpq[bpk].y < 0.015 || bpq[bpk].y > 0.985) bph++;
              }
              bestBrightHugs = bph >= 2;
            }
          }
        }
      }
    }

    // Shadow-invariant chromaticity paper mask (handles harsh diagonal shadow cutting across white/neutral paper)
    var bestHasShadowCut = false;
    var bestHasDiagEdge = false;
    for (var sci = 0; sci < candidates.length; sci++) {
      var scq = candidates[sci].quad;
      var scCut = 0;
      var diagCnt = 0;
      for (var sce = 0; sce < 4; sce++) {
        var sp1 = scq[sce], sp2 = scq[(sce + 1) % 4];
        var smx = (sp1.x + sp2.x) * 0.5, smy = (sp1.y + sp2.y) * 0.5;
        var scx = (scq[0].x + scq[1].x + scq[2].x + scq[3].x) * 0.25;
        var scy = (scq[0].y + scq[1].y + scq[2].y + scq[3].y) * 0.25;
        var sdx = (sp2.x - sp1.x) * sw, sdy = (sp2.y - sp1.y) * sh;
        var slen = Math.hypot(sdx, sdy) || 1;
        if (Math.abs(sdx) > slen * 0.26 && Math.abs(sdy) > slen * 0.26) diagCnt++;
        var snx = -sdy / slen, sny = sdx / slen;
        if ((scx - smx) * snx + (scy - smy) * sny < 0) { snx = -snx; sny = -sny; }
        var scMatch = 0;
        var scOff = Math.max(5, Math.min(9, Math.round(Math.min(sw, sh) * 0.048)));
        for (var st = 0; st < 6; st++) {
          var sf = 0.22 + st * 0.115;
          var sx0 = (sp1.x + (sp2.x - sp1.x) * sf) * (sw - 1);
          var sy0 = (sp1.y + (sp2.y - sp1.y) * sf) * (sh - 1);
          var six = Math.round(sx0 + snx * scOff), siy = Math.round(sy0 + sny * scOff);
          var sox = Math.round(sx0 - snx * (scOff + 1)), soy = Math.round(sy0 - sny * (scOff + 1));
          if (six >= 0 && six < sw && siy >= 0 && siy < sh && sox >= 0 && sox < sw && soy >= 0 && soy < sh) {
            var sio = (siy * sw + six) * 4, soo = (soy * sw + sox) * 4;
            var iR0 = data[sio], iG0 = data[sio + 1], iB0 = data[sio + 2];
            var oR0 = data[soo], oG0 = data[soo + 1], oB0 = data[soo + 2];
            var iSum = iR0 + iG0 + iB0, oSum = oR0 + oG0 + oB0;
            if (iSum > oSum * 1.25 && oSum > 150) {
              var rd = Math.abs(iR0 / iSum - oR0 / oSum) + Math.abs(iG0 / iSum - oG0 / oSum) + Math.abs(iB0 / iSum - oB0 / oSum);
              if (rd < 0.032) scMatch++;
            }
          }
        }
        if (scMatch >= 3) { scCut++; }
      }
      if (scCut >= 1 && candidates[sci].score >= bestBrightScore - 8) {
        bestHasShadowCut = true;
        break;
      }
      // Single skewed edge (trapezoid cut by cast shadow across a straight-on sheet)
      if (diagCnt === 1 && candidates[sci].score >= bestBrightScore - 8 && dsPolyArea(scq) < 0.72) {
        bestHasDiagEdge = true;
      }
    }
    if (bestHasShadowCut || bestHasDiagEdge) {
      // Build shadow-invariant neutral-paper mask compared to central background chromaticity
      var chMask = buf.tmpGrow;
      var chPx = 0;
      for (var chi = 0; chi < n; chi++) {
        var cho = chi * 4;
        var chr = data[cho], chg = data[cho + 1], chb = data[cho + 2];
        var chSum = chr + chg + chb;
        var chKeep = 0;
        if (chSum >= 180) {
          var chMax = chr > chg ? (chr > chb ? chr : chb) : (chg > chb ? chg : chb);
          var chMin = chr < chg ? (chr < chb ? chr : chb) : (chg < chb ? chg : chb);
          if ((chMax - chMin) / Math.max(1, chMax) <= 0.14) chKeep = 1;
        }
        chMask[chi] = chKeep;
        if (chKeep) chPx++;
      }
      if (chPx >= n * 0.10 && chPx <= n * 0.78) {
        dsBlobCandidates(chMask, sw, sh, gx, gy, mag, data, candidates, buf);
      }
    }

    // Mask 2: Capped color distance from background (skips when bright paper already locked strongly!)
    if ((bestBrightScore < 84 || bestBrightHugs || bestHasShadowCut)) {
      var distArr = buf.distArr;
      var distHist = buf.hist256;
      distHist.fill(0);
      for (var di = 0; di < n; di++) {
        var doff = di * 4;
        var dr = data[doff] - bgR, dg = data[doff + 1] - bgG, db = data[doff + 2] - bgB;
        var d2 = dr * dr + dg * dg + db * db;
        var qd = d2 >= 10000 ? 100 : ((Math.sqrt(d2) + 0.5) | 0);
        distArr[di] = qd;
        distHist[qd]++;
      }
      var otsuD = Math.max(18, dsOtsuThreshold(distHist, n));
      var maskDist = buf.maskDist;
      for (var mi = 0; mi < n; mi++) maskDist[mi] = distArr[mi] >= otsuD ? 1 : 0;
      dsBlobCandidates(maskDist, sw, sh, gx, gy, mag, data, candidates, buf);
    }

    // 3b. Strategy C: Seeded paper region-growing (handles diagonal shadows, grid carpets, ceramic tiles & wood planks!)
    var bestAfterAB = 0;
    var bestHugsBorder = false;
    for (var ab = 0; ab < candidates.length; ab++) {
      if (candidates[ab].score > bestAfterAB) {
        bestAfterAB = candidates[ab].score;
        var bq = candidates[ab].quad;
        var hc = 0;
        for (var bh = 0; bh < 4; bh++) {
          if (bq[bh].x < 0.015 || bq[bh].x > 0.985 || bq[bh].y < 0.015 || bq[bh].y > 0.985) hc++;
        }
        bestHugsBorder = hc >= 2;
      }
    }
    if (bestAfterAB < 76 || bestHugsBorder) {
      var growMask = dsGrowPaperMask(data, blurL, mag, sw, sh, bgR, bgG, bgB, buf);
      if (growMask) {
        dsBlobCandidates(growMask, sw, sh, gx, gy, mag, data, candidates, buf);
      }
    }

    // 4. Strategy B: NMS + improved fast Hough fallback
    var bestStratA = 0;
    for (var ci = 0; ci < candidates.length; ci++) {
      if (candidates[ci].score > bestStratA) bestStratA = candidates[ci].score;
    }
    if (bestStratA < 46) {
      var nms = buf.nms;
      nms.fill(0);
      for (var ny = 2; ny < sh - 2; ny++) {
        var nr = ny * sw;
        for (var nx = 2; nx < sw - 2; nx++) {
          var ni = nr + nx;
          var nm = mag[ni];
          if (nm < 3) continue;
          var angle = Math.atan2(gy[ni], gx[ni]) * 180 / Math.PI;
          if (angle < 0) angle += 180;
          var m1 = 0, m2 = 0;
          if (angle < 22.5 || angle >= 157.5) { m1 = mag[ni - 1]; m2 = mag[ni + 1]; }
          else if (angle < 67.5) { m1 = mag[ni - sw + 1]; m2 = mag[ni + sw - 1]; }
          else if (angle < 112.5) { m1 = mag[ni - sw]; m2 = mag[ni + sw]; }
          else { m1 = mag[ni - sw - 1]; m2 = mag[ni + sw + 1]; }
          if (nm >= m1 && nm >= m2) nms[ni] = nm;
        }
      }
      dsHoughCandidates(gx, gy, mag, nms, data, sw, sh, candidates);
    }

    if (!candidates.length) {
      var wcEmpty = dsWeberChromaQuad(data, sw, sh, buf);
      return wcEmpty ? wcEmpty.quad : null;
    }
    candidates.sort(function (a, b) { return b.score - a.score; });

    // On busy/shadowed scenes (or when winning blob looks clipped/skewed), race ONCE against
    // the fast shadow-invariant Weber log-luminance + chromaticity Hough quad detector.
    var topC = candidates[0];
    var topQ = topC.quad;
    var topArea = dsPolyArea(topQ);
    var topMinDeg = 180, topMaxDeg = 0, topBorderHug = 0;
    for (var qai = 0; qai < 4; qai++) {
      var qa = topQ[(qai + 3) % 4], qb = topQ[qai], qc = topQ[(qai + 1) % 4];
      if (qb.x < 0.015 || qb.x > 0.985 || qb.y < 0.015 || qb.y > 0.985) topBorderHug++;
      var av1x = (qa.x - qb.x) * sw, av1y = (qa.y - qb.y) * sh;
      var av2x = (qc.x - qb.x) * sw, av2y = (qc.y - qb.y) * sh;
      var al1 = Math.hypot(av1x, av1y) || 1, al2 = Math.hypot(av2x, av2y) || 1;
      var adeg = Math.acos(Math.max(-1, Math.min(1, (av1x * av2x + av1y * av2y) / (al1 * al2)))) * 180 / Math.PI;
      if (adeg < topMinDeg) topMinDeg = adeg;
      if (adeg > topMaxDeg) topMaxDeg = adeg;
    }
    var topCornerSkew = (topMinDeg < 79 || topMaxDeg > 101);
    var shouldTryWeber = (isBusyBg || topC.score < 98 || topArea < 0.30 || topCornerSkew || bestHasShadowCut || topBorderHug >= 2);
    if (shouldTryWeber) {
      // Check if winning blob is already a clean, bright, right-angled sheet (protects against
      // dark-box / internal-text-line Hough distraction on two-tone desks, ceramic tiles, etc.)
      var tCx = (topQ[0].x + topQ[1].x + topQ[2].x + topQ[3].x) * 0.25;
      var tCy = (topQ[0].y + topQ[1].y + topQ[2].y + topQ[3].y) * 0.25;
      var tInSum = 0, tInCnt = 0;
      for (var te = 0; te < 4; te++) {
        var tp1 = topQ[te], tp2 = topQ[(te + 1) % 4];
        var tdx = (tp2.x - tp1.x) * sw, tdy = (tp2.y - tp1.y) * sh, tl = Math.hypot(tdx, tdy) || 1;
        var tnx = -tdy / tl, tny = tdx / tl;
        if ((tCx - (tp1.x + tp2.x) * 0.5) * tnx + (tCy - (tp1.y + tp2.y) * 0.5) * tny < 0) { tnx = -tnx; tny = -tny; }
        for (var ts = 0; ts < 5; ts++) {
          var tf = 0.2 + ts * 0.15;
          var tix = Math.round((tp1.x + (tp2.x - tp1.x) * tf) * (sw - 1) + tnx * 4);
          var tiy = Math.round((tp1.y + (tp2.y - tp1.y) * tf) * (sh - 1) + tny * 4);
          if (tix >= 0 && tix < sw && tiy >= 0 && tiy < sh) {
            var tio = (tiy * sw + tix) * 4;
            tInSum += 0.299 * data[tio] + 0.587 * data[tio + 1] + 0.114 * data[tio + 2];
            tInCnt++;
          }
        }
      }
      var topAvgIn = tInCnt ? tInSum / tInCnt : 0;
      // Note: do NOT gate topCleanBright on bestHasShadowCut because white paper on a neutral
      // gray/beige desk (e.g. ceramic tiles, two-tone desk) shares chromaticity with the desk.
      var topCleanBright = (!topCornerSkew && topBorderHug === 0 && topMinDeg >= 82 && topMaxDeg <= 98 && topAvgIn >= 165 && topArea >= 0.24 && topC.score >= 44);
      var topStrongBright = (topBorderHug === 0 && topAvgIn >= 165 && topArea >= 0.24 && topC.score >= 105);
      var skipWeber = (topCleanBright && topArea >= 0.35 && topC.score >= 50);
      var wcWin = null;
      var wcValidConsensus = false;
      if (!skipWeber) {
        var wcRes = dsWeberChromaQuad(data, sw, sh, buf);
        if (wcRes && wcRes.quad) {
          // Validate against deep tile-rejection & dark-box rejection using the original RGB data
          var wArea = dsPolyArea(wcRes.quad);
          var wCx = (wcRes.quad[0].x + wcRes.quad[1].x + wcRes.quad[2].x + wcRes.quad[3].x) * 0.25;
          var wCy = (wcRes.quad[0].y + wcRes.quad[1].y + wcRes.quad[2].y + wcRes.quad[3].y) * 0.25;
          var wInLum = 0, wOutLum = 0, wCnt = 0, wTileSame = 0;
          var wDeep = Math.max(5, Math.min(10, Math.round(Math.min(sw, sh) * 0.055)));
          for (var we = 0; we < 4; we++) {
            var wp1 = wcRes.quad[we], wp2 = wcRes.quad[(we + 1) % 4];
            var wdx = (wp2.x - wp1.x) * sw, wdy = (wp2.y - wp1.y) * sh, wl = Math.hypot(wdx, wdy) || 1;
            var wnx = -wdy / wl, wny = wdx / wl;
            if ((wCx - (wp1.x + wp2.x) * 0.5) * wnx + (wCy - (wp1.y + wp2.y) * 0.5) * wny < 0) { wnx = -wnx; wny = -wny; }
            var wSame = 0, wTot = 0;
            for (var ws = 0; ws < 8; ws++) {
              var wt = 0.16 + ws * 0.097;
              var wx = (wp1.x + (wp2.x - wp1.x) * wt) * (sw - 1), wy = (wp1.y + (wp2.y - wp1.y) * wt) * (sh - 1);
              var wix = Math.round(wx + wnx * wDeep), wiy = Math.round(wy + wny * wDeep);
              var wox = Math.round(wx - wnx * (wDeep + 1)), woy = Math.round(wy - wny * (wDeep + 1));
              if (wix >= 0 && wix < sw && wiy >= 0 && wiy < sh && wox >= 0 && wox < sw && woy >= 0 && woy < sh) {
                var wio = (wiy * sw + wix) * 4, woo = (woy * sw + wox) * 4;
                var ilu = 0.299 * data[wio] + 0.587 * data[wio + 1] + 0.114 * data[wio + 2];
                var olu = 0.299 * data[woo] + 0.587 * data[woo + 1] + 0.114 * data[woo + 2];
                wInLum += ilu; wOutLum += olu; wCnt++;
                var dRgb = Math.hypot(data[wio] - data[woo], data[wio + 1] - data[woo + 1], data[wio + 2] - data[woo + 2]);
                if (dRgb < 16) wSame++;
                wTot++;
              }
            }
            if (wTot >= 5 && wSame >= wTot * 0.5) wTileSame++;
          }
          var wAvgIn = wCnt ? wInLum / wCnt : 128;
          var wAvgOut = wCnt ? wOutLum / wCnt : 128;
          var isDarkBox = (wAvgIn < 82 && wAvgOut > wAvgIn + 35);
          var beatsTop = topBorderHug >= 3
            ? (wcRes.score >= 220)
            : (topCleanBright
              ? (wArea >= topArea * 1.35 && wcRes.score >= 270)
              : (topStrongBright
                ? (wArea >= topArea * 1.25 && wcRes.score >= 270)
                : (wcRes.score >= 245 && (wArea >= topArea * 1.05 || topC.score < 95 || topCornerSkew))));
          if (wTileSame < 3 && !isDarkBox) {
            if (beatsTop) {
              wcWin = wcRes;
            } else if (wcRes.score >= 290 && wArea >= 0.24 && topBorderHug === 0 && !topCornerSkew && topArea >= 0.24 && topC.score >= 95) {
              wcValidConsensus = true;
            }
          }
        }
      }
      // Race weak/cluttered/small detections against the color-agnostic salient card/photo/banknote detector
      var strongFullDoc = (wcWin && wcWin.score >= 290) || wcValidConsensus || topCleanBright || topStrongBright ||
        (topBorderHug === 0 && !topCornerSkew && topArea < 0.12 && topC.score >= 104);
      if (!strongFullDoc) {
        var cardRes = dsSalientCardQuad(data, sw, sh);
        if (cardRes && cardRes.quad) {
          var wcArea = wcWin ? dsPolyArea(wcWin.quad) : 0;
          var wcBigClean = (wcWin && wcWin.score >= 258 && wcArea >= 0.25);
          var wcFullDoc = (wcWin && wcWin.score >= 258 && wcArea >= 0.32);
          var cardStrong = (cardRes.score >= 106 || (cardRes.score >= 102 && cardRes.eCov >= 0.94 && cardRes.centerDist <= 0.12));
          var cardBeatsWc = !wcBigClean ||
            (cardRes.kind !== 'houghCard' && cardRes.eCov >= 0.92 && cardRes.centerDist <= 0.12) ||
            (cardRes.qArea <= wcArea * (wcFullDoc ? 0.38 : 0.48));
          if (cardStrong && cardBeatsWc && cardRes.centerDist <= 0.22 && cardRes.eCov >= 0.85) {
            return cardRes.quad;
          }
        }
      }
      if (wcWin) return wcWin.quad;
    }

    if (candidates[0].score < 16) return null;
    // 5. Sub-pixel 1D normal-profile edge refinement on winning candidate
    return dsRefineQuadEdges(candidates[0].quad, gx, gy, mag, data, sw, sh, candidates[0].score);
  }

  function normRotDeg(deg) {
    return ((Math.round((Number(deg) || 0) / 90) * 90) % 360 + 360) % 360;
  }

  function rotateQuad90CW(quad) {
    var q = Array.isArray(quad) && quad.length === 4 ? quad : fullQuad();
    var rotPt = function (p) { return { x: Math.max(0, Math.min(1, 1 - p.y)), y: Math.max(0, Math.min(1, p.x)) }; };
    // After 90 deg CW rotation: old BL -> TL, old TL -> TR, old TR -> BR, old BR -> BL
    return [rotPt(q[3]), rotPt(q[0]), rotPt(q[1]), rotPt(q[2])];
  }

  function unrotateQuad(quad, rotDeg) {
    var q = (Array.isArray(quad) && quad.length === 4 ? quad : fullQuad()).map(function (p) {
      return { x: Number(p.x) || 0, y: Number(p.y) || 0 };
    });
    var steps = Math.floor(normRotDeg(rotDeg) / 90);
    for (var s = 0; s < steps; s++) {
      var unrotPt = function (p) { return { x: Math.max(0, Math.min(1, p.y)), y: Math.max(0, Math.min(1, 1 - p.x)) }; };
      q = [unrotPt(q[1]), unrotPt(q[2]), unrotPt(q[3]), unrotPt(q[0])];
    }
    return q;
  }

  function getPageDisplaySource(page) {
    var rot = normRotDeg(page && page.rotation);
    if (rot === 0) {
      page.dispCanvas = null;
      page.dispRotation = 0;
      page.dispW = page.width;
      page.dispH = page.height;
      return page.img;
    }
    if (page.dispCanvas && page.dispRotation === rot) return page.dispCanvas;
    var rc = document.createElement('canvas');
    var swap = (rot === 90 || rot === 270);
    rc.width = swap ? page.height : page.width;
    rc.height = swap ? page.width : page.height;
    var rCtx = rc.getContext('2d');
    rCtx.translate(rc.width / 2, rc.height / 2);
    rCtx.rotate(rot * Math.PI / 180);
    rCtx.drawImage(page.img, -page.width / 2, -page.height / 2);
    page.dispCanvas = rc;
    page.dispRotation = rot;
    page.dispW = rc.width;
    page.dispH = rc.height;
    return rc;
  }

  function refreshPageThumb(page) {
    var src = getPageDisplaySource(page);
    var sw = page.dispW || page.width;
    var sh = page.dispH || page.height;
    var cv = document.createElement('canvas');
    var scale = Math.min(1, 140 / Math.max(sw, sh, 1));
    cv.width = Math.max(1, Math.round(sw * scale));
    cv.height = Math.max(1, Math.round(sh * scale));
    cv.getContext('2d').drawImage(src, 0, 0, cv.width, cv.height);
    page.thumbUrl = cv.toDataURL('image/jpeg', 0.72);
  }

  function openServerFolderInFm(dirPath) {
    var clean = String(dirPath || '').replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
    if (typeof navigatePath === 'function') {
      navigatePath(clean);
      return true;
    }
    if (typeof window.navigatePath === 'function') {
      window.navigatePath(clean);
      return true;
    }
    return false;
  }

  function detectDocumentQuad(img, returnNullIfNone) {
    try {
      var iw = img.naturalWidth || img.width || 1;
      var ih = img.naturalHeight || img.height || 1;
      var sw = 280;
      var sh = Math.max(96, Math.round((ih / Math.max(1, iw)) * sw));
      var cv = document.createElement('canvas');
      cv.width = sw;
      cv.height = sh;
      var ctx = cv.getContext('2d', { willReadFrequently: true });
      if (!ctx) return returnNullIfNone ? null : fullQuad();
      ctx.drawImage(img, 0, 0, sw, sh);
      var data = ctx.getImageData(0, 0, sw, sh).data;
      var detected = detectQuadFromImageData(data, sw, sh, 46);
      return detected || (returnNullIfNone ? null : fullQuad());
    } catch (_) {
      return returnNullIfNone ? null : fullQuad();
    }
  }

  function smoothQuad(prev, next, alpha) {
    if (!prev) return next.map(function (p) { return { x: p.x, y: p.y }; });
    return next.map(function (p, i) {
      return {
        x: prev[i].x + (p.x - prev[i].x) * alpha,
        y: prev[i].y + (p.y - prev[i].y) * alpha
      };
    });
  }

  function dsSampleLum(data, sw, sh, fx, fy) {
    var x = fx < 0 ? 0 : (fx >= sw ? sw - 1 : fx | 0);
    var y = fy < 0 ? 0 : (fy >= sh ? sh - 1 : fy | 0);
    var o = (y * sw + x) * 4;
    return 0.299 * data[o] + 0.587 * data[o + 1] + 0.114 * data[o + 2];
  }

  // Fast local 1D normal-profile edge tracker: only touches strips around the 4 edges (~1ms/frame)
  function trackQuadLocal(data, sw, sh, prevQuad, opts) {
    if (!data || !prevQuad || prevQuad.length !== 4 || sw < 24 || sh < 24) return null;
    var searchR = (opts && opts.searchR) ? opts.searchR : Math.max(5, Math.min(9, Math.round(Math.min(sw, sh) * 0.055)));
    var samples = 22;
    var maxShift = (opts && opts.maxCornerShift) ? opts.maxCornerShift : 0.085;
    var vals = (dsBufPool.edgeValsBuf && dsBufPool.edgeValsBuf.length >= searchR * 2 + 1)
      ? dsBufPool.edgeValsBuf
      : new Float32Array(searchR * 2 + 1);
    var qcx = (prevQuad[0].x + prevQuad[1].x + prevQuad[2].x + prevQuad[3].x) * 0.25;
    var qcy = (prevQuad[0].y + prevQuad[1].y + prevQuad[2].y + prevQuad[3].y) * 0.25;
    var lines = [];
    var totalHits = 0;
    var minHits = 1e9;
    var strengthSum = 0;

    for (var e = 0; e < 4; e++) {
      var p1 = prevQuad[e], p2 = prevQuad[(e + 1) % 4];
      var x1 = p1.x * (sw - 1), y1 = p1.y * (sh - 1);
      var x2 = p2.x * (sw - 1), y2 = p2.y * (sh - 1);
      var ex = x2 - x1, ey = y2 - y1;
      var elen = Math.sqrt(ex * ex + ey * ey);
      if (elen < 14) return null;
      var nx = -ey / elen, ny = ex / elen;
      var midX = (p1.x + p2.x) * 0.5, midY = (p1.y + p2.y) * 0.5;
      var inSign = ((qcx - midX) * nx + (qcy - midY) * ny) >= 0 ? 1 : -1;
      var inx = nx * inSign, iny = ny * inSign;

      // Determine expected polarity along this edge from ±4px inward vs outward samples
      var polSum = 0, polCnt = 0;
      for (var ps = 0; ps < 10; ps++) {
        var pt = 0.14 + (ps / 9) * 0.72;
        var px0 = x1 + ex * pt, py0 = y1 + ey * pt;
        var li = dsSampleLum(data, sw, sh, Math.round(px0 + inx * 4), Math.round(py0 + iny * 4));
        var lo = dsSampleLum(data, sw, sh, Math.round(px0 - inx * 4), Math.round(py0 - iny * 4));
        polSum += (li - lo);
        polCnt++;
      }
      var pAvg = polCnt > 0 ? polSum / polCnt : 0;
      var polSign = pAvg > 8 ? 1 : (pAvg < -8 ? -1 : 0);

      var hits = [];
      for (var s = 0; s < samples; s++) {
        var t = 0.09 + (s / (samples - 1)) * 0.82;
        var sx = x1 + ex * t;
        var sy = y1 + ey * t;
        var bestD = 0, bestV = 0;
        for (var d = -searchR; d <= searchR; d++) {
          var cx = Math.round(sx + nx * d);
          var cy = Math.round(sy + ny * d);
          if (cx < 2 || cx >= sw - 2 || cy < 2 || cy >= sh - 2) {
            vals[d + searchR] = 0;
            continue;
          }
          var pxIn = Math.round(cx + inx * 1.5), pyIn = Math.round(cy + iny * 1.5);
          var pxOut = Math.round(cx - inx * 1.5), pyOut = Math.round(cy - iny * 1.5);
          var oi = (Math.max(0, Math.min(sh - 1, pyIn)) * sw + Math.max(0, Math.min(sw - 1, pxIn))) * 4;
          var oo = (Math.max(0, Math.min(sh - 1, pyOut)) * sw + Math.max(0, Math.min(sw - 1, pxOut))) * 4;
          var lIn = 0.299 * data[oi] + 0.587 * data[oi + 1] + 0.114 * data[oi + 2];
          var lOut = 0.299 * data[oo] + 0.587 * data[oo + 1] + 0.114 * data[oo + 2];
          var signed = (lIn - lOut) * 0.5;
          // Color-channel fallback for colored cards on similar-luma desks
          var dR = Math.abs(data[oi] - data[oo]);
          var dG = Math.abs(data[oi + 1] - data[oo + 1]);
          var dB = Math.abs(data[oi + 2] - data[oo + 2]);
          var maxCh = (dR > dG ? (dR > dB ? dR : dB) : (dG > dB ? dG : dB)) * 0.5;
          var score;
          if (polSign !== 0) {
            score = signed * polSign;
            if (score < 0) score = 0;
            if (maxCh > score * 1.35 && score > 1.5) score = score * 0.7 + maxCh * 0.3;
          } else {
            score = Math.abs(signed) * 0.65 + maxCh * 0.35;
          }
          // Gentle proximity bias to prevent snapping far from previous edge onto parallel lines
          var prox = 1 - (Math.abs(d) / (searchR + 1)) * 0.18;
          score *= prox;
          vals[d + searchR] = score;
          if (score > bestV) { bestV = score; bestD = d; }
        }
        if (bestV >= 4.5) {
          var bi = bestD + searchR;
          var sub = 0;
          if (bi > 0 && bi < searchR * 2) {
            var vl = vals[bi - 1], vc = vals[bi], vr = vals[bi + 1];
            var denom = (vl - 2 * vc + vr);
            if (Math.abs(denom) > 1e-4) {
              sub = 0.5 * (vl - vr) / denom;
              if (sub < -0.5) sub = -0.5;
              if (sub > 0.5) sub = 0.5;
            }
          }
          var dSub = bestD + sub;
          hits.push({ d: dSub, x: sx + nx * dSub, y: sy + ny * dSub });
          strengthSum += bestV;
        }
      }
      if (hits.length < 9) return null;
      totalHits += hits.length;
      if (hits.length < minHits) minHits = hits.length;
      hits.sort(function (u, v) { return u.d - v.d; });
      var trim = Math.floor(hits.length * 0.20);
      var inliers = hits.slice(trim, hits.length - trim);
      var fit = dsFitLineTLS(inliers.length >= 6 ? inliers : hits);
      if (!fit) return null;
      lines.push(fit);
    }

    var inter = function (l1, l2) {
      var det = l1.a * l2.b - l2.a * l1.b;
      if (Math.abs(det) < 0.14) return null;
      return {
        x: (l1.c * l2.b - l2.c * l1.b) / (det * (sw - 1)),
        y: (l1.a * l2.c - l2.a * l1.c) / (det * (sh - 1))
      };
    };
    var pts = [
      inter(lines[3], lines[0]),
      inter(lines[0], lines[1]),
      inter(lines[1], lines[2]),
      inter(lines[2], lines[3])
    ];
    for (var pi = 0; pi < 4; pi++) {
      if (!pts[pi] || pts[pi].x < -0.03 || pts[pi].x > 1.03 || pts[pi].y < -0.03 || pts[pi].y > 1.03) return null;
      var cl = { x: Math.max(0, Math.min(1, pts[pi].x)), y: Math.max(0, Math.min(1, pts[pi].y)) };
      if (Math.hypot(cl.x - prevQuad[pi].x, cl.y - prevQuad[pi].y) > maxShift) return null;
      pts[pi] = cl;
    }
    var valid = dsValidateQuad(pts, 0.045, 0.96, 40, 148, 0.10);
    if (!valid) return null;
    return {
      quad: valid,
      hits: totalHits,
      minHits: minHits,
      confidence: Math.min(1, (totalHits / 88) * 0.6 + (strengthSum / Math.max(1, totalHits)) / 40)
    };
  }

  function cloneQuad(q) {
    return q ? q.map(function (p) { return { x: p.x, y: p.y }; }) : null;
  }

  function applyDeadbandSmooth(prev, next, alpha, deadband) {
    if (!prev) return cloneQuad(next);
    var db = typeof deadband === 'number' ? deadband : 0.004;
    return next.map(function (p, i) {
      var dx = p.x - prev[i].x;
      var dy = p.y - prev[i].y;
      var dist = Math.hypot(dx, dy);
      if (dist <= db) return { x: prev[i].x, y: prev[i].y };
      return { x: prev[i].x + dx * alpha, y: prev[i].y + dy * alpha };
    });
  }

  function createLiveTracker(opts) {
    var cfg = opts || {};
    var acquireNeed = cfg.acquireFrames || 2;
    var switchNeed = cfg.switchFrames || 3;
    var maxMissHold = cfg.maxMissHold || 6;
    var globalIntervalMs = cfg.globalIntervalMs || 700;
    var outlierJump = cfg.outlierJump || 0.065;
    var deadband = typeof cfg.deadband === 'number' ? cfg.deadband : 0.004;

    var trState = 'idle'; // idle | acquiring | locked
    var rawQuad = null;
    var displayQuad = null;
    var pendingQuad = null;
    var pendingCount = 0;
    var missCount = 0;
    var localMiss = 0;
    var stableFrames = 0;
    var lastGlobalTs = -1e9;

    function reset() {
      trState = 'idle';
      rawQuad = null;
      displayQuad = null;
      pendingQuad = null;
      pendingCount = 0;
      missCount = 0;
      localMiss = 0;
      stableFrames = 0;
      lastGlobalTs = -1e9;
    }

    function ingest(found, nowTs, usedLocal) {
      if (found) {
        missCount = 0;
        if (trState !== 'locked' || !rawQuad) {
          if (pendingQuad && quadMaxCornerDelta(pendingQuad, found) <= 0.065) {
            pendingCount++;
            pendingQuad = smoothQuad(pendingQuad, found, 0.5);
          } else {
            pendingQuad = cloneQuad(found);
            pendingCount = 1;
            trState = 'acquiring';
          }
          if (pendingCount >= acquireNeed) {
            trState = 'locked';
            rawQuad = cloneQuad(pendingQuad);
            displayQuad = cloneQuad(pendingQuad);
            pendingQuad = null;
            pendingCount = 0;
            stableFrames = 1;
          }
        } else {
          var delta = quadMaxCornerDelta(rawQuad, found);
          if (delta > outlierJump) {
            // Outlier rejection: require multi-frame consistency before jumping to a completely different frame
            if (pendingQuad && quadMaxCornerDelta(pendingQuad, found) <= 0.055) {
              pendingCount++;
              pendingQuad = smoothQuad(pendingQuad, found, 0.5);
            } else {
              pendingQuad = cloneQuad(found);
              pendingCount = 1;
            }
            if (pendingCount >= switchNeed) {
              rawQuad = cloneQuad(pendingQuad);
              displayQuad = smoothQuad(displayQuad, rawQuad, 0.65);
              pendingQuad = null;
              pendingCount = 0;
              stableFrames = 0;
            }
          } else {
            pendingQuad = null;
            pendingCount = 0;
            rawQuad = cloneQuad(found);
            // One-Euro-style adaptive smoothing: calmer when steady, brisk on genuine hand motion
            var dispDelta = quadMaxCornerDelta(displayQuad, found);
            var alpha = dispDelta < 0.012 ? 0.22 : (dispDelta < 0.03 ? 0.36 : 0.58);
            displayQuad = applyDeadbandSmooth(displayQuad, found, alpha, deadband);
            if (delta < 0.014) stableFrames++;
            else stableFrames = Math.max(0, stableFrames - 2);
          }
        }
      } else {
        missCount++;
        stableFrames = 0;
        if (trState !== 'locked') {
          pendingQuad = null;
          pendingCount = 0;
        }
        if (missCount >= maxMissHold) {
          trState = 'idle';
          rawQuad = null;
          displayQuad = null;
          pendingQuad = null;
          pendingCount = 0;
          localMiss = 0;
        }
      }
      return {
        quad: cloneQuad(displayQuad),
        rawQuad: cloneQuad(rawQuad),
        state: trState,
        steady: stableFrames >= 5,
        missCount: missCount,
        usedLocalTrack: Boolean(usedLocal)
      };
    }

    function step(data, sw, sh, nowTs) {
      var ts = typeof nowTs === 'number' ? nowTs : Date.now();
      if (trState === 'locked' && rawQuad && localMiss < 2 && (ts - lastGlobalTs < globalIntervalMs)) {
        var localRes = trackQuadLocal(data, sw, sh, rawQuad);
        if (localRes && localRes.quad) {
          localMiss = 0;
          return ingest(localRes.quad, ts, true);
        }
        localMiss++;
      }
      lastGlobalTs = ts;
      localMiss = 0;
      var found = detectQuadFromImageData(data, sw, sh, 50);
      return ingest(found, ts, false);
    }

    return {
      reset: reset,
      ingest: function (found, nowTs) { return ingest(found, nowTs, false); },
      step: step,
      getDisplayQuad: function () { return cloneQuad(displayQuad); },
      getState: function () { return trState; }
    };
  }

  function loadImageElementFromUrl(src) {
    return new Promise(function (resolve, reject) {
      var img = new Image();
      img.onload = function () { resolve(img); };
      img.onerror = function () { reject(new Error('Image decode failed')); };
      img.src = src;
    });
  }

  function makeThumbDataUrl(img) {
    var cv = document.createElement('canvas');
    var scale = Math.min(1, 140 / Math.max(img.width, img.height, 1));
    cv.width = Math.max(1, Math.round(img.width * scale));
    cv.height = Math.max(1, Math.round(img.height * scale));
    cv.getContext('2d').drawImage(img, 0, 0, cv.width, cv.height);
    return cv.toDataURL('image/jpeg', 0.72);
  }

  async function addPageFromBlob(blob, name, quadOverride) {
    if (pages.length >= MAX_PAGES) {
      toast('Maximum ' + MAX_PAGES + ' pages per document');
      return false;
    }
    var objUrl = URL.createObjectURL(blob);
    try {
      var img = await loadImageElementFromUrl(objUrl);
      var quad = (Array.isArray(quadOverride) && quadOverride.length === 4)
        ? quadOverride.map(function (p) { return { x: p.x, y: p.y }; })
        : detectDocumentQuad(img);
      pages.push({
        id: 'pg_' + (pageSeq++),
        file: blob,
        name: name || ('page_' + (pages.length + 1) + '.jpg'),
        objUrl: objUrl,
        img: img,
        width: img.naturalWidth || img.width,
        height: img.naturalHeight || img.height,
        thumbUrl: makeThumbDataUrl(img),
        quad: quad,
        rotation: 0,
        filter: state.defaultFilter || 'magic',
        brightness: 0,
        contrast: 0,
        sharpness: 0
      });
      activePageIdx = pages.length - 1;
      return true;
    } catch (_) {
      URL.revokeObjectURL(objUrl);
      toast('Unsupported image format (try File Manager import for HEIC)');
      return false;
    }
  }

  async function handleFileList(fileList) {
    if (!fileList || !fileList.length) return;
    var added = 0;
    for (var i = 0; i < fileList.length; i++) {
      if (pages.length >= MAX_PAGES) {
        toast('Limit reached: ' + MAX_PAGES + ' pages max');
        break;
      }
      var f = fileList[i];
      if (f && (await addPageFromBlob(f, f.name))) added++;
    }
    if (added > 0) {
      addMenuOpen = false;
      if ($('dsAddAccPanel')) $('dsAddAccPanel').classList.remove('open');
      toast(added + (added === 1 ? ' page added' : ' pages added'));
      if (curPage === 'home') setPage('editor');
      else if (curPage === 'editor') renderEditor();
      if (isLiveOpen) updateLiveCount();
    }
  }

  function disposePage(p) {
    if (!p) return;
    try { if (p.objUrl) URL.revokeObjectURL(p.objUrl); } catch (_) {}
    try { if (p.img && typeof p.img.close === 'function') p.img.close(); } catch (_) {}
  }

  function clearDraftPages() {
    pages.forEach(disposePage);
    pages = [];
    activePageIdx = 0;
    addMenuOpen = false;
    if ($('dsAddAccPanel')) $('dsAddAccPanel').classList.remove('open');
  }

  // ===================== LIVE VIEWFINDER WITH REAL-TIME EDGE TRACKING =====================
  function updateLiveCount(overrideCount, previewThumbUrl, popAnim) {
    var count = typeof overrideCount === 'number' ? overrideCount : pages.length;
    var textEl = $('dsLiveCountText');
    var btnEl = $('btnDsLiveCount');
    var thumbWrap = $('dsLiveThumbWrap');
    var thumbImg = $('dsLiveThumbImg');
    var label = count + (count === 1 ? ' page' : ' pages');
    if (textEl) textEl.textContent = label;
    else if (btnEl) btnEl.textContent = label;

    var latestThumb = previewThumbUrl || (pages.length ? pages[pages.length - 1].thumbUrl : '');
    if (thumbWrap && thumbImg) {
      if (latestThumb) {
        if (thumbImg.getAttribute('src') !== latestThumb) thumbImg.setAttribute('src', latestThumb);
        thumbWrap.hidden = false;
        if (btnEl) btnEl.classList.add('has-thumb');
        if (popAnim) {
          thumbWrap.classList.remove('is-pop');
          void thumbWrap.offsetWidth;
          thumbWrap.classList.add('is-pop');
        }
      } else {
        thumbWrap.hidden = true;
        thumbWrap.classList.remove('is-pop');
        if (btnEl) btnEl.classList.remove('has-thumb');
      }
    }
  }

  function triggerLiveShutterFlash() {
    var fl = $('dsLiveFlash');
    if (!fl) return;
    fl.classList.remove('is-flash');
    void fl.offsetWidth;
    fl.classList.add('is-flash');
    if (liveFlashTimer) clearTimeout(liveFlashTimer);
    liveFlashTimer = setTimeout(function () {
      var f = $('dsLiveFlash');
      if (f) f.classList.remove('is-flash');
    }, 180);
  }

  function setLiveShutterBusy(busy) {
    var btn = $('btnDsShutter');
    if (!btn) return;
    btn.disabled = Boolean(busy);
    btn.classList.toggle('is-capturing', Boolean(busy));
    btn.setAttribute('aria-busy', busy ? 'true' : 'false');
  }

  function makeLiveThumbFromSource(src, sx, sy, sw, sh) {
    if (!liveThumbCanvas) liveThumbCanvas = document.createElement('canvas');
    var scale = Math.min(1, 140 / Math.max(sw, sh, 1));
    var tw = Math.max(1, Math.round(sw * scale));
    var th = Math.max(1, Math.round(sh * scale));
    if (liveThumbCanvas.width !== tw || liveThumbCanvas.height !== th) {
      liveThumbCanvas.width = tw;
      liveThumbCanvas.height = th;
    }
    var tCtx = liveThumbCanvas.getContext('2d');
    tCtx.drawImage(src, sx, sy, sw, sh, 0, 0, tw, th);
    return liveThumbCanvas.toDataURL('image/jpeg', 0.72);
  }

  function yieldToPaint() {
    return new Promise(function (resolve) {
      if (typeof requestAnimationFrame === 'function') {
        requestAnimationFrame(function () { resolve(); });
      } else {
        setTimeout(resolve, 0);
      }
    });
  }

  function getActiveLiveTrack() {
    if (!liveStream) return null;
    try {
      var tracks = liveStream.getVideoTracks();
      return tracks && tracks.length ? tracks[0] : null;
    } catch (_) {
      return null;
    }
  }

  function updateLiveFlashButton() {
    var btn = $('btnDsLiveFlash');
    if (!btn) return;
    btn.hidden = !liveTorchSupported || liveFacing === 'user';
    btn.classList.toggle('is-active', Boolean(liveTorchOn));
    btn.setAttribute('aria-pressed', liveTorchOn ? 'true' : 'false');
    btn.innerHTML = liveTorchOn
      ? '<svg width="19" height="19" viewBox="0 0 24 24" fill="currentColor" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg>'
      : '<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg>';
  }

  function syncLiveCameraCapabilities(track) {
    liveTorchSupported = false;
    liveTorchOn = false;
    if (track && typeof track.getCapabilities === 'function') {
      try {
        var caps = track.getCapabilities() || {};
        liveTorchSupported = Boolean(caps.torch) && liveFacing !== 'user';
      } catch (_) {
        liveTorchSupported = false;
      }
    }
    updateLiveFlashButton();
  }

  async function setLiveFlash(on) {
    var track = getActiveLiveTrack();
    if (!track || typeof track.applyConstraints !== 'function') {
      liveTorchOn = false;
      updateLiveFlashButton();
      return false;
    }
    try {
      await track.applyConstraints({ advanced: [{ torch: Boolean(on) }] });
      liveTorchOn = Boolean(on);
      updateLiveFlashButton();
      return true;
    } catch (_) {
      liveTorchOn = false;
      updateLiveFlashButton();
      return false;
    }
  }

  async function toggleLiveFlash() {
    if (!liveTorchSupported) {
      toast('Flash is unavailable on this camera');
      return;
    }
    var ok = await setLiveFlash(!liveTorchOn);
    if (!ok) toast('Could not change flash state');
  }

  async function applyContinuousAutoFocus(track) {
    if (!track || typeof track.applyConstraints !== 'function') return;
    try {
      var caps = (typeof track.getCapabilities === 'function') ? (track.getCapabilities() || {}) : {};
      var adv = {};
      if (Array.isArray(caps.focusMode) && caps.focusMode.indexOf('continuous') !== -1) adv.focusMode = 'continuous';
      if (Array.isArray(caps.exposureMode) && caps.exposureMode.indexOf('continuous') !== -1) adv.exposureMode = 'continuous';
      if (Array.isArray(caps.whiteBalanceMode) && caps.whiteBalanceMode.indexOf('continuous') !== -1) adv.whiteBalanceMode = 'continuous';
      if (Object.keys(adv).length > 0) {
        await track.applyConstraints({ advanced: [adv] });
      }
    } catch (_) {}
  }

  function showLiveFocusRing(x, y, locked) {
    var ring = $('dsLiveFocusRing');
    if (!ring) return;
    ring.style.left = Math.round(x) + 'px';
    ring.style.top = Math.round(y) + 'px';
    ring.classList.remove('is-locked');
    ring.classList.remove('is-show');
    void ring.offsetWidth;
    ring.classList.add('is-show');
    if (locked) ring.classList.add('is-locked');
    if (liveFocusHideTimer) clearTimeout(liveFocusHideTimer);
    liveFocusHideTimer = setTimeout(function () {
      var r = $('dsLiveFocusRing');
      if (r) r.classList.remove('is-show', 'is-locked');
    }, 1250);
  }

  async function triggerLiveTapFocus(ev) {
    if (!isLiveOpen || !liveEl) return;
    if (ev && ev.target && (!ev.target.isConnected || (ev.target.closest && (ev.target.closest('.ds-live-top') || ev.target.closest('.ds-live-bottom'))))) return;
    var vid = $('dsLiveVideo');
    if (!vid || !vid.videoWidth || !vid.videoHeight) return;
    var rect = liveEl.getBoundingClientRect();
    var lx = (ev ? ev.clientX : rect.left + rect.width * 0.5) - rect.left;
    var ly = (ev ? ev.clientY : rect.top + rect.height * 0.5) - rect.top;
    if (lx < 0 || ly < 0 || lx > rect.width || ly > rect.height) return;

    showLiveFocusRing(lx, ly, false);

    // Map tapped screen coordinates -> normalized video sensor coordinates (object-fit: cover)
    var scale = Math.max(rect.width / vid.videoWidth, rect.height / vid.videoHeight);
    var drawW = vid.videoWidth * scale;
    var drawH = vid.videoHeight * scale;
    var ox = (rect.width - drawW) * 0.5;
    var oy = (rect.height - drawH) * 0.5;
    var nx = Math.max(0, Math.min(1, (lx - ox) / Math.max(1, drawW)));
    var ny = Math.max(0, Math.min(1, (ly - oy) / Math.max(1, drawH)));

    var track = getActiveLiveTrack();
    if (track && typeof track.applyConstraints === 'function') {
      var caps = (typeof track.getCapabilities === 'function') ? (track.getCapabilities() || {}) : {};
      var modes = Array.isArray(caps.focusMode) ? caps.focusMode : [];
      var hasPoi = Boolean(caps.pointsOfInterest);
      var applied = false;
      try {
        if (hasPoi && modes.indexOf('single-shot') !== -1) {
          await track.applyConstraints({ advanced: [{ pointsOfInterest: [{ x: nx, y: ny }], focusMode: 'single-shot' }] });
          applied = true;
        } else if (hasPoi) {
          await track.applyConstraints({ advanced: [{ pointsOfInterest: [{ x: nx, y: ny }] }] });
          applied = true;
        } else if (modes.indexOf('single-shot') !== -1) {
          await track.applyConstraints({ advanced: [{ focusMode: 'single-shot' }] });
          applied = true;
        } else if (modes.indexOf('continuous') !== -1) {
          await track.applyConstraints({ advanced: [{ focusMode: 'continuous' }] });
          applied = true;
        }
      } catch (_) {}
      if (applied) {
        setTimeout(function () {
          var r = $('dsLiveFocusRing');
          if (r && r.classList.contains('is-show')) r.classList.add('is-locked');
        }, 280);
      }
      if (liveFocusResumeTimer) clearTimeout(liveFocusResumeTimer);
      liveFocusResumeTimer = setTimeout(function () {
        if (isLiveOpen) applyContinuousAutoFocus(getActiveLiveTrack());
      }, 1800);
    }
    liveLastDetectTs = 0;
  }

  function quadMaxCornerDelta(a, b) {
    if (!a || !b || a.length !== 4 || b.length !== 4) return 1;
    var md = 0;
    for (var i = 0; i < 4; i++) {
      var dx = a[i].x - b[i].x, dy = a[i].y - b[i].y;
      var d = Math.sqrt(dx * dx + dy * dy);
      if (d > md) md = d;
    }
    return md;
  }

  function disposeLiveWorker() {
    if (liveWorker) {
      try { liveWorker.terminate(); } catch (_) {}
      liveWorker = null;
    }
    if (liveWorkerBlobUrl) {
      try { URL.revokeObjectURL(liveWorkerBlobUrl); } catch (_) {}
      liveWorkerBlobUrl = null;
    }
    liveWorkerBusy = false;
  }

  function applyLiveTrackerResult(trRes, vp) {
    if (!trRes) return;
    liveDisplayQuad = trRes.quad;
    liveMissCount = trRes.missCount;
    liveStableFrames = trRes.steady ? 6 : (trRes.state === 'locked' ? 2 : 0);
    if (trRes.quad && vp && vp.vw > 0 && vp.vh > 0) {
      liveDetectedQuad = trRes.quad.map(function (pt) {
        return {
          x: Math.max(0, Math.min(1, (vp.x + pt.x * vp.w) / vp.vw)),
          y: Math.max(0, Math.min(1, (vp.y + pt.y * vp.h) / vp.vh))
        };
      });
    } else if (!trRes.quad) {
      liveDetectedQuad = null;
    }
  }

  function buildLiveScannerWorkerSource() {
    return [
      'var dsBufPool = { n: 0 };',
      fullQuad.toString(),
      dsMedian.toString(),
      dsOtsuThreshold.toString(),
      dsGetBuffers.toString(),
      dsMorphOpen3x3.toString(),
      dsMorphOpenR.toString(),
      dsBuildPaperScoreBlurred.toString(),
      dsMorphClose3x3.toString(),
      dsConvexHull.toString(),
      dsPolyArea.toString(),
      dsLineIntersect.toString(),
      dsOrderCorners.toString(),
      dsValidateQuad.toString(),
      dsRdpClosed.toString(),
      dsSimplifyHullToQuads.toString(),
      dsScoreQuadEdges.toString(),
      dsFitLineTLS.toString(),
      dsRefineQuadEdges.toString(),
      dsBlobCandidates.toString(),
      dsHoughCandidates.toString(),
      dsGrowPaperMask.toString(),
      dsWeberChromaQuad.toString(),
      dsSalientCardQuad.toString(),
      detectQuadFromImageData.toString(),
      quadMaxCornerDelta.toString(),
      smoothQuad.toString(),
      dsSampleLum.toString(),
      trackQuadLocal.toString(),
      cloneQuad.toString(),
      applyDeadbandSmooth.toString(),
      createLiveTracker.toString(),
      'var _tracker = createLiveTracker();',
      'self.onmessage = function (ev) {',
      '  var msg = ev && ev.data;',
      '  if (!msg) return;',
      '  if (msg.type === "reset") { _tracker.reset(); return; }',
      '  if (msg.type === "step") {',
      '    var data = new Uint8ClampedArray(msg.buffer);',
      '    var res = _tracker.step(data, msg.sw, msg.sh, msg.now);',
      '    self.postMessage({ type: "result", seq: msg.seq, camSeq: msg.camSeq, vp: msg.vp, res: res });',
      '  }',
      '};'
    ].join('\n');
  }

  function ensureLiveScannerWorker() {
    if (liveWorker) return liveWorker;
    if (liveWorkerFailed) return null;
    if (typeof Worker !== 'function' || typeof Blob !== 'function' || typeof URL === 'undefined' || !URL.createObjectURL) {
      return null;
    }
    try {
      var src = buildLiveScannerWorkerSource();
      var blob = new Blob([src], { type: 'application/javascript' });
      liveWorkerBlobUrl = URL.createObjectURL(blob);
      var w = new Worker(liveWorkerBlobUrl);
      w.onmessage = function (ev) {
        var msg = ev && ev.data;
        if (!msg || msg.type !== 'result') return;
        liveWorkerBusy = false;
        if (!isLiveOpen || msg.camSeq !== liveCamSeq || livePausedForCapture) return;
        applyLiveTrackerResult(msg.res, msg.vp || liveLastViewport);
      };
      w.onerror = function () {
        liveWorkerFailed = true;
        disposeLiveWorker();
      };
      liveWorker = w;
      return w;
    } catch (_) {
      liveWorkerFailed = true;
      disposeLiveWorker();
      return null;
    }
  }

  function startLiveRenderLoop() {
    if (liveRafId) { cancelAnimationFrame(liveRafId); liveRafId = 0; }
    var step = function (now) {
      if (!isLiveOpen) { liveRafId = 0; return; }
      tickLiveEdgeTracking(now);
      liveRafId = requestAnimationFrame(step);
    };
    liveRafId = requestAnimationFrame(step);
  }

  async function startLiveCamera(keepOverlayOpen) {
    if (!isLiveCameraSupported()) {
      toast('Live camera requires HTTPS, Android APK, or Desktop WebView');
      return;
    }
    var myCamSeq = ++liveCamSeq;
    if (liveDetectTimer) { clearInterval(liveDetectTimer); liveDetectTimer = null; }
    if (liveRafId) { cancelAnimationFrame(liveRafId); liveRafId = 0; }
    if (liveFocusResumeTimer) { clearTimeout(liveFocusResumeTimer); liveFocusResumeTimer = null; }
    if (liveTorchOn) { await setLiveFlash(false); }
    if (liveStream) {
      try { liveStream.getTracks().forEach(function (tr) { tr.stop(); }); } catch (_) {}
      liveStream = null;
    }
    isLiveOpen = true;
    liveDetectedQuad = null;
    liveDisplayQuad = null;
    liveMissCount = 0;
    liveStableFrames = 0;
    liveLastDetectTs = 0;
    liveLastVideoTime = -1;
    liveLastViewport = null;
    if (!liveTracker) liveTracker = createLiveTracker();
    else liveTracker.reset();
    liveWorkerBusy = false;
    var activeWorker = ensureLiveScannerWorker();
    if (activeWorker) {
      try { activeWorker.postMessage({ type: 'reset' }); } catch (_) {}
    }
    liveTorchSupported = false;
    liveTorchOn = false;
    updateLiveFlashButton();
    if (keepOverlayOpen !== true) {
      liveEl.hidden = false;
      requestAnimationFrame(function () { liveEl.classList.add('is-open'); });
      if (typeof window.syncOverlayScrollLock === 'function') window.syncOverlayScrollLock();
    }
    updateLiveCount();
    try {
      var stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: { ideal: liveFacing }, width: { ideal: 1920 }, height: { ideal: 1080 } },
        audio: false
      });
      if (myCamSeq !== liveCamSeq || !isLiveOpen) {
        try { stream.getTracks().forEach(function (tr) { tr.stop(); }); } catch (_) {}
        return;
      }
      liveStream = stream;
      var vid = $('dsLiveVideo');
      if (vid) {
        vid.srcObject = liveStream;
        await vid.play().catch(function () {});
      }
      if (myCamSeq !== liveCamSeq || !isLiveOpen) {
        if (liveStream) {
          try { liveStream.getTracks().forEach(function (tr) { tr.stop(); }); } catch (_) {}
          liveStream = null;
        }
        if (vid) vid.srcObject = null;
        return;
      }
      var track = getActiveLiveTrack();
      syncLiveCameraCapabilities(track);
      applyContinuousAutoFocus(track);
      startLiveRenderLoop();
    } catch (_) {
      if (myCamSeq !== liveCamSeq) return;
      toast('Camera permission denied or unavailable');
      stopLiveCamera();
    }
  }

  function stopLiveCamera() {
    liveCamSeq += 1;
    if (liveDetectTimer) { clearInterval(liveDetectTimer); liveDetectTimer = null; }
    if (liveRafId) { cancelAnimationFrame(liveRafId); liveRafId = 0; }
    if (liveFocusResumeTimer) { clearTimeout(liveFocusResumeTimer); liveFocusResumeTimer = null; }
    if (liveFocusHideTimer) { clearTimeout(liveFocusHideTimer); liveFocusHideTimer = null; }
    if (liveToastTimer) { clearTimeout(liveToastTimer); liveToastTimer = null; }
    if (liveFlashTimer) { clearTimeout(liveFlashTimer); liveFlashTimer = null; }
    var activeTrack = getActiveLiveTrack();
    if (liveTorchOn && activeTrack && typeof activeTrack.applyConstraints === 'function') {
      try { activeTrack.applyConstraints({ advanced: [{ torch: false }] }).catch(function () {}); } catch (_) {}
    }
    liveTorchOn = false;
    liveTorchSupported = false;
    updateLiveFlashButton();
    if (liveStream) {
      try { liveStream.getTracks().forEach(function (tr) { tr.stop(); }); } catch (_) {}
      liveStream = null;
    }
    var vid = $('dsLiveVideo');
    if (vid) vid.srcObject = null;
    var ring = $('dsLiveFocusRing');
    if (ring) ring.classList.remove('is-show', 'is-locked');
    var fl = $('dsLiveFlash');
    if (fl) fl.classList.remove('is-flash');
    var lt = $('dsLiveToast');
    if (lt) lt.classList.remove('is-show');
    isLiveCapturing = false;
    livePausedForCapture = false;
    liveCapturePromise = null;
    setLiveShutterBusy(false);
    liveDetectedQuad = null;
    liveDisplayQuad = null;
    liveMissCount = 0;
    liveStableFrames = 0;
    liveLastViewport = null;
    if (liveTracker) liveTracker.reset();
    liveWorkerBusy = false;
    if (liveWorker) {
      try { liveWorker.postMessage({ type: 'reset' }); } catch (_) {}
    }
    isLiveOpen = false;
    if (liveEl) {
      liveEl.classList.remove('is-open');
      liveEl.hidden = true;
    }
    if (typeof window.syncOverlayScrollLock === 'function') window.syncOverlayScrollLock();
  }

  function tickLiveEdgeTracking(nowTs) {
    var ov = $('dsLiveOverlay');
    var vid = $('dsLiveVideo');
    var st = $('dsLiveStatus');
    if (!ov || !vid || !vid.videoWidth || !vid.videoHeight) return;
    if (livePausedForCapture) return;

    var dispW = ov.clientWidth || 360;
    var dispH = ov.clientHeight || 640;
    if (ov.width !== dispW || ov.height !== dispH) { ov.width = dispW; ov.height = dispH; }
    var ctx = ov.getContext('2d');
    if (!ctx) return;

    var now = typeof nowTs === 'number' ? nowTs : (typeof performance !== 'undefined' ? performance.now() : Date.now());
    var curVidTime = Number(vid.currentTime || 0);
    if (!liveTracker) liveTracker = createLiveTracker();
    var isLocked = liveTracker.getState() === 'locked';
    var minGap = isLocked ? 32 : 55;
    var shouldDetect = (now - liveLastDetectTs >= minGap) && (liveLastDetectTs === 0 || curVidTime !== liveLastVideoTime || now - liveLastDetectTs >= 110);

    // Compute exact visible sub-rect in video coordinates (matches CSS object-fit: cover)
    var vw = vid.videoWidth, vh = vid.videoHeight;
    var scale = Math.max(dispW / vw, dispH / vh);
    var drawW = vw * scale, drawH = vh * scale;
    var visW = Math.min(vw, dispW / scale);
    var visH = Math.min(vh, dispH / scale);
    var visX = Math.max(0, (vw - visW) * 0.5);
    var visY = Math.max(0, (vh - visH) * 0.5);
    liveLastViewport = { x: visX, y: visY, w: visW, h: visH, vw: vw, vh: vh };

    if (shouldDetect && !liveWorkerBusy) {
      liveLastDetectTs = now;
      liveLastVideoTime = curVidTime;
      if (!liveScratchCanvas) liveScratchCanvas = document.createElement('canvas');
      var visAspect = visW / Math.max(1, visH);
      var sw, sh;
      if (visAspect <= 1) {
        sw = 144;
        sh = Math.max(128, Math.min(256, Math.round(sw / Math.max(0.45, visAspect))));
      } else {
        sh = 144;
        sw = Math.max(128, Math.min(256, Math.round(sh * Math.min(2.2, visAspect))));
      }
      if (liveScratchCanvas.width !== sw || liveScratchCanvas.height !== sh) {
        liveScratchCanvas.width = sw;
        liveScratchCanvas.height = sh;
      }
      var sCtx = liveScratchCanvas.getContext('2d', { willReadFrequently: true });
      sCtx.drawImage(vid, visX, visY, visW, visH, 0, 0, sw, sh);
      var frameData = sCtx.getImageData(0, 0, sw, sh).data;
      var worker = ensureLiveScannerWorker();
      if (worker) {
        try {
          liveWorkerBusy = true;
          var seq = ++liveWorkerSeq;
          var vpSnap = { x: visX, y: visY, w: visW, h: visH, vw: vw, vh: vh };
          var bufCopy = frameData.buffer;
          worker.postMessage({ type: 'step', buffer: bufCopy, sw: sw, sh: sh, now: now, seq: seq, camSeq: liveCamSeq, vp: vpSnap }, [bufCopy]);
        } catch (_) {
          liveWorkerBusy = false;
          liveWorkerFailed = true;
          disposeLiveWorker();
          var trFallback = liveTracker.step(frameData, sw, sh, now);
          applyLiveTrackerResult(trFallback, liveLastViewport);
        }
      } else {
        var trRes = liveTracker.step(frameData, sw, sh, now);
        applyLiveTrackerResult(trRes, liveLastViewport);
      }
    }

    ctx.clearRect(0, 0, dispW, dispH);
    var drawQuad = liveDisplayQuad;

    if (drawQuad) {
      var isSteady = liveStableFrames >= 6;
      ctx.beginPath();
      drawQuad.forEach(function (pt, idx) {
        var px = pt.x * dispW;
        var py = pt.y * dispH;
        if (idx === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      });
      ctx.closePath();
      ctx.fillStyle = isSteady ? 'rgba(166, 217, 87, 0.22)' : 'rgba(166, 217, 87, 0.14)';
      ctx.fill();
      ctx.strokeStyle = '#A6D957';
      ctx.lineWidth = isSteady ? 3.2 : 2.6;
      ctx.stroke();
      drawQuad.forEach(function (pt) {
        var px = pt.x * dispW;
        var py = pt.y * dispH;
        ctx.beginPath();
        ctx.arc(px, py, isSteady ? 6.5 : 5.5, 0, Math.PI * 2);
        ctx.fillStyle = '#FFFFFF';
        ctx.fill();
        ctx.lineWidth = 2.5;
        ctx.strokeStyle = '#A6D957';
        ctx.stroke();
      });
      if (st) {
        st.textContent = isSteady ? 'Steady · tap shutter' : 'Document detected';
        st.classList.add('is-locked');
        st.classList.toggle('is-steady', isSteady);
      }
    } else {
      var m = Math.round(Math.min(dispW, dispH) * 0.08);
      var c = 28;
      ctx.strokeStyle = 'rgba(255, 255, 255, 0.72)';
      ctx.lineWidth = 2.8;
      [
        [[m, m + c], [m, m], [m + c, m]],
        [[dispW - m - c, m], [dispW - m, m], [dispW - m, m + c]],
        [[m, dispH - m - c], [m, dispH - m], [m + c, dispH - m]],
        [[dispW - m - c, dispH - m], [dispW - m, dispH - m], [dispW - m, dispH - m - c]]
      ].forEach(function (pts) {
        ctx.beginPath();
        ctx.moveTo(pts[0][0], pts[0][1]);
        ctx.lineTo(pts[1][0], pts[1][1]);
        ctx.lineTo(pts[2][0], pts[2][1]);
        ctx.stroke();
      });
      if (st) {
        st.textContent = 'Align document in frame';
        st.classList.remove('is-locked', 'is-steady');
      }
    }
  }

  async function captureLiveFrame() {
    var vid = $('dsLiveVideo');
    if (isLiveCapturing || !vid || !vid.videoWidth || !vid.videoHeight) return;
    if (pages.length >= MAX_PAGES) {
      toast('Maximum ' + MAX_PAGES + ' pages');
      return;
    }

    // Immediate t=0ms feedback BEFORE any full-resolution encoding work
    isLiveCapturing = true;
    livePausedForCapture = true;
    setLiveShutterBusy(true);
    triggerLiveShutterFlash();
    try { if (navigator.vibrate) navigator.vibrate(18); } catch (_) {}

    var vw = vid.videoWidth;
    var vh = vid.videoHeight;
    var vp = liveLastViewport;
    var sx = 0, sy = 0, sw = vw, sh = vh;
    var useViewportQuad = false;
    if (vp && vp.vw === vw && vp.vh === vh && vp.w >= 64 && vp.h >= 64) {
      sx = Math.max(0, Math.round(vp.x));
      sy = Math.max(0, Math.round(vp.y));
      sw = Math.max(1, Math.min(vw - sx, Math.round(vp.w)));
      sh = Math.max(1, Math.min(vh - sy, Math.round(vp.h)));
      useViewportQuad = true;
    }

    var quadSnap = null;
    if (useViewportQuad && liveDisplayQuad) {
      quadSnap = liveDisplayQuad.map(function (p) { return { x: p.x, y: p.y }; });
    } else if (liveDetectedQuad) {
      quadSnap = liveDetectedQuad.map(function (p) { return { x: p.x, y: p.y }; });
    }

    var thumbUrl = '';
    try {
      thumbUrl = makeLiveThumbFromSource(vid, sx, sy, sw, sh);
    } catch (_) {}
    var optimisticCount = pages.length + 1;
    updateLiveCount(optimisticCount, thumbUrl, true);
    toast('Captured page ' + optimisticCount);

    var work = (async function () {
      var objUrl = null;
      var bitmap = null;
      try {
        // Yield 1 frame so flash, button busy ring, haptic & mini thumbnail paint instantaneously
        await yieldToPaint();
        if (!vid || !vid.videoWidth || pages.length >= MAX_PAGES) return;

        if (!liveCaptureCanvas) liveCaptureCanvas = document.createElement('canvas');
        if (liveCaptureCanvas.width !== sw || liveCaptureCanvas.height !== sh) {
          liveCaptureCanvas.width = sw;
          liveCaptureCanvas.height = sh;
        }
        var cCtx = liveCaptureCanvas.getContext('2d');
        cCtx.drawImage(vid, sx, sy, sw, sh, 0, 0, sw, sh);

        if (!thumbUrl) {
          try { thumbUrl = makeLiveThumbFromSource(liveCaptureCanvas, 0, 0, sw, sh); } catch (_) {}
        }

        // Start JPEG encode and zero-decode ImageBitmap snapshot concurrently (skips JPEG re-decode!)
        var blobPromise = new Promise(function (resolve) {
          liveCaptureCanvas.toBlob(resolve, 'image/jpeg', 0.90);
        });
        if (typeof createImageBitmap === 'function') {
          try {
            bitmap = await createImageBitmap(liveCaptureCanvas);
          } catch (_) {
            bitmap = null;
          }
        }
        var blob = await blobPromise;
        if (!blob) {
          if (bitmap && typeof bitmap.close === 'function') { try { bitmap.close(); } catch (_) {} }
          updateLiveCount();
          toast('Failed to capture frame');
          return;
        }

        var imgObj = bitmap;
        if (!imgObj) {
          objUrl = URL.createObjectURL(blob);
          imgObj = await loadImageElementFromUrl(objUrl);
        }

        var finalQuad = quadSnap ? quadSnap : fullQuad();
        pages.push({
          id: 'pg_' + (pageSeq++),
          file: blob,
          name: 'Scan_' + Date.now() + '.jpg',
          objUrl: objUrl,
          img: imgObj,
          width: imgObj.naturalWidth || imgObj.width || sw,
          height: imgObj.naturalHeight || imgObj.height || sh,
          thumbUrl: thumbUrl || makeThumbDataUrl(imgObj),
          quad: finalQuad,
          rotation: 0,
          filter: state.defaultFilter || 'magic',
          brightness: 0,
          contrast: 0,
          sharpness: 0
        });
        activePageIdx = pages.length - 1;
        updateLiveCount(pages.length, pages[pages.length - 1].thumbUrl, false);
      } catch (_) {
        if (objUrl) { try { URL.revokeObjectURL(objUrl); } catch (__) {} }
        if (bitmap && typeof bitmap.close === 'function') { try { bitmap.close(); } catch (__) {} }
        updateLiveCount();
        toast('Failed to capture frame');
      } finally {
        isLiveCapturing = false;
        livePausedForCapture = false;
        liveCapturePromise = null;
        liveLastDetectTs = 0;
        setLiveShutterBusy(false);
      }
    })();

    liveCapturePromise = work;
    await work;
  }

  async function finishLiveCaptureToEditor() {
    if (liveCapturePromise) {
      try { await liveCapturePromise; } catch (_) {}
    }
    stopLiveCamera();
    if (pages.length) setPage('editor');
  }

  // ===================== PERSPECTIVE & HALO-FREE FILTER PREVIEW =====================
  function solveLinear8(A, b) {
    var n = 8;
    var aug = [];
    for (var i = 0; i < n; i++) aug.push(A[i].slice().concat([b[i]]));
    for (var col = 0; col < n; col++) {
      var piv = col;
      for (var r = col + 1; r < n; r++) {
        if (Math.abs(aug[r][col]) > Math.abs(aug[piv][col])) piv = r;
      }
      if (Math.abs(aug[piv][col]) < 1e-12) return null;
      if (piv !== col) { var tmp = aug[col]; aug[col] = aug[piv]; aug[piv] = tmp; }
      var div = aug[col][col];
      for (var j = col; j <= n; j++) aug[col][j] /= div;
      for (var r2 = 0; r2 < n; r2++) {
        if (r2 === col) continue;
        var f = aug[r2][col];
        for (var j2 = col; j2 <= n; j2++) aug[r2][j2] -= f * aug[col][j2];
      }
    }
    return aug.map(function (row) { return row[n]; });
  }

  function renderWarpedCanvas(page, maxDim) {
    var dispSrc = getPageDisplaySource(page);
    var srcW = page.dispW || page.width;
    var srcH = page.dispH || page.height;
    var cap = Math.min(maxDim, Math.max(srcW, srcH));
    var sScale = cap / Math.max(srcW, srcH, 1);
    var workSrc = document.createElement('canvas');
    workSrc.width = Math.max(1, Math.round(srcW * sScale));
    workSrc.height = Math.max(1, Math.round(srcH * sScale));
    var wsCtx = workSrc.getContext('2d', { willReadFrequently: true });
    wsCtx.drawImage(dispSrc, 0, 0, workSrc.width, workSrc.height);

    var q = page.quad || fullQuad();
    var isFull = Math.abs(q[0].x) < 0.01 && Math.abs(q[0].y) < 0.01 &&
      Math.abs(q[1].x - 1) < 0.01 && Math.abs(q[1].y) < 0.01 &&
      Math.abs(q[2].x - 1) < 0.01 && Math.abs(q[2].y - 1) < 0.01 &&
      Math.abs(q[3].x) < 0.01 && Math.abs(q[3].y - 1) < 0.01;

    var warped = workSrc;
    if (!isFull) {
      var pts = q.map(function (p) { return [p.x * workSrc.width, p.y * workSrc.height]; });
      var dist = function (a, b) { return Math.hypot(a[0] - b[0], a[1] - b[1]); };
      var outW = Math.max(48, Math.round(Math.max(dist(pts[0], pts[1]), dist(pts[3], pts[2]))));
      var outH = Math.max(48, Math.round(Math.max(dist(pts[0], pts[3]), dist(pts[1], pts[2]))));
      var dst = [[0, 0], [outW, 0], [outW, outH], [0, outH]];
      var A = [], b = [];
      for (var k = 0; k < 4; k++) {
        var dx = dst[k][0], dy = dst[k][1], sx = pts[k][0], sy = pts[k][1];
        A.push([dx, dy, 1, 0, 0, 0, -sx * dx, -sx * dy]); b.push(sx);
        A.push([0, 0, 0, dx, dy, 1, -sy * dx, -sy * dy]); b.push(sy);
      }
      var h = solveLinear8(A, b);
      if (h) {
        warped = document.createElement('canvas');
        warped.width = outW;
        warped.height = outH;
        var wCtx = warped.getContext('2d');
        var srcImg = wsCtx.getImageData(0, 0, workSrc.width, workSrc.height);
        var dstImg = wCtx.createImageData(outW, outH);
        var sD = srcImg.data, dD = dstImg.data, sw = workSrc.width, sh = workSrc.height;
        for (var y = 0; y < outH; y++) {
          for (var x = 0; x < outW; x++) {
            var den = h[6] * x + h[7] * y + 1;
            var ux = Math.round((h[0] * x + h[1] * y + h[2]) / den);
            var uy = Math.round((h[3] * x + h[4] * y + h[5]) / den);
            if (ux < 0) ux = 0; else if (ux >= sw) ux = sw - 1;
            if (uy < 0) uy = 0; else if (uy >= sh) uy = sh - 1;
            var si = (uy * sw + ux) * 4;
            var di = (y * outW + x) * 4;
            dD[di] = sD[si]; dD[di + 1] = sD[si + 1]; dD[di + 2] = sD[si + 2]; dD[di + 3] = 255;
          }
        }
        wCtx.putImageData(dstImg, 0, 0);
      }
    }
    return warped;
  }

  function buildIlluminationMap(d, w, h, gw) {
    var gh = Math.max(10, Math.round(gw * (h / Math.max(1, w))));
    var cellW = w / gw, cellH = h / gh;
    var gridR = new Float32Array(gw * gh), gridG = new Float32Array(gw * gh), gridB = new Float32Array(gw * gh);
    for (var gy = 0; gy < gh; gy++) {
      var y0 = Math.floor(gy * cellH), y1 = Math.min(h, Math.ceil((gy + 1) * cellH));
      for (var gx = 0; gx < gw; gx++) {
        var x0 = Math.floor(gx * cellW), x1 = Math.min(w, Math.ceil((gx + 1) * cellW));
        var step = Math.max(1, Math.floor(Math.min(x1 - x0, y1 - y0) / 8));
        var bestLum = -1, br = 245, bgc = 245, bb = 245;
        for (var py = y0; py < y1; py += step) {
          var rowOff = py * w * 4;
          for (var px = x0; px < x1; px += step) {
            var pi = rowOff + px * 4;
            var lumP = 0.299 * d[pi] + 0.587 * d[pi + 1] + 0.114 * d[pi + 2];
            if (lumP > bestLum) { bestLum = lumP; br = d[pi]; bgc = d[pi + 1]; bb = d[pi + 2]; }
          }
        }
        var gi2 = gy * gw + gx;
        gridR[gi2] = br; gridG[gi2] = bgc; gridB[gi2] = bb;
      }
    }
    var sR = new Float32Array(gw * gh), sG = new Float32Array(gw * gh), sB = new Float32Array(gw * gh);
    for (var sy2 = 0; sy2 < gh; sy2++) {
      for (var sx2 = 0; sx2 < gw; sx2++) {
        var accR = 0, accG = 0, accB = 0, cnt = 0;
        for (var oy = -1; oy <= 1; oy++) {
          var yy = sy2 + oy;
          if (yy < 0 || yy >= gh) continue;
          for (var ox = -1; ox <= 1; ox++) {
            var xx = sx2 + ox;
            if (xx < 0 || xx >= gw) continue;
            var ni = yy * gw + xx;
            accR += gridR[ni]; accG += gridG[ni]; accB += gridB[ni]; cnt++;
          }
        }
        var oi2 = sy2 * gw + sx2;
        sR[oi2] = accR / cnt; sG[oi2] = accG / cnt; sB[oi2] = accB / cnt;
      }
    }
    var maxGrid = new Float32Array(gw * gh);
    for (var mi = 0; mi < gw * gh; mi++) maxGrid[mi] = 0.299 * sR[mi] + 0.587 * sG[mi] + 0.114 * sB[mi];
    var sortedLum = Array.prototype.slice.call(maxGrid).sort(function (a, b) { return a - b; });
    var p75 = sortedLum[Math.floor(sortedLum.length * 0.75)] || 220;
    var floorBg = Math.max(85, p75 * 0.55);

    var bgCv = document.createElement('canvas');
    bgCv.width = gw; bgCv.height = gh;
    var bgCtx = bgCv.getContext('2d');
    var bgSmall = bgCtx.createImageData(gw, gh);
    for (var bi2 = 0; bi2 < gw * gh; bi2++) {
      bgSmall.data[bi2 * 4] = Math.max(floorBg, sR[bi2]);
      bgSmall.data[bi2 * 4 + 1] = Math.max(floorBg, sG[bi2]);
      bgSmall.data[bi2 * 4 + 2] = Math.max(floorBg, sB[bi2]);
      bgSmall.data[bi2 * 4 + 3] = 255;
    }
    bgCtx.putImageData(bgSmall, 0, 0);
    var up = document.createElement('canvas');
    up.width = w; up.height = h;
    var uCtx = up.getContext('2d');
    uCtx.imageSmoothingEnabled = true;
    uCtx.imageSmoothingQuality = 'high';
    uCtx.drawImage(bgCv, 0, 0, w, h);
    return { bg: uCtx.getImageData(0, 0, w, h).data, floorBg: floorBg };
  }

  function applyUnsharpMask(d, w, h, amt) {
    var copy = new Uint8ClampedArray(d);
    for (var sy = 1; sy < h - 1; sy++) {
      var row = sy * w * 4;
      for (var sx = 1; sx < w - 1; sx++) {
        var si = row + sx * 4;
        for (var sc = 0; sc < 3; sc++) {
          var lap = 5 * copy[si + sc] - copy[si - 4 + sc] - copy[si + 4 + sc] - copy[si - w * 4 + sc] - copy[si + w * 4 + sc];
          var outV = copy[si + sc] + (lap - copy[si + sc]) * amt;
          d[si + sc] = outV < 0 ? 0 : (outV > 255 ? 255 : outV);
        }
      }
    }
  }

  function applyFilterToCanvas(cv, page) {
    var mode = page.filter || 'original';
    var bri = (Number(page.brightness) || 0) / 100;
    var con = (Number(page.contrast) || 0) / 100;
    var shp = (Number(page.sharpness) || 0) / 100;
    if (mode === 'original' && Math.abs(bri) < 0.01 && Math.abs(con) < 0.01 && Math.abs(shp) < 0.01) return cv;

    var ctx = cv.getContext('2d', { willReadFrequently: true });
    var w = cv.width, h = cv.height;
    var imgData = ctx.getImageData(0, 0, w, h);
    var d = imgData.data;
    var n = w * h;

    if (mode === 'magic' || mode === 'document' || mode === 'bw') {
      var illum = buildIlluminationMap(d, w, h, 16);
      var bg = illum.bg;
      var floorBg = illum.floorBg;

      if (mode === 'magic') {
        for (var i = 0; i < n * 4; i += 4) {
          var bR = bg[i], bG = bg[i + 1], bB = bg[i + 2];
          var bLum = 0.299 * bR + 0.587 * bG + 0.114 * bB;
          var refR = Math.max(floorBg, 0.72 * bR + 0.28 * bLum);
          var refG = Math.max(floorBg, 0.72 * bG + 0.28 * bLum);
          var refB = Math.max(floorBg, 0.72 * bB + 0.28 * bLum);
          var r = Math.min(255, (d[i] * 255) / refR);
          var g = Math.min(255, (d[i + 1] * 255) / refG);
          var b = Math.min(255, (d[i + 2] * 255) / refB);

          var lum = 0.299 * r + 0.587 * g + 0.114 * b;
          var maxC = r > g ? (r > b ? r : b) : (g > b ? g : b);
          var minC = r < g ? (r < b ? r : b) : (g < b ? g : b);
          var sat = maxC - minC;

          var t = (lum - 20) / (236 - 20);
          if (t < 0) t = 0; else if (t > 1) t = 1;
          var lum2 = 255 * ((t * t * (3 - 2 * t)) * 0.35 + t * 0.65);

          var satBoost = sat > 18 ? 1.24 : 1.0;
          var rr = lum2 + (r - lum) * satBoost;
          var gg = lum2 + (g - lum) * satBoost;
          var bb = lum2 + (b - lum) * satBoost;

          if (lum > 218 && sat < 34) {
            var wBlend = (lum - 218) / 22;
            if (wBlend > 1) wBlend = 1;
            var sBlend = (34 - sat) / 20;
            if (sBlend > 1) sBlend = 1;
            var wb = wBlend * sBlend;
            rr += (255 - rr) * wb;
            gg += (255 - gg) * wb;
            bb += (255 - bb) * wb;
          }
          d[i] = rr < 0 ? 0 : (rr > 255 ? 255 : rr);
          d[i + 1] = gg < 0 ? 0 : (gg > 255 ? 255 : gg);
          d[i + 2] = bb < 0 ? 0 : (bb > 255 ? 255 : bb);
        }
        applyUnsharpMask(d, w, h, 0.25);
      } else if (mode === 'document') {
        for (var di = 0; di < n * 4; di += 4) {
          var lSrc = 0.299 * d[di] + 0.587 * d[di + 1] + 0.114 * d[di + 2];
          var lBg = Math.max(floorBg, 0.299 * bg[di] + 0.587 * bg[di + 1] + 0.114 * bg[di + 2]);
          var v = Math.min(255, (lSrc * 252) / lBg);
          v = v > 232 ? 255 : Math.max(0, (v - 128) * 1.18 + 128);
          d[di] = d[di + 1] = d[di + 2] = v;
        }
      } else {
        // Crisp adaptive soft-threshold B&W: illumination-normalized + mild unsharp + histogram white/black ramp
        var normBuf = new Uint8ClampedArray(n);
        for (var bi = 0; bi < n; bi++) {
          var off = bi * 4;
          var pxL = 0.299 * d[off] + 0.587 * d[off + 1] + 0.114 * d[off + 2];
          var bgL = Math.max(floorBg, 0.299 * bg[off] + 0.587 * bg[off + 1] + 0.114 * bg[off + 2]);
          var nv2 = (pxL * 255) / bgL;
          normBuf[bi] = nv2 < 0 ? 0 : (nv2 > 255 ? 255 : nv2);
        }
        // Mild unsharp enhancement on normalized luminance so thin text strokes stay legible
        var hist = new Int32Array(256);
        var sharpNorm = new Uint8ClampedArray(n);
        for (var by = 0; by < h; by++) {
          var rowB = by * w;
          var isBorderY = (by === 0 || by === h - 1);
          for (var bx = 0; bx < w; bx++) {
            var idxB = rowB + bx;
            var cvVal = normBuf[idxB];
            if (!isBorderY && bx > 0 && bx < w - 1) {
              var lapB = 5 * cvVal - normBuf[idxB - 1] - normBuf[idxB + 1] - normBuf[idxB - w] - normBuf[idxB + w];
              var sVal = cvVal + (lapB - cvVal) * 0.28;
              cvVal = sVal < 0 ? 0 : (sVal > 255 ? 255 : Math.round(sVal));
            }
            sharpNorm[idxB] = cvVal;
            hist[cvVal]++;
          }
        }
        var target85 = Math.floor(n * 0.85);
        var accH = 0, p85 = 240;
        for (var hi = 0; hi < 256; hi++) {
          accH += hist[hi];
          if (accH >= target85) { p85 = hi; break; }
        }
        var whitePt = Math.min(230, Math.max(185, p85 * 0.91));
        var blackPt = Math.max(50, whitePt - 82);
        var invSpan = 1 / Math.max(1, whitePt - blackPt);
        for (var wi = 0; wi < n; wi++) {
          var lv = sharpNorm[wi];
          var bwv;
          if (lv <= blackPt) bwv = 0;
          else if (lv >= whitePt) bwv = 255;
          else {
            var tr = (lv - blackPt) * invSpan;
            bwv = Math.round(Math.pow(tr, 1.15) * 255);
          }
          var o4 = wi * 4;
          d[o4] = d[o4 + 1] = d[o4 + 2] = bwv;
        }
      }
    } else if (mode === 'grayscale') {
      for (var gi = 0; gi < n * 4; gi += 4) {
        var gl = 0.299 * d[gi] + 0.587 * d[gi + 1] + 0.114 * d[gi + 2];
        d[gi] = d[gi + 1] = d[gi + 2] = gl;
      }
    }

    if (Math.abs(bri) > 0.01 || Math.abs(con) > 0.01) {
      var briMul = 1 + bri * 0.65, conMul = 1 + con * 0.75;
      for (var ti = 0; ti < n * 4; ti += 4) {
        for (var ch = 0; ch < 3; ch++) {
          var nv = (d[ti + ch] * briMul - 128) * conMul + 128;
          d[ti + ch] = nv < 0 ? 0 : (nv > 255 ? 255 : nv);
        }
      }
    }

    if (shp > 0.05) {
      applyUnsharpMask(d, w, h, shp * 0.85 * 0.35);
    }
    ctx.putImageData(imgData, 0, 0);
    return cv;
  }

  // ===================== EDITOR RENDERING =====================
  function renderFilmstrip() {
    var box = $('dsFilmstrip');
    if (!box) return;
    var html = pages.map(function (p, i) {
      return '<button type="button" class="ds-thumb-btn' + (i === activePageIdx ? ' is-active' : '') + '" data-ds-page="' + i + '" aria-label="Page ' + (i + 1) + '">' +
        '<img src="' + p.thumbUrl + '" alt="Page ' + (i + 1) + '" />' +
        '<span class="ds-thumb-num">' + (i + 1) + '</span>' +
      '</button>';
    }).join('');
    if (pages.length < MAX_PAGES) {
      html += '<button type="button" class="ds-thumb-add" id="btnDsAddPage" aria-label="Add page" aria-expanded="' + (addMenuOpen ? 'true' : 'false') + '">+</button>';
    }
    box.innerHTML = html;
    if ($('dsPagesMeta')) $('dsPagesMeta').textContent = pages.length + ' / ' + MAX_PAGES + ' max';
  }

  function updateCropHandlesDom() {
    var page = pages[activePageIdx];
    var showCrop = editorTab === 'crop' && Boolean(page);
    var svg = $('dsCropSvg'), poly = $('dsCropPoly');
    var handles = rootEl.querySelectorAll('[data-ds-corner]');
    if (!showCrop || !canvasDisplayMetrics) {
      if (svg) svg.style.display = 'none';
      handles.forEach(function (h) { h.hidden = true; });
      return;
    }
    var m = canvasDisplayMetrics;
    svg.style.display = 'block';
    svg.setAttribute('viewBox', '0 0 ' + m.w + ' ' + m.h);
    var q = page.quad || fullQuad();
    var polyPts = [];
    for (var i = 0; i < 4; i++) {
      var px = q[i].x * m.w, py = q[i].y * m.h;
      polyPts.push(px.toFixed(1) + ',' + py.toFixed(1));
      var h = handles[i];
      if (h) { h.hidden = false; h.style.left = px.toFixed(1) + 'px'; h.style.top = py.toFixed(1) + 'px'; }
    }
    if (poly) poly.setAttribute('points', polyPts.join(' '));
  }

  function renderEditor() {
    var page = pages[activePageIdx];
    if (!page) { setPage('home'); return; }
    $('dsPageCounter').textContent = (activePageIdx + 1) + ' / ' + pages.length;
    var tabBar = $('dsEditorTabBar');
    if (tabBar) {
      tabBar.classList.remove('pos-0', 'pos-1');
      tabBar.classList.add(editorTab === 'filter' ? 'pos-1' : 'pos-0');
    }
    $('btnDsTabCrop').classList.toggle('is-active', editorTab === 'crop');
    $('btnDsTabFilter').classList.toggle('is-active', editorTab === 'filter');
    $('dsCropTools').hidden = editorTab !== 'crop';
    $('dsFilterTools').hidden = editorTab !== 'filter';
    $('btnDsMoveLeft').disabled = activePageIdx <= 0;
    $('btnDsMoveRight').disabled = activePageIdx >= pages.length - 1;

    var stage = $('dsEditorStage'), cv = $('dsEditorCanvas');
    var maxW = Math.max(160, (stage.clientWidth || 340) - 52);
    var maxH = Math.max(160, (stage.clientHeight || 380) - 48);

    if (editorTab === 'crop') {
      var dispSrc = getPageDisplaySource(page);
      var dw0 = page.dispW || page.width;
      var dh0 = page.dispH || page.height;
      var s = Math.min(maxW / dw0, maxH / dh0, 1.5);
      var dw = Math.max(40, Math.round(dw0 * s)), dh = Math.max(40, Math.round(dh0 * s));
      cv.width = dw; cv.height = dh; cv.style.width = dw + 'px'; cv.style.height = dh + 'px';
      cv.getContext('2d').drawImage(dispSrc, 0, 0, dw, dh);
      canvasDisplayMetrics = { w: dw, h: dh };
    } else {
      var rendered = renderWarpedCanvas(page, Math.min(PREVIEW_MAX_DIM, 960));
      applyFilterToCanvas(rendered, page);
      var fs = Math.min(maxW / rendered.width, maxH / rendered.height, 1.5);
      var fw = Math.max(40, Math.round(rendered.width * fs)), fh = Math.max(40, Math.round(rendered.height * fs));
      cv.width = rendered.width; cv.height = rendered.height; cv.style.width = fw + 'px'; cv.style.height = fh + 'px';
      cv.getContext('2d').drawImage(rendered, 0, 0);
      canvasDisplayMetrics = null;
      rootEl.querySelectorAll('[data-ds-filter]').forEach(function (btn) {
        btn.classList.toggle('is-active', btn.dataset.dsFilter === (page.filter || 'original'));
      });
      $('dsRngBri').value = String(page.brightness || 0); $('dsValBri').textContent = String(page.brightness || 0);
      $('dsRngCon').value = String(page.contrast || 0); $('dsValCon').textContent = String(page.contrast || 0);
      $('dsRngShp').value = String(page.sharpness || 0); $('dsValShp').textContent = String(page.sharpness || 0);
    }
    updateCropHandlesDom();
    renderFilmstrip();
  }

  function showLoupe(page, nx, ny, clientX, clientY) {
    var loupe = $('dsLoupe'), lcv = $('dsLoupeCanvas'), stage = $('dsEditorStage');
    if (!loupe || !lcv || !stage) return;
    var sr = stage.getBoundingClientRect();
    loupe.style.left = Math.max(6, Math.min(sr.width - 110, clientX - sr.left - 52)) + 'px';
    loupe.style.top = Math.max(6, clientY - sr.top - 130) + 'px';
    loupe.hidden = false;
    var ctx = lcv.getContext('2d');
    ctx.clearRect(0, 0, 104, 104);
    var dispSrc = getPageDisplaySource(page);
    var dw = page.dispW || page.width;
    var dh = page.dispH || page.height;
    var srcSize = Math.max(40, Math.min(dw, dh) * 0.14);
    ctx.drawImage(dispSrc, nx * dw - srcSize / 2, ny * dh - srcSize / 2, srcSize, srcSize, 0, 0, 104, 104);
  }

  function hideLoupe() {
    var loupe = $('dsLoupe');
    if (loupe) loupe.hidden = true;
  }

  // ===================== EXPORT, SETTINGS & PICKER =====================
  function syncExportUi() {
    if (!rootEl) return;
    setSegBarPos($('dsSegFormat'), state.format);
    setSegBarPos($('dsSegPageSize'), state.pageSize);
    setSegBarPos($('dsSegQuality'), state.quality);
    setSegBarPos($('dsSegSaveMode'), state.saveMode);
    setSegBarPos($('dsSegOcrLang'), state.ocrLang);
    $('dsPageSizeWrap').hidden = state.format !== 'pdf';
    $('dsExportPageCount').textContent = pages.length + (pages.length === 1 ? ' page' : ' pages');
    var ocrBtn = $('btnDsOcrToggle');
    ocrBtn.classList.toggle('is-on', Boolean(state.ocrEnabled));
    ocrBtn.setAttribute('aria-checked', state.ocrEnabled ? 'true' : 'false');
    ocrBtn.textContent = state.ocrEnabled ? 'On' : 'Off';
    $('dsOcrLangPanel').classList.toggle('open', Boolean(state.ocrEnabled));
    $('dsOcrHint').textContent = state.ocrInstalling
      ? 'Installing OCR engine (ID + EN) on server...'
      : (state.ocrAvailable
          ? 'Optional server-side Searchable PDF & copyable text'
          : (canCallBackend()
              ? (state.ocrCanAutoInstall
                  ? 'Will auto-install OCR engine (ID + EN) on server when enabled'
                  : 'OCR engine not installed on this server')
              : 'Requires backend server with Tesseract'));
    var sum = [];
    if (state.saveMode === 'server' || state.saveMode === 'both') sum.push('Server: /' + String(state.serverFolder || 'Scans').replace(/^\/+/, ''));
    if (state.saveMode === 'local' || state.saveMode === 'both') sum.push('Local: ' + getLocalPathDisplay());
    $('dsExportPathSummary').textContent = sum.join(' \u00B7 ');
  }

  function syncSettingsUi() {
    $('dsSetServerPath').textContent = '/' + String(state.serverFolder || 'Scans').replace(/^\/+/, '');
    $('dsSetLocalPath').textContent = getLocalPathDisplay();
    var isDesk = isDesktopNativeSaveAvailable();
    var isAnd = isAndroidNativeSaveAvailable();
    $('dsSetLocalBadge').textContent = isDesk ? 'Windows' : (isAnd ? 'Android' : 'Web');
    $('dsSetLocalHint').textContent = isDesk
      ? 'Files save directly to this Windows folder per account and PC.'
      : (isAnd
          ? 'Files save directly to this folder on this Android device.'
          : 'Web and iPadOS browsers save via Share Sheet / Downloads automatically.');
    $('btnDsPickLocalPath').hidden = !(isDesk || isAnd);
    $('btnDsOpenLocalDir').hidden = !isDesk;
  }

  function bytesToBase64(uint8) {
    var bin = '', chunk = 0x8000;
    for (var i = 0; i < uint8.length; i += chunk) bin += String.fromCharCode.apply(null, uint8.subarray(i, i + chunk));
    return btoa(bin);
  }

  function base64ToBlob(b64, mime) {
    var bin = atob(b64), out = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return new Blob([out], { type: mime || 'application/octet-stream' });
  }

  function buildClientPdfFromJpegs(jpegItems) {
    var chunks = [], offsets = [0], pos = 0;
    var pushStr = function (s) {
      var u = new Uint8Array(s.length);
      for (var i = 0; i < s.length; i++) u[i] = s.charCodeAt(i) & 0xff;
      chunks.push(u); pos += u.length;
    };
    pushStr('%PDF-1.4\n%\xE2\xE3\xCF\xD3\n');
    var n = jpegItems.length, kidRefs = [];
    for (var i = 0; i < n; i++) kidRefs.push((3 + i * 3) + ' 0 R');
    offsets.push(pos); pushStr('1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n');
    offsets.push(pos); pushStr('2 0 obj\n<< /Type /Pages /Kids [' + kidRefs.join(' ') + '] /Count ' + n + ' >>\nendobj\n');
    for (var p = 0; p < n; p++) {
      var it = jpegItems[p], pageObj = 3 + p * 3, imgObj = pageObj + 1, cntObj = pageObj + 2;
      var pw = 595, ph = Math.round(595 * (it.height / Math.max(1, it.width)));
      if (state.pageSize === 'a4') { pw = it.width > it.height ? 842 : 595; ph = it.width > it.height ? 595 : 842; }
      else if (state.pageSize === 'letter') { pw = it.width > it.height ? 792 : 612; ph = it.width > it.height ? 612 : 792; }
      var scale = Math.min(pw / it.width, ph / it.height);
      var dw = Math.round(it.width * scale), dh = Math.round(it.height * scale);
      var ox = Math.round((pw - dw) / 2), oy = Math.round((ph - dh) / 2);
      offsets.push(pos); pushStr(pageObj + ' 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ' + pw + ' ' + ph + '] /Resources << /XObject << /Im0 ' + imgObj + ' 0 R >> >> /Contents ' + cntObj + ' 0 R >>\nendobj\n');
      offsets.push(pos); pushStr(imgObj + ' 0 obj\n<< /Type /XObject /Subtype /Image /Width ' + it.width + ' /Height ' + it.height + ' /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length ' + it.bytes.length + ' >>\nstream\n');
      chunks.push(it.bytes); pos += it.bytes.length;
      pushStr('\nendstream\nendobj\n');
      var cmd = 'q ' + dw + ' 0 0 ' + dh + ' ' + ox + ' ' + oy + ' cm /Im0 Do Q';
      offsets.push(pos); pushStr(cntObj + ' 0 obj\n<< /Length ' + cmd.length + ' >>\nstream\n' + cmd + '\nendstream\nendobj\n');
    }
    var xrefPos = pos;
    pushStr('xref\n0 ' + offsets.length + '\n0000000000 65535 f \n');
    for (var oi = 1; oi < offsets.length; oi++) pushStr(String(offsets[oi]).padStart(10, '0') + ' 00000 n \n');
    pushStr('trailer\n<< /Size ' + offsets.length + ' /Root 1 0 R >>\nstartxref\n' + xrefPos + '\n%%EOF');
    return new Blob(chunks, { type: 'application/pdf' });
  }

  async function saveFilesLocally(downloadFiles) {
    var savedPaths = [];
    for (var i = 0; i < downloadFiles.length; i++) {
      var df = downloadFiles[i];
      if (isDesktopNativeSaveAvailable()) {
        try {
          var dr = await window.MyServerDesktopBridge.saveLocalBase64File(state.localFolder, df.name, df.base64);
          if (dr && dr.ok) savedPaths.push(dr.path || df.name);
          else savedPaths.push(df.name + ' (failed)');
        } catch (_) {
          savedPaths.push(df.name + ' (failed)');
        }
      } else if (isAndroidNativeSaveAvailable()) {
        var r = window.MyServerAndroidBridge.localFiles.saveBase64File(state.localFolder, df.name, df.base64);
        if (r && r.ok) savedPaths.push(r.path || df.name);
        else savedPaths.push(df.name + ' (failed)');
      } else {
        var blob = base64ToBlob(df.base64, df.mime);
        var url = URL.createObjectURL(blob);
        var a = document.createElement('a');
        a.href = url; a.download = df.name;
        document.body.appendChild(a); a.click(); a.remove();
        setTimeout(function (u) { URL.revokeObjectURL(u); }, 4000, url);
        savedPaths.push(df.name);
      }
    }
    return savedPaths;
  }

  async function runExport() {
    if (isExporting || !pages.length) return;
    isExporting = true;
    var btn = $('btnDsConfirmExport');
    if (btn) { btn.disabled = true; btn.textContent = state.ocrEnabled ? 'Scanning & OCR...' : 'Saving...'; }

    var filename = ($('dsFilenameInput').value || '').trim() || defaultDocName();
    var useServer = canCallBackend() && (state.saveMode !== 'local' || state.ocrEnabled);
    try {
      var result = null;
      if (useServer) {
        var fd = new FormData();
        fd.append('meta_json', JSON.stringify({
          filename: filename,
          format: state.format,
          page_size: state.pageSize,
          quality: state.quality,
          save_mode: state.saveMode,
          server_folder: state.serverFolder,
          ocr_enabled: state.ocrEnabled,
          ocr_lang: state.ocrLang,
          pages: pages.map(function (p) {
            return {
              quad: unrotateQuad(p.quad, p.rotation),
              rotation: p.rotation || 0,
              filter: p.filter || 'original',
              brightness: (Number(p.brightness) || 0) / 100,
              contrast: (Number(p.contrast) || 0) / 100,
              sharpness: (Number(p.sharpness) || 0) / 100
            };
          })
        }));
        for (var i = 0; i < pages.length; i++) fd.append('pages', pages[i].file, pages[i].name || ('page_' + (i + 1) + '.jpg'));
        var res = await authFetch(String(backendOrigin).replace(/\/+$/, '') + '/api/v1/doc-scanner/export', { method: 'POST', body: fd });
        if (res && res.ok) result = await res.json();
        else {
          var errData = res ? await res.json().catch(function () { return null; }) : null;
          throw new Error((errData && errData.detail) || 'Server export failed');
        }
      } else {
        var maxDim = state.quality === 'high' ? 2200 : (state.quality === 'compact' ? 1200 : 1700);
        var q = state.quality === 'high' ? 0.9 : (state.quality === 'compact' ? 0.72 : 0.82);
        var dl = [], total = 0;
        if (state.format === 'pdf') {
          var jpegs = [];
          for (var j = 0; j < pages.length; j++) {
            var cv = renderWarpedCanvas(pages[j], maxDim);
            applyFilterToCanvas(cv, pages[j]);
            var jb = await new Promise(function (r) { cv.toBlob(r, 'image/jpeg', q); });
            jpegs.push({ bytes: new Uint8Array(await jb.arrayBuffer()), width: cv.width, height: cv.height });
          }
          var pdfArr = new Uint8Array(await buildClientPdfFromJpegs(jpegs).arrayBuffer());
          total = pdfArr.length;
          dl.push({ name: filename + '.pdf', mime: 'application/pdf', size: total, base64: bytesToBase64(pdfArr) });
        } else {
          var mime = state.format === 'png' ? 'image/png' : 'image/jpeg';
          var ext = state.format === 'png' ? 'png' : 'jpg';
          for (var k = 0; k < pages.length; k++) {
            var cv2 = renderWarpedCanvas(pages[k], maxDim);
            applyFilterToCanvas(cv2, pages[k]);
            var a2 = new Uint8Array(await (await new Promise(function (r) { cv2.toBlob(r, mime, q); })).arrayBuffer());
            total += a2.length;
            var nm = pages.length > 1 ? (filename + '_' + String(k + 1).padStart(2, '0') + '.' + ext) : (filename + '.' + ext);
            dl.push({ name: nm, mime: mime, size: a2.length, base64: bytesToBase64(a2) });
          }
        }
        result = { status: 'ok', title: filename, format: state.format, page_count: pages.length, save_mode: 'local', saved_server_paths: [], download_files: dl, total_bytes: total, ocr_used: false, ocr_text: '', ocr_note: '' };
      }

      var localSaved = [];
      if (Array.isArray(result.download_files) && result.download_files.length) localSaved = await saveFilesLocally(result.download_files);
      result.saved_local_paths = localSaved;
      lastExportResult = result;
      if (result.history_item) state.history = [result.history_item].concat(state.history.filter(function (x) { return x.id !== result.history_item.id; })).slice(0, 10);
      pushServerPrefs({
        default_save_mode: state.saveMode,
        default_format: state.format,
        default_page_size: state.pageSize,
        default_quality: state.quality,
        ocr_enabled: state.ocrEnabled,
        ocr_lang: state.ocrLang
      });
      renderSuccessPage(result);
      setPage('success');
    } catch (err) {
      toast((err && err.message) || 'Failed to save document');
    } finally {
      isExporting = false;
      if (btn) { btn.disabled = false; btn.textContent = 'Save Document'; }
    }
  }

  function renderSuccessPage(res) {
    var html = [];
    html.push('<section class="ds-card">');
    html.push('  <div class="ds-success-hero"><span class="ds-success-badge"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"/></svg></span><div style="min-width:0"><h2 class="ds-card-title">' + esc(res.title || 'Scan') + '</h2><div class="ds-card-meta">' + esc((res.format || 'pdf').toUpperCase()) + ' \u00B7 ' + formatBytes(res.total_bytes || 0) + ' \u00B7 ' + (res.page_count || 1) + ' page(s)</div></div></div>');
    html.push('  <div class="ds-hairline-list">');
    if (res.saved_server_paths && res.saved_server_paths.length) html.push('<div class="ds-row is-stack"><span class="ds-row-lbl">Server Path</span><span class="ds-row-val is-wrap">/' + esc(res.saved_server_paths[0]) + '</span></div>');
    if (res.saved_local_paths && res.saved_local_paths.length) html.push('<div class="ds-row is-stack"><span class="ds-row-lbl">Local Path</span><span class="ds-row-val is-wrap">' + esc(res.saved_local_paths[0]) + '</span></div>');
    if (res.ocr_note) html.push('<div class="ds-row"><span class="ds-switch-sub">' + esc(res.ocr_note) + '</span></div>');
    html.push('  </div>');
    html.push('</section>');
    if (res.ocr_text) {
      html.push('<section class="ds-card"><div class="ds-card-head"><h2 class="ds-card-title">Extracted OCR Text</h2><button type="button" class="ds-pill-btn" id="btnDsCopyOcr">Copy Text</button></div><textarea class="ds-ocr-box allow-text-select" readonly>' + esc(res.ocr_text) + '</textarea></section>');
    }
    $('dsSuccessGrid').innerHTML = html.join('');
    $('btnDsOpenFm').hidden = !(res.saved_server_paths && res.saved_server_paths.length);
    $('btnDsOpenSavedLocal').hidden = !(isDesktopNativeSaveAvailable() && res.saved_local_paths && res.saved_local_paths.length);
    var copyBtn = $('btnDsCopyOcr');
    if (copyBtn) {
      copyBtn.addEventListener('click', function () {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(res.ocr_text || '').then(function () { toast('OCR text copied'); }).catch(function () {});
        }
      });
    }
  }

  async function loadPicker(pathStr) {
    var seq = ++pickerSeq;
    pickerPath = String(pathStr || '').replace(/\\/g, '/');
    if (pickerMode !== 'local') pickerPath = pickerPath.replace(/^\/+|\/+$/g, '');
    $('dsPickerCur').textContent = pickerPath || (pickerMode === 'local' ? '/storage/emulated/0' : '/');
    $('btnDsPickerSelect').hidden = pickerMode === 'import';
    var upBtn = $('btnDsPickerUp');
    if (upBtn) {
      var atRoot = pickerMode === 'local'
        ? (!pickerPath || pickerPath.replace(/\/+$/, '') === '/storage/emulated/0' || pickerPath === '/')
        : (pickerPath === '');
      upBtn.disabled = atRoot;
    }
    $('dsPickerTitle').textContent = pickerMode === 'import'
      ? 'Import Server Image'
      : (pickerMode === 'local' ? 'Choose Local Folder' : 'Choose Server Folder');
    var list = $('dsPickerList');
    list.innerHTML = '<div class="ds-empty">Loading...</div>';

    var items = [];
    if (pickerMode === 'local') {
      if (isAndroidNativeSaveAvailable()) {
        try {
          var r = await window.MyServerAndroidBridge.localFiles.listDirAsync(pickerPath || '/storage/emulated/0', false);
          items = (r && Array.isArray(r.items)) ? r.items.filter(function (x) { return x && x.is_dir; }) : [];
        } catch (_) {}
      }
    } else if (canCallBackend()) {
      try {
        var res = await authFetch(String(backendOrigin).replace(/\/+$/, '') + '/api/v1/storage/browse-files?path=' + encodeURIComponent(pickerPath));
        if (res && res.status === 404 && pickerPath !== '') {
          if (seq === pickerSeq) loadPicker('');
          return;
        }
        if (res && res.ok) {
          var data = await res.json();
          items = Array.isArray(data.items) ? data.items : [];
        }
      } catch (_) {}
    }
    if (seq !== pickerSeq) return;
    var rows = [];
    items.forEach(function (it) {
      if (!it || !it.name || it.name.charAt(0) === '.') return;
      if (it.is_dir) {
        var p = pickerMode === 'local' ? String(it.path || '') : String(it.relative_path || it.name);
        rows.push('<button type="button" class="ds-picker-item" data-ds-pick-dir="' + esc(p) + '"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg><span>' + esc(it.name) + '</span></button>');
      } else if (pickerMode === 'import' && IMAGE_EXT_RE.test(it.name)) {
        rows.push('<button type="button" class="ds-picker-item is-img" data-ds-pick-img="' + esc(it.relative_path || it.name) + '"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/></svg><span>' + esc(it.name) + '</span></button>');
      }
    });
    list.innerHTML = rows.length ? rows.join('') : '<div class="ds-empty">No items in this folder</div>';
  }

  async function handleNativeDocScanResult(payload) {
    if (!payload || typeof payload !== 'object') return;
    if (payload.status === 'cancelled') return;
    if (payload.status === 'downloading') {
      toast(payload.message || 'Downloading Google ML Kit scanner...', 5000);
      return;
    }
    if (payload.status === 'error') {
      // Never hide the real ML Kit error or silently hijack the user into Live View
      toast(payload.message || 'Google ML Kit scanner unavailable', 5000);
      return;
    }
    if (payload.status !== 'ok' || !Array.isArray(payload.pages) || !payload.pages.length) return;
    toast('Importing ' + payload.pages.length + (payload.pages.length === 1 ? ' scanned page...' : ' scanned pages...'));
    var added = 0;
    for (var i = 0; i < payload.pages.length; i++) {
      if (pages.length >= MAX_PAGES) {
        toast('Limit reached: ' + MAX_PAGES + ' pages max');
        break;
      }
      var item = payload.pages[i];
      if (!item || !item.path) continue;
      var b64 = '';
      try {
        b64 = window.MyServerNativeAndroid.readNativeDocScanFileBase64(String(item.path));
      } catch (_) {
        b64 = '';
      }
      if (b64) {
        var blob = base64ToBlob(b64, 'image/jpeg');
        var ok = await addPageFromBlob(blob, item.name || ('Scan_' + Date.now() + '_' + (i + 1) + '.jpg'), fullQuad());
        if (ok) {
          // ML Kit already cropped, perspective-corrected, and enhanced each page; default to original to avoid double-filtering
          var pg = pages[pages.length - 1];
          if (pg) {
            pg.filter = 'original';
            pg.mlKitCleaned = true;
          }
          added++;
        }
      }
      try {
        if (typeof window.MyServerNativeAndroid.cleanupNativeDocScanFile === 'function') {
          window.MyServerNativeAndroid.cleanupNativeDocScanFile(String(item.path));
        }
      } catch (_) {}
    }
    if (added > 0) {
      addMenuOpen = false;
      if ($('dsAddAccPanel')) $('dsAddAccPanel').classList.remove('open');
      toast(added + (added === 1 ? ' page scanned (ML Kit)' : ' pages scanned (ML Kit)'));
      if (curPage === 'home') setPage('editor');
      else if (curPage === 'editor') renderEditor();
      if (isLiveOpen) updateLiveCount();
    } else {
      toast('Could not import scanned pages');
    }
  }

  function startNativeMlKitScan() {
    if (pages.length >= MAX_PAGES) {
      toast('Maximum ' + MAX_PAGES + ' pages per document');
      return;
    }
    if (!isNativeMlKitScannerAvailable()) {
      toast('Google ML Kit scanner is unavailable on this device', 4500);
      return;
    }
    window.__onNativeDocScanResult = function (payload) {
      handleNativeDocScanResult(payload);
    };
    var remaining = Math.max(1, MAX_PAGES - pages.length);
    try {
      var launched = window.MyServerNativeAndroid.startNativeDocScanner(remaining);
      if (!launched) {
        toast('Google ML Kit scanner could not start on this device', 4500);
      }
    } catch (err) {
      toast('ML Kit bridge error: ' + ((err && err.message) || 'unknown'), 4500);
    }
  }

  function openPicker(mode, returnTo) {
    pickerMode = mode;
    pickerReturnPage = returnTo || curPage;
    var start = mode === 'local' ? (state.localFolder || '/storage/emulated/0') : (mode === 'server' ? (state.serverFolder || '') : '');
    setPage('picker');
    loadPicker(start);
  }

  function openSettings(returnTo) {
    settingsReturnPage = returnTo || curPage;
    setPage('settings');
  }

  // ===================== EVENT BINDING =====================
  function bindEvents() {
    $('btnDsOpenSettings').addEventListener('click', function () { openSettings('home'); });
    $('btnDsEditPaths').addEventListener('click', function () { openSettings('home'); });
    $('btnDsExportEditPaths').addEventListener('click', function () { openSettings('export'); });
    $('btnDsSettingsDone').addEventListener('click', function () { setPage(settingsReturnPage || 'home'); });
    $('btnDsPickServerPath').addEventListener('click', function () { openPicker('server', 'settings'); });
    $('btnDsPickLocalPath').addEventListener('click', async function () {
      if (isDesktopNativeSaveAvailable() && typeof window.MyServerDesktopBridge.pickLocalFolder === 'function') {
        try {
          var res = await window.MyServerDesktopBridge.pickLocalFolder('Choose Document Scanner Folder');
          if (res && res.ok && res.path) {
            state.localFolder = String(res.path).trim();
            saveLocalPrefs();
            syncSettingsUi();
            renderHome();
            toast('Windows folder updated');
          }
        } catch (_) {
          toast('Could not open Windows folder dialog');
        }
        return;
      }
      openPicker('local', 'settings');
    });
    $('btnDsOpenLocalDir').addEventListener('click', function () {
      if (isDesktopNativeSaveAvailable() && typeof window.MyServerDesktopBridge.openLocalFolder === 'function') {
        window.MyServerDesktopBridge.openLocalFolder(state.localFolder).catch(function () {});
      }
    });

    if ($('btnDsNativeScan')) $('btnDsNativeScan').addEventListener('click', startNativeMlKitScan);
    $('btnDsOsCamera').addEventListener('click', function () { $('dsCameraInput').click(); });
    $('btnDsGallery').addEventListener('click', function () { $('dsGalleryInput').click(); });
    $('btnDsLiveCam').addEventListener('click', startLiveCamera);
    $('btnDsServerImport').addEventListener('click', function () { openPicker('import', 'home'); });

    if ($('btnDsAddNativeScan')) $('btnDsAddNativeScan').addEventListener('click', startNativeMlKitScan);
    $('btnDsAddOsCam').addEventListener('click', function () { $('dsCameraInput').click(); });
    $('btnDsAddLiveCam').addEventListener('click', startLiveCamera);
    $('btnDsAddGallery').addEventListener('click', function () { $('dsGalleryInput').click(); });
    $('btnDsAddServer').addEventListener('click', function () { openPicker('import', 'editor'); });

    $('dsCameraInput').addEventListener('change', function (e) { handleFileList(e.target.files); e.target.value = ''; });
    $('dsGalleryInput').addEventListener('change', function (e) { handleFileList(e.target.files); e.target.value = ''; });

    $('btnDsLiveBack').addEventListener('click', function (ev) { if (ev) ev.stopPropagation(); stopLiveCamera(); if (pages.length && curPage === 'home') setPage('editor'); });
    if ($('btnDsLiveFlash')) $('btnDsLiveFlash').addEventListener('click', function (ev) { if (ev) ev.stopPropagation(); toggleLiveFlash(); });
    $('btnDsLiveFlip').addEventListener('click', function (ev) { if (ev) ev.stopPropagation(); liveFacing = liveFacing === 'environment' ? 'user' : 'environment'; startLiveCamera(true); });
    if (liveEl) {
      liveEl.addEventListener('click', function (ev) { triggerLiveTapFocus(ev); });
    }
    $('btnDsLiveCount').addEventListener('click', function (ev) {
      if (ev) ev.stopPropagation();
      if (pages.length > 0 || liveCapturePromise) {
        finishLiveCaptureToEditor();
      } else {
        toast('Tap shutter to capture a page');
      }
    });
    $('btnDsShutter').addEventListener('click', function (ev) {
      if (ev) ev.stopPropagation();
      captureLiveFrame();
    });
    $('btnDsLiveDone').addEventListener('click', function (ev) {
      if (ev) ev.stopPropagation();
      finishLiveCaptureToEditor();
    });

    if ($('btnDsCloseDiscard')) $('btnDsCloseDiscard').addEventListener('click', function () { showDiscardModal(false); });
    $('btnDsCancelDiscard').addEventListener('click', function () { showDiscardModal(false); });
    $('btnDsConfirmDiscard').addEventListener('click', function () { showDiscardModal(false); clearDraftPages(); setPage('home'); });
    if (discardModalEl) {
      discardModalEl.addEventListener('click', function (e) {
        if (e.target === discardModalEl) showDiscardModal(false);
      });
    }

    $('btnDsTabCrop').addEventListener('click', function () { editorTab = 'crop'; renderEditor(); });
    $('btnDsTabFilter').addEventListener('click', function () { editorTab = 'filter'; renderEditor(); });
    $('btnDsAutoDetect').addEventListener('click', function () {
      var p = pages[activePageIdx];
      if (!p) return;
      var detected = detectDocumentQuad(getPageDisplaySource(p), true);
      if (detected) {
        p.quad = detected;
        updateCropHandlesDom();
        toast('Corners auto-detected');
      } else {
        p.quad = fullQuad();
        updateCropHandlesDom();
        toast('No clear document edges found - using full page');
      }
    });
    $('btnDsFullPage').addEventListener('click', function () {
      var p = pages[activePageIdx];
      if (!p) return;
      p.quad = fullQuad();
      updateCropHandlesDom();
    });
    $('btnDsRotate').addEventListener('click', function () {
      var p = pages[activePageIdx];
      if (!p) return;
      p.rotation = (normRotDeg(p.rotation) + 90) % 360;
      p.quad = rotateQuad90CW(p.quad);
      refreshPageThumb(p);
      renderEditor();
      toast('Rotated ' + p.rotation + '\u00B0');
    });
    $('btnDsMoveLeft').addEventListener('click', function () {
      if (activePageIdx <= 0) return;
      var tmp = pages[activePageIdx - 1]; pages[activePageIdx - 1] = pages[activePageIdx]; pages[activePageIdx] = tmp;
      activePageIdx--; renderEditor();
    });
    $('btnDsMoveRight').addEventListener('click', function () {
      if (activePageIdx >= pages.length - 1) return;
      var tmp = pages[activePageIdx + 1]; pages[activePageIdx + 1] = pages[activePageIdx]; pages[activePageIdx] = tmp;
      activePageIdx++; renderEditor();
    });
    $('btnDsDeletePage').addEventListener('click', function () {
      if (!pages.length) return;
      var rem = pages.splice(activePageIdx, 1)[0];
      disposePage(rem);
      if (activePageIdx >= pages.length) activePageIdx = Math.max(0, pages.length - 1);
      if (!pages.length) setPage('home'); else renderEditor();
    });
    $('btnDsApplyAll').addEventListener('click', function () {
      var cur = pages[activePageIdx];
      if (!cur) return;
      pages.forEach(function (p) { p.filter = cur.filter; p.brightness = cur.brightness; p.contrast = cur.contrast; p.sharpness = cur.sharpness; });
      toast(pages.length === 1 ? 'Applied to 1 page' : ('Filter applied to all ' + pages.length + ' pages'));
    });

    ['Bri', 'Con', 'Shp'].forEach(function (k) {
      var key = k === 'Bri' ? 'brightness' : (k === 'Con' ? 'contrast' : 'sharpness');
      $('dsRng' + k).addEventListener('input', function (e) {
        var p = pages[activePageIdx];
        if (!p) return;
        p[key] = Number(e.target.value) || 0;
        $('dsVal' + k).textContent = String(p[key]);
        if (sliderRenderTimer) clearTimeout(sliderRenderTimer);
        sliderRenderTimer = setTimeout(function () {
          sliderRenderTimer = null;
          if (curPage === 'editor' && editorTab === 'filter') renderEditor();
        }, 60);
      });
      $('dsRng' + k).addEventListener('change', function () {
        if (sliderRenderTimer) { clearTimeout(sliderRenderTimer); sliderRenderTimer = null; }
        renderEditor();
      });
    });

    $('btnDsOpenExport').addEventListener('click', function () {
      if (!$('dsFilenameInput').value) $('dsFilenameInput').value = defaultDocName();
      setPage('export');
    });
    $('btnDsExportBack').addEventListener('click', function () { setPage('editor'); });
    $('btnDsConfirmExport').addEventListener('click', runExport);
    $('btnDsOcrToggle').addEventListener('click', async function () {
      state.ocrEnabled = !state.ocrEnabled;
      syncExportUi();
      saveLocalPrefs();
      if (state.ocrEnabled && canCallBackend() && !state.ocrAvailable && !state.ocrInstalling) {
        state.ocrInstalling = true;
        syncExportUi();
        renderHome();
        toast('Installing OCR engine on server...');
        var inst = await apiFetch('/ocr/install', { method: 'POST' });
        state.ocrInstalling = false;
        if (inst && inst.ocr) {
          state.ocrAvailable = Boolean(inst.ocr.available);
          state.ocrCanAutoInstall = Boolean(inst.ocr.can_auto_install);
          state.ocrLangs = Array.isArray(inst.ocr.langs) ? inst.ocr.langs : [];
        }
        syncExportUi();
        renderHome();
        if (state.ocrAvailable) {
          toast('OCR engine ready (ID + EN)');
        } else {
          toast((inst && inst.error) || 'Could not auto-install OCR engine on server');
        }
      }
    });

    $('btnDsClearHist').addEventListener('click', async function () {
      state.history = [];
      renderHome();
      await apiFetch('/history', { method: 'DELETE' });
      toast('History cleared');
    });

    $('btnDsPickerCancel').addEventListener('click', function () { setPage(pickerReturnPage || 'home'); });
    $('btnDsPickerUp').addEventListener('click', function () {
      var clean = pickerPath.replace(/\/+$/, '');
      var idx = clean.lastIndexOf('/');
      loadPicker(idx > 0 ? clean.slice(0, idx) : (pickerMode === 'local' ? '/storage/emulated/0' : ''));
    });
    $('btnDsPickerSelect').addEventListener('click', async function () {
      if (pickerMode === 'local') {
        state.localFolder = pickerPath || DEFAULT_LOCAL_DIR;
        saveLocalPrefs();
        toast('Local path updated');
      } else {
        state.serverFolder = pickerPath || 'Scans';
        await pushServerPrefs({ server_folder: state.serverFolder });
        toast('Server path updated');
      }
      setPage(pickerReturnPage || 'settings');
    });

    $('btnDsOpenFm').addEventListener('click', function () {
      var srv = lastExportResult && lastExportResult.saved_server_paths && lastExportResult.saved_server_paths[0];
      var dir = srv ? getFolderFromFilePath(srv) : state.serverFolder;
      openServerFolderInFm(dir || '');
    });
    $('btnDsOpenSavedLocal').addEventListener('click', function () {
      if (!isDesktopNativeSaveAvailable() || !lastExportResult || !lastExportResult.saved_local_paths || !lastExportResult.saved_local_paths.length) return;
      var lp = lastExportResult.saved_local_paths[0];
      window.MyServerDesktopBridge.openLocalFolder(getFolderFromFilePath(lp) || state.localFolder).catch(function () {});
    });
    $('btnDsShareRes').addEventListener('click', async function () {
      var blob = null;
      var fname = '';
      var mime = 'application/pdf';
      var df = (lastExportResult && Array.isArray(lastExportResult.download_files) && lastExportResult.download_files[0]) || null;
      if (df) {
        fname = df.name;
        mime = df.mime || 'application/octet-stream';
        blob = base64ToBlob(df.base64, mime);
      } else if (lastExportResult && Array.isArray(lastExportResult.saved_server_paths) && lastExportResult.saved_server_paths.length && canCallBackend()) {
        var srvPath = lastExportResult.saved_server_paths[0];
        fname = String(srvPath).split('/').pop() || ((lastExportResult.title || 'scan') + '.' + (lastExportResult.format || 'pdf'));
        toast('Preparing file to share...');
        try {
          var dlRes = await authFetch(String(backendOrigin).replace(/\/+$/, '') + '/api/v1/storage/download?path=' + encodeURIComponent(srvPath));
          if (!dlRes || !dlRes.ok) throw new Error('Download failed');
          blob = await dlRes.blob();
          mime = blob.type || (String(lastExportResult.format || '').toLowerCase() === 'png' ? 'image/png' : (String(lastExportResult.format || '').toLowerCase() === 'jpg' ? 'image/jpeg' : 'application/pdf'));
        } catch (_) {
          toast('Failed to fetch server file for sharing');
          return;
        }
      } else {
        toast('No exported file available to share');
        return;
      }
      if (navigator.share && typeof File === 'function') {
        try {
          await navigator.share({ files: [new File([blob], fname, { type: mime })], title: (lastExportResult && lastExportResult.title) || fname });
          return;
        } catch (_) {}
      }
      var url = URL.createObjectURL(blob);
      var a = document.createElement('a');
      a.href = url; a.download = fname;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(function (u) { URL.revokeObjectURL(u); }, 4000, url);
      toast('Saved for sharing');
    });
    var resetScanNew = function () { clearDraftPages(); $('dsFilenameInput').value = ''; setPage('home'); };
    $('btnDsScanNew').addEventListener('click', resetScanNew);
    $('btnDsScanNewTop').addEventListener('click', resetScanNew);

    rootEl.addEventListener('click', async function (e) {
      var t = e.target;
      var filterBtn = t.closest('[data-ds-filter]');
      if (filterBtn) {
        var p = pages[activePageIdx];
        if (!p) return;
        p.filter = filterBtn.dataset.dsFilter;
        state.defaultFilter = p.filter;
        renderEditor();
        return;
      }
      var pgBtn = t.closest('[data-ds-page]');
      if (pgBtn) { activePageIdx = Number(pgBtn.dataset.dsPage) || 0; renderEditor(); return; }
      if (t.closest('#btnDsAddPage')) {
        addMenuOpen = !addMenuOpen;
        var panel = $('dsAddAccPanel');
        if (panel) panel.classList.toggle('open', addMenuOpen);
        var ab = $('btnDsAddPage');
        if (ab) ab.setAttribute('aria-expanded', addMenuOpen ? 'true' : 'false');
        return;
      }
      var segBtn = t.closest('[data-ds-seg] button');
      if (segBtn) {
        var grp = segBtn.closest('[data-ds-seg]').dataset.dsSeg;
        state[grp] = segBtn.dataset.val;
        syncExportUi();
        saveLocalPrefs();
        return;
      }
      var dirBtn = t.closest('[data-ds-pick-dir]');
      if (dirBtn) { loadPicker(dirBtn.dataset.dsPickDir); return; }
      var imgBtn = t.closest('[data-ds-pick-img]');
      if (imgBtn) {
        toast('Importing from server...');
        var imp = await apiFetch('/import-server-image', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ path: imgBtn.dataset.dsPickImg })
        });
        if (imp && imp.data_url) {
          await addPageFromBlob(base64ToBlob(imp.data_url.split(',')[1], 'image/jpeg'), imp.name || 'server_page.jpg');
          setPage('editor');
        } else {
          toast('Failed to import server image');
        }
        return;
      }
      var openDir = t.closest('[data-ds-open-dir]');
      if (openDir) openServerFolderInFm(openDir.dataset.dsOpenDir);
      var delHist = t.closest('[data-ds-del-hist]');
      if (delHist) {
        var delId = delHist.dataset.dsDelHist;
        if (delId) {
          apiFetch('/history/' + encodeURIComponent(delId), { method: 'DELETE' }).catch(function () {});
          state.history = (state.history || []).filter(function (x) { return String(x.id) !== String(delId); });
          renderHome();
          toast('Scan removed from history');
        }
      }
    });

    var wrap = $('dsCanvasWrap');
    var onMoveCorner = function (e) {
      if (draggingCornerIdx < 0 || !canvasDisplayMetrics) return;
      var page = pages[activePageIdx];
      if (!page) return;
      var cx = e.touches ? e.touches[0].clientX : e.clientX;
      var cy = e.touches ? e.touches[0].clientY : e.clientY;
      var r = wrap.getBoundingClientRect();
      var nx = Math.max(0, Math.min(1, (cx - r.left) / Math.max(1, r.width)));
      var ny = Math.max(0, Math.min(1, (cy - r.top) / Math.max(1, r.height)));
      page.quad[draggingCornerIdx] = { x: nx, y: ny };
      updateCropHandlesDom();
      showLoupe(page, nx, ny, cx, cy);
      if (e.cancelable) e.preventDefault();
    };
    var onEndCorner = function () { if (draggingCornerIdx >= 0) { draggingCornerIdx = -1; hideLoupe(); } };
    wrap.addEventListener('pointerdown', function (e) {
      var h = e.target.closest('[data-ds-corner]');
      if (!h) return;
      draggingCornerIdx = Number(h.dataset.dsCorner);
      try { h.setPointerCapture(e.pointerId); } catch (_) {}
      e.preventDefault();
    });
    wrap.addEventListener('pointermove', onMoveCorner);
    wrap.addEventListener('pointerup', onEndCorner);
    wrap.addEventListener('pointercancel', onEndCorner);

    window.addEventListener('resize', function () {
      if (typeof activeView !== 'undefined' && activeView === 'doc-scanner' && curPage === 'editor') renderEditor();
    }, { passive: true });
  }

  function handleBack() {
    var curActive = (typeof activeView !== 'undefined' ? activeView : '');
    if (curActive !== 'doc-scanner') return false;
    if (discardModalEl && discardModalEl.classList.contains('active')) { showDiscardModal(false); return true; }
    if (isLiveOpen) { stopLiveCamera(); return true; }
    if (curPage === 'picker') { setPage(pickerReturnPage || 'home'); return true; }
    if (curPage === 'settings') { setPage(settingsReturnPage || 'home'); return true; }
    if (curPage === 'export') { setPage('editor'); return true; }
    if (curPage === 'success') { setPage('home'); return true; }
    if (curPage === 'editor') {
      if (pages.length) showDiscardModal(true);
      else setPage('home');
      return true;
    }
    return false;
  }

  function openDocScanner() {
    buildDom();
    loadLocalPrefs();
    if (typeof setActiveView === 'function') setActiveView('doc-scanner');
    else if (rootEl) rootEl.style.display = 'flex';
    setPage(pages.length ? 'editor' : 'home');
    syncServerConfig();
  }

  function closeDocScanner() {
    stopLiveCamera();
    showDiscardModal(false);
    if (typeof openToolsView === 'function') openToolsView(true);
  }

  window.openDocScanner = openDocScanner;
  window.closeDocScanner = closeDocScanner;
  window.DocScannerUI = {
    open: openDocScanner,
    close: closeDocScanner,
    handleBack: handleBack,
    isOpen: function () { return typeof activeView !== 'undefined' && activeView === 'doc-scanner'; },
    isNativeMlKitScannerAvailable: isNativeMlKitScannerAvailable,
    startNativeMlKitScan: startNativeMlKitScan,
    detectQuadFromImageData: detectQuadFromImageData,
    trackQuadLocal: trackQuadLocal,
    createLiveTracker: createLiveTracker,
    buildLiveScannerWorkerSource: buildLiveScannerWorkerSource,
    smoothQuad: smoothQuad,
    getState: function () { return Object.assign({}, state, { pageCount: pages.length, page: curPage, liveOpen: isLiveOpen }); }
  };
})();
