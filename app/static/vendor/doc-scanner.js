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
  var liveStream = null;
  var liveDetectTimer = null;
  var liveScratchCanvas = null;
  var liveDetectedQuad = null;
  var liveMissCount = 0;
  var liveFacing = 'environment';
  var lastExportResult = null;
  var isExporting = false;
  var pickerMode = 'server'; // server | local | import
  var pickerPath = '';
  var pickerSeq = 0;
  var draggingCornerIdx = -1;
  var canvasDisplayMetrics = null;
  var pageSeq = 1;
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

  function toast(msg) {
    if (!rootEl) return;
    var el = $('dsToast');
    if (!el) return;
    el.textContent = String(msg || '');
    el.classList.add('is-show');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(function () {
      el.classList.remove('is-show');
    }, 2400);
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
      '<input type="file" id="dsCameraInput" accept="image/*" capture="environment" hidden />',
      '<input type="file" id="dsGalleryInput" accept="image/*" multiple hidden />',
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
      '        <div class="ds-card-head"><h2 class="ds-card-title">OCR &amp; Destination</h2><button type="button" class="ds-pill-btn" id="btnDsExportEditPaths">Paths</button></div>',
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
        '  <button type="button" class="ds-live-circle-btn" id="btnDsLiveFlip" aria-label="Switch camera"><svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/><path d="M16 16h5v5"/></svg></button>',
        '</div>',
        '<div class="ds-live-bottom">',
        '  <button type="button" class="ds-live-pill" id="btnDsLiveCount">0 pages</button>',
        '  <button type="button" class="ds-shutter-btn" id="btnDsShutter" aria-label="Capture page"></button>',
        '  <button type="button" class="ds-live-pill is-primary" id="btnDsLiveDone">Done</button>',
        '</div>'
      ].join('');
      document.body.appendChild(liveEl);
    }

    // Standard centered My-Server confirmation modal for discarding unsaved draft
    discardModalEl = $('dsDiscardModal');
    if (!discardModalEl) {
      discardModalEl = document.createElement('div');
      discardModalEl.id = 'dsDiscardModal';
      discardModalEl.className = 'modal-backdrop';
      discardModalEl.hidden = true;
      discardModalEl.setAttribute('role', 'dialog');
      discardModalEl.setAttribute('aria-modal', 'true');
      discardModalEl.setAttribute('aria-label', 'Discard scanned pages');
      discardModalEl.innerHTML = [
        '<div class="modal-card" style="max-width:380px">',
        '  <div class="modal-header"><h3 class="modal-title">Discard Pages?</h3></div>',
        '  <div class="modal-body"><p style="margin:0;color:var(--ink-muted);font-size:13.5px;line-height:1.45">You have unsaved scanned pages. Leaving the editor will clear this draft.</p></div>',
        '  <div class="modal-footer settings-btn-flex-row">',
        '    <button type="button" class="btn-sm" id="btnDsCancelDiscard">Keep Editing</button>',
        '    <button type="button" class="btn-sm danger" id="btnDsConfirmDiscard">Discard</button>',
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

  function showDiscardModal(show) {
    if (!discardModalEl) return;
    if (show) {
      discardModalEl.hidden = false;
      requestAnimationFrame(function () { discardModalEl.classList.add('active'); });
    } else {
      discardModalEl.classList.remove('active');
      discardModalEl.hidden = true;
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
    if ($('btnDsLiveCam')) $('btnDsLiveCam').hidden = !hasLive;
    if ($('btnDsAddLiveCam')) $('btnDsAddLiveCam').hidden = !hasLive;
    if ($('dsCaptureGrid')) $('dsCaptureGrid').classList.toggle('has-live', hasLive);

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
      if (!state.ocrAvailable && canCallBackend()) {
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
          '</div>';
        }).join('');
      }
    }
  }

  // ===================== SOBEL QUAD EDGE DETECTION =====================
  function fullQuad() {
    return [{ x: 0, y: 0 }, { x: 1, y: 0 }, { x: 1, y: 1 }, { x: 0, y: 1 }];
  }

  function detectQuadFromImageData(data, sw, sh, threshold) {
    var thresh = threshold || 52;
    var gray = new Float32Array(sw * sh);
    for (var i = 0; i < sw * sh; i++) {
      gray[i] = 0.299 * data[i * 4] + 0.587 * data[i * 4 + 1] + 0.114 * data[i * 4 + 2];
    }
    var tl = null, tr = null, br = null, bl = null;
    var minSum = 1e9, maxSum = -1e9, minDiff = 1e9, maxDiff = -1e9;
    var edgeCount = 0;
    for (var y = 4; y < sh - 4; y++) {
      var row = y * sw;
      for (var x = 4; x < sw - 4; x++) {
        var idx = row + x;
        // 3x3 Sobel gradient magnitude approximation
        var gx = -gray[idx - sw - 1] + gray[idx - sw + 1]
          - 2 * gray[idx - 1] + 2 * gray[idx + 1]
          - gray[idx + sw - 1] + gray[idx + sw + 1];
        var gy = -gray[idx - sw - 1] - 2 * gray[idx - sw] - gray[idx - sw + 1]
          + gray[idx + sw - 1] + 2 * gray[idx + sw] + gray[idx + sw + 1];
        if (Math.abs(gx) + Math.abs(gy) > thresh * 2) {
          edgeCount++;
          var sum = x + y;
          var diff = x - y;
          if (sum < minSum) { minSum = sum; tl = { x: x / sw, y: y / sh }; }
          if (sum > maxSum) { maxSum = sum; br = { x: x / sw, y: y / sh }; }
          if (diff > maxDiff) { maxDiff = diff; tr = { x: x / sw, y: y / sh }; }
          if (diff < minDiff) { minDiff = diff; bl = { x: x / sw, y: y / sh }; }
        }
      }
    }
    if (edgeCount < 32 || !tl || !tr || !br || !bl) return null;

    // Shoelace polygon area & basic convexity check
    var pts = [tl, tr, br, bl];
    var area2 = 0;
    for (var k = 0; k < 4; k++) {
      var p1 = pts[k], p2 = pts[(k + 1) % 4];
      area2 += p1.x * p2.y - p2.x * p1.y;
    }
    var area = Math.abs(area2) * 0.5;
    if (area < 0.14 || area > 0.96) return null;
    if (tr.x - tl.x < 0.18 || br.x - bl.x < 0.18 || bl.y - tl.y < 0.18 || br.y - tr.y < 0.18) return null;
    return pts;
  }

  function detectDocumentQuad(img) {
    try {
      var sw = 180;
      var sh = Math.max(80, Math.round((img.height / Math.max(1, img.width)) * sw));
      var cv = document.createElement('canvas');
      cv.width = sw;
      cv.height = sh;
      var ctx = cv.getContext('2d', { willReadFrequently: true });
      if (!ctx) return fullQuad();
      ctx.drawImage(img, 0, 0, sw, sh);
      var data = ctx.getImageData(0, 0, sw, sh).data;
      return detectQuadFromImageData(data, sw, sh, 46) || fullQuad();
    } catch (_) {
      return fullQuad();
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

  function clearDraftPages() {
    pages.forEach(function (p) {
      try { if (p.objUrl) URL.revokeObjectURL(p.objUrl); } catch (_) {}
    });
    pages = [];
    activePageIdx = 0;
    addMenuOpen = false;
    if ($('dsAddAccPanel')) $('dsAddAccPanel').classList.remove('open');
  }

  // ===================== LIVE VIEWFINDER WITH REAL-TIME EDGE TRACKING =====================
  function updateLiveCount() {
    var el = $('btnDsLiveCount');
    if (el) el.textContent = pages.length + (pages.length === 1 ? ' page' : ' pages');
  }

  async function startLiveCamera() {
    if (!isLiveCameraSupported()) {
      toast('Live camera requires HTTPS, Android APK, or Desktop WebView');
      return;
    }
    isLiveOpen = true;
    liveDetectedQuad = null;
    liveMissCount = 0;
    liveEl.hidden = false;
    requestAnimationFrame(function () { liveEl.classList.add('is-open'); });
    if (typeof window.syncOverlayScrollLock === 'function') window.syncOverlayScrollLock();
    updateLiveCount();
    try {
      liveStream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: { ideal: liveFacing }, width: { ideal: 1920 }, height: { ideal: 1080 } },
        audio: false
      });
      var vid = $('dsLiveVideo');
      if (vid) {
        vid.srcObject = liveStream;
        await vid.play().catch(function () {});
      }
      if (liveDetectTimer) clearInterval(liveDetectTimer);
      liveDetectTimer = setInterval(tickLiveEdgeTracking, 160);
    } catch (_) {
      toast('Camera permission denied or unavailable');
      stopLiveCamera();
    }
  }

  function stopLiveCamera() {
    if (liveDetectTimer) { clearInterval(liveDetectTimer); liveDetectTimer = null; }
    if (liveStream) {
      try { liveStream.getTracks().forEach(function (tr) { tr.stop(); }); } catch (_) {}
      liveStream = null;
    }
    var vid = $('dsLiveVideo');
    if (vid) vid.srcObject = null;
    liveDetectedQuad = null;
    liveMissCount = 0;
    isLiveOpen = false;
    if (liveEl) {
      liveEl.classList.remove('is-open');
      liveEl.hidden = true;
    }
    if (typeof window.syncOverlayScrollLock === 'function') window.syncOverlayScrollLock();
  }

  function tickLiveEdgeTracking() {
    var ov = $('dsLiveOverlay');
    var vid = $('dsLiveVideo');
    var st = $('dsLiveStatus');
    if (!ov || !vid || !vid.videoWidth || !vid.videoHeight) return;

    var dispW = ov.clientWidth || 360;
    var dispH = ov.clientHeight || 640;
    if (ov.width !== dispW || ov.height !== dispH) { ov.width = dispW; ov.height = dispH; }
    var ctx = ov.getContext('2d');
    if (!ctx) return;
    ctx.clearRect(0, 0, dispW, dispH);

    // Scratch frame for Sobel detection
    if (!liveScratchCanvas) liveScratchCanvas = document.createElement('canvas');
    var sw = 160;
    var sh = Math.max(80, Math.round((vid.videoHeight / vid.videoWidth) * sw));
    if (liveScratchCanvas.width !== sw || liveScratchCanvas.height !== sh) {
      liveScratchCanvas.width = sw;
      liveScratchCanvas.height = sh;
    }
    var sCtx = liveScratchCanvas.getContext('2d', { willReadFrequently: true });
    sCtx.drawImage(vid, 0, 0, sw, sh);
    var frameData = sCtx.getImageData(0, 0, sw, sh).data;
    var found = detectQuadFromImageData(frameData, sw, sh, 54);
    if (found) {
      liveDetectedQuad = smoothQuad(liveDetectedQuad, found, 0.35);
      liveMissCount = 0;
    } else {
      liveMissCount++;
      if (liveMissCount >= 3) liveDetectedQuad = null;
    }

    if (liveDetectedQuad) {
      // Map normalized video coords -> displayed object-fit: cover canvas coords
      var scale = Math.max(dispW / vid.videoWidth, dispH / vid.videoHeight);
      var drawW = vid.videoWidth * scale;
      var drawH = vid.videoHeight * scale;
      var ox = (dispW - drawW) * 0.5;
      var oy = (dispH - drawH) * 0.5;
      ctx.beginPath();
      liveDetectedQuad.forEach(function (pt, idx) {
        var px = ox + pt.x * drawW;
        var py = oy + pt.y * drawH;
        if (idx === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      });
      ctx.closePath();
      ctx.fillStyle = 'rgba(166, 217, 87, 0.16)';
      ctx.fill();
      ctx.strokeStyle = '#A6D957';
      ctx.lineWidth = 2.8;
      ctx.stroke();
      liveDetectedQuad.forEach(function (pt) {
        var px = ox + pt.x * drawW;
        var py = oy + pt.y * drawH;
        ctx.beginPath();
        ctx.arc(px, py, 6, 0, Math.PI * 2);
        ctx.fillStyle = '#FFFFFF';
        ctx.fill();
        ctx.lineWidth = 2.5;
        ctx.strokeStyle = '#A6D957';
        ctx.stroke();
      });
      if (st) { st.textContent = 'Document detected'; st.classList.add('is-locked'); }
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
      if (st) { st.textContent = 'Align document in frame'; st.classList.remove('is-locked'); }
    }
  }

  async function captureLiveFrame() {
    var vid = $('dsLiveVideo');
    if (!vid || !vid.videoWidth) return;
    if (pages.length >= MAX_PAGES) {
      toast('Maximum ' + MAX_PAGES + ' pages');
      return;
    }
    var cv = document.createElement('canvas');
    cv.width = vid.videoWidth;
    cv.height = vid.videoHeight;
    cv.getContext('2d').drawImage(vid, 0, 0, cv.width, cv.height);
    var quadSnap = liveDetectedQuad ? liveDetectedQuad.map(function (p) { return { x: p.x, y: p.y }; }) : null;
    var blob = await new Promise(function (resolve) { cv.toBlob(resolve, 'image/jpeg', 0.92); });
    if (blob) {
      await addPageFromBlob(blob, 'Scan_' + Date.now() + '.jpg', quadSnap);
      updateLiveCount();
      toast('Captured page ' + pages.length);
    }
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
    var srcW = page.width, srcH = page.height;
    var cap = Math.min(maxDim, Math.max(srcW, srcH));
    var sScale = cap / Math.max(srcW, srcH, 1);
    var workSrc = document.createElement('canvas');
    workSrc.width = Math.max(1, Math.round(srcW * sScale));
    workSrc.height = Math.max(1, Math.round(srcH * sScale));
    var wsCtx = workSrc.getContext('2d', { willReadFrequently: true });
    wsCtx.drawImage(page.img, 0, 0, workSrc.width, workSrc.height);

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

    var rot = ((page.rotation || 0) % 360 + 360) % 360;
    if (rot === 90 || rot === 180 || rot === 270) {
      var rc = document.createElement('canvas');
      rc.width = (rot === 180) ? warped.width : warped.height;
      rc.height = (rot === 180) ? warped.height : warped.width;
      var rCtx = rc.getContext('2d');
      rCtx.translate(rc.width / 2, rc.height / 2);
      rCtx.rotate(rot * Math.PI / 180);
      rCtx.drawImage(warped, -warped.width / 2, -warped.height / 2);
      warped = rc;
    }
    return warped;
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

    if (mode === 'magic' || mode === 'document') {
      // Morphological bright-paper illumination map (max per coarse cell + blur)
      // prevents dark text bars and colored headers from causing halo streaks.
      var gw = 16;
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
      var floorBg = Math.max(90, p75 * 0.58);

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
      var bg = uCtx.getImageData(0, 0, w, h).data;
      for (var i = 0; i < n * 4; i += 4) {
        if (mode === 'magic') {
          var r = Math.min(255, (d[i] * 250) / Math.max(floorBg, bg[i]));
          var g = Math.min(255, (d[i + 1] * 250) / Math.max(floorBg, bg[i + 1]));
          var b = Math.min(255, (d[i + 2] * 250) / Math.max(floorBg, bg[i + 2]));
          var lum = 0.299 * r + 0.587 * g + 0.114 * b;
          d[i] = Math.max(0, Math.min(255, (lum + (r - lum) * 1.16 - 128) * 1.14 + 128));
          d[i + 1] = Math.max(0, Math.min(255, (lum + (g - lum) * 1.16 - 128) * 1.14 + 128));
          d[i + 2] = Math.max(0, Math.min(255, (lum + (b - lum) * 1.16 - 128) * 1.14 + 128));
        } else {
          var lSrc = 0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2];
          var lBg = Math.max(floorBg, 0.299 * bg[i] + 0.587 * bg[i + 1] + 0.114 * bg[i + 2]);
          var v = Math.min(255, (lSrc * 252) / lBg);
          v = v > 232 ? 255 : Math.max(0, (v - 128) * 1.18 + 128);
          d[i] = d[i + 1] = d[i + 2] = v;
        }
      }
    } else if (mode === 'grayscale') {
      for (var gi = 0; gi < n * 4; gi += 4) {
        var gl = 0.299 * d[gi] + 0.587 * d[gi + 1] + 0.114 * d[gi + 2];
        d[gi] = d[gi + 1] = d[gi + 2] = gl;
      }
    } else if (mode === 'bw') {
      var smallB = document.createElement('canvas');
      smallB.width = Math.max(16, Math.round(w / 10));
      smallB.height = Math.max(16, Math.round(h / 10));
      smallB.getContext('2d').drawImage(cv, 0, 0, smallB.width, smallB.height);
      var upB = document.createElement('canvas');
      upB.width = w; upB.height = h;
      upB.getContext('2d').drawImage(smallB, 0, 0, w, h);
      var meanB = upB.getContext('2d').getImageData(0, 0, w, h).data;
      for (var bi = 0; bi < n * 4; bi += 4) {
        var pxL = 0.299 * d[bi] + 0.587 * d[bi + 1] + 0.114 * d[bi + 2];
        var mL = 0.299 * meanB[bi] + 0.587 * meanB[bi + 1] + 0.114 * meanB[bi + 2];
        var bwv = pxL < (mL - 12) ? 0 : 255;
        d[bi] = d[bi + 1] = d[bi + 2] = bwv;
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
      var copy = new Uint8ClampedArray(d), amt = shp * 0.85;
      for (var sy = 1; sy < h - 1; sy++) {
        for (var sx = 1; sx < w - 1; sx++) {
          var si = (sy * w + sx) * 4;
          for (var sc = 0; sc < 3; sc++) {
            var lap = 5 * copy[si + sc] - copy[si - 4 + sc] - copy[si + 4 + sc] - copy[si - w * 4 + sc] - copy[si + w * 4 + sc];
            var outV = copy[si + sc] + (lap - copy[si + sc]) * amt * 0.35;
            d[si + sc] = outV < 0 ? 0 : (outV > 255 ? 255 : outV);
          }
        }
      }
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
      var s = Math.min(maxW / page.width, maxH / page.height, 1.5);
      var dw = Math.max(40, Math.round(page.width * s)), dh = Math.max(40, Math.round(page.height * s));
      cv.width = dw; cv.height = dh; cv.style.width = dw + 'px'; cv.style.height = dh + 'px';
      cv.getContext('2d').drawImage(page.img, 0, 0, dw, dh);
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
    var srcSize = Math.max(40, Math.min(page.width, page.height) * 0.14);
    ctx.drawImage(page.img, nx * page.width - srcSize / 2, ny * page.height - srcSize / 2, srcSize, srcSize, 0, 0, 104, 104);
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
    $('dsOcrHint').textContent = state.ocrAvailable
      ? 'Optional server-side Searchable PDF & copyable text'
      : (canCallBackend() ? 'Tesseract not installed on server (graceful skip)' : 'Requires backend server with Tesseract');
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
              quad: p.quad,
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

    $('btnDsOsCamera').addEventListener('click', function () { $('dsCameraInput').click(); });
    $('btnDsGallery').addEventListener('click', function () { $('dsGalleryInput').click(); });
    $('btnDsLiveCam').addEventListener('click', startLiveCamera);
    $('btnDsServerImport').addEventListener('click', function () { openPicker('import', 'home'); });

    $('btnDsAddOsCam').addEventListener('click', function () { $('dsCameraInput').click(); });
    $('btnDsAddLiveCam').addEventListener('click', startLiveCamera);
    $('btnDsAddGallery').addEventListener('click', function () { $('dsGalleryInput').click(); });
    $('btnDsAddServer').addEventListener('click', function () { openPicker('import', 'editor'); });

    $('dsCameraInput').addEventListener('change', function (e) { handleFileList(e.target.files); e.target.value = ''; });
    $('dsGalleryInput').addEventListener('change', function (e) { handleFileList(e.target.files); e.target.value = ''; });

    $('btnDsLiveBack').addEventListener('click', function () { stopLiveCamera(); if (pages.length && curPage === 'home') setPage('editor'); });
    $('btnDsLiveFlip').addEventListener('click', function () { liveFacing = liveFacing === 'environment' ? 'user' : 'environment'; startLiveCamera(); });
    $('btnDsShutter').addEventListener('click', captureLiveFrame);
    $('btnDsLiveDone').addEventListener('click', function () { stopLiveCamera(); if (pages.length) setPage('editor'); });

    $('btnDsCancelDiscard').addEventListener('click', function () { showDiscardModal(false); });
    $('btnDsConfirmDiscard').addEventListener('click', function () { showDiscardModal(false); clearDraftPages(); setPage('home'); });

    $('btnDsTabCrop').addEventListener('click', function () { editorTab = 'crop'; renderEditor(); });
    $('btnDsTabFilter').addEventListener('click', function () { editorTab = 'filter'; renderEditor(); });
    $('btnDsAutoDetect').addEventListener('click', function () {
      var p = pages[activePageIdx];
      if (!p) return;
      p.quad = detectDocumentQuad(p.img);
      updateCropHandlesDom();
      toast('Corners auto-detected');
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
      p.rotation = ((p.rotation || 0) + 90) % 360;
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
      if (rem && rem.objUrl) URL.revokeObjectURL(rem.objUrl);
      if (activePageIdx >= pages.length) activePageIdx = Math.max(0, pages.length - 1);
      if (!pages.length) setPage('home'); else renderEditor();
    });
    $('btnDsApplyAll').addEventListener('click', function () {
      var cur = pages[activePageIdx];
      if (!cur) return;
      pages.forEach(function (p) { p.filter = cur.filter; p.brightness = cur.brightness; p.contrast = cur.contrast; p.sharpness = cur.sharpness; });
      toast('Filter applied to all ' + pages.length + ' pages');
    });

    ['Bri', 'Con', 'Shp'].forEach(function (k) {
      var key = k === 'Bri' ? 'brightness' : (k === 'Con' ? 'contrast' : 'sharpness');
      $('dsRng' + k).addEventListener('input', function (e) {
        var p = pages[activePageIdx];
        if (!p) return;
        p[key] = Number(e.target.value) || 0;
        $('dsVal' + k).textContent = String(p[key]);
      });
      $('dsRng' + k).addEventListener('change', function () { renderEditor(); });
    });

    $('btnDsOpenExport').addEventListener('click', function () {
      if (!$('dsFilenameInput').value) $('dsFilenameInput').value = defaultDocName();
      setPage('export');
    });
    $('btnDsExportBack').addEventListener('click', function () { setPage('editor'); });
    $('btnDsConfirmExport').addEventListener('click', runExport);
    $('btnDsOcrToggle').addEventListener('click', function () {
      state.ocrEnabled = !state.ocrEnabled;
      syncExportUi();
      saveLocalPrefs();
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
      if (typeof window.browsePath === 'function') {
        try { window.browsePath(dir || ''); } catch (_) {}
      }
    });
    $('btnDsOpenSavedLocal').addEventListener('click', function () {
      if (!isDesktopNativeSaveAvailable() || !lastExportResult || !lastExportResult.saved_local_paths || !lastExportResult.saved_local_paths.length) return;
      var lp = lastExportResult.saved_local_paths[0];
      window.MyServerDesktopBridge.openLocalFolder(getFolderFromFilePath(lp) || state.localFolder).catch(function () {});
    });
    $('btnDsShareRes').addEventListener('click', async function () {
      if (!lastExportResult || !lastExportResult.download_files || !lastExportResult.download_files.length) {
        toast('Enable Local or Both to share file');
        return;
      }
      var df = lastExportResult.download_files[0];
      var blob = base64ToBlob(df.base64, df.mime);
      if (navigator.share && typeof File === 'function') {
        try { await navigator.share({ files: [new File([blob], df.name, { type: df.mime })], title: lastExportResult.title }); return; } catch (_) {}
      }
      await saveFilesLocally([df]);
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
      if (openDir && typeof window.browsePath === 'function') {
        try { window.browsePath(openDir.dataset.dsOpenDir); } catch (_) {}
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
    detectQuadFromImageData: detectQuadFromImageData,
    smoothQuad: smoothQuad,
    getState: function () { return Object.assign({}, state, { pageCount: pages.length, page: curPage, liveOpen: isLiveOpen }); }
  };
})();
