/* =====================================================================
   My-Server Android - Isolated Music Player Controller
   Live data only: real user profile/avatar, real Server & Phone audio
   streams, real optional artwork with clean fallbacks. Zero dummy assets.
   ===================================================================== */
(function () {
  'use strict';

  var AUDIO_EXTS = ['.mp3', '.flac', '.wav', '.ogg', '.oga', '.opus', '.m4a', '.m4b', '.m4p', '.aac', '.wma', '.alac', '.aif', '.aiff', '.ape', '.amr', '.ac3', '.dts', '.wv', '.mka', '.mid', '.midi', '.caf', '.dsf'];
  var SERVER_SCAN_EXTS = ['.mp3', '.flac', '.m4a', '.m4b', '.wav', '.ogg', '.oga', '.opus', '.aac', '.wma', '.alac', '.aiff'];
  var SERVER_COVER_KEYWORDS = ['cover', 'folder', 'album', 'front'];
  var COVER_IMAGE_RE = /^(cover|folder|album|front|artwork|thumb)\.(jpe?g|png|webp)$/i;
  var PHONE_SCAN_DIRS = [
    '/storage/emulated/0/Music',
    '/storage/emulated/0/Download',
    '/storage/emulated/0/Recordings',
    '/storage/emulated/0/Podcasts',
    '/storage/emulated/0/Audiobooks'
  ];
  var PHONE_SCAN_MAX_DEPTH = 6;
  var PHONE_SCAN_MAX_DIRS = 200;
  var SERVER_SCAN_MAX_DEPTH = 8;
  var SERVER_SCAN_MAX_DIRS = 2000;
  var SERVER_SCAN_CONCURRENCY = 4;
  var LIST_BATCH_SIZE = 100;
  var LIST_PRELOAD_AT = 80;
  var SCAN_CACHE_TTL_MS = 10 * 60 * 1000;
  var IDB_NAME = 'myserver_music_cache_v1';
  var IDB_STORE = 'library';
  var IS_ANDROID_HOST = Boolean(
    window.MyServerNativeAndroid ||
    (window.MyServerAndroidBridge && window.MyServerAndroidBridge.localFiles && typeof window.MyServerAndroidBridge.localFiles.listDirAsync === 'function')
  );
  var IS_DESKTOP_HOST = Boolean(!IS_ANDROID_HOST && window.__MYSERVER_DESKTOP_SHELL__);
  var IS_IOS_SAFARI = Boolean(
    typeof navigator !== 'undefined' && (
      /iPad|iPhone|iPod/i.test(navigator.userAgent || '') ||
      (/Macintosh/i.test(navigator.userAgent || '') && (navigator.maxTouchPoints || 0) > 1)
    )
  );
  var AUTO_MUSIC_DIR_RE = /^(music|musik|audio|songs|lagu|flac|mp3|soundtrack|ost|albums|podcasts|audiobooks|downloads|download|downtify)$/i;
  var AUTO_SKIP_DIR_RE = /^(\.trash|backup|backups|phone backup|dcim|camera|photos|pictures|screenshots|thumbnails|android|node_modules)$/i;

  var BG_LABELS = {
    aurora: 'Aurora',
    contour: 'Contour',
    dotHorizon: 'Dot Horizon',
    matteGrain: 'Matte Grain',
    wavyDots: 'Wavy Dots',
    heroDots: 'Hero Dots',
    rainRipple: 'Rain Ripple',
    ambient: 'Ambient 0/1',
    edgeRain: 'Edge Rain',
    off: 'Off'
  };

  var CAST_DEVICES = [
    {
      id: 'phone',
      name: IS_ANDROID_HOST ? 'This Phone (Local)' : (IS_DESKTOP_HOST ? 'This PC (Local)' : 'This Device (Browser)'),
      short: 'Local',
      sub: IS_ANDROID_HOST ? 'Speaker / Bluetooth' : (IS_DESKTOP_HOST ? 'Desktop Audio' : 'Browser Audio')
    }
  ];

  var EQ_FREQS = [60, 230, 910, 3600, 14000];
  var EQ_LABELS = ['60', '230', '910', '3.6K', '14K'];
  var EQ_PRESETS = {
    'Flat': [0, 0, 0, 0, 0],
    'Warm': [3, 2, 0, -1, -2],
    'Bass Boost': [7, 5, 1, 0, 1],
    'Vocal': [-2, 1, 4, 3, 1],
    'Acoustic': [2, 1, 2, 3, 2],
    'Electronic': [5, 3, -1, 3, 5],
    'Late Night': [4, 2, -2, -2, -4]
  };

  var SHEET_IDS = [
    'msMoreSheet', 'msEqSheet', 'msTimerSheet',
    'msQueueSheet', 'msSearchOverlay', 'msCastSheet', 'msPlaylistsSheet',
    'msFoldersSheet', 'msAutoMoveSheet', 'msDetailsSheet', 'msEditMetaSheet', 'msGroupMetaSheet', 'msAlbumSheet', 'msTrackSheet', 'msLyricsProvidersSheet'
  ];
  var msProfilePopoverOpen = false;
  var msProfileCloseTimer = null;

  var PLAY_SVG = '<polygon points="8,5 19,12 8,19"/>';
  var PAUSE_SVG = '<rect x="6.5" y="5" width="4" height="14" rx="1.4"/><rect x="13.5" y="5" width="4" height="14" rx="1.4"/>';
  var MG_PLAY_LG_SVG = '<path d="M8 5.14v13.72a1 1 0 0 0 1.52.85l11-6.86a1 1 0 0 0 0-1.7l-11-6.86A1 1 0 0 0 8 5.14z"/>';
  var MG_PAUSE_LG_SVG = '<rect x="6" y="4.5" width="4.4" height="15" rx="1.6"/><rect x="13.6" y="4.5" width="4.4" height="15" rx="1.6"/>';
  var MG_BACK_CHEVRON = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 18l-6-6 6-6"/></svg>';
  var MG_BACK_ARROW = '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 12H5M11 18l-6-6 6-6"/></svg>';
  var DEF_NP_BACK = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg>';
  var DEF_MORE_SVG = '<svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="5.5" cy="12" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="18.5" cy="12" r="1.8"/></svg>';
  var MG_MORE_SVG = '<svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="5.5" cy="12" r="1.9"/><circle cx="12" cy="12" r="1.9"/><circle cx="18.5" cy="12" r="1.9"/></svg>';
  var DEF_PREV_SVG = '<svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><polygon points="19,4 8,12 19,20"/><rect x="4.5" y="4" width="2.8" height="16" rx="1"/></svg>';
  var MG_PREV_SVG = '<svg width="22" height="22" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><polygon points="19,5 8,12 19,19"/><rect x="4.5" y="5" width="2.6" height="14" rx="1"/></svg>';
  var DEF_NEXT_SVG = '<svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><polygon points="5,4 16,12 5,20"/><rect x="16.7" y="4" width="2.8" height="16" rx="1"/></svg>';
  var MG_NEXT_SVG = '<svg width="22" height="22" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><polygon points="5,5 16,12 5,19"/><rect x="16.9" y="5" width="2.6" height="14" rx="1"/></svg>';
  var MYSERVER_BACK_SVG = '<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 12H5m7-7-7 7 7 7"/></svg>';
  var DEF_P3_BACK = MYSERVER_BACK_SVG;
  var DEF_DOCK_ICONS = [
    '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z"/></svg>',
    '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>',
    '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 8V6a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-6"/><path d="M2 12a9 9 0 0 1 8 8"/><path d="M2 16a5 5 0 0 1 4 4"/><line x1="2" y1="20" x2="2.01" y2="20"/></svg>',
    '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/><line x1="2" y1="14" x2="6" y2="14"/><line x1="10" y1="8" x2="14" y2="8"/><line x1="18" y1="16" x2="22" y2="16"/></svg>'
  ];
  var MG_DOCK_ICONS = [
    '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M3 10.5L12 3l9 7.5"/><path d="M5 9.8V19a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V9.8"/></svg>',
    '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="2.6"/><circle cx="18" cy="16" r="2.6"/></svg>',
    '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M2 16.1A5 5 0 0 1 5.9 20M2 12.05A9 9 0 0 1 9.95 20M2 8V6a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-6"/></svg>',
    '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><line x1="6" y1="20" x2="6" y2="14"/><line x1="6" y1="10" x2="6" y2="4"/><line x1="12" y1="20" x2="12" y2="11"/><line x1="12" y1="7" x2="12" y2="4"/><line x1="18" y1="20" x2="18" y2="16"/><line x1="18" y1="12" x2="18" y2="4"/><circle cx="6" cy="12" r="2"/><circle cx="12" cy="9" r="2"/><circle cx="18" cy="14" r="2"/></svg>'
  ];
  var DEF_SEARCH_ICO = '<svg class="mp-dock-search-ico" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m21 21-4.35-4.35"/></svg>';
  var MG_SEARCH_ICO = '<svg class="mp-dock-search-ico" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>';
  var CONTROL_THEME_KEY = 'myserver_music_control_theme';
  var SEEKBAR_STYLE_KEY = 'myserver_music_seekbar_style';
  var MG_COLOR_MODE_KEY = 'myserver_mg_color_mode';
  var MG_CUSTOM_HEX_KEY = 'myserver_mg_custom_hex';
  var MG_PILL_MODE_KEY = 'myserver_mg_pill_mode';
  var MG_PILL_HEX_KEY = 'myserver_mg_pill_hex';
  var controlTheme = 'default';
  var seekbarStyle = 'default';
  var mgColorMode = 'default';
  var mgCustomHex = '#A6D957';
  var mgPillMode = 'match';
  var mgPillHex = '#A6D957';
  var mgWaveRafId = 0;
  var mgWaveTimerId = 0;
  var mgWaveCssW = 0;
  var mgWaveResizeObs = null;
  var mgWaveObservedCanvas = null;
  var MG_WAVE_FRAME_MS = 33;
  var mgWaveAmp = 0;
  var mgWavePhase = 0;
  var mgWaveLastTs = 0;
  var mgRadialOpen = false;
  var mgRadialTrackIdx = -1;
  var mgRadialLpTimer = null;
  var mgRadialSuppressClickUntil = 0;
  var mgGlSupported = true;
  var mgGlRafId = 0;
  var mgGlLastTs = 0;
  var mgGlBurstUntil = 0;
  var mgGlR = { p1: null, p2: null, chrome: null };
  var mgNpPalette = {
    top: '#1D2227', mid: '#161A1E', low: '#12161B', deep: '#0E1217',
    accent: '#A6D957', priHex: '#A6D957', onPriHex: '#111D04',
    priRgb: [166, 217, 87], ctrlBgHex: '#232F1C',
    pcRgb255: [56, 79, 28], onPcHex: '#EEF8D8',
    pC: [0.22, 0.31, 0.11], pri: [0.651, 0.851, 0.341],
    hasDynamic: false, artSafe: false, artSrc: ''
  };
  var mgNpSampleToken = 0;
  var mgPress = Object.create(null);
  var mgPressed = Object.create(null);
  var mgPendingRel = Object.create(null);
  var mgSq = Object.create(null);
  var MG_MAX_SHAPES = 18;
  var MG_VS = 'attribute vec2 a_pos; void main() { gl_Position = vec4(a_pos,0.0,1.0); }';
  var MG_FS =
    'precision highp float;\n' +
    'uniform sampler2D u_bg; uniform vec2 u_res; uniform int u_count; uniform int u_opaque;\n' +
    'uniform vec2 u_centers[' + MG_MAX_SHAPES + ']; uniform vec2 u_halfSizes[' + MG_MAX_SHAPES + '];\n' +
    'uniform vec4 u_radii[' + MG_MAX_SHAPES + ']; uniform vec4 u_tints[' + MG_MAX_SHAPES + '];\n' +
    'uniform float u_merges[' + MG_MAX_SHAPES + ']; uniform float u_bevels[' + MG_MAX_SHAPES + ']; uniform float u_extrusions[' + MG_MAX_SHAPES + '];\n' +
    'uniform float u_strength, u_aberration, u_dpr;\n' +
    'float sdRoundedRect(vec2 p, vec2 hs, vec4 r) {\n' +
    '  vec2 s = p.x > 0.0 ? r.yz : r.xw;\n' +
    '  float cr = clamp(p.y > 0.0 ? s.y : s.x, 0.0, min(hs.x, hs.y));\n' +
    '  vec2 q = abs(p) - hs + cr;\n' +
    '  return -(length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - cr);\n' +
    '}\n' +
    'float smoothUnion(float a, float b, float k) {\n' +
    '  if (k <= 0.0) return max(a, b);\n' +
    '  float h = clamp(0.5 + 0.5 * (a - b) / k, 0.0, 1.0);\n' +
    '  return mix(b, a, h) + k * h * (1.0 - h);\n' +
    '}\n' +
    'float sceneSDF(vec2 pt, out float bv, out float ex) {\n' +
    '  float d=-1e5, nearest=-1e5, nm=0.0; bv=12.0*u_dpr; ex=4.0*u_dpr;\n' +
    '  for (int i=0; i<' + MG_MAX_SHAPES + '; i++) {\n' +
    '    if (i>=u_count) break;\n' +
    '    float di=sdRoundedRect(pt-u_centers[i], u_halfSizes[i], u_radii[i]);\n' +
    '    float m=u_merges[i]; float k=max(m, nm);\n' +
    '    float h = k<=0.0 ? (d>di ? 1.0 : 0.0) : clamp(0.5 + 0.5*(d-di)/k, 0.0, 1.0);\n' +
    '    bv = mix(u_bevels[i], bv, h); ex = mix(u_extrusions[i], ex, h);\n' +
    '    d = smoothUnion(d, di, k);\n' +
    '    if (di>nearest) { nearest=di; nm=m; }\n' +
    '  }\n' +
    '  return d;\n' +
    '}\n' +
    'float sceneSDFTint(vec2 pt, out vec4 tint, out float bv, out float ex) {\n' +
    '  float d=-1e5, nearest=-1e5, nm=0.0; tint=vec4(0.0); bv=12.0*u_dpr; ex=4.0*u_dpr;\n' +
    '  for (int i=0; i<' + MG_MAX_SHAPES + '; i++) {\n' +
    '    if (i>=u_count) break;\n' +
    '    float di=sdRoundedRect(pt-u_centers[i], u_halfSizes[i], u_radii[i]);\n' +
    '    float m=u_merges[i]; float k=max(m, nm);\n' +
    '    float h = k<=0.0 ? (d>di ? 1.0 : 0.0) : clamp(0.5 + 0.5*(d-di)/k, 0.0, 1.0);\n' +
    '    tint = mix(u_tints[i], tint, h);\n' +
    '    bv = mix(u_bevels[i], bv, h); ex = mix(u_extrusions[i], ex, h);\n' +
    '    d = smoothUnion(d, di, k);\n' +
    '    if (di>nearest) { nearest=di; nm=m; }\n' +
    '  }\n' +
    '  return d;\n' +
    '}\n' +
    'float sh(vec2 pt) { float bv, ex; float t=clamp(sceneSDF(pt,bv,ex)/max(1.0,bv),0.0,1.0); return ex*sqrt(1.0-(1.0-t)*(1.0-t)); }\n' +
    'vec3 sn(vec2 pt) { float e=2.0*u_dpr; return normalize(vec3(sh(pt-vec2(e,0.0))-sh(pt+vec2(e,0.0)), sh(pt-vec2(0.0,e))-sh(pt+vec2(0.0,e)), 2.0*e)); }\n' +
    'vec3 sbg(vec2 px) { return texture2D(u_bg, clamp(px/u_res,0.0,1.0)).rgb; }\n' +
    'void main() {\n' +
    '  vec2 pt=vec2(gl_FragCoord.x, u_res.y-gl_FragCoord.y);\n' +
    '  vec3 bg = sbg(pt);\n' +
    '  vec4 tint; float bv, ex; float d=sceneSDFTint(pt, tint, bv, ex);\n' +
    '  float mask=smoothstep(-1.0*u_dpr, 1.0*u_dpr, d);\n' +
    '  if (mask<=0.0) { gl_FragColor = u_opaque==1 ? vec4(bg,1.0) : vec4(0.0); return; }\n' +
    '  if (d>bv+2.0*u_dpr) {\n' +
    '    vec3 flatC = mix(bg, tint.rgb, tint.a);\n' +
    '    gl_FragColor = u_opaque==1 ? vec4(mix(bg,flatC,mask),1.0) : vec4(flatC, mask);\n' +
    '    return;\n' +
    '  }\n' +
    '  vec3 n=sn(pt), vd=vec3(0.0,0.0,1.0), rf=refract(vd,n,1.0/1.5);\n' +
    '  vec2 off=rf.xy*(u_strength*u_dpr), ab=rf.xy*(u_aberration*u_dpr);\n' +
    '  vec3 rc=vec3(sbg(pt+off+ab).r, sbg(pt+off).g, sbg(pt+off-ab).b);\n' +
    '  vec3 tc=mix(rc, tint.rgb, tint.a);\n' +
    '  float fr=pow(max(0.0,1.0-dot(n,vd)),1.0);\n' +
    '  float dir=pow(abs(dot(normalize(n.xy+vec2(1e-5,0.0)), vec2(cos(0.785398), sin(0.785398)))), 4.0);\n' +
    '  vec3 lit = clamp(tc + vec3(fr*(0.15+0.85*dir)), 0.0, 1.0);\n' +
    '  gl_FragColor = u_opaque==1 ? vec4(mix(bg,lit,mask),1.0) : vec4(lit, mask);\n' +
    '}\n';

  function MgSpring(v) { this.x = v; this.v = 0; this.t = v; }
  MgSpring.prototype.step = function (dt, k, z) {
    var w = Math.sqrt(k);
    var a = -k * (this.x - this.t) - 2 * z * w * this.v;
    this.v += a * dt;
    this.x += this.v * dt;
    if (Math.abs(this.t - this.x) < 0.0002 && Math.abs(this.v) < 0.0005) {
      this.x = this.t;
      this.v = 0;
    }
  };
  MgSpring.prototype.moving = function () {
    return Math.abs(this.t - this.x) > 0.0005 || Math.abs(this.v) > 0.001;
  };
  function mgGetPress(id) {
    if (!mgPress[id]) {
      mgPress[id] = new MgSpring(0);
      mgPressed[id] = false;
      mgPendingRel[id] = false;
      mgSq[id] = new MgSpring(0);
    }
    return mgPress[id];
  }
  var mgSrcChk = [new MgSpring(1), new MgSpring(0)];
  var mgChipChk = [new MgSpring(1), new MgSpring(0), new MgSpring(0), new MgSpring(0)];
  var mgFtItemW = [new MgSpring(72), new MgSpring(48), new MgSpring(48), new MgSpring(48)];
  var mgFtSelL = new MgSpring(4), mgFtSelR = new MgSpring(76);
  var mgFtFabPress = new MgSpring(0), mgFtPillShove = new MgSpring(0);
  var mgMcExp = new MgSpring(1);
  var mgMcRP = new MgSpring(0), mgMcPP = new MgSpring(0), mgMcFP = new MgSpring(0);
  var mgMcRS = new MgSpring(0), mgMcPS = new MgSpring(0), mgMcFS = new MgSpring(0);
  var mgMcRC = new MgSpring(48), mgMcPC = new MgSpring(48), mgMcFC = new MgSpring(48);
  var mgPcR = new MgSpring(0.22), mgPcG = new MgSpring(0.31), mgPcB = new MgSpring(0.11);
  var mgPrR = new MgSpring(0.651), mgPrG = new MgSpring(0.851), mgPrB = new MgSpring(0.341);
  var mgPtR = new MgSpring(0.22), mgPtG = new MgSpring(0.31), mgPtB = new MgSpring(0.11);
  var mgNpPcR = new MgSpring(0.22), mgNpPcG = new MgSpring(0.31), mgNpPcB = new MgSpring(0.11);
  var mgNpPrR = new MgSpring(0.651), mgNpPrG = new MgSpring(0.851), mgNpPrB = new MgSpring(0.341);
  var mgNpPtR = new MgSpring(0.22), mgNpPtG = new MgSpring(0.31), mgNpPtB = new MgSpring(0.11);
  var mgLastPlayingState = false;
  var REPEAT_SVG = '<polyline points="17 1 21 5 17 9"/><path d="M3 11V9a4 4 0 0 1 4-4h14"/><polyline points="7 23 3 19 7 15"/><path d="M21 13v2a4 4 0 0 1-4 4H3"/>';
  var REPEAT_ONE_SVG = '<path d="M17 1l4 4-4 4"/><path d="M3 11V9a4 4 0 0 1 4-4h14"/><path d="M7 23l-4-4 4-4"/><path d="M21 13v2a4 4 0 0 1-4 4H3"/><path d="M11 10.5l1.2-1v5"/>';
  var BUFFER_SVG = '<circle cx="12" cy="12" r="8" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-dasharray="32 18"/>';
  var NOTE_ICON_SVG = '<svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M9.2 6.6 Q9.2 5.4 10.4 5.15 L17.6 3.65 Q18.8 3.4 18.8 4.65 L18.8 14.9 A2.6 2.0 0 1 1 17.35 13.1 L17.35 6.3 L10.65 7.7 L10.65 16.7 A2.6 2.0 0 1 1 9.2 14.9 Z"/></svg>';
  var CURATED_MOTIF_SVGS = {
    'quick-mix': '<svg viewBox="0 0 120 120" fill="none" aria-hidden="true"><g transform="rotate(-11 58 60)"><rect x="20" y="20" width="76" height="76" rx="22" fill="#FFFFFF" fill-opacity="0.22" stroke="#FFFFFF" stroke-opacity="0.48" stroke-width="1.2"/></g><circle cx="63" cy="60" r="40" fill="#FFFFFF" fill-opacity="0.26" stroke="#FFFFFF" stroke-opacity="0.58" stroke-width="1.3"/><circle cx="63" cy="60" r="32.5" stroke="currentColor" stroke-opacity="0.16" stroke-width="1.2"/><circle cx="63" cy="60" r="25.5" stroke="currentColor" stroke-opacity="0.20" stroke-width="1.2" stroke-dasharray="18 10" stroke-linecap="round"/><circle cx="63" cy="60" r="19" fill="#FFFFFF" fill-opacity="0.52" stroke="#FFFFFF" stroke-opacity="0.72" stroke-width="1.2"/><path d="M60.5 67.8V53.6l11.5-2.5v13.8" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/><circle cx="57.3" cy="67.8" r="3.2" stroke="currentColor" stroke-width="2.3"/><circle cx="68.8" cy="65.0" r="3.2" stroke="currentColor" stroke-width="2.3"/><circle cx="66.2" cy="57.3" r="1.35" fill="currentColor"/><circle cx="96" cy="24" r="2.6" fill="#FFFFFF" fill-opacity="0.62"/></svg>',
    'liked-mix': '<svg viewBox="0 0 120 120" fill="none" aria-hidden="true"><g transform="rotate(10 62 60)"><rect x="25" y="22" width="74" height="74" rx="22" fill="#FFFFFF" fill-opacity="0.20" stroke="#FFFFFF" stroke-opacity="0.44" stroke-width="1.2"/></g><rect x="19" y="21" width="76" height="76" rx="24" fill="#FFFFFF" fill-opacity="0.34" stroke="#FFFFFF" stroke-opacity="0.62" stroke-width="1.3"/><path d="M57 74.8L54.4 72.4C45.3 64.1 39.2 58.6 39.2 51.9C39.2 46.4 43.5 42.1 49 42.1C52.1 42.1 55.1 43.6 57 46C58.9 43.6 61.9 42.1 65 42.1C70.5 42.1 74.8 46.4 74.8 51.9C74.8 58.6 68.7 64.1 59.6 72.4L57 74.8Z" fill="currentColor" fill-opacity="0.82"/><path d="M44.5 51.2C44.5 48.6 46.4 46.6 49 46.6" stroke="#FFFFFF" stroke-opacity="0.58" stroke-width="2" stroke-linecap="round"/><circle cx="94" cy="24" r="2.8" fill="#FFFFFF" fill-opacity="0.64"/><circle cx="13" cy="88" r="2.1" fill="#FFFFFF" fill-opacity="0.48"/></svg>',
    'recent-mix': '<svg viewBox="0 0 120 120" fill="none" aria-hidden="true"><circle cx="60" cy="60" r="41" fill="#FFFFFF" fill-opacity="0.28" stroke="#FFFFFF" stroke-opacity="0.62" stroke-width="1.3"/><circle cx="60" cy="60" r="33" stroke="currentColor" stroke-opacity="0.34" stroke-width="2" stroke-dasharray="148 60" stroke-linecap="round" transform="rotate(-118 60 60)"/><circle cx="60" cy="60" r="20" fill="#FFFFFF" fill-opacity="0.38" stroke="#FFFFFF" stroke-opacity="0.6" stroke-width="1.1"/><line x1="60" y1="31" x2="60" y2="34.5" stroke="currentColor" stroke-opacity="0.45" stroke-width="2.2" stroke-linecap="round"/><line x1="89" y1="60" x2="85.5" y2="60" stroke="currentColor" stroke-opacity="0.45" stroke-width="2.2" stroke-linecap="round"/><line x1="60" y1="89" x2="60" y2="85.5" stroke="currentColor" stroke-opacity="0.45" stroke-width="2.2" stroke-linecap="round"/><line x1="31" y1="60" x2="34.5" y2="60" stroke="currentColor" stroke-opacity="0.45" stroke-width="2.2" stroke-linecap="round"/><path d="M60 45V60L70.5 66.2" stroke="currentColor" stroke-width="3.6" stroke-linecap="round" stroke-linejoin="round"/><circle cx="60" cy="60" r="3.2" fill="currentColor"/><circle cx="91" cy="27" r="2.7" fill="#FFFFFF" fill-opacity="0.68"/></svg>'
  };

  var TRACKS = [];
  var initialized = false;
  var overlayEl = null;
  var isOverlayOpen = false;
  var isScanning = false;
  var scanRunSeq = 0;
  var hasScannedOnce = false;
  var curPhoneId = 'p1';
  var curIdx = -1;
  var curTime = 0;
  var curDuration = 0;
  var isPlaying = false;
  var isShuffle = false;
  var repeatModes = ['Off', 'All', 'One'];
  var repeatIdx = 0;
  var p1Filter = 'All';
  var P1_HOME_TRACK_CAP = 18;
  var p3Filter = 'All Music';
  var p3Sort = 'title';
  var targetTrackIdx = -1;
  var msTrackMarqueeTimer = null;
  var msConfirmOpen = false;
  var msConfirmOpenRafId = 0;
  var msConfirmCloseTimer = null;
  var msConfirmCallbacks = null;
  var sourceTab = 'server';
  var queueOrder = [];
  var originalQueueOrder = [];
  var lastShuffleOrderSig = '';
  var playlistTargetIdx = -1;
  var detailsTargetIdx = -1;
  var editMetaTargetIdx = -1;
  var editMetaSaving = false;
  var LOCAL_META_OVERRIDES_KEY = 'myserver_music_meta_overrides_v1';
  var LOCAL_LYRICS_CACHE_KEY = 'myserver_lyrics_cache_v2';
  var LOCAL_LYRICS_ROMAN_KEY = 'myserver_lyrics_romanize_v1';
  var LOCAL_LYRICS_ROMAN_BOTH_KEY = 'myserver_lyrics_roman_both_v1';
  var LOCAL_LYRICS_INLINE_KEY = 'myserver_lyrics_inline_v1';
  var p2LyricsMode = false;
  var p2StageLastActiveIdx = -1;
  var p2StageManualScrollUntil = 0;
  var lyricsRomanizeEnabled = false;
  var lyricsRomanWithOriginal = true;
  var lyricsInlineEnabled = true;
  try { lyricsRomanizeEnabled = localStorage.getItem(LOCAL_LYRICS_ROMAN_KEY) === '1'; } catch (_) {}
  try {
    var _rbRaw = localStorage.getItem(LOCAL_LYRICS_ROMAN_BOTH_KEY);
    if (_rbRaw === '0') lyricsRomanWithOriginal = false;
  } catch (_) {}
  try {
    var _ilRaw = localStorage.getItem(LOCAL_LYRICS_INLINE_KEY);
    if (_ilRaw === '0') lyricsInlineEnabled = false;
  } catch (_) {}
  var emStagedArtwork = { mode: 'keep', value: '', previewUrl: '' };
  var emOnlineCandidates = [];
  var LYRICS_PROVIDER_DEFS = [
    { id: 'lrclib', name: 'LRCLIB' },
    { id: 'lyricsplus', name: 'LyricsPlus' },
    { id: 'lrc_red', name: 'lrc.red' },
    { id: 'betterlyrics', name: 'BetterLyrics' },
    { id: 'unison', name: 'Unison' },
    { id: 'kugou', name: 'KuGou' },
    { id: 'netease', name: 'NetEase' },
    { id: 'lyrics_ovh', name: 'Lyrics.ovh' },
    { id: 'genius', name: 'Genius' }
  ];
  var lyricsConfig = {
    auto_fetch: true,
    save_lrc_sidecar: false,
    enabled_providers: ['lrclib', 'lyricsplus', 'lrc_red', 'betterlyrics', 'unison', 'kugou', 'netease', 'lyrics_ovh'],
    has_genius_token: false,
    loaded: false
  };
  var lyricsStateByKey = Object.create(null);
  var lyricsInFlightByKey = Object.create(null);
  var lyricsLastActiveLineIdx = -1;
  var lyricsManualScrollUntil = 0;
  var CURATED_MIX_CAP = 50;
  var curatedCards = Object.create(null);
  var curatedQuickCache = {
    server: { sig: '', indices: [] },
    phone: { sig: '', indices: [] }
  };
  var activeCuratedId = '';
  var albumCachedItems = [];
  var albumBaseSub = '';
  var albumSheetMeta = null;
  var activeQueueContext = null;
  var albumRenderLimit = LIST_BATCH_SIZE;
  var albumPreloadObserver = null;
  var lastP1PoolIndices = [];
  var lastP3PoolIndices = [];
  var miniSwipeSuppressClickUntil = 0;
  var playCounts = Object.create(null);
  var recentlyPlayedMap = Object.create(null);
  var eqEnabled = true;
  var eqPreset = 'Flat';
  var eqBands = [0, 0, 0, 0, 0];
  var bassBoost = 0;
  var playbackSpeed = 1;
  var replayGainEnabled = true;
  var skipSilenceEnabled = false;
  var gaplessEnabled = true;
  var crossfadeEnabled = false;
  var accountSyncSeq = 0;
  var accountStatePushTimer = null;
  var pendingAccountStatePatch = null;
  var accountMergeDoneSet = Object.create(null);
  var resettingAccount = false;
  var legacyRecoveredForKey = '';
  var sleepMode = 'off';
  var sleepRemaining = 0;
  var sleepTimer = null;
  var clearQueueArmed = false;
  var clearQueueTimer = null;
  var activeDockIdx = 0;
  var remoteDeviceId = 'phone';
  var remoteUiTicker = null;
  var remoteMirrorAnchorPos = 0;
  var remoteMirrorAnchorMonoMs = 0;
  var remoteCmdGuardUntil = 0;
  var lastStatusPushMonoMs = 0;
  var SYNC_DEVICE_ID_KEY = 'myserver_music_device_id';
  var syncDeviceId = '';
  var syncWs = null;
  var syncReconnectTimer = null;
  var syncReconnectAttempt = 0;
  var syncPingTimer = null;
  var syncStatusTimer = null;
  var syncClockOffsetMs = 0;
  var syncClockReady = false;
  var syncClockMonoOffsetMs = 0;
  var syncPingSamples = [];
  var syncRecentRtts = [];
  var syncLastBestRtt = Infinity;
  var syncMinRttMs = Infinity;
  var syncLastGoodPingMonoMs = 0;
  var syncLastWallMonoDeltaMs = null;
  var syncClockResetMonoMs = 0;
  var syncLastClockBurstMonoMs = 0;
  var syncLastWsRxWallMs = 0;
  var syncWsProbeTimer = null;
  var syncWakeGuardTs = 0;
  var syncReportedAsleep = false;
  var syncWakeRecalUntilMs = 0;
  var syncWakeCheckTimers = [];
  var syncAutoplayToastAt = 0;
  var syncPendingQueue = [];
  var syncDriftTimer = null;
  var syncHostBeatTimer = null;
  var syncCanPlayCleanup = null;
  var syncBarrierFallbackTimer = null;
  var syncLastReadyRev = 0;
  var syncDriftEma = null;
  var syncDriftTicks = 0;
  var syncRateHoldUntil = 0;
  var syncNextCatchUpAllowedAt = 0;
  var syncCatchUpInFlight = false;
  var syncCatchUpCleanup = null;
  var lastLocalRoomSeekTs = 0;
  var lastLocalRoomSeekPos = -1;
  var preloadAudioEl = null;
  var preloadNextTimer = null;
  var preloadedUrl = '';
  var SYNC_OFFSET_KEY = 'myserver_music_sync_offset_ms';
  var SYNC_ROOM_OFFSETS_KEY = 'myserver_music_room_offsets_v1';
  var SYNC_AUTO_DELAY_KEY = 'myserver_music_auto_delay_v1';
  var SYNC_OUTPUT_OFFSETS_KEY = 'myserver_music_output_offsets_v1';
  var syncManualOffsetMs = 0;
  var syncAutoDelayEnabled = loadAutoDelayPref();
  var syncOutputOffsetsMap = loadOutputOffsetsMap();
  var syncCurrentOutput = { kind: 'speaker', id: 'default', label: 'Default Output', defaultEstimateMs: 0 };
  var syncCalState = null;
  var pendingMicPermResolve = null;
  var audioOutputWatcherBound = false;
  var syncSavedRooms = [];
  var syncRoomOffsetsMap = loadRoomOffsetsMap();
  var lastAppliedOffsetRoomCode = '';
  var syncOwnDevices = [];
  var syncRoom = null;
  var syncPlayTimer = null;
  var syncAutoplayBlocked = false;
  var applyingRemoteSync = false;
  var ROOM_WEBAUDIO_MAX_BYTES = IS_IOS_SAFARI ? (45 * 1024 * 1024) : (70 * 1024 * 1024);
  var roomAudioCtx = null;
  var roomGainNode = null;
  var roomDacLatEma = null;
  var roomKeepaliveNode = null;
  var roomKeepaliveGain = null;
  var roomAndroidAnchorEl = null;
  var roomAndroidAnchorUrl = '';
  var roomAudioWasInterrupted = false;
  var roomAudioNeedsRecreate = false;
  var roomJoinInFlightUntil = 0;
  var roomBufSource = null;
  var roomBufActive = false;
  var roomBufPlaying = false;
  var roomBufScheduled = false;
  var roomBufStartCtxTime = 0;
  var roomBufOffset = 0;
  var roomBufActiveRate = 1;
  var roomBufDuration = 0;
  var roomBufTrackPath = '';
  var roomStreamFallbackNotified = false;
  var roomBufCache = [];
  var roomBufFetchCtrl = null;
  var roomBufLoadToken = 0;
  var roomBufSchedToken = 0;
  var roomBufLoadingPath = '';
  var roomBufDriftStreak = 0;
  var roomBufErrEma = null;
  var roomBufNextResyncAt = 0;
  var roomLastDriftMs = null;
  var roomAwaitingLocalEcho = false;
  var roomUiTicker = null;
  var roomOffsetLiveTimer = null;
  var lyricsVisible = true;
  var qualityModes = ['Original', '320k', '128k'];
  var qualityIdx = 0;
  var currentTheme = 'dark';
  var currentBgTheme = 'aurora';
  var currentBgOpacity = 0.44;
  var bgUserOverridden = false;
  var ambientInstances = [];
  var ambientByScreen = Object.create(null);
  var lastP2RepeatSvgKey = '';
  var lastP1MiniSvgKey = '';
  var lastP2PlaySvgKey = '';
  var lastP3PlaySvgKey = '';
  var lastP2LyricsTrioSig = '';
  var lastP2ElapsedText = '';
  var lastP2RemainText = '';
  var lastP2SeekPctStr = '';
  var lastP2SeekValStr = '';
  var lastP2SeekMaxStr = '';
  var lastMiniProgScaleStr = '';
  var lastMediaSessionMetaSig = '';
  var lastMediaSessionState = '';
  var lastMediaSessionPosTs = 0;
  var lastMediaSessionPosSig = '';
  var lastAccountLastPlayedPushTs = 0;
  var lastAccountLastPlayedKey = '';
  var overlaySettleTimer = null;
  var p2UnderSettleTimer = null;
  var themeObserver = null;
  var likedSet = Object.create(null);
  var msPlaylists = [];
  var serverScanFolders = [];
  var phoneScanFolders = [];
  var folderPickerSource = 'server';
  var folderPickerPath = '';
  var folderPickerDraft = [];
  var folderPickerSeq = 0;
  var folderPickerSingleOpts = null;
  var cacheJob = { timer: null, pct: 0 };
  var lastPlayedSaveTs = 0;
  var pendingResumeSeek = 0;
  var mediaSessionBound = false;
  var launchedFromFileManager = false;
  var folderPlaybackQueue = null;
  var p2ReturnPhoneId = 'p1';
  var p2OpenRafId = 0;
  var p2CloseTimer = null;
  var sheetCloseTimer = null;
  var sheetOpenRafId = 0;
  var p1SwitchTimer = null;
  var p3SwitchTimer = null;
  var screenEnterTimer = null;
  var mpDockSearchOpen = false;
  var mpSearchExpandTimer = null;
  var mpSearchCloseTimer = null;
  var mpKbPx = 0;
  var p1EnterTimer = null;
  var p3EnterTimer = null;
  var p4EnterTimer = null;
  var shellEnterTimer = null;
  var p1BackMorphTimer = null;
  var mpDockIconMorphTimer = null;
  var mpDockPillAnimTimer = null;
  var mpEnterOverlayTimer = null;
  var mpEnterNetTimer = null;
  var mgHeaderMorphStartTs = 0;
  var mgHeaderMorphMode = 'in';
  var p1RevealTimer = null;
  var p3RevealTimer = null;
  var closeOverlayTimer = null;
  var closeReturnAnimTimer = null;
  var isOverlayClosing = false;
  var miniDismissTimer = null;
  var miniDismissTrackIdx = -1;
  var miniDismissTrackKey = '';
  var isSeeking = false;
  var seekPreviewVal = 0;
  var isBuffering = false;
  var bufferTimer = null;
  var seekCommitGuardUntil = 0;
  var crossOriginRetryKey = '';
  var localMediaServerCfg = null;
  var localFallbackRetryKey = '';
  var serverAudioRetryKey = '';
  var serverAudioRetryTimer = null;
  function clearServerAudioRetry() {
    if (serverAudioRetryTimer) {
      clearTimeout(serverAudioRetryTimer);
      serverAudioRetryTimer = null;
    }
  }
  var localPlayReqSeq = 0;
  var trackTransitionKeepFgUntil = 0;
  var lastRenderedP2Key = '';
  var p2TrackAnimTimer = null;
  var P2_SWING_BASE_Y = 0;
  var P2_SWING_EXIT_DEG = 120;
  var P2_SWING_UNDER_SCALE = 0.962;
  var P2_SWING_EXIT_EASE = 'cubic-bezier(0.22, 1, 0.36, 1)';
  var P2_SWING_GRAVITY_EASE = 'cubic-bezier(0.32, 0.04, 0.72, 0.62)';
  var P2_SWING_SPRING_EASE = 'cubic-bezier(0.16, 1, 0.3, 1)';
  var lastP1ListHtml = '';
  var lastP1RailHtml = '';
  var lastP1PlHtml = '';
  var P2_SWING_EXIT_MS = 360;
  var P2_SWING_SNAP_MIN_MS = 180;
  var P2_SWING_SNAP_MAX_MS = 260;
  var P2_SWING_SNAP_EASE = 'cubic-bezier(0.22, 1, 0.36, 1)';
  var P2_SWING_META_OUT_MS = 190;
  var P2_SWING_META_IN_MS = 320;
  var P2_SWING_META_SHIFT_PX = 24;
  var P2_SWING_LOCK_PX = 5;
  var P2_SWING_COMMIT_PX = 56;
  var P2_SWING_FLICK_PX = 24;
  var P2_SWING_FLICK_VEL = 0.42;
  var P2_SWING_MAX_EXITS = 3;
  var P2_SWING_MAX_META_GHOSTS = 2;
  var p2SwingPose = { tx: 0, ty: 0, rot: 0, scale: 1 };
  var p2SwingLockedDir = 0;
  var p2SwingCanCommit = false;
  var p2SwingDragging = false;
  var p2SwingCardW = 0;
  var p2SwingCardH = 0;
  var p2SwingStageW = 0;
  var p2SwingSnapAnim = null;
  var p2SwingUnderScaleAnim = null;
  var p2SwingBounceAnim = null;
  var p2SwingExitCount = 0;
  var p2SwingZSeed = 30;
  var p2SwingSuppressSyncAnim = false;
  var p2MetaInAnim = null;
  var p2MetaSnapAnim = null;
  var p2MetaTx = 0;
  var p2MetaOpacity = 1;
  var p2TitleMarqueeTimer = null;
  var p2TitleLastMeasured = '';
  var p2PreloadedCoverMap = Object.create(null);
  var p2PreloadedCoverKeys = [];
  var p2PreloadedBackdropMap = Object.create(null);
  var p2SwingOpacity = 1;
  var p2SwingDragRafId = 0;
  var p2SwingPendingDx = 0;
  var p2BgActiveSlot = 0;
  var p2BgCurrentSrc = '';
  var p2BgLoadToken = 0;
  var p2PaletteCanvas = null;
  var p2PaletteDeferTimer = null;
  var p2DeferredSelectTimer = null;
  var p3CachedItems = [];
  var p3AlbumsByKey = Object.create(null);
  var p3BatchKind = 'tracks';
  var p3CacheSig = '';
  var p3DataRev = 0;
  var p3RenderLimit = LIST_BATCH_SIZE;
  var p3PreloadObserver = null;
  var dockSearchHits = [];
  var dockSearchRenderLimit = LIST_BATCH_SIZE;
  var overlaySearchHits = [];
  var overlaySearchRenderLimit = LIST_BATCH_SIZE;
  var searchPreloadObserver = null;
  var queueRenderLimit = LIST_BATCH_SIZE;
  var queuePreloadObserver = null;
  var queueDragBound = false;
  var activeQueueDragCleanup = null;
  var isQueueDragging = false;
  var queueDragDropTimer = null;
  var pendingQueueRerender = false;
  var failedCoverSet = Object.create(null);
  var failedCoverCount = 0;
  var scanCachedAt = 0;
  var scanCacheFolderSig = '';
  var idbCacheLoaded = false;
  var notifDismissed = false;
  var lastNativeNotifTs = 0;
  var lastNativeNotifSig = '';
  var lastStateEmitTs = 0;
  var lastStateEmitSig = '';

  var audioEl = null;
  var audioCtx = null;
  var eqCtxIdleTimer = null;
  var mediaSource = null;
  var bassFilter = null;
  var eqGainNode = null;
  var eqNodes = [];
  var localAudioVolume = 1;
  var roomVolLastNonZero = { master: 100, devices: Object.create(null), saved: Object.create(null) };
  var roomVolSendTimers = Object.create(null);

  function $(id) {
    return document.getElementById(id);
  }

  function setToggle(id, val) {
    var el = $(id);
    if (!el) return;
    el.classList.toggle('is-on', Boolean(val));
    el.setAttribute('aria-checked', String(Boolean(val)));
  }

  function escapeHtml(str) {
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function fmt(sec) {
    sec = Math.max(0, Math.floor(Number(sec) || 0));
    var m = Math.floor(sec / 60);
    var s = sec % 60;
    return m + ':' + (s < 10 ? '0' : '') + s;
  }

  function getExt(name) {
    var s = String(name || '');
    var dot = s.lastIndexOf('.');
    return dot >= 0 ? s.slice(dot).toLowerCase() : '';
  }

  function isAudioFile(name) {
    return AUDIO_EXTS.indexOf(getExt(name)) !== -1;
  }

  function isCoverImageName(name) {
    return COVER_IMAGE_RE.test(String(name || '').trim());
  }

  function getParentDir(pathStr) {
    var s = String(pathStr || '').replace(/\/+$/, '');
    var idx = s.lastIndexOf('/');
    return idx >= 0 ? s.slice(0, idx) : '';
  }

  function parseTrackName(filename, parentFolder, source) {
    var base = String(filename || '').replace(/\.[^.]+$/, '').replace(/_/g, ' ').trim();
    var artist = parentFolder || (source === 'phone' ? 'Phone Storage' : 'Server Storage');
    var title = base || String(filename || 'Untitled');
    var sep = base.indexOf(' - ');
    if (sep > 0 && sep < base.length - 3) {
      artist = base.slice(0, sep).trim();
      title = base.slice(sep + 3).trim();
    }
    var ext = getExt(filename).replace('.', '').toUpperCase() || 'AUDIO';
    return { title: title, artist: artist, metaArtist: artist, format: ext };
  }

  function getStableServerScope() {
    try {
      if (typeof getActiveServerScopeKey === 'function') {
        var hostScope = String(getActiveServerScopeKey() || '').trim();
        if (hostScope) return hostScope;
      }
    } catch (_) {}
    try {
      if (window.MyServerAndroidUI && typeof window.MyServerAndroidUI.getActiveServerId === 'function') {
        var aid = String(window.MyServerAndroidUI.getActiveServerId() || '').trim();
        if (aid) return aid.replace(/[^a-zA-Z0-9_-]/g, '_');
      }
    } catch (_) {}
    var raw = '';
    try {
      raw = (typeof backendOrigin !== 'undefined' && backendOrigin) ? String(backendOrigin) : String(window.location.host || 'local');
    } catch (_) {
      raw = 'local';
    }
    return raw.replace(/^https?:\/\//i, '').replace(/\/+$/, '').replace(/[^a-zA-Z0-9._-]/g, '_') || 'local';
  }

  function getCurrentUserStorageTag() {
    var usr = 'anon';
    try {
      if (typeof currentUser !== 'undefined' && currentUser) {
        usr = String(currentUser).trim().toLowerCase() || 'anon';
      }
    } catch (_) {}
    return usr.replace(/[^a-zA-Z0-9._-]/g, '_') || 'anon';
  }

  function getStorageKey(suffix) {
    return 'myserver_music_' + suffix + '_' + getStableServerScope() + '_' + getCurrentUserStorageTag();
  }

  function recoverLegacyLocalStorageKeys() {
    var usrTag = getCurrentUserStorageTag();
    var scopeTag = getStableServerScope();
    var runKey = scopeTag + '|' + usrTag;
    if (legacyRecoveredForKey === runKey) return;
    legacyRecoveredForKey = runKey;
    if (typeof localStorage === 'undefined' || !localStorage || typeof localStorage.length !== 'number') return;
    var suffixes = ['likes', 'playlists', 'play_counts', 'server_folders', 'phone_folders', 'last_played', 'recently_played', 'audio_prefs'];
    var hostNoProto = '';
    try {
      hostNoProto = String(window.location.host || '').replace(/[^a-zA-Z0-9._-]/g, '_');
    } catch (_) {}
    var keysToRemove = [];
    for (var s = 0; s < suffixes.length; s++) {
      var suf = suffixes[s];
      var targetKey = getStorageKey(suf);
      var existing = null;
      try { existing = localStorage.getItem(targetKey); } catch (_) {}
      var hasTarget = Boolean(existing && existing !== '[]' && existing !== '{}' && existing !== 'null');
      var prefix = 'myserver_music_' + suf + '_';
      var endTag = '_' + usrTag;
      for (var i = 0; i < localStorage.length; i++) {
        var k = localStorage.key(i);
        if (!k || k === targetKey || k.indexOf(prefix) !== 0) continue;
        if (k.slice(-endTag.length) !== endTag) continue;
        var mid = k.slice(prefix.length, k.length - endTag.length);
        var isEphemeralLoopback = /^https?___127\.0\.0\.1_\d+$/.test(mid);
        var isProtoMatch = Boolean(hostNoProto && (mid === 'http___' + hostNoProto || mid === 'https___' + hostNoProto));
        if (!isEphemeralLoopback && !isProtoMatch) continue;
        var val = null;
        try { val = localStorage.getItem(k); } catch (_) {}
        if (!hasTarget && val && val !== '[]' && val !== '{}' && val !== 'null') {
          try {
            localStorage.setItem(targetKey, val);
            hasTarget = true;
          } catch (_) {}
        }
        if (isEphemeralLoopback) keysToRemove.push(k);
      }
    }
    for (var ri = 0; ri < keysToRemove.length; ri++) {
      try { localStorage.removeItem(keysToRemove[ri]); } catch (_) {}
    }
  }

  function getAudioPrefsSnapshot() {
    return {
      eq_enabled: Boolean(eqEnabled),
      eq_preset: String(eqPreset || 'Flat'),
      eq_bands: eqBands.slice(0, 5).map(function (v) {
        var n = Math.round(Number(v) || 0);
        return Math.max(-12, Math.min(12, n));
      }),
      bass_boost: Math.max(0, Math.min(12, Math.round(Number(bassBoost) || 0))),
      playback_speed: Number(playbackSpeed) || 1,
      repeat_idx: Math.max(0, Math.min(2, Math.floor(Number(repeatIdx) || 0))),
      is_shuffle: Boolean(isShuffle),
      quality_idx: Math.max(0, Math.min(2, Math.floor(Number(qualityIdx) || 0))),
      replay_gain: Boolean(replayGainEnabled),
      skip_silence: Boolean(skipSilenceEnabled),
      gapless: Boolean(gaplessEnabled),
      crossfade: Boolean(crossfadeEnabled)
    };
  }

  function syncAudioPrefsUi() {
    var eqTog = $('msToggleEq');
    if (eqTog) {
      eqTog.classList.toggle('is-on', eqEnabled);
      eqTog.setAttribute('aria-checked', String(eqEnabled));
    }
    var eqGrid = $('msEqBands');
    if (eqGrid) eqGrid.classList.toggle('is-disabled', !eqEnabled);
    var bassSl = $('msBassSlider');
    if (bassSl) bassSl.value = String(bassBoost);
    var bassVal = $('msBassVal');
    if (bassVal) bassVal.textContent = '+' + bassBoost + ' dB';
    var spVal = $('msSpeedVal');
    if (spVal) spVal.textContent = playbackSpeed + 'x';
    if (overlayEl) {
      overlayEl.querySelectorAll('[data-speed]').forEach(function (b) {
        b.classList.toggle('is-lime', Number(b.dataset.speed) === Number(playbackSpeed));
      });
    }
    var qBadge = $('profileQualityBadge');
    if (qBadge) qBadge.textContent = qualityModes[qualityIdx] || 'Original';
    setToggle('msToggleReplayGain', replayGainEnabled);
    setToggle('msToggleSkipSilence', skipSilenceEnabled);
    setToggle('msToggleGapless', gaplessEnabled);
    setToggle('msToggleCrossfade', crossfadeEnabled);
    var eqSheet = $('msEqSheet');
    if (eqSheet && !eqSheet.hidden) renderEqControls();
    if (audioEl) {
      try { audioEl.playbackRate = playbackSpeed; } catch (_) {}
    }
    if (roomBufSource && roomBufSource.playbackRate) {
      setRoomBufRateAnchored(playbackSpeed);
    }
    syncEqNodes();
    syncMoreFxIndicator();
  }

  function applyAudioPrefs(prefs, opts) {
    if (!prefs || typeof prefs !== 'object') return;
    var skipSave = Boolean(opts && opts.skipSave);
    if (typeof prefs.eq_enabled === 'boolean') eqEnabled = prefs.eq_enabled;
    if (typeof prefs.eq_preset === 'string' && prefs.eq_preset) eqPreset = prefs.eq_preset;
    if (Array.isArray(prefs.eq_bands) && prefs.eq_bands.length === 5) {
      eqBands = prefs.eq_bands.map(function (v) {
        return Math.max(-12, Math.min(12, Math.round(Number(v) || 0)));
      });
    }
    if (prefs.bass_boost !== undefined) {
      bassBoost = Math.max(0, Math.min(12, Math.round(Number(prefs.bass_boost) || 0)));
    }
    if (prefs.playback_speed !== undefined) {
      var sp = Number(prefs.playback_speed);
      if (Number.isFinite(sp) && sp >= 0.5 && sp <= 2) playbackSpeed = sp;
    }
    if (prefs.repeat_idx !== undefined) {
      var ri = Math.floor(Number(prefs.repeat_idx));
      if (Number.isFinite(ri) && ri >= 0 && ri <= 2) repeatIdx = ri;
    }
    if (typeof prefs.is_shuffle === 'boolean') {
      if (prefs.is_shuffle !== isShuffle) {
        setShuffleMode(prefs.is_shuffle, { skipSave: true });
      }
    }
    if (prefs.quality_idx !== undefined) {
      var qi = Math.floor(Number(prefs.quality_idx));
      if (Number.isFinite(qi) && qi >= 0 && qi < qualityModes.length) qualityIdx = qi;
    }
    if (typeof prefs.replay_gain === 'boolean') replayGainEnabled = prefs.replay_gain;
    if (typeof prefs.skip_silence === 'boolean') skipSilenceEnabled = prefs.skip_silence;
    if (typeof prefs.gapless === 'boolean') gaplessEnabled = prefs.gapless;
    if (typeof prefs.crossfade === 'boolean') crossfadeEnabled = prefs.crossfade;
    if (initialized) syncAudioPrefsUi();
    if (!skipSave) saveAudioPrefs();
  }

  function loadAudioPrefsLocal() {
    try {
      var raw = localStorage.getItem(getStorageKey('audio_prefs'));
      if (!raw) return;
      var parsed = JSON.parse(raw);
      if (parsed && typeof parsed === 'object') {
        applyAudioPrefs(parsed, { skipSave: true });
      }
    } catch (_) {}
  }

  function saveAudioPrefs(opts) {
    var snap = getAudioPrefsSnapshot();
    try {
      localStorage.setItem(getStorageKey('audio_prefs'), JSON.stringify(snap));
    } catch (_) {}
    if (!(opts && opts.skipRemote)) {
      scheduleAccountStatePush({ audio_prefs: snap }, false);
    }
  }

  function canSyncMusicAccount() {
    try {
      if (resettingAccount) return false;
      if (typeof authFetch !== 'function') return false;
      if (typeof backendOrigin === 'undefined' || !backendOrigin) return false;
      var usr = (typeof currentUser !== 'undefined' && currentUser) ? String(currentUser).trim() : '';
      if (!usr) return false;
      var tok = '';
      if (typeof authToken !== 'undefined' && authToken) tok = String(authToken);
      else if (window.authToken) tok = String(window.authToken);
      else {
        try { tok = localStorage.getItem('myserver_auth_token') || ''; } catch (_) {}
      }
      return Boolean(tok);
    } catch (_) {
      return false;
    }
  }

  function musicLibraryApiFetch(subPath, opts) {
    if (!canSyncMusicAccount()) return Promise.resolve(null);
    var url = String(backendOrigin).replace(/\/+$/, '') + '/api/v1/music-library' + subPath;
    var reqOpts = opts ? Object.assign({}, opts) : {};
    if (reqOpts.body && typeof reqOpts.body !== 'string') {
      reqOpts.body = JSON.stringify(reqOpts.body);
      reqOpts.headers = Object.assign({ 'Content-Type': 'application/json' }, reqOpts.headers || {});
    }
    return authFetch(url, reqOpts).then(function (res) {
      if (!res || !res.ok) return null;
      return res.json().catch(function () { return null; });
    }).catch(function () { return null; });
  }

  function pushFavoriteToggleToServer(trackKey, isFav) {
    if (!trackKey || trackKey.indexOf('server:') !== 0) return;
    musicLibraryApiFetch('/favorites/toggle', {
      method: 'POST',
      body: { track_key: trackKey, favorite: Boolean(isFav) }
    });
  }

  function pushPlaylistUpsertToServer(pl) {
    if (!pl || typeof pl !== 'object') return;
    musicLibraryApiFetch('/playlists', {
      method: 'POST',
      body: {
        id: pl.id || undefined,
        name: pl.name || 'Untitled Playlist',
        tracks: Array.isArray(pl.tracks) ? pl.tracks : []
      }
    }).then(function (data) {
      if (data && data.playlist && data.playlist.id) {
        var idx = msPlaylists.findIndex(function (x) { return x && x.id === pl.id; });
        if (idx >= 0) {
          msPlaylists[idx].id = data.playlist.id;
          savePlaylists();
        }
      }
    });
  }

  function pushPlaylistDeleteToServer(plId) {
    if (!plId) return;
    musicLibraryApiFetch('/playlists/' + encodeURIComponent(String(plId)), {
      method: 'DELETE'
    });
  }

  function pushPlayEventToServer(trackKey, playedAtMs) {
    if (!trackKey || trackKey.indexOf('server:') !== 0) return;
    musicLibraryApiFetch('/play-event', {
      method: 'POST',
      body: { track_key: trackKey, played_at: Math.floor(playedAtMs || Date.now()) }
    });
  }

  function flushAccountStatePatch() {
    if (accountStatePushTimer) {
      clearTimeout(accountStatePushTimer);
      accountStatePushTimer = null;
    }
    if (!pendingAccountStatePatch) return;
    var patch = pendingAccountStatePatch;
    pendingAccountStatePatch = null;
    if (!canSyncMusicAccount()) return;
    musicLibraryApiFetch('/state', {
      method: 'PUT',
      body: patch
    });
  }

  function scheduleAccountStatePush(patch, immediate) {
    if (!patch || !canSyncMusicAccount()) return;
    if (!pendingAccountStatePatch) pendingAccountStatePatch = Object.create(null);
    Object.keys(patch).forEach(function (k) {
      pendingAccountStatePatch[k] = patch[k];
    });
    if (immediate) {
      flushAccountStatePatch();
      return;
    }
    if (accountStatePushTimer) clearTimeout(accountStatePushTimer);
    accountStatePushTimer = setTimeout(function () {
      accountStatePushTimer = null;
      flushAccountStatePatch();
    }, 400);
  }

  function saveLocalLikesOnly() {
    p3DataRev++;
    p3CacheSig = '';
    try {
      localStorage.setItem(getStorageKey('likes'), JSON.stringify(Object.keys(likedSet).filter(function (k) { return likedSet[k]; })));
    } catch (_) {}
  }

  function saveLocalStatsOnly() {
    try {
      localStorage.setItem(getStorageKey('play_counts'), JSON.stringify(playCounts));
    } catch (_) {}
    try {
      localStorage.setItem(getStorageKey('recently_played'), JSON.stringify(recentlyPlayedMap));
    } catch (_) {}
  }

  function collectLocalServerLegacyPayload() {
    var favs = Object.keys(likedSet).filter(function (k) { return likedSet[k] && k.indexOf('server:') === 0; });
    var pls = msPlaylists.filter(function (p) { return p && typeof p === 'object'; });
    var pcs = {};
    Object.keys(playCounts).forEach(function (k) {
      if (k.indexOf('server:') === 0 && playCounts[k] > 0) pcs[k] = playCounts[k];
    });
    var rps = {};
    Object.keys(recentlyPlayedMap).forEach(function (k) {
      if (k.indexOf('server:') === 0 && recentlyPlayedMap[k] > 0) rps[k] = recentlyPlayedMap[k];
    });
    var lp = loadLastPlayed();
    var srvLp = (lp && lp.key && lp.key.indexOf('server:') === 0) ? lp : null;
    var hasAny = Boolean(favs.length || pls.length || Object.keys(pcs).length || Object.keys(rps).length || srvLp || serverScanFolders.length);
    if (!hasAny) return null;
    return {
      favorites: favs,
      playlists: pls,
      play_counts: pcs,
      recently_played: rps,
      last_played: srvLp,
      server_folders: serverScanFolders.slice(),
      audio_prefs: getAudioPrefsSnapshot()
    };
  }

  function applyServerLibraryState(data) {
    if (!data || typeof data !== 'object') return;
    var nextLikes = Object.create(null);
    Object.keys(likedSet).forEach(function (k) {
      if (likedSet[k] && k.indexOf('phone:') === 0) nextLikes[k] = true;
    });
    if (Array.isArray(data.favorites)) {
      data.favorites.forEach(function (k) {
        if (k) nextLikes[String(k)] = true;
      });
    }
    likedSet = nextLikes;
    saveLocalLikesOnly();

    if (Array.isArray(data.playlists)) {
      msPlaylists = data.playlists.map(function (pl) {
        return {
          id: String((pl && pl.id) || ('pl_' + Date.now())),
          name: String((pl && pl.name) || 'Untitled Playlist'),
          tracks: Array.isArray(pl && pl.tracks) ? pl.tracks.slice() : []
        };
      });
      savePlaylists();
    }

    var nextCounts = Object.create(null);
    Object.keys(playCounts).forEach(function (k) {
      if (k.indexOf('phone:') === 0 && playCounts[k] > 0) nextCounts[k] = playCounts[k];
    });
    if (data.play_counts && typeof data.play_counts === 'object') {
      Object.keys(data.play_counts).forEach(function (k) {
        var n = Math.floor(Number(data.play_counts[k]) || 0);
        if (n > 0) nextCounts[k] = n;
      });
    }
    playCounts = nextCounts;

    var nextRecent = Object.create(null);
    Object.keys(recentlyPlayedMap).forEach(function (k) {
      if (k.indexOf('phone:') === 0 && recentlyPlayedMap[k] > 0) nextRecent[k] = recentlyPlayedMap[k];
    });
    if (Array.isArray(data.recently_played)) {
      data.recently_played.forEach(function (item) {
        if (item && item.key && Number(item.played_at) > 0) {
          nextRecent[String(item.key)] = Math.floor(Number(item.played_at));
        }
      });
    }
    recentlyPlayedMap = nextRecent;
    saveLocalStatsOnly();

    if (Array.isArray(data.server_folders)) {
      var nextSrv = normalizeScanFolderList(data.server_folders, 'server');
      if (nextSrv.join('|') !== serverScanFolders.join('|')) {
        serverScanFolders = nextSrv;
        saveScanFolders({ skipRemote: true });
        syncFolderSettingsBadges();
        clearTrackCache();
        if (hasScannedOnce) {
          rescanLibrary(false, { forceRestart: true });
        }
      }
    }

    if (data.last_played && data.last_played.key) {
      try {
        localStorage.setItem(getStorageKey('last_played'), JSON.stringify({
          key: String(data.last_played.key),
          time: Math.max(0, Number(data.last_played.time) || 0)
        }));
      } catch (_) {}
      if (curIdx < 0 && TRACKS.length) {
        var lpIdx = TRACKS.findIndex(function (t) { return t.key === data.last_played.key; });
        if (lpIdx >= 0) {
          curIdx = lpIdx;
          curTime = Math.max(0, Number(data.last_played.time) || 0);
          pendingResumeSeek = curTime;
        }
      }
    }

    if (data.audio_prefs && typeof data.audio_prefs === 'object') {
      applyAudioPrefs(data.audio_prefs, { skipSave: true });
      saveAudioPrefs({ skipRemote: true });
    }

    for (var ti = 0; ti < TRACKS.length; ti++) {
      if (TRACKS[ti] && TRACKS[ti].key) {
        TRACKS[ti].liked = Boolean(likedSet[TRACKS[ti].key]);
      }
    }
    p3DataRev++;
    p3CacheSig = '';
    if (initialized) {
      renderLists();
      syncNowPlaying();
    }
  }

  function syncAccountMusicLibrary(force) {
    if (!canSyncMusicAccount()) return Promise.resolve(false);
    var reqSeq = ++accountSyncSeq;
    var reqScopeKey = getStableServerScope() + '|' + getCurrentUserStorageTag();
    return musicLibraryApiFetch('/state').then(function (data) {
      if (reqSeq !== accountSyncSeq || (getStableServerScope() + '|' + getCurrentUserStorageTag()) !== reqScopeKey) {
        return false;
      }
      if (!data || data.status !== 'ok') return false;
      var serverEmpty = (
        (!Array.isArray(data.favorites) || !data.favorites.length) &&
        (!Array.isArray(data.playlists) || !data.playlists.length) &&
        (!data.play_counts || !Object.keys(data.play_counts).length) &&
        (!Array.isArray(data.recently_played) || !data.recently_played.length) &&
        (!Array.isArray(data.server_folders) || !data.server_folders.length) &&
        !data.last_played
      );
      if (serverEmpty && !accountMergeDoneSet[reqScopeKey]) {
        var legacyPayload = collectLocalServerLegacyPayload();
        accountMergeDoneSet[reqScopeKey] = true;
        if (legacyPayload) {
          return musicLibraryApiFetch('/merge', {
            method: 'POST',
            body: legacyPayload
          }).then(function (merged) {
            if (reqSeq !== accountSyncSeq || (getStableServerScope() + '|' + getCurrentUserStorageTag()) !== reqScopeKey) {
              return false;
            }
            if (merged && merged.status === 'ok') {
              applyServerLibraryState(merged);
              return true;
            }
            return false;
          });
        }
      }
      applyServerLibraryState(data);
      return true;
    }).catch(function () { return false; });
  }

  function loadUserPrefs() {
    recoverLegacyLocalStorageKeys();
    likedSet = Object.create(null);
    try {
      var rawLikes = localStorage.getItem(getStorageKey('likes'));
      if (rawLikes) {
        var arr = JSON.parse(rawLikes);
        if (Array.isArray(arr)) arr.forEach(function (k) { likedSet[String(k)] = true; });
      }
    } catch (_) {}
    msPlaylists = [];
    try {
      var rawPl = localStorage.getItem(getStorageKey('playlists'));
      if (rawPl) {
        var pls = JSON.parse(rawPl);
        if (Array.isArray(pls)) msPlaylists = pls;
      }
    } catch (_) {}
    playCounts = Object.create(null);
    try {
      var rawCounts = localStorage.getItem(getStorageKey('play_counts'));
      if (rawCounts) {
        var parsedCounts = JSON.parse(rawCounts);
        if (parsedCounts && typeof parsedCounts === 'object') {
          Object.keys(parsedCounts).forEach(function (k) {
            var n = Number(parsedCounts[k]);
            if (Number.isFinite(n) && n > 0) playCounts[k] = Math.floor(n);
          });
        }
      }
    } catch (_) {}
    recentlyPlayedMap = Object.create(null);
    try {
      var rawRec = localStorage.getItem(getStorageKey('recently_played'));
      if (rawRec) {
        var parsedRec = JSON.parse(rawRec);
        if (parsedRec && typeof parsedRec === 'object') {
          Object.keys(parsedRec).forEach(function (k) {
            var ts = Number(parsedRec[k]);
            if (Number.isFinite(ts) && ts > 0) recentlyPlayedMap[k] = Math.floor(ts);
          });
        }
      }
    } catch (_) {}
    serverScanFolders = [];
    try {
      var rawSrvFolders = localStorage.getItem(getStorageKey('server_folders'));
      if (rawSrvFolders) {
        var parsedSrv = JSON.parse(rawSrvFolders);
        if (Array.isArray(parsedSrv)) {
          serverScanFolders = normalizeScanFolderList(parsedSrv, 'server');
        }
      }
    } catch (_) {}
    phoneScanFolders = [];
    try {
      var rawPhFolders = localStorage.getItem(getStorageKey('phone_folders'));
      if (rawPhFolders) {
        var parsedPh = JSON.parse(rawPhFolders);
        if (Array.isArray(parsedPh)) {
          phoneScanFolders = normalizeScanFolderList(parsedPh, 'phone');
        }
      }
    } catch (_) {}
    loadAudioPrefsLocal();
    syncFolderSettingsBadges();
  }

  function saveScanFolders(opts) {
    try {
      localStorage.setItem(getStorageKey('server_folders'), JSON.stringify(serverScanFolders));
      localStorage.setItem(getStorageKey('phone_folders'), JSON.stringify(phoneScanFolders));
    } catch (_) {}
    if (!(opts && opts.skipRemote)) {
      scheduleAccountStatePush({ server_folders: serverScanFolders.slice() }, true);
    }
  }

  function syncFolderSettingsBadges() {
    var srvBadge = $('profileServerFoldersBadge');
    if (srvBadge) {
      srvBadge.textContent = serverScanFolders.length
        ? (serverScanFolders.length + (serverScanFolders.length === 1 ? ' folder' : ' folders'))
        : 'Auto';
    }
    var phBadge = $('profilePhoneFoldersBadge');
    if (phBadge) {
      phBadge.textContent = phoneScanFolders.length
        ? (phoneScanFolders.length + (phoneScanFolders.length === 1 ? ' folder' : ' folders'))
        : 'Default';
    }
  }

  function normalizeScanFolderList(list, src) {
    if (!Array.isArray(list)) return [];
    var out = [];
    var seen = Object.create(null);
    for (var i = 0; i < list.length; i++) {
      var raw = String(list[i] || '').trim();
      if (!raw) continue;
      var norm = normalizeTrackPath(raw, src === 'phone' ? 'phone' : 'server');
      if (src !== 'phone') norm = norm.replace(/^\/+|\/+$/g, '');
      if (!norm || (src !== 'phone' && norm === '.')) continue;
      if (src === 'phone' && norm === '/') continue;
      if (!seen[norm]) {
        seen[norm] = true;
        out.push(norm);
      }
    }
    return out;
  }

  function isPathInScanFolders(relPath, folders, src) {
    if (!Array.isArray(folders) || !folders.length) return true;
    var normFile = normalizeTrackPath(relPath || '', src === 'phone' ? 'phone' : 'server');
    if (src !== 'phone') normFile = normFile.replace(/^\/+|\/+$/g, '').toLowerCase();
    if (!normFile) return false;
    for (var i = 0; i < folders.length; i++) {
      var normDir = normalizeTrackPath(folders[i] || '', src === 'phone' ? 'phone' : 'server');
      if (src !== 'phone') normDir = normDir.replace(/^\/+|\/+$/g, '').toLowerCase();
      if (!normDir) continue;
      if (normFile === normDir || normFile.indexOf(normDir + '/') === 0) return true;
    }
    return false;
  }

  function getFolderSignature() {
    return normalizeScanFolderList(serverScanFolders, 'server').join('|') + '||' + normalizeScanFolderList(phoneScanFolders, 'phone').join('|');
  }

  function buildTrackCoverUrl(src, filePath, mtime, coverPath) {
    var origin = getDirectServerOrigin();
    if (coverPath) {
      if (src === 'phone') return '/_local_media?path=' + encodeURIComponent(coverPath);
      if (origin) {
        var scUrl = origin + '/api/v1/storage/thumbnail?path=' + encodeURIComponent(coverPath) + '&size=256&v=4';
        return typeof withAuthToken === 'function' ? withAuthToken(scUrl) : scUrl;
      }
      return '';
    }
    if (!filePath) return '';
    var mParam = (Number(mtime) > 0) ? ('&m=' + encodeURIComponent(String(Math.floor(Number(mtime))))) : '';
    if (src === 'phone') {
      return '/_local_audio_art?path=' + encodeURIComponent(filePath) + '&size=256' + mParam;
    }
    if (origin) {
      var artUrl = origin + '/api/v1/storage/thumbnail?path=' + encodeURIComponent(filePath) + '&size=256' + mParam + '&v=4';
      return typeof withAuthToken === 'function' ? withAuthToken(artUrl) : artUrl;
    }
    return '';
  }

  function getActiveCoverUrl(t) {
    if (!t || !t.coverUrl) return '';
    if (failedCoverSet[t.coverUrl]) return '';
    return t.coverUrl;
  }

  function getTargetHdCoverSize() {
    if (!IS_IOS_SAFARI) return 1280;
    var dpr = Math.max(1, Number(window.devicePixelRatio) || 1);
    var cssW = isP2DesktopLayout() ? 360 : 304;
    return (cssW * dpr <= 768) ? 768 : 1280;
  }

  function getHdCoverUrl(t) {
    var base = getActiveCoverUrl(t);
    if (!base) return '';
    var isThumb = base.indexOf('/api/v1/storage/thumbnail?') !== -1 || base.indexOf('/_local_audio_art?') !== -1;
    var targetSize = getTargetHdCoverSize();
    var targetParam = 'size=' + targetSize;
    if (isThumb && /size=\d+\b/.test(base) && base.indexOf(targetParam) === -1) {
      var hd = base.replace(/size=\d+\b/, targetParam);
      if (!failedCoverSet[hd]) return hd;
    }
    return base;
  }

  function getBackdropCoverUrl(t) {
    return getActiveCoverUrl(t);
  }

  function getActiveP2BackdropImg() {
    return p2BgActiveSlot === 1 ? $('p2ArtImgB') : $('p2ArtImg');
  }

  function isP2DesktopLayout() {
    return Boolean(
      window.matchMedia &&
      (window.matchMedia('(min-width: 880px)').matches ||
       window.matchMedia('(orientation: landscape) and (max-height: 540px) and (min-width: 500px)').matches)
    );
  }

  function markCoverFailed(url) {
    if (!url || failedCoverSet[url]) return;
    if (failedCoverCount > 1500) {
      failedCoverSet = Object.create(null);
      failedCoverCount = 0;
    }
    failedCoverSet[url] = true;
    failedCoverCount++;
  }

  function getDirectServerOrigin() {
    var direct = (typeof window.__MYSERVER_ACTIVE_SERVER_URL__ === 'string' && window.__MYSERVER_ACTIVE_SERVER_URL__)
      ? String(window.__MYSERVER_ACTIVE_SERVER_URL__)
      : '';
    var fallback = (typeof backendOrigin !== 'undefined' && backendOrigin) ? String(backendOrigin) : '';
    return (direct || fallback).replace(/\/+$/, '');
  }

  function buildServerStreamUrl(filePath, overrideToken) {
    var origin = getDirectServerOrigin();
    if (!origin || !filePath) return '';
    var u = origin + '/api/v1/storage/stream?path=' + encodeURIComponent(filePath) + '&full_range=1';
    if (overrideToken) return u + '&token=' + encodeURIComponent(String(overrideToken));
    return typeof withAuthToken === 'function' ? withAuthToken(u) : u;
  }

  function getLocalMediaServerConfig() {
    if (localMediaServerCfg && localMediaServerCfg.baseUrl && localMediaServerCfg.token) {
      return localMediaServerCfg;
    }
    try {
      if (window.MyServerNativeAndroid && typeof window.MyServerNativeAndroid.getLocalMediaServerConfig === 'function') {
        var parsed = JSON.parse(window.MyServerNativeAndroid.getLocalMediaServerConfig() || '{}');
        if (parsed && parsed.baseUrl && parsed.token) {
          localMediaServerCfg = {
            baseUrl: String(parsed.baseUrl).replace(/\/+$/, ''),
            token: String(parsed.token)
          };
          return localMediaServerCfg;
        }
      }
    } catch (_) {}
    return null;
  }

  function buildLocalMediaStreamUrl(filePath, useWebViewFallback) {
    if (!filePath) return '';
    if (!useWebViewFallback) {
      var cfg = getLocalMediaServerConfig();
      if (cfg && cfg.baseUrl && cfg.token) {
        return cfg.baseUrl + '/_local_media?path=' + encodeURIComponent(filePath) + '&t=' + encodeURIComponent(cfg.token);
      }
    }
    var origin = (typeof window !== 'undefined' && window.location && window.location.origin && window.location.origin !== 'null')
      ? String(window.location.origin).replace(/\/+$/, '')
      : '';
    return origin + '/_local_media?path=' + encodeURIComponent(filePath);
  }

  function resolveAbsUrl(url) {
    var s = String(url || '');
    if (!s) return '';
    try {
      if (typeof URL === 'function' && typeof window !== 'undefined' && window.location && window.location.href) {
        return new URL(s, window.location.href).href;
      }
    } catch (_) {}
    return s;
  }

  function stripRetryParam(u) {
    return String(u || '')
      .replace(/([?&])_r=\d+(&?)/g, function (_, p1, p2) {
        if (p1 === '?' && p2) return '?';
        if (p1 === '&' && p2) return '&';
        return '';
      })
      .replace(/[?&]$/, '');
  }

  function isSameAudioSrc(el, targetUrl) {
    if (!el || !targetUrl) return false;
    var attr = el.getAttribute ? (el.getAttribute('src') || '') : '';
    if (!attr) return false;
    return stripRetryParam(resolveAbsUrl(el.src || attr)) === stripRetryParam(resolveAbsUrl(targetUrl));
  }

  function buildStreamUrlForTrack(src, filePath) {
    if (src === 'phone') return buildLocalMediaStreamUrl(filePath, false);
    return buildServerStreamUrl(filePath, '');
  }

  function syncAudioPreloadMode() {
    if (!audioEl) return;
    var curTr = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
    audioEl.preload = ((syncRoom && syncRoom.code) || (curTr && curTr.source === 'phone')) ? 'auto' : 'metadata';
  }

  function schedulePreloadNextTrack() {
    if (preloadNextTimer) { clearTimeout(preloadNextTimer); preloadNextTimer = null; }
    preloadNextTimer = setTimeout(function () {
      preloadNextTimer = null;
      if (!isPlaying || curIdx < 0 || !isOverlayOpen) return;
      var pool = getPlaybackPool();
      if (!pool || pool.length < 2) return;
      var pos = pool.indexOf(curIdx);
      if (pos < 0) return;
      var nextIdx = pool[(pos + 1) % pool.length];
      var nt = TRACKS[nextIdx];
      if (!nt || nt.source !== 'server' || !nt.streamUrl) return;
      if (syncRoom && syncRoom.code && !isRoomHost()) return;
      if (nt.streamUrl === preloadedUrl) return;
      if (typeof Audio === 'undefined') return;
      try {
        if (!preloadAudioEl) {
          preloadAudioEl = new Audio();
          preloadAudioEl.muted = true;
          preloadAudioEl.preload = 'auto';
        }
        preloadedUrl = nt.streamUrl;
        preloadAudioEl.src = nt.streamUrl;
        preloadAudioEl.load();
      } catch (_) {}
    }, 900);
  }

  function syncCacheBadge() {
    var cacheBadge = $('profileCacheBadge');
    if (!cacheBadge) return;
    if (!TRACKS.length) {
      cacheBadge.textContent = 'Empty';
      return;
    }
    cacheBadge.textContent = TRACKS.length + (TRACKS.length === 1 ? ' track' : ' tracks');
  }

  function openMusicIdb() {
    return new Promise(function (resolve) {
      if (typeof indexedDB === 'undefined') { resolve(null); return; }
      try {
        var req = indexedDB.open(IDB_NAME, 1);
        req.onupgradeneeded = function () {
          try {
            var db = req.result;
            if (!db.objectStoreNames.contains(IDB_STORE)) db.createObjectStore(IDB_STORE);
          } catch (_) {}
        };
        req.onsuccess = function () { resolve(req.result); };
        req.onerror = function () { resolve(null); };
      } catch (_) {
        resolve(null);
      }
    });
  }

  function normalizeTrackPath(rawPath, source) {
    var p = String(rawPath || '').replace(/\\/g, '/').trim();
    if (!p) return '';
    try {
      if (typeof p.normalize === 'function') p = p.normalize('NFC');
    } catch (_) {}
    p = p.replace(/\/+/g, '/');
    if (source === 'phone') {
      p = p.replace(/^\/sdcard(?=\/|$)/i, '/storage/emulated/0');
      p = p.replace(/^\/storage\/self\/primary(?=\/|$)/i, '/storage/emulated/0');
      p = p.replace(/\/+$/g, '');
      return p || '/';
    }
    p = p.replace(/^\.\//, '').replace(/^\/+|\/+$/g, '');
    return p;
  }

  function getTrackBasenameLower(path) {
    var clean = String(path || '').replace(/\\/g, '/').replace(/\/+$/g, '');
    var idx = clean.lastIndexOf('/');
    var base = idx >= 0 ? clean.slice(idx + 1) : clean;
    try {
      if (typeof base.normalize === 'function') base = base.normalize('NFC');
    } catch (_) {}
    return base.trim().toLowerCase();
  }

  function preferPhoneTrackPath(aPath, bPath) {
    var aLow = String(aPath || '').toLowerCase();
    var bLow = String(bPath || '').toLowerCase();
    var aScore = aLow.indexOf('/music/') !== -1 ? 3 : (aLow.indexOf('/albums/') !== -1 ? 2 : (aLow.indexOf('/download/') !== -1 ? 0 : 1));
    var bScore = bLow.indexOf('/music/') !== -1 ? 3 : (bLow.indexOf('/albums/') !== -1 ? 2 : (bLow.indexOf('/download/') !== -1 ? 0 : 1));
    if (bScore !== aScore) return bScore > aScore;
    return false;
  }

  function dedupeTrackList(arr) {
    if (!Array.isArray(arr) || arr.length <= 1) return Array.isArray(arr) ? arr.slice() : [];
    var out = [];
    var byKey = Object.create(null);
    var byFileSig = Object.create(null);
    for (var i = 0; i < arr.length; i++) {
      var t = arr[i];
      if (!t || !t.path) continue;
      var src = t.source === 'phone' ? 'phone' : 'server';
      var normPath = normalizeTrackPath(t.path, src);
      if (!normPath) continue;
      var normKey = src + ':' + normPath;
      t.path = normPath;
      t.key = normKey;
      if (byKey[normKey] !== undefined) continue;
      var sz = Number(t.size) || 0;
      var base = getTrackBasenameLower(normPath);
      if (src === 'phone' && sz > 0 && base) {
        var fSig = 'phone|' + base + '|' + sz;
        if (byFileSig[fSig] !== undefined) {
          var prevIdx = byFileSig[fSig];
          if (preferPhoneTrackPath(out[prevIdx].path, normPath)) {
            delete byKey[out[prevIdx].key];
            out[prevIdx] = t;
            byKey[normKey] = prevIdx;
          }
          continue;
        }
        byFileSig[fSig] = out.length;
      }
      byKey[normKey] = out.length;
      out.push(t);
    }
    return out;
  }

  function collapseCrossSourceDuplicates(items) {
    if (!Array.isArray(items) || items.length <= 1 || !IS_ANDROID_HOST) return items;
    var serverByBaseSize = Object.create(null);
    var serverByMeta = Object.create(null);
    var normTxt = function (s) {
      var v = String(s || '').trim().toLowerCase();
      try { if (typeof v.normalize === 'function') v = v.normalize('NFC'); } catch (_) {}
      return v.replace(/\s+/g, ' ');
    };
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      if (!it || !it.t || it.t.source !== 'server') continue;
      var sz = Number(it.t.size) || 0;
      var base = getTrackBasenameLower(it.t.path);
      if (sz > 0 && base) {
        serverByBaseSize[base + '|' + sz] = it;
      }
      var nt = normTxt(it.t.title);
      var na = normTxt(it.t.metaArtist || it.t.artist);
      if (nt && na && na !== 'unknown artist' && na !== 'server music' && na !== 'phone music') {
        var mk = nt + '|' + na;
        if (!serverByMeta[mk]) serverByMeta[mk] = [];
        serverByMeta[mk].push(it);
      }
    }
    var out = [];
    for (var j = 0; j < items.length; j++) {
      var cur = items[j];
      if (!cur || !cur.t) continue;
      if (cur.t.source === 'phone') {
        var psz = Number(cur.t.size) || 0;
        var pbase = getTrackBasenameLower(cur.t.path);
        if (psz > 0 && pbase && serverByBaseSize[pbase + '|' + psz]) {
          continue;
        }
        var pnt = normTxt(cur.t.title);
        var pna = normTxt(cur.t.metaArtist || cur.t.artist);
        if (psz > 0 && pnt && pna && serverByMeta[pnt + '|' + pna]) {
          var cand = serverByMeta[pnt + '|' + pna];
          var matchedMeta = false;
          for (var c = 0; c < cand.length; c++) {
            var csz = Number(cand[c].t.size) || 0;
            if (csz > 0 && Math.abs(csz - psz) <= 2048) {
              matchedMeta = true;
              break;
            }
          }
          if (matchedMeta) continue;
        }
      }
      out.push(cur);
    }
    return out;
  }

  function hydrateSlimTracks(arr) {
    if (!Array.isArray(arr)) return [];
    var localOvr = readLocalMetaOverrides();
    var out = [];
    for (var i = 0; i < arr.length; i++) {
      var it = arr[i];
      if (!it || !it.key || !it.path) continue;
      var src = it.source === 'phone' ? 'phone' : 'server';
      if (src === 'phone' && !IS_ANDROID_HOST) continue;
      var normPath = normalizeTrackPath(it.path, src);
      if (!normPath) continue;
      var normKey = src + ':' + normPath;
      var mtime = Number(it.mtime) || 0;
      var coverPath = String(it.coverPath || '');
      var phOvr = (src === 'phone' && localOvr && (localOvr[normKey] || localOvr[String(it.key)])) ? (localOvr[normKey] || localOvr[String(it.key)]) : null;
      var coverUrl = (phOvr && typeof phOvr.customCover === 'string')
        ? phOvr.customCover
        : buildTrackCoverUrl(src, normPath, mtime, coverPath);
      out.push({
        key: normKey,
        title: String(it.title || 'Untitled'),
        artist: String(it.artist || ''),
        metaArtist: String(it.metaArtist || it.artist || ''),
        metaAlbum: String(it.metaAlbum || ''),
        albumArtist: String(it.albumArtist || ''),
        trackNo: Number(it.trackNo) || 0,
        discNo: Number(it.discNo) || 0,
        year: Number(it.year) || 0,
        genre: String(it.genre || ''),
        composer: String(it.composer || ''),
        comment: String(it.comment || ''),
        rawLyrics: String(it.rawLyrics || ''),
        metaOverride: Boolean(it.metaOverride),
        tagsHydrated: Boolean(it.tagsHydrated),
        format: String(it.format || 'AUDIO'),
        folder: String(it.folder || ''),
        parentDir: String(it.parentDir || ''),
        path: normPath,
        size: Number(it.size) || 0,
        mtime: mtime,
        source: src,
        streamUrl: buildStreamUrlForTrack(src, normPath),
        coverUrl: coverUrl,
        coverPath: coverPath,
        duration: Number(it.duration) || 0,
        liked: Boolean(likedSet[normKey] || likedSet[String(it.key)]),
        downloaded: src === 'phone' || Boolean(it.downloaded),
        lyrics: it.rawLyrics ? String(it.rawLyrics).split(/\r?\n/).map(function (ln) { return ln.trim(); }).filter(Boolean) : []
      });
    }
    return dedupeTrackList(out);
  }

  function slimTracksForCache(maxCount) {
    return TRACKS.slice(0, maxCount).map(function (t) {
      return {
        key: t.key,
        title: t.title,
        artist: t.artist,
        metaArtist: t.metaArtist,
        metaAlbum: t.metaAlbum || '',
        albumArtist: t.albumArtist || '',
        trackNo: t.trackNo || 0,
        discNo: t.discNo || 0,
        year: t.year || 0,
        genre: t.genre || '',
        composer: t.composer || '',
        comment: t.comment || '',
        rawLyrics: t.rawLyrics || '',
        metaOverride: Boolean(t.metaOverride),
        tagsHydrated: Boolean(t.tagsHydrated),
        format: t.format,
        folder: t.folder,
        parentDir: t.parentDir,
        path: t.path,
        size: t.size || 0,
        mtime: t.mtime || 0,
        source: t.source,
        coverPath: t.coverPath || '',
        duration: t.duration || 0,
        downloaded: Boolean(t.downloaded)
      };
    });
  }

  function saveTrackCache() {
    scanCachedAt = Date.now();
    scanCacheFolderSig = getFolderSignature();
    var payload = {
      version: 2,
      cachedAt: scanCachedAt,
      folderSig: scanCacheFolderSig,
      tracks: slimTracksForCache(10000)
    };
    openMusicIdb().then(function (db) {
      if (!db) return;
      try {
        var tx = db.transaction(IDB_STORE, 'readwrite');
        tx.objectStore(IDB_STORE).put(payload, getStorageKey('library_v2'));
      } catch (_) {}
    }).catch(function () {});
    try {
      var small = {
        version: 2,
        cachedAt: scanCachedAt,
        folderSig: scanCacheFolderSig,
        tracks: slimTracksForCache(400)
      };
      localStorage.setItem(getStorageKey('track_cache_v1'), JSON.stringify(small));
    } catch (_) {}
    syncCacheBadge();
  }

  function clearTrackCache() {
    scanCachedAt = 0;
    scanCacheFolderSig = '';
    p3DataRev++;
    p3CacheSig = '';
    curatedQuickCache = {
      server: { sig: '', indices: [] },
      phone: { sig: '', indices: [] }
    };
    failedCoverSet = Object.create(null);
    failedCoverCount = 0;
    try { localStorage.removeItem(getStorageKey('track_cache_v1')); } catch (_) {}
    openMusicIdb().then(function (db) {
      if (!db) return;
      try {
        var tx = db.transaction(IDB_STORE, 'readwrite');
        tx.objectStore(IDB_STORE).delete(getStorageKey('library_v2'));
      } catch (_) {}
    }).catch(function () {});
    syncCacheBadge();
  }

  function loadTrackCache() {
    try {
      var raw = localStorage.getItem(getStorageKey('track_cache_v1'));
      if (!raw) return [];
      var parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) {
        return hydrateSlimTracks(parsed);
      }
      if (parsed && Array.isArray(parsed.tracks)) {
        scanCachedAt = Number(parsed.cachedAt) || 0;
        scanCacheFolderSig = String(parsed.folderSig || '');
        return hydrateSlimTracks(parsed.tracks);
      }
    } catch (_) {}
    return [];
  }

  function loadTrackCacheIdbAsync() {
    return openMusicIdb().then(function (db) {
      if (!db) return null;
      return new Promise(function (resolve) {
        try {
          var tx = db.transaction(IDB_STORE, 'readonly');
          var req = tx.objectStore(IDB_STORE).get(getStorageKey('library_v2'));
          req.onsuccess = function () {
            var res = req.result;
            if (!res || !Array.isArray(res.tracks)) { resolve(null); return; }
            resolve({
              cachedAt: Number(res.cachedAt) || 0,
              folderSig: String(res.folderSig || ''),
              tracks: hydrateSlimTracks(res.tracks)
            });
          };
          req.onerror = function () { resolve(null); };
        } catch (_) {
          resolve(null);
        }
      });
    });
  }

  function isScanCacheFresh() {
    if (!TRACKS.length || !scanCachedAt) return false;
    if (scanCacheFolderSig !== getFolderSignature()) return false;
    return (Date.now() - scanCachedAt) < SCAN_CACHE_TTL_MS;
  }

  function saveLikes() {
    saveLocalLikesOnly();
  }

  function savePlaylists() {
    try {
      localStorage.setItem(getStorageKey('playlists'), JSON.stringify(msPlaylists));
    } catch (_) {}
  }

  function savePlayCounts() {
    try {
      localStorage.setItem(getStorageKey('play_counts'), JSON.stringify(playCounts));
    } catch (_) {}
  }

  function saveRecentlyPlayed() {
    try {
      localStorage.setItem(getStorageKey('recently_played'), JSON.stringify(recentlyPlayedMap));
    } catch (_) {}
  }

  function loadLastPlayed() {
    try {
      var raw = localStorage.getItem(getStorageKey('last_played'));
      if (!raw) return null;
      var obj = JSON.parse(raw);
      if (obj && typeof obj.key === 'string' && obj.key) {
        return { key: obj.key, time: Math.max(0, Number(obj.time) || 0) };
      }
    } catch (_) {}
    return null;
  }

  function saveLastPlayed(force) {
    if (resettingAccount) return;
    if (curIdx < 0 || !TRACKS[curIdx] || !TRACKS[curIdx].key) return;
    var now = Date.now();
    if (!force && now - lastPlayedSaveTs < 4000) return;
    lastPlayedSaveTs = now;
    var payload = {
      key: TRACKS[curIdx].key,
      time: Math.max(0, Math.floor(curTime || 0))
    };
    try {
      localStorage.setItem(getStorageKey('last_played'), JSON.stringify(payload));
    } catch (_) {}
    if (payload.key.indexOf('server:') === 0) {
      if (force || payload.key !== lastAccountLastPlayedKey || (now - lastAccountLastPlayedPushTs) >= 30000) {
        lastAccountLastPlayedPushTs = now;
        lastAccountLastPlayedKey = payload.key;
        scheduleAccountStatePush({
          last_played: { key: payload.key, time: payload.time, updated_at: now }
        }, Boolean(force));
      }
    }
  }

  function updateP1TopScrim() {
    var scrim = $('p1TopScrim');
    if (scrim) {
      if (curPhoneId !== 'p1') {
        scrim.classList.remove('is-scrolled');
      } else {
        var scroller = overlayEl ? overlayEl.querySelector('#phone-p1 .p1-scroll') : null;
        scrim.classList.toggle('is-scrolled', Boolean(scroller && scroller.scrollTop > 12));
      }
    }
    var p3Scrim = $('p3TopScrim');
    if (p3Scrim) {
      if (curPhoneId !== 'p3') {
        p3Scrim.classList.remove('is-scrolled');
      } else {
        var p3Scroller = overlayEl ? overlayEl.querySelector('#phone-p3 .p3-scroll') : null;
        p3Scrim.classList.toggle('is-scrolled', Boolean(p3Scroller && p3Scroller.scrollTop > 12));
      }
    }
    var p4Scrim = $('p4TopScrim');
    if (p4Scrim) {
      if (curPhoneId !== 'settings') {
        p4Scrim.classList.remove('is-scrolled');
      } else {
        var p4Scroller = overlayEl ? overlayEl.querySelector('#phone-settings .p3-scroll') : null;
        p4Scrim.classList.toggle('is-scrolled', Boolean(p4Scroller && p4Scroller.scrollTop > 12));
      }
    }
  }

  function getPlaybackState() {
    var t = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
    var dur = t ? (Number(t.duration) || curDuration || 0) : 0;
    var pos = t ? Math.max(0, Math.min(dur > 0 ? dur : Math.max(0, curTime), Number(curTime) || 0)) : 0;
    var pct = dur > 0 ? Math.max(0, Math.min(100, Math.round((pos / dur) * 100))) : 0;
    return {
      hasTrack: Boolean(t),
      dismissed: Boolean(notifDismissed),
      key: t ? t.key : '',
      title: t ? t.title : '',
      artist: t ? t.artist : '',
      album: t ? (t.metaAlbum || t.folder || (t.source === 'phone' ? 'Phone Library' : 'Server Library')) : '',
      source: t ? t.source : 'server',
      path: t ? t.path : '',
      format: t ? t.format : '',
      coverUrl: t ? getActiveCoverUrl(t) : '',
      duration: dur,
      position: pos,
      pct: pct,
      speed: playbackSpeed || 1,
      playing: Boolean(t && isPlaying),
      buffering: Boolean(t && isBuffering)
    };
  }

  function emitMusicState(force) {
    var st = getPlaybackState();
    var sig = st.hasTrack + '|' + st.dismissed + '|' + st.key + '|' + (st.playing ? 1 : 0) + '|' + st.coverUrl + '|' + Math.floor(st.duration);
    var now = Date.now();
    if (!force && sig === lastStateEmitSig && (now - lastStateEmitTs) < 900) return;
    lastStateEmitSig = sig;
    lastStateEmitTs = now;
    try {
      window.dispatchEvent(new CustomEvent('myserver-music-state', { detail: st }));
    } catch (_) {}
  }

  function syncNativeMusicNotification(force) {
    if (!window.MyServerNativeAndroid || typeof window.MyServerNativeAndroid.updateMusicNotification !== 'function') return;
    var st = getPlaybackState();
    if (!st.hasTrack || st.dismissed) {
      if (lastNativeNotifSig !== 'none') {
        lastNativeNotifSig = 'none';
        try {
          if (typeof window.MyServerNativeAndroid.clearMusicNotification === 'function') {
            window.MyServerNativeAndroid.clearMusicNotification();
          }
        } catch (_) {}
      }
      return;
    }
    var inActiveRoom = Boolean(syncRoom && syncRoom.code);
    var inTransition = Date.now() < trackTransitionKeepFgUntil;
    var keepFg = Boolean((inActiveRoom && (syncRoom.is_playing || syncRoom.awaiting_ready || isPlaying)) || isPlaying || inTransition);
    var effectivePlaying = Boolean(st.playing || (inActiveRoom && syncRoom.is_playing && syncRoom.awaiting_ready) || inTransition);
    var needWifiLock = Boolean(inActiveRoom || st.source !== 'phone');
    var sig = st.key + '|' + (effectivePlaying ? 1 : 0) + '|' + (keepFg ? 1 : 0) + '|' + (needWifiLock ? 1 : 0) + '|' + st.coverUrl + '|' + Math.floor(st.duration) + '|' + st.speed;
    var now = Date.now();
    if (!force && sig === lastNativeNotifSig && (now - lastNativeNotifTs) < 5000) return;
    lastNativeNotifSig = sig;
    lastNativeNotifTs = now;
    var tok = '';
    try {
      if (typeof authToken !== 'undefined' && authToken) tok = String(authToken);
    } catch (_) {}
    try {
      window.MyServerNativeAndroid.updateMusicNotification(JSON.stringify({
        hasTrack: true,
        key: st.key,
        title: st.title,
        artist: st.artist,
        album: st.album,
        source: st.source,
        path: st.path,
        coverUrl: st.coverUrl,
        authToken: tok,
        duration: st.duration,
        position: st.position,
        speed: st.speed,
        playing: effectivePlaying,
        keepForeground: keepFg,
        needWifiLock: needWifiLock
      }));
    } catch (_) {}
  }

  function handleNativeMediaAction(action, arg) {
    var act = String(action || '').toLowerCase();
    if (act === 'play') {
      if (!TRACKS.length) return;
      setPlaying(true);
    } else if (act === 'pause') {
      setPlaying(false);
    } else if (act === 'toggle') {
      setPlaying(!isPlaying);
    } else if (act === 'next') {
      nextTrack();
    } else if (act === 'prev') {
      prevTrack();
    } else if (act === 'seek') {
      var pos = Math.max(0, Number(arg) || 0);
      if (audioEl && curIdx >= 0) {
        try { audioEl.currentTime = pos; } catch (_) {}
      }
      curTime = pos;
      saveLastPlayed(true);
      syncNowPlaying();
      syncNativeMusicNotification(true);
      emitMusicState(true);
    } else if (act === 'stop') {
      notifDismissed = true;
      stopAndroidRoomMediaAnchor();
      if (audioEl) {
        try { audioEl.pause(); } catch (_) {}
      }
      isPlaying = false;
      saveLastPlayed(true);
      syncNowPlaying();
      syncNativeMusicNotification(true);
      emitMusicState(true);
    }
  }

  function syncMediaSession(forcePos) {
    var t = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
    var activeCover = t ? getActiveCoverUrl(t) : '';
    syncNativeMusicNotification(false);
    emitMusicState(false);
    if (typeof navigator === 'undefined' || !navigator.mediaSession) return;
    try {
      if (typeof MediaMetadata !== 'undefined') {
        var albumName = t ? (t.metaAlbum || t.folder || 'My-Server Music') : '';
        var metaSig = t ? (t.key + '|' + t.title + '|' + t.artist + '|' + albumName + '|' + activeCover) : 'none';
        if (metaSig !== lastMediaSessionMetaSig) {
          lastMediaSessionMetaSig = metaSig;
          navigator.mediaSession.metadata = t ? new MediaMetadata({
            title: t.title,
            artist: t.artist,
            album: albumName,
            artwork: activeCover ? [{ src: activeCover, sizes: '512x512' }] : []
          }) : null;
        }
      }
    } catch (_) {}
    try {
      var nextState = !t ? 'none' : (isPlaying ? 'playing' : 'paused');
      if (nextState !== lastMediaSessionState) {
        lastMediaSessionState = nextState;
        navigator.mediaSession.playbackState = nextState;
      }
    } catch (_) {}
    try {
      var dur = t ? (Number(t.duration) || curDuration || 0) : 0;
      if (t && dur > 0 && typeof navigator.mediaSession.setPositionState === 'function') {
        var rate = playbackSpeed || 1;
        var posSig = t.key + '|' + (isPlaying ? 1 : 0) + '|' + Math.floor(dur) + '|' + rate;
        var nowMs = Date.now();
        if (forcePos === true || posSig !== lastMediaSessionPosSig || (nowMs - lastMediaSessionPosTs) >= 5000) {
          lastMediaSessionPosSig = posSig;
          lastMediaSessionPosTs = nowMs;
          navigator.mediaSession.setPositionState({
            duration: dur,
            playbackRate: rate,
            position: Math.max(0, Math.min(curTime || 0, dur))
          });
        }
      } else if (!t) {
        lastMediaSessionPosSig = '';
        lastMediaSessionPosTs = 0;
      }
    } catch (_) {}
  }

  function bindMediaSessionHandlers() {
    if (mediaSessionBound || typeof navigator === 'undefined' || !navigator.mediaSession) return;
    if (typeof navigator.mediaSession.setActionHandler !== 'function') return;
    mediaSessionBound = true;
    var handlers = {
      play: function () { setPlaying(true); },
      pause: function () { setPlaying(false); },
      previoustrack: function () { prevTrack(); },
      nexttrack: function () { nextTrack(); },
      seekto: function (details) {
        if (!details || typeof details.seekTime !== 'number') return;
        var pos = Math.max(0, details.seekTime);
        if (!applyingRemoteSync && syncRoom && syncRoom.code) {
          sendUnifiedRoomSeek(pos);
          return;
        }
        if (audioEl && curIdx >= 0) audioEl.currentTime = pos;
        curTime = pos;
        saveLastPlayed(true);
        syncNowPlaying();
      }
    };
    Object.keys(handlers).forEach(function (act) {
      try { navigator.mediaSession.setActionHandler(act, handlers[act]); } catch (_) {}
    });
  }

  function readHostAmbientPrefs() {
    var theme = 'aurora';
    var opacity = 0.44;
    try {
      var rawTheme = localStorage.getItem('myserver_bg_theme');
      if (rawTheme && Object.prototype.hasOwnProperty.call(BG_LABELS, rawTheme)) {
        theme = rawTheme;
      }
    } catch (_) {}
    try {
      var rawOpacity = localStorage.getItem('myserver_bg_opacity');
      if (rawOpacity !== null && rawOpacity !== '') {
        var num = parseFloat(rawOpacity);
        if (Number.isFinite(num)) {
          if (num > 1) num = num / 100;
          opacity = Math.max(0.10, Math.min(0.85, num));
        }
      }
    } catch (_) {}
    return { theme: theme, opacity: opacity };
  }

  function syncAmbientPrefsFromHost(force) {
    if (bgUserOverridden && !force) return;
    var prefs = readHostAmbientPrefs();
    currentBgTheme = prefs.theme;
    currentBgOpacity = prefs.opacity;
    var bgBadge = $('profileBgBadge');
    if (bgBadge) bgBadge.textContent = BG_LABELS[currentBgTheme] || currentBgTheme;
    var bgSel = $('profileBgSelect');
    if (bgSel) bgSel.value = currentBgTheme;
    updateAllAmbient({ theme: currentBgTheme, opacity: currentBgOpacity });
  }

  function readHostTheme() {
    var attr = document.documentElement.getAttribute('data-theme');
    return attr === 'light' ? 'light' : 'dark';
  }

  function getHostProfile() {
    var name = '';
    var username = '';
    var role = 'User';
    var avatarUrl = '';
    var serverName = 'My-Server';
    try {
      if (typeof currentUser !== 'undefined' && currentUser) username = String(currentUser).trim();
      if (typeof currentDisplayName !== 'undefined' && currentDisplayName) name = String(currentDisplayName).trim();
      else if (username) name = username;
    } catch (_) {}
    if (!name) name = 'Account';
    try {
      var isAdm = (typeof currentUserIsAdmin !== 'undefined' && currentUserIsAdmin) || (typeof currentUserRole !== 'undefined' && (currentUserRole === 'admin' || currentUserRole === 'root'));
      role = isAdm ? 'Admin' : 'User';
    } catch (_) {}
    try {
      if (typeof currentAvatarUrl !== 'undefined' && currentAvatarUrl && typeof backendOrigin !== 'undefined' && typeof withAuthToken === 'function') {
        avatarUrl = withAuthToken(String(backendOrigin) + String(currentAvatarUrl));
      }
    } catch (_) {}
    try {
      if (typeof v3GetConnectedServerName === 'function') serverName = v3GetConnectedServerName() || 'My-Server';
    } catch (_) {}
    var initial = name && name !== 'Account' ? name.charAt(0).toUpperCase() : 'U';
    return { name: name, username: username, role: role, initial: initial, avatarUrl: avatarUrl, serverName: serverName };
  }

  function renderAvatarInto(container, profile) {
    if (!container) return;
    container.innerHTML = '';
    if (profile.avatarUrl) {
      var img = document.createElement('img');
      img.src = profile.avatarUrl;
      img.alt = profile.name;
      img.onerror = function () {
        container.innerHTML = '<span class="mp-avatar-fallback" aria-hidden="true">' + escapeHtml(profile.initial) + '</span>';
      };
      container.appendChild(img);
    } else {
      container.innerHTML = '<span class="mp-avatar-fallback" aria-hidden="true">' + escapeHtml(profile.initial) + '</span>';
    }
  }

  function syncProfileFromHost() {
    var profile = getHostProfile();
    var greet = $('p1Greeting');
    if (greet) greet.textContent = 'Music';
    var pName = $('msProfileName');
    if (pName) pName.textContent = profile.name;
    var pSub = $('msProfileSub');
    if (pSub) pSub.textContent = (profile.username ? ('@' + profile.username + ' \u00B7 ') : '') + profile.serverName;
    var pRole = $('msProfileRoleBadge');
    if (pRole) pRole.textContent = profile.role || 'User';
    renderAvatarInto($('btnP1TopAvatar'), profile);
    renderAvatarInto($('btnP3TopAvatar'), profile);
    renderAvatarInto($('btnP1DockProfile'), profile);
    renderAvatarInto($('msProfileAvatar'), profile);
  }

  function setImgWithFallback(imgEl, fallbackEl, src, altText) {
    if (!imgEl) return;
    imgEl.alt = altText || '';
    var nextSrc = src ? String(src) : '';
    if (!nextSrc) {
      if (imgEl.dataset.mpSrc !== '') {
        imgEl.dataset.mpSrc = '';
        imgEl.removeAttribute('src');
      }
      imgEl.hidden = true;
      if (fallbackEl) fallbackEl.hidden = false;
      if (imgEl.id === 'p2ArtImg') updateNpStatusBarContrast(null);
      return;
    }
    if (imgEl.dataset.mpSrc === nextSrc && imgEl.getAttribute('src') === nextSrc) {
      return;
    }
    imgEl.dataset.mpSrc = nextSrc;
    imgEl.onerror = function () {
      imgEl.hidden = true;
      if (fallbackEl) fallbackEl.hidden = false;
      if (imgEl.id === 'p2ArtImg') updateNpStatusBarContrast(null);
    };
    imgEl.onload = function () {
      imgEl.hidden = false;
      if (fallbackEl) fallbackEl.hidden = true;
      if (imgEl.id === 'p2ArtImg') updateNpStatusBarContrast(imgEl);
    };
    imgEl.src = nextSrc;
  }

  function syncDockPill() {
    var pill = $('p1DockSlidingPill');
    if (!pill) return;
    if (controlTheme === 'materialglass' && mgGlSupported && mgGlR.chrome) {
      pill.style.setProperty('--mp-pill-tx', '0px');
      pill.style.setProperty('--mp-pill-ty', '0px');
      return;
    }
    var isDesktop = window.matchMedia && window.matchMedia('(min-width: 880px)').matches;
    var stride = (controlTheme === 'materialglass') ? 48 : 52;
    var offset = activeDockIdx * stride;
    pill.style.left = '';
    pill.style.top = '';
    pill.style.width = '';
    pill.style.height = '';
    pill.style.setProperty('--mp-pill-tx', isDesktop ? '0px' : (offset + 'px'));
    pill.style.setProperty('--mp-pill-ty', isDesktop ? (offset + 'px') : '0px');
    pill.style.transform = isDesktop
      ? 'translate3d(0, ' + offset + 'px, 0)'
      : 'translate3d(' + offset + 'px, 0, 0)';
  }

  function mgParseHexRgb(hex, fallback) {
    var m = /^#?([0-9a-fA-F]{6})$/.exec(String(hex || '').trim());
    if (!m) return fallback;
    var n = parseInt(m[1], 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }

  function mgContrastInk(rgb) {
    var l = wcagLum(rgb);
    var crDark = (Math.max(l, 0.0067) + 0.05) / (Math.min(l, 0.0067) + 0.05);
    var crLight = (Math.max(l, 1.0) + 0.05) / (Math.min(l, 1.0) + 0.05);
    return crDark >= crLight ? '#0F1418' : '#FFFFFF';
  }

  function readMaterialYouPalette() {
    try {
      if (window.MyServerNativeAndroid && typeof window.MyServerNativeAndroid.getMaterialYouColors === 'function') {
        var raw = JSON.parse(window.MyServerNativeAndroid.getMaterialYouColors() || '{}');
        if (raw && raw.supported && raw.darkPri && raw.lightPri) return raw;
      }
    } catch (_) {}
    return null;
  }

  function mgBasePalette() {
    var isLight = currentTheme === 'light';
    if (mgColorMode === 'clear') {
      return {
        pC: isLight ? [1.0, 1.0, 1.0] : [0.95, 0.97, 1.0],
        pri: isLight ? [0.10, 0.12, 0.14] : [0.94, 0.96, 0.98],
        pcRgb255: isLight ? [255, 255, 255] : [242, 247, 255],
        priRgb255: isLight ? [20, 22, 25] : [244, 246, 248],
        hex: isLight ? 'rgba(20, 24, 28, 0.12)' : 'rgba(255, 255, 255, 0.22)',
        fgHex: isLight ? '#141619' : '#F4F6F8',
        onPri: isLight ? '#141619' : '#FFFFFF',
        onPc: isLight ? '#141619' : '#F4F6F8',
        tintA: isLight ? 0.56 : 0.16,
        pcCss: isLight ? 'rgba(255, 255, 255, 0.58)' : 'rgba(255, 255, 255, 0.10)',
        accentCard: isLight ? 'rgba(255, 255, 255, 0.72)' : 'rgba(255, 255, 255, 0.16)',
        accentCardInk: isLight ? '#141619' : '#F4F6F8',
        isClear: true
      };
    }
    var priHex = isLight ? '#4E7A12' : '#A6D957';
    var pcRgb = isLight ? [217, 240, 176] : [56, 79, 28];
    if (mgColorMode === 'material') {
      var my = readMaterialYouPalette();
      if (my) {
        priHex = isLight ? my.lightPri : my.darkPri;
        pcRgb = mgParseHexRgb(isLight ? my.lightPc : my.darkPc, pcRgb);
      }
    } else if (mgColorMode === 'custom') {
      var cRgb = mgParseHexRgb(mgCustomHex, [166, 217, 87]);
      var cHsl = rgbToHsl(cRgb[0], cRgb[1], cRgb[2]);
      priHex = isLight ? rgbHex(hslToRgb255(cHsl[0], Math.max(0.45, Math.min(0.85, cHsl[1])), 0.34)) : rgbHex(cRgb);
      pcRgb = isLight
        ? hslToRgb255(cHsl[0], Math.max(0.28, Math.min(0.70, cHsl[1])), 0.86)
        : hslToRgb255(cHsl[0], Math.max(0.26, Math.min(0.55, cHsl[1])), 0.24);
    }
    var priRgb = mgParseHexRgb(priHex, isLight ? [78, 122, 18] : [166, 217, 87]);
    var onPri = mgContrastInk(priRgb);
    var onPc = mgContrastInk(pcRgb);
    var hexStr = rgbHex(priRgb);
    return {
      pC: [pcRgb[0] / 255, pcRgb[1] / 255, pcRgb[2] / 255],
      pri: [priRgb[0] / 255, priRgb[1] / 255, priRgb[2] / 255],
      pcRgb255: pcRgb,
      priRgb255: priRgb,
      hex: hexStr,
      fgHex: hexStr,
      onPri: onPri,
      onPc: onPc,
      tintA: 0.75,
      pcCss: 'rgba(' + pcRgb[0] + ', ' + pcRgb[1] + ', ' + pcRgb[2] + ', ' + (isLight ? '0.80' : '0.76') + ')',
      accentCard: 'rgb(' + pcRgb[0] + ', ' + pcRgb[1] + ', ' + pcRgb[2] + ')',
      accentCardInk: onPc,
      isClear: false
    };
  }

  function mgPillPalette() {
    var bp = mgBasePalette();
    if (mgPillMode === 'custom') {
      var pRgb = mgParseHexRgb(mgPillHex, [166, 217, 87]);
      var pHex = rgbHex(pRgb);
      return {
        rgb: [pRgb[0] / 255, pRgb[1] / 255, pRgb[2] / 255],
        bg: pHex,
        onPill: mgContrastInk(pRgb),
        tintA: 0.88,
        isClear: false
      };
    }
    return {
      rgb: bp.pri,
      bg: bp.hex,
      onPill: bp.onPri,
      tintA: bp.isClear ? (currentTheme === 'light' ? 0.56 : 0.18) : 0.75,
      isClear: bp.isClear
    };
  }

  function applyMgColorCssVars() {
    if (!overlayEl) return;
    var isLight = currentTheme === 'light';
    var bp = mgBasePalette();
    var pp = mgPillPalette();
    overlayEl.classList.toggle('is-mg-clear', Boolean(bp.isClear));
    overlayEl.style.setProperty('--mg-pri', bp.hex);
    overlayEl.style.setProperty('--mg-on-pri', bp.onPri);
    overlayEl.style.setProperty('--mg-pc-css', bp.pcCss);
    overlayEl.style.setProperty('--mg-on-pc', bp.onPc);
    overlayEl.style.setProperty('--mg-pill-bg', pp.bg);
    overlayEl.style.setProperty('--mg-on-pill', pp.onPill);

    var p2El = $('phone-p2');
    var clearDefVars = function (el, names) {
      if (!el) return;
      for (var ni = 0; ni < names.length; ni++) el.style.removeProperty(names[ni]);
    };
    var isDefaultClear = controlTheme !== 'materialglass' && mgColorMode === 'clear';
    var applyDynamicP2Vars = function () {
      if (!p2El || !mgNpPalette.hasDynamic) return;
      var priHexD = mgNpPalette.priHex || '#A6D957';
      var onPriD = mgNpPalette.onPriHex || '#111D04';
      var priRgbD = Array.isArray(mgNpPalette.priRgb) ? mgNpPalette.priRgb : [166, 217, 87];
      var pcRgbD = Array.isArray(mgNpPalette.pcRgb255) ? mgNpPalette.pcRgb255 : [56, 79, 28];
      p2El.style.setProperty('--lime', priHexD);
      p2El.style.setProperty('--brand-lime', priHexD);
      p2El.style.setProperty('--brand-green', priHexD);
      p2El.style.setProperty('--lime-ink', onPriD);
      p2El.style.setProperty('--on-primary', onPriD);
      p2El.style.setProperty('--mp-pill-bg', priHexD);
      p2El.style.setProperty('--mp-on-pill', onPriD);
      if (mgNpPalette.ctrlBgHex) p2El.style.setProperty('--p2-ctrl-bg', mgNpPalette.ctrlBgHex);
      p2El.style.setProperty('--p2-seek-track', 'rgba(' + priRgbD[0] + ', ' + priRgbD[1] + ', ' + priRgbD[2] + ', 0.24)');
      p2El.style.setProperty('--mg-pri', priHexD);
      p2El.style.setProperty('--mg-on-pri', onPriD);
      p2El.style.setProperty('--mg-pc-css', 'rgba(' + pcRgbD[0] + ', ' + pcRgbD[1] + ', ' + pcRgbD[2] + ', 0.78)');
      if (mgNpPalette.onPcHex) p2El.style.setProperty('--mg-on-pc', mgNpPalette.onPcHex);
    };
    if ((mgColorMode === 'default' || isDefaultClear) && mgPillMode === 'match') {
      clearDefVars(overlayEl, [
        '--brand-green', '--lime', '--brand-lime', '--on-primary', '--lime-ink',
        '--accent-card', '--accent-card-ink',
        '--mp-pill-bg', '--mp-on-pill', '--mp-seg-pill-bg', '--mp-seg-pill-ink'
      ]);
      if (mgNpPalette.hasDynamic) applyDynamicP2Vars();
      else clearDefVars(p2El, ['--lime', '--lime-ink', '--brand-lime', '--brand-green', '--on-primary', '--mp-pill-bg', '--mp-on-pill']);
    } else if (isDefaultClear && mgPillMode === 'custom') {
      clearDefVars(overlayEl, [
        '--brand-green', '--accent-card', '--accent-card-ink'
      ]);
      overlayEl.style.setProperty('--mp-pill-bg', pp.bg);
      overlayEl.style.setProperty('--mp-on-pill', pp.onPill);
      overlayEl.style.setProperty('--mp-seg-pill-bg', pp.bg);
      overlayEl.style.setProperty('--mp-seg-pill-ink', pp.onPill);
      overlayEl.style.setProperty('--lime', pp.bg);
      overlayEl.style.setProperty('--brand-lime', pp.bg);
      overlayEl.style.setProperty('--lime-ink', pp.onPill);
      overlayEl.style.setProperty('--on-primary', pp.onPill);
      if (p2El) {
        if (mgNpPalette.hasDynamic) {
          applyDynamicP2Vars();
        } else {
          p2El.style.setProperty('--lime', pp.bg);
          p2El.style.setProperty('--brand-lime', pp.bg);
          p2El.style.setProperty('--brand-green', pp.bg);
          p2El.style.setProperty('--lime-ink', pp.onPill);
          p2El.style.setProperty('--on-primary', pp.onPill);
          p2El.style.setProperty('--mp-pill-bg', pp.bg);
          p2El.style.setProperty('--mp-on-pill', pp.onPill);
        }
      }
    } else {
      var activeBg = pp.isClear ? (isLight ? 'rgba(255, 255, 255, 0.72)' : 'rgba(255, 255, 255, 0.16)') : pp.bg;
      var activeFg = pp.isClear ? bp.fgHex : pp.bg;
      overlayEl.style.setProperty('--brand-green', bp.fgHex);
      overlayEl.style.setProperty('--accent-card', bp.accentCard);
      overlayEl.style.setProperty('--accent-card-ink', bp.accentCardInk);
      overlayEl.style.setProperty('--mp-pill-bg', activeBg);
      overlayEl.style.setProperty('--mp-on-pill', pp.onPill);
      overlayEl.style.setProperty('--mp-seg-pill-bg', mgPillMode === 'custom' ? pp.bg : bp.accentCard);
      overlayEl.style.setProperty('--mp-seg-pill-ink', mgPillMode === 'custom' ? pp.onPill : bp.accentCardInk);
      overlayEl.style.setProperty('--lime', activeFg);
      overlayEl.style.setProperty('--brand-lime', activeFg);
      overlayEl.style.setProperty('--lime-ink', pp.onPill);
      overlayEl.style.setProperty('--on-primary', pp.onPill);
      if (p2El) {
        if (mgNpPalette.hasDynamic) {
          applyDynamicP2Vars();
        } else if (pp.isClear) {
          p2El.style.setProperty('--lime', '#F4F6F8');
          p2El.style.setProperty('--brand-lime', '#F4F6F8');
          p2El.style.setProperty('--brand-green', '#F4F6F8');
          p2El.style.setProperty('--lime-ink', '#111618');
          p2El.style.setProperty('--on-primary', '#111618');
          p2El.style.setProperty('--mp-pill-bg', 'rgba(255, 255, 255, 0.18)');
          p2El.style.setProperty('--mp-on-pill', '#FFFFFF');
        } else {
          p2El.style.setProperty('--lime', pp.bg);
          p2El.style.setProperty('--brand-lime', pp.bg);
          p2El.style.setProperty('--brand-green', pp.bg);
          p2El.style.setProperty('--lime-ink', pp.onPill);
          p2El.style.setProperty('--on-primary', pp.onPill);
          p2El.style.setProperty('--mp-pill-bg', pp.bg);
          p2El.style.setProperty('--mp-on-pill', pp.onPill);
        }
      }
    }

    var sec = $('profileMgColorSection');
    if (sec) sec.hidden = false;
    var badge = $('profileMgColorBadge');
    if (badge) {
      var lblMap = { default: 'Default', material: 'Material', custom: mgCustomHex.toUpperCase(), clear: 'Frosted Glass' };
      badge.textContent = lblMap[mgColorMode] || 'Default';
    }
    var customRow = $('profileMgCustomRow');
    if (customRow) customRow.hidden = mgColorMode !== 'custom';
    var customInp = $('profileMgCustomColor');
    if (customInp) customInp.value = mgCustomHex;
    var modeSeg = $('profileMgColorModeSeg');
    if (modeSeg) {
      modeSeg.querySelectorAll('[data-mg-color-mode]').forEach(function (b) {
        var act = b.dataset.mgColorMode === mgColorMode;
        b.classList.toggle('is-active', act);
        b.setAttribute('aria-selected', String(act));
      });
    }
    var pillBadge = $('profileMgPillBadge');
    if (pillBadge) pillBadge.textContent = mgPillMode === 'custom' ? mgPillHex.toUpperCase() : 'Match Tint';
    var pillRow = $('profileMgPillRow');
    if (pillRow) pillRow.hidden = mgPillMode !== 'custom';
    var pillInp = $('profileMgPillColor');
    if (pillInp) pillInp.value = mgPillHex;
    var pillSeg = $('profileMgPillModeSeg');
    if (pillSeg) {
      pillSeg.querySelectorAll('[data-mg-pill-mode]').forEach(function (b) {
        var act = b.dataset.mgPillMode === mgPillMode;
        b.classList.toggle('is-active', act);
        b.setAttribute('aria-selected', String(act));
      });
    }
    overlayEl.querySelectorAll('.ms-mg-swatches').forEach(function (grp) {
      var tgt = grp.dataset.mgSwatchTarget === 'pill' ? mgPillHex.toUpperCase() : mgCustomHex.toUpperCase();
      grp.querySelectorAll('.ms-mg-swatch').forEach(function (sw) {
        sw.classList.toggle('is-active', String(sw.dataset.mgHex || '').toUpperCase() === tgt);
      });
    });
    syncMgPaletteTargets();
    kickMgGl(380);
    kickMgWaveLoop();
  }

  function syncMgPaletteTargets() {
    var bp = mgBasePalette();
    var pp = mgPillPalette();
    mgPcR.t = bp.pC[0]; mgPcG.t = bp.pC[1]; mgPcB.t = bp.pC[2];
    mgPrR.t = pp.rgb[0]; mgPrG.t = pp.rgb[1]; mgPrB.t = pp.rgb[2];
    var playCol = isPlaying ? bp.pri : bp.pC;
    mgPtR.t = playCol[0]; mgPtG.t = playCol[1]; mgPtB.t = playCol[2];
    if (mgColorMode === 'clear') {
      mgNpPcR.t = 0.92; mgNpPcG.t = 0.96; mgNpPcB.t = 1.0;
      mgNpPrR.t = 0.92; mgNpPrG.t = 0.96; mgNpPrB.t = 1.0;
      mgNpPtR.t = 0.95; mgNpPtG.t = 0.98; mgNpPtB.t = 1.0;
    } else if (mgColorMode === 'custom' || mgColorMode === 'material') {
      mgNpPcR.t = bp.pC[0]; mgNpPcG.t = bp.pC[1]; mgNpPcB.t = bp.pC[2];
      mgNpPrR.t = bp.pri[0]; mgNpPrG.t = bp.pri[1]; mgNpPrB.t = bp.pri[2];
      mgNpPtR.t = isPlaying ? bp.pri[0] : bp.pC[0];
      mgNpPtG.t = isPlaying ? bp.pri[1] : bp.pC[1];
      mgNpPtB.t = isPlaying ? bp.pri[2] : bp.pC[2];
    } else {
      var npPC = mgNpPalette.hasDynamic ? mgNpPalette.pC : [0.22, 0.31, 0.11];
      var npPri = mgNpPalette.hasDynamic ? mgNpPalette.pri : [0.651, 0.851, 0.341];
      mgNpPcR.t = npPC[0]; mgNpPcG.t = npPC[1]; mgNpPcB.t = npPC[2];
      mgNpPrR.t = npPri[0]; mgNpPrG.t = npPri[1]; mgNpPrB.t = npPri[2];
      var npPlayCol = isPlaying ? npPri : npPC;
      mgNpPtR.t = npPlayCol[0]; mgNpPtG.t = npPlayCol[1]; mgNpPtB.t = npPlayCol[2];
    }
  }

  function createMgRenderer(canvas) {
    if (!canvas) return null;
    var gl = null;
    try {
      gl = canvas.getContext('webgl', { alpha: true, antialias: true, premultipliedAlpha: false }) ||
           canvas.getContext('experimental-webgl', { alpha: true, antialias: true, premultipliedAlpha: false });
    } catch (_) { gl = null; }
    if (!gl) return null;
    var compile = function (type, src) {
      var sh = gl.createShader(type);
      gl.shaderSource(sh, src);
      gl.compileShader(sh);
      if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) return null;
      return sh;
    };
    var vs = compile(gl.VERTEX_SHADER, MG_VS);
    var fs = compile(gl.FRAGMENT_SHADER, MG_FS);
    if (!vs || !fs) return null;
    var prog = gl.createProgram();
    gl.attachShader(prog, vs);
    gl.attachShader(prog, fs);
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) return null;
    gl.useProgram(prog);
    var buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
    var loc = gl.getAttribLocation(prog, 'a_pos');
    gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    var tex = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    var U = {};
    ['u_bg', 'u_res', 'u_count', 'u_opaque', 'u_centers', 'u_halfSizes', 'u_radii', 'u_tints', 'u_merges', 'u_bevels', 'u_extrusions', 'u_strength', 'u_aberration', 'u_dpr'].forEach(function (n) {
      U[n] = gl.getUniformLocation(prog, n);
    });
    var bgCanvas = document.createElement('canvas');
    var bgCtx = bgCanvas.getContext('2d');
    return {
      canvas: canvas,
      gl: gl,
      prog: prog,
      tex: tex,
      U: U,
      bgCanvas: bgCanvas,
      bgCtx: bgCtx,
      lastBgKey: '',
      cA: new Float32Array(MG_MAX_SHAPES * 2),
      hA: new Float32Array(MG_MAX_SHAPES * 2),
      rA: new Float32Array(MG_MAX_SHAPES * 4),
      tA: new Float32Array(MG_MAX_SHAPES * 4),
      mA: new Float32Array(MG_MAX_SHAPES),
      bA: new Float32Array(MG_MAX_SHAPES),
      eA: new Float32Array(MG_MAX_SHAPES),
      count: 0,
      push: function (cx, cy, w, h, radii, tint, merge, bv, ex, dpr) {
        if (this.count >= MG_MAX_SHAPES || w < 1 || h < 1) return;
        var i = this.count++;
        this.cA[i * 2] = cx * dpr;
        this.cA[i * 2 + 1] = cy * dpr;
        this.hA[i * 2] = (w / 2) * dpr;
        this.hA[i * 2 + 1] = (h / 2) * dpr;
        this.rA[i * 4] = Math.max(0, radii[0]) * dpr;
        this.rA[i * 4 + 1] = Math.max(0, radii[1]) * dpr;
        this.rA[i * 4 + 2] = Math.max(0, radii[2]) * dpr;
        this.rA[i * 4 + 3] = Math.max(0, radii[3]) * dpr;
        this.tA[i * 4] = tint[0];
        this.tA[i * 4 + 1] = tint[1];
        this.tA[i * 4 + 2] = tint[2];
        this.tA[i * 4 + 3] = tint[3];
        this.mA[i] = (merge || 0) * dpr;
        this.bA[i] = (bv || 8) * dpr;
        this.eA[i] = (ex || 3) * dpr;
      },
      flush: function (cssW, cssH, dpr, strength, aberration, opaque, bgKey, drawBgFn) {
        var gl = this.gl;
        var w = Math.max(1, Math.round(cssW * dpr));
        var h = Math.max(1, Math.round(cssH * dpr));
        if (this.canvas.width !== w || this.canvas.height !== h) {
          this.canvas.width = w;
          this.canvas.height = h;
          this.lastBgKey = '';
        }
        if (this.count === 0) {
          gl.viewport(0, 0, w, h);
          gl.clearColor(0, 0, 0, 0);
          gl.clear(gl.COLOR_BUFFER_BIT);
          return;
        }
        if (bgKey !== this.lastBgKey) {
          if (this.bgCanvas.width !== w || this.bgCanvas.height !== h) {
            this.bgCanvas.width = w;
            this.bgCanvas.height = h;
          }
          drawBgFn(this.bgCtx, cssW, cssH, w, h, dpr);
          try {
            gl.bindTexture(gl.TEXTURE_2D, this.tex);
            gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, this.bgCanvas);
          } catch (_) {
            mgNpPalette.artSafe = false;
            this.bgCtx.fillStyle = currentTheme === 'light' ? '#F3F4F6' : '#0D0F10';
            this.bgCtx.fillRect(0, 0, w, h);
            try {
              gl.bindTexture(gl.TEXTURE_2D, this.tex);
              gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, this.bgCanvas);
            } catch (_2) {}
          }
          this.lastBgKey = bgKey;
        }
        gl.viewport(0, 0, w, h);
        gl.clearColor(0, 0, 0, 0);
        gl.clear(gl.COLOR_BUFFER_BIT);
        gl.useProgram(this.prog);
        gl.uniform1i(this.U.u_bg, 0);
        gl.uniform1i(this.U.u_opaque, opaque ? 1 : 0);
        gl.uniform2f(this.U.u_res, w, h);
        gl.uniform1i(this.U.u_count, this.count);
        gl.uniform2fv(this.U.u_centers, this.cA);
        gl.uniform2fv(this.U.u_halfSizes, this.hA);
        gl.uniform4fv(this.U.u_radii, this.rA);
        gl.uniform4fv(this.U.u_tints, this.tA);
        gl.uniform1fv(this.U.u_merges, this.mA);
        gl.uniform1fv(this.U.u_bevels, this.bA);
        gl.uniform1fv(this.U.u_extrusions, this.eA);
        gl.uniform1f(this.U.u_strength, strength);
        gl.uniform1f(this.U.u_aberration, aberration);
        gl.uniform1f(this.U.u_dpr, dpr);
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
      }
    };
  }

  function ensureMgRenderers() {
    if (!mgGlSupported || !overlayEl) return false;
    if (!mgGlR.p2) mgGlR.p2 = createMgRenderer($('mgGlCanvasP2'));
    if (!mgGlR.chrome) mgGlR.chrome = createMgRenderer($('mgGlCanvasChrome'));
    if (!mgGlR.p2 || !mgGlR.chrome) {
      mgGlSupported = false;
      overlayEl.classList.add('mg-no-webgl');
      return false;
    }
    overlayEl.classList.remove('mg-no-webgl');
    return true;
  }

  function drawMgHomeBackdrop(c, cssW, cssH, w, h, dpr, scY, railRect, miniRect) {
    var isLight = currentTheme === 'light';
    var bp = mgBasePalette();
    c.fillStyle = isLight ? '#F3F4F6' : '#0D0F10';
    c.fillRect(0, 0, w, h);
    var step = Math.round(22 * dpr);
    c.fillStyle = bp.hex;
    c.globalAlpha = isLight ? 0.22 : 0.24;
    var offY = (step / 2 - ((scY * dpr) % step)) % step;
    for (var y = offY; y < h + step; y += step) {
      for (var x = step / 2; x < w + step; x += step) {
        c.beginPath();
        c.arc(x, y, 2.8 * dpr, 0, Math.PI * 2);
        c.fill();
      }
    }
    c.globalAlpha = 1;
    if (railRect) {
      var gy = railRect.top * dpr;
      var gh = railRect.height * dpr;
      var gx = railRect.left * dpr;
      var gw = Math.min(w - gx, 286 * dpr);
      if (gw > 20 && gy < h && gy + gh > 0) {
        var g = c.createLinearGradient(gx, gy, gx + gw, gy + gh);
        g.addColorStop(0, '#D9A9F5');
        g.addColorStop(0.68, '#C28BE9');
        g.addColorStop(1, '#B276DF');
        c.fillStyle = g;
        c.beginPath();
        if (typeof c.roundRect === 'function') c.roundRect(gx, gy, gw, gh, 24 * dpr);
        else c.rect(gx, gy, gw, gh);
        c.fill();
      }
    }
    if (miniRect && miniRect.width > 10 && miniRect.height > 10) {
      var mx = miniRect.left * dpr;
      var my = miniRect.top * dpr;
      var mw = miniRect.width * dpr;
      var mh = miniRect.height * dpr;
      c.fillStyle = isLight ? '#FFFFFF' : '#181C19';
      c.beginPath();
      if (typeof c.roundRect === 'function') c.roundRect(mx, my, mw, mh, 22 * dpr);
      else c.rect(mx, my, mw, mh);
      c.fill();
      c.fillStyle = bp.hex;
      c.beginPath();
      if (typeof c.roundRect === 'function') c.roundRect(mx + 8 * dpr, my + 8 * dpr, mh - 16 * dpr, mh - 16 * dpr, 14 * dpr);
      else c.rect(mx + 8 * dpr, my + 8 * dpr, mh - 16 * dpr, mh - 16 * dpr);
      c.fill();
    }
  }

  function drawMgNpBackdrop(c, cssW, cssH, w, h, dpr, mcCyCss) {
    var g = c.createLinearGradient(0, 0, 0, h);
    g.addColorStop(0, mgNpPalette.top);
    g.addColorStop(0.36, mgNpPalette.mid);
    g.addColorStop(0.66, mgNpPalette.low);
    g.addColorStop(1, mgNpPalette.deep || mgNpPalette.low);
    c.fillStyle = g;
    c.fillRect(0, 0, w, h);

    var artImg = getActiveP2BackdropImg();
    if (artImg && artImg.classList.contains('is-bg-active') && mgNpPalette.artSafe && artImg.complete && artImg.naturalWidth > 0) {
      try {
        var ir = artImg.naturalWidth / artImg.naturalHeight;
        if (cssW >= 880) {
          var bgW = w * 0.84;
          var brD = bgW / h;
          var dwD = bgW, dhD = h, dxD = 0, dyD = 0;
          if (ir > brD) { dhD = h; dwD = h * ir; dxD = (bgW - dwD) / 2; }
          else { dwD = bgW; dhD = bgW / ir; dyD = (h - dhD) / 2; }
          var bPadD = Math.round(64 * dpr);
          c.save();
          c.beginPath();
          c.rect(0, 0, bgW, h);
          c.clip();
          try { c.filter = 'blur(' + Math.round(48 * dpr) + 'px) saturate(1.36) brightness(0.86)'; } catch (_) {}
          c.globalAlpha = 0.94;
          c.drawImage(artImg, dxD - bPadD, dyD - bPadD, dwD + bPadD * 2, dhD + bPadD * 2);
          c.restore();
          var hFade = c.createLinearGradient(w * 0.20, 0, w * 0.84, 0);
          hFade.addColorStop(0, 'rgba(0,0,0,0)');
          hFade.addColorStop(0.18, 'rgba(0,0,0,0.08)');
          hFade.addColorStop(0.32, 'rgba(0,0,0,0.22)');
          hFade.addColorStop(0.46, 'rgba(0,0,0,0.44)');
          hFade.addColorStop(0.60, 'rgba(0,0,0,0.66)');
          hFade.addColorStop(0.74, 'rgba(0,0,0,0.84)');
          hFade.addColorStop(0.86, 'rgba(0,0,0,0.945)');
          hFade.addColorStop(0.94, 'rgba(0,0,0,0.988)');
          hFade.addColorStop(1, mgNpPalette.mid);
          c.fillStyle = hFade;
          c.fillRect(w * 0.20, 0, w * 0.66, h);
        } else {
          var artH = h * 0.62;
          var br = w / artH;
          var dw = w, dh = artH, dx = 0, dy = 0;
          if (ir > br) { dh = artH; dw = artH * ir; dx = (w - dw) / 2; }
          else { dw = w; dh = w / ir; dy = (artH - dh) * 0.22; }
          var blurPad = Math.round(36 * dpr);
          c.save();
          try { c.filter = 'blur(' + Math.round(24 * dpr) + 'px) saturate(1.25)'; } catch (_) {}
          c.drawImage(artImg, dx - blurPad, dy - blurPad, dw + blurPad * 2, dh + blurPad * 2);
          c.restore();
          var fade = c.createLinearGradient(0, artH * 0.42, 0, artH * 1.04);
          fade.addColorStop(0, 'rgba(0,0,0,0)');
          fade.addColorStop(0.68, mgNpPalette.low);
          fade.addColorStop(1, mgNpPalette.mid);
          c.fillStyle = fade;
          c.fillRect(0, artH * 0.38, w, artH * 0.70);
        }
      } catch (_) {
        mgNpPalette.artSafe = false;
      }
    } else {
      c.save();
      if (cssW >= 880) {
        var naW = w * 0.84;
        c.beginPath();
        c.rect(0, 0, naW, h);
        c.clip();
        var gY = c.createRadialGradient(naW * 0.68, h * 0.22, 0, naW * 0.68, h * 0.22, Math.max(naW, h) * 0.62);
        gY.addColorStop(0, 'rgba(255, 240, 148, 0.42)');
        gY.addColorStop(1, 'rgba(255, 240, 148, 0)');
        c.fillStyle = gY;
        c.fillRect(0, 0, naW, h);
        var gP = c.createRadialGradient(naW * 0.24, h * 0.28, 0, naW * 0.24, h * 0.28, Math.max(naW, h) * 0.64);
        gP.addColorStop(0, 'rgba(186, 234, 112, 0.40)');
        gP.addColorStop(1, 'rgba(186, 234, 112, 0)');
        c.fillStyle = gP;
        c.fillRect(0, 0, naW, h);
        var gE = c.createRadialGradient(naW * 0.56, h * 0.78, 0, naW * 0.56, h * 0.78, Math.max(naW, h) * 0.58);
        gE.addColorStop(0, 'rgba(116, 198, 68, 0.34)');
        gE.addColorStop(1, 'rgba(116, 198, 68, 0)');
        c.fillStyle = gE;
        c.fillRect(0, 0, naW, h);
        c.restore();
        var naFadeH = c.createLinearGradient(w * 0.20, 0, w * 0.84, 0);
        naFadeH.addColorStop(0, 'rgba(0,0,0,0)');
        naFadeH.addColorStop(0.50, 'rgba(0,0,0,0.48)');
        naFadeH.addColorStop(0.86, 'rgba(0,0,0,0.92)');
        naFadeH.addColorStop(1, mgNpPalette.mid);
        c.fillStyle = naFadeH;
        c.fillRect(w * 0.20, 0, w * 0.66, h);
      } else {
        var naH = h * 0.62;
        var gYm = c.createRadialGradient(w * 0.78, naH * 0.22, 0, w * 0.78, naH * 0.22, Math.max(w, naH) * 0.66);
        gYm.addColorStop(0, 'rgba(255, 240, 148, 0.42)');
        gYm.addColorStop(1, 'rgba(255, 240, 148, 0)');
        c.fillStyle = gYm;
        c.fillRect(0, 0, w, naH);
        var gPm = c.createRadialGradient(w * 0.24, naH * 0.30, 0, w * 0.24, naH * 0.30, Math.max(w, naH) * 0.68);
        gPm.addColorStop(0, 'rgba(186, 234, 112, 0.40)');
        gPm.addColorStop(1, 'rgba(186, 234, 112, 0)');
        c.fillStyle = gPm;
        c.fillRect(0, 0, w, naH);
        var gEm = c.createRadialGradient(w * 0.60, naH * 0.76, 0, w * 0.60, naH * 0.76, Math.max(w, naH) * 0.60);
        gEm.addColorStop(0, 'rgba(116, 198, 68, 0.34)');
        gEm.addColorStop(1, 'rgba(116, 198, 68, 0)');
        c.fillStyle = gEm;
        c.fillRect(0, 0, w, naH);
        c.restore();
        var naFadeV = c.createLinearGradient(0, naH * 0.42, 0, naH * 1.04);
        naFadeV.addColorStop(0, 'rgba(0,0,0,0)');
        naFadeV.addColorStop(0.68, mgNpPalette.low);
        naFadeV.addColorStop(1, mgNpPalette.mid);
        c.fillStyle = naFadeV;
        c.fillRect(0, naH * 0.38, w, naH * 0.70);
      }
    }

    c.save();
    c.strokeStyle = mgNpPalette.accent || '#A6D957';
    c.globalAlpha = 0.28;
    c.lineWidth = 3 * dpr;
    var ringCy = (mcCyCss > 0 ? mcCyCss : cssH - 118) * dpr;
    for (var i = 1; i <= 9; i++) {
      c.beginPath();
      c.arc(w * 0.5, ringCy, i * 24 * dpr, 0, Math.PI * 2);
      c.stroke();
    }
    c.restore();
  }

  function stepMgSprings(dt) {
    var moving = false;
    var pressKeys = Object.keys(mgPress);
    for (var pi = 0; pi < pressKeys.length; pi++) {
      var k = pressKeys[pi];
      var s = mgPress[k];
      if (mgPressed[k]) s.t = 1;
      else if (mgPendingRel[k]) {
        if (s.x >= 0.75) { mgPendingRel[k] = false; s.t = 0; }
        else s.t = 1;
      } else s.t = 0;
      s.step(dt, 250, 0.80);
      mgSq[k].t = mgPressed[k] ? 1 : 0;
      mgSq[k].step(dt, 550, 0.85);
      if (s.moving() || mgSq[k].moving()) moving = true;
    }

    mgSrcChk[0].t = sourceTab === 'server' ? 1 : 0;
    mgSrcChk[1].t = sourceTab === 'phone' ? 1 : 0;
    for (var si = 0; si < 2; si++) { mgSrcChk[si].step(dt, 220, 0.72); if (mgSrcChk[si].moving()) moving = true; }

    var homeChips = ['All', 'Recent', 'Favorites', 'Most Played'];
    for (var ci = 0; ci < 4; ci++) {
      mgChipChk[ci].t = p1Filter === homeChips[ci] ? 1 : 0;
      mgChipChk[ci].step(dt, 220, 0.72);
      if (mgChipChk[ci].moving()) moving = true;
    }

    var isDesktop = window.matchMedia && window.matchMedia('(min-width: 880px)').matches;
    for (var di = 0; di < 4; di++) {
      mgFtItemW[di].t = di === activeDockIdx ? 72 : 48;
      mgFtItemW[di].step(dt, 380, 0.80);
      if (mgFtItemW[di].moving()) moving = true;
    }
    var tL = 4;
    for (var li = 0; li < activeDockIdx; li++) tL += 48;
    var tR = tL + 72;
    var movingFwd = tL > mgFtSelL.t || tR > mgFtSelR.t;
    mgFtSelL.t = tL;
    mgFtSelR.t = tR;
    if (movingFwd) {
      mgFtSelR.step(dt, 700, 0.70);
      mgFtSelL.step(dt, 300, 0.80);
    } else {
      mgFtSelL.step(dt, 700, 0.70);
      mgFtSelR.step(dt, 300, 0.80);
    }
    if (mgFtSelL.moving() || mgFtSelR.moving()) moving = true;

    if (mgPressed['ft_search']) { mgFtFabPress.t = 1; mgFtPillShove.t = 1; }
    else if (mgPendingRel['ft_search']) {
      if (mgFtFabPress.x >= 0.75) { mgPendingRel['ft_search'] = false; mgFtFabPress.t = 0; mgFtPillShove.t = 0; }
      else { mgFtFabPress.t = 1; mgFtPillShove.t = 1; }
    } else { mgFtFabPress.t = 0; mgFtPillShove.t = 0; }
    mgFtFabPress.step(dt, 240, 0.78);
    mgFtPillShove.step(dt, 60, 0.45);
    if (mgFtFabPress.moving() || mgFtPillShove.moving()) moving = true;

    var stepM = function (id, sp, ss, cp, rc, pc) {
      if (mgPressed[id]) { sp.t = 1; ss.t = 1; cp.t = pc; }
      else if (mgPendingRel[id]) {
        if (sp.x >= 0.75) { mgPendingRel[id] = false; sp.t = 0; ss.t = 0; cp.t = rc; }
        else { sp.t = 1; ss.t = 1; cp.t = pc; }
      } else { sp.t = 0; ss.t = 0; cp.t = rc; }
    };
    stepM('mc_prev', mgMcRP, mgMcRS, mgMcRC, 48, 20);
    stepM('mc_play', mgMcPP, mgMcPS, mgMcPC, isPlaying ? 24 : 48, 20);
    stepM('mc_next', mgMcFP, mgMcFS, mgMcFC, 48, 20);
    mgMcExp.t = 1;
    mgMcExp.step(dt, 95, isPlaying ? 0.68 : 1.0);
    mgMcRP.step(dt, 240, 0.78); mgMcPP.step(dt, 240, 0.78); mgMcFP.step(dt, 240, 0.78);
    mgMcRS.step(dt, 60, 0.45); mgMcPS.step(dt, 60, 0.45); mgMcFS.step(dt, 60, 0.45);
    mgMcRC.step(dt, 550, 0.80); mgMcPC.step(dt, 550, 0.80); mgMcFC.step(dt, 550, 0.80);
    mgPcR.step(dt, 260, 1.0); mgPcG.step(dt, 260, 1.0); mgPcB.step(dt, 260, 1.0);
    mgPrR.step(dt, 260, 1.0); mgPrG.step(dt, 260, 1.0); mgPrB.step(dt, 260, 1.0);
    mgPtR.step(dt, 260, 1.0); mgPtG.step(dt, 260, 1.0); mgPtB.step(dt, 260, 1.0);
    mgNpPcR.step(dt, 260, 1.0); mgNpPcG.step(dt, 260, 1.0); mgNpPcB.step(dt, 260, 1.0);
    mgNpPrR.step(dt, 260, 1.0); mgNpPrG.step(dt, 260, 1.0); mgNpPrB.step(dt, 260, 1.0);
    mgNpPtR.step(dt, 260, 1.0); mgNpPtG.step(dt, 260, 1.0); mgNpPtB.step(dt, 260, 1.0);
    var mcSprings = [mgMcExp, mgMcRP, mgMcPP, mgMcFP, mgMcRS, mgMcPS, mgMcFS, mgMcRC, mgMcPC, mgMcFC, mgPcR, mgPcG, mgPcB, mgPrR, mgPrG, mgPrB, mgPtR, mgPtG, mgPtB, mgNpPcR, mgNpPcG, mgNpPcB, mgNpPrR, mgNpPrG, mgNpPrB, mgNpPtR, mgNpPtG, mgNpPtB];
    for (var mi = 0; mi < mcSprings.length; mi++) {
      if (mcSprings[mi].moving()) { moving = true; break; }
    }
    return { moving: moving, isDesktop: isDesktop };
  }

  function mgGlTick(ts) {
    mgGlRafId = 0;
    if (!isOverlayOpen || controlTheme !== 'materialglass' || document.hidden) return;
    if (!ensureMgRenderers()) return;

    var dt = mgGlLastTs ? Math.min(0.032, (ts - mgGlLastTs) / 1000) : 0.016;
    mgGlLastTs = ts;
    var reduced = isReducedMotion();
    syncMgPaletteTargets();
    var stepRes = stepMgSprings(reduced ? 0.032 : dt);
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    var bpNow = mgBasePalette();
    var ppNow = mgPillPalette();
    var TA = bpNow.tintA;
    var npTA = mgColorMode === 'clear' ? (currentTheme === 'light' ? 0.48 : 0.18) : 0.75;
    var pcT = [mgPcR.x, mgPcG.x, mgPcB.x, TA];
    var prT = [mgPrR.x, mgPrG.x, mgPrB.x, ppNow.tintA];
    var npPcT = [mgNpPcR.x, mgNpPcG.x, mgNpPcB.x, npTA];

    // ---------- 1. #mgGlCanvasP1 removed: scrollable controls use zero-lag CSS liquid glass ----------

    // ---------- 2. #phone-p2 Wide 52x40 header + 64x96 | 128x96 | 64x96 GlassMediaControls ----------
    var p2El = $('phone-p2');
    var showP2 = p2El && curPhoneId === 'p2';
    if (showP2 && mgGlR.p2) {
      var r2 = mgGlR.p2;
      r2.count = 0;
      var p2Rect = p2El.getBoundingClientRect();
      var p2W = Math.max(1, Math.round(p2Rect.width));
      var p2H = Math.max(1, Math.round(p2Rect.height));

      var drawNpBtn = function (id, el) {
        if (!el) return;
        var br = el.getBoundingClientRect();
        if (br.width < 1 || br.height < 1) return;
        var pv = Math.max(0, mgGetPress(id).x);
        var sq = mgSq[id] ? mgSq[id].x : 0;
        var sc = 1 + pv * 0.12;
        var c = 20 * (1 - sq) + 12 * sq;
        r2.push((br.left - p2Rect.left) + br.width / 2, (br.top - p2Rect.top) + br.height / 2, 52 * sc, 40 * sc, [c, c, c, c], npPcT, 0, 8, 3, dpr);
      };
      drawNpBtn('np_back', p2El.querySelector('.p2-header .circle-btn'));
      drawNpBtn('np_more', $('btnP2More'));

      var mcPrevEl = $('btnP2Prev');
      var mcPlayEl = $('btnP2Play');
      var mcNextEl = $('btnP2Next');
      var mcCy = p2H - 118;
      if (mcPlayEl) {
        var playRect = mcPlayEl.getBoundingClientRect();
        mcCy = (playRect.top - p2Rect.top) + playRect.height / 2;
        var fit = Math.min(1, (p2W - 44) / 292);
        var eV = Math.max(0.05, mgMcExp.x);
        var col = Math.max(0, 1 - eV);
        var mR = 60 * Math.max(0, Math.min(1, 4 * eV * col));
        var rv = Math.max(0, mgMcRP.x), pl = Math.max(0, mgMcPP.x), fv = Math.max(0, mgMcFP.x);
        var rs = mgMcRS.x, ps = mgMcPS.x, fs = mgMcFS.x;
        var rW0 = 64 + rv * 7.68 - ps * 7.68;
        var fW0 = 64 + fv * 7.68 - ps * 7.68;
        var pW0 = Math.max(40, 128 + pl * 15.36 - (rs + fs) * 7.68);
        var lG = 8 - ((rv - rs) * 7.68 + (pl - ps) * 7.68);
        var rG = 8 - ((fv - fs) * 7.68 + (pl - ps) * 7.68);
        var pX = eV * (rW0 + lG);
        var fX = pX + pW0 - fW0 + eV * (fW0 + rG);
        var tW = Math.max(pX + pW0, fX + fW0);
        var oX = (p2W - tW * fit) / 2;
        var rW = rW0 * fit, rH = 96 * (1 + rv * 0.12) * fit;
        var pW = pW0 * fit, pH = 96 * (1 + pl * 0.12) * fit;
        var fW = fW0 * fit, fH = 96 * (1 + fv * 0.12) * fit;
        var rCx = oX + (rW0 / 2) * fit;
        var pCx = oX + (pX + pW0 / 2) * fit;
        var fCx = oX + (fX + fW0 / 2) * fit;
        var rc = mgMcRC.x * fit;
        var pc = mgMcPC.x * fit;
        var fc = mgMcFC.x * fit;
        var pressMerge = Math.max(rv, pl, fv) > 0.02 ? Math.max(mR, 18 * fit * Math.max(rv, pl, fv)) : mR;
        r2.push(rCx, mcCy, rW, rH, [rc, rc, rc, rc], npPcT, pressMerge, 20 * fit, 6 * fit, dpr);
        r2.push(fCx, mcCy, fW, fH, [fc, fc, fc, fc], npPcT, pressMerge, 20 * fit, 6 * fit, dpr);
        r2.push(pCx, mcCy, pW, pH, [pc, pc, pc, pc], [mgNpPtR.x, mgNpPtG.x, mgNpPtB.x, npTA], pressMerge, 20 * fit, 6 * fit, dpr);
        if (mcPrevEl) mcPrevEl.style.transform = 'translate3d(' + (rCx - (p2W / 2 - 104 * fit)).toFixed(2) + 'px,0,0)';
        if (mcPlayEl) mcPlayEl.style.transform = 'translate3d(' + (pCx - p2W / 2).toFixed(2) + 'px,0,0)';
        if (mcNextEl) mcNextEl.style.transform = 'translate3d(' + (fCx - (p2W / 2 + 104 * fit)).toFixed(2) + 'px,0,0)';
      }

      var artKey = mgNpPalette.artSafe ? mgNpPalette.artSrc : 'noart';
      var bgKey2 = 'p2_' + mgNpPalette.top + '_' + mgNpPalette.low + '_' + mgNpPalette.deep + '_' + mgNpPalette.accent + '_' + Math.round(mcCy) + '_' + artKey + '_' + p2W + 'x' + p2H;
      r2.flush(p2W, p2H, dpr, 100, 32, false, bgKey2, function (c, cw, ch, bw, bh, bd) {
        drawMgNpBackdrop(c, cw, ch, bw, bh, bd, mcCy);
      });
    } else if (mgGlR.p2) {
      mgGlR.p2.count = 0;
      mgGlR.p2.flush(1, 1, 1, 100, 32, false, 'empty', function () {});
    }

    // ---------- 3. #mgGlCanvasChrome fixed header GlassIconButton (40x40) + GlassHorizontalFloatingToolbar ----------
    var rc = mgGlR.chrome;
    if (rc && curPhoneId !== 'p2') {
      rc.count = 0;
      var vw = Math.max(1, window.innerWidth || document.documentElement.clientWidth || 390);
      var vh = Math.max(1, window.innerHeight || document.documentElement.clientHeight || 812);
      var hMorphSc = 1;
      if (mgHeaderMorphStartTs > 0) {
        var hmT = (Date.now() - mgHeaderMorphStartTs) / (mgHeaderMorphMode === 'out' ? 160 : 280);
        if (hmT >= 1) {
          mgHeaderMorphStartTs = 0;
        } else {
          var easeHm = 1 - Math.pow(1 - hmT, 3);
          hMorphSc = mgHeaderMorphMode === 'out' ? (1 - 0.28 * easeHm) : (0.72 + 0.28 * easeHm);
        }
      }
      var drawChromeIB = function (id, el) {
        if (!el) return;
        var br = el.getBoundingClientRect();
        if (br.width < 1 || br.height < 1) return;
        var pv = Math.max(0, mgGetPress(id).x);
        var sq = mgSq[id] ? mgSq[id].x : 0;
        var sc = (1 + pv * 0.12) * hMorphSc;
        var c = 20 * (1 - sq) + 12 * sq;
        rc.push(br.left + br.width / 2, br.top + br.height / 2, 40 * sc, 40 * sc, [c, c, c, c], pcT, 0, 8, 3, dpr);
      };
      if (curPhoneId === 'p1') {
        drawChromeIB('h_back', $('btnP1BackHub'));
        drawChromeIB('h_heart', $('btnP1Heart'));
      } else if (curPhoneId === 'p3') {
        var p3El = $('phone-p3');
        drawChromeIB('p3_back', p3El ? p3El.querySelector('.p3-header .circle-btn') : null);
        drawChromeIB('p3_heart', $('btnP3Heart'));
      }

      var clusterEl = $('p1DockCluster');
      var dockEl = $('p1Dock');
      var searchOpen = Boolean(clusterEl && (clusterEl.classList.contains('is-search-open') || clusterEl.classList.contains('is-search-kb-wait') || clusterEl.classList.contains('is-search-closing')));
      var dockVisible = Boolean(dockEl && curPhoneId !== 'settings' && (stepRes.isDesktop || !searchOpen));
      var pillEl = $('p1DockSlidingPill');
      if (dockVisible) {
        var dr = dockEl.getBoundingClientRect();
        var fp = Math.max(0, mgFtFabPress.x);
        var fs = mgFtPillShove.x;
        var fHG = (56 * 0.12) / 2;
        var rawLen = 4 + mgFtItemW[0].x + mgFtItemW[1].x + mgFtItemW[2].x + mgFtItemW[3].x + 4;
        var lenShoved = Math.max(160, rawLen - fs * fHG);
        var fabBg = overlayEl.querySelector('.mp-dock-search-orb-bg');
        var fr = fabBg ? fabBg.getBoundingClientRect() : null;
        if (stepRes.isDesktop) {
          rc.push(dr.left + dr.width / 2, dr.top + dr.height / 2, 64, lenShoved, [32, 32, 32, 32], pcT, 0, 12, 4, dpr);
          if (fr && fr.width > 1) {
            rc.push(fr.left + fr.width / 2, fr.top + fr.height / 2, 56 + fp * 2 * fHG, 56 + fp * 2 * fHG, [16, 16, 16, 16], prT, 0, 12, 4, dpr);
          }
          if (pillEl) {
            pillEl.style.left = '4px';
            pillEl.style.top = mgFtSelL.x.toFixed(2) + 'px';
            pillEl.style.width = '56px';
            pillEl.style.height = Math.max(48, mgFtSelR.x - mgFtSelL.x).toFixed(2) + 'px';
            pillEl.style.transform = 'none';
          }
        } else {
          var restL = dr.left;
          var pillCx = restL + lenShoved / 2;
          rc.push(pillCx, dr.top + dr.height / 2, lenShoved, 64, [32, 32, 32, 32], pcT, 0, 12, 4, dpr);
          if (fr && fr.width > 1) {
            rc.push(fr.left + fr.width / 2, fr.top + fr.height / 2, 56 + fp * 2 * fHG, 56 + fp * 2 * fHG, [16, 16, 16, 16], prT, 0, 12, 4, dpr);
          }
          if (pillEl) {
            pillEl.style.top = '4px';
            pillEl.style.left = mgFtSelL.x.toFixed(2) + 'px';
            pillEl.style.height = '56px';
            pillEl.style.width = Math.max(48, mgFtSelR.x - mgFtSelL.x).toFixed(2) + 'px';
            pillEl.style.transform = 'none';
          }
        }
      }

      var p1ScEl = $('phone-p1') ? $('phone-p1').querySelector('.p1-scroll') : null;
      var scYc = p1ScEl ? p1ScEl.scrollTop : 0;
      var bgKeyC = 'ch_' + curPhoneId + '_' + (currentTheme === 'light' ? 1 : 0) + '_' + Math.round(scYc) + '_' + vw + 'x' + vh;
      rc.flush(vw, vh, dpr, 80, 20, false, bgKeyC, function (c, cw, ch, bw, bh, bd) {
        drawMgHomeBackdrop(c, cw, ch, bw, bh, bd, scYc, null, null);
      });
    } else if (rc) {
      rc.count = 0;
      rc.flush(1, 1, 1, 80, 20, false, 'empty', function () {});
    }

    if (stepRes.moving || ts < mgGlBurstUntil) {
      mgGlRafId = requestAnimationFrame(mgGlTick);
    }
  }

  function kickMgGl(burstMs) {
    if (!isOverlayOpen || controlTheme !== 'materialglass' || document.hidden) {
      if (mgGlRafId) {
        cancelAnimationFrame(mgGlRafId);
        mgGlRafId = 0;
      }
      return;
    }
    var dur = typeof burstMs === 'number' ? burstMs : 280;
    mgGlBurstUntil = Math.max(mgGlBurstUntil, performance.now() + dur);
    if (!mgGlRafId) {
      mgGlLastTs = 0;
      mgGlRafId = requestAnimationFrame(mgGlTick);
    }
  }

  function mgPressIdForTarget(el) {
    if (!el || !el.closest) return '';
    if (el.closest('#btnP2Prev')) return 'mc_prev';
    if (el.closest('#btnP2Play')) return 'mc_play';
    if (el.closest('#btnP2Next')) return 'mc_next';
    if (el.closest('#phone-p2 .p2-header .circle-btn')) return 'np_back';
    if (el.closest('#btnP2More')) return 'np_more';
    if (el.closest('#btnP1BackHub')) return 'h_back';
    if (el.closest('#btnP1Heart')) return 'h_heart';
    if (el.closest('#phone-p3 .p3-header .circle-btn')) return 'p3_back';
    if (el.closest('#btnP3Heart')) return 'p3_heart';
    if (el.closest('#btnP1DockSearch')) return 'ft_search';
    var srcTab = el.closest('#p1SourceSegBar .ms-seg-tab');
    if (srcTab) {
      var sList = overlayEl.querySelectorAll('#p1SourceSegBar .ms-seg-tab');
      for (var si = 0; si < sList.length; si++) { if (sList[si] === srcTab) return 'src_' + si; }
    }
    var chTab = el.closest('#phone-p1 .chip-row .chip');
    if (chTab) {
      var cList = overlayEl.querySelectorAll('#phone-p1 .chip-row .chip');
      for (var ci = 0; ci < cList.length; ci++) { if (cList[ci] === chTab) return 'ch_' + ci; }
    }
    var rp = el.closest('#p1TrackList .row-play-btn');
    if (rp) {
      var rList = overlayEl.querySelectorAll('#p1TrackList .row-play-btn');
      for (var ri = 0; ri < rList.length; ri++) { if (rList[ri] === rp) return 'rp_' + ri; }
    }
    return '';
  }

  function isWavySeekbarEnabled() {
    return seekbarStyle === 'wavy' || seekbarStyle === 'wavy-dot';
  }

  function loadControlTheme() {
    try {
      var saved = localStorage.getItem(CONTROL_THEME_KEY);
      if (saved === 'materialglass' || saved === 'default') controlTheme = saved;
      var savedSeek = localStorage.getItem(SEEKBAR_STYLE_KEY);
      if (savedSeek === 'default' || savedSeek === 'wavy' || savedSeek === 'wavy-dot') {
        seekbarStyle = savedSeek;
      } else {
        seekbarStyle = controlTheme === 'materialglass' ? 'wavy' : 'default';
      }
      var savedMode = localStorage.getItem(MG_COLOR_MODE_KEY);
      if (savedMode === 'default' || savedMode === 'material' || savedMode === 'custom' || savedMode === 'clear') mgColorMode = savedMode;
      var savedHex = localStorage.getItem(MG_CUSTOM_HEX_KEY);
      if (savedHex && /^#[0-9a-fA-F]{6}$/.test(savedHex)) mgCustomHex = savedHex.toUpperCase();
      var savedPillMode = localStorage.getItem(MG_PILL_MODE_KEY);
      if (savedPillMode === 'match' || savedPillMode === 'custom') mgPillMode = savedPillMode;
      var savedPillHex = localStorage.getItem(MG_PILL_HEX_KEY);
      if (savedPillHex && /^#[0-9a-fA-F]{6}$/.test(savedPillHex)) mgPillHex = savedPillHex.toUpperCase();
      var savedOff = Number(localStorage.getItem(SYNC_OFFSET_KEY) || 0);
      if (!isNaN(savedOff)) syncManualOffsetMs = Math.max(-500, Math.min(500, savedOff));
    } catch (_) {}
  }

  function applySeekbarStyle(styleName, persist) {
    seekbarStyle = (styleName === 'wavy' || styleName === 'wavy-dot') ? styleName : 'default';
    if (persist) {
      try { localStorage.setItem(SEEKBAR_STYLE_KEY, seekbarStyle); } catch (_) {}
    }
    if (overlayEl) overlayEl.classList.toggle('is-seek-wavy', isWavySeekbarEnabled());
    var badge = $('profileSeekbarStyleBadge');
    if (badge) {
      badge.textContent = seekbarStyle === 'wavy' ? 'Material Pill' : (seekbarStyle === 'wavy-dot' ? 'Material Round' : 'Default');
    }
    var seg = $('profileSeekbarStyleSeg');
    if (seg) {
      seg.querySelectorAll('[data-seekbar-style]').forEach(function (b) {
        var act = b.dataset.seekbarStyle === seekbarStyle;
        b.classList.toggle('is-active', act);
        b.setAttribute('aria-selected', String(act));
      });
    }
    kickMgWaveLoop();
  }

  function stopMgWaveLoop() {
    if (mgWaveTimerId) {
      clearTimeout(mgWaveTimerId);
      mgWaveTimerId = 0;
    }
    if (mgWaveRafId) {
      cancelAnimationFrame(mgWaveRafId);
      mgWaveRafId = 0;
    }
  }

  function ensureMgWaveResizeObserver(canvas) {
    if (!canvas || mgWaveObservedCanvas === canvas) return;
    if (mgWaveResizeObs) {
      try { mgWaveResizeObs.disconnect(); } catch (_) {}
      mgWaveResizeObs = null;
    }
    mgWaveObservedCanvas = canvas;
    var r = canvas.getBoundingClientRect ? canvas.getBoundingClientRect() : null;
    mgWaveCssW = (r && r.width > 1) ? r.width : (canvas.parentElement ? canvas.parentElement.clientWidth : 280);
    if (typeof ResizeObserver !== 'undefined') {
      try {
        mgWaveResizeObs = new ResizeObserver(function (entries) {
          var ent = entries && entries[0];
          var w = (ent && ent.contentRect && ent.contentRect.width) ? ent.contentRect.width : 0;
          if (w > 1) mgWaveCssW = w;
        });
        mgWaveResizeObs.observe(canvas);
      } catch (_) {}
    }
  }

  function scheduleMgWaveNext(waitMs) {
    if (!isOverlayOpen || !isWavySeekbarEnabled() || curPhoneId !== 'p2' || document.hidden) return;
    if (waitMs > 1) {
      mgWaveTimerId = setTimeout(function () {
        mgWaveTimerId = 0;
        if (!isOverlayOpen || !isWavySeekbarEnabled() || curPhoneId !== 'p2' || document.hidden) return;
        mgWaveRafId = requestAnimationFrame(drawMgWavyFrame);
      }, waitMs);
    } else {
      mgWaveRafId = requestAnimationFrame(drawMgWavyFrame);
    }
  }

  function drawMgWavyFrame(ts) {
    mgWaveRafId = 0;
    if (!isOverlayOpen || !isWavySeekbarEnabled() || curPhoneId !== 'p2' || document.hidden) {
      stopMgWaveLoop();
      return;
    }
    var canvas = $('mgWavyCanvas');
    if (!canvas) return;
    var ctx = canvas.getContext('2d');
    if (!ctx) return;
    var dt = mgWaveLastTs ? Math.min(0.05, (ts - mgWaveLastTs) / 1000) : 0.016;
    mgWaveLastTs = ts;
    ensureMgWaveResizeObserver(canvas);
    if (mgWaveCssW <= 1) {
      var r0 = canvas.getBoundingClientRect ? canvas.getBoundingClientRect() : null;
      mgWaveCssW = (r0 && r0.width > 1) ? r0.width : (canvas.parentElement ? canvas.parentElement.clientWidth : 280);
    }
    var cssW = Math.max(1, mgWaveCssW);
    var cssH = 36;
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    var cw = Math.max(1, Math.round(cssW * dpr));
    var ch = Math.max(1, Math.round(cssH * dpr));
    if (canvas.width !== cw || canvas.height !== ch) {
      canvas.width = cw;
      canvas.height = ch;
    }
    var t = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
    var dur = t ? Math.max(1, Number(t.duration) || curDuration || 1) : 1;
    var displayTime = isSeeking ? seekPreviewVal : curTime;
    var f = t ? Math.max(0, Math.min(1, displayTime / dur)) : 0;
    var reduced = isReducedMotion();
    var targetAmp = (isPlaying && !isSeeking && !reduced && t) ? 1 : 0;
    mgWaveAmp += (targetAmp - mgWaveAmp) * Math.min(1, dt * 8.5);
    if (Math.abs(targetAmp - mgWaveAmp) < 0.008) mgWaveAmp = targetAmp;
    if (isPlaying && !isSeeking && !reduced && t) mgWavePhase += dt * 5.2;

    var priHex = mgNpPalette.priHex || '#A6D957';
    var prgb = mgNpPalette.priRgb || [166, 217, 87];
    if (mgPillMode === 'custom') {
      var pillCustomRgb = mgParseHexRgb(mgPillHex, prgb);
      priHex = rgbHex(pillCustomRgb);
      prgb = pillCustomRgb;
    } else if (mgColorMode === 'clear') {
      priHex = '#F4F6F8';
      prgb = [244, 246, 248];
    } else if (mgColorMode === 'custom' || mgColorMode === 'material') {
      var bpWave = mgBasePalette();
      priHex = bpWave.fgHex;
      prgb = bpWave.priRgb255;
    }
    var trCol = 'rgba(' + prgb[0] + ', ' + prgb[1] + ', ' + prgb[2] + ', 0.24)';
    var cy = ch / 2;
    var isDot = seekbarStyle === 'wavy-dot';

    ctx.clearRect(0, 0, cw, ch);
    if (isDot) {
      var dotR = (isSeeking ? 8.5 : 7) * dpr;
      var dotPad = 8.5 * dpr;
      var dotTx = dotPad + f * (cw - dotPad * 2);
      if (dotTx < cw - dotPad) {
        ctx.beginPath();
        ctx.moveTo(dotTx, cy);
        ctx.lineTo(cw - dotPad, cy);
        ctx.strokeStyle = trCol;
        ctx.lineWidth = 4 * dpr;
        ctx.lineCap = 'round';
        ctx.stroke();
      }
      if (dotTx > dotPad) {
        ctx.beginPath();
        var dotAmpPx = mgWaveAmp * 3.5 * dpr;
        for (var dx = dotPad; dx <= dotTx; dx += 2 * dpr) {
          var dy = cy + Math.sin(dx * (Math.PI * 2 / (28 * dpr)) - mgWavePhase) * dotAmpPx;
          if (dx === dotPad) ctx.moveTo(dx, dy);
          else ctx.lineTo(dx, dy);
        }
        ctx.strokeStyle = priHex;
        ctx.lineWidth = 4 * dpr;
        ctx.lineCap = 'round';
        ctx.stroke();
      }
      ctx.fillStyle = priHex;
      ctx.beginPath();
      ctx.arc(dotTx, cy, dotR, 0, Math.PI * 2);
      ctx.fill();
    } else {
      var pad = 2 * dpr;
      var tx = pad + f * (cw - pad * 2);
      var tw = 4 * dpr;
      var th = 28 * dpr;
      var gap = 6 * dpr;
      if (tx + tw / 2 + gap < cw - pad) {
        ctx.beginPath();
        ctx.moveTo(tx + tw / 2 + gap, cy);
        ctx.lineTo(cw - pad, cy);
        ctx.strokeStyle = trCol;
        ctx.lineWidth = 4 * dpr;
        ctx.lineCap = 'round';
        ctx.stroke();
      }
      var aEnd = Math.max(pad, tx - tw / 2 - gap);
      if (aEnd > pad) {
        ctx.beginPath();
        var ampPx = mgWaveAmp * 3.5 * dpr;
        for (var x = pad; x <= aEnd; x += 2 * dpr) {
          var y = cy + Math.sin(x * (Math.PI * 2 / (28 * dpr)) - mgWavePhase) * ampPx;
          if (x === pad) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
        ctx.strokeStyle = priHex;
        ctx.lineWidth = 4 * dpr;
        ctx.lineCap = 'round';
        ctx.stroke();
      }
      ctx.fillStyle = priHex;
      ctx.beginPath();
      if (typeof ctx.roundRect === 'function') {
        ctx.roundRect(tx - tw / 2, cy - th / 2, tw, th, tw / 2);
      } else {
        ctx.rect(tx - tw / 2, cy - th / 2, tw, th);
      }
      ctx.fill();
    }

    if ((isPlaying && !isSeeking && !reduced && t) || mgWaveAmp !== targetAmp) {
      scheduleMgWaveNext(MG_WAVE_FRAME_MS);
    }
  }

  function kickMgWaveLoop(immediate) {
    if (!isOverlayOpen || !isWavySeekbarEnabled() || curPhoneId !== 'p2' || document.hidden) {
      stopMgWaveLoop();
      return;
    }
    if (immediate === true && mgWaveTimerId) {
      clearTimeout(mgWaveTimerId);
      mgWaveTimerId = 0;
    }
    if (!mgWaveRafId && !mgWaveTimerId) {
      mgWaveLastTs = 0;
      mgWaveRafId = requestAnimationFrame(drawMgWavyFrame);
    }
  }

  function applyControlTheme(themeName, persist) {
    controlTheme = themeName === 'materialglass' ? 'materialglass' : 'default';
    if (persist) {
      try { localStorage.setItem(CONTROL_THEME_KEY, controlTheme); } catch (_) {}
    }
    var isMg = controlTheme === 'materialglass';
    if (overlayEl) overlayEl.classList.toggle('is-theme-mg', isMg);

    var badge = $('profileControlThemeBadge');
    if (badge) badge.textContent = isMg ? 'MaterialGlass' : 'Default';
    var seg = $('profileControlThemeSeg');
    if (seg) {
      seg.classList.toggle('pos-1', isMg);
      seg.querySelectorAll('[data-control-theme]').forEach(function (b) {
        var act = b.dataset.controlTheme === controlTheme;
        b.classList.toggle('is-active', act);
        b.setAttribute('aria-selected', String(act));
      });
    }

    var p1Back = $('btnP1BackHub');
    if (p1Back) p1Back.innerHTML = MYSERVER_BACK_SVG;
    var p2Back = overlayEl ? overlayEl.querySelector('#phone-p2 .p2-header .circle-btn') : null;
    if (p2Back) p2Back.innerHTML = isMg ? MG_BACK_ARROW : DEF_NP_BACK;
    var p3Back = overlayEl ? overlayEl.querySelector('#phone-p3 .p3-header .circle-btn') : null;
    if (p3Back) p3Back.innerHTML = isMg ? MG_BACK_CHEVRON : DEF_P3_BACK;
    var p4Back = overlayEl ? overlayEl.querySelector('#phone-settings .p3-header .circle-btn') : null;
    if (p4Back) p4Back.innerHTML = isMg ? MG_BACK_CHEVRON : DEF_P3_BACK;
    var p2More = $('btnP2More');
    if (p2More) p2More.innerHTML = isMg ? MG_MORE_SVG : DEF_MORE_SVG;
    var p2Prev = $('btnP2Prev');
    if (p2Prev) p2Prev.innerHTML = isMg ? MG_PREV_SVG : DEF_PREV_SVG;
    var p2Next = $('btnP2Next');
    if (p2Next) p2Next.innerHTML = isMg ? MG_NEXT_SVG : DEF_NEXT_SVG;
    var dockBtns = overlayEl ? overlayEl.querySelectorAll('#p1Dock .dock-item') : [];
    for (var di = 0; di < dockBtns.length && di < 4; di++) {
      dockBtns[di].innerHTML = isMg ? MG_DOCK_ICONS[di] : DEF_DOCK_ICONS[di];
    }
    var searchBtn = $('btnP1DockSearch');
    if (searchBtn) {
      var oldIco = searchBtn.querySelector('.mp-dock-search-ico');
      if (oldIco) oldIco.outerHTML = isMg ? MG_SEARCH_ICO : DEF_SEARCH_ICO;
    }

    if (isMg) {
      ensureMgRenderers();
      applyMgColorCssVars();
    } else if (mgGlRafId) {
      cancelAnimationFrame(mgGlRafId);
      mgGlRafId = 0;
    }
    var mgSec = $('profileMgColorSection');
    if (mgSec) mgSec.hidden = false;
    if (!isMg) {
      if ($('btnP2Prev')) $('btnP2Prev').style.transform = '';
      if ($('btnP2Play')) $('btnP2Play').style.transform = '';
      if ($('btnP2Next')) $('btnP2Next').style.transform = '';
    }
    syncDockPill();
    syncNowPlaying();
    kickMgWaveLoop();
    kickMgGl(420);
  }

  function closeMgRadialMenu() {
    if (!mgRadialOpen) return;
    mgRadialOpen = false;
    var bd = $('mgRadialBackdrop');
    var menu = $('mgRadialMenu');
    if (bd) bd.classList.remove('is-open');
    if (menu) menu.classList.remove('is-open');
    setTimeout(function () {
      if (!mgRadialOpen) {
        if (bd) bd.hidden = true;
        if (menu) menu.hidden = true;
      }
    }, 220);
  }

  function openMgRadialMenu(clientX, clientY, trackIdx) {
    if (controlTheme !== 'materialglass' || !overlayEl) return;
    var tr = TRACKS[trackIdx];
    if (!tr) return;
    var bd = $('mgRadialBackdrop');
    var menu = $('mgRadialMenu');
    if (!bd || !menu) return;
    mgRadialTrackIdx = trackIdx;
    var vw = window.innerWidth || 390;
    var vh = window.innerHeight || 800;
    var cx = Math.max(76, Math.min(vw - 76, clientX));
    var cy = Math.max(108, Math.min(vh - 96, clientY));
    var radius = 78;
    var flipDown = cy < 150;
    var angles = flipDown ? [20, 68, 112, 160] : [-155, -112, -68, -25];
    var actions = [
      { id: 'play-next', lbl: 'Next', svg: '<svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><polygon points="5,5 16,12 5,19"/><rect x="16.9" y="5" width="2.6" height="14" rx="1"/></svg>' },
      { id: 'add-queue', lbl: 'Queue', svg: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="4" y1="6" x2="15" y2="6"/><line x1="4" y1="12" x2="12" y2="12"/><line x1="4" y1="18" x2="10" y2="18"/><path d="M17 11v8M13 15h8"/></svg>' },
      { id: 'fav', lbl: tr.liked ? 'Unlove' : 'Love', svg: '<svg width="18" height="18" viewBox="0 0 24 24" fill="' + (tr.liked ? '#ff6b7a' : 'none') + '" stroke="' + (tr.liked ? '#ff6b7a' : 'currentColor') + '" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20.5C12 20.5 3.5 14.9 3.5 9.1C3.5 6.1 5.8 3.9 8.5 3.9C10.1 3.9 11.4 4.7 12 6C12.6 4.7 13.9 3.9 15.5 3.9C18.2 3.9 20.5 6.1 20.5 9.1C20.5 14.9 12 20.5 12 20.5Z"/></svg>' },
      { id: 'details', lbl: 'Info', svg: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><line x1="12" y1="11" x2="12" y2="16"/><circle cx="12" cy="7.8" r="1.1" fill="currentColor" stroke="none"/></svg>' }
    ];
    menu.style.left = cx + 'px';
    menu.style.top = cy + 'px';
    menu.innerHTML = '<div class="mg-radial-anchor" aria-hidden="true"></div>' + actions.map(function (a, i) {
      var rad = (angles[i] * Math.PI) / 180;
      var rx = (Math.cos(rad) * radius).toFixed(1) + 'px';
      var ry = (Math.sin(rad) * radius).toFixed(1) + 'px';
      return '<button type="button" class="mg-radial-item" role="menuitem" data-mg-rad="' + a.id + '" style="--rx:' + rx + ';--ry:' + ry + ';--ri:' + i + ';" aria-label="' + a.lbl + '">' + a.svg + '<span class="mg-radial-lbl">' + a.lbl + '</span></button>';
    }).join('');
    bd.hidden = false;
    menu.hidden = false;
    mgRadialOpen = true;
    requestAnimationFrame(function () {
      if (!mgRadialOpen) return;
      bd.classList.add('is-open');
      menu.classList.add('is-open');
    });
  }

  function scheduleBuffering(on) {
    if (bufferTimer) {
      clearTimeout(bufferTimer);
      bufferTimer = null;
    }
    if (!on) {
      if (isBuffering) {
        isBuffering = false;
        syncNowPlaying();
      }
      return;
    }
    var t = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
    if (!t || t.source === 'phone') {
      isBuffering = false;
      return;
    }
    bufferTimer = setTimeout(function () {
      bufferTimer = null;
      var cur = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
      if (cur && cur.source !== 'phone' && isPlaying) {
        isBuffering = true;
        syncNowPlaying();
      }
    }, 350);
  }

  function isEqActiveNow() {
    if (!eqEnabled) return false;
    if (eqPreset !== 'Flat' || bassBoost > 0) return true;
    for (var i = 0; i < eqBands.length; i++) {
      if (eqBands[i] !== 0) return true;
    }
    return false;
  }

  function maybeConnectWebAudioEq() {
    if (!audioEl || audioCtx || !isEqActiveNow()) return;
    if (!audioEl.crossOrigin) {
      var curUrl = audioEl.src;
      var pos = audioEl.currentTime || curTime || 0;
      var wasPlaying = !audioEl.paused;
      audioEl.crossOrigin = 'anonymous';
      if (curUrl) {
        pendingResumeSeek = pos;
        audioEl.src = curUrl;
        audioEl.load();
        if (wasPlaying) audioEl.play().catch(function () {});
      }
    }
    connectWebAudioEq();
  }

  function ensureAudioEl() {
    if (audioEl) return audioEl;
    if (typeof Audio === 'undefined') return null;
    audioEl = new Audio();
    audioEl.preload = 'metadata';
    audioEl.addEventListener('timeupdate', function () {
      if (!audioEl || remoteDeviceId !== 'phone') return;
      if (isSeeking || audioEl.seeking || Date.now() < seekCommitGuardUntil) return;
      curTime = audioEl.currentTime || 0;
      if (Number.isFinite(audioEl.duration) && audioEl.duration > 0) {
        curDuration = audioEl.duration;
        if (curIdx >= 0 && TRACKS[curIdx]) TRACKS[curIdx].duration = curDuration;
      }
      saveLastPlayed(false);
      syncPlaybackProgressTick();
    });
    audioEl.addEventListener('waiting', function () {
      if (remoteDeviceId !== 'phone') return;
      scheduleBuffering(true);
    });
    audioEl.addEventListener('canplay', function () {
      scheduleBuffering(false);
    });
    audioEl.addEventListener('seeked', function () {
      scheduleBuffering(false);
      if (remoteDeviceId === 'phone') pushSyncPlaybackStatusNow(false);
    });
    audioEl.addEventListener('playing', function () {
      if (remoteDeviceId !== 'phone') return;
      cancelEqCtxIdleSuspend();
      scheduleBuffering(false);
      isPlaying = true;
      syncNowPlaying();
      updatePlayingRowState();
      schedulePreloadNextTrack();
      pushSyncPlaybackStatusNow(true);
    });
    audioEl.addEventListener('loadedmetadata', function () {
      if (!audioEl || remoteDeviceId !== 'phone') return;
      if (Number.isFinite(audioEl.duration) && audioEl.duration > 0) {
        curDuration = audioEl.duration;
        if (curIdx >= 0 && TRACKS[curIdx]) TRACKS[curIdx].duration = curDuration;
      }
      if (pendingResumeSeek > 0) {
        try { audioEl.currentTime = Math.min(pendingResumeSeek, Math.max(0, (audioEl.duration || pendingResumeSeek) - 0.5)); } catch (_) {}
        curTime = audioEl.currentTime || pendingResumeSeek;
        pendingResumeSeek = 0;
      }
      syncNowPlaying();
      pushSyncPlaybackStatusNow(true);
    });
    audioEl.addEventListener('play', function () {
      if (remoteDeviceId !== 'phone') return;
      cancelEqCtxIdleSuspend();
      isPlaying = true;
      syncNowPlaying();
      updatePlayingRowState();
    });
    audioEl.addEventListener('pause', function () {
      if (remoteDeviceId !== 'phone') {
        scheduleBuffering(false);
        return;
      }
      scheduleBuffering(false);
      isPlaying = false;
      scheduleEqCtxIdleSuspend();
      saveLastPlayed(true);
      syncNowPlaying();
      updatePlayingRowState();
      pushSyncPlaybackStatusNow(true);
    });
    audioEl.addEventListener('ended', function () {
      scheduleBuffering(false);
      if (remoteDeviceId !== 'phone') return;
      if (syncRoom && syncRoom.code && !isRoomHost()) {
        return;
      }
      if (sleepMode === 'eot') {
        sleepMode = 'off';
        var slVal = $('msSleepVal');
        if (slVal) slVal.textContent = 'Off';
        setPlaying(false);
        msToast('Sleep timer stopped playback');
        return;
      }
      if (repeatIdx === 2 && curIdx >= 0) {
        audioEl.currentTime = 0;
        audioEl.play().catch(function () {});
        return;
      }
      if (repeatIdx === 0 && curIdx >= 0) {
        var endPool = getPlaybackPool();
        var endPos = endPool.indexOf(curIdx);
        if (endPos === -1 || endPos >= endPool.length - 1) {
          isPlaying = false;
          curTime = 0;
          if (audioEl) {
            try { audioEl.currentTime = 0; } catch (_) {}
          }
          scheduleEqCtxIdleSuspend();
          syncNowPlaying();
          updatePlayingRowState();
          return;
        }
      }
      nextTrack();
    });
    audioEl.addEventListener('error', function () {
      if (!audioEl || !audioEl.getAttribute('src') || remoteDeviceId !== 'phone' || roomBufActive) return;
      var mediaErrPre = null;
      try { mediaErrPre = audioEl.error; } catch (_) {}
      if (mediaErrPre && mediaErrPre.code === 1) return;
      var curTrack = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
      if (curTrack && curTrack.streamUrl && !isSameAudioSrc(audioEl, curTrack.streamUrl)) return;
      if (curTrack && audioEl.crossOrigin === 'anonymous' && !audioCtx && crossOriginRetryKey !== curTrack.key) {
        crossOriginRetryKey = curTrack.key;
        var retryPos = curTime || 0;
        audioEl.removeAttribute('crossorigin');
        audioEl.crossOrigin = null;
        pendingResumeSeek = retryPos;
        audioEl.src = curTrack.streamUrl;
        audioEl.load();
        var coReqId = ++localPlayReqSeq;
        audioEl.play().catch(function (err) {
          if (coReqId !== localPlayReqSeq || (err && err.name === 'AbortError')) return;
        });
        return;
      }
      if (curTrack && curTrack.source === 'phone' && curTrack.path && localFallbackRetryKey !== curTrack.key) {
        localFallbackRetryKey = curTrack.key;
        var curSrcAbs = resolveAbsUrl(audioEl.src || audioEl.getAttribute('src') || '');
        var curIsLoopback = curSrcAbs.indexOf('http://127.0.0.1:') === 0;
        var altBaseUrl = buildLocalMediaStreamUrl(curTrack.path, curIsLoopback);
        var altUrl = altBaseUrl;
        if (stripRetryParam(resolveAbsUrl(altBaseUrl)) === stripRetryParam(curSrcAbs)) {
          altUrl = altBaseUrl + (altBaseUrl.indexOf('?') >= 0 ? '&' : '?') + '_r=' + Date.now();
        }
        curTrack.streamUrl = altBaseUrl;
        var fbPos = curTime > 0 ? curTime : 0;
        try {
          audioEl.removeAttribute('src');
          audioEl.load();
        } catch (_) {}
        pendingResumeSeek = fbPos;
        audioEl.src = altUrl;
        audioEl.load();
        var fbReqId = ++localPlayReqSeq;
        audioEl.play().catch(function (err) {
          if (fbReqId !== localPlayReqSeq || (err && err.name === 'AbortError')) return;
          isPlaying = false;
          syncNowPlaying();
          updatePlayingRowState();
        });
        return;
      }
      if (curTrack && curTrack.source === 'server' && curTrack.streamUrl && !(syncRoom && syncRoom.code) && serverAudioRetryKey !== curTrack.key) {
        serverAudioRetryKey = curTrack.key;
        var retryTrackKey = curTrack.key;
        var retryPos = curTime > 0 ? curTime : 0;
        var retryBaseUrl = curTrack.streamUrl;
        var retrySeq = ++localPlayReqSeq;
        clearServerAudioRetry();
        scheduleBuffering(true);
        serverAudioRetryTimer = setTimeout(function () {
          serverAudioRetryTimer = null;
          if (!audioEl || retrySeq !== localPlayReqSeq || remoteDeviceId !== 'phone' || roomBufActive || (syncRoom && syncRoom.code)) return;
          var liveTr = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
          if (!liveTr || liveTr.key !== retryTrackKey) return;
          var cleanBase = stripRetryParam(retryBaseUrl);
          var retryUrl = cleanBase + (cleanBase.indexOf('?') >= 0 ? '&' : '?') + '_r=' + Date.now();
          pendingResumeSeek = retryPos;
          audioEl.src = retryUrl;
          audioEl.load();
          audioEl.play().catch(function (err) {
            if (retrySeq !== localPlayReqSeq || (err && err.name === 'AbortError')) return;
            scheduleBuffering(false);
            isPlaying = false;
            syncNowPlaying();
            updatePlayingRowState();
          });
        }, 350);
        return;
      }
      if (curTrack) {
        try {
          var mediaErr = audioEl.error;
          console.warn('[MusicPlayer] audio error', curTrack.source, curTrack.path, mediaErr ? mediaErr.code : 0, audioEl.src);
        } catch (_) {}
        msToast('Unable to play audio file');
      }
      scheduleBuffering(false);
      isPlaying = false;
      syncNowPlaying();
      updatePlayingRowState();
    });
    return audioEl;
  }

  function cancelEqCtxIdleSuspend() {
    if (eqCtxIdleTimer) {
      clearTimeout(eqCtxIdleTimer);
      eqCtxIdleTimer = null;
    }
  }

  function scheduleEqCtxIdleSuspend() {
    cancelEqCtxIdleSuspend();
    if (!audioCtx || audioCtx.state !== 'running' || (syncRoom && syncRoom.code)) return;
    eqCtxIdleTimer = setTimeout(function () {
      eqCtxIdleTimer = null;
      if (!audioCtx || audioCtx.state !== 'running' || isPlaying || (syncRoom && syncRoom.code)) return;
      if (audioEl && !audioEl.paused) return;
      try { audioCtx.suspend().catch(function () {}); } catch (_) {}
    }, 15000);
  }

  function connectWebAudioEq() {
    if (!audioEl || audioCtx) return;
    var AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    try {
      cancelEqCtxIdleSuspend();
      audioCtx = new AC();
      var thisEqCtx = audioCtx;
      if (typeof thisEqCtx.addEventListener === 'function') {
        thisEqCtx.addEventListener('statechange', function () {
          if (audioCtx !== thisEqCtx) return;
          if (IS_ANDROID_HOST && thisEqCtx.state === 'suspended' && isPlaying && audioEl && !audioEl.paused) {
            thisEqCtx.resume().catch(function () {});
          }
        });
      }
      mediaSource = audioCtx.createMediaElementSource(audioEl);
      bassFilter = audioCtx.createBiquadFilter();
      bassFilter.type = 'lowshelf';
      bassFilter.frequency.value = 110;
      bassFilter.gain.value = eqEnabled ? bassBoost : 0;
      eqNodes = EQ_FREQS.map(function (f, i) {
        var b = audioCtx.createBiquadFilter();
        b.type = i === 0 ? 'lowshelf' : (i === 4 ? 'highshelf' : 'peaking');
        b.frequency.value = f;
        b.Q.value = 1.1;
        b.gain.value = eqEnabled ? eqBands[i] : 0;
        return b;
      });
      var prev = mediaSource;
      prev.connect(bassFilter);
      prev = bassFilter;
      eqNodes.forEach(function (n) {
        prev.connect(n);
        prev = n;
      });
      eqGainNode = audioCtx.createGain();
      eqGainNode.gain.value = (syncRoom && syncRoom.code) ? computeEffectiveRoomGain() : localAudioVolume;
      prev.connect(eqGainNode);
      eqGainNode.connect(audioCtx.destination);
    } catch (_) {}
  }

  function getVolumeIconSvg(pct, muted) {
    var eff = muted ? 0 : Math.max(0, Math.min(100, Number(pct) || 0));
    if (eff <= 0) {
      return '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><line x1="23" y1="9" x2="17" y2="15"/><line x1="17" y1="9" x2="23" y2="15"/></svg>';
    }
    if (eff < 50) {
      return '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/></svg>';
    }
    return '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg>';
  }

  function clampVolPct(val, fallback) {
    var n = Number(val);
    if (!Number.isFinite(n)) return fallback !== undefined ? fallback : 100;
    return Math.max(0, Math.min(100, Math.round(n)));
  }

  function getRoomMasterVolState() {
    if (!syncRoom || !syncRoom.code) return { volume: 100, muted: false };
    return {
      volume: clampVolPct(syncRoom.master_volume, 100),
      muted: Boolean(syncRoom.master_muted)
    };
  }

  function getRoomMemberVolState(devId) {
    if (!syncRoom || !Array.isArray(syncRoom.members)) return { volume: 100, muted: false };
    for (var i = 0; i < syncRoom.members.length; i++) {
      var m = syncRoom.members[i];
      if (m && m.device_id === devId) {
        return {
          volume: clampVolPct(m.volume, 100),
          muted: Boolean(m.muted)
        };
      }
    }
    return { volume: 100, muted: false };
  }

  function computeEffectiveRoomGain() {
    if (!syncRoom || !syncRoom.code) return Math.max(0, Math.min(1, localAudioVolume));
    var master = getRoomMasterVolState();
    var myId = ensureSyncDeviceId();
    var mine = getRoomMemberVolState(myId);
    if (master.muted || mine.muted || master.volume <= 0 || mine.volume <= 0) return 0;
    return Math.max(0, Math.min(1, (master.volume / 100) * (mine.volume / 100)));
  }

  function isAudioElCorsSafeForWebAudio() {
    if (!audioEl || !audioEl.src) return false;
    if (audioEl.crossOrigin === 'anonymous') return true;
    try {
      var u = new URL(audioEl.src, window.location.href);
      return u.origin === window.location.origin;
    } catch (_) {
      return false;
    }
  }

  function applyEffectiveRoomGain(smooth) {
    var inRoom = Boolean(syncRoom && syncRoom.code);
    var eff = inRoom ? computeEffectiveRoomGain() : Math.max(0, Math.min(1, localAudioVolume));
    var master = inRoom ? getRoomMasterVolState() : { volume: 100, muted: false };
    var mine = inRoom ? getRoomMemberVolState(ensureSyncDeviceId()) : { volume: 100, muted: false };
    var mutedEff = inRoom ? Boolean(master.muted || mine.muted || eff <= 0.001) : false;

    if (roomGainNode) {
      try {
        if (smooth && roomAudioCtx && roomAudioCtx.state === 'running' && typeof roomGainNode.gain.setTargetAtTime === 'function') {
          roomGainNode.gain.setTargetAtTime(eff, roomAudioCtx.currentTime, 0.015);
        } else {
          roomGainNode.gain.value = eff;
        }
      } catch (_) {}
    }

    if (inRoom && !roomBufActive && IS_IOS_SAFARI && !audioCtx && eff < 0.999 && eff > 0.001 && isAudioElCorsSafeForWebAudio()) {
      try { connectWebAudioEq(); } catch (_) {}
    }

    if (audioCtx && eqGainNode) {
      try {
        if (audioCtx.state === 'suspended' && isPlaying && typeof audioCtx.resume === 'function') {
          audioCtx.resume().catch(function () {});
        }
        if (smooth && audioCtx.state === 'running' && typeof eqGainNode.gain.setTargetAtTime === 'function') {
          eqGainNode.gain.setTargetAtTime(eff, audioCtx.currentTime, 0.015);
        } else {
          eqGainNode.gain.value = eff;
        }
        if (audioEl) {
          audioEl.volume = 1;
          audioEl.muted = mutedEff;
        }
      } catch (_) {}
    } else if (audioEl) {
      try {
        audioEl.volume = eff;
        audioEl.muted = mutedEff;
      } catch (_) {}
    }
  }

  function patchRoomVolumeDomOnly() {
    if (!syncRoom || !syncRoom.code) return;
    var myId = ensureSyncDeviceId();
    var canCtrlAll = isRoomHost() || Boolean(syncRoom.allow_guest_control);
    var master = getRoomMasterVolState();
    var mValEl = $('msRoomMasterVolVal');
    var mBtn = $('btnMsRoomMasterMute');
    var mSld = $('msRoomMasterVolSlider');
    var mHint = $('msRoomMasterVolHint');
    var mIsMuted = master.muted || master.volume <= 0;
    if (mValEl) mValEl.textContent = master.muted ? 'Muted' : (master.volume + '%');
    if (mBtn) {
      mBtn.innerHTML = getVolumeIconSvg(master.volume, master.muted);
      mBtn.classList.toggle('is-muted', mIsMuted);
      mBtn.setAttribute('aria-pressed', String(mIsMuted));
      mBtn.setAttribute('aria-label', mIsMuted ? 'Unmute all devices' : 'Mute all devices');
      mBtn.disabled = !canCtrlAll;
    }
    if (mSld) {
      if (document.activeElement !== mSld) mSld.value = String(master.muted ? 0 : master.volume);
      mSld.disabled = !canCtrlAll;
    }
    if (mHint) {
      mHint.textContent = canCtrlAll
        ? 'Adjusts volume for every connected device'
        : 'Host controls universal volume; you can adjust your own device';
    }
    var mList = $('msRoomMembers');
    if (!mList || !Array.isArray(syncRoom.members)) return;
    syncRoom.members.forEach(function (m) {
      var did = m.device_id;
      var dv = clampVolPct(m.volume, 100);
      var dm = Boolean(m.muted);
      var dIsMuted = dm || dv <= 0;
      var effPct = (master.muted || dm) ? 0 : Math.round((master.volume * dv) / 100);
      var canCtrlDev = (did === myId) || canCtrlAll;
      var valEl = mList.querySelector('[data-room-vol-val="' + cssEscapeAttr(did) + '"]');
      if (valEl) {
        valEl.textContent = dm ? 'Muted' : (master.muted ? (dv + '% (0%)') : (master.volume < 100 ? (dv + '% \u00B7 ' + effPct + '%') : (dv + '%')));
      }
      var btnEl = mList.querySelector('[data-room-mute-btn="' + cssEscapeAttr(did) + '"]');
      if (btnEl) {
        btnEl.innerHTML = getVolumeIconSvg(dv, dm);
        btnEl.classList.toggle('is-muted', dIsMuted);
        btnEl.setAttribute('aria-pressed', String(dIsMuted));
        btnEl.setAttribute('aria-label', (dIsMuted ? 'Unmute ' : 'Mute ') + (m.device_name || 'device'));
        btnEl.disabled = !canCtrlDev;
      }
      var sldEl = mList.querySelector('[data-room-vol-slider="' + cssEscapeAttr(did) + '"]');
      if (sldEl) {
        if (document.activeElement !== sldEl) sldEl.value = String(dm ? 0 : dv);
        sldEl.disabled = !canCtrlDev;
      }
    });
  }

  function cssEscapeAttr(s) {
    return String(s || '').replace(/\\/g, '\\\\').replace(/"/g, '\\"');
  }

  function sendThrottledRoomVolume(key, payload, immediate) {
    if (immediate) {
      if (roomVolSendTimers[key]) {
        clearTimeout(roomVolSendTimers[key]);
        delete roomVolSendTimers[key];
      }
      sendSyncMsg(payload);
      return;
    }
    if (roomVolSendTimers[key]) return;
    roomVolSendTimers[key] = setTimeout(function () {
      delete roomVolSendTimers[key];
      sendSyncMsg(payload);
    }, 70);
  }

  function syncEqNodes() {
    if (!audioCtx || !bassFilter) return;
    bassFilter.gain.setTargetAtTime(eqEnabled ? bassBoost : 0, audioCtx.currentTime, 0.04);
    eqNodes.forEach(function (n, i) {
      n.gain.setTargetAtTime(eqEnabled ? eqBands[i] : 0, audioCtx.currentTime, 0.04);
    });
  }

  function renderEmptyHtml(title, sub, showRescan) {
    return '<div class="mp-empty-state">' +
      NOTE_ICON_SVG +
      '<div class="mp-empty-title">' + escapeHtml(title) + '</div>' +
      '<div class="mp-empty-sub">' + escapeHtml(sub) + '</div>' +
      (showRescan ? '<button type="button" class="mp-empty-btn" data-mp-rescan="1">Rescan Library</button>' : '') +
    '</div>';
  }

  function renderSkeletonRows(count) {
    var out = '';
    var n = Math.max(1, Number(count) || 5);
    for (var i = 0; i < n; i++) {
      out += '<div class="mp-skel-row" aria-hidden="true">' +
        '<div class="mp-skel-thumb"></div>' +
        '<div class="mp-skel-lines">' +
          '<div class="mp-skel-line w-lg"></div>' +
          '<div class="mp-skel-line w-sm"></div>' +
        '</div>' +
        '<div class="mp-skel-circle"></div>' +
      '</div>';
    }
    return out;
  }

  function renderRow(t, idx, showSource, rowOpts) {
    var playing = idx === curIdx;
    var coverSrc = getActiveCoverUrl(t);
    var numText = '';
    var isMetaNum = false;
    if (rowOpts && rowOpts.useMetaTrackNo && t.trackNo > 0) {
      numText = String(t.trackNo);
      isMetaNum = true;
    } else if (rowOpts && rowOpts.seqNum > 0) {
      numText = String(rowOpts.seqNum);
    }
    var numHtml = numText
      ? '<span class="track-num' + (isMetaNum ? ' is-meta-num' : '') + '" aria-hidden="true">' + numText + '</span>'
      : '';
    var thumbHtml = coverSrc
      ? '<img src="' + escapeHtml(coverSrc) + '" alt="' + escapeHtml(t.title) + '" loading="lazy" decoding="async" /><span class="mp-art-fallback" hidden>' + NOTE_ICON_SVG + '</span>'
      : '<span class="mp-art-fallback">' + NOTE_ICON_SVG + '</span>';
    var nameHtml = playing
      ? '<div class="track-name-row"><span class="mp-eq-bars' + (isPlaying ? '' : ' is-paused') + '" aria-hidden="true"><i></i><i></i><i></i></span><div class="track-name">' + escapeHtml(t.title) + '</div></div>'
      : '<div class="track-name">' + escapeHtml(t.title) + '</div>';
    var discPrefix = (rowOpts && rowOpts.showDisc && t.discNo > 0)
      ? ('Disc ' + t.discNo + '<span class="dot">&bull;</span>')
      : '';
    var subHtml = discPrefix + escapeHtml(t.metaArtist) + '<span class="dot">&bull;</span>' + escapeHtml(t.format) +
      (showSource ? ('<span class="dot">&bull;</span>' + (t.source === 'phone' ? 'Phone' : 'Server')) : '') +
      (t.isAutoTagged ? '<span class="ms-autotag-pill">Auto</span>' : '');
    return '<div class="track-row ' + (playing ? 'is-playing' : '') + '">' +
      '<button type="button" class="track-hit" data-play-idx="' + idx + '">' +
        numHtml +
        '<div class="track-thumb">' + thumbHtml + '</div>' +
        '<div class="track-info">' +
          nameHtml +
          '<div class="track-sub">' + subHtml + '</div>' +
        '</div>' +
      '</button>' +
      '<button type="button" class="row-more-mini" data-track-more="' + idx + '" aria-label="Track options">' +
        '<svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="12" cy="6" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="12" cy="18" r="1.6"/></svg>' +
      '</button>' +
      '<button type="button" class="row-play-btn" data-play-idx="' + idx + '" aria-label="Play ' + escapeHtml(t.title) + '">' +
        '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">' + (playing && isPlaying ? PAUSE_SVG : PLAY_SVG) + '</svg>' +
      '</button>' +
    '</div>';
  }

  function pickCoverForIndices(indices) {
    if (!indices || !indices.length) return '';
    var lim = Math.min(indices.length, 25);
    for (var i = 0; i < lim; i++) {
      var tr = TRACKS[indices[i]];
      if (!tr) continue;
      var u = getActiveCoverUrl(tr);
      if (u) return u;
    }
    return '';
  }

  function buildQuickMixIndices(tabItems, sourceKey, forceRefresh) {
    var key = sourceKey === 'phone' ? 'phone' : 'server';
    var cache = curatedQuickCache[key];
    var sig = tabItems.length + '|' + (tabItems[0] ? tabItems[0].t.key : '') + '|' + (tabItems[tabItems.length - 1] ? tabItems[tabItems.length - 1].t.key : '');
    if (!forceRefresh && cache && cache.sig === sig && cache.indices.length) {
      return cache.indices.slice();
    }
    var preferred = [];
    var discovery = [];
    for (var i = 0; i < tabItems.length; i++) {
      var x = tabItems[i];
      if (x.t.liked || (playCounts[x.t.key] || 0) > 0) preferred.push(x.i);
      else discovery.push(x.i);
    }
    fisherYatesShuffle(preferred);
    fisherYatesShuffle(discovery);
    var prefQuota = Math.min(preferred.length, Math.round(CURATED_MIX_CAP * 0.35));
    var picked = preferred.slice(0, prefQuota);
    var need = CURATED_MIX_CAP - picked.length;
    if (need > 0) {
      picked = picked.concat(discovery.slice(0, need));
    }
    if (picked.length < CURATED_MIX_CAP && preferred.length > prefQuota) {
      picked = picked.concat(preferred.slice(prefQuota, prefQuota + (CURATED_MIX_CAP - picked.length)));
    }
    fisherYatesShuffle(picked);
    curatedQuickCache[key] = { sig: sig, indices: picked.slice() };
    return picked;
  }

  function renderCuratedRail() {
    var rail = $('p1CuratedRail');
    if (!rail) return;
    curatedCards = Object.create(null);

    var tabItems = TRACKS.map(function (t, i) { return { t: t, i: i }; }).filter(function (item) {
      return item.t.source === sourceTab;
    });
    var sourceLabel = sourceTab === 'phone' ? 'Phone' : 'Server';

    var quickIndices = buildQuickMixIndices(tabItems, sourceTab, false);

    var likedItems = tabItems.filter(function (x) { return Boolean(x.t.liked); });
    likedItems.sort(function (a, b) {
      var diff = (playCounts[b.t.key] || 0) - (playCounts[a.t.key] || 0);
      return diff !== 0 ? diff : ((b.t.mtime || 0) - (a.t.mtime || 0));
    });
    var mostPlayedItems = tabItems.filter(function (x) { return (playCounts[x.t.key] || 0) > 0; });
    mostPlayedItems.sort(function (a, b) { return (playCounts[b.t.key] || 0) - (playCounts[a.t.key] || 0); });
    var likedMixTitle = 'Favorites Mix';
    var likedMixSub = 'Heart or play ' + sourceLabel + ' tracks to build this mix.';
    var likedMixIndices = [];
    if (likedItems.length > 0) {
      likedMixIndices = likedItems.map(function (x) { return x.i; });
      likedMixSub = likedMixIndices.length + (likedMixIndices.length === 1 ? ' liked track' : ' liked tracks') + ' on ' + sourceLabel + '.';
    } else if (mostPlayedItems.length > 0) {
      likedMixTitle = 'Most Played';
      likedMixIndices = mostPlayedItems.slice(0, CURATED_MIX_CAP).map(function (x) { return x.i; });
      likedMixSub = 'Top ' + likedMixIndices.length + ' most played on ' + sourceLabel + '.';
    }

    var recentIndices = tabItems.slice()
      .sort(function (a, b) { return (b.t.mtime || 0) - (a.t.mtime || 0); })
      .slice(0, CURATED_MIX_CAP)
      .map(function (x) { return x.i; });

    var defs = [
      {
        id: 'quick-mix',
        toneClass: '',
        title: 'Quick Mix',
        sub: quickIndices.length
          ? (quickIndices.length + (quickIndices.length === 1 ? ' track' : ' tracks') + ' \u00B7 Smart shuffle on ' + sourceLabel + '.')
          : ('No ' + sourceLabel + ' tracks scanned yet.'),
        indices: quickIndices
      },
      {
        id: 'liked-mix',
        toneClass: 'is-tone-lime',
        title: likedMixTitle,
        sub: likedMixSub,
        indices: likedMixIndices
      },
      {
        id: 'recent-mix',
        toneClass: 'is-tone-blue',
        title: 'Recently Added',
        sub: recentIndices.length
          ? ('Latest ' + recentIndices.length + (recentIndices.length === 1 ? ' track' : ' tracks') + ' on ' + sourceLabel + '.')
          : ('Scan ' + sourceLabel + ' to see new audio.'),
        indices: recentIndices
      }
    ];

    var html = defs.map(function (def) {
      curatedCards[def.id] = def;
      var isEmpty = def.indices.length === 0;
      var isCardPlaying = !isEmpty && isPlaying && activeCuratedId === def.id && def.indices.indexOf(curIdx) !== -1;
      var leadCover = pickCoverForIndices(def.indices);
      var hasPortrait = Boolean(leadCover);
      var cardClasses = ['discover-card'];
      if (def.toneClass) cardClasses.push(def.toneClass);
      if (!hasPortrait) cardClasses.push('no-portrait', 'has-motif');
      if (isEmpty) cardClasses.push('is-empty');
      if (isCardPlaying) cardClasses.push('is-playing');
      var motifHtml = '<div class="dc-art-motif" aria-hidden="true"' + (hasPortrait ? ' hidden' : '') + '>' + (CURATED_MOTIF_SVGS[def.id] || '') + '</div>';
      var portraitHtml = hasPortrait
        ? '<img class="dc-portrait" src="' + escapeHtml(leadCover) + '" alt="" loading="lazy" decoding="async" />'
        : '';
      var iconHiddenAttr = isEmpty ? ' hidden' : '';
      var playDisabledAttr = isEmpty ? ' aria-disabled="true"' : '';
      var playLabel = isCardPlaying ? ('Pause ' + def.title) : ('Play ' + def.title);
      var playSvgInner = isCardPlaying ? PAUSE_SVG : '<polygon points="7,4 20,12 7,20"/>';
      return '<div class="' + cardClasses.join(' ') + '" data-curated-card="' + def.id + '">' +
        '<div class="dc-copy">' +
          '<div>' +
            '<div class="dc-title">' + escapeHtml(def.title) + '</div>' +
            '<p class="dc-sub">' + escapeHtml(def.sub) + '</p>' +
          '</div>' +
          '<div class="dc-actions">' +
            '<button type="button" class="dc-play" data-curated-play="' + def.id + '" aria-label="' + escapeHtml(playLabel) + '"' + playDisabledAttr + '>' +
              '<svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">' + playSvgInner + '</svg>' +
            '</button>' +
            '<button type="button" class="dc-icon" data-curated-shuffle="' + def.id + '" aria-label="Shuffle ' + escapeHtml(def.title) + '" title="Shuffle Mix"' + iconHiddenAttr + '>' +
              '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="16 3 21 3 21 8"/><line x1="4" y1="20" x2="21" y2="3"/><polyline points="21 16 21 21 16 21"/><line x1="15" y1="15" x2="21" y2="21"/><line x1="4" y1="4" x2="9" y2="9"/><circle cx="12" cy="12" r="1.1" fill="currentColor" stroke="none"/></svg>' +
            '</button>' +
            '<button type="button" class="dc-icon" data-curated-queue="' + def.id + '" aria-label="Add ' + escapeHtml(def.title) + ' to queue" title="Add to Queue"' + iconHiddenAttr + '>' +
              '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="4" y1="6" x2="15" y2="6"/><line x1="4" y1="11.5" x2="12" y2="11.5"/><line x1="4" y1="17" x2="10" y2="17"/><path d="M17 13v6M14 16h6"/><circle cx="19" cy="6" r="1.2" fill="currentColor" stroke="none"/></svg>' +
            '</button>' +
            '<button type="button" class="dc-icon" data-curated-open="' + def.id + '" aria-label="View tracks in ' + escapeHtml(def.title) + '" title="View Tracks"' + iconHiddenAttr + '>' +
              '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="5" y1="7" x2="19" y2="7"/><line x1="5" y1="12" x2="16" y2="12"/><line x1="5" y1="17" x2="13" y2="17"/><circle cx="18.5" cy="17" r="1.3" fill="currentColor" stroke="none"/></svg>' +
            '</button>' +
          '</div>' +
        '</div>' +
        motifHtml +
        portraitHtml +
      '</div>';
    }).join('');

    var p1PhoneRail = $('phone-p1');
    if (html === lastP1RailHtml && rail.children.length) return;
    if (p1PhoneRail && p1PhoneRail.classList.contains('is-entering') && rail.dataset.enterRendered === '1') {
      rail.classList.add('mp-stagger-settled');
    }
    lastP1RailHtml = html;
    rail.innerHTML = html;
    if (p1PhoneRail && p1PhoneRail.classList.contains('is-entering') && rail.querySelector('.discover-card')) {
      rail.dataset.enterRendered = '1';
    }
  }

  function updateSourceTabCounts() {
    if (!overlayEl) return;
    var serverCount = 0;
    var phoneCount = 0;
    for (var i = 0; i < TRACKS.length; i++) {
      if (TRACKS[i].source === 'phone') phoneCount++;
      else serverCount++;
    }
    var srvBtn = overlayEl.querySelector('[data-source-tab="server"]');
    var phBtn = overlayEl.querySelector('[data-source-tab="phone"]');
    if (srvBtn) srvBtn.textContent = serverCount > 0 ? ('Server (' + serverCount + ')') : 'Server';
    if (phBtn) phBtn.textContent = phoneCount > 0 ? ('Phone (' + phoneCount + ')') : 'Phone';
  }

  function hasMultipleDiscs(items) {
    if (!Array.isArray(items) || items.length < 2) return false;
    var firstDisc = 0;
    for (var i = 0; i < items.length; i++) {
      var d = (items[i] && items[i].t && items[i].t.discNo > 0) ? items[i].t.discNo : 0;
      if (!d) continue;
      if (!firstDisc) firstDisc = d;
      else if (d !== firstDisc) return true;
    }
    return false;
  }

  function renderBatchHtml(items, start, end, showSource, sentinelBatchName, batchOpts) {
    var html = '';
    var safeEnd = Math.min(items.length, end);
    var hasMore = safeEnd < items.length;
    var triggerIdx = hasMore ? Math.max(start, safeEnd - (LIST_BATCH_SIZE - LIST_PRELOAD_AT) - 1) : -1;
    var useMetaTrackNo = Boolean(batchOpts && batchOpts.useMetaTrackNo);
    var showDisc = useMetaTrackNo && hasMultipleDiscs(items);
    for (var i = start; i < safeEnd; i++) {
      var x = items[i];
      html += renderRow(x.t, x.i, showSource, {
        seqNum: i + 1,
        useMetaTrackNo: useMetaTrackNo,
        showDisc: showDisc
      });
      if (i === triggerIdx) {
        html += '<div class="mp-preload-sentinel" data-mp-batch="' + sentinelBatchName + '" aria-hidden="true"></div>';
      }
    }
    return html;
  }

  function observeP3PreloadSentinel() {
    var listEl = $('p3TrackList');
    if (!listEl) return;
    if (p3PreloadObserver) {
      p3PreloadObserver.disconnect();
      p3PreloadObserver = null;
    }
    var sentinel = listEl.querySelector('.mp-preload-sentinel[data-mp-batch="p3"]');
    if (!sentinel || typeof IntersectionObserver !== 'function') return;
    var rootEl = overlayEl ? overlayEl.querySelector('#phone-p3 .p3-scroll') : null;
    p3PreloadObserver = new IntersectionObserver(function (entries) {
      for (var i = 0; i < entries.length; i++) {
        if (entries[i].isIntersecting) {
          appendNextP3Batch();
          break;
        }
      }
    }, { root: rootEl || null, rootMargin: '220px 0px' });
    p3PreloadObserver.observe(sentinel);
  }

  function updatePlayingRowState() {
    if (!overlayEl) return;
    var patchTrackList = function (listId) {
      var listEl = $(listId);
      if (!listEl) return;
      var rows = listEl.querySelectorAll('.track-row');
      for (var i = 0; i < rows.length; i++) {
        var row = rows[i];
        var hit = row.querySelector('.track-hit[data-play-idx]');
        if (!hit) continue;
        var idx = Number(hit.dataset.playIdx);
        var active = idx === curIdx;
        row.classList.toggle('is-playing', active);
        var info = row.querySelector('.track-info');
        if (info) {
          var nameRow = info.querySelector('.track-name-row');
          var nameEl = info.querySelector('.track-name');
          if (active) {
            if (!nameRow && nameEl) {
              var wrap = document.createElement('div');
              wrap.className = 'track-name-row';
              wrap.innerHTML = '<span class="mp-eq-bars' + (isPlaying ? '' : ' is-paused') + '" aria-hidden="true"><i></i><i></i><i></i></span>';
              info.insertBefore(wrap, nameEl);
              wrap.appendChild(nameEl);
            } else if (nameRow) {
              var eq = nameRow.querySelector('.mp-eq-bars');
              if (eq) eq.classList.toggle('is-paused', !isPlaying);
            }
          } else if (nameRow && nameEl) {
            info.insertBefore(nameEl, nameRow);
            nameRow.remove();
          }
        }
        var playSvg = row.querySelector('.row-play-btn svg');
        if (playSvg) playSvg.innerHTML = (active && isPlaying) ? PAUSE_SVG : PLAY_SVG;
      }
    };
    patchTrackList('p1TrackList');
    patchTrackList('p3TrackList');
    patchTrackList('msAlbumTracks');

    var rail = $('p1CuratedRail');
    if (rail) {
      var cards = rail.querySelectorAll('.discover-card');
      for (var c = 0; c < cards.length; c++) {
        var card = cards[c];
        var pBtn = card.querySelector('.dc-play[data-curated-play]');
        if (!pBtn) continue;
        var def = curatedCards[pBtn.dataset.curatedPlay];
        var isCardPlaying = Boolean(def && def.indices.length && isPlaying && activeCuratedId === def.id && def.indices.indexOf(curIdx) !== -1);
        card.classList.toggle('is-playing', isCardPlaying);
        pBtn.setAttribute('aria-label', (isCardPlaying ? 'Pause ' : 'Play ') + (def ? def.title : 'mix'));
        var cSvg = pBtn.querySelector('svg');
        if (cSvg) cSvg.innerHTML = isCardPlaying ? PAUSE_SVG : '<polygon points="7,4 20,12 7,20"/>';
      }
    }

    var qList = $('msQueueList');
    if (qList) {
      var qRows = qList.querySelectorAll('.ms-queue-row');
      for (var q = 0; q < qRows.length; q++) {
        var qHit = qRows[q].querySelector('.track-hit[data-play-idx]');
        var qName = qRows[q].querySelector('.track-name');
        var qActive = Boolean(qHit && Number(qHit.dataset.playIdx) === curIdx);
        qRows[q].classList.toggle('is-playing', qActive);
        if (qHit && qName) {
          qName.style.color = qActive ? 'var(--brand-green)' : 'var(--ink)';
        }
      }
    }
  }

  function formatP3Count(loaded, total, singular, plural) {
    return loaded < total
      ? (loaded + ' / ' + total + ' ' + plural)
      : (total + ' ' + (total === 1 ? singular : plural));
  }

  function renderP3AlbumsItemsHtml(items, start, end) {
    var html = '';
    var safeEnd = Math.min(items.length, end);
    for (var i = start; i < safeEnd; i++) {
      var a = items[i];
      var aCover = getActiveCoverUrl(a.sample);
      var art = aCover
        ? '<img src="' + escapeHtml(aCover) + '" alt="' + escapeHtml(a.title) + '" loading="lazy" decoding="async" /><span class="mp-art-fallback" hidden>' + NOTE_ICON_SVG + '</span>'
        : '<span class="mp-art-fallback">' + NOTE_ICON_SVG + '</span>';
      html += '<button type="button" class="p3-album-card" data-open-album="' + escapeHtml(a.key) + '">' +
        '<div class="p3-album-art">' + art + '</div>' +
        '<div class="p3-album-title">' + escapeHtml(a.title) + '</div>' +
        '<div class="p3-album-sub">' + escapeHtml(a.sub) + ' &middot; ' + a.count + (a.count === 1 ? ' Song' : ' Songs') + '</div>' +
      '</button>';
    }
    return html;
  }

  function renderP3ArtistsBatchHtml(items, start, end) {
    var html = '';
    var safeEnd = Math.min(items.length, end);
    var hasMore = safeEnd < items.length;
    var triggerIdx = hasMore ? Math.max(start, safeEnd - (LIST_BATCH_SIZE - LIST_PRELOAD_AT) - 1) : -1;
    for (var i = start; i < safeEnd; i++) {
      var a = items[i];
      html += '<div class="track-row"><button type="button" class="track-hit" data-open-artist="' + escapeHtml(a.name) + '">' +
        '<div class="track-thumb" style="border-radius:50%"><span class="mp-art-fallback">' + NOTE_ICON_SVG + '</span></div>' +
        '<div class="track-info"><div class="track-name">' + escapeHtml(a.name) + '</div><div class="track-sub">' + a.count + (a.count === 1 ? ' track' : ' tracks') + '</div></div>' +
      '</button></div>';
      if (i === triggerIdx) html += '<div class="mp-preload-sentinel" data-mp-batch="p3" aria-hidden="true"></div>';
    }
    return html;
  }

  function renderP3FoldersBatchHtml(items, start, end) {
    var html = '';
    var safeEnd = Math.min(items.length, end);
    var hasMore = safeEnd < items.length;
    var triggerIdx = hasMore ? Math.max(start, safeEnd - (LIST_BATCH_SIZE - LIST_PRELOAD_AT) - 1) : -1;
    for (var i = start; i < safeEnd; i++) {
      var f = items[i];
      var srcLabel = f.source === 'phone' ? 'Phone' : 'Server';
      html += '<div class="track-row"><button type="button" class="track-hit" data-open-folder="' + escapeHtml(encodeURIComponent(f.key)) + '">' +
        '<div class="ms-menu-icon" style="width:46px;height:46px;border-radius:13px"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg></div>' +
        '<div class="track-info"><div class="track-name">' + escapeHtml(f.name) + '</div><div class="track-sub">' + srcLabel + ' &middot; ' + f.count + (f.count === 1 ? ' track' : ' tracks') + '</div></div>' +
      '</button></div>';
      if (i === triggerIdx) html += '<div class="mp-preload-sentinel" data-mp-batch="p3" aria-hidden="true"></div>';
    }
    return html;
  }

  function appendNextP3Batch() {
    var listEl = $('p3TrackList');
    if (!listEl || p3RenderLimit >= p3CachedItems.length) return;
    var oldSentinel = listEl.querySelector('.mp-preload-sentinel[data-mp-batch="p3"]');
    if (oldSentinel) oldSentinel.remove();
    var start = p3RenderLimit;
    var nextLimit = Math.min(p3CachedItems.length, start + LIST_BATCH_SIZE);
    p3RenderLimit = nextLimit;
    var total = p3CachedItems.length;
    var p3Count = $('p3CountLabel');
    if (p3BatchKind === 'albums') {
      var grid = $('p3AlbumsGrid');
      if (grid) grid.insertAdjacentHTML('beforeend', renderP3AlbumsItemsHtml(p3CachedItems, start, nextLimit));
      if (nextLimit < total) listEl.insertAdjacentHTML('beforeend', '<div class="mp-preload-sentinel" data-mp-batch="p3" aria-hidden="true"></div>');
      if (p3Count) p3Count.textContent = formatP3Count(nextLimit, total, 'album', 'albums');
    } else if (p3BatchKind === 'artists') {
      listEl.insertAdjacentHTML('beforeend', renderP3ArtistsBatchHtml(p3CachedItems, start, nextLimit));
      if (p3Count) p3Count.textContent = formatP3Count(nextLimit, total, 'artist', 'artists');
    } else if (p3BatchKind === 'folders') {
      listEl.insertAdjacentHTML('beforeend', renderP3FoldersBatchHtml(p3CachedItems, start, nextLimit));
      if (p3Count) p3Count.textContent = formatP3Count(nextLimit, total, 'folder', 'folders');
    } else {
      listEl.insertAdjacentHTML('beforeend', renderBatchHtml(p3CachedItems, start, nextLimit, true, 'p3'));
      if (p3Count) p3Count.textContent = formatP3Count(nextLimit, total, 'track', 'tracks');
    }
    observeP3PreloadSentinel();
  }

  function observeSearchPreloadSentinel(boxEl, batchName) {
    if (!boxEl || typeof IntersectionObserver !== 'function') return;
    if (searchPreloadObserver) {
      searchPreloadObserver.disconnect();
      searchPreloadObserver = null;
    }
    var sentinel = boxEl.querySelector('.mp-preload-sentinel[data-mp-batch="' + batchName + '"]');
    if (!sentinel) return;
    searchPreloadObserver = new IntersectionObserver(function (entries) {
      for (var i = 0; i < entries.length; i++) {
        if (entries[i].isIntersecting) {
          if (batchName === 'dockSearch') appendNextSearchBatch('dockSearch');
          else if (batchName === 'overlaySearch') appendNextSearchBatch('overlaySearch');
          break;
        }
      }
    }, { root: boxEl.closest('.mp-search-res-scroll, .ms-search-results') || null, rootMargin: '180px 0px' });
    searchPreloadObserver.observe(sentinel);
  }

  function appendNextSearchBatch(batchName) {
    var isDock = batchName === 'dockSearch';
    var boxEl = isDock ? $('mpDockSearchResults') : $('msSearchResults');
    var hits = isDock ? dockSearchHits : overlaySearchHits;
    var start = isDock ? dockSearchRenderLimit : overlaySearchRenderLimit;
    if (!boxEl || start >= hits.length) return;
    var oldSentinel = boxEl.querySelector('.mp-preload-sentinel[data-mp-batch="' + batchName + '"]');
    if (oldSentinel) oldSentinel.remove();
    var nextLimit = Math.min(hits.length, start + LIST_BATCH_SIZE);
    if (isDock) dockSearchRenderLimit = nextLimit;
    else overlaySearchRenderLimit = nextLimit;
    boxEl.insertAdjacentHTML('beforeend', renderBatchHtml(hits, start, nextLimit, true, batchName));
    observeSearchPreloadSentinel(boxEl, batchName);
  }

  function getLikedPlaylistItems() {
    var items = TRACKS.map(function (t, i) { return { t: t, i: i }; }).filter(function (x) {
      return Boolean(x.t && x.t.liked);
    });
    return collapseCrossSourceDuplicates(items);
  }

  function refreshOpenLikedPlaylistSheet() {
    var sheetEl = $('msAlbumSheet');
    if (!sheetEl || sheetEl.hidden || !albumSheetMeta || albumSheetMeta.type !== 'liked-playlist') return;
    var nextItems = getLikedPlaylistItems();
    albumCachedItems = nextItems;
    albumRenderLimit = Math.min(nextItems.length, Math.max(albumRenderLimit, LIST_BATCH_SIZE));
    albumBaseSub = 'Auto Playlist \u00B7 ' + nextItems.length + (nextItems.length === 1 ? ' track' : ' tracks');
    updateAlbumSubLabel(albumRenderLimit, nextItems.length);
    var prevScroll = sheetEl.scrollTop;
    var listEl = $('msAlbumTracks');
    if (listEl) {
      listEl.innerHTML = nextItems.length
        ? renderBatchHtml(nextItems, 0, albumRenderLimit, false, 'album')
        : renderEmptyHtml('No liked songs yet', 'Tap the heart icon on any song to save it here.', false);
    }
    if (albumPreloadObserver) {
      albumPreloadObserver.disconnect();
      albumPreloadObserver = null;
    }
    if (nextItems.length > albumRenderLimit) {
      observeAlbumPreloadSentinel();
    }
    sheetEl.scrollTop = prevScroll;
  }

  function renderHomePlaylists() {
    var sec = $('p1PlaylistsSection');
    var rail = $('p1PlaylistsRail');
    if (!sec || !rail) return;
    var likedItems = getLikedPlaylistItems();
    if (!likedItems.length && !msPlaylists.length) {
      sec.hidden = true;
      lastP1PlHtml = '';
      rail.innerHTML = '';
      return;
    }
    sec.hidden = false;
    var trackByKey = Object.create(null);
    for (var ti = 0; ti < TRACKS.length; ti++) {
      var trItem = TRACKS[ti];
      if (trItem && trItem.key) trackByKey[trItem.key] = trItem;
    }
    var html = '';
    if (likedItems.length) {
      html += '<button type="button" class="p1-playlist-card" data-open-playlist="__liked__">' +
        '<div class="p1-pl-liked-art" aria-hidden="true">' +
          '<svg viewBox="0 0 24 24" fill="currentColor" stroke="none"><path d="M12 20.5C12 20.5 3.5 14.9 3.5 9.1C3.5 6.1 5.8 3.9 8.5 3.9C10.1 3.9 11.4 4.7 12 6C12.6 4.7 13.9 3.9 15.5 3.9C18.2 3.9 20.5 6.1 20.5 9.1C20.5 14.9 12 20.5 12 20.5Z"/></svg>' +
        '</div>' +
        '<div class="p1-playlist-title">Liked Songs</div>' +
        '<div class="p1-playlist-sub">' + likedItems.length + (likedItems.length === 1 ? ' track' : ' tracks') + '</div>' +
      '</button>';
    }
    for (var pi = 0; pi < msPlaylists.length; pi++) {
      var pl = msPlaylists[pi] || {};
      var keys = Array.isArray(pl.tracks) ? pl.tracks : [];
      var withCover = [];
      var noCover = [];
      for (var ki = 0; ki < keys.length; ki++) {
        var resolved = trackByKey[keys[ki]];
        if (!resolved) continue;
        var cUrl = getActiveCoverUrl(resolved);
        if (cUrl) withCover.push({ tr: resolved, cover: cUrl });
        else noCover.push({ tr: resolved, cover: '' });
      }
      var totalCount = withCover.length + noCover.length;
      var collageItems = withCover.concat(noCover).slice(0, 4);
      var tilesHtml = '';
      for (var i = 0; i < 4; i++) {
        if (i < collageItems.length) {
          var ci = collageItems[i];
          if (ci.cover) {
            tilesHtml += '<div class="p1-pl-tile"><img src="' + escapeHtml(ci.cover) + '" alt="" loading="lazy" decoding="async" /><span class="mp-art-fallback" hidden>' + NOTE_ICON_SVG + '</span></div>';
          } else {
            tilesHtml += '<div class="p1-pl-tile"><span class="mp-art-fallback">' + NOTE_ICON_SVG + '</span></div>';
          }
        } else {
          tilesHtml += '<div class="p1-pl-tile is-empty"><span class="mp-art-fallback">' + NOTE_ICON_SVG + '</span></div>';
        }
      }
      html += '<button type="button" class="p1-playlist-card" data-open-playlist="' + pi + '">' +
        '<div class="p1-playlist-collage">' + tilesHtml + '</div>' +
        '<div class="p1-playlist-title">' + escapeHtml(pl.name || 'Untitled Playlist') + '</div>' +
        '<div class="p1-playlist-sub">' + totalCount + (totalCount === 1 ? ' track' : ' tracks') + '</div>' +
      '</button>';
    }
    var p1PhonePl = $('phone-p1');
    if (html === lastP1PlHtml && rail.children.length) return;
    if (p1PhonePl && p1PhonePl.classList.contains('is-entering') && rail.dataset.enterRendered === '1') {
      rail.classList.add('mp-stagger-settled');
    }
    lastP1PlHtml = html;
    rail.innerHTML = html;
    if (p1PhonePl && p1PhonePl.classList.contains('is-entering') && rail.querySelector('.p1-playlist-card')) {
      rail.dataset.enterRendered = '1';
    }
  }

  function renderLists() {
    updateSourceTabCounts();
    syncCacheBadge();
    renderCuratedRail();
    renderHomePlaylists();
    var rescanBtn = $('btnP1Rescan');
    if (rescanBtn) {
      rescanBtn.classList.toggle('is-scanning', isScanning);
      rescanBtn.disabled = isScanning;
    }
    var p1List = $('p1TrackList');
    var p1SeeAll = $('btnP1SeeAll');
    var p3List = $('p3TrackList');
    var p3Count = $('p3CountLabel');
    if (p1List) {
      var tabAll = TRACKS.map(function (t, i) { return { t: t, i: i }; }).filter(function (item) {
        return item.t.source === sourceTab;
      });
      var p1Items = tabAll.slice();
      if (p1Filter === 'Recent') {
        p1Items = p1Items.filter(function (item) { return (recentlyPlayedMap[item.t.key] || 0) > 0; });
        p1Items.sort(function (a, b) { return (recentlyPlayedMap[b.t.key] || 0) - (recentlyPlayedMap[a.t.key] || 0); });
      } else if (p1Filter === 'Favorites') {
        p1Items = p1Items.filter(function (item) { return Boolean(item.t.liked); });
      } else if (p1Filter === 'Most Played') {
        p1Items = p1Items.filter(function (item) { return (playCounts[item.t.key] || 0) > 0; });
        p1Items.sort(function (a, b) { return (playCounts[b.t.key] || 0) - (playCounts[a.t.key] || 0); });
      }
      lastP1PoolIndices = p1Items.map(function (x) { return x.i; });
      if (p1SeeAll) {
        p1SeeAll.textContent = p1Items.length > P1_HOME_TRACK_CAP ? ('See all (' + p1Items.length + ')') : 'See all';
      }
      var p1WasSkel = Boolean(p1List.querySelector('.mp-skel-row'));
      var p1ShowingSkel = Boolean(isScanning && !tabAll.length);
      if (p1ShowingSkel) {
        p1List.innerHTML = renderSkeletonRows(5);
      } else if (!tabAll.length) {
        p1List.innerHTML = renderEmptyHtml(
          sourceTab === 'phone' ? 'No audio files on Phone' : 'No audio files on Server',
          sourceTab === 'phone'
            ? 'Add music files to your Phone Music or Download folder, then rescan.'
            : 'Upload music files to My-Server storage, then rescan.',
          true
        );
      } else if (!p1Items.length && p1Filter === 'Recent') {
        p1List.innerHTML = renderEmptyHtml(
          'No recently played tracks yet',
          'Play songs to build your listening history across devices.',
          false
        );
      } else if (!p1Items.length && p1Filter === 'Favorites') {
        p1List.innerHTML = renderEmptyHtml(
          'No favorite tracks yet',
          'Tap the heart icon on a song to save it to Favorites.',
          false
        );
      } else if (!p1Items.length && p1Filter === 'Most Played') {
        p1List.innerHTML = renderEmptyHtml(
          'No play history yet',
          'Play a few songs to rank your most played tracks here.',
          false
        );
      } else {
        var nextP1ListHtml = p1Items.slice(0, P1_HOME_TRACK_CAP).map(function (x, pos) { return renderRow(x.t, x.i, false, { seqNum: pos + 1 }); }).join('');
        if (nextP1ListHtml !== lastP1ListHtml || !p1List.children.length) {
          var p1PhoneEnter = $('phone-p1');
          if (p1PhoneEnter && p1PhoneEnter.classList.contains('is-entering') && p1List.dataset.enterRendered === '1') {
            p1List.classList.add('mp-stagger-settled');
          }
          lastP1ListHtml = nextP1ListHtml;
          p1List.innerHTML = nextP1ListHtml;
          if (p1PhoneEnter && p1PhoneEnter.classList.contains('is-entering') && p1List.querySelector('.track-row')) {
            p1List.dataset.enterRendered = '1';
          }
        }
      }
      if (p1WasSkel && !p1ShowingSkel && !isReducedMotion()) {
        var p1PhoneEl = $('phone-p1');
        if (!p1PhoneEl || !p1PhoneEl.classList.contains('is-entering')) {
          if (p1RevealTimer) clearTimeout(p1RevealTimer);
          p1List.classList.remove('mp-reveal-content');
          void p1List.offsetWidth;
          p1List.classList.add('mp-reveal-content');
          p1RevealTimer = setTimeout(function () {
            p1RevealTimer = null;
            p1List.classList.remove('mp-reveal-content');
          }, 320);
        }
      }
    }
    if (!p3List) return;
    var p3NewPlBtn = $('btnP3NewPlaylist');
    if (p3NewPlBtn) p3NewPlBtn.hidden = p3Filter !== 'Playlists';
    var p3SortBtn = $('btnP3Sort');
    var hideSort = p3Filter === 'Albums' || p3Filter === 'Artists' || p3Filter === 'Folders' || p3Filter === 'Playlists' || p3Filter === 'Recent';
    if (p3SortBtn) p3SortBtn.hidden = hideSort;
    var p3ShuffleAllBtn = $('btnP3ShuffleAll');
    if (p3ShuffleAllBtn) p3ShuffleAllBtn.hidden = TRACKS.length === 0;

    var p3Sig = TRACKS.length + '|' + (TRACKS[0] ? TRACKS[0].key : '') + '|' + (TRACKS[TRACKS.length - 1] ? TRACKS[TRACKS.length - 1].key : '') + '|' + p3Filter + '|' + p3Sort + '|' + p3DataRev;
    if (p3RenderLimit < LIST_BATCH_SIZE) p3RenderLimit = LIST_BATCH_SIZE;
    if (p3PreloadObserver) {
      p3PreloadObserver.disconnect();
      p3PreloadObserver = null;
    }

    if (p3Filter === 'Albums') {
      var albItems;
      if (p3BatchKind === 'albums' && p3CacheSig === p3Sig) {
        albItems = p3CachedItems;
      } else {
        var groupedAlbums = buildAlbumGroups(TRACKS.map(function (t, i) { return { t: t, i: i }; }));
        albItems = groupedAlbums.items;
        p3AlbumsByKey = groupedAlbums.byKey;
        p3BatchKind = 'albums';
        p3CachedItems = albItems;
        p3CacheSig = p3Sig;
      }
      var albLimit = Math.min(albItems.length, p3RenderLimit);
      if (p3Count) p3Count.textContent = formatP3Count(albLimit, albItems.length, 'album', 'albums');
      p3List.innerHTML = albItems.length
        ? '<div class="p3-albums-grid" id="p3AlbumsGrid">' + renderP3AlbumsItemsHtml(albItems, 0, albLimit) + '</div>' +
          (albLimit < albItems.length ? '<div class="mp-preload-sentinel" data-mp-batch="p3" aria-hidden="true"></div>' : '')
        : renderEmptyHtml('No albums yet', 'Scan Server or Phone storage to group tracks by album metadata.', true);
      if (albItems.length > albLimit) observeP3PreloadSentinel();
      return;
    }
    if (p3Filter === 'Artists') {
      var artItems;
      if (p3BatchKind === 'artists' && p3CacheSig === p3Sig) {
        artItems = p3CachedItems;
      } else {
        var artMap = Object.create(null);
        var artSourceItems = collapseCrossSourceDuplicates(TRACKS.map(function (t, i) { return { t: t, i: i }; }));
        artSourceItems.forEach(function (entry) {
          var t = entry.t;
          var i = entry.i;
          if (!artMap[t.metaArtist]) artMap[t.metaArtist] = { name: t.metaArtist, sample: t, count: 0, idx: i };
          artMap[t.metaArtist].count++;
        });
        artItems = Object.keys(artMap).map(function (name) { return artMap[name]; });
        p3BatchKind = 'artists';
        p3CachedItems = artItems;
        p3CacheSig = p3Sig;
      }
      var artLimit = Math.min(artItems.length, p3RenderLimit);
      if (p3Count) p3Count.textContent = formatP3Count(artLimit, artItems.length, 'artist', 'artists');
      p3List.innerHTML = artItems.length
        ? renderP3ArtistsBatchHtml(artItems, 0, artLimit)
        : renderEmptyHtml('No artists yet', 'Audio files appear here once scanned.', true);
      if (artItems.length > artLimit) observeP3PreloadSentinel();
      return;
    }
    if (p3Filter === 'Folders') {
      var fldItems;
      if (p3BatchKind === 'folders' && p3CacheSig === p3Sig) {
        fldItems = p3CachedItems;
      } else {
        var fldMap = Object.create(null);
        TRACKS.forEach(function (t) {
          var dirPath = t.parentDir || t.folder || 'Root';
          var key = t.source + '::' + dirPath;
          if (!fldMap[key]) {
            fldMap[key] = { key: key, name: t.folder || dirPath, source: t.source, path: dirPath, count: 0 };
          }
          fldMap[key].count++;
        });
        fldItems = Object.keys(fldMap)
          .sort(function (a, b) { return fldMap[a].name.localeCompare(fldMap[b].name); })
          .map(function (k) { return fldMap[k]; });
        p3BatchKind = 'folders';
        p3CachedItems = fldItems;
        p3CacheSig = p3Sig;
      }
      var fldLimit = Math.min(fldItems.length, p3RenderLimit);
      if (p3Count) p3Count.textContent = formatP3Count(fldLimit, fldItems.length, 'folder', 'folders');
      p3List.innerHTML = fldItems.length
        ? renderP3FoldersBatchHtml(fldItems, 0, fldLimit)
        : renderEmptyHtml('No folders yet', 'Scan Server or Phone storage to browse audio folders.', true);
      if (fldItems.length > fldLimit) observeP3PreloadSentinel();
      return;
    }
    if (p3Filter === 'Playlists') {
      p3BatchKind = 'playlists';
      p3CacheSig = '';
      var likedPlItems = getLikedPlaylistItems();
      var likedCnt = likedPlItems.length;
      var totalPl = 1 + msPlaylists.length;
      if (p3Count) p3Count.textContent = totalPl + (totalPl === 1 ? ' playlist' : ' playlists');
      var likedRowHtml = '<div class="track-row"><button type="button" class="track-hit" data-open-playlist="__liked__">' +
        '<div class="p3-pl-liked-ico" aria-hidden="true"><svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" stroke="none"><path d="M12 20.5C12 20.5 3.5 14.9 3.5 9.1C3.5 6.1 5.8 3.9 8.5 3.9C10.1 3.9 11.4 4.7 12 6C12.6 4.7 13.9 3.9 15.5 3.9C18.2 3.9 20.5 6.1 20.5 9.1C20.5 14.9 12 20.5 12 20.5Z"/></svg></div>' +
        '<div class="track-info"><div class="track-name">Liked Songs</div><div class="track-sub">' + likedCnt + (likedCnt === 1 ? ' track' : ' tracks') + ' \u00B7 Auto playlist</div></div>' +
      '</button></div>';
      var customRowsHtml = msPlaylists.map(function (pl, pi) {
        var plTracks = Array.isArray(pl.tracks) ? pl.tracks : [];
        var cnt = TRACKS.filter(function (t) { return plTracks.indexOf(t.key) !== -1; }).length;
        return '<div class="track-row"><button type="button" class="track-hit" data-open-playlist="' + pi + '">' +
          '<div class="ms-menu-icon" style="width:46px;height:46px;border-radius:13px"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="4" y1="6" x2="15" y2="6"/><line x1="4" y1="11.5" x2="12" y2="11.5"/><line x1="4" y1="17" x2="10" y2="17"/><path d="M16.5 16.5V8.5l4-1"/><circle cx="14.5" cy="17" r="2.2"/></svg></div>' +
          '<div class="track-info"><div class="track-name">' + escapeHtml(pl.name || 'Untitled Playlist') + '</div><div class="track-sub">' + cnt + (cnt === 1 ? ' track' : ' tracks') + '</div></div>' +
        '</button></div>';
      }).join('');
      p3List.innerHTML = likedRowHtml + customRowsHtml;
      return;
    }
    var p3Items;
    if (p3BatchKind === 'tracks' && p3CacheSig === p3Sig) {
      p3Items = p3CachedItems;
    } else {
      p3Items = TRACKS.map(function (t, i) { return { t: t, i: i }; }).filter(function (item) {
        if (p3Filter === 'Liked Songs') return Boolean(item.t.liked);
        if (p3Filter === 'Downloads') return item.t.source === 'phone' || Boolean(item.t.downloaded);
        if (p3Filter === 'Recent') return (recentlyPlayedMap[item.t.key] || 0) > 0;
        return true;
      });
      if (p3Filter !== 'Downloads') {
        p3Items = collapseCrossSourceDuplicates(p3Items);
      }
      if (p3Filter === 'Recent') {
        p3Items.sort(function (a, b) { return (recentlyPlayedMap[b.t.key] || 0) - (recentlyPlayedMap[a.t.key] || 0); });
      } else if (p3Sort === 'title') {
        p3Items.sort(function (a, b) { return a.t.title.localeCompare(b.t.title); });
      } else if (p3Sort === 'artist') {
        p3Items.sort(function (a, b) { return a.t.artist.localeCompare(b.t.artist); });
      } else if (p3Sort === 'newest') {
        p3Items.sort(function (a, b) { return (b.t.mtime || 0) - (a.t.mtime || 0); });
      }
      p3BatchKind = 'tracks';
      p3CachedItems = p3Items;
      p3CacheSig = p3Sig;
      lastP3PoolIndices = p3Items.map(function (x) { return x.i; });
    }
    var visibleCount = Math.min(p3Items.length, p3RenderLimit);
    if (p3Count) p3Count.textContent = formatP3Count(visibleCount, p3Items.length, 'track', 'tracks');
    var p3WasSkel = Boolean(p3List.querySelector('.mp-skel-row'));
    var p3ShowingSkel = Boolean(isScanning && !TRACKS.length);
    p3List.innerHTML = p3ShowingSkel
      ? renderSkeletonRows(5)
      : (p3Items.length
        ? renderBatchHtml(p3Items, 0, visibleCount, true, 'p3')
        : renderEmptyHtml(
            p3Filter === 'Liked Songs' ? 'No liked songs yet' : (p3Filter === 'Downloads' ? 'No offline tracks yet' : (p3Filter === 'Recent' ? 'No recently played tracks yet' : 'No tracks found')),
            p3Filter === 'Liked Songs'
              ? 'Tap the heart icon on any song to save it here.'
              : (p3Filter === 'Downloads' ? 'Phone audio files appear here automatically.' : (p3Filter === 'Recent' ? 'Songs you play appear here in listening order.' : 'Rescan your Server or Phone library to load real audio files.')),
            p3Filter === 'All Music'
          ));
    if (p3WasSkel && !p3ShowingSkel && !isReducedMotion()) {
      var p3PhoneEl = $('phone-p3');
      if (!p3PhoneEl || !p3PhoneEl.classList.contains('is-entering')) {
        if (p3RevealTimer) clearTimeout(p3RevealTimer);
        p3List.classList.remove('mp-reveal-content');
        void p3List.offsetWidth;
        p3List.classList.add('mp-reveal-content');
        p3RevealTimer = setTimeout(function () {
          p3RevealTimer = null;
          p3List.classList.remove('mp-reveal-content');
        }, 320);
      }
    }
    if (p3Items.length > visibleCount) {
      observeP3PreloadSentinel();
    }
  }

  function syncNativeBarsForMusic() {
    if (!isOverlayOpen) return;
    var effectiveLight = currentTheme === 'light';
    if (curPhoneId === 'p2') {
      var phone = $('phone-p2');
      effectiveLight = Boolean(phone && phone.classList.contains('is-light-top'));
    }
    try {
      if (window.MyServerNativeAndroid && typeof window.MyServerNativeAndroid.setSystemBarTheme === 'function') {
        window.MyServerNativeAndroid.setSystemBarTheme(effectiveLight);
      }
    } catch (_) {}
  }

  function rgbToHsl(r, g, b) {
    r /= 255; g /= 255; b /= 255;
    var max = Math.max(r, g, b), min = Math.min(r, g, b);
    var h = 0, s = 0, l = (max + min) / 2;
    if (max !== min) {
      var d = max - min;
      s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
      if (max === r) h = (g - b) / d + (g < b ? 6 : 0);
      else if (max === g) h = (b - r) / d + 2;
      else h = (r - g) / d + 4;
      h *= 60;
    }
    return [h, s, l];
  }

  function hslToRgb255(h, s, l) {
    h = ((h % 360) + 360) % 360;
    var c = (1 - Math.abs(2 * l - 1)) * s;
    var x = c * (1 - Math.abs(((h / 60) % 2) - 1));
    var m = l - c / 2;
    var r = 0, g = 0, b = 0;
    if (h < 60) { r = c; g = x; }
    else if (h < 120) { r = x; g = c; }
    else if (h < 180) { g = c; b = x; }
    else if (h < 240) { g = x; b = c; }
    else if (h < 300) { r = x; b = c; }
    else { r = c; b = x; }
    return [Math.round((r + m) * 255), Math.round((g + m) * 255), Math.round((b + m) * 255)];
  }

  function rgbHex(rgb) {
    var h2 = function (v) { return Math.max(0, Math.min(255, Math.round(v))).toString(16).padStart(2, '0'); };
    return '#' + h2(rgb[0]) + h2(rgb[1]) + h2(rgb[2]);
  }

  function wcagLum(rgb) {
    var lin = function (v) {
      v /= 255;
      return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    };
    return 0.2126 * lin(rgb[0]) + 0.7152 * lin(rgb[1]) + 0.0722 * lin(rgb[2]);
  }

  function applyNpPaletteToDom(p) {
    var bg = $('p2Bg');
    var phone = $('phone-p2');
    if (bg) {
      bg.style.setProperty('--p2-bg-top', p.top);
      bg.style.setProperty('--p2-bg-mid', p.mid);
      bg.style.setProperty('--p2-bg-low', p.low);
      bg.style.setProperty('--p2-bg-deep', p.deep);
    }
    if (phone) {
      phone.style.setProperty('--lime', p.priHex);
      phone.style.setProperty('--brand-lime', p.priHex);
      phone.style.setProperty('--brand-green', p.priHex);
      phone.style.setProperty('--lime-ink', p.onPriHex);
      phone.style.setProperty('--on-primary', p.onPriHex);
      phone.style.setProperty('--mp-pill-bg', p.priHex);
      phone.style.setProperty('--mp-on-pill', p.onPriHex);
      phone.style.setProperty('--p2-ctrl-bg', p.ctrlBgHex);
      phone.style.setProperty('--p2-seek-track', 'rgba(' + p.priRgb[0] + ', ' + p.priRgb[1] + ', ' + p.priRgb[2] + ', 0.24)');
      phone.style.setProperty('--mg-pri', p.priHex);
      phone.style.setProperty('--mg-on-pri', p.onPriHex);
      phone.style.setProperty('--mg-pc-css', 'rgba(' + p.pcRgb255[0] + ', ' + p.pcRgb255[1] + ', ' + p.pcRgb255[2] + ', 0.78)');
      phone.style.setProperty('--mg-on-pc', p.onPcHex);
    }
    mgNpPalette.top = p.top;
    mgNpPalette.mid = p.mid;
    mgNpPalette.low = p.low;
    mgNpPalette.deep = p.deep;
    mgNpPalette.accent = p.priHex;
    mgNpPalette.priHex = p.priHex;
    mgNpPalette.onPriHex = p.onPriHex;
    mgNpPalette.priRgb = p.priRgb;
    mgNpPalette.ctrlBgHex = p.ctrlBgHex;
    mgNpPalette.pcRgb255 = p.pcRgb255;
    mgNpPalette.onPcHex = p.onPcHex;
    mgNpPalette.pC = p.pC;
    mgNpPalette.pri = p.pri;
    mgNpPalette.hasDynamic = Boolean(p.hasDynamic);
    var heartBtn = $('btnP2Heart');
    var heartSvg = heartBtn ? heartBtn.querySelector('svg') : null;
    var curT = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
    if (heartSvg && curT && curT.liked && controlTheme !== 'materialglass') {
      heartSvg.setAttribute('fill', p.priHex);
      heartSvg.setAttribute('stroke', p.priHex);
    }
    syncMgPaletteTargets();
    kickMgWaveLoop();
    kickMgGl(520);
  }

  function resetNpPalette() {
    mgNpPalette.artSafe = false;
    mgNpPalette.artSrc = '';
    applyNpPaletteToDom({
      top: '#243518', mid: '#182413', low: '#121A10', deep: '#0C120B',
      priHex: '#C2EC6E', onPriHex: '#111D04', priRgb: [194, 236, 110],
      ctrlBgHex: '#232F1C', pcRgb255: [56, 79, 28], onPcHex: '#EEF8D8',
      pC: [0.22, 0.31, 0.11], pri: [0.761, 0.925, 0.431],
      hasDynamic: false
    });
  }

  function extractAndApplyNpPalette(data, srcUrl, artSafe) {
    var BINS = 18;
    var bgBins = new Array(BINS);
    var accBins = new Array(BINS);
    for (var bi = 0; bi < BINS; bi++) {
      bgBins[bi] = { w: 0, s: 0, l: 0, cx: 0, cy: 0 };
      accBins[bi] = { w: 0, s: 0, l: 0, cx: 0, cy: 0 };
    }
    var totalColorW = 0;
    for (var i = 0; i < data.length; i += 4) {
      if (data[i + 3] < 128) continue;
      var hsl = rgbToHsl(data[i], data[i + 1], data[i + 2]);
      var h = hsl[0], s = hsl[1], l = hsl[2];
      if (l < 0.05 || l > 0.95) continue;
      var bin = Math.min(BINS - 1, Math.floor(h / (360 / BINS)));
      var rad = h * Math.PI / 180;
      var midBias = Math.max(0.15, 1 - Math.abs(l - 0.48) * 1.65);
      var bw = (s < 0.12 ? 0.12 : (0.35 + s * 1.25)) * midBias;
      bgBins[bin].w += bw;
      bgBins[bin].s += s * bw;
      bgBins[bin].l += l * bw;
      bgBins[bin].cx += Math.cos(rad) * bw;
      bgBins[bin].cy += Math.sin(rad) * bw;
      if (s >= 0.18) {
        totalColorW += bw;
        var aw = Math.pow(s, 1.85) * (0.4 + midBias * 1.4);
        accBins[bin].w += aw;
        accBins[bin].s += s * aw;
        accBins[bin].l += l * aw;
        accBins[bin].cx += Math.cos(rad) * aw;
        accBins[bin].cy += Math.sin(rad) * aw;
      }
    }
    var bestBg = null, bestAcc = null;
    for (var j = 0; j < BINS; j++) {
      if (!bestBg || bgBins[j].w > bestBg.w) bestBg = bgBins[j];
      if (!bestAcc || accBins[j].w > bestAcc.w) bestAcc = accBins[j];
    }
    var hasColor = totalColorW >= 2.0 && bestBg && bestBg.w > 0;
    var bgH = 212, bgS = 0.10, accH = 88, accS = 0.62;
    if (hasColor) {
      bgH = ((Math.atan2(bestBg.cy, bestBg.cx) * 180 / Math.PI) + 360) % 360;
      bgS = Math.max(0.24, Math.min(0.62, bestBg.s / bestBg.w));
      if (bestAcc && bestAcc.w > 0) {
        accH = ((Math.atan2(bestAcc.cy, bestAcc.cx) * 180 / Math.PI) + 360) % 360;
        accS = Math.max(0.56, Math.min(0.86, bestAcc.s / bestAcc.w));
      } else {
        accH = bgH;
        accS = Math.max(0.52, Math.min(0.78, bgS * 1.25));
      }
    }
    var clamp = function (v, lo, hi) { return Math.max(lo, Math.min(hi, v)); };
    var topRgb = hslToRgb255(bgH, hasColor ? clamp(bgS, 0.28, 0.60) : 0.10, 0.27);
    var midRgb = hslToRgb255(bgH, hasColor ? clamp(bgS, 0.26, 0.54) : 0.09, 0.19);
    var lowRgb = hslToRgb255(bgH, hasColor ? clamp(bgS, 0.24, 0.48) : 0.08, 0.14);
    var deepRgb = hslToRgb255(bgH, hasColor ? clamp(bgS, 0.22, 0.44) : 0.08, 0.105);
    var priRgb = hasColor ? hslToRgb255(accH, accS, 0.72) : [166, 217, 87];
    var priHex = rgbHex(priRgb);
    var priLum = wcagLum(priRgb);
    var crDark = (Math.max(priLum, 0.0067) + 0.05) / (Math.min(priLum, 0.0067) + 0.05);
    var crLight = (Math.max(priLum, 1.0) + 0.05) / (Math.min(priLum, 1.0) + 0.05);
    var onPriHex = crDark >= crLight ? '#0F1418' : '#FFFFFF';
    var pcRgb = hasColor ? hslToRgb255(bgH, clamp(bgS * 0.85, 0.26, 0.52), 0.25) : [40, 44, 52];
    var onPcRgb = hasColor ? hslToRgb255(accH, clamp(accS * 0.55, 0.20, 0.65), 0.90) : [238, 242, 246];
    var ctrlRgb = hasColor ? hslToRgb255(bgH, clamp(bgS * 0.75, 0.20, 0.42), 0.21) : [35, 34, 44];

    mgNpPalette.artSafe = Boolean(artSafe);
    mgNpPalette.artSrc = artSafe ? String(srcUrl || '') : '';
    applyNpPaletteToDom({
      top: 'rgb(' + topRgb[0] + ', ' + topRgb[1] + ', ' + topRgb[2] + ')',
      mid: 'rgb(' + midRgb[0] + ', ' + midRgb[1] + ', ' + midRgb[2] + ')',
      low: 'rgb(' + lowRgb[0] + ', ' + lowRgb[1] + ', ' + lowRgb[2] + ')',
      deep: 'rgb(' + deepRgb[0] + ', ' + deepRgb[1] + ', ' + deepRgb[2] + ')',
      priHex: priHex,
      onPriHex: onPriHex,
      priRgb: priRgb,
      ctrlBgHex: rgbHex(ctrlRgb),
      pcRgb255: pcRgb,
      onPcHex: rgbHex(onPcRgb),
      pC: [pcRgb[0] / 255, pcRgb[1] / 255, pcRgb[2] / 255],
      pri: [priRgb[0] / 255, priRgb[1] / 255, priRgb[2] / 255],
      hasDynamic: true
    });
  }

  function updateNpAdaptiveBackdrop(img, deferPalette) {
    var phone = $('phone-p2');
    var token = ++mgNpSampleToken;
    if (!img || !img.src || (!img.classList.contains('is-bg-active') && img.hidden)) {
      if (phone) phone.classList.remove('is-light-top');
      if (p2PaletteDeferTimer) {
        clearTimeout(p2PaletteDeferTimer);
        p2PaletteDeferTimer = null;
      }
      resetNpPalette();
      return;
    }
    var srcUrl = String(img.src || '');
    var commitPalette = function (fullData, safeForGl, isLightTop) {
      if (token !== mgNpSampleToken) return;
      var applyNow = function () {
        p2PaletteDeferTimer = null;
        if (token !== mgNpSampleToken) return;
        if (phone) phone.classList.toggle('is-light-top', isLightTop);
        extractAndApplyNpPalette(fullData, srcUrl, safeForGl);
        syncNativeBarsForMusic();
      };
      if (p2PaletteDeferTimer) {
        clearTimeout(p2PaletteDeferTimer);
        p2PaletteDeferTimer = null;
      }
      if (deferPalette && !isReducedMotion()) {
        p2PaletteDeferTimer = setTimeout(applyNow, 340);
      } else {
        applyNow();
      }
    };
    var sampleCanvas = function (el, safeForGl) {
      // Fresh 24x24 canvas per sample: never reuse a canvas that may have been tainted by a cross-origin drawImage
      var cv = document.createElement('canvas');
      cv.width = 24;
      cv.height = 24;
      var ctx = cv.getContext('2d');
      ctx.drawImage(el, 0, 0, 24, 24);
      var fullData = ctx.getImageData(0, 0, 24, 24).data;
      var sum = 0;
      var topPixels = 24 * 5;
      for (var i = 0; i < topPixels * 4; i += 4) {
        sum += 0.2126 * fullData[i] + 0.7152 * fullData[i + 1] + 0.0722 * fullData[i + 2];
      }
      commitPalette(fullData, safeForGl, (sum / topPixels) > 145);
    };
    try {
      sampleCanvas(img, true);
      return;
    } catch (_) {}
    // Cross-origin fallback using lightweight size=256 URL (avoids 1280px double download)
    try {
      var probe = new Image();
      probe.crossOrigin = 'anonymous';
      probe.onload = function () {
        if (token !== mgNpSampleToken) return;
        try {
          sampleCanvas(probe, true);
        } catch (_2) {
          // Keep existing palette to prevent jarring blue/gray flash on CORS block
        }
      };
      probe.onerror = function () {
        // Keep existing palette while cover is visible
      };
      probe.src = srcUrl;
    } catch (_) {}
  }

  var p2PreblurredBackdropCache = Object.create(null);
  var p2PreblurredBackdropKeys = [];
  var p2PreblurMaxEntries = IS_IOS_SAFARI ? 12 : 24;
  var p2BlurPalCv = null;
  var p2BlurMidCv = null;
  var p2BlurOutCv = null;
  var p2BlurTmpBuf = null;
  var p2BgDeferTimer = null;
  var p2PreloadDeferTimer = null;

  function cachePreblurredBackdropAsset(url, built) {
    if (!url || !built || !built.dataUrl) return;
    if (!p2PreblurredBackdropCache[url]) {
      p2PreblurredBackdropKeys.push(url);
      while (p2PreblurredBackdropKeys.length > p2PreblurMaxEntries) {
        var oldKey = p2PreblurredBackdropKeys.shift();
        delete p2PreblurredBackdropCache[oldKey];
      }
    }
    p2PreblurredBackdropCache[url] = built;
  }

  function applyCachedBackdropPalette(fullData, srcUrl, isLightTop, deferPalette) {
    var phone = $('phone-p2');
    var token = ++mgNpSampleToken;
    var applyNow = function () {
      p2PaletteDeferTimer = null;
      if (token !== mgNpSampleToken) return;
      if (phone) phone.classList.toggle('is-light-top', Boolean(isLightTop));
      extractAndApplyNpPalette(fullData, srcUrl, true);
      syncNativeBarsForMusic();
    };
    if (p2PaletteDeferTimer) {
      clearTimeout(p2PaletteDeferTimer);
      p2PaletteDeferTimer = null;
    }
    if (deferPalette && !isReducedMotion()) {
      p2PaletteDeferTimer = setTimeout(applyNow, 340);
    } else {
      applyNow();
    }
  }

  function buildPreblurredBackdropAsset(imgEl) {
    try {
      if (!p2BlurPalCv) {
        p2BlurPalCv = document.createElement('canvas');
        p2BlurPalCv.width = 24;
        p2BlurPalCv.height = 24;
      }
      var palCtx = p2BlurPalCv.getContext('2d');
      if (!palCtx) return null;
      palCtx.clearRect(0, 0, 24, 24);
      palCtx.drawImage(imgEl, 0, 0, 24, 24);
      var fullData = palCtx.getImageData(0, 0, 24, 24).data;
      var sum = 0;
      var topPixels = 24 * 5;
      for (var pi = 0; pi < topPixels * 4; pi += 4) {
        sum += 0.2126 * fullData[pi] + 0.7152 * fullData[pi + 1] + 0.0722 * fullData[pi + 2];
      }
      var isLightTop = (sum / topPixels) > 145;

      var W = 96;
      var H = 96;
      if (!p2BlurMidCv) {
        p2BlurMidCv = document.createElement('canvas');
        p2BlurMidCv.width = 48;
        p2BlurMidCv.height = 48;
      }
      var midCtx = p2BlurMidCv.getContext('2d');
      if (!midCtx) return null;
      midCtx.clearRect(0, 0, 48, 48);
      midCtx.drawImage(imgEl, 0, 0, 48, 48);

      if (!p2BlurOutCv) {
        p2BlurOutCv = document.createElement('canvas');
        p2BlurOutCv.width = W;
        p2BlurOutCv.height = H;
      }
      var ctx = p2BlurOutCv.getContext('2d');
      if (!ctx) return null;
      ctx.clearRect(0, 0, W, H);
      ctx.drawImage(p2BlurMidCv, 0, 0, W, H);
      var imgData = ctx.getImageData(0, 0, W, H);
      var src = imgData.data;
      if (!p2BlurTmpBuf || p2BlurTmpBuf.length !== src.length) {
        p2BlurTmpBuf = new Uint8ClampedArray(src.length);
      }
      var tmp = p2BlurTmpBuf;
      var radius = 6;
      var win = radius * 2 + 1;

      for (var pass = 0; pass < 2; pass++) {
        // Horizontal pass with edge clamping
        for (var y = 0; y < H; y++) {
          var rowOff = y * W;
          var rSum = 0, gSum = 0, bSum = 0;
          for (var dx = -radius; dx <= radius; dx++) {
            var cx = dx < 0 ? 0 : (dx >= W ? W - 1 : dx);
            var idx = (rowOff + cx) * 4;
            rSum += src[idx]; gSum += src[idx + 1]; bSum += src[idx + 2];
          }
          for (var x = 0; x < W; x++) {
            var outIdx = (rowOff + x) * 4;
            tmp[outIdx] = rSum / win;
            tmp[outIdx + 1] = gSum / win;
            tmp[outIdx + 2] = bSum / win;
            tmp[outIdx + 3] = 255;
            var remX = x - radius; if (remX < 0) remX = 0;
            var addX = x + radius + 1; if (addX >= W) addX = W - 1;
            var rIdx = (rowOff + remX) * 4;
            var aIdx = (rowOff + addX) * 4;
            rSum += src[aIdx] - src[rIdx];
            gSum += src[aIdx + 1] - src[rIdx + 1];
            bSum += src[aIdx + 2] - src[rIdx + 2];
          }
        }
        // Vertical pass with edge clamping
        for (var vx = 0; vx < W; vx++) {
          var vrSum = 0, vgSum = 0, vbSum = 0;
          for (var dy = -radius; dy <= radius; dy++) {
            var cy = dy < 0 ? 0 : (dy >= H ? H - 1 : dy);
            var vIdx = (cy * W + vx) * 4;
            vrSum += tmp[vIdx]; vgSum += tmp[vIdx + 1]; vbSum += tmp[vIdx + 2];
          }
          for (var vy = 0; vy < H; vy++) {
            var vOut = (vy * W + vx) * 4;
            src[vOut] = vrSum / win;
            src[vOut + 1] = vgSum / win;
            src[vOut + 2] = vbSum / win;
            src[vOut + 3] = 255;
            var remY = vy - radius; if (remY < 0) remY = 0;
            var addY = vy + radius + 1; if (addY >= H) addY = H - 1;
            var vrIdx = (remY * W + vx) * 4;
            var vaIdx = (addY * W + vx) * 4;
            vrSum += tmp[vaIdx] - tmp[vrIdx];
            vgSum += tmp[vaIdx + 1] - tmp[vrIdx + 1];
            vbSum += tmp[vaIdx + 2] - tmp[vrIdx + 2];
          }
        }
      }

      // Gentle saturation (1.30) + brightness (0.88) to match original backdrop styling
      var sat = 1.30;
      var bri = 0.88;
      for (var k = 0; k < src.length; k += 4) {
        var r = src[k], g = src[k + 1], b = src[k + 2];
        var lum = 0.2126 * r + 0.7152 * g + 0.0722 * b;
        var nr = (lum + (r - lum) * sat) * bri;
        var ng = (lum + (g - lum) * sat) * bri;
        var nb = (lum + (b - lum) * sat) * bri;
        src[k] = nr < 0 ? 0 : (nr > 255 ? 255 : nr);
        src[k + 1] = ng < 0 ? 0 : (ng > 255 ? 255 : ng);
        src[k + 2] = nb < 0 ? 0 : (nb > 255 ? 255 : nb);
      }
      ctx.putImageData(imgData, 0, 0);
      var dataUrl = p2BlurOutCv.toDataURL('image/jpeg', 0.85);
      if (!dataUrl || dataUrl.indexOf('data:image/') !== 0) return null;
      return { dataUrl: dataUrl, fullData: new Uint8ClampedArray(fullData), isLightTop: isLightTop };
    } catch (_) {
      return null;
    }
  }

  function setP2BackdropCrossfade(t, deferPalette) {
    if (p2BgDeferTimer) {
      clearTimeout(p2BgDeferTimer);
      p2BgDeferTimer = null;
    }
    var imgA = $('p2ArtImg');
    var imgB = $('p2ArtImgB');
    if (!imgA && !imgB) return;
    var nextUrl = t ? getBackdropCoverUrl(t) : '';
    if (!nextUrl) {
      p2BgLoadToken++;
      p2BgCurrentSrc = '';
      if (imgA) imgA.classList.remove('is-bg-active', 'is-preblurred');
      if (imgB) imgB.classList.remove('is-bg-active', 'is-preblurred');
      updateNpAdaptiveBackdrop(null, false);
      return;
    }
    if (nextUrl === p2BgCurrentSrc) {
      var curActive = getActiveP2BackdropImg();
      if (curActive && curActive.classList.contains('is-bg-active')) return;
    }
    p2BgCurrentSrc = nextUrl;
    var myToken = ++p2BgLoadToken;
    var nextSlot = p2BgActiveSlot === 0 ? 1 : 0;
    var inImg = (nextSlot === 1 && imgB) ? imgB : imgA;
    var outImg = (inImg === imgB) ? imgA : imgB;
    if (!inImg) return;
    var swapped = false;
    var shouldDefer = Boolean(deferPalette && mgNpPalette.hasDynamic);
    var applyPreblurred = function (built) {
      swapped = true;
      p2BgActiveSlot = (inImg === imgB) ? 1 : 0;
      inImg.onload = null;
      inImg.onerror = null;
      inImg.dataset.mpSrc = nextUrl;
      inImg.classList.add('is-preblurred');
      inImg.src = built.dataUrl;
      inImg.classList.add('is-bg-active');
      if (outImg) outImg.classList.remove('is-bg-active');
      applyCachedBackdropPalette(built.fullData, nextUrl, built.isLightTop, shouldDefer);
    };
    var commitRawSwap = function () {
      if (swapped || myToken !== p2BgLoadToken) return;
      swapped = true;
      p2BgActiveSlot = (inImg === imgB) ? 1 : 0;
      inImg.classList.remove('is-preblurred');
      inImg.classList.add('is-bg-active');
      if (outImg) outImg.classList.remove('is-bg-active');
      updateNpAdaptiveBackdrop(inImg, shouldDefer);
    };
    var fallbackToRaw = function () {
      if (myToken !== p2BgLoadToken) return;
      inImg.classList.remove('is-preblurred');
      if (inImg.dataset.mpSrc === nextUrl && inImg.complete && inImg.naturalWidth > 0 && inImg.getAttribute('src') === nextUrl) {
        commitRawSwap();
        return;
      }
      var pre = p2PreloadedBackdropMap[nextUrl];
      var preReady = Boolean(pre && pre.complete && pre.naturalWidth > 0);
      inImg.dataset.mpSrc = nextUrl;
      inImg.onload = function () {
        if (myToken !== p2BgLoadToken || inImg.dataset.mpSrc !== nextUrl) return;
        commitRawSwap();
      };
      inImg.onerror = function () {
        if (myToken !== p2BgLoadToken || inImg.dataset.mpSrc !== nextUrl) return;
        if (imgA) imgA.classList.remove('is-bg-active', 'is-preblurred');
        if (imgB) imgB.classList.remove('is-bg-active', 'is-preblurred');
        updateNpAdaptiveBackdrop(null, false);
      };
      inImg.src = nextUrl;
      if (preReady || (inImg.complete && inImg.naturalWidth > 0)) {
        commitRawSwap();
      }
    };

    var cachedAsset = p2PreblurredBackdropCache[nextUrl];
    if (cachedAsset && cachedAsset.dataUrl) {
      applyPreblurred(cachedAsset);
      return;
    }

    var startBuild = function () {
      if (myToken !== p2BgLoadToken) return;
      var hitNow = p2PreblurredBackdropCache[nextUrl];
      if (hitNow && hitNow.dataUrl) {
        applyPreblurred(hitNow);
        return;
      }
      var preBg = p2PreloadedBackdropMap[nextUrl];
      if (preBg && preBg.complete && preBg.naturalWidth > 0 && preBg.crossOrigin === 'anonymous') {
        var preBuilt = buildPreblurredBackdropAsset(preBg);
        if (preBuilt && preBuilt.dataUrl) {
          cachePreblurredBackdropAsset(nextUrl, preBuilt);
          applyPreblurred(preBuilt);
          return;
        }
      }
      try {
        var loader = new Image();
        loader.crossOrigin = 'anonymous';
        loader.onload = function () {
          if (myToken !== p2BgLoadToken) return;
          var built = buildPreblurredBackdropAsset(loader);
          if (built && built.dataUrl) {
            cachePreblurredBackdropAsset(nextUrl, built);
            applyPreblurred(built);
          } else {
            fallbackToRaw();
          }
        };
        loader.onerror = fallbackToRaw;
        loader.src = nextUrl;
      } catch (_) {
        fallbackToRaw();
      }
    };

    if (deferPalette && !isReducedMotion()) {
      p2BgDeferTimer = setTimeout(function () {
        p2BgDeferTimer = null;
        startBuild();
      }, 380);
    } else {
      startBuild();
    }
  }

  function syncMoreFxIndicator() {
    var btn = $('btnP2More');
    if (!btn) return;
    btn.classList.remove('has-active-fx');
  }

  function updateNpStatusBarContrast(img) {
    var phone = $('phone-p2');
    if (!phone) return;
    if (!img || img.hidden || !img.src) {
      phone.classList.remove('is-light-top');
      updateNpAdaptiveBackdrop(null);
      syncNativeBarsForMusic();
      return;
    }
    var run = function () {
      updateNpAdaptiveBackdrop(img);
    };
    if (img.complete && img.naturalWidth > 0) run();
    else img.addEventListener('load', run, { once: true });
  }

  var LRC_TS_GLOBAL_RE = /\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]/g;
  var LRC_OFFSET_RE = /\[offset:\s*([+-]?\d+)\s*\]/i;
  var LRC_META_LINE_RE = /^\[(?:ar|ti|al|au|by|length|re|ve|id|offset):/i;

  var _CYR_MAP = {
    'а':'a','б':'b','в':'v','г':'g','д':'d','е':'e','ё':'yo','ж':'zh','з':'z','и':'i','й':'y',
    'к':'k','л':'l','м':'m','н':'n','о':'o','п':'p','р':'r','с':'s','т':'t','у':'u','ф':'f',
    'х':'kh','ц':'ts','ч':'ch','ш':'sh','щ':'shch','ъ':'','ы':'y','ь':'','э':'e','ю':'yu','я':'ya',
    'я':'ya',
    'і':'i','ї':'yi','є':'ye','ґ':'g','ў':'u',
    'ђ':'dj','ј':'j','љ':'lj','њ':'nj','ћ':'c','џ':'dz','ѕ':'dz'
  };
  var _HG_L = ['g','kk','n','d','tt','r','m','b','pp','s','ss','','j','jj','ch','k','t','p','h'];
  var _HG_V = ['a','ae','ya','yae','eo','e','yeo','ye','o','wa','wae','oe','yo','u','wo','we','wi','yu','eu','ui','i'];
  var _HG_T = ['','k','k','ks','n','nj','nh','d','l','lg','lm','lb','ls','lt','lp','lh','m','b','bs','s','ss','ng','j','ch','k','t','p','h'];
  var _KANA_DIG = {
    'きゃ':'kya','きゅ':'kyu','きょ':'kyo','しゃ':'sha','しゅ':'shu','しょ':'sho','ちゃ':'cha','ちゅ':'chu','ちょ':'cho',
    'にゃ':'nya','にゅ':'nyu','にょ':'nyo','ひゃ':'hya','ひゅ':'hyu','ひょ':'hyo','みゃ':'mya','みゅ':'myu','みょ':'myo',
    'りゃ':'rya','りゅ':'ryu','りょ':'ryo','ぎゃ':'gya','ぎゅ':'gyu','ぎょ':'gyo','じゃ':'ja','じゅ':'ju','じょ':'jo',
    'びゃ':'bya','びゅ':'byu','びょ':'byo','ぴゃ':'pya','ぴゅ':'pyu','ぴょ':'pyo','ふぁ':'fa','ふぃ':'fi','ふぇ':'fe','ふぉ':'fo',
    'てぃ':'ti','でぃ':'di','うぃ':'wi','うぇ':'we','うぉ':'wo','ゔぁ':'va','ゔぃ':'vi','ゔぇ':'ve','ゔぉ':'vo'
  };
  var _KANA_MAP = {
    'あ':'a','い':'i','う':'u','え':'e','お':'o','か':'ka','き':'ki','く':'ku','け':'ke','こ':'ko',
    'さ':'sa','し':'shi','す':'su','せ':'se','そ':'so','た':'ta','ち':'chi','つ':'tsu','て':'te','と':'to',
    'な':'na','に':'ni','ぬ':'nu','ね':'ne','の':'no','は':'ha','ひ':'hi','ふ':'fu','へ':'he','ほ':'ho',
    'ま':'ma','み':'mi','む':'mu','め':'me','も':'mo','や':'ya','ゆ':'yu','よ':'yo',
    'ら':'ra','り':'ri','る':'ru','れ':'re','ろ':'ro','わ':'wa','を':'o','ん':'n',
    'が':'ga','ぎ':'gi','ぐ':'gu','げ':'ge','ご':'go','ざ':'za','じ':'ji','ず':'zu','ぜ':'ze','ぞ':'zo',
    'だ':'da','ぢ':'ji','づ':'zu','で':'de','ど':'do','ば':'ba','び':'bi','ぶ':'bu','べ':'be','ぼ':'bo',
    'ぱ':'pa','ぴ':'pi','ぷ':'pu','ぺ':'pe','ぽ':'po','ぁ':'a','ぃ':'i','ぅ':'u','ぇ':'e','ぉ':'o',
    'ゃ':'ya','ゅ':'yu','ょ':'yo','ー':'','ゔ':'vu'
  };

  function romanizeLyricLine(text) {
    var s = String(text || '');
    if (!s || /[\u3400-\u4DBF\u4E00-\u9FFF]/.test(s)) return '';
    if (!/[\u0400-\u04FF\uAC00-\uD7A3\u3040-\u30FF]/.test(s)) return '';
    var out = '';
    var hira = '';
    for (var hi = 0; hi < s.length; hi++) {
      var hc = s.charCodeAt(hi);
      if (hc >= 0x30A1 && hc <= 0x30F6) hira += String.fromCharCode(hc - 0x60);
      else hira += s[hi];
    }
    for (var i = 0; i < hira.length; i++) {
      var ch = hira[i];
      var code = ch.charCodeAt(0);
      if (code >= 0xAC00 && code <= 0xD7A3) {
        var idx = code - 0xAC00;
        var l = Math.floor(idx / 588);
        var v = Math.floor((idx % 588) / 28);
        var t = idx % 28;
        out += _HG_L[l] + _HG_V[v] + _HG_T[t];
      } else if ((ch === 'っ') && i + 1 < hira.length) {
        var nextRom = _KANA_DIG[hira.slice(i + 1, i + 3)] || _KANA_MAP[hira[i + 1]] || '';
        if (nextRom) out += nextRom[0];
      } else if (i + 1 < hira.length && _KANA_DIG[hira.slice(i, i + 2)]) {
        out += _KANA_DIG[hira.slice(i, i + 2)];
        i++;
      } else if (_KANA_MAP[ch] !== undefined) {
        out += _KANA_MAP[ch];
      } else {
        var low = ch.toLowerCase();
        if (_CYR_MAP[low] !== undefined) {
          var tr = _CYR_MAP[low];
          out += (ch !== low && tr) ? (tr[0].toUpperCase() + tr.slice(1)) : tr;
        } else {
          out += ch;
        }
      }
    }
    out = out.replace(/\s+/g, ' ').trim();
    return (out && out.toLowerCase() !== s.trim().toLowerCase()) ? out : '';
  }

  function getLineRomanText(st, lineIdx, lineText) {
    if (!lyricsRomanizeEnabled) return '';
    if (st && st.romanLines && st.romanLines[lineIdx]) return st.romanLines[lineIdx];
    return romanizeLyricLine(lineText);
  }

  function formatLyricDisplay(st, lineIdx, lineText) {
    var rom = getLineRomanText(st, lineIdx, lineText);
    if (!rom) return { main: lineText, sub: '' };
    if (lyricsRomanWithOriginal) return { main: lineText, sub: rom };
    return { main: rom, sub: '' };
  }

  function syncLyricsRomanizeUi() {
    var on = Boolean(lyricsRomanizeEnabled);
    var both = Boolean(lyricsRomanWithOriginal);
    var inlineOn = Boolean(lyricsInlineEnabled);
    setToggle('msToggleLyricsInline', inlineOn);
    setToggle('msLpToggleInline', inlineOn);
    setToggle('msToggleLyricsRoman', on);
    setToggle('msToggleLyricsRomanBoth', both);
    var bothRow = $('msLyricsRomanBothRow');
    if (bothRow) bothRow.hidden = !on;
    setToggle('msLpToggleRoman', on);
    setToggle('msLpToggleRomanBoth', both);
    var lpBothRow = $('msLpRomanBothRow');
    if (lpBothRow) lpBothRow.hidden = !on;
    var stageBtn = $('btnP2StageRom');
    if (stageBtn) {
      stageBtn.classList.toggle('is-on', on);
      stageBtn.setAttribute('aria-pressed', String(on));
    }
    var sheetBtn = $('btnLyricsSheetRom');
    if (sheetBtn) {
      sheetBtn.classList.toggle('is-accent', on);
      sheetBtn.setAttribute('aria-pressed', String(on));
    }
    var moreRomBadge = $('menuLyricsRomBadge');
    if (moreRomBadge) moreRomBadge.textContent = on ? (both ? 'Rom+Orig' : 'Rom Only') : 'Providers';
    var romStateBadge = $('menuRomStateBadge');
    if (romStateBadge) romStateBadge.textContent = on ? 'On' : 'Off';
    var moreBothRow = $('btnMoreToggleRomBoth');
    if (moreBothRow) moreBothRow.hidden = !on;
    var moreBothBadge = $('menuRomBothBadge');
    if (moreBothBadge) moreBothBadge.textContent = both ? 'On' : 'Off';
  }

  function rerenderLyricsViews() {
    var t = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
    lastP2LyricsTrioSig = '';
    if (t) {
      p2StageLastActiveIdx = -1;
      lyricsLastActiveLineIdx = -1;
      renderP2Lyrics(t, curDuration || t.duration);
      renderP2LyricsStage(t);
      if ($('msLyricsSheet') && !$('msLyricsSheet').hidden) renderFullLyrics();
    }
  }

  function toggleLyricsInline() {
    lyricsInlineEnabled = !lyricsInlineEnabled;
    try { localStorage.setItem(LOCAL_LYRICS_INLINE_KEY, lyricsInlineEnabled ? '1' : '0'); } catch (_) {}
    lastP2LyricsTrioSig = '';
    syncLyricsRomanizeUi();
    var t = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
    renderP2Lyrics(t, curDuration || (t ? t.duration : 0));
    if (curPhoneId === 'p2') syncP2BodyOverflow();
    msToast('Now Playing lyrics ' + (lyricsInlineEnabled ? 'on' : 'off'));
  }

  function toggleLyricsRomanize() {
    lyricsRomanizeEnabled = !lyricsRomanizeEnabled;
    try { localStorage.setItem(LOCAL_LYRICS_ROMAN_KEY, lyricsRomanizeEnabled ? '1' : '0'); } catch (_) {}
    syncLyricsRomanizeUi();
    rerenderLyricsViews();
    msToast('Romanization ' + (lyricsRomanizeEnabled ? 'on' : 'off'));
  }

  function toggleLyricsRomanWithOriginal() {
    lyricsRomanWithOriginal = !lyricsRomanWithOriginal;
    try { localStorage.setItem(LOCAL_LYRICS_ROMAN_BOTH_KEY, lyricsRomanWithOriginal ? '1' : '0'); } catch (_) {}
    syncLyricsRomanizeUi();
    rerenderLyricsViews();
    msToast(lyricsRomanWithOriginal ? 'Original + Romanization on' : 'Romanization only');
  }

  function parseLrcText(raw) {
    var txt = String(raw || '').trim();
    if (!txt) return { isSynced: false, lines: [], offsetMs: 0 };
    var offsetMs = 0;
    var offM = txt.match(LRC_OFFSET_RE);
    if (offM) offsetMs = parseInt(offM[1], 10) || 0;
    var synced = [];
    var plain = [];
    var rawLines = txt.split(/\r?\n/);
    for (var i = 0; i < rawLines.length; i++) {
      var line = rawLines[i].trim();
      if (!line) continue;
      LRC_TS_GLOBAL_RE.lastIndex = 0;
      var stamps = [];
      var m;
      while ((m = LRC_TS_GLOBAL_RE.exec(line)) !== null) {
        var mins = parseInt(m[1], 10) || 0;
        var secs = parseInt(m[2], 10) || 0;
        var fracRaw = m[3] || '0';
        var ms = fracRaw.length === 1 ? parseInt(fracRaw, 10) * 100 : (fracRaw.length === 2 ? parseInt(fracRaw, 10) * 10 : parseInt(fracRaw.slice(0, 3), 10));
        stamps.push((mins * 60 + secs) * 1000 + (ms || 0));
      }
      if (stamps.length) {
        LRC_TS_GLOBAL_RE.lastIndex = 0;
        var body = line.replace(LRC_TS_GLOBAL_RE, '').trim();
        if (!body) continue;
        for (var j = 0; j < stamps.length; j++) {
          synced.push({ timeMs: Math.max(0, stamps[j] + offsetMs), text: body });
        }
      } else if (!LRC_META_LINE_RE.test(line)) {
        plain.push({ timeMs: null, text: line });
      }
    }
    if (synced.length) {
      synced.sort(function (a, b) { return a.timeMs - b.timeMs; });
      return { isSynced: true, lines: synced, offsetMs: offsetMs };
    }
    return { isSynced: false, lines: plain, offsetMs: 0 };
  }

  function findActiveLyricIdx(parsed, curSec, extraOffsetMs) {
    if (!parsed || !parsed.isSynced || !parsed.lines.length) return -1;
    var targetMs = (Number(curSec) || 0) * 1000 - (Number(extraOffsetMs) || 0);
    var arr = parsed.lines;
    var lo = 0, hi = arr.length - 1, ans = 0;
    if (targetMs < arr[0].timeMs) return 0;
    while (lo <= hi) {
      var mid = (lo + hi) >> 1;
      if (arr[mid].timeMs <= targetMs) { ans = mid; lo = mid + 1; }
      else hi = mid - 1;
    }
    return ans;
  }

  function getTrackLyricsState(t) {
    if (!t) return null;
    if (lyricsStateByKey[t.key]) return lyricsStateByKey[t.key];
    if (t.rawLyrics) {
      var pLocal = parseLrcText(t.rawLyrics);
      if (pLocal.lines.length) {
        return {
          trackKey: t.key,
          loading: false,
          sourceType: 'embedded',
          activeProvider: 'embedded',
          isSynced: pLocal.isSynced,
          lyricsText: t.rawLyrics,
          parsed: pLocal,
          timingOffsetMs: 0,
          queryUsed: (t.artist && t.artist !== 'Unknown Artist' ? t.artist + ' ' : '') + (t.title || ''),
          providers: [{ id: 'embedded', name: 'Embedded / Manual', status: 'found', is_synced: pLocal.isSynced, is_current: true }]
        };
      }
    }
    return null;
  }

  function providerDisplayName(pid) {
    if (pid === 'embedded') return 'Embedded';
    if (pid === 'sidecar_lrc') return 'Local .lrc';
    for (var i = 0; i < LYRICS_PROVIDER_DEFS.length; i++) {
      if (LYRICS_PROVIDER_DEFS[i].id === pid) return LYRICS_PROVIDER_DEFS[i].name;
    }
    return pid || '';
  }

  function formatOffsetMs(ms) {
    var n = Math.round(Number(ms) || 0);
    if (n === 0) return '0 ms';
    return (n > 0 ? '+' : '') + n + ' ms';
  }

  function saveLocalLyricsCacheEntry(key, state) {
    if (!key || !state || state.loading) return;
    try {
      var raw = localStorage.getItem(LOCAL_LYRICS_CACHE_KEY);
      var map = raw ? JSON.parse(raw) : {};
      if (!map || typeof map !== 'object') map = {};
      map[key] = {
        sourceType: state.sourceType,
        activeProvider: state.activeProvider,
        isSynced: state.isSynced,
        lyricsText: String(state.lyricsText || '').slice(0, 32000),
        romanText: String(state.romanText || '').slice(0, 32000),
        timingOffsetMs: state.timingOffsetMs || 0,
        queryUsed: state.queryUsed || '',
        providers: Array.isArray(state.providers) ? state.providers : [],
        savedAt: Date.now()
      };
      var keys = Object.keys(map);
      if (keys.length > 80) {
        keys.sort(function (a, b) { return (map[a].savedAt || 0) - (map[b].savedAt || 0); });
        keys.slice(0, keys.length - 80).forEach(function (k) { delete map[k]; });
      }
      localStorage.setItem(LOCAL_LYRICS_CACHE_KEY, JSON.stringify(map));
    } catch (_) {}
  }

  function alignRomanLines(parsed, romanRaw) {
    if (!parsed || !parsed.lines.length || !romanRaw) return [];
    var rParsed = parseLrcText(romanRaw);
    if (!rParsed.lines.length) return [];
    var out = new Array(parsed.lines.length);
    if (parsed.isSynced && rParsed.isSynced) {
      var rMap = Object.create(null);
      for (var ri = 0; ri < rParsed.lines.length; ri++) {
        var bucket = Math.round(rParsed.lines[ri].timeMs / 500);
        rMap[bucket] = rParsed.lines[ri].text;
      }
      for (var i = 0; i < parsed.lines.length; i++) {
        var b = Math.round(parsed.lines[i].timeMs / 500);
        out[i] = rMap[b] || rMap[b - 1] || rMap[b + 1] || '';
      }
      return out;
    }
    for (var j = 0; j < Math.min(parsed.lines.length, rParsed.lines.length); j++) {
      out[j] = rParsed.lines[j].text;
    }
    return out;
  }

  function applyLyricsApiPayload(t, data) {
    if (!t || !data) return null;
    var text = String(data.lyrics_text || '').trim();
    var romanText = String(data.roman_text || '').trim();
    var parsed = parseLrcText(text);
    var st = {
      trackKey: t.key,
      loading: false,
      sourceType: String(data.source_type || 'none'),
      activeProvider: String(data.active_provider || ''),
      isSynced: Boolean(data.is_synced && parsed.isSynced),
      lyricsText: text,
      romanText: romanText,
      romanLines: alignRomanLines(parsed, romanText),
      parsed: parsed,
      timingOffsetMs: Number(data.timing_offset_ms) || 0,
      queryUsed: String(data.query_used || ((t.artist ? t.artist + ' ' : '') + (t.title || ''))),
      providers: Array.isArray(data.providers) ? data.providers : []
    };
    lyricsStateByKey[t.key] = st;
    if (text) {
      t.lyrics = parsed.lines.map(function (ln) { return ln.text; });
    } else {
      t.lyrics = [];
    }
    saveLocalLyricsCacheEntry(t.key, st);
    return st;
  }

  function syncLyricsSettingsUi() {
    setToggle('msToggleLyricsAutoFetch', Boolean(lyricsConfig.auto_fetch));
    setToggle('msToggleLyricsSaveLrc', Boolean(lyricsConfig.save_lrc_sidecar));
    var gBadge = $('msLyricsGeniusBadge');
    if (gBadge) gBadge.textContent = lyricsConfig.has_genius_token ? 'Configured' : 'Not Set';
    var clrBtn = $('btnClearGeniusToken');
    if (clrBtn) clrBtn.hidden = !lyricsConfig.has_genius_token;
    var box = $('msLyricsSettingsProviders');
    if (!box) return;
    var en = Array.isArray(lyricsConfig.enabled_providers) ? lyricsConfig.enabled_providers : [];
    box.innerHTML = LYRICS_PROVIDER_DEFS.map(function (p) {
      var on = en.indexOf(p.id) !== -1;
      return '<button type="button" class="ms-lp-chip' + (on ? ' is-on' : '') + '" data-lyrics-cfg-prov="' + escapeHtml(p.id) + '" aria-pressed="' + String(on) + '">' + escapeHtml(p.name) + '</button>';
    }).join('');
  }

  async function loadLyricsConfig() {
    if (typeof authFetch !== 'function' || typeof backendOrigin === 'undefined' || !backendOrigin) return;
    try {
      var res = await authFetch(backendOrigin + '/api/v1/lyrics/config');
      if (res && res.ok) {
        var data = await res.json().catch(function () { return null; });
        if (data && data.status === 'ok') {
          lyricsConfig.auto_fetch = Boolean(data.auto_fetch);
          lyricsConfig.save_lrc_sidecar = Boolean(data.save_lrc_sidecar);
          lyricsConfig.enabled_providers = Array.isArray(data.enabled_providers) ? data.enabled_providers : lyricsConfig.enabled_providers;
          lyricsConfig.has_genius_token = Boolean(data.has_genius_token);
          lyricsConfig.loaded = true;
          syncLyricsSettingsUi();
        }
      }
    } catch (_) {}
  }

  async function saveLyricsConfigPatch(patch) {
    if (typeof authFetch !== 'function' || typeof backendOrigin === 'undefined' || !backendOrigin) return;
    try {
      var res = await authFetch(backendOrigin + '/api/v1/lyrics/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch || {})
      });
      if (res && res.ok) {
        var data = await res.json().catch(function () { return null; });
        if (data && data.status === 'ok') {
          lyricsConfig.auto_fetch = Boolean(data.auto_fetch);
          lyricsConfig.save_lrc_sidecar = Boolean(data.save_lrc_sidecar);
          lyricsConfig.enabled_providers = Array.isArray(data.enabled_providers) ? data.enabled_providers : lyricsConfig.enabled_providers;
          lyricsConfig.has_genius_token = Boolean(data.has_genius_token);
          syncLyricsSettingsUi();
        }
      }
    } catch (_) {}
  }

  async function fetchLyricsForTrack(t, opts) {
    if (!t || !t.key) return null;
    opts = opts || {};
    var force = Boolean(opts.force);
    var customQuery = String(opts.query || '').trim();
    if (!force && !customQuery && lyricsStateByKey[t.key] && !lyricsStateByKey[t.key].loading) {
      return lyricsStateByKey[t.key];
    }
    if (!force && !customQuery) {
      try {
        var rawCache = localStorage.getItem(LOCAL_LYRICS_CACHE_KEY);
        var lMap = rawCache ? JSON.parse(rawCache) : null;
        var hit = (lMap && lMap[t.key]) ? lMap[t.key] : null;
        if (hit && hit.lyricsText && (Date.now() - (hit.savedAt || 0)) < 30 * 24 * 3600 * 1000) {
          var pHit = parseLrcText(hit.lyricsText);
          lyricsStateByKey[t.key] = {
            trackKey: t.key, loading: false, sourceType: hit.sourceType || 'cache',
            activeProvider: hit.activeProvider || '', isSynced: Boolean(hit.isSynced && pHit.isSynced),
            lyricsText: hit.lyricsText, romanText: hit.romanText || '', romanLines: alignRomanLines(pHit, hit.romanText || ''),
            parsed: pHit, timingOffsetMs: hit.timingOffsetMs || 0,
            queryUsed: hit.queryUsed || '', providers: hit.providers || []
          };
          t.lyrics = pHit.lines.map(function (ln) { return ln.text; });
          if (curIdx >= 0 && TRACKS[curIdx] && TRACKS[curIdx].key === t.key) {
            renderP2Lyrics(t, curDuration || t.duration);
            if ($('msLyricsSheet') && !$('msLyricsSheet').hidden) renderFullLyrics();
          }
          var _needsUpgradeSync = Boolean(lyricsConfig.auto_fetch) && hit.sourceType === 'embedded' && !hit.isSynced;
          var _needsRomanRefresh = lyricsRomanizeEnabled && !hit.romanText &&
            /[\u0370-\u03FF\u0400-\u052F\u0590-\u06FF\u0900-\u0E7F\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7A3]/.test(hit.lyricsText || '');
          if (!opts.refreshBackground && !_needsRomanRefresh && !_needsUpgradeSync) return lyricsStateByKey[t.key];
        }
      } catch (_) {}
    }
    if (lyricsInFlightByKey[t.key] && !force && !customQuery) return lyricsInFlightByKey[t.key];
    if (typeof authFetch !== 'function' || typeof backendOrigin === 'undefined' || !backendOrigin) return null;

    lyricsStateByKey[t.key] = Object.assign({}, lyricsStateByKey[t.key] || {}, {
      trackKey: t.key,
      loading: true,
      queryUsed: customQuery || ((lyricsStateByKey[t.key] && lyricsStateByKey[t.key].queryUsed) || ((t.artist ? t.artist + ' ' : '') + (t.title || '')))
    });
    if (curIdx >= 0 && TRACKS[curIdx] && TRACKS[curIdx].key === t.key) {
      if ($('msLyricsSheet') && !$('msLyricsSheet').hidden) renderFullLyrics();
      if ($('msLyricsProvidersSheet') && !$('msLyricsProvidersSheet').hidden) renderLyricsProvidersSheet();
    }

    var p = (async function () {
      try {
        var res = await authFetch(backendOrigin + '/api/v1/lyrics/lookup', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            track_key: t.key,
            path: t.source === 'server' ? t.path : '',
            title: t.title || '',
            artist: t.metaArtist || t.artist || '',
            album: t.metaAlbum || '',
            duration: Number(t.duration) || 0,
            query: customQuery,
            force: force
          })
        });
        if (!res || !res.ok) throw new Error('lookup failed');
        var data = await res.json().catch(function () { return null; });
        if (data && data.status === 'ok') {
          var st = applyLyricsApiPayload(t, data);
          if (curIdx >= 0 && TRACKS[curIdx] && TRACKS[curIdx].key === t.key) {
            lyricsLastActiveLineIdx = -1;
            renderP2Lyrics(t, curDuration || t.duration);
            if ($('msLyricsSheet') && !$('msLyricsSheet').hidden) renderFullLyrics();
            if ($('msLyricsProvidersSheet') && !$('msLyricsProvidersSheet').hidden) renderLyricsProvidersSheet();
          }
          return st;
        }
      } catch (_) {
        if (lyricsStateByKey[t.key]) lyricsStateByKey[t.key].loading = false;
      } finally {
        delete lyricsInFlightByKey[t.key];
      }
      if (curIdx >= 0 && TRACKS[curIdx] && TRACKS[curIdx].key === t.key) {
        if (p2LyricsMode) renderP2LyricsStage(t);
        if ($('msLyricsSheet') && !$('msLyricsSheet').hidden) renderFullLyrics();
        if ($('msLyricsProvidersSheet') && !$('msLyricsProvidersSheet').hidden) renderLyricsProvidersSheet();
      }
      return lyricsStateByKey[t.key] || null;
    })();
    lyricsInFlightByKey[t.key] = p;
    return p;
  }

  async function selectLyricsProviderForTrack(t, providerId) {
    if (!t || !providerId) return;
    if (typeof authFetch !== 'function' || typeof backendOrigin === 'undefined' || !backendOrigin) return;
    try {
      var res = await authFetch(backendOrigin + '/api/v1/lyrics/select', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          track_key: t.key,
          path: t.source === 'server' ? t.path : '',
          provider: providerId
        })
      });
      if (!res || !res.ok) {
        msToast('Could not switch lyrics provider');
        return;
      }
      var data = await res.json().catch(function () { return null; });
      if (data && data.status === 'ok') {
        applyLyricsApiPayload(t, data);
        lyricsLastActiveLineIdx = -1;
        renderP2Lyrics(t, curDuration || t.duration);
        renderLyricsProvidersSheet();
        if ($('msLyricsSheet') && !$('msLyricsSheet').hidden) renderFullLyrics();
        msToast('Switched to ' + providerDisplayName(providerId));
      }
    } catch (_) {
      msToast('Could not switch lyrics provider');
    }
  }

  function adjustActiveLyricsTiming(deltaMs, isReset) {
    var t = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
    if (!t) return;
    var st = getTrackLyricsState(t) || { trackKey: t.key, timingOffsetMs: 0, providers: [], parsed: { isSynced: false, lines: [] } };
    var next = isReset ? 0 : Math.max(-5000, Math.min(5000, (Number(st.timingOffsetMs) || 0) + deltaMs));
    st.timingOffsetMs = next;
    lyricsStateByKey[t.key] = st;
    saveLocalLyricsCacheEntry(t.key, st);
    lyricsLastActiveLineIdx = -1;
    var valEl = $('msLyricsTimingVal');
    if (valEl) valEl.textContent = formatOffsetMs(next);
    var btnVal = $('btnLyricsTimingVal');
    if (btnVal) btnVal.textContent = next === 0 ? 'Timing' : formatOffsetMs(next);
    renderP2Lyrics(t, curDuration || t.duration);
    updateActiveFullLyricLine();
    if (typeof authFetch === 'function' && typeof backendOrigin !== 'undefined' && backendOrigin) {
      authFetch(backendOrigin + '/api/v1/lyrics/timing', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ track_key: t.key, offset_ms: next })
      }).catch(function () {});
    }
  }

  function renderP2LyricsStage(t) {
    var box = $('p2LyricsStageScroll');
    if (!box) return;
    var st = getTrackLyricsState(t);
    if (!t) {
      box.innerHTML = '';
      p2StageLastActiveIdx = -1;
      return;
    }
    if (st && st.loading) {
      box.innerHTML = '<div class="ms-lyrics-skel" style="width:76%;margin-top:24px;"><i></i><i></i><i></i><i></i><i></i><i></i></div>';
      p2StageLastActiveIdx = -1;
      return;
    }
    var parsed = (st && st.parsed && st.parsed.lines.length) ? st.parsed : null;
    if (!parsed) {
      box.innerHTML = '<div style="margin-top:42px;display:flex;flex-direction:column;align-items:center;gap:12px;">' +
        '<span style="font-size:16px;font-weight:700;opacity:0.78;">No lyrics found</span>' +
        '<button type="button" class="p2-ls-pill is-on" data-open-ms="msLyricsProvidersSheet">Search Providers</button>' +
      '</div>';
      p2StageLastActiveIdx = -1;
      return;
    }
    var active = parsed.isSynced ? findActiveLyricIdx(parsed, curTime, st.timingOffsetMs || 0) : -1;
    p2StageLastActiveIdx = active;
    box.innerHTML = parsed.lines.map(function (ln, i) {
      var disp = formatLyricDisplay(st, i, ln.text);
      var romHtml = disp.sub ? ('<span class="p2-ls-rom">' + escapeHtml(disp.sub) + '</span>') : '';
      if (!parsed.isSynced) {
        return '<div class="p2-ls-line is-plain"><span class="p2-ls-txt">' + escapeHtml(disp.main) + '</span>' + romHtml + '</div>';
      }
      var sec = Math.max(0, (ln.timeMs + (st.timingOffsetMs || 0)) / 1000);
      return '<button type="button" class="p2-ls-line' + (i === active ? ' is-active' : '') + '" data-seek-sec="' + sec.toFixed(2) + '"><span class="p2-ls-txt">' + escapeHtml(disp.main) + '</span>' + romHtml + '</button>';
    }).join('');
    if (active >= 0) {
      requestAnimationFrame(function () {
        var el = box.querySelectorAll('.p2-ls-line')[active];
        if (el) {
          try { box.scrollTop = Math.max(0, el.offsetTop - box.clientHeight * 0.36); } catch (_) {}
        }
      });
    }
  }

  function updateActiveP2StageLine() {
    if (!p2LyricsMode) return;
    var box = $('p2LyricsStageScroll');
    if (!box) return;
    var t = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
    var st = getTrackLyricsState(t);
    if (!st || !st.parsed || !st.parsed.isSynced || !st.parsed.lines.length) return;
    var active = findActiveLyricIdx(st.parsed, curTime, st.timingOffsetMs || 0);
    if (active === p2StageLastActiveIdx) return;
    p2StageLastActiveIdx = active;
    var items = box.querySelectorAll('.p2-ls-line');
    for (var i = 0; i < items.length; i++) {
      var isAct = i === active;
      items[i].classList.toggle('is-active', isAct);
      if (isAct && Date.now() > p2StageManualScrollUntil) {
        try {
          var targetTop = items[i].offsetTop - box.clientHeight * 0.36;
          box.scrollTo({ top: Math.max(0, targetTop), behavior: isReducedMotion() ? 'auto' : 'smooth' });
        } catch (_) {}
      }
    }
  }

  function setP2LyricsMode(on) {
    p2LyricsMode = Boolean(on);
    var p2El = $('phone-p2');
    if (p2El) p2El.classList.toggle('is-lyrics-mode', p2LyricsMode);
    var toggleBtn = $('btnP2ToggleLyrics');
    if (toggleBtn) toggleBtn.classList.toggle('is-active', p2LyricsMode);
    var t = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
    if (p2LyricsMode) {
      cancelP2SwingSlotAnims();
      if (t) {
        if (!lyricsStateByKey[t.key]) fetchLyricsForTrack(t, {});
        p2StageLastActiveIdx = -1;
        renderP2LyricsStage(t);
      }
    }
    lastP2LyricsTrioSig = '';
    renderP2Lyrics(t, curDuration || (t ? t.duration : 0));
    if (curPhoneId === 'p2') syncP2BodyOverflow();
  }

  function updateActiveFullLyricLine() {
    updateActiveP2StageLine();
    var box = $('msLyricsScroll');
    var sheetEl = $('msLyricsSheet');
    if (!box || !sheetEl || sheetEl.hidden) return;
    var t = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
    var st = getTrackLyricsState(t);
    if (!st || !st.parsed || !st.parsed.isSynced || !st.parsed.lines.length) return;
    var active = findActiveLyricIdx(st.parsed, curTime, st.timingOffsetMs || 0);
    if (active === lyricsLastActiveLineIdx) return;
    lyricsLastActiveLineIdx = active;
    var items = box.querySelectorAll('.ms-lyric-item');
    for (var i = 0; i < items.length; i++) {
      var isAct = i === active;
      items[i].classList.toggle('is-active', isAct);
      if (isAct && Date.now() > lyricsManualScrollUntil) {
        try {
          var targetTop = items[i].offsetTop - box.clientHeight / 2 + items[i].offsetHeight / 2;
          box.scrollTo({ top: Math.max(0, targetTop), behavior: isReducedMotion() ? 'auto' : 'smooth' });
        } catch (_) {}
      }
    }
  }

  function renderP2Lyrics(t, dur) {
    var lyrBox = $('p2Lyrics');
    var toggleBtn = $('btnP2ToggleLyrics');
    var st = getTrackLyricsState(t);
    var parsed = (st && st.parsed && st.parsed.lines.length) ? st.parsed : null;
    var hasLyrics = Boolean(parsed && parsed.lines.length);
    if (lyrBox) {
      if (!t || !hasLyrics || !lyricsInlineEnabled || p2LyricsMode || !lyricsVisible) {
        var emptySig = 'hidden|' + (t ? t.key : '') + '|' + (hasLyrics ? '1' : '0') + '|' + (lyricsInlineEnabled ? '1' : '0') + '|' + (p2LyricsMode ? '1' : '0') + '|' + (lyricsVisible ? '1' : '0');
        if (emptySig !== lastP2LyricsTrioSig) {
          lastP2LyricsTrioSig = emptySig;
          lyrBox.hidden = true;
          lyrBox.classList.add('is-empty');
          lyrBox.classList.remove('is-two-line');
          lyrBox.style.visibility = '';
          lyrBox.style.opacity = '';
          lyrBox.innerHTML = '';
        }
      } else if (isOverlayOpen) {
        var arr = parsed.lines;
        var len = arr.length;
        var safeDur = Math.max(1, Number(dur) || Number(t.duration) || 1);
        var offMs = st.timingOffsetMs || 0;
        var active = parsed.isSynced
          ? findActiveLyricIdx(parsed, curTime, offMs)
          : Math.max(0, Math.min(len - 1, Math.floor((curTime / safeDur) * len)));
        var curText = (active >= 0 && active < len) ? String(arr[active].text || '') : '';
        var disp = formatLyricDisplay(st, active, curText);
        var mainTxt = String(disp && disp.main !== undefined ? disp.main : curText);
        var subTxt = String(disp && disp.sub ? disp.sub : '');
        var hasSub = Boolean(subTxt);
        var linesSig = 'inline|' + t.key + '|' + active + '|' + len + '|' + (parsed.isSynced ? '1' : '0') + '|' + offMs + '|' + (lyricsInlineEnabled ? '1' : '0') + '|' + (lyricsRomanizeEnabled ? '1' : '0') + '|' + (lyricsRomanWithOriginal ? '1' : '0') + '|' + mainTxt + '|' + subTxt;
        if (linesSig !== lastP2LyricsTrioSig) {
          lastP2LyricsTrioSig = linesSig;
          lyrBox.hidden = false;
          lyrBox.classList.remove('is-empty');
          lyrBox.classList.toggle('is-two-line', hasSub);
          lyrBox.style.visibility = '';
          lyrBox.style.opacity = '';
          var innerHtml = '<span class="lyric-trio active">' + escapeHtml(mainTxt) + '</span>' +
            (hasSub ? '<span class="lyric-trio sub">' + escapeHtml(subTxt) + '</span>' : '');
          if (parsed.isSynced && arr[active] && arr[active].timeMs !== null) {
            var sec = Math.max(0, (arr[active].timeMs + offMs) / 1000);
            lyrBox.innerHTML = '<button type="button" class="p2-lyric-inline" data-seek-sec="' + sec.toFixed(2) + '">' + innerHtml + '</button>';
          } else {
            lyrBox.innerHTML = '<div class="p2-lyric-inline is-plain">' + innerHtml + '</div>';
          }
        }
      }
    }
    if (toggleBtn) {
      toggleBtn.style.color = '';
      toggleBtn.classList.remove('is-unavailable');
      toggleBtn.classList.toggle('is-active', p2LyricsMode);
    }
    var stageEl = $('p2LyricsStageScroll');
    if (p2LyricsMode && stageEl && (!stageEl.children.length || (st && st.loading) || p2StageLastActiveIdx === -1)) {
      renderP2LyricsStage(t);
    }
    if (isOverlayOpen) {
      updateActiveFullLyricLine();
    }
  }

  function cancelMiniDismiss(clearInline) {
    if (miniDismissTimer) {
      clearTimeout(miniDismissTimer);
      miniDismissTimer = null;
    }
    miniDismissTrackIdx = -1;
    miniDismissTrackKey = '';
    var bar = $('p1MiniBar');
    if (bar) {
      bar.classList.remove('is-dismissing');
      if (clearInline !== false) {
        bar.style.transform = '';
        bar.style.opacity = '';
      }
    }
  }

  function setMiniProgressPct(pct) {
    var clamped = Math.max(0, Math.min(100, Number(pct) || 0));
    var scaleStr = (clamped / 100).toFixed(4);
    if (scaleStr === lastMiniProgScaleStr) return;
    var el = $('p1MiniProgressFill');
    if (!el) return;
    lastMiniProgScaleStr = scaleStr;
    el.style.transform = 'scaleX(' + scaleStr + ')';
  }

  function updateP2SeekUi(dur, displayTime, pct) {
    var range = $('p2SeekRange');
    if (range) {
      var maxStr = String(Math.max(1, Math.floor(dur)));
      if (maxStr !== lastP2SeekMaxStr) {
        lastP2SeekMaxStr = maxStr;
        range.max = maxStr;
      }
      if (!isSeeking) {
        var valStr = String(Math.floor(displayTime));
        if (valStr !== lastP2SeekValStr) {
          lastP2SeekValStr = valStr;
          range.value = valStr;
        }
      }
      var pctStr = pct.toFixed(1) + '%';
      if (pctStr !== lastP2SeekPctStr) {
        lastP2SeekPctStr = pctStr;
        range.style.setProperty('--pct', pctStr);
      }
    }
    var elapText = fmt(displayTime);
    if (elapText !== lastP2ElapsedText) {
      lastP2ElapsedText = elapText;
      if ($('p2Elapsed')) $('p2Elapsed').textContent = elapText;
    }
    var remText = '-' + fmt(Math.max(0, dur - displayTime));
    if (remText !== lastP2RemainText) {
      lastP2RemainText = remText;
      if ($('p2Remain')) $('p2Remain').textContent = remText;
    }
  }

  function syncPlaybackProgressTick() {
    var t = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
    if (!t) return;
    var dur = Number(t.duration) || curDuration || 0;
    var displayTime = isSeeking ? seekPreviewVal : curTime;
    var pct = dur > 0 ? Math.min(100, (displayTime / dur) * 100) : 0;
    if (isOverlayOpen && !document.hidden) {
      if (curPhoneId === 'p2') {
        updateP2SeekUi(dur, displayTime, pct);
        renderP2Lyrics(t, dur);
      } else {
        setMiniProgressPct(pct);
        var lyricsSheetEl = $('msLyricsSheet');
        if (lyricsSheetEl && !lyricsSheetEl.hidden) {
          updateActiveFullLyricLine();
        }
      }
    }
    syncMediaSession(false);
  }

  function syncNowPlaying() {
    var t = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
    var p2Title = $('p2Title');
    var p2Artist = $('p2Artist');
    var p2HdrSub = $('p2HdrSub');
    var p2MetaSub = $('p2MetaSub');
    var p2PlayBtn = $('btnP2Play');
    var p2RepeatBtn = $('btnP2Repeat');
    var p2RepeatSvg = $('p2RepeatSvg');
    var p1MiniTitle = $('p1MiniTitle');
    var p1MiniArtist = $('p1MiniArtist');
    var p1MiniSvg = $('p1MiniPlaySvg');
    var p1MiniArtBox = $('p1MiniArtBox');
    var p1MiniFallback = p1MiniArtBox ? p1MiniArtBox.querySelector('.mp-mini-fallback-ico') : null;

    var p1MiniBar = $('p1MiniBar');
    var p1Phone = $('phone-p1');
    var p3Phone = $('phone-p3');
    if (p1MiniBar && t && (miniDismissTimer || p1MiniBar.classList.contains('is-dismissing'))) {
      var curDismissKey = String(t.key || '');
      var isSameDismissTrack = Boolean(miniDismissTimer) && curIdx === miniDismissTrackIdx && curDismissKey === miniDismissTrackKey;
      if (!isSameDismissTrack) {
        cancelMiniDismiss(true);
      }
    }
    var wasMiniHidden = p1MiniBar ? p1MiniBar.hidden : true;
    if (p1MiniBar) p1MiniBar.hidden = !t;
    if (p1Phone) p1Phone.classList.toggle('has-mini-bar', Boolean(t));
    if (p3Phone) p3Phone.classList.toggle('has-mini-bar', Boolean(t));
    if (p1MiniBar && t && wasMiniHidden && !isReducedMotion()) {
      p1MiniBar.classList.remove('is-entering');
      void p1MiniBar.offsetWidth;
      p1MiniBar.classList.add('is-entering');
      setTimeout(function () { p1MiniBar.classList.remove('is-entering'); }, 300);
    }

    if (p2RepeatBtn) {
      p2RepeatBtn.style.color = '';
      p2RepeatBtn.classList.toggle('is-active', repeatIdx > 0);
      var mode = repeatModes[repeatIdx] || 'Off';
      p2RepeatBtn.setAttribute('aria-label', 'Repeat mode: ' + mode.toLowerCase());
      p2RepeatBtn.setAttribute('title', 'Repeat: ' + mode);
    }
    if (p2RepeatSvg) {
      var repKey = repeatIdx === 2 ? 'one' : 'all';
      if (repKey !== lastP2RepeatSvgKey) {
        lastP2RepeatSvgKey = repKey;
        p2RepeatSvg.innerHTML = repeatIdx === 2 ? REPEAT_ONE_SVG : REPEAT_SVG;
      }
    }
    syncMoreFxIndicator();
    syncP2CastButtonState();
    syncRoomControlLocks();

    if (!t) {
      lastRenderedP2Key = '';
      lastP2LyricsTrioSig = '';
      if (p2Title) {
        p2Title.textContent = 'No track selected';
        p2Title.removeAttribute('title');
      }
      resetP2TitleMarquee();
      if (p2Artist) p2Artist.textContent = 'Select audio from Server or Phone';
      if (p2HdrSub) p2HdrSub.textContent = '';
      if (p2MetaSub) p2MetaSub.textContent = '';
      if (p1MiniTitle) p1MiniTitle.textContent = 'No track selected';
      if (p1MiniArtist) p1MiniArtist.textContent = 'Tap a song to play';
      if (p1MiniSvg && lastP1MiniSvgKey !== 'play') {
        lastP1MiniSvgKey = 'play';
        p1MiniSvg.innerHTML = PLAY_SVG;
      }
      setImgWithFallback($('p1MiniImg'), p1MiniFallback, '', '');
      setP2BackdropCrossfade(null, false);
      setImgWithFallback($('p2ArtCardImg'), $('p2ArtCardFallback'), '', '');
      setImgWithFallback($('p2ArtUnderImg'), $('p2ArtUnderFallback'), '', '');
      clearP2SwingTransient(false);
      if (p2PlayBtn) p2PlayBtn.classList.remove('is-buffering');
      var p2PlayEmpty = $('p2PlaySvg');
      if (p2PlayEmpty && lastP2PlaySvgKey !== 'play-def') {
        lastP2PlaySvgKey = 'play-def';
        p2PlayEmpty.innerHTML = PLAY_SVG;
      }
      var p3PlayEmpty = $('p3PlaySvg');
      if (p3PlayEmpty && lastP3PlaySvgKey !== 'play') {
        lastP3PlaySvgKey = 'play';
        p3PlayEmpty.innerHTML = '<polygon points="6,4 18,12 6,20"/><rect x="18" y="4" width="2.4" height="16" rx="1"/>';
      }
      var rangeEmpty = $('p2SeekRange');
      if (rangeEmpty) {
        rangeEmpty.max = '100';
        rangeEmpty.value = '0';
        rangeEmpty.style.setProperty('--pct', '0%');
        lastP2SeekMaxStr = '100';
        lastP2SeekValStr = '0';
        lastP2SeekPctStr = '0%';
      }
      lastP2ElapsedText = '0:00';
      lastP2RemainText = '-0:00';
      if ($('p2Elapsed')) $('p2Elapsed').textContent = '0:00';
      if ($('p2Remain')) $('p2Remain').textContent = '-0:00';
      setMiniProgressPct(0);
      var hSvgEmpty = $('btnP2Heart') ? $('btnP2Heart').querySelector('svg') : null;
      if (hSvgEmpty) {
        hSvgEmpty.setAttribute('fill', 'none');
        hSvgEmpty.setAttribute('stroke', 'currentColor');
      }
      renderP2Lyrics(null, 0);
      updateNpStatusBarContrast(null);
      syncMediaSession(true);
      return;
    }

    if (p2Title) {
      p2Title.textContent = t.title;
      p2Title.setAttribute('title', t.title);
    }
    scheduleP2TitleMarquee(t.key !== lastRenderedP2Key);
    if (p2Artist) p2Artist.textContent = t.artist;
    if (p2HdrSub) {
      var hdrCtx = '';
      if (remoteDeviceId !== 'phone') {
        var remHdr = syncOwnDevices.find(function (d) { return d.device_id === remoteDeviceId; });
        hdrCtx = 'Playing on ' + (remHdr && remHdr.device_name ? remHdr.device_name : 'Remote Device');
      } else if (syncRoom && syncRoom.code && syncAutoplayBlocked) hdrCtx = 'Tap Play to resume audio';
      else if (launchedFromFileManager && t.folder) hdrCtx = t.folder;
      else if (activeCuratedId && curatedCards[activeCuratedId]) hdrCtx = curatedCards[activeCuratedId].title;
      else if (activeQueueContext && activeQueueContext.title) hdrCtx = activeQueueContext.title;
      else hdrCtx = t.source === 'phone' ? 'Phone Library' : 'Server Library';
      p2HdrSub.textContent = hdrCtx;
    }
    if (p2MetaSub) {
      var metaParts = [t.source === 'phone' ? 'Phone' : 'Server'];
      if (t.format) metaParts.push(t.format);
      var metaPool = getPlaybackPool();
      var metaPos = metaPool.indexOf(curIdx);
      if (metaPool.length > 0 && metaPos >= 0) metaParts.push((metaPos + 1) + ' / ' + metaPool.length);
      p2MetaSub.textContent = metaParts.join(' \u00B7 ');
    }
    if (p1MiniTitle) p1MiniTitle.textContent = t.title;
    if (p1MiniArtist) p1MiniArtist.textContent = t.artist;
    if (p1MiniSvg) {
      var miniKey = isPlaying ? 'pause' : 'play';
      if (miniKey !== lastP1MiniSvgKey) {
        lastP1MiniSvgKey = miniKey;
        p1MiniSvg.innerHTML = isPlaying ? PAUSE_SVG : PLAY_SVG;
      }
    }

    var suppressP2CardMeta = (t.key !== lastRenderedP2Key) ? p2SwingSuppressSyncAnim : false;
    setImgWithFallback($('p1MiniImg'), p1MiniFallback, getActiveCoverUrl(t), t.title);
    setP2BackdropCrossfade(t, Boolean(suppressP2CardMeta));
    applyP2SlotArt($('p2ArtCardImg'), $('p2ArtCardFallback'), t);

    var p2ArtCircle = $('p2ArtCircle');
    var p2ArtCard = $('p2ArtCard');
    var p2ArtUnderCard = $('p2ArtUnderCard');
    if (p2ArtCircle) p2ArtCircle.classList.toggle('is-paused', !isPlaying);
    if (p2ArtCard) p2ArtCard.classList.toggle('is-paused', !isPlaying);
    if (p2ArtUnderCard) p2ArtUnderCard.classList.toggle('is-paused', !isPlaying);
    if (t.key !== lastRenderedP2Key) {
      p2StageLastActiveIdx = -1;
      if (lyricsConfig.auto_fetch || p2LyricsMode || isOverlayOpen) {
        fetchLyricsForTrack(t, {});
      }
      if (p2LyricsMode) {
        suppressP2CardMeta = true;
        renderP2LyricsStage(t);
      }
      p2SwingSuppressSyncAnim = false;
      if (lastRenderedP2Key !== '' && !isReducedMotion()) {
        if (p2TrackAnimTimer) {
          clearTimeout(p2TrackAnimTimer);
          p2TrackAnimTimer = null;
        }
        var metaEl = overlayEl ? overlayEl.querySelector('#phone-p2 .p2-meta') : null;
        if (!suppressP2CardMeta && metaEl) {
          metaEl.classList.remove('is-track-entering');
          void metaEl.offsetWidth;
          metaEl.classList.add('is-track-entering');
        }
        if (p2ArtCircle) p2ArtCircle.classList.remove('is-art-entering');
        if (!suppressP2CardMeta && !p2LyricsMode && p2ArtCard) {
          p2ArtCard.classList.remove('is-art-entering');
          void p2ArtCard.offsetWidth;
          p2ArtCard.classList.add('is-art-entering');
        }
        if (!suppressP2CardMeta) {
          p2TrackAnimTimer = setTimeout(function () {
            p2TrackAnimTimer = null;
            if (metaEl) metaEl.classList.remove('is-track-entering');
            if (p2ArtCard) p2ArtCard.classList.remove('is-art-entering');
          }, 320);
        }
      }
      lastRenderedP2Key = t.key;
      if (p2PreloadDeferTimer) {
        clearTimeout(p2PreloadDeferTimer);
        p2PreloadDeferTimer = null;
      }
      if (suppressP2CardMeta && !isReducedMotion()) {
        p2PreloadDeferTimer = setTimeout(function () {
          p2PreloadDeferTimer = null;
          if (isOverlayOpen && curPhoneId === 'p2') preloadP2AdjacentCovers();
        }, 380);
      } else {
        preloadP2AdjacentCovers();
      }
    } else if (p2SwingSuppressSyncAnim) {
      p2SwingSuppressSyncAnim = false;
    }

    var heartBtn = $('btnP2Heart');
    var heartSvg = heartBtn ? heartBtn.querySelector('svg') : null;
    if (heartBtn) heartBtn.classList.toggle('is-mg-liked', Boolean(t.liked && controlTheme === 'materialglass'));
    if (heartSvg) {
      var likedCol = controlTheme === 'materialglass' ? '#ff6b7a' : (mgNpPalette.priHex || '#A6D957');
      heartSvg.setAttribute('fill', t.liked ? likedCol : 'none');
      heartSvg.setAttribute('stroke', t.liked ? likedCol : 'currentColor');
    }

    var showBuffer = Boolean(isBuffering && isPlaying);
    if (isPlaying !== mgLastPlayingState) {
      mgLastPlayingState = isPlaying;
      if (controlTheme === 'materialglass' && !isReducedMotion()) {
        mgMcExp.x = 0.22;
        mgMcExp.v = 0;
        mgMcExp.t = 1;
      }
    }
    if (p2PlayBtn) {
      p2PlayBtn.classList.toggle('is-buffering', showBuffer);
      p2PlayBtn.classList.toggle('is-mg-playing', Boolean(isPlaying && controlTheme === 'materialglass'));
    }
    var p2PlaySvg = $('p2PlaySvg');
    if (p2PlaySvg) {
      var isMgPlay = controlTheme === 'materialglass';
      var p2PlayKey = showBuffer ? 'buf' : ((isPlaying ? 'pause' : 'play') + '-' + (isMgPlay ? 'mg' : 'def'));
      if (p2PlayKey !== lastP2PlaySvgKey) {
        lastP2PlaySvgKey = p2PlayKey;
        p2PlaySvg.innerHTML = showBuffer ? BUFFER_SVG : (isPlaying ? (isMgPlay ? MG_PAUSE_LG_SVG : PAUSE_SVG) : (isMgPlay ? MG_PLAY_LG_SVG : PLAY_SVG));
      }
    }
    var p3PlaySvg = $('p3PlaySvg');
    if (p3PlaySvg) {
      var p3PlayKey = isPlaying ? 'pause' : 'play';
      if (p3PlayKey !== lastP3PlaySvgKey) {
        lastP3PlaySvgKey = p3PlayKey;
        p3PlaySvg.innerHTML = isPlaying ? PAUSE_SVG : '<polygon points="6,4 18,12 6,20"/><rect x="18" y="4" width="2.4" height="16" rx="1"/>';
      }
    }
    var shuffleBtn = $('btnP2Shuffle');
    if (shuffleBtn) shuffleBtn.classList.toggle('is-active', isShuffle);

    var dur = Number(t.duration) || curDuration || 0;
    var displayTime = isSeeking ? seekPreviewVal : curTime;
    var pct = dur > 0 ? Math.min(100, (displayTime / dur) * 100) : 0;
    updateP2SeekUi(dur, displayTime, pct);
    setMiniProgressPct(pct);
    renderP2Lyrics(t, dur);
    syncMediaSession(true);
    kickMgWaveLoop();
    kickMgGl(380);
  }

  function startSleepTickerIfNeeded() {
    if (sleepTimer) {
      clearInterval(sleepTimer);
      sleepTimer = null;
    }
    if (sleepMode !== 'countdown') return;
    sleepTimer = setInterval(function () {
      if (!isPlaying) return;
      sleepRemaining = Math.max(0, sleepRemaining - 1);
      var sleepVal = $('msSleepVal');
      if (sleepVal) sleepVal.textContent = fmt(sleepRemaining);
      var menuTimer = $('menuTimerBadge');
      if (menuTimer && $('msMoreSheet') && !$('msMoreSheet').hidden) menuTimer.textContent = fmt(sleepRemaining);
      if (sleepRemaining <= 0) {
        clearInterval(sleepTimer);
        sleepTimer = null;
        sleepMode = 'off';
        if (sleepVal) sleepVal.textContent = 'Off';
        setPlaying(false);
        msToast('Sleep timer stopped playback');
      }
    }, 1000);
  }

  function setPlaying(val) {
    if (!applyingRemoteSync && remoteDeviceId !== 'phone') {
      remoteCmdGuardUntil = Date.now() + 900;
      isPlaying = Boolean(val);
      remoteMirrorAnchorPos = Math.max(0, Number(curTime) || 0);
      remoteMirrorAnchorMonoMs = monoNowMs();
      if (isPlaying) startRemoteUiTicker();
      else stopRemoteUiTicker();
      sendSyncMsg({ type: 'remote_cmd', target_device_id: remoteDeviceId, action: val ? 'play' : 'pause' });
      if (!applyingRemoteSync && val) cancelMiniDismiss(true);
      syncNowPlaying();
      updatePlayingRowState();
      return;
    }
    if (!TRACKS.length) {
      msToast('No audio files loaded yet');
      return;
    }
    if (curIdx < 0) {
      selectTrack(0);
      return;
    }
    var curT = TRACKS[curIdx];
    var canonicalNow = getCanonicalAudioPos();
    var waitRoomBarrier = false;
    if (!applyingRemoteSync && syncRoom && syncRoom.code) {
      if (val && syncRoom.is_playing && !syncRoom.awaiting_ready && (syncAutoplayBlocked || (!roomBufPlaying && (!audioEl || audioEl.paused)))) {
        resumeLocalRoomAudioFromGesture();
        return;
      }
      if (!guardRoomControlAction()) return;
      if (curT && curT.source !== 'server') {
        msToast('Server tracks only');
        return;
      }
      if (val && syncRoom.awaiting_ready) {
        unlockRoomAudioCtx();
        return;
      }
      waitRoomBarrier = Boolean(
        val && canControlRoom() && getAwakeRoomMemberCount() > 1
      );
      sendSyncMsg({
        type: 'room_sync',
        action: val ? 'play' : 'pause',
        is_playing: Boolean(val),
        position_sec: canonicalNow
      });
    }
    var ae = ensureAudioEl();
    if (!ae) return;
    if (val) {
      if (!applyingRemoteSync) cancelMiniDismiss(true);
      notifDismissed = false;
      syncAutoplayBlocked = false;
      unlockRoomAudioCtx();
      cancelEqCtxIdleSuspend();
      if (audioCtx && audioCtx.state === 'suspended') {
        audioCtx.resume().catch(function () {});
      }
      if (syncRoom && syncRoom.code && !applyingRemoteSync) {
        syncAudioPreloadMode();
        if (!waitRoomBarrier) {
          var soloBuf = curT ? getCachedRoomBuffer(curT.path) : null;
          if (soloBuf && roomBufActive) {
            var soloNow = estServerNowSec();
            var soloPlayAt = soloNow + 0.08;
            syncRoom.is_playing = true;
            syncRoom.position_sec = canonicalNow;
            syncRoom.server_ts = soloNow;
            syncRoom.play_at_ts = soloPlayAt;
            syncRoom.awaiting_ready = false;
            scheduleRoomBufAt(soloBuf, canonicalNow, soloPlayAt);
            return;
          }
          if (curT && curT.streamUrl) {
            var soloTok = ++roomBufLoadToken;
            roomBufLoadingPath = curT.path;
            loadRoomAudioBuffer(curT, curT.streamUrl, soloTok).then(function (buf) {
              if (roomBufLoadingPath === curT.path) roomBufLoadingPath = '';
              if (soloTok !== roomBufLoadToken || !syncRoom || !syncRoom.code) return;
              if (buf) {
                var rNow = estServerNowSec();
                var rPlayAt = rNow + 0.08;
                syncRoom.is_playing = true;
                syncRoom.position_sec = canonicalNow;
                syncRoom.server_ts = rNow;
                syncRoom.play_at_ts = rPlayAt;
                syncRoom.awaiting_ready = false;
                scheduleRoomBufAt(buf, canonicalNow, rPlayAt);
              } else {
                if (!isSameAudioSrc(ae, curT.streamUrl)) {
                  ae.src = curT.streamUrl;
                  ae.load();
                }
                if (canonicalNow > 0) {
                  if (ae.readyState >= 1) {
                    try { ae.currentTime = canonicalNow; } catch (_) { pendingResumeSeek = canonicalNow; }
                  } else {
                    pendingResumeSeek = canonicalNow;
                  }
                }
                ae.playbackRate = playbackSpeed;
                ae.play().catch(function () {
                  isPlaying = false;
                  syncNowPlaying();
                });
              }
            });
          }
        }
        return;
      }
      var localTr = TRACKS[curIdx];
      if (localTr && localTr.source === 'phone' && localTr.path && (!ae.getAttribute('src') || ae.error || ae.networkState === 3)) {
        localTr.streamUrl = buildStreamUrlForTrack('phone', localTr.path);
      }
      syncAudioPreloadMode();
      var hadAudioError = Boolean(ae.error || ae.networkState === 3);
      var needReload = Boolean(
        localTr && localTr.streamUrl && (
          !ae.getAttribute('src')
          || !isSameAudioSrc(ae, localTr.streamUrl)
          || hadAudioError
          || (ae.ended && curTime < Math.max(0, (curDuration || localTr.duration || 0) - 1))
        )
      );
      if (needReload) {
        scheduleBuffering(false);
        clearServerAudioRetry();
        serverAudioRetryKey = '';
        crossOriginRetryKey = '';
        localFallbackRetryKey = '';
        pendingResumeSeek = curTime > 0 ? curTime : 0;
        var nextLocalUrl = localTr.streamUrl;
        if (hadAudioError) {
          try {
            ae.removeAttribute('src');
            ae.load();
          } catch (_) {}
          nextLocalUrl = nextLocalUrl + (nextLocalUrl.indexOf('?') >= 0 ? '&' : '?') + '_r=' + Date.now();
        }
        ae.src = nextLocalUrl;
        ae.load();
      }
      ae.playbackRate = playbackSpeed;
      if (waitRoomBarrier) {
        syncAudioPreloadMode();
        return;
      }
      trackTransitionKeepFgUntil = Date.now() + 8000;
      syncNativeMusicNotification(true);
      var playReqId = ++localPlayReqSeq;
      ae.play().catch(function (err) {
        if (playReqId !== localPlayReqSeq || (err && err.name === 'AbortError')) return;
        isPlaying = false;
        syncNowPlaying();
      });
    } else {
      localPlayReqSeq++;
      trackTransitionKeepFgUntil = 0;
      cancelSyncPlaybackTasks();
      stopRoomBufSource(false);
      if (syncRoom && syncRoom.code) stopAndroidRoomMediaAnchor();
      ae.pause();
      if (roomBufActive) {
        roomBufOffset = canonicalNow;
        curTime = canonicalNow;
        isPlaying = false;
        if (syncRoom && syncRoom.code) {
          syncRoom.is_playing = false;
          syncRoom.position_sec = canonicalNow;
          syncRoom.server_ts = estServerNowSec();
          syncRoom.play_at_ts = 0;
        }
        syncNowPlaying();
        updatePlayingRowState();
      }
    }
  }

  function isReducedMotion() {
    return Boolean(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  }

  var audioMetaRunSeq = 0;

  var _ALBUM_GENERIC_ARTISTS = {
    '': true,
    'unknown artist': true,
    'various artists': true,
    'various': true,
    'server music': true,
    'phone music': true
  };

  function _normAlbumTextBase(raw) {
    var s = String(raw || '').trim();
    try { if (typeof s.normalize === 'function') s = s.normalize('NFKC'); } catch (_) {}
    s = s.replace(/[\u200B-\u200D\uFEFF\u0000-\u001F]/g, '');
    s = s.replace(/[\u2010-\u2015\u2212]/g, '-');
    return s.toLowerCase().trim();
  }

  function normalizeAlbumCanonical(raw) {
    var base = _normAlbumTextBase(raw);
    if (!base) return '';
    // Strip explicit trailing Disc/CD suffixes only; keep Vol. 1 / Vol. 2 / Part 1 distinct
    var stripped = base.replace(/\s*(?:[-:,]\s*)?[\(\[]?\s*(?:disc|disk|cd)\s*\d+\s*[\)\]]?\s*$/i, '').trim();
    if (stripped) base = stripped;
    var compact = base.replace(/[\s\-_:;,.!?'"`~·•/\\|()\[\]{}\u3000\u3001\u3002\uFF01-\uFF0F\uFF1A-\uFF20\uFF3B-\uFF40\uFF5B-\uFF65]+/g, '');
    return compact || base;
  }

  function extractAlbumArtistInfo(t) {
    var tokens = [];
    var fulls = [];
    var tokenSeen = Object.create(null);
    var fullSeen = Object.create(null);
    var rawList = [];
    if (t) {
      if (t.albumArtist) rawList.push(t.albumArtist);
      var ma = t.metaArtist || t.artist || '';
      if (ma) rawList.push(ma);
    }
    for (var i = 0; i < rawList.length; i++) {
      var full = _normAlbumTextBase(rawList[i]).replace(/\s+/g, ' ');
      if (!full || _ALBUM_GENERIC_ARTISTS[full]) continue;
      if (!fullSeen[full]) {
        fullSeen[full] = true;
        fulls.push(full);
      }
      var parts = full.split(/\s*(?:&|,|\/|;|\+|\bfeat\.?\b|\bft\.?\b|\bfeaturing\b|\bwith\b|\bvs\.?\b|\band\b|\bx\b|、|・)\s*/i);
      for (var p = 0; p < parts.length; p++) {
        var tok = String(parts[p] || '').trim().replace(/\s+/g, ' ');
        if (!tok || _ALBUM_GENERIC_ARTISTS[tok] || tokenSeen[tok]) continue;
        tokenSeen[tok] = true;
        tokens.push(tok);
      }
    }
    return { tokens: tokens, fulls: fulls };
  }

  function areAlbumArtistInfosCompatible(infoA, infoB) {
    var tokA = infoA.tokens || [];
    var tokB = infoB.tokens || [];
    if (!tokA.length || !tokB.length) return true;
    var mapB = Object.create(null);
    for (var b = 0; b < tokB.length; b++) mapB[tokB[b]] = true;
    for (var a = 0; a < tokA.length; a++) {
      if (mapB[tokA[a]]) return true;
    }
    var fullA = infoA.fulls || [];
    var fullB = infoB.fulls || [];
    for (var fa = 0; fa < fullA.length; fa++) {
      for (var fb = 0; fb < fullB.length; fb++) {
        var sa = fullA[fa];
        var sb = fullB[fb];
        if (sa === sb) return true;
        var shorter = sa.length <= sb.length ? sa : sb;
        var longer = sa.length <= sb.length ? sb : sa;
        if (shorter.length >= 3 && (longer.indexOf(shorter + ' ') === 0 || longer.indexOf(shorter + ',') === 0 || longer.indexOf(shorter + '&') === 0 || longer.indexOf(shorter + ' &') === 0)) {
          return true;
        }
      }
    }
    return false;
  }

  function getAlbumFolderSig(t) {
    if (!t || !t.parentDir) return '';
    var src = t.source || 'server';
    var dir = normalizeTrackPath(String(t.parentDir || ''), src).replace(/\/+$/g, '').toLowerCase();
    if (!dir) return '';
    if (
      dir === '/' ||
      dir === 'music' ||
      dir === 'download' ||
      dir === 'downloads' ||
      dir === 'audio' ||
      dir === '/storage/emulated/0' ||
      dir === '/storage/emulated/0/music' ||
      dir === '/storage/emulated/0/download' ||
      dir === '/storage/emulated/0/downloads' ||
      dir === '/storage/emulated/0/audio'
    ) {
      return '';
    }
    return src + '::' + dir;
  }

  function pickMostFrequentAlbumTitle(entries) {
    var counts = Object.create(null);
    for (var i = 0; i < entries.length; i++) {
      var v = String(entries[i].t.metaAlbum || '').trim();
      if (!v) continue;
      counts[v] = (counts[v] || 0) + 1;
    }
    var keys = Object.keys(counts);
    if (!keys.length) return 'Unknown Album';
    keys.sort(function (a, b) {
      if (counts[b] !== counts[a]) return counts[b] - counts[a];
      var aHasSp = /\s/.test(a) ? 1 : 0;
      var bHasSp = /\s/.test(b) ? 1 : 0;
      if (bHasSp !== aHasSp) return bHasSp - aHasSp;
      return b.length - a.length;
    });
    return keys[0];
  }

  function pickAlbumDisplayArtist(entries) {
    var aaCounts = Object.create(null);
    var taCounts = Object.create(null);
    var distinctInfos = [];
    for (var i = 0; i < entries.length; i++) {
      var t = entries[i].t;
      var aa = String(t.albumArtist || '').trim();
      if (aa && !_ALBUM_GENERIC_ARTISTS[_normAlbumTextBase(aa)]) {
        aaCounts[aa] = (aaCounts[aa] || 0) + 1;
      }
      var ma = String(t.metaArtist || t.artist || '').trim();
      if (ma && !_ALBUM_GENERIC_ARTISTS[_normAlbumTextBase(ma)]) {
        taCounts[ma] = (taCounts[ma] || 0) + 1;
      }
      var info = extractAlbumArtistInfo(t);
      if (info.tokens.length) {
        var matched = false;
        for (var d = 0; d < distinctInfos.length; d++) {
          if (areAlbumArtistInfosCompatible(distinctInfos[d], info)) {
            matched = true;
            break;
          }
        }
        if (!matched) distinctInfos.push(info);
      }
    }
    var aaKeys = Object.keys(aaCounts);
    if (aaKeys.length) {
      aaKeys.sort(function (a, b) {
        if (aaCounts[b] !== aaCounts[a]) return aaCounts[b] - aaCounts[a];
        return a.length - b.length;
      });
      return aaKeys[0];
    }
    if (distinctInfos.length >= 2) {
      var hasNonEmptyFolder = false;
      for (var fi = 0; fi < entries.length; fi++) {
        if (getAlbumFolderSig(entries[fi].t)) { hasNonEmptyFolder = true; break; }
      }
      if (hasNonEmptyFolder) return 'Various Artists';
    }
    var taKeys = Object.keys(taCounts);
    if (!taKeys.length) return '';
    taKeys.sort(function (a, b) {
      if (taCounts[b] !== taCounts[a]) return taCounts[b] - taCounts[a];
      return a.length - b.length;
    });
    return taKeys[0];
  }

  function mergeAlbumArtistInfo(dst, src) {
    var tokSeen = Object.create(null);
    var fullSeen = Object.create(null);
    for (var i = 0; i < dst.tokens.length; i++) tokSeen[dst.tokens[i]] = true;
    for (var j = 0; j < src.tokens.length; j++) {
      if (!tokSeen[src.tokens[j]]) { tokSeen[src.tokens[j]] = true; dst.tokens.push(src.tokens[j]); }
    }
    for (var k = 0; k < dst.fulls.length; k++) fullSeen[dst.fulls[k]] = true;
    for (var m = 0; m < src.fulls.length; m++) {
      if (!fullSeen[src.fulls[m]]) { fullSeen[src.fulls[m]] = true; dst.fulls.push(src.fulls[m]); }
    }
  }

  function compareTrackEntriesByMeta(a, b) {
    var taObj = a && a.t ? a.t : a;
    var tbObj = b && b.t ? b.t : b;
    var da = (taObj && taObj.discNo > 0) ? taObj.discNo : 9999;
    var db = (tbObj && tbObj.discNo > 0) ? tbObj.discNo : 9999;
    if (da !== db) return da - db;
    var ta = (taObj && taObj.trackNo > 0) ? taObj.trackNo : 9999;
    var tb = (tbObj && tbObj.trackNo > 0) ? tbObj.trackNo : 9999;
    if (ta !== tb) return ta - tb;
    return String((taObj && taObj.title) || '').localeCompare(
      String((tbObj && tbObj.title) || ''),
      undefined,
      { numeric: true, sensitivity: 'base' }
    );
  }

  function finalizeAlbumGroup(key, entries, hasAlb) {
    if (hasAlb) {
      entries.sort(compareTrackEntriesByMeta);
    }
    var title = hasAlb ? pickMostFrequentAlbumTitle(entries) : 'Unknown Album';
    var artist = hasAlb ? pickAlbumDisplayArtist(entries) : '';
    var yearCounts = Object.create(null);
    var hasSrv = false;
    var hasPh = false;
    var sample = entries[0] ? entries[0].t : null;
    for (var i = 0; i < entries.length; i++) {
      var tr = entries[i].t;
      if (tr.source === 'phone') hasPh = true;
      else hasSrv = true;
      var y = Number(tr.year) || 0;
      if (y > 0) yearCounts[y] = (yearCounts[y] || 0) + 1;
      if ((!sample || !getActiveCoverUrl(sample)) && getActiveCoverUrl(tr)) sample = tr;
    }
    var year = 0;
    var yKeys = Object.keys(yearCounts);
    if (yKeys.length) {
      yKeys.sort(function (a, b) { return yearCounts[b] - yearCounts[a]; });
      year = Number(yKeys[0]) || 0;
    }
    var srcLabel = (hasSrv && hasPh) ? 'Server & Phone' : (hasPh ? 'Phone' : 'Server');
    var subParts = [];
    if (hasAlb) {
      if (artist) subParts.push(artist);
      if (year > 0) subParts.push(String(year));
    } else {
      subParts.push('No album tag');
    }
    subParts.push(srcLabel);
    return {
      key: key,
      title: title,
      sub: subParts.join(' \u00B7 '),
      sample: sample,
      count: entries.length,
      idx: entries[0] ? entries[0].i : -1,
      hasAlb: hasAlb,
      year: year,
      artist: artist,
      items: entries
    };
  }

  function buildAlbumGroups(rawEntries) {
    var srcEntries = collapseCrossSourceDuplicates(
      Array.isArray(rawEntries) ? rawEntries : TRACKS.map(function (t, i) { return { t: t, i: i }; })
    );
    var untagged = [];
    var buckets = Object.create(null);
    for (var i = 0; i < srcEntries.length; i++) {
      var entry = srcEntries[i];
      if (!entry || !entry.t) continue;
      var rawAlb = String(entry.t.metaAlbum || '').trim();
      if (!rawAlb) {
        untagged.push(entry);
        continue;
      }
      var compact = normalizeAlbumCanonical(rawAlb);
      if (!buckets[compact]) buckets[compact] = [];
      buckets[compact].push(entry);
    }

    var items = [];
    var byKey = Object.create(null);

    Object.keys(buckets).forEach(function (compact) {
      var bEntries = buckets[compact];
      // Phase 1: merge entries sharing the same non-generic folder path
      var byFolder = Object.create(null);
      var subGroups = [];
      for (var j = 0; j < bEntries.length; j++) {
        var e = bEntries[j];
        var fSig = getAlbumFolderSig(e.t);
        var info = extractAlbumArtistInfo(e.t);
        if (fSig) {
          if (!byFolder[fSig]) {
            byFolder[fSig] = { entries: [], info: { tokens: [], fulls: [] } };
            subGroups.push(byFolder[fSig]);
          }
          byFolder[fSig].entries.push(e);
          mergeAlbumArtistInfo(byFolder[fSig].info, info);
        } else {
          subGroups.push({ entries: [e], info: info });
        }
      }
      // Phase 2: iteratively merge sub-groups with compatible artist tokens (handles transitive empty/shared artists)
      var merged = true;
      while (merged && subGroups.length > 1) {
        merged = false;
        for (var a = 0; a < subGroups.length && !merged; a++) {
          for (var b = a + 1; b < subGroups.length; b++) {
            if (areAlbumArtistInfosCompatible(subGroups[a].info, subGroups[b].info)) {
              subGroups[a].entries = subGroups[a].entries.concat(subGroups[b].entries);
              mergeAlbumArtistInfo(subGroups[a].info, subGroups[b].info);
              subGroups.splice(b, 1);
              merged = true;
              break;
            }
          }
        }
      }
      for (var g = 0; g < subGroups.length; g++) {
        var key = 'alb::' + compact + '::' + g;
        var grp = finalizeAlbumGroup(key, subGroups[g].entries, true);
        items.push(grp);
        byKey[key] = grp;
      }
    });

    if (untagged.length) {
      var unkKey = 'alb::__unk__';
      var unkGrp = finalizeAlbumGroup(unkKey, untagged, false);
      items.push(unkGrp);
      byKey[unkKey] = unkGrp;
    }

    items.sort(function (a, b) {
      if (a.hasAlb !== b.hasAlb) return a.hasAlb ? -1 : 1;
      return a.title.localeCompare(b.title);
    });
    return { items: items, byKey: byKey };
  }

  function getAlbumGroupKey(t) {
    if (!t) return 'server::unk';
    var alb = String(t.metaAlbum || '').trim();
    if (!alb) return 'alb::__unk__';
    return 'alb::' + normalizeAlbumCanonical(alb);
  }

  function readLocalMetaOverrides() {
    try {
      var raw = localStorage.getItem(LOCAL_META_OVERRIDES_KEY);
      var parsed = raw ? JSON.parse(raw) : null;
      return (parsed && typeof parsed === 'object') ? parsed : Object.create(null);
    } catch (_) {
      return Object.create(null);
    }
  }

  function writeLocalMetaOverride(trackKey, tags) {
    if (!trackKey) return;
    try {
      var map = readLocalMetaOverrides();
      if (!tags) delete map[trackKey];
      else map[trackKey] = tags;
      localStorage.setItem(LOCAL_META_OVERRIDES_KEY, JSON.stringify(map));
    } catch (_) {}
  }

  function applyAudioTagsToTrack(tr, tags, forceOverwrite) {
    if (!tr || !tags) return false;
    var changed = !tr.tagsHydrated;
    tr.tagsHydrated = true;
    var title = String(tags.title || '').trim();
    var artist = String(tags.artist || '').trim();
    var album = String(tags.album || '').trim();
    var albumArtist = String(tags.album_artist || tags.albumArtist || '').trim();
    var trackNo = Number(tags.track_no !== undefined ? tags.track_no : tags.trackNo) || 0;
    var discNo = Number(tags.disc_no !== undefined ? tags.disc_no : tags.discNo) || 0;
    var year = Number(tags.year) || 0;
    var genre = String(tags.genre || '').trim();
    var composer = String(tags.composer || '').trim();
    var comment = String(tags.comment || '').trim();
    var rawLyrics = String(tags.lyrics !== undefined ? tags.lyrics : (tags.rawLyrics || '')).trim();
    var isOvr = Boolean(tags.is_override !== undefined ? tags.is_override : tags.metaOverride);
    var isAuto = Boolean(tags.is_auto_tagged !== undefined ? tags.is_auto_tagged : tags.isAutoTagged);
    var dur = Number(tags.duration) || 0;
    if ((title || forceOverwrite) && tr.title !== (title || tr.title)) {
      if (title) { tr.title = title; changed = true; }
    }
    if (artist) {
      if (tr.artist !== artist || tr.metaArtist !== artist) {
        tr.artist = artist;
        tr.metaArtist = artist;
        changed = true;
      }
    } else if (forceOverwrite && (tr.artist || tr.metaArtist)) {
      var parsedDef = parseTrackName(String(tr.path || '').split('/').pop() || tr.title || '', tr.folder || '', tr.source || 'server');
      tr.artist = parsedDef.artist || 'Unknown Artist';
      tr.metaArtist = tr.artist;
      changed = true;
    }
    if (album !== (tr.metaAlbum || '')) { tr.metaAlbum = album; changed = true; }
    if (albumArtist !== (tr.albumArtist || '')) { tr.albumArtist = albumArtist; changed = true; }
    if (trackNo !== (tr.trackNo || 0)) { tr.trackNo = trackNo; changed = true; }
    if (discNo !== (tr.discNo || 0)) { tr.discNo = discNo; changed = true; }
    if (year !== (tr.year || 0)) { tr.year = year; changed = true; }
    if (genre !== (tr.genre || '')) { tr.genre = genre; changed = true; }
    if (composer !== (tr.composer || '')) { tr.composer = composer; changed = true; }
    if (comment !== (tr.comment || '')) { tr.comment = comment; changed = true; }
    if (rawLyrics !== (tr.rawLyrics || '')) {
      tr.rawLyrics = rawLyrics;
      tr.lyrics = rawLyrics ? rawLyrics.split(/\r?\n/).map(function (ln) { return ln.trim(); }).filter(Boolean) : [];
      changed = true;
    }
    if (tr.metaOverride !== isOvr) { tr.metaOverride = isOvr; changed = true; }
    if (Boolean(tr.isAutoTagged) !== isAuto) { tr.isAutoTagged = isAuto; changed = true; }
    if (tr.source === 'phone' && typeof tags.customCover === 'string' && tr.coverUrl !== tags.customCover) {
      tr.coverUrl = tags.customCover;
      changed = true;
    }
    if (dur > 0 && !(tr.duration > 0)) { tr.duration = dur; changed = true; }
    return changed;
  }

  async function hydrateTrackTagsInBackground(tracksList) {
    var list = Array.isArray(tracksList) ? tracksList : TRACKS;
    if (!list.length) return;
    var runId = ++audioMetaRunSeq;
    var srvPaths = [];
    var phPaths = [];
    var byKey = Object.create(null);
    for (var i = 0; i < list.length; i++) {
      var tr = list[i];
      if (!tr || !tr.path || tr.tagsHydrated) continue;
      byKey[tr.key] = tr;
      if (tr.source === 'phone') phPaths.push(tr.path);
      else srvPaths.push(tr.path);
    }
    if (!srvPaths.length && !phPaths.length) return;

    var anyChanged = false;
    var flushUi = function () {
      if (runId !== audioMetaRunSeq) return;
      p3DataRev++;
      p3CacheSig = '';
      if (isOverlayOpen) {
        renderLists();
        refreshOpenCollectionSheet();
        syncNowPlaying();
      }
    };

    if (srvPaths.length && typeof authFetch === 'function' && typeof backendOrigin !== 'undefined' && backendOrigin) {
      var SRV_BATCH = 250;
      for (var si = 0; si < srvPaths.length; si += SRV_BATCH) {
        if (runId !== audioMetaRunSeq) return;
        var chunk = srvPaths.slice(si, si + SRV_BATCH);
        try {
          var res = await authFetch(backendOrigin + '/api/v1/storage/audio-meta', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ paths: chunk })
          });
          if (res && res.ok) {
            var data = await res.json().catch(function () { return null; });
            var items = (data && data.items && typeof data.items === 'object') ? data.items : {};
            var batchChanged = false;
            Object.keys(items).forEach(function (rel) {
              var tr = byKey['server:' + rel];
              if (tr && applyAudioTagsToTrack(tr, items[rel])) batchChanged = true;
            });
            if (batchChanged) {
              anyChanged = true;
              if (si === 0) flushUi();
            }
          }
        } catch (_) {}
      }
    }

    var lf = (window.MyServerAndroidBridge && window.MyServerAndroidBridge.localFiles) || null;
    if (phPaths.length && lf && typeof lf.getAudioMetaAsync === 'function') {
      var PH_BATCH = 60;
      for (var pi = 0; pi < phPaths.length; pi += PH_BATCH) {
        if (runId !== audioMetaRunSeq) return;
        var pChunk = phPaths.slice(pi, pi + PH_BATCH);
        try {
          var pItems = await lf.getAudioMetaAsync(pChunk);
          if (pItems && typeof pItems === 'object') {
            var pChanged = false;
            var localOvr = readLocalMetaOverrides();
            Object.keys(pItems).forEach(function (p) {
              var tr = byKey['phone:' + p];
              if (!tr) return;
              var ovr = localOvr[tr.key];
              if (applyAudioTagsToTrack(tr, ovr ? Object.assign({}, pItems[p], ovr, { is_override: true }) : pItems[p], false)) {
                pChanged = true;
              }
            });
            if (pChanged) {
              anyChanged = true;
              if (pi === 0) flushUi();
            }
          }
        } catch (_) {}
      }
    }

    if (runId !== audioMetaRunSeq) return;
    if (anyChanged) {
      saveTrackCache();
      flushUi();
    }
  }

  function isSameQueueContext(a, b) {
    return Boolean(a && b && a.type === b.type && a.id === b.id);
  }

  function filterValidTrackIndices(indices) {
    var valid = [];
    var seenIdx = Object.create(null);
    var seenKey = Object.create(null);
    if (Array.isArray(indices)) {
      for (var i = 0; i < indices.length; i++) {
        var idx = Math.floor(Number(indices[i]));
        if (!Number.isFinite(idx) || idx < 0 || idx >= TRACKS.length) continue;
        if (seenIdx[idx]) continue;
        var tk = (TRACKS[idx] && TRACKS[idx].key) ? String(TRACKS[idx].key) : '';
        if (tk && seenKey[tk]) continue;
        seenIdx[idx] = true;
        if (tk) seenKey[tk] = true;
        valid.push(idx);
      }
    }
    return valid;
  }

  function applyShuffleToQueueOrder(anchorIdx) {
    var canonical = filterValidTrackIndices(
      originalQueueOrder.length ? originalQueueOrder : (queueOrder.length ? queueOrder : getPlaybackPool())
    );
    originalQueueOrder = canonical.slice();
    var base = canonical.slice();
    if (base.length <= 1) {
      queueOrder = base;
      lastShuffleOrderSig = queueOrder.join(',');
      return queueOrder;
    }
    var origSig = canonical.join(',');
    var anchorPos = (anchorIdx >= 0) ? base.indexOf(anchorIdx) : -1;
    var pinned = null;
    if (anchorPos >= 0) {
      pinned = base.splice(anchorPos, 1)[0];
    }
    var cand = [];
    var candSig = '';
    var maxTries = (base.length >= 2) ? 6 : 1;
    for (var attempt = 0; attempt < maxTries; attempt++) {
      var rest = base.slice();
      fisherYatesShuffle(rest);
      cand = pinned !== null ? [pinned].concat(rest) : rest;
      candSig = cand.join(',');
      if (candSig !== lastShuffleOrderSig && candSig !== origSig) break;
    }
    lastShuffleOrderSig = candSig;
    queueOrder = cand;
    return queueOrder;
  }

  function setShuffleMode(enabled, opts) {
    var next = Boolean(enabled);
    isShuffle = next;
    if (next) {
      var canonical = filterValidTrackIndices(
        originalQueueOrder.length ? originalQueueOrder : (queueOrder.length ? queueOrder : getPlaybackPool())
      );
      originalQueueOrder = canonical.slice();
      applyShuffleToQueueOrder(curIdx);
    } else if (originalQueueOrder.length) {
      var restored = filterValidTrackIndices(originalQueueOrder);
      if (restored.length) {
        queueOrder = restored;
      }
    }
    var qSheet = $('msQueueSheet');
    if (qSheet && !qSheet.hidden) {
      renderQueueSheet({ preserveScroll: false });
    }
    syncNowPlaying();
    if (!(opts && opts.skipSave)) saveAudioPrefs();
    if (!(opts && opts.skipRoomSync)) pushRoomQueueSync();
  }

  function setPlaybackContext(indices, ctx, opts) {
    var valid = filterValidTrackIndices(indices);
    var origValid = (opts && Array.isArray(opts.originalIndices))
      ? filterValidTrackIndices(opts.originalIndices)
      : valid.slice();
    originalQueueOrder = origValid;
    queueOrder = valid;
    folderPlaybackQueue = null;
    activeCuratedId = (ctx && ctx.curatedId) ? String(ctx.curatedId) : '';
    activeQueueContext = ctx ? {
      type: String(ctx.type || ''),
      id: String(ctx.id || ''),
      title: String(ctx.title || ''),
      curatedId: String(ctx.curatedId || '')
    } : null;
    if (opts && opts.preShuffled) {
      lastShuffleOrderSig = queueOrder.join(',');
    } else if (isShuffle && queueOrder.length > 1) {
      var anchor = (opts && opts.anchorIdx !== undefined) ? Number(opts.anchorIdx) : -1;
      applyShuffleToQueueOrder(anchor);
    }
    return queueOrder;
  }

  function remapTrackIndicesByKeys(keys) {
    if (!Array.isArray(keys) || !keys.length) return [];
    var idxByKey = Object.create(null);
    for (var i = 0; i < TRACKS.length; i++) {
      var tk = TRACKS[i] && TRACKS[i].key;
      if (tk && idxByKey[tk] === undefined) idxByKey[tk] = i;
    }
    var out = [];
    var seen = Object.create(null);
    for (var j = 0; j < keys.length; j++) {
      var k = keys[j];
      var idx = (k && idxByKey[k] !== undefined) ? idxByKey[k] : -1;
      if (idx >= 0 && !seen[idx]) {
        seen[idx] = true;
        out.push(idx);
      }
    }
    return out;
  }

  function getPlaybackPool() {
    if (queueOrder && queueOrder.length) {
      var valid = [];
      var seen = Object.create(null);
      for (var q = 0; q < queueOrder.length; q++) {
        var qi = queueOrder[q];
        if (qi >= 0 && qi < TRACKS.length && !seen[qi]) {
          seen[qi] = true;
          valid.push(qi);
        }
      }
      if (valid.length) return valid;
    }
    var pool = [];
    for (var i = 0; i < TRACKS.length; i++) pool.push(i);
    return pool;
  }

  function selectTrack(idx, opts) {
    if (idx < 0 || idx >= TRACKS.length) return;
    var keepQueue = Boolean(opts && opts.keepFolderQueue);
    var skipFocus = Boolean(opts && opts.skipFocus);
    var keepCurated = Boolean(opts && opts.keepCurated);
    if (idx === curIdx) {
      cancelMiniDismiss(true);
      if (!keepQueue) {
        folderPlaybackQueue = null;
      }
      if (!keepCurated && activeCuratedId) {
        var sameCurCard = curatedCards[activeCuratedId];
        if (!sameCurCard || !sameCurCard.indices || sameCurCard.indices.indexOf(idx) === -1) {
          activeCuratedId = '';
        }
      }
      if (opts && (opts.contextChanged || opts.ensurePlay)) {
        if (!isPlaying) setPlaying(true);
        else {
          syncNowPlaying();
          updatePlayingRowState();
        }
      } else {
        setPlaying(!isPlaying);
      }
      if (!skipFocus && opts && (opts.openNowPlaying || opts.contextChanged) && curPhoneId !== 'p2') {
        focusPhone('p2');
      }
      return;
    }
    if (!applyingRemoteSync && remoteDeviceId !== 'phone') {
      if (!TRACKS[idx] || TRACKS[idx].source !== 'server') {
        msToast('Server tracks only');
        return;
      }
      curIdx = idx;
      cancelMiniDismiss(true);
      curTime = 0;
      curDuration = TRACKS[idx].duration || 0;
      isPlaying = true;
      remoteMirrorAnchorPos = 0;
      remoteMirrorAnchorMonoMs = monoNowMs();
      remoteCmdGuardUntil = Date.now() + 1200;
      sendSyncMsg({
        type: 'remote_cmd',
        target_device_id: remoteDeviceId,
        action: 'play_track',
        track: serializeSyncTrack(TRACKS[idx]),
        position_sec: 0,
        is_playing: true
      });
      startRemoteUiTicker();
      syncNowPlaying();
      updatePlayingRowState();
      if (!skipFocus && curPhoneId !== 'p2') {
        focusPhone('p2');
      }
      return;
    }
    var inRoomMode = Boolean(!applyingRemoteSync && syncRoom && syncRoom.code);
    if (inRoomMode) {
      if (!canControlRoom()) {
        msToast('Only host can control playback');
        return;
      }
      if (!TRACKS[idx] || TRACKS[idx].source !== 'server') {
        msToast('Server tracks only');
        return;
      }
    }
    if (!keepQueue) {
      folderPlaybackQueue = null;
    }
    if (!keepCurated && activeCuratedId) {
      var actCard = curatedCards[activeCuratedId];
      if (!actCard || !actCard.indices || actCard.indices.indexOf(idx) === -1) {
        activeCuratedId = '';
      }
    }
    notifDismissed = false;
    cancelMiniDismiss(true);
    curIdx = idx;
    curTime = 0;
    pendingResumeSeek = 0;
    curDuration = TRACKS[idx].duration || 0;
    var deferSideEffects = Boolean(p2SwingSuppressSyncAnim && !inRoomMode);
    var trackKey = TRACKS[idx].key;
    var nowPlayedMs = Date.now();
    if (!deferSideEffects && trackKey) {
      playCounts[trackKey] = (playCounts[trackKey] || 0) + 1;
      recentlyPlayedMap[trackKey] = nowPlayedMs;
      savePlayCounts();
      saveRecentlyPlayed();
      if (trackKey.indexOf('server:') === 0) {
        pushPlayEventToServer(trackKey, nowPlayedMs);
      }
    }
    if (!deferSideEffects) saveLastPlayed(true);
    if (inRoomMode) {
      clearServerAudioRetry();
      serverAudioRetryKey = '';
      unlockRoomAudioCtx();
      cancelSyncPlaybackTasks();
      stopRoomBufSource(false);
      roomBufOffset = 0;
      roomBufTrackPath = '';
      clearStaleAudioElForTrack(null);
    }
    var ae = ensureAudioEl();
    if (inRoomMode) {
      if (ae) {
        scheduleBuffering(false);
        ae.pause();
      }
      isPlaying = false;
    } else if (ae && TRACKS[idx].streamUrl) {
      if (TRACKS[idx].source === 'phone' && TRACKS[idx].path) {
        TRACKS[idx].streamUrl = buildStreamUrlForTrack('phone', TRACKS[idx].path);
      }
      clearServerAudioRetry();
      serverAudioRetryKey = '';
      crossOriginRetryKey = '';
      localFallbackRetryKey = '';
      trackTransitionKeepFgUntil = Date.now() + 8000;
      scheduleBuffering(false);
      syncAudioPreloadMode();
      ae.src = TRACKS[idx].streamUrl;
      ae.playbackRate = playbackSpeed;
      cancelEqCtxIdleSuspend();
      if (audioCtx && audioCtx.state === 'suspended') audioCtx.resume().catch(function () {});
      var selPlayReqId = ++localPlayReqSeq;
      ae.play().catch(function (err) {
        if (selPlayReqId !== localPlayReqSeq || (err && err.name === 'AbortError')) return;
        isPlaying = false;
        syncNowPlaying();
      });
    }
    syncNowPlaying();
    if (deferSideEffects) {
      if (p2DeferredSelectTimer) {
        clearTimeout(p2DeferredSelectTimer);
        p2DeferredSelectTimer = null;
      }
      var deferredIdx = idx;
      var deferredKey = trackKey;
      var deferredTs = nowPlayedMs;
      p2DeferredSelectTimer = setTimeout(function () {
        p2DeferredSelectTimer = null;
        if (deferredKey) {
          playCounts[deferredKey] = (playCounts[deferredKey] || 0) + 1;
          recentlyPlayedMap[deferredKey] = deferredTs;
          savePlayCounts();
          saveRecentlyPlayed();
          if (deferredKey.indexOf('server:') === 0) {
            pushPlayEventToServer(deferredKey, deferredTs);
          }
        }
        saveLastPlayed(true);
        syncNativeMusicNotification(true);
        emitMusicState(true);
        if (remoteDeviceId === 'phone') pushSyncPlaybackStatusNow(true);
        if (curIdx === deferredIdx) {
          if (p1Filter === 'Most Played' || p1Filter === 'Recent' || p3Filter === 'Recent') renderLists();
          else updatePlayingRowState();
        }
      }, 0);
    } else {
      syncNativeMusicNotification(true);
      emitMusicState(true);
      if (!inRoomMode && remoteDeviceId === 'phone') pushSyncPlaybackStatusNow(true);
      if (p1Filter === 'Most Played' || p1Filter === 'Recent' || p3Filter === 'Recent') renderLists();
      else updatePlayingRowState();
    }
    if (inRoomMode) {
      var stTr = TRACKS[idx];
      roomAwaitingLocalEcho = true;
      sendSyncMsg({
        type: 'room_sync',
        action: 'track',
        track: serializeSyncTrack(stTr),
        is_playing: true,
        position_sec: 0,
        queue: serializeRoomQueuePayload(),
        is_shuffle: Boolean(isShuffle),
        repeat_mode: Number(repeatIdx) || 0,
        queue_title: (activeQueueContext && activeQueueContext.title) || ''
      });
    }
    if (!skipFocus && curPhoneId !== 'p2') {
      focusPhone('p2');
    }
  }

  function getP2ArtRestScale() {
    if (isPlaying) return 1;
    return isP2DesktopLayout() ? 0.96 : 0.955;
  }

  function isP2CoverReady(url) {
    if (!url) return false;
    var pre = p2PreloadedCoverMap[url];
    if (pre && pre.complete && pre.naturalWidth > 0) return true;
    var preBg = p2PreloadedBackdropMap[url];
    if (preBg && preBg.complete && preBg.naturalWidth > 0) return true;
    var uImg = $('p2ArtUnderImg');
    if (uImg && uImg.dataset.mpSrc === url && uImg.complete && uImg.naturalWidth > 0) return true;
    var cImg = $('p2ArtCardImg');
    if (cImg && cImg.dataset.mpSrc === url && cImg.complete && cImg.naturalWidth > 0) return true;
    return false;
  }

  function p2DecodeImg(img, onDone) {
    if (!img) {
      if (typeof onDone === 'function') onDone();
      return;
    }
    if (typeof img.decode === 'function') {
      try {
        img.decode().then(function () {
          img.__mpDecoded = true;
          if (typeof onDone === 'function') onDone();
        }).catch(function () {
          img.__mpDecoded = true;
          if (typeof onDone === 'function') onDone();
        });
        return;
      } catch (_) {}
    }
    img.__mpDecoded = true;
    if (typeof onDone === 'function') onDone();
  }

  function flushP2CoverCbs(img) {
    if (!img || !img.__mpCbs || !img.__mpCbs.length) return;
    var cbs = img.__mpCbs.slice();
    img.__mpCbs.length = 0;
    for (var i = 0; i < cbs.length; i++) {
      try { cbs[i](img); } catch (_) {}
    }
  }

  function preloadP2CoverIntoMap(map, url, onReady, useCors) {
    if (!url) return;
    var existing = map[url];
    if (existing) {
      if (typeof onReady === 'function') {
        if (existing.complete && existing.naturalWidth > 0 && existing.__mpDecoded) {
          try { onReady(existing); } catch (_) {}
        } else {
          if (!existing.__mpCbs) existing.__mpCbs = [];
          existing.__mpCbs.push(onReady);
        }
      }
      return;
    }
    var img = new Image();
    if (useCors) img.crossOrigin = 'anonymous';
    img.decoding = 'async';
    img.__mpDecoded = false;
    img.__mpCbs = (typeof onReady === 'function') ? [onReady] : [];
    img.onload = function () {
      p2DecodeImg(img, function () { flushP2CoverCbs(img); });
    };
    img.onerror = function () {
      if (map[url] === img) delete map[url];
      if (img.__mpCbs) img.__mpCbs.length = 0;
    };
    map[url] = img;
    img.src = url;
    if (img.complete && img.naturalWidth > 0) {
      p2DecodeImg(img, function () { flushP2CoverCbs(img); });
    }
  }

  function pruneP2CoverMap(map, keepSet) {
    var keys = Object.keys(map);
    for (var i = 0; i < keys.length; i++) {
      if (!keepSet[keys[i]]) delete map[keys[i]];
    }
  }

  function warmPreblurredBackdropAsync(url, loadedImg) {
    if (!url || !loadedImg || p2PreblurredBackdropCache[url]) return;
    setTimeout(function () {
      if (p2PreblurredBackdropCache[url] || p2SwingDragging || p2SwingExitCount > 0) return;
      if (!loadedImg.complete || loadedImg.naturalWidth <= 0 || loadedImg.crossOrigin !== 'anonymous') return;
      var built = buildPreblurredBackdropAsset(loadedImg);
      if (built && built.dataUrl) cachePreblurredBackdropAsset(url, built);
    }, 60);
  }

  function preloadP2AdjacentCovers() {
    var pool = getPlaybackPool();
    var keepFg = Object.create(null);
    var keepBg = Object.create(null);
    var activeImgEl = $('p2ArtCardImg');
    var underImgEl = $('p2ArtUnderImg');
    if (activeImgEl && activeImgEl.dataset.mpSrc) keepFg[activeImgEl.dataset.mpSrc] = true;
    if (activeImgEl && activeImgEl.dataset.mpWantSrc) keepFg[activeImgEl.dataset.mpWantSrc] = true;
    if (underImgEl && underImgEl.dataset.mpSrc) keepFg[underImgEl.dataset.mpSrc] = true;
    if (underImgEl && underImgEl.dataset.mpWantSrc) keepFg[underImgEl.dataset.mpWantSrc] = true;
    if (pool && pool.length && curIdx >= 0) {
      var pos = pool.indexOf(curIdx);
      if (pos >= 0) {
        var idxs = [curIdx];
        if (pool.length > 1) {
          idxs.push(pool[(pos + 1) % pool.length]);
          var prevI = pool[pos <= 0 ? pool.length - 1 : pos - 1];
          if (idxs.indexOf(prevI) === -1) idxs.push(prevI);
        }
        for (var k = 0; k < idxs.length; k++) {
          var tr = TRACKS[idxs[k]];
          if (!tr) continue;
          var fgUrl = getHdCoverUrl(tr);
          var bgUrl = getBackdropCoverUrl(tr);
          if (fgUrl) {
            keepFg[fgUrl] = true;
            preloadP2CoverIntoMap(p2PreloadedCoverMap, fgUrl);
          }
          if (bgUrl) {
            keepBg[bgUrl] = true;
            (function (u) {
              preloadP2CoverIntoMap(p2PreloadedBackdropMap, u, function (loadedBg) {
                warmPreblurredBackdropAsync(u, loadedBg);
              }, true);
            })(bgUrl);
          }
        }
      }
    }
    pruneP2CoverMap(p2PreloadedCoverMap, keepFg);
    pruneP2CoverMap(p2PreloadedBackdropMap, keepBg);
    p2PreloadedCoverKeys = Object.keys(p2PreloadedCoverMap);
  }

  function applyP2SlotArt(imgEl, fallbackEl, t) {
    if (!imgEl) return;
    var hdUrl = t ? getHdCoverUrl(t) : '';
    var thumbUrl = t ? getActiveCoverUrl(t) : '';
    var trackKey = t ? String(t.key || '') : '';
    var prevTrackKey = imgEl.dataset.mpTrackKey || '';
    var keepVisibleSameTrack = Boolean(
      prevTrackKey &&
      prevTrackKey === trackKey &&
      !imgEl.hidden &&
      imgEl.complete &&
      imgEl.naturalWidth > 0
    );
    imgEl.alt = t ? (t.title + ' album art') : '';
    imgEl.dataset.mpTrackKey = trackKey;
    imgEl.dataset.mpWantSrc = hdUrl;
    if (!hdUrl) {
      if (imgEl.dataset.mpSrc !== '') {
        imgEl.dataset.mpSrc = '';
        imgEl.removeAttribute('src');
      }
      imgEl.hidden = true;
      if (fallbackEl) fallbackEl.hidden = false;
      return;
    }
    if (imgEl.dataset.mpSrc === hdUrl && imgEl.getAttribute('src') === hdUrl && imgEl.complete && imgEl.naturalWidth > 0) {
      imgEl.hidden = false;
      if (fallbackEl) fallbackEl.hidden = true;
      return;
    }

    var commitSrcToImg = function (srcUrl) {
      imgEl.decoding = 'sync';
      imgEl.dataset.mpSrc = srcUrl;
      imgEl.onerror = function () {
        if (imgEl.dataset.mpSrc !== srcUrl) return;
        imgEl.hidden = true;
        if (fallbackEl) fallbackEl.hidden = false;
      };
      imgEl.onload = function () {
        if (imgEl.dataset.mpSrc !== srcUrl) return;
        imgEl.hidden = false;
        if (fallbackEl) fallbackEl.hidden = true;
      };
      imgEl.src = srcUrl;
      imgEl.hidden = false;
      if (fallbackEl) fallbackEl.hidden = true;
    };

    if (isP2CoverReady(hdUrl)) {
      commitSrcToImg(hdUrl);
      return;
    }

    preloadP2CoverIntoMap(p2PreloadedCoverMap, hdUrl, function () {
      if (imgEl.dataset.mpWantSrc !== hdUrl) return;
      commitSrcToImg(hdUrl);
    });

    if (keepVisibleSameTrack) {
      // Keep the already-decoded cover visible for this same track while the new URL (e.g. room token) loads silently.
      return;
    }

    if (thumbUrl && thumbUrl !== hdUrl) {
      if (imgEl.dataset.mpSrc === thumbUrl && imgEl.complete && imgEl.naturalWidth > 0) {
        imgEl.hidden = false;
        if (fallbackEl) fallbackEl.hidden = true;
        return;
      }
      if (isP2CoverReady(thumbUrl)) {
        commitSrcToImg(thumbUrl);
        return;
      }
      imgEl.decoding = 'sync';
      imgEl.dataset.mpSrc = thumbUrl;
      imgEl.onerror = function () {
        if (imgEl.dataset.mpSrc !== thumbUrl || imgEl.dataset.mpWantSrc !== hdUrl) return;
        imgEl.hidden = true;
        if (fallbackEl) fallbackEl.hidden = false;
      };
      imgEl.onload = function () {
        if (imgEl.dataset.mpSrc !== thumbUrl || imgEl.dataset.mpWantSrc !== hdUrl) return;
        imgEl.hidden = false;
        if (fallbackEl) fallbackEl.hidden = true;
      };
      imgEl.src = thumbUrl;
      if (imgEl.complete && imgEl.naturalWidth > 0) {
        imgEl.hidden = false;
        if (fallbackEl) fallbackEl.hidden = true;
      } else {
        imgEl.hidden = true;
        if (fallbackEl) fallbackEl.hidden = false;
      }
      return;
    }

    imgEl.decoding = 'sync';
    imgEl.dataset.mpSrc = hdUrl;
    imgEl.onerror = function () {
      if (imgEl.dataset.mpSrc !== hdUrl) return;
      imgEl.hidden = true;
      if (fallbackEl) fallbackEl.hidden = false;
    };
    imgEl.onload = function () {
      if (imgEl.dataset.mpSrc !== hdUrl) return;
      imgEl.hidden = false;
      if (fallbackEl) fallbackEl.hidden = true;
    };
    imgEl.src = hdUrl;
    if (imgEl.complete && imgEl.naturalWidth > 0) {
      imgEl.hidden = false;
      if (fallbackEl) fallbackEl.hidden = true;
    } else {
      imgEl.hidden = true;
      if (fallbackEl) fallbackEl.hidden = false;
    }
  }

  function promoteP2UnderImgToActive(els, expectedTrackKey) {
    if (!els || !els.underSlot || els.underSlot.style.visibility !== 'visible') return false;
    if (!els.underCard || !els.activeCard || !expectedTrackKey) return false;
    var curActiveImg = $('p2ArtCardImg');
    var curUnderImg = $('p2ArtUnderImg');
    var actFb = $('p2ArtCardFallback');
    var undFb = $('p2ArtUnderFallback');
    if (!curActiveImg || !curUnderImg || !actFb || !undFb) return false;
    if (curUnderImg.dataset.mpTrackKey !== expectedTrackKey) return false;
    if (curUnderImg.hidden || !curUnderImg.complete || curUnderImg.naturalWidth <= 0) return false;
    curActiveImg.onload = null;
    curActiveImg.onerror = null;
    els.activeCard.insertBefore(curUnderImg, actFb);
    els.underCard.insertBefore(curActiveImg, undFb);
    curUnderImg.id = 'p2ArtCardImg';
    curActiveImg.id = 'p2ArtUnderImg';
    curUnderImg.hidden = false;
    actFb.hidden = true;
    return true;
  }

  function getP2SwingEls() {
    var p2El = $('phone-p2');
    return {
      p2El: p2El,
      p2Body: p2El ? p2El.querySelector('.p2-body') : null,
      stage: $('p2ArtStage'),
      layer: $('p2SwingLayer'),
      underSlot: $('p2ArtUnderSlot'),
      underCard: $('p2ArtUnderCard'),
      underImg: $('p2ArtUnderImg'),
      underFallback: $('p2ArtUnderFallback'),
      activeSlot: $('p2ArtActiveSlot'),
      activeCard: $('p2ArtCard'),
      metaStage: $('p2MetaStage'),
      metaEl: p2El ? p2El.querySelector('.p2-meta') : null
    };
  }

  function formatP2SwingTransform(p) {
    return 'translate3d(' + p.tx.toFixed(2) + 'px, ' + p.ty.toFixed(2) + 'px, 0) rotate(' + p.rot.toFixed(2) + 'deg) scale(' + p.scale.toFixed(4) + ')';
  }

  function captureP2SwingMetrics(els, force) {
    if (!force && p2SwingCardW > 0 && p2SwingCardH > 0 && p2SwingStageW > 0) return;
    if (!els) els = getP2SwingEls();
    var p2Rect = els.p2El ? els.p2El.getBoundingClientRect() : null;
    var layerRect = els.layer ? els.layer.getBoundingClientRect() : null;
    p2SwingCardW = (layerRect && layerRect.width) || (els.activeSlot ? els.activeSlot.offsetWidth : 0) || 280;
    p2SwingCardH = (layerRect && layerRect.height) || p2SwingCardW;
    p2SwingStageW = (p2Rect && p2Rect.width) || window.innerWidth || 360;
  }

  var p2OverflowResizeTimer = null;

  function syncP2BodyOverflow() {
    var p2El = $('phone-p2');
    var p2Body = p2El ? p2El.querySelector('.p2-body') : null;
    if (!p2Body) return;
    p2Body.classList.remove('is-p2-scrollable', 'is-p2-swinging');
    if (p2Body.scrollTop) p2Body.scrollTop = 0;
    captureP2SwingMetrics(null, true);
  }

  function setP2SwingingBodyClass(active) {
    var p2El = $('phone-p2');
    var p2Body = p2El ? p2El.querySelector('.p2-body') : null;
    if (!p2Body || !p2Body.classList.contains('is-p2-scrollable')) return;
    if (active) {
      if (p2Body.scrollTop <= 2) p2Body.classList.add('is-p2-swinging');
    } else if (!p2SwingDragging && p2SwingExitCount === 0 && !p2SwingSnapAnim && !p2SwingBounceAnim) {
      p2Body.classList.remove('is-p2-swinging');
    }
  }

  function resetP2SwingRestStyles(els) {
    if (!els) els = getP2SwingEls();
    p2SwingPose = { tx: 0, ty: P2_SWING_BASE_Y, rot: 0, scale: 1 };
    p2SwingOpacity = 1;
    p2MetaTx = 0;
    p2MetaOpacity = 1;
    if (els.activeSlot) {
      els.activeSlot.classList.remove('is-dragging');
      els.activeSlot.style.transform = '';
      els.activeSlot.style.transformOrigin = '';
      els.activeSlot.style.opacity = '';
    }
    if (els.underSlot) els.underSlot.style.visibility = 'hidden';
    if (els.underCard) els.underCard.style.transform = '';
    if (els.metaEl) {
      els.metaEl.classList.remove('is-swiping-x');
      els.metaEl.style.transform = '';
      els.metaEl.style.opacity = '';
    }
    setP2SwingingBodyClass(false);
  }

  function cancelP2SwingSlotAnims() {
    if (p2SwingSnapAnim) {
      p2SwingSnapAnim.onfinish = null;
      p2SwingSnapAnim.oncancel = null;
      try { p2SwingSnapAnim.cancel(); } catch (_) {}
      p2SwingSnapAnim = null;
    }
    if (p2SwingUnderScaleAnim) {
      p2SwingUnderScaleAnim.onfinish = null;
      p2SwingUnderScaleAnim.oncancel = null;
      try { p2SwingUnderScaleAnim.cancel(); } catch (_) {}
      p2SwingUnderScaleAnim = null;
    }
    if (p2SwingBounceAnim) {
      p2SwingBounceAnim.onfinish = null;
      p2SwingBounceAnim.oncancel = null;
      try { p2SwingBounceAnim.cancel(); } catch (_) {}
      p2SwingBounceAnim = null;
    }
    var card = $('p2ArtCard');
    if (card) card.style.transform = '';
    var uCard = $('p2ArtUnderCard');
    if (uCard) uCard.style.transform = '';
  }

  function cancelP2MetaAnims() {
    if (p2MetaInAnim) {
      p2MetaInAnim.onfinish = null;
      p2MetaInAnim.oncancel = null;
      try { p2MetaInAnim.cancel(); } catch (_) {}
      p2MetaInAnim = null;
    }
    if (p2MetaSnapAnim) {
      p2MetaSnapAnim.onfinish = null;
      p2MetaSnapAnim.oncancel = null;
      try { p2MetaSnapAnim.cancel(); } catch (_) {}
      p2MetaSnapAnim = null;
    }
  }

  function stripElementIds(root) {
    if (!root) return;
    if (root.removeAttribute) root.removeAttribute('id');
    if (root.querySelectorAll) {
      var nodes = root.querySelectorAll('[id]');
      for (var i = 0; i < nodes.length; i++) nodes[i].removeAttribute('id');
    }
  }

  function clearP2SwingTransient(clearPreload) {
    if (p2SwingDragRafId) {
      cancelAnimationFrame(p2SwingDragRafId);
      p2SwingDragRafId = 0;
    }
    if (p2PaletteDeferTimer) {
      clearTimeout(p2PaletteDeferTimer);
      p2PaletteDeferTimer = null;
    }
    if (p2DeferredSelectTimer) {
      clearTimeout(p2DeferredSelectTimer);
      p2DeferredSelectTimer = null;
    }
    if (p2BgDeferTimer) {
      clearTimeout(p2BgDeferTimer);
      p2BgDeferTimer = null;
    }
    if (p2PreloadDeferTimer) {
      clearTimeout(p2PreloadDeferTimer);
      p2PreloadDeferTimer = null;
    }
    cancelP2SwingSlotAnims();
    cancelP2MetaAnims();
    var els = getP2SwingEls();
    if (els.layer) {
      var clones = els.layer.querySelectorAll('.p2-swing-slot.is-exit-clone');
      for (var i = 0; i < clones.length; i++) {
        if (clones[i].getAnimations) {
          var anims = clones[i].getAnimations();
          for (var a = 0; a < anims.length; a++) {
            try { anims[a].cancel(); } catch (_) {}
          }
        }
        clones[i].remove();
      }
    }
    if (els.metaStage) {
      var ghosts = els.metaStage.querySelectorAll('.p2-meta-ghost');
      for (var g = 0; g < ghosts.length; g++) {
        if (ghosts[g].getAnimations) {
          var gAnims = ghosts[g].getAnimations();
          for (var ga = 0; ga < gAnims.length; ga++) {
            try { gAnims[ga].cancel(); } catch (_) {}
          }
        }
        ghosts[g].remove();
      }
    }
    p2SwingExitCount = 0;
    p2SwingZSeed = 30;
    p2SwingLockedDir = 0;
    p2SwingCanCommit = false;
    p2SwingDragging = false;
    p2SwingSuppressSyncAnim = false;
    p2SwingPose = { tx: 0, ty: P2_SWING_BASE_Y, rot: 0, scale: 1 };
    p2SwingOpacity = 1;
    p2MetaTx = 0;
    p2MetaOpacity = 1;
    if (els.activeSlot) {
      els.activeSlot.classList.remove('is-dragging');
      els.activeSlot.style.transform = '';
      els.activeSlot.style.opacity = '';
      els.activeSlot.style.transformOrigin = '';
    }
    if (els.activeCard) {
      els.activeCard.classList.remove('is-art-entering');
      els.activeCard.style.transform = '';
    }
    if (els.underSlot) {
      els.underSlot.style.visibility = 'hidden';
    }
    if (els.underCard) {
      els.underCard.style.transform = '';
    }
    if (els.metaEl) {
      els.metaEl.classList.remove('is-swiping-x', 'is-track-entering');
      els.metaEl.style.transform = '';
      els.metaEl.style.opacity = '';
    }
    if (els.p2Body) els.p2Body.classList.remove('is-p2-swinging');
    if (clearPreload) {
      p2PreloadedCoverMap = Object.create(null);
      p2PreloadedCoverKeys = [];
      p2PreloadedBackdropMap = Object.create(null);
      p2BgCurrentSrc = '';
      p2BgLoadToken++;
      if (IS_IOS_SAFARI) {
        p2PreblurredBackdropCache = Object.create(null);
        p2PreblurredBackdropKeys = [];
      }
    }
  }

  function computeP2SwingDragPose(dx, dir) {
    var effectiveDx = dir < 0 ? Math.min(0, dx) : Math.max(0, dx);
    var wrongSideDx = dir < 0 ? Math.max(0, dx) : Math.min(0, dx);
    var dampedDx = effectiveDx + wrongSideDx * 0.08;
    var cardW = p2SwingCardW || 280;
    if (isP2DesktopLayout() && dir > 0) {
      // Desktop 2-col Prev: keep card inside Column 1 so it never collides with Title/Seekbar
      var dProg = Math.min(1, Math.max(0, dampedDx / Math.max(120, cardW * 0.52)));
      var dCurve = dProg * dProg;
      return {
        tx: Math.min(82, dampedDx * 0.22),
        ty: P2_SWING_BASE_Y + dCurve * 44 + dProg * 8,
        rot: dProg * 22,
        scale: 1 - dProg * 0.04,
        progress: dProg
      };
    }
    var rotRange = Math.max(160, cardW * 1.15);
    var rawRot = (dampedDx / rotRange) * P2_SWING_EXIT_DEG;
    var rot = dir < 0
      ? Math.max(-P2_SWING_EXIT_DEG, Math.min(0, rawRot))
      : Math.max(0, Math.min(P2_SWING_EXIT_DEG, rawRot));
    var progress = Math.min(1, Math.abs(rot) / P2_SWING_EXIT_DEG);
    var curve = progress * progress;
    var tx = dampedDx * 0.56;
    var ty = P2_SWING_BASE_Y + curve * (cardW * 0.34) + progress * 6;
    var scale = 1 - progress * 0.03;
    return { tx: tx, ty: ty, rot: rot, scale: scale, progress: progress };
  }

  function buildP2SwingExitKeyframes(dir, fromPose, endPose) {
    var offsets = [0, 0.25, 0.5, 0.75, 1];
    var fTx = fromPose.tx;
    var fTy = fromPose.ty;
    var fRot = fromPose.rot;
    var fScale = (typeof fromPose.scale === 'number') ? fromPose.scale : 1;
    var eScale = (typeof endPose.scale === 'number') ? endPose.scale : 1;
    var frames = [];
    for (var i = 0; i < offsets.length; i++) {
      var u = offsets[i];
      var grav = u * u;
      frames.push({
        offset: u,
        transform: formatP2SwingTransform({
          tx: fTx + (endPose.tx - fTx) * u,
          ty: fTy + (endPose.ty - fTy) * grav,
          rot: fRot + (endPose.rot - fRot) * u,
          scale: fScale + (eScale - fScale) * u
        })
      });
    }
    return frames;
  }

  function computeP2SwingExitPose(dir) {
    var cardW = p2SwingCardW || 280;
    var cardH = p2SwingCardH || cardW;
    var stageW = p2SwingStageW || window.innerWidth || 360;
    if (isP2DesktopLayout() && dir > 0) {
      // Desktop/Tablet Prev: short downward drop staying clear of Column 2 Title & Seekbar
      return {
        tx: Math.min(cardW * 0.26, 92),
        ty: P2_SWING_BASE_Y + cardH * 0.30,
        rot: 26,
        scale: 0.94
      };
    }
    return {
      tx: dir * Math.max(cardW * 0.95, stageW * 0.68),
      ty: P2_SWING_BASE_Y + cardH * 0.58,
      rot: dir * P2_SWING_EXIT_DEG,
      scale: 0.96
    };
  }

  function computeP2FlickVelocity(samples) {
    if (!samples || samples.length < 2) return 0;
    var last = samples[samples.length - 1];
    var first = samples[0];
    var dt = last.t - first.t;
    if (dt <= 0) return 0;
    return (last.x - first.x) / dt;
  }

  function canP2SwingDir(dir) {
    if (isGuestLockedInRoom()) return false;
    var pool = getPlaybackPool();
    if (!pool || pool.length <= 1) return false;
    if (dir > 0 && curTime > 4) return false;
    return true;
  }

  function prepareP2SwingUnder(dir) {
    var els = getP2SwingEls();
    if (!els.underSlot || !els.underCard) return;
    var pool = getPlaybackPool();
    if (!pool || pool.length <= 1) {
      els.underSlot.style.visibility = 'hidden';
      return;
    }
    var pos = pool.indexOf(curIdx);
    var targetIdx = dir < 0
      ? pool[(pos + 1) % pool.length]
      : pool[pos <= 0 ? pool.length - 1 : pos - 1];
    var targetTrack = targetIdx >= 0 ? TRACKS[targetIdx] : null;
    if (!targetTrack) {
      els.underSlot.style.visibility = 'hidden';
      return;
    }
    applyP2SlotArt(els.underImg, els.underFallback, targetTrack);
    els.underCard.classList.toggle('is-paused', !isPlaying);
    var restScale = getP2ArtRestScale();
    els.underSlot.style.transformOrigin = 'center center';
    els.underSlot.style.transform = 'translate3d(0, ' + P2_SWING_BASE_Y + 'px, 0)';
    els.underCard.style.transform = 'scale(' + (P2_SWING_UNDER_SCALE * restScale).toFixed(4) + ')';
    els.underSlot.style.visibility = 'visible';
  }

  function resetP2TitleMarquee() {
    if (p2TitleMarqueeTimer) {
      clearTimeout(p2TitleMarqueeTimer);
      p2TitleMarqueeTimer = null;
    }
    p2TitleLastMeasured = '';
    var wrap = $('p2TitleWrap');
    if (!wrap) return;
    wrap.classList.remove('is-marquee-run', 'is-overflowing');
    wrap.style.removeProperty('--p2-mq-shift');
    wrap.style.removeProperty('--p2-mq-dur');
  }

  function scheduleP2TitleMarquee(forceReset) {
    var wrap = $('p2TitleWrap');
    var titleEl = $('p2Title');
    if (!wrap || !titleEl) return;
    var textSig = String(titleEl.textContent || '') + '|' + String(wrap.clientWidth || 0);
    if (!forceReset && textSig === p2TitleLastMeasured) return;
    resetP2TitleMarquee();
    if (!wrap.clientWidth) return;
    p2TitleLastMeasured = textSig;
    var overflow = Math.ceil(wrap.scrollWidth - wrap.clientWidth);
    if (overflow <= 4) return;
    wrap.classList.add('is-overflowing');
    if (isReducedMotion()) return;
    var shift = overflow + 10;
    var dur = Math.max(4.8, Math.min(16, (shift + 32) / 34));
    wrap.style.setProperty('--p2-mq-shift', '-' + shift + 'px');
    wrap.style.setProperty('--p2-mq-dur', dur.toFixed(2) + 's');
    p2TitleMarqueeTimer = setTimeout(function () {
      p2TitleMarqueeTimer = null;
      if (!isOverlayOpen || curPhoneId !== 'p2') return;
      wrap.classList.add('is-marquee-run');
    }, 1300);
  }

  function spawnP2MetaGhost(dir, fromMeta) {
    var els = getP2SwingEls();
    if (!els.metaStage || !els.metaEl || typeof els.metaEl.animate !== 'function') return;
    var existing = els.metaStage.querySelectorAll('.p2-meta-ghost');
    if (existing.length >= P2_SWING_MAX_META_GHOSTS) {
      if (existing[0].getAnimations) {
        var oldA = existing[0].getAnimations();
        for (var oi = 0; oi < oldA.length; oi++) {
          try { oldA[oi].cancel(); } catch (_) {}
        }
      }
      existing[0].remove();
    }
    var ghost = els.metaEl.cloneNode(true);
    stripElementIds(ghost);
    ghost.querySelectorAll('.p2-title-wrap').forEach(function (w) {
      w.classList.remove('is-marquee-run');
      w.style.removeProperty('--p2-mq-shift');
      w.style.removeProperty('--p2-mq-dur');
    });
    ghost.className = 'p2-meta-ghost';
    ghost.setAttribute('aria-hidden', 'true');
    var startTx = fromMeta ? fromMeta.tx : 0;
    var startOp = fromMeta ? fromMeta.opacity : 1;
    var endTx = dir * P2_SWING_META_SHIFT_PX;
    var fromStr = 'translate3d(' + startTx.toFixed(2) + 'px, 0, 0)';
    var toStr = 'translate3d(' + endTx.toFixed(2) + 'px, 0, 0)';
    ghost.style.transform = fromStr;
    ghost.style.opacity = String(startOp.toFixed(3));
    els.metaStage.appendChild(ghost);
    var done = false;
    var removeGhost = function () {
      if (done) return;
      done = true;
      if (ghost.parentNode) ghost.remove();
    };
    var anim = ghost.animate(
      [
        { transform: fromStr, opacity: startOp },
        { transform: toStr, opacity: 0 }
      ],
      { duration: P2_SWING_META_OUT_MS, easing: P2_SWING_EXIT_EASE, fill: 'forwards' }
    );
    anim.onfinish = removeGhost;
    anim.oncancel = removeGhost;
  }

  function animateP2MetaIn(dir, remaining) {
    var els = getP2SwingEls();
    if (!els.metaEl || typeof els.metaEl.animate !== 'function') return;
    cancelP2MetaAnims();
    els.metaEl.classList.remove('is-swiping-x', 'is-track-entering');
    els.metaEl.style.transform = '';
    els.metaEl.style.opacity = '';
    var enterTx = -dir * P2_SWING_META_SHIFT_PX;
    var dur = Math.round(P2_SWING_META_IN_MS * Math.max(0.72, remaining));
    p2MetaTx = 0;
    p2MetaOpacity = 1;
    p2MetaInAnim = els.metaEl.animate(
      [
        { transform: 'translate3d(' + enterTx.toFixed(2) + 'px, 0, 0)', opacity: 0 },
        { transform: 'translate3d(0, 0, 0)', opacity: 1 }
      ],
      { duration: dur, easing: P2_SWING_SPRING_EASE }
    );
    p2MetaInAnim.onfinish = function () { p2MetaInAnim = null; };
    p2MetaInAnim.oncancel = function () { p2MetaInAnim = null; };
  }

  function triggerP2SwingSnapBack(onComplete) {
    var els = getP2SwingEls();
    var fromPose = { tx: p2SwingPose.tx, ty: p2SwingPose.ty, rot: p2SwingPose.rot, scale: p2SwingPose.scale };
    var fromOpacity = p2SwingOpacity;
    var fromMetaTx = p2MetaTx;
    var fromMetaOp = p2MetaOpacity;
    var toPose = { tx: 0, ty: P2_SWING_BASE_Y, rot: 0, scale: 1 };
    var startProgress = Math.min(1, Math.abs(fromPose.rot) / P2_SWING_EXIT_DEG);
    var dispRatio = Math.min(1, Math.abs(fromPose.tx) / 140);
    var snapRatio = Math.max(startProgress, dispRatio);
    var snapDur = Math.round(P2_SWING_SNAP_MIN_MS + snapRatio * (P2_SWING_SNAP_MAX_MS - P2_SWING_SNAP_MIN_MS));
    var restScale = getP2ArtRestScale();
    var fromScale = (P2_SWING_UNDER_SCALE + startProgress * (1 - P2_SWING_UNDER_SCALE)) * restScale;
    var underVisible = els.underSlot && els.underSlot.style.visibility === 'visible';
    cancelP2SwingSlotAnims();
    cancelP2MetaAnims();
    p2SwingPose = toPose;
    p2SwingOpacity = 1;
    p2MetaTx = 0;
    p2MetaOpacity = 1;

    var negligible = Math.abs(fromPose.tx) < 0.5 && Math.abs(fromPose.rot) < 0.25 && Math.abs(fromMetaTx) < 0.5 && fromOpacity >= 0.99;
    if (negligible || !els.activeSlot || typeof els.activeSlot.animate !== 'function' || isReducedMotion()) {
      resetP2SwingRestStyles(els);
      if (typeof onComplete === 'function') {
        try { onComplete(); } catch (_) {}
      }
      return;
    }

    els.activeSlot.classList.remove('is-dragging');
    var toStr = formatP2SwingTransform(toPose);
    els.activeSlot.style.transform = toStr;
    els.activeSlot.style.opacity = '';
    var snapAnim = els.activeSlot.animate(
      [
        { transform: formatP2SwingTransform(fromPose), opacity: fromOpacity },
        { transform: toStr, opacity: 1 }
      ],
      { duration: snapDur, easing: P2_SWING_SNAP_EASE }
    );
    p2SwingSnapAnim = snapAnim;
    var finishSnap = function () {
      if (p2SwingSnapAnim !== snapAnim) return;
      p2SwingSnapAnim = null;
      if (!p2SwingDragging) resetP2SwingRestStyles(els);
      if (typeof onComplete === 'function') {
        var cb = onComplete;
        onComplete = null;
        try { cb(); } catch (_) {}
      }
    };
    snapAnim.onfinish = finishSnap;
    snapAnim.oncancel = finishSnap;

    if (underVisible && els.underCard && typeof els.underCard.animate === 'function') {
      var idleUnder = 'scale(' + (P2_SWING_UNDER_SCALE * restScale).toFixed(4) + ')';
      els.underCard.style.transform = idleUnder;
      var uAnim = els.underCard.animate(
        [
          { transform: 'scale(' + fromScale.toFixed(4) + ')' },
          { transform: idleUnder }
        ],
        { duration: snapDur, easing: P2_SWING_SNAP_EASE }
      );
      p2SwingUnderScaleAnim = uAnim;
      uAnim.onfinish = function () { if (p2SwingUnderScaleAnim === uAnim) p2SwingUnderScaleAnim = null; };
      uAnim.oncancel = function () { if (p2SwingUnderScaleAnim === uAnim) p2SwingUnderScaleAnim = null; };
    }

    if (els.metaEl) {
      els.metaEl.classList.remove('is-swiping-x');
      els.metaEl.style.transform = '';
      els.metaEl.style.opacity = '';
      if (typeof els.metaEl.animate === 'function' && (Math.abs(fromMetaTx) > 0.5 || fromMetaOp < 0.99)) {
        var mAnim = els.metaEl.animate(
          [
            { transform: 'translate3d(' + fromMetaTx.toFixed(2) + 'px, 0, 0)', opacity: fromMetaOp },
            { transform: 'translate3d(0, 0, 0)', opacity: 1 }
          ],
          { duration: snapDur, easing: P2_SWING_SNAP_EASE }
        );
        p2MetaSnapAnim = mAnim;
        mAnim.onfinish = function () { if (p2MetaSnapAnim === mAnim) p2MetaSnapAnim = null; };
        mAnim.oncancel = function () { if (p2MetaSnapAnim === mAnim) p2MetaSnapAnim = null; };
      }
    }
  }

  function triggerP2SwingRubberBounce(dir) {
    if (p2LyricsMode) return;
    if (curPhoneId !== 'p2' || isReducedMotion()) return;
    var els = getP2SwingEls();
    if (!els.activeSlot || typeof els.activeSlot.animate !== 'function') return;
    captureP2SwingMetrics(els);
    cancelP2SwingSlotAnims();
    cancelP2MetaAnims();
    if (els.underSlot) els.underSlot.style.visibility = 'hidden';
    setP2SwingingBodyClass(true);
    els.activeSlot.style.transformOrigin = dir > 0 ? 'right bottom' : 'left bottom';
    var restStr = formatP2SwingTransform({ tx: 0, ty: P2_SWING_BASE_Y, rot: 0, scale: 1 });
    var nudgeStr = formatP2SwingTransform({ tx: dir * 18, ty: P2_SWING_BASE_Y + 6, rot: dir * 9, scale: 0.985 });
    els.activeSlot.style.transform = restStr;
    p2SwingBounceAnim = els.activeSlot.animate(
      [
        { transform: restStr, offset: 0 },
        { transform: nudgeStr, offset: 0.35 },
        { transform: restStr, offset: 1 }
      ],
      { duration: 340, easing: P2_SWING_EXIT_EASE }
    );
    var onBounceDone = function () {
      p2SwingBounceAnim = null;
      if (els.activeSlot) els.activeSlot.style.transformOrigin = '';
      setP2SwingingBodyClass(false);
    };
    p2SwingBounceAnim.onfinish = onBounceDone;
    p2SwingBounceAnim.oncancel = onBounceDone;
    if (els.metaEl && typeof els.metaEl.animate === 'function') {
      p2MetaSnapAnim = els.metaEl.animate(
        [
          { transform: 'translate3d(0, 0, 0)', offset: 0 },
          { transform: 'translate3d(' + (dir * 10) + 'px, 0, 0)', offset: 0.35 },
          { transform: 'translate3d(0, 0, 0)', offset: 1 }
        ],
        { duration: 340, easing: P2_SWING_EXIT_EASE }
      );
      p2MetaSnapAnim.onfinish = function () { p2MetaSnapAnim = null; };
      p2MetaSnapAnim.oncancel = function () { p2MetaSnapAnim = null; };
    }
  }

  function runP2SwingCommit(dir, startPose, fromMeta, applySwitchFn) {
    if (p2LyricsMode) {
      if (curPhoneId === 'p2' && !isReducedMotion()) {
        spawnP2MetaGhost(dir, fromMeta);
        animateP2MetaIn(dir, 1);
      }
      p2SwingSuppressSyncAnim = true;
      applySwitchFn();
      return;
    }
    var els = getP2SwingEls();
    var canAnimate = curPhoneId === 'p2' && !isReducedMotion() && els.layer && els.activeSlot && els.activeCard && typeof els.activeSlot.animate === 'function';
    if (!canAnimate) {
      applySwitchFn();
      return;
    }
    captureP2SwingMetrics(els);
    var fromPose = startPose || { tx: 0, ty: P2_SWING_BASE_Y, rot: 0, scale: 1 };
    var startProgress = Math.min(1, Math.abs(fromPose.rot) / P2_SWING_EXIT_DEG);
    var remaining = Math.max(0.45, 1 - startProgress * 0.55);
    var restScale = getP2ArtRestScale();

    cancelP2SwingSlotAnims();
    cancelP2MetaAnims();

    var oldClones = els.layer.querySelectorAll('.p2-swing-slot.is-exit-clone');
    if (oldClones.length >= P2_SWING_MAX_EXITS) {
      if (oldClones[0].getAnimations) {
        var oa = oldClones[0].getAnimations();
        for (var i = 0; i < oa.length; i++) {
          try { oa[i].cancel(); } catch (_) {}
        }
      }
      oldClones[0].remove();
      p2SwingExitCount = Math.max(0, p2SwingExitCount - 1);
    }

    // 1. Clone active foreground card BEFORE selectTrack() overwrites it
    var exitSlot = document.createElement('div');
    exitSlot.className = 'p2-swing-slot is-exit-clone';
    exitSlot.setAttribute('aria-hidden', 'true');
    exitSlot.style.zIndex = String(++p2SwingZSeed);
    exitSlot.style.transformOrigin = dir > 0 ? 'right bottom' : 'left bottom';
    var exitInner = els.activeCard.cloneNode(true);
    stripElementIds(exitInner);
    exitInner.classList.remove('is-art-entering');
    var exitImg = exitInner.querySelector('img');
    if (exitImg) exitImg.decoding = 'async';
    exitInner.style.transform = 'scale(' + restScale.toFixed(4) + ')';
    exitSlot.appendChild(exitInner);

    var fromStr = formatP2SwingTransform(fromPose);
    var endPose = computeP2SwingExitPose(dir);
    var fromOp = (typeof fromPose.opacity === 'number') ? fromPose.opacity : 1;
    var exitDur = Math.round(P2_SWING_EXIT_MS * remaining);
    exitSlot.style.transform = fromStr;
    exitSlot.style.opacity = String(fromOp.toFixed(3));
    setP2SwingingBodyClass(true);
    els.layer.appendChild(exitSlot);
    p2SwingExitCount++;

    // 2. Spawn exiting text ghost BEFORE selectTrack() updates DOM metadata
    spawnP2MetaGhost(dir, fromMeta);

    var exitDone = false;
    var removeExit = function () {
      if (exitDone) return;
      exitDone = true;
      if (exitSlot.parentNode) exitSlot.remove();
      p2SwingExitCount = Math.max(0, p2SwingExitCount - 1);
      if (p2SwingExitCount === 0) {
        p2SwingZSeed = 30;
        if (els.activeSlot && !p2SwingDragging) {
          els.activeSlot.style.transform = '';
          els.activeSlot.style.transformOrigin = '';
        }
        setP2SwingingBodyClass(false);
      }
    };
    var exitAnim = exitSlot.animate(
      buildP2SwingExitKeyframes(dir, fromPose, endPose),
      { duration: exitDur, easing: P2_SWING_GRAVITY_EASE, fill: 'forwards' }
    );
    var isDesktop = isP2DesktopLayout();
    var opFrames;
    var effectiveExitDur = exitDur;
    if (isDesktop && dir > 0) {
      // Desktop/Tablet Prev: quick clean fade-out strictly inside Column 1 (never crosses Title/Seekbar)
      effectiveExitDur = Math.round(250 * Math.max(0.55, remaining));
      opFrames = [
        { opacity: fromOp, offset: 0 },
        { opacity: 0, offset: 0.80 },
        { opacity: 0, offset: 1 }
      ];
    } else if (isDesktop) {
      opFrames = [
        { opacity: fromOp, offset: 0 },
        { opacity: fromOp, offset: 0.20 },
        { opacity: 0, offset: 0.80 },
        { opacity: 0, offset: 1 }
      ];
    } else {
      opFrames = [
        { opacity: fromOp, offset: 0 },
        { opacity: fromOp, offset: 0.22 },
        { opacity: 0, offset: 0.85 },
        { opacity: 0, offset: 1 }
      ];
    }
    exitSlot.animate(opFrames, { duration: effectiveExitDur, easing: 'ease-out', fill: 'forwards' });
    exitAnim.onfinish = removeExit;
    exitAnim.oncancel = removeExit;

    // 3. Promote already-decoded under image into activeCard to eliminate blank/reload flash
    var swingPool = getPlaybackPool();
    var incomingTrack = null;
    if (swingPool && swingPool.length > 1) {
      var swingPos = swingPool.indexOf(curIdx);
      var incomingIdx = dir < 0
        ? swingPool[(swingPos + 1) % swingPool.length]
        : swingPool[swingPos <= 0 ? swingPool.length - 1 : swingPos - 1];
      incomingTrack = incomingIdx >= 0 ? TRACKS[incomingIdx] : null;
    }
    promoteP2UnderImgToActive(els, incomingTrack ? String(incomingTrack.key || '') : '');

    // Switch track synchronously while suppressing vertical mpP2TrackIn & mpP2ArtFade
    p2SwingSuppressSyncAnim = true;
    try {
      applySwitchFn();
    } finally {
      p2SwingSuppressSyncAnim = false;
    }

    // 4. Promote incoming album immediately onto activeSlot (solid opacity: 1, no fade-in) & expand smoothly
    p2SwingPose = { tx: 0, ty: P2_SWING_BASE_Y, rot: 0, scale: 1 };
    p2SwingOpacity = 1;
    els.activeSlot.classList.remove('is-dragging');
    els.activeSlot.style.opacity = '';
    els.activeSlot.style.transformOrigin = dir > 0 ? 'right bottom' : 'left bottom';
    els.activeSlot.style.transform = formatP2SwingTransform(p2SwingPose);
    if (els.underSlot) els.underSlot.style.visibility = 'hidden';

    var nextRestScale = getP2ArtRestScale();
    var fromRevealScale = (P2_SWING_UNDER_SCALE + startProgress * (1 - P2_SWING_UNDER_SCALE)) * nextRestScale;
    var toRevealStr = 'scale(' + nextRestScale.toFixed(4) + ')';
    els.activeCard.classList.remove('is-art-entering');
    els.activeCard.style.transform = '';
    p2SwingUnderScaleAnim = els.activeCard.animate(
      [
        { transform: 'scale(' + fromRevealScale.toFixed(4) + ')' },
        { transform: toRevealStr }
      ],
      { duration: Math.round(320 * remaining + 60), easing: P2_SWING_SPRING_EASE }
    );
    p2SwingUnderScaleAnim.onfinish = function () {
      p2SwingUnderScaleAnim = null;
      if (els.activeCard) els.activeCard.style.transform = '';
      if (els.activeSlot && !p2SwingDragging) {
        els.activeSlot.style.transform = '';
        els.activeSlot.style.transformOrigin = '';
      }
    };
    p2SwingUnderScaleAnim.oncancel = function () {
      p2SwingUnderScaleAnim = null;
      if (els.activeCard) els.activeCard.style.transform = '';
      if (els.activeSlot && !p2SwingDragging) {
        els.activeSlot.style.transform = '';
        els.activeSlot.style.transformOrigin = '';
      }
    };

    // 5. Slide incoming .p2-meta in from opposite side
    animateP2MetaIn(dir, remaining);
  }

  function p2SwingBeginHorizontal(initialDir) {
    if (p2LyricsMode || isReducedMotion()) return;
    var els = getP2SwingEls();
    captureP2SwingMetrics(els, false);
    cancelP2SwingSlotAnims();
    cancelP2MetaAnims();
    if (p2SwingDragRafId) {
      cancelAnimationFrame(p2SwingDragRafId);
      p2SwingDragRafId = 0;
    }
    p2SwingDragging = true;
    p2SwingLockedDir = (initialDir === 1 || initialDir === -1) ? initialDir : 0;
    p2SwingCanCommit = p2SwingLockedDir !== 0 ? canP2SwingDir(p2SwingLockedDir) : false;
    p2SwingPose = { tx: 0, ty: P2_SWING_BASE_Y, rot: 0, scale: 1 };
    p2SwingOpacity = 1;
    p2SwingPendingDx = 0;
    p2MetaTx = 0;
    p2MetaOpacity = 1;
    if (els.activeSlot) {
      els.activeSlot.classList.add('is-dragging');
      els.activeSlot.style.opacity = '';
      els.activeSlot.style.transform = formatP2SwingTransform(p2SwingPose);
      if (p2SwingLockedDir !== 0) {
        els.activeSlot.style.transformOrigin = p2SwingLockedDir > 0 ? 'right bottom' : 'left bottom';
      }
    }
    if (p2SwingLockedDir !== 0) {
      if (p2SwingCanCommit) {
        prepareP2SwingUnder(p2SwingLockedDir);
      } else if (els.underSlot) {
        els.underSlot.style.visibility = 'hidden';
      }
      setP2SwingingBodyClass(true);
    }
    if (els.metaEl) els.metaEl.classList.add('is-swiping-x');
  }

  function applyP2SwingDragFrame(dx) {
    if (isReducedMotion()) return;
    var els = getP2SwingEls();
    if (p2SwingLockedDir === 0 && Math.abs(dx) >= P2_SWING_LOCK_PX) {
      p2SwingLockedDir = dx > 0 ? 1 : -1;
      p2SwingCanCommit = canP2SwingDir(p2SwingLockedDir);
      if (p2SwingCanCommit) {
        if (els.activeSlot) els.activeSlot.style.transformOrigin = p2SwingLockedDir > 0 ? 'right bottom' : 'left bottom';
        prepareP2SwingUnder(p2SwingLockedDir);
        setP2SwingingBodyClass(true);
      } else {
        if (els.activeSlot) els.activeSlot.style.transformOrigin = p2SwingLockedDir > 0 ? 'right bottom' : 'left bottom';
        if (els.underSlot) els.underSlot.style.visibility = 'hidden';
        setP2SwingingBodyClass(true);
      }
    }
    if (p2SwingLockedDir === 0) return;

    if (p2SwingCanCommit) {
      var pose = computeP2SwingDragPose(dx, p2SwingLockedDir);
      p2SwingPose = { tx: pose.tx, ty: pose.ty, rot: pose.rot, scale: pose.scale };
      if (els.activeSlot) {
        els.activeSlot.style.transform = formatP2SwingTransform(p2SwingPose);
        if (isP2DesktopLayout() && p2SwingLockedDir > 0) {
          var dragOp = Math.max(0.42, 1 - pose.progress * 0.58);
          p2SwingOpacity = dragOp;
          els.activeSlot.style.opacity = dragOp.toFixed(3);
        } else {
          p2SwingOpacity = 1;
          els.activeSlot.style.opacity = '';
        }
      }
      if (els.underCard) {
        var restScale = getP2ArtRestScale();
        var revealScale = (P2_SWING_UNDER_SCALE + pose.progress * (1 - P2_SWING_UNDER_SCALE)) * restScale;
        els.underCard.style.transform = 'scale(' + revealScale.toFixed(4) + ')';
      }
      var effMetaDx = p2SwingLockedDir < 0 ? Math.min(0, dx) : Math.max(0, dx);
      var wrongMetaDx = p2SwingLockedDir < 0 ? Math.max(0, dx) : Math.min(0, dx);
      var dampedMetaDx = effMetaDx + wrongMetaDx * 0.08;
      var shiftX = Math.max(-28, Math.min(28, dampedMetaDx * 0.24));
      var metaOp = Math.max(0.55, 1 - Math.min(1, Math.abs(effMetaDx) / 160) * 0.45);
      p2MetaTx = shiftX;
      p2MetaOpacity = metaOp;
      if (els.metaEl) {
        els.metaEl.style.transform = 'translate3d(' + shiftX.toFixed(1) + 'px, 0, 0)';
        els.metaEl.style.opacity = metaOp.toFixed(3);
      }
    } else {
      var dampDx = dx * 0.16;
      var dampRot = Math.max(-12, Math.min(12, dampDx * 0.16));
      p2SwingPose = { tx: dampDx * 0.5, ty: P2_SWING_BASE_Y + Math.abs(dampRot) * 0.6, rot: dampRot, scale: 0.99 };
      p2SwingOpacity = 1;
      if (els.activeSlot) {
        els.activeSlot.style.transform = formatP2SwingTransform(p2SwingPose);
        els.activeSlot.style.opacity = '';
      }
      var metaDampX = Math.max(-10, Math.min(10, dx * 0.08));
      p2MetaTx = metaDampX;
      p2MetaOpacity = 1;
      if (els.metaEl) {
        els.metaEl.style.transform = 'translate3d(' + metaDampX.toFixed(1) + 'px, 0, 0)';
        els.metaEl.style.opacity = '1';
      }
    }
  }

  function p2SwingUpdateHorizontal(dx) {
    if (isReducedMotion()) return;
    p2SwingPendingDx = dx;
    if (p2SwingDragRafId) return;
    p2SwingDragRafId = requestAnimationFrame(function () {
      p2SwingDragRafId = 0;
      if (!p2SwingDragging) return;
      applyP2SwingDragFrame(p2SwingPendingDx);
    });
  }

  function p2SwingFinishHorizontal(isCancel, finalDx, samples) {
    if (p2SwingDragRafId) {
      cancelAnimationFrame(p2SwingDragRafId);
      p2SwingDragRafId = 0;
      if (!isCancel && !isReducedMotion()) applyP2SwingDragFrame(finalDx);
    }
    var dir = p2SwingLockedDir;
    var canCommit = p2SwingCanCommit;
    p2SwingDragging = false;
    p2SwingLockedDir = 0;
    p2SwingCanCommit = false;
    var els = getP2SwingEls();
    if (els.activeSlot) els.activeSlot.classList.remove('is-dragging');
    if (els.metaEl) els.metaEl.classList.remove('is-swiping-x');

    if (isReducedMotion()) {
      if (!isCancel && Math.abs(finalDx) >= P2_SWING_COMMIT_PX) {
        if (finalDx < 0) nextTrack();
        else prevTrack();
      }
      return;
    }
    if (isCancel || dir === 0) {
      if (dir !== 0) {
        triggerP2SwingSnapBack();
      } else {
        resetP2SwingRestStyles(els);
      }
      return;
    }
    var vel = computeP2FlickVelocity(samples);
    var dirDx = finalDx * dir;
    var dirVel = vel * dir;
    var shouldCommit = dirDx >= P2_SWING_COMMIT_PX || (dirDx >= P2_SWING_FLICK_PX && dirVel >= P2_SWING_FLICK_VEL);
    if (shouldCommit && canCommit) {
      var relPose = { tx: p2SwingPose.tx, ty: p2SwingPose.ty, rot: p2SwingPose.rot, scale: p2SwingPose.scale, opacity: p2SwingOpacity };
      var relMeta = { tx: p2MetaTx, opacity: p2MetaOpacity };
      p2MetaTx = 0;
      p2MetaOpacity = 1;
      p2SwingOpacity = 1;
      if (els.activeSlot) els.activeSlot.style.opacity = '';
      if (els.metaEl) {
        els.metaEl.style.transform = '';
        els.metaEl.style.opacity = '';
      }
      if (dir < 0) nextTrack({ swingFromPose: relPose, swingFromMeta: relMeta });
      else prevTrack({ swingFromPose: relPose, swingFromMeta: relMeta });
      return;
    }
    if (shouldCommit && !canCommit && dir > 0 && curTime > 4) {
      if (!applyingRemoteSync && syncRoom && syncRoom.code) {
        unlockRoomAudioCtx();
        sendUnifiedRoomSeek(0);
        triggerP2SwingSnapBack();
      } else if (audioEl) {
        audioEl.currentTime = 0;
        curTime = 0;
        triggerP2SwingSnapBack(function () { syncNowPlaying(); });
      } else {
        triggerP2SwingSnapBack();
      }
      return;
    }
    triggerP2SwingSnapBack();
  }

  function nextTrack(opts) {
    if (!applyingRemoteSync && remoteDeviceId !== 'phone') {
      sendSyncMsg({ type: 'remote_cmd', target_device_id: remoteDeviceId, action: 'next' });
      return;
    }
    if (!applyingRemoteSync && !guardRoomControlAction()) return;
    var pool = getPlaybackPool();
    if (!pool.length) return;
    var isSwingOpts = opts && opts.swingFromPose;
    if (pool.length <= 1) {
      if (!opts || !opts.skipSwingBounce) triggerP2SwingRubberBounce(-1);
      return;
    }
    var pos = pool.indexOf(curIdx);
    var nextIdx = pool[(pos + 1) % pool.length];
    var doNext = function () {
      curIdx = -1;
      selectTrack(nextIdx, {
        keepFolderQueue: Boolean(folderPlaybackQueue && folderPlaybackQueue.length),
        keepCurated: Boolean(activeCuratedId),
        skipFocus: true
      });
    };
    runP2SwingCommit(-1, isSwingOpts ? opts.swingFromPose : null, isSwingOpts ? opts.swingFromMeta : null, doNext);
  }

  function prevTrack(opts) {
    if (!applyingRemoteSync && remoteDeviceId !== 'phone') {
      sendSyncMsg({ type: 'remote_cmd', target_device_id: remoteDeviceId, action: 'prev' });
      return;
    }
    if (!applyingRemoteSync && !guardRoomControlAction()) return;
    var pool = getPlaybackPool();
    if (!pool.length) return;
    if (curTime > 4) {
      if (!opts || !opts.skipSwingBounce) triggerP2SwingRubberBounce(1);
      if (!applyingRemoteSync && syncRoom && syncRoom.code) {
        unlockRoomAudioCtx();
        sendUnifiedRoomSeek(0);
        return;
      }
      if (audioEl) {
        audioEl.currentTime = 0;
        curTime = 0;
        syncNowPlaying();
        return;
      }
    }
    var isSwingOpts = opts && opts.swingFromPose;
    if (pool.length <= 1) {
      if (!opts || !opts.skipSwingBounce) triggerP2SwingRubberBounce(1);
      return;
    }
    var pos = pool.indexOf(curIdx);
    var prevIdx = pool[pos <= 0 ? pool.length - 1 : pos - 1];
    var doPrev = function () {
      curIdx = -1;
      selectTrack(prevIdx, {
        keepFolderQueue: Boolean(folderPlaybackQueue && folderPlaybackQueue.length),
        keepCurated: Boolean(activeCuratedId),
        skipFocus: true
      });
    };
    runP2SwingCommit(1, isSwingOpts ? opts.swingFromPose : null, isSwingOpts ? opts.swingFromMeta : null, doPrev);
  }

  function syncSharedShell() {
    var shell = $('mpSharedShell');
    if (!shell) return;
    shell.hidden = Boolean(launchedFromFileManager || curPhoneId === 'settings');
  }

  function updateAlbumSubLabel(loaded, total) {
    var subEl = $('msAlbumSub');
    if (!subEl) return;
    if (!total || loaded >= total) {
      subEl.textContent = albumBaseSub;
      return;
    }
    subEl.textContent = albumBaseSub
      ? (albumBaseSub + ' \u00B7 ' + loaded + ' / ' + total)
      : (loaded + ' / ' + total);
  }

  function bindAlbumSheetScroll() {
    var sheetEl = $('msAlbumSheet');
    if (!sheetEl || sheetEl.dataset.mpAlbumScrollBound === '1') return;
    sheetEl.dataset.mpAlbumScrollBound = '1';
    sheetEl.addEventListener('scroll', function () {
      if (albumRenderLimit >= albumCachedItems.length) return;
      var threshold = sheetEl.scrollHeight * 0.72;
      if (sheetEl.scrollTop + sheetEl.clientHeight >= threshold) {
        appendNextAlbumBatch();
      }
    }, { passive: true });
  }

  function observeAlbumPreloadSentinel() {
    var listEl = $('msAlbumTracks');
    var sheetEl = $('msAlbumSheet');
    if (!listEl) return;
    if (albumPreloadObserver) {
      albumPreloadObserver.disconnect();
      albumPreloadObserver = null;
    }
    var sentinel = listEl.querySelector('.mp-preload-sentinel[data-mp-batch="album"]');
    if (!sentinel || typeof IntersectionObserver !== 'function') return;
    albumPreloadObserver = new IntersectionObserver(function (entries) {
      for (var i = 0; i < entries.length; i++) {
        if (entries[i].isIntersecting) {
          appendNextAlbumBatch();
          break;
        }
      }
    }, { root: sheetEl || null, rootMargin: '260px 0px' });
    albumPreloadObserver.observe(sentinel);
  }

  function findPlaylistForAlbumSheet() {
    if (!albumSheetMeta || albumSheetMeta.type !== 'playlist') return null;
    if (albumSheetMeta.playlistId) {
      var byId = msPlaylists.find(function (p) { return p && p.id && String(p.id) === String(albumSheetMeta.playlistId); });
      if (byId) return byId;
    }
    var idx = Number(albumSheetMeta.playlistIndex);
    if (!isNaN(idx) && idx >= 0 && msPlaylists[idx]) return msPlaylists[idx];
    return null;
  }

  function removeTrackFromOpenPlaylist(trackKey) {
    if (!trackKey) return;
    var pl = findPlaylistForAlbumSheet();
    if (!pl) return;
    var before = Array.isArray(pl.tracks) ? pl.tracks.length : 0;
    pl.tracks = (Array.isArray(pl.tracks) ? pl.tracks : []).filter(function (k) { return k !== trackKey; });
    if (pl.tracks.length === before) return;
    savePlaylists();
    pushPlaylistUpsertToServer(pl);

    var nextItems = albumCachedItems.filter(function (x) { return x && x.t && x.t.key !== trackKey; });
    albumCachedItems = nextItems;
    albumRenderLimit = Math.min(nextItems.length, Math.max(albumRenderLimit, LIST_BATCH_SIZE));
    albumBaseSub = 'Playlist \u00B7 ' + nextItems.length + (nextItems.length === 1 ? ' track' : ' tracks');
    updateAlbumSubLabel(albumRenderLimit, nextItems.length);

    var sheetEl = $('msAlbumSheet');
    var prevScroll = sheetEl ? sheetEl.scrollTop : 0;
    var listEl = $('msAlbumTracks');
    if (listEl) {
      listEl.innerHTML = nextItems.length
        ? renderBatchHtml(nextItems, 0, albumRenderLimit, false, 'album')
        : renderEmptyHtml('No tracks in this playlist', 'Tap the menu button on any song to add tracks here.', false);
    }
    if (albumPreloadObserver) {
      albumPreloadObserver.disconnect();
      albumPreloadObserver = null;
    }
    if (nextItems.length > albumRenderLimit) {
      observeAlbumPreloadSentinel();
    }
    if (sheetEl) sheetEl.scrollTop = prevScroll;
    renderHomePlaylists();
    renderPlaylistsSheet();
    renderLists();
    msToast('Removed from ' + (pl.name || 'playlist'));
  }

  function isMetaTrackNoCollection(meta, items) {
    if (!meta) return false;
    if (meta.type === 'album') return true;
    if (meta.type === 'folder' && Array.isArray(items)) {
      return items.some(function (x) { return Boolean(x && x.t && x.t.trackNo > 0); });
    }
    return false;
  }

  function refreshOpenCollectionSheet() {
    var sheetEl = $('msAlbumSheet');
    if (!sheetEl || sheetEl.hidden || !albumSheetMeta) return;
    var type = albumSheetMeta.type;
    var nextItems = null;
    if (type === 'album') {
      var rebuilt = buildAlbumGroups(TRACKS.map(function (t, i) { return { t: t, i: i }; }));
      p3AlbumsByKey = rebuilt.byKey;
      var albKey = String(albumSheetMeta.id || '').replace(/^album:/, '');
      var grp = rebuilt.byKey[albKey];
      if (!grp && albumSheetMeta.title) {
        var targetNorm = normalizeAlbumCanonical(albumSheetMeta.title);
        for (var gi = 0; gi < rebuilt.items.length; gi++) {
          if (normalizeAlbumCanonical(rebuilt.items[gi].title) === targetNorm) {
            grp = rebuilt.items[gi];
            albumSheetMeta.id = 'album:' + grp.key;
            break;
          }
        }
      }
      if (grp && Array.isArray(grp.items)) {
        nextItems = grp.items;
        albumBaseSub = grp.sub + ' \u00B7 ' + nextItems.length + (nextItems.length === 1 ? ' Song' : ' Songs');
        if ($('msAlbumTitle')) $('msAlbumTitle').textContent = grp.title;
      }
    } else if (type === 'folder') {
      var rawKey = String(albumSheetMeta.id || '').replace(/^folder:/, '');
      var sepIdx = rawKey.indexOf('::');
      var fSrc = sepIdx >= 0 ? rawKey.slice(0, sepIdx) : rawKey;
      var fDir = sepIdx >= 0 ? rawKey.slice(sepIdx + 2) : '';
      nextItems = TRACKS.map(function (t, i) { return { t: t, i: i }; }).filter(function (x) {
        if (!x.t || x.t.source !== fSrc) return false;
        if (!fDir) return true;
        return (x.t.parentDir || x.t.folder || 'Root') === fDir;
      });
      if (nextItems.some(function (x) { return x.t.trackNo > 0; })) {
        nextItems.sort(compareTrackEntriesByMeta);
      }
      albumBaseSub = (fSrc === 'phone' ? 'Phone' : 'Server') + ' \u00B7 ' + nextItems.length + (nextItems.length === 1 ? ' track' : ' tracks');
    } else if (type === 'artist') {
      var aName = String(albumSheetMeta.title || '');
      nextItems = TRACKS.map(function (t, i) { return { t: t, i: i }; }).filter(function (x) {
        return x.t && x.t.metaArtist === aName;
      });
      albumBaseSub = 'Artist \u00B7 ' + nextItems.length + (nextItems.length === 1 ? ' Song' : ' Songs');
    } else if (type === 'liked-playlist') {
      nextItems = getLikedPlaylistItems();
      albumBaseSub = 'Auto Playlist \u00B7 ' + nextItems.length + (nextItems.length === 1 ? ' track' : ' tracks');
    }
    if (!Array.isArray(nextItems)) return;
    albumCachedItems = nextItems;
    albumRenderLimit = Math.min(nextItems.length, Math.max(albumRenderLimit, LIST_BATCH_SIZE));
    updateAlbumSubLabel(albumRenderLimit, nextItems.length);
    var prevScroll = sheetEl.scrollTop;
    var listEl = $('msAlbumTracks');
    if (listEl) {
      var useMetaNo = isMetaTrackNoCollection(albumSheetMeta, nextItems);
      listEl.innerHTML = nextItems.length
        ? renderBatchHtml(nextItems, 0, albumRenderLimit, false, 'album', { useMetaTrackNo: useMetaNo })
        : renderEmptyHtml('No tracks in this collection', 'Add audio files here to play them together.', false);
    }
    if (albumPreloadObserver) {
      albumPreloadObserver.disconnect();
      albumPreloadObserver = null;
    }
    if (nextItems.length > albumRenderLimit) {
      observeAlbumPreloadSentinel();
    }
    sheetEl.scrollTop = prevScroll;
    if (isSameQueueContext(activeQueueContext, albumSheetMeta)) {
      var sortedIds = filterValidTrackIndices(nextItems.map(function (x) { return x.i; }));
      if (sortedIds.length) {
        originalQueueOrder = sortedIds.slice();
        if (!isShuffle) {
          queueOrder = sortedIds.slice();
        }
      }
    }
  }

  function appendNextAlbumBatch() {
    var listEl = $('msAlbumTracks');
    if (!listEl || albumRenderLimit >= albumCachedItems.length) return;
    var oldSentinel = listEl.querySelector('.mp-preload-sentinel[data-mp-batch="album"]');
    if (oldSentinel) oldSentinel.remove();
    var start = albumRenderLimit;
    var nextLimit = Math.min(albumCachedItems.length, start + LIST_BATCH_SIZE);
    albumRenderLimit = nextLimit;
    listEl.insertAdjacentHTML('beforeend', renderBatchHtml(albumCachedItems, start, nextLimit, false, 'album', {
      useMetaTrackNo: isMetaTrackNoCollection(albumSheetMeta, albumCachedItems)
    }));
    updateAlbumSubLabel(nextLimit, albumCachedItems.length);
    observeAlbumPreloadSentinel();
  }

  function openCollectionSheet(opts) {
    var items = (opts && Array.isArray(opts.items)) ? opts.items : [];
    var curatedId = (opts && opts.curatedId) ? String(opts.curatedId) : '';
    var coverUrl = (opts && opts.coverUrl) ? opts.coverUrl : (items.length && items[0].t ? (items[0].t.coverUrl || '') : '');
    if (coverUrl && coverUrl.indexOf('/api/v1/storage/thumbnail?') !== -1 && /size=\d+\b/.test(coverUrl) && coverUrl.indexOf('size=1280') === -1) {
      var hdAlbum = coverUrl.replace(/size=\d+\b/, 'size=1280');
      if (!failedCoverSet[hdAlbum]) coverUrl = hdAlbum;
    }
    var title = (opts && opts.title) ? opts.title : 'Collection';
    var sub = (opts && opts.sub) ? opts.sub : (items.length + (items.length === 1 ? ' track' : ' tracks'));
    var ctxType = (opts && opts.contextType) ? String(opts.contextType) : (curatedId ? 'curated' : 'collection');
    var kindMap = {
      album: 'Album',
      artist: 'Artist',
      folder: 'Folder',
      playlist: 'Playlist',
      'liked-playlist': 'Liked Songs',
      curated: 'Quick Mix',
      collection: 'Collection'
    };
    if ($('msAlbumKindTitle')) $('msAlbumKindTitle').textContent = kindMap[ctxType] || 'Collection';
    albumBaseSub = sub;
    setImgWithFallback($('msAlbumArt'), $('msAlbumArtBox') ? $('msAlbumArtBox').querySelector('.mp-art-fallback') : null, coverUrl, title);
    if ($('msAlbumTitle')) $('msAlbumTitle').textContent = title;
    albumCachedItems = items;
    albumSheetMeta = {
      type: ctxType,
      id: (opts && opts.contextId) ? String(opts.contextId) : (curatedId ? ('curated:' + sourceTab + ':' + curatedId) : ('collection:' + title)),
      title: title,
      curatedId: curatedId,
      playlistId: (opts && opts.playlistId) ? String(opts.playlistId) : '',
      playlistIndex: (opts && opts.playlistIndex !== undefined) ? Number(opts.playlistIndex) : -1
    };
    albumRenderLimit = Math.min(items.length, LIST_BATCH_SIZE);
    updateAlbumSubLabel(albumRenderLimit, items.length);
    if (albumPreloadObserver) {
      albumPreloadObserver.disconnect();
      albumPreloadObserver = null;
    }
    var listEl = $('msAlbumTracks');
    if (listEl) {
      listEl.innerHTML = items.length
        ? renderBatchHtml(items, 0, albumRenderLimit, false, 'album', { useMetaTrackNo: isMetaTrackNoCollection(albumSheetMeta, items) })
        : renderEmptyHtml('No tracks in this collection', 'Add audio files here to play them together.', false);
    }
    var playAllBtn = $('btnMsAlbumPlayAll');
    if (playAllBtn) {
      playAllBtn.onclick = function () {
        if (!guardRoomControlAction()) return;
        if (!items.length) return;
        isShuffle = false;
        setPlaybackContext(items.map(function (x) { return x.i; }), albumSheetMeta);
        saveAudioPrefs();
        closeAllMsSheets();
        curIdx = -1;
        selectTrack(queueOrder[0], { keepCurated: Boolean(curatedId), openNowPlaying: true, ensurePlay: true, contextChanged: true });
      };
    }
    var shufBtn = $('btnMsAlbumShuffle');
    if (shufBtn) {
      shufBtn.onclick = function () {
        if (!guardRoomControlAction()) return;
        if (!items.length) return;
        var origIds = items.map(function (x) { return x.i; });
        var shufIds = fisherYatesShuffle(origIds.slice());
        isShuffle = true;
        setPlaybackContext(shufIds, albumSheetMeta, { preShuffled: true, originalIndices: origIds });
        saveAudioPrefs();
        closeAllMsSheets();
        curIdx = -1;
        selectTrack(queueOrder[0], { keepCurated: Boolean(curatedId), openNowPlaying: true, ensurePlay: true, contextChanged: true });
      };
    }
    var editMetaBtn = $('btnMsAlbumEditMeta');
    if (editMetaBtn) {
      editMetaBtn.disabled = !items.length;
      editMetaBtn.onclick = function () {
        if (!albumCachedItems.length) return;
        openGroupMetaSheet({
          mode: 'group',
          scopeType: (albumSheetMeta && albumSheetMeta.type === 'liked-playlist') ? 'playlist' : ((albumSheetMeta && albumSheetMeta.type) || 'collection'),
          scopeLabel: (albumSheetMeta && albumSheetMeta.title) ? albumSheetMeta.title : 'Collection',
          items: albumCachedItems.slice(),
          tab: 'shared'
        });
      };
    }
    openMsSheet('msAlbumSheet');
    setTimeout(measureAlbumTitleMarquee, 180);
    var sheetEl = $('msAlbumSheet');
    if (sheetEl) sheetEl.scrollTop = 0;
    bindAlbumSheetScroll();
    if (items.length > albumRenderLimit) {
      observeAlbumPreloadSentinel();
      requestAnimationFrame(function () {
        if (sheetEl && !sheetEl.hidden && albumRenderLimit < albumCachedItems.length) {
          observeAlbumPreloadSentinel();
        }
      });
    }
  }

  function setDockActive(idx) {
    activeDockIdx = idx;
    syncDockPill();
    kickMgGl(460);
    if (!overlayEl) return;
    overlayEl.querySelectorAll('#p1Dock .dock-item').forEach(function (el) {
      var act = Number(el.dataset.dockIdx) === idx;
      el.classList.toggle('is-active', act);
      if (act) el.setAttribute('aria-current', 'page');
      else el.removeAttribute('aria-current');
    });
  }

  function openNowPlayingSheet() {
    if (!overlayEl) return;
    var p2El = $('phone-p2');
    if (!p2El) return;
    clearP2UnderSettled();
    if (p2OpenRafId) {
      cancelAnimationFrame(p2OpenRafId);
      p2OpenRafId = 0;
    }
    if (p2CloseTimer) {
      clearTimeout(p2CloseTimer);
      p2CloseTimer = null;
    }
    if (curPhoneId !== 'p2') {
      p2ReturnPhoneId = curPhoneId === 'p3' ? 'p3' : 'p1';
    }
    curPhoneId = 'p2';
    syncMusicAmbientActive();
    syncPlaybackProgressTick();
    preloadP2AdjacentCovers();
    p2El.classList.remove('is-p2-dragging', 'is-p2-peeking');
    p2El.style.transform = '';

    var underEl = null;
    overlayEl.querySelectorAll('.phone').forEach(function (ph) {
      if (ph.id === 'phone-p2') return;
      ph.classList.remove('is-under-p2', 'is-p2-open');
      if (!launchedFromFileManager && ph.id === 'phone-' + p2ReturnPhoneId) {
        ph.classList.add('is-focused', 'is-under-p2');
        underEl = ph;
      } else {
        ph.classList.remove('is-focused');
      }
    });

    if (isReducedMotion()) {
      p2El.classList.add('is-focused');
      if (underEl) underEl.classList.add('is-p2-open');
      syncP2BodyOverflow();
      updateP1TopScrim();
      syncNativeBarsForMusic();
      scheduleP2TitleMarquee(true);
      kickMgWaveLoop();
      kickMgGl(420);
      scheduleP2UnderSettled();
      return;
    }

    p2El.classList.remove('is-focused');
    p2OpenRafId = requestAnimationFrame(function () {
      p2OpenRafId = requestAnimationFrame(function () {
        p2OpenRafId = 0;
        p2El.classList.add('is-focused');
        if (underEl) underEl.classList.add('is-p2-open');
        syncP2BodyOverflow();
        updateP1TopScrim();
        syncNativeBarsForMusic();
        scheduleP2TitleMarquee(true);
        kickMgWaveLoop();
        kickMgGl(480);
        scheduleP2UnderSettled();
      });
    });
  }

  function commitNowPlayingFromPull(underEl) {
    if (!overlayEl) return;
    var p2El = $('phone-p2');
    if (!p2El) return;
    clearP2UnderSettled();
    if (p2OpenRafId) {
      cancelAnimationFrame(p2OpenRafId);
      p2OpenRafId = 0;
    }
    if (p2CloseTimer) {
      clearTimeout(p2CloseTimer);
      p2CloseTimer = null;
    }
    if (isReducedMotion()) {
      p2El.classList.remove('is-p2-dragging', 'is-p2-peeking');
      p2El.style.transform = '';
      openNowPlayingSheet();
      return;
    }
    if (curPhoneId !== 'p2') {
      p2ReturnPhoneId = curPhoneId === 'p3' ? 'p3' : 'p1';
    }
    curPhoneId = 'p2';
    syncMusicAmbientActive();
    syncPlaybackProgressTick();
    preloadP2AdjacentCovers();
    p2El.classList.remove('is-p2-dragging');
    void p2El.offsetWidth;
    p2El.classList.add('is-focused');
    p2El.classList.remove('is-p2-peeking');
    p2El.style.transform = '';
    if (underEl) underEl.classList.add('is-p2-open');
    syncSharedShell();
    updateP1TopScrim();
    syncNativeBarsForMusic();
    kickMgWaveLoop();
    kickMgGl(480);
    scheduleP2UnderSettled();
  }

  function dismissNowPlaying() {
    if (!overlayEl) return;
    clearP2UnderSettled();
    resetP2TitleMarquee();
    var p2El = $('phone-p2');
    if (p2OpenRafId) {
      cancelAnimationFrame(p2OpenRafId);
      p2OpenRafId = 0;
    }
    if (p2CloseTimer) {
      clearTimeout(p2CloseTimer);
      p2CloseTimer = null;
    }
    if (p2El) {
      p2El.classList.remove('is-p2-dragging', 'is-p2-peeking');
      p2El.style.transform = '';
      p2El.classList.remove('is-focused');
    }
    overlayEl.querySelectorAll('.phone.is-under-p2').forEach(function (ph) {
      ph.classList.remove('is-p2-open');
    });

    if (launchedFromFileManager) {
      if (isReducedMotion()) {
        closeMusicPlayer();
      } else {
        p2CloseTimer = setTimeout(function () {
          p2CloseTimer = null;
          closeMusicPlayer();
        }, 320);
      }
      return;
    }

    var targetId = p2ReturnPhoneId === 'p3' ? 'p3' : 'p1';
    curPhoneId = targetId;
    var targetEl = $('phone-' + targetId);
    if (targetEl) targetEl.classList.add('is-focused');
    syncMusicAmbientActive();
    syncPlaybackProgressTick();
    if (targetId === 'p1') setDockActive(0);
    else if (targetId === 'p3') setDockActive(1);
    syncSharedShell();
    updateP1TopScrim();
    syncNativeBarsForMusic();
    kickMgWaveLoop();
    kickMgGl(420);

    if (isReducedMotion()) {
      overlayEl.querySelectorAll('.phone').forEach(function (ph) {
        ph.classList.remove('is-under-p2', 'is-p2-open');
      });
    } else {
      p2CloseTimer = setTimeout(function () {
        p2CloseTimer = null;
        if (!overlayEl) return;
        overlayEl.querySelectorAll('.phone').forEach(function (ph) {
          ph.classList.remove('is-under-p2', 'is-p2-open');
        });
      }, 330);
    }
  }

  function triggerP1ListSwitch(includeRail) {
    if (isReducedMotion()) return;
    var p1PhoneEl = $('phone-p1');
    if (p1PhoneEl && p1PhoneEl.classList.contains('is-entering')) return;
    if (p1SwitchTimer) {
      clearTimeout(p1SwitchTimer);
      p1SwitchTimer = null;
    }
    var listEl = $('p1TrackList');
    var railEl = includeRail ? $('p1CuratedRail') : null;
    if (listEl) {
      listEl.classList.remove('is-switching');
      void listEl.offsetWidth;
      listEl.classList.add('is-switching');
    }
    if (railEl) {
      railEl.classList.remove('is-switching');
      void railEl.offsetWidth;
      railEl.classList.add('is-switching');
    }
    p1SwitchTimer = setTimeout(function () {
      p1SwitchTimer = null;
      if (listEl) listEl.classList.remove('is-switching');
      if (railEl) railEl.classList.remove('is-switching');
    }, 800);
  }

  function triggerP3ListSwitch() {
    if (isReducedMotion()) return;
    var p3PhoneEl = $('phone-p3');
    if (p3PhoneEl && p3PhoneEl.classList.contains('is-entering')) return;
    if (p3SwitchTimer) {
      clearTimeout(p3SwitchTimer);
      p3SwitchTimer = null;
    }
    var listEl = $('p3TrackList');
    if (!listEl) return;
    listEl.classList.remove('is-switching');
    void listEl.offsetWidth;
    listEl.classList.add('is-switching');
    p3SwitchTimer = setTimeout(function () {
      p3SwitchTimer = null;
      listEl.classList.remove('is-switching');
    }, 800);
  }

  function animateMpDockPill(mode) {
    if (isReducedMotion() || !overlayEl) return;
    var pill = $('p1DockSlidingPill');
    if (!pill) return;
    if (mpDockPillAnimTimer) {
      clearTimeout(mpDockPillAnimTimer);
      mpDockPillAnimTimer = null;
    }
    var cls = mode === 'out' ? 'is-pop-out' : 'is-pop-in';
    var opp = mode === 'out' ? 'is-pop-in' : 'is-pop-out';
    pill.classList.remove(cls, opp);
    void pill.offsetWidth;
    pill.classList.add(cls);
    mpDockPillAnimTimer = setTimeout(function () {
      mpDockPillAnimTimer = null;
      if (mode !== 'out') pill.classList.remove('is-pop-in', 'is-pop-out');
    }, mode === 'out' ? 220 : 360);
  }

  function animateMpTopbarBtns(mode) {
    if (isReducedMotion() || !overlayEl) return;
    var isOut = mode === 'out';
    var btns = [];
    if (curPhoneId === 'p3') {
      var p3Back = overlayEl.querySelector('#phone-p3 .p3-header .circle-btn');
      if (p3Back) btns.push(p3Back);
      if ($('btnP3Heart')) btns.push($('btnP3Heart'));
      if ($('btnP3TopAvatar')) btns.push($('btnP3TopAvatar'));
    } else if (curPhoneId === 'settings') {
      var stBack = overlayEl.querySelector('#phone-settings .p3-header .circle-btn');
      if (stBack) btns.push(stBack);
    } else {
      if ($('btnP1BackHub')) btns.push($('btnP1BackHub'));
      if ($('btnP1Heart')) btns.push($('btnP1Heart'));
      if ($('btnP1TopAvatar')) btns.push($('btnP1TopAvatar'));
    }
    btns = btns.filter(function (b) {
      return b && window.getComputedStyle(b).display !== 'none';
    });
    if (!btns.length) return;
    if (p1BackMorphTimer) {
      clearTimeout(p1BackMorphTimer);
      p1BackMorphTimer = null;
    }
    mgHeaderMorphMode = isOut ? 'out' : 'in';
    mgHeaderMorphStartTs = Date.now();
    kickMgGl(isOut ? 220 : 340);
    for (var i = 0; i < btns.length; i++) {
      var btn = btns[i];
      btn.classList.remove('is-morphing', 'is-morphing-out');
      btn.style.animationDelay = '';
      if (btn.id === 'btnP1BackHub') {
        btn.innerHTML = '<span class="' + (isOut ? 'mp-icon-swap-out' : 'mp-icon-swap') + '">' + MYSERVER_BACK_SVG + '</span>';
      } else if (!btn.classList.contains('p1-avatar')) {
        var svg = btn.querySelector('svg');
        if (svg) {
          var parent = svg.parentElement;
          if (parent && parent.classList && (parent.classList.contains('mp-icon-swap') || parent.classList.contains('mp-icon-swap-out'))) {
            parent.className = isOut ? 'mp-icon-swap-out' : 'mp-icon-swap';
            void parent.offsetWidth;
          } else {
            var wrap = document.createElement('span');
            wrap.className = isOut ? 'mp-icon-swap-out' : 'mp-icon-swap';
            svg.replaceWith(wrap);
            wrap.appendChild(svg);
          }
        }
      }
      void btn.offsetWidth;
      if (i > 0) btn.style.animationDelay = (i * 26) + 'ms';
      btn.classList.add(isOut ? 'is-morphing-out' : 'is-morphing');
    }
    if (!isOut) {
      p1BackMorphTimer = setTimeout(function () {
        p1BackMorphTimer = null;
        for (var j = 0; j < btns.length; j++) {
          btns[j].classList.remove('is-morphing', 'is-morphing-out');
          btns[j].style.animationDelay = '';
        }
      }, 380);
    }
  }

  function animateP1BackBtn() {
    animateMpTopbarBtns('in');
  }

  function animateMpDockIcons(mode) {
    if (isReducedMotion() || !overlayEl) return;
    if (mpDockIconMorphTimer) {
      clearTimeout(mpDockIconMorphTimer);
      mpDockIconMorphTimer = null;
    }
    var icons = overlayEl.querySelectorAll('#p1Dock .dock-item > svg, #btnP1DockSearch svg');
    var cls = mode === 'out' ? 'mp-dock-icon-morph-out' : 'mp-dock-icon-morph';
    var opp = mode === 'out' ? 'mp-dock-icon-morph' : 'mp-dock-icon-morph-out';
    for (var i = 0; i < icons.length; i++) {
      var ic = icons[i];
      ic.classList.remove(cls, opp, 'd-1', 'd-2', 'd-3', 'd-4');
      void ic.getBoundingClientRect();
      if (i > 0) ic.classList.add('d-' + Math.min(i, 4));
      ic.classList.add(cls);
    }
    if (mode !== 'out') {
      mpDockIconMorphTimer = setTimeout(function () {
        mpDockIconMorphTimer = null;
        for (var j = 0; j < icons.length; j++) {
          icons[j].classList.remove('mp-dock-icon-morph', 'mp-dock-icon-morph-out', 'd-1', 'd-2', 'd-3', 'd-4');
        }
      }, 420);
    }
  }

  function triggerScreenStagger(id, includeShell, fromOverlayOpen) {
    if (isReducedMotion()) return;
    if (id === 'p1') {
      if (p1SwitchTimer) { clearTimeout(p1SwitchTimer); p1SwitchTimer = null; }
      var p1L = $('p1TrackList');
      if (p1L) {
        p1L.classList.remove('is-switching', 'mp-reveal-content', 'mp-stagger-settled');
        p1L.dataset.enterRendered = p1L.querySelector('.track-row') ? '1' : '';
      }
      var p1R = $('p1CuratedRail');
      if (p1R) {
        p1R.classList.remove('is-switching', 'mp-stagger-settled');
        p1R.dataset.enterRendered = p1R.querySelector('.discover-card') ? '1' : '';
      }
      var p1P = $('p1PlaylistsRail');
      if (p1P) {
        p1P.classList.remove('mp-stagger-settled');
        p1P.dataset.enterRendered = p1P.querySelector('.p1-playlist-card') ? '1' : '';
      }
    } else if (id === 'p3') {
      if (p3SwitchTimer) { clearTimeout(p3SwitchTimer); p3SwitchTimer = null; }
      var p3L = $('p3TrackList');
      if (p3L) {
        p3L.classList.remove('is-switching', 'mp-reveal-content', 'mp-stagger-settled');
        p3L.dataset.enterRendered = p3L.querySelector('.track-row, .p3-album-card') ? '1' : '';
      }
    }
    var el = $('phone-' + id);
    if (el) {
      el.classList.remove('is-entering', 'is-exiting');
      var titleEls = el.querySelectorAll('#p1Greeting, #p3Heading, .p4-hero-sub');
      titleEls.forEach(function (tn) {
        tn.classList.remove('mp-text-reveal', 'is-sub', 'is-open-delay');
      });
      void el.offsetWidth;
      el.classList.add('is-entering');
      if (id === 'p1' || id === 'p3') {
        titleEls.forEach(function (tn) {
          if (tn.classList.contains('p4-hero-sub')) tn.classList.add('is-sub');
          if (fromOverlayOpen) tn.classList.add('is-open-delay');
          tn.classList.add('mp-text-reveal');
        });
      }
      var setT = function (timerRef, fn) {
        if (timerRef) clearTimeout(timerRef);
        return setTimeout(fn, 500);
      };
      var clearEnter = function () {
        el.classList.remove('is-entering');
        el.querySelectorAll('.mp-stagger-settled').forEach(function (node) {
          node.classList.remove('mp-stagger-settled');
        });
        titleEls.forEach(function (tn) {
          tn.classList.remove('mp-text-reveal', 'is-sub', 'is-open-delay');
        });
      };
      if (id === 'p1') p1EnterTimer = setT(p1EnterTimer, function () { clearEnter(); p1EnterTimer = null; });
      else if (id === 'p3') p3EnterTimer = setT(p3EnterTimer, function () { clearEnter(); p3EnterTimer = null; });
      else if (id === 'settings') p4EnterTimer = setT(p4EnterTimer, function () { clearEnter(); p4EnterTimer = null; });
    }
    if (includeShell) {
      animateMpDockIcons('in');
    }
  }

  function renderMpDockSearch(q) {
    var box = $('mpDockSearchResults');
    var countEl = $('mpSearchResCount');
    if (!box) return;
    q = String(q || '').trim().toLowerCase();
    var hits = collapseCrossSourceDuplicates(TRACKS.map(function (t, i) { return { t: t, i: i }; }).filter(function (x) {
      if (!q) return true;
      return x.t.title.toLowerCase().indexOf(q) !== -1 || x.t.artist.toLowerCase().indexOf(q) !== -1;
    }));
    dockSearchHits = hits;
    dockSearchRenderLimit = Math.min(hits.length, LIST_BATCH_SIZE);
    if (countEl) {
      countEl.textContent = q
        ? (hits.length + (hits.length === 1 ? ' match' : ' matches'))
        : ('Search Music (' + hits.length + ')');
    }
    box.innerHTML = hits.length
      ? renderBatchHtml(hits, 0, dockSearchRenderLimit, true, 'dockSearch')
      : '<div style="padding:18px;text-align:center;color:var(--ink-muted);font-size:13px">No tracks found</div>';
    if (hits.length > dockSearchRenderLimit) {
      observeSearchPreloadSentinel(box, 'dockSearch');
    }
  }

  function commitMpDockSearchExpand() {
    var cluster = $('p1DockCluster');
    if (!cluster || !mpDockSearchOpen) return;
    cluster.classList.remove('is-search-kb-wait', 'is-search-closing');
    cluster.classList.add('is-search-open');
  }

  function onKeyboardInset(effectiveLift, liftPx, isAnimating) {
    mpKbPx = Math.max(0, Number(effectiveLift) || 0);
    if (!isOverlayOpen) return;
    var isDesktop = window.matchMedia && window.matchMedia('(min-width: 880px)').matches;
    if (isDesktop) return;
    var cluster = $('p1DockCluster');
    var panel = $('mpSearchResultsPanel');
    var lift = Math.max(0, Number(liftPx) || 0);
    if (isAnimating) {
      if (cluster && (mpDockSearchOpen || cluster.classList.contains('is-search-closing'))) {
        cluster.classList.add('is-kb-animating');
        cluster.style.transform = lift > 0 ? ('translate3d(0, -' + lift + 'px, 0)') : 'translate3d(0, 0, 0)';
      }
      if (panel && panel.classList.contains('is-open')) {
        panel.classList.add('is-kb-animating');
        panel.style.transform = lift > 0 ? ('translate3d(0, -' + lift + 'px, 0) scale(1)') : 'translate3d(0, 0, 0) scale(1)';
      }
      return;
    }
    if (cluster) cluster.style.transform = '';
    if (panel) panel.style.transform = '';
    requestAnimationFrame(function () {
      if (cluster) cluster.classList.remove('is-kb-animating');
      if (panel) panel.classList.remove('is-kb-animating');
    });
    if (mpDockSearchOpen && mpKbPx > 0 && cluster && cluster.classList.contains('is-search-kb-wait')) {
      if (mpSearchExpandTimer) {
        clearTimeout(mpSearchExpandTimer);
        mpSearchExpandTimer = null;
      }
      commitMpDockSearchExpand();
    }
  }

  function syncMpDesktopSearchDock(open) {
    var cluster = $('p1DockCluster');
    var trigger = $('btnP1DockSearch');
    if (cluster) {
      if (open) {
        var accent = cluster.querySelector('.mp-dock-search-accent');
        if (accent) void accent.offsetWidth;
        cluster.classList.remove('is-search-kb-wait', 'is-search-closing');
        cluster.classList.add('is-search-open');
      } else if (!mpDockSearchOpen) {
        cluster.classList.remove('is-search-kb-wait', 'is-search-open', 'is-search-closing');
      }
    }
    if (trigger && (open || !mpDockSearchOpen)) {
      trigger.setAttribute('aria-expanded', open ? 'true' : 'false');
    }
    kickMgGl(320);
  }

  function openMpDockSearch() {
    var isDesktop = window.matchMedia && window.matchMedia('(min-width: 880px)').matches;
    if (isDesktop) {
      openMsSheet('msSearchOverlay');
      syncMpDesktopSearchDock(true);
      renderSearch('');
      setTimeout(function () { if ($('msSearchInput')) $('msSearchInput').focus(); }, 40);
      return;
    }
    hideAllMsSheets();
    var cluster = $('p1DockCluster');
    var shell = $('mpSharedShell');
    var trigger = $('btnP1DockSearch');
    var backdrop = $('mpSearchBackdrop');
    var panel = $('mpSearchResultsPanel');
    var inp = $('mpDockSearchInput');
    if (!cluster || !trigger) return;
    if (mpSearchExpandTimer) { clearTimeout(mpSearchExpandTimer); mpSearchExpandTimer = null; }
    if (mpSearchCloseTimer) { clearTimeout(mpSearchCloseTimer); mpSearchCloseTimer = null; }
    var accentEl = cluster.querySelector('.mp-dock-search-accent');
    if (accentEl) void accentEl.offsetWidth;
    mpDockSearchOpen = true;
    if (shell) shell.classList.add('is-search-active');
    trigger.setAttribute('aria-expanded', 'true');
    if (mpKbPx > 0) {
      cluster.classList.remove('is-search-kb-wait', 'is-search-closing');
      cluster.classList.add('is-search-open');
    } else {
      cluster.classList.remove('is-search-open', 'is-search-closing');
      cluster.classList.add('is-search-kb-wait');
      mpSearchExpandTimer = setTimeout(function () {
        mpSearchExpandTimer = null;
        commitMpDockSearchExpand();
      }, 320);
    }
    if (backdrop) {
      backdrop.classList.add('is-open');
      backdrop.setAttribute('aria-hidden', 'false');
    }
    renderMpDockSearch(inp ? inp.value : '');
    if (panel) {
      panel.classList.add('is-open');
      panel.setAttribute('aria-hidden', 'false');
    }
    if (inp) {
      try { inp.focus({ preventScroll: true }); } catch (_) { try { inp.focus(); } catch (__) {} }
    }
    kickMgGl(280);
  }

  function closeMpDockSearch() {
    if (!mpDockSearchOpen) return;
    mpDockSearchOpen = false;
    kickMgGl(340);
    if (mpSearchExpandTimer) { clearTimeout(mpSearchExpandTimer); mpSearchExpandTimer = null; }
    if (mpSearchCloseTimer) { clearTimeout(mpSearchCloseTimer); mpSearchCloseTimer = null; }
    var cluster = $('p1DockCluster');
    var shell = $('mpSharedShell');
    var trigger = $('btnP1DockSearch');
    var backdrop = $('mpSearchBackdrop');
    var panel = $('mpSearchResultsPanel');
    var inp = $('mpDockSearchInput');
    if (inp) {
      try { inp.blur(); } catch (_) {}
    }
    if (trigger) trigger.setAttribute('aria-expanded', 'false');
    if (shell) shell.classList.remove('is-search-active');
    if (backdrop) {
      backdrop.classList.remove('is-open');
      backdrop.setAttribute('aria-hidden', 'true');
    }
    if (panel) {
      panel.classList.remove('is-open');
      panel.setAttribute('aria-hidden', 'true');
    }
    if (cluster) {
      var hadKb = mpKbPx > 0 && !(window.matchMedia && window.matchMedia('(min-width: 880px)').matches);
      cluster.classList.remove('is-search-kb-wait', 'is-search-open');
      if (hadKb && !isReducedMotion()) {
        cluster.classList.add('is-search-closing');
        mpSearchCloseTimer = setTimeout(function () {
          mpSearchCloseTimer = null;
          cluster.classList.remove('is-kb-animating', 'is-search-closing');
          cluster.style.transform = '';
          if (panel) {
            panel.classList.remove('is-kb-animating');
            panel.style.transform = '';
          }
        }, 260);
      } else {
        cluster.classList.remove('is-kb-animating', 'is-search-closing');
        cluster.style.transform = '';
        if (panel) {
          panel.classList.remove('is-kb-animating');
          panel.style.transform = '';
        }
      }
    }
  }

  function focusPhone(id) {
    if (id === 'p2') {
      openNowPlayingSheet();
      return;
    }
    clearP2UnderSettled();
    if (mpDockSearchOpen) closeMpDockSearch();
    if (p2OpenRafId) {
      cancelAnimationFrame(p2OpenRafId);
      p2OpenRafId = 0;
    }
    if (p2CloseTimer) {
      clearTimeout(p2CloseTimer);
      p2CloseTimer = null;
    }
    var prevPhoneId = curPhoneId;
    curPhoneId = id;
    if (!overlayEl) return;
    if (screenEnterTimer) {
      clearTimeout(screenEnterTimer);
      screenEnterTimer = null;
    }
    overlayEl.querySelectorAll('.phone').forEach(function (ph) {
      ph.classList.remove('is-under-p2', 'is-p2-open', 'is-p2-dragging', 'is-p2-peeking', 'is-screen-entering');
      if (ph.id === 'phone-p2') {
        ph.style.transform = '';
        ph.classList.remove('is-focused');
      } else {
        ph.classList.toggle('is-focused', ph.id === 'phone-' + id);
      }
    });
    if (prevPhoneId !== id && !isReducedMotion()) {
      triggerScreenStagger(id, false);
    }
    syncMusicAmbientActive();
    syncPlaybackProgressTick();
    if (id === 'p1') setDockActive(0);
    else if (id === 'p3') setDockActive(1);
    syncSharedShell();
    updateP1TopScrim();
    syncNativeBarsForMusic();
    kickMgWaveLoop();
    kickMgGl(420);
  }

  async function browseServerDir(relPath) {
    if (typeof authFetch !== 'function' || typeof backendOrigin === 'undefined' || !backendOrigin) return [];
    try {
      var clean = String(relPath || '').replace(/^\/+|\/+$/g, '');
      var res = await authFetch(backendOrigin + '/api/v1/storage/browse-files?path=' + encodeURIComponent(clean));
      if (!res || !res.ok) return [];
      var data = await res.json();
      return Array.isArray(data.items) ? data.items : [];
    } catch (_) {
      return [];
    }
  }

  async function scanServerAudio() {
    if (typeof authFetch !== 'function' || typeof backendOrigin === 'undefined' || !backendOrigin) return [];
    var seen = Object.create(null);
    var visitedDirs = Object.create(null);
    var dirCovers = Object.create(null);
    var dirCoverPaths = Object.create(null);
    var out = [];

    var activeServerFolders = normalizeScanFolderList(serverScanFolders, 'server');

    // Fast single-request server-side recursive scan (no 240-folder truncation)
    try {
      var scanRes = await authFetch(backendOrigin + '/api/v1/music-library/scan', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ folders: activeServerFolders })
      });
      if (scanRes && scanRes.ok) {
        var scanData = await scanRes.json();
        if (scanData && scanData.status === 'ok' && Array.isArray(scanData.tracks)) {
          var srvCoversMap = (scanData.dir_covers && typeof scanData.dir_covers === 'object') ? scanData.dir_covers : {};
          var fastOut = [];
          for (var fi = 0; fi < scanData.tracks.length; fi++) {
            var st = scanData.tracks[fi];
            if (!st) continue;
            var sName = String(st.name || '');
            var sRel = normalizeTrackPath(st.relative_path || '', 'server').replace(/^\/+|\/+$/g, '');
            if (!sRel || !sName || sName.charAt(0) === '.' || !isAudioFile(sName) || seen[sRel]) continue;
            if (activeServerFolders.length > 0 && !isPathInScanFolders(sRel, activeServerFolders, 'server')) continue;
            seen[sRel] = true;
            var sParts = sRel.split('/').filter(Boolean);
            var sFolder = sParts.length > 1 ? sParts[sParts.length - 2] : 'Server Music';
            var sParent = getParentDir(sRel);
            var sParsed = parseTrackName(sName, sFolder, 'server');
            var sKey = 'server:' + sRel;
            var sMtime = Number(st.mtime || 0);
            var sCovPath = srvCoversMap[sParent] ? String(srvCoversMap[sParent]) : '';
            fastOut.push({
              key: sKey,
              title: sParsed.title,
              artist: sParsed.artist,
              metaArtist: sParsed.metaArtist,
              metaAlbum: '',
              albumArtist: '',
              trackNo: 0,
              discNo: 0,
              year: 0,
              tagsHydrated: false,
              format: sParsed.format,
              folder: sFolder,
              parentDir: sParent,
              path: sRel,
              size: Number(st.size) || 0,
              mtime: sMtime,
              source: 'server',
              streamUrl: buildServerStreamUrl(sRel, ''),
              coverUrl: buildTrackCoverUrl('server', sRel, sMtime, sCovPath),
              coverPath: sCovPath,
              duration: 0,
              liked: Boolean(likedSet[sKey]),
              downloaded: false,
              lyrics: []
            });
          }
          return dedupeTrackList(fastOut);
        }
      }
    } catch (_) {
      // Fall back to legacy /browse-files crawler for older backends
    }

    var recordFile = function (it, curPath) {
      var name = String(it.name || '');
      var rel = normalizeTrackPath(it.relative_path || '', 'server').replace(/^\/+|\/+$/g, '');
      if (!rel || name.charAt(0) === '.') return;
      var parent = getParentDir(rel) || curPath;
      if (isCoverImageName(name)) {
        if (!dirCovers[parent]) {
          var thumbOrigin = getDirectServerOrigin();
          var thumbUrl = thumbOrigin + '/api/v1/storage/thumbnail?path=' + encodeURIComponent(rel) + '&size=256&v=4';
          dirCovers[parent] = typeof withAuthToken === 'function' ? withAuthToken(thumbUrl) : thumbUrl;
          dirCoverPaths[parent] = rel;
        }
        return;
      }
      if (!isAudioFile(name) || seen[rel]) return;
      if (activeServerFolders.length > 0 && !isPathInScanFolders(rel, activeServerFolders, 'server')) return;
      seen[rel] = true;
      var parts = rel.split('/').filter(Boolean);
      var folder = parts.length > 1 ? parts[parts.length - 2] : 'Server Music';
      var parsed = parseTrackName(name, folder, 'server');
      var key = 'server:' + rel;
      out.push({
        key: key,
        title: parsed.title,
        artist: parsed.artist,
        metaArtist: parsed.metaArtist,
        metaAlbum: '',
        albumArtist: '',
        trackNo: 0,
        discNo: 0,
        year: 0,
        tagsHydrated: false,
        format: parsed.format,
        folder: folder,
        parentDir: parent,
        path: rel,
        size: Number(it.size) || 0,
        mtime: Number(it.mtime || it.modified || it.mtime_ms || 0),
        source: 'server',
        streamUrl: buildServerStreamUrl(rel, ''),
        coverUrl: '',
        coverPath: '',
        duration: 0,
        liked: Boolean(likedSet[key]),
        downloaded: false,
        lyrics: []
      });
    };

    var queue = [];
    if (activeServerFolders.length > 0) {
      activeServerFolders.forEach(function (f) {
        if (f) queue.push({ path: f, depth: 0 });
      });
    } else {
      var rootItems = await browseServerDir('');
      var autoMusicDirs = [];
      var depth1Candidates = [];
      rootItems.forEach(function (it) {
        if (!it) return;
        var name = String(it.name || '');
        if (!name || name.charAt(0) === '.') return;
        if (!it.is_dir) {
          recordFile(it, '');
          return;
        }
        var rel = String(it.relative_path || name).replace(/^\/+|\/+$/g, '');
        if (AUTO_SKIP_DIR_RE.test(name)) return;
        if (AUTO_MUSIC_DIR_RE.test(name)) autoMusicDirs.push(rel);
        else depth1Candidates.push(rel);
      });
      var fallbackDirs = [];
      if (depth1Candidates.length > 0) {
        var d1Batches = await Promise.all(depth1Candidates.map(async function (dirRel) {
          visitedDirs[dirRel] = true;
          return { dirRel: dirRel, items: await browseServerDir(dirRel) };
        }));
        d1Batches.forEach(function (batch) {
          batch.items.forEach(function (it) {
            if (!it) return;
            var name = String(it.name || '');
            if (!name || name.charAt(0) === '.') return;
            if (!it.is_dir) {
              recordFile(it, batch.dirRel);
              return;
            }
            var rel = String(it.relative_path || (batch.dirRel + '/' + name)).replace(/^\/+|\/+$/g, '');
            if (AUTO_SKIP_DIR_RE.test(name)) return;
            if (AUTO_MUSIC_DIR_RE.test(name)) autoMusicDirs.push(rel);
            else fallbackDirs.push({ path: rel, depth: 2 });
          });
        });
      }
      if (autoMusicDirs.length > 0) {
        autoMusicDirs.forEach(function (rel) {
          visitedDirs[rel] = false;
          queue.push({ path: rel, depth: 0 });
        });
      } else {
        queue = fallbackDirs;
      }
    }

    var dirsScanned = 0;
    var worker = async function () {
      while (queue.length > 0 && dirsScanned < SERVER_SCAN_MAX_DIRS) {
        var cur = queue.shift();
        if (!cur || !cur.path || visitedDirs[cur.path]) continue;
        visitedDirs[cur.path] = true;
        dirsScanned++;
        var items = await browseServerDir(cur.path);
        for (var j = 0; j < items.length; j++) {
          var it = items[j];
          if (!it) continue;
          var name = String(it.name || '');
          if (!name || name.charAt(0) === '.') continue;
          if (it.is_dir) {
            var relDir = normalizeTrackPath(it.relative_path || (cur.path + '/' + name), 'server').replace(/^\/+|\/+$/g, '');
            if (activeServerFolders.length > 0 && !isPathInScanFolders(relDir, activeServerFolders, 'server')) continue;
            if (cur.depth < SERVER_SCAN_MAX_DEPTH && !visitedDirs[relDir] && (activeServerFolders.length > 0 || !AUTO_SKIP_DIR_RE.test(name))) {
              queue.push({ path: relDir, depth: cur.depth + 1 });
            }
          } else {
            recordFile(it, cur.path);
          }
        }
      }
    };
    var workers = [];
    for (var w = 0; w < SERVER_SCAN_CONCURRENCY; w++) workers.push(worker());
    await Promise.all(workers);

    for (var i = 0; i < out.length; i++) {
      var p = out[i].parentDir;
      var cp = dirCoverPaths[p] || '';
      out[i].coverPath = cp;
      out[i].coverUrl = buildTrackCoverUrl('server', out[i].path, out[i].mtime, cp);
    }
    return dedupeTrackList(out);
  }

  async function scanPhoneAudio() {
    if (!IS_ANDROID_HOST) return [];
    var lf = window.MyServerAndroidBridge && window.MyServerAndroidBridge.localFiles;
    if (!lf || typeof lf.listDirAsync !== 'function') return [];
    var seen = Object.create(null);
    var visitedDirs = Object.create(null);
    var dirCovers = Object.create(null);
    var dirCoverPaths = Object.create(null);
    var roots = phoneScanFolders.length ? phoneScanFolders : PHONE_SCAN_DIRS;
    var queue = [];
    var seenRoots = Object.create(null);
    roots.forEach(function (dir) {
      var normDir = normalizeTrackPath(dir, 'phone');
      if (normDir && !seenRoots[normDir]) {
        seenRoots[normDir] = true;
        queue.push({ path: normDir, depth: 0 });
      }
    });
    var dirsScanned = 0;
    var out = [];
    while (queue.length > 0 && dirsScanned < PHONE_SCAN_MAX_DIRS) {
      var cur = queue.shift();
      if (!cur || !cur.path || visitedDirs[cur.path]) continue;
      visitedDirs[cur.path] = true;
      dirsScanned++;
      try {
        var res = await lf.listDirAsync(cur.path, false);
        var items = (res && Array.isArray(res.items)) ? res.items : [];
        items.forEach(function (it) {
          if (!it) return;
          var name = String(it.name || '');
          var p = normalizeTrackPath(it.path || '', 'phone');
          if (!p) return;
          if (it.is_dir) {
            if (cur.depth < PHONE_SCAN_MAX_DEPTH && name && name.charAt(0) !== '.' && name !== 'Android' && !visitedDirs[p]) {
              queue.push({ path: p, depth: cur.depth + 1 });
            }
            return;
          }
          if (isCoverImageName(name)) {
            if (!dirCovers[cur.path]) {
              dirCovers[cur.path] = '/_local_media?path=' + encodeURIComponent(p);
              dirCoverPaths[cur.path] = p;
            }
            return;
          }
          if (!isAudioFile(name) || seen[p]) return;
          seen[p] = true;
          var parts = p.split('/').filter(Boolean);
          var folder = parts.length > 1 ? parts[parts.length - 2] : 'Phone Music';
          var parent = getParentDir(p);
          var parsed = parseTrackName(name, folder, 'phone');
          var key = 'phone:' + p;
          out.push({
            key: key,
            title: parsed.title,
            artist: parsed.artist,
            metaArtist: parsed.metaArtist,
            metaAlbum: '',
            albumArtist: '',
            trackNo: 0,
            discNo: 0,
            year: 0,
            tagsHydrated: false,
            format: parsed.format,
            folder: folder,
            parentDir: parent,
            path: p,
            size: Number(it.size) || 0,
            mtime: Number(it.mtime || it.last_modified || it.modified || 0),
            source: 'phone',
            streamUrl: buildStreamUrlForTrack('phone', p),
            coverUrl: '',
            coverPath: '',
            duration: 0,
            liked: Boolean(likedSet[key]),
            downloaded: true,
            lyrics: []
          });
        });
      } catch (_) {}
    }
    for (var i = 0; i < out.length; i++) {
      var cp = out[i].parentDir;
      var covPath = dirCoverPaths[cp] || '';
      out[i].coverPath = covPath;
      out[i].coverUrl = buildTrackCoverUrl('phone', out[i].path, out[i].mtime, covPath);
    }
    return dedupeTrackList(out);
  }

  function renderSelectedFolderChips() {
    var box = $('msSelectedFoldersList');
    if (!box) return;
    if (!folderPickerDraft.length) {
      var hint = folderPickerSource === 'server'
        ? 'Auto mode (detects Music folders on Server)'
        : 'Default folders (Music, Download, Recordings, Podcasts, Audiobooks)';
      box.innerHTML = '<span class="ms-folder-chip is-hint">' + escapeHtml(hint) + '</span>';
      return;
    }
    box.innerHTML = folderPickerDraft.map(function (fp, i) {
      var parts = String(fp).split('/').filter(Boolean);
      var lbl = parts.length ? parts[parts.length - 1] : fp;
      return '<span class="ms-folder-chip" title="' + escapeHtml(fp) + '"><span>' + escapeHtml(lbl) + '</span><button type="button" class="ms-folder-chip-x" data-mp-folder-remove="' + i + '" aria-label="Remove folder">&times;</button></span>';
    }).join('');
  }

  async function loadFolderPickerDir(targetPath) {
    var seq = ++folderPickerSeq;
    folderPickerPath = String(targetPath || '');
    var curEl = $('msFolderCurPath');
    var upBtn = $('btnMsFolderUp');
    var addCurBtn = $('btnMsFolderAddCurrent');
    var listEl = $('msFolderBrowserList');
    var isPhone = folderPickerSource === 'phone';
    var rootLabel = isPhone ? '/storage/emulated/0' : '/';
    if (curEl) curEl.textContent = folderPickerPath || rootLabel;
    if (upBtn) upBtn.disabled = isPhone ? (!folderPickerPath || folderPickerPath === '/storage/emulated/0') : !folderPickerPath;
    if (addCurBtn) addCurBtn.hidden = !folderPickerPath || (isPhone && folderPickerPath === '/storage/emulated/0');
    if (listEl) listEl.innerHTML = '<div style="padding:18px;text-align:center;color:var(--ink-muted);font-size:13px">Loading folders...</div>';

    var dirs = [];
    if (isPhone) {
      var lf = window.MyServerAndroidBridge && window.MyServerAndroidBridge.localFiles;
      if (lf && typeof lf.listDirAsync === 'function') {
        try {
          var res = await lf.listDirAsync(folderPickerPath || '/storage/emulated/0', false);
          var items = (res && Array.isArray(res.items)) ? res.items : [];
          items.forEach(function (it) {
            if (!it || !it.is_dir || !it.path || !it.name || it.name.charAt(0) === '.') return;
            dirs.push({ name: String(it.name), path: String(it.path) });
          });
        } catch (_) {}
      }
    } else {
      var srvItems = await browseServerDir(folderPickerPath);
      srvItems.forEach(function (it) {
        if (!it || !it.is_dir || !it.name || it.name.charAt(0) === '.') return;
        var rel = normalizeTrackPath(it.relative_path || (folderPickerPath ? (folderPickerPath + '/' + it.name) : it.name), 'server').replace(/^\/+|\/+$/g, '');
        if (rel) dirs.push({ name: String(it.name), path: rel });
      });
    }
    if (seq !== folderPickerSeq || !listEl) return;
    dirs.sort(function (a, b) { return a.name.localeCompare(b.name); });
    if (!dirs.length) {
      listEl.innerHTML = '<div style="padding:18px;text-align:center;color:var(--ink-muted);font-size:13px">No subfolders here</div>';
      return;
    }
    var folderSvg = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>';
    listEl.innerHTML = dirs.map(function (d) {
      var selected = folderPickerDraft.indexOf(d.path) !== -1;
      var enc = escapeHtml(encodeURIComponent(d.path));
      return '<div class="ms-folder-row">' +
        '<button type="button" class="ms-folder-open" data-mp-folder-open="' + enc + '">' + folderSvg + '<span>' + escapeHtml(d.name) + '</span></button>' +
        '<button type="button" class="ms-folder-toggle' + (selected ? ' is-selected' : '') + '" data-mp-folder-toggle="' + enc + '" aria-label="' + (selected ? 'Remove ' : 'Select ') + escapeHtml(d.name) + '">' + (selected ? '&check;' : '+') + '</button>' +
      '</div>';
    }).join('');
  }

  function openFolderPicker(source, singleOpts) {
    folderPickerSingleOpts = (singleOpts && typeof singleOpts.onSelect === 'function') ? singleOpts : null;
    folderPickerSource = source === 'phone' ? 'phone' : 'server';
    if (folderPickerSingleOpts) {
      var initPath = normalizeTrackPath(folderPickerSingleOpts.initialPath || '', 'server').replace(/^\/+|\/+$/g, '');
      folderPickerDraft = initPath ? [initPath] : [];
    } else {
      folderPickerDraft = normalizeScanFolderList(
        folderPickerSource === 'phone' ? phoneScanFolders : serverScanFolders,
        folderPickerSource
      );
    }
    var titleEl = $('msFoldersTitle');
    var subEl = $('msFoldersSub');
    if (titleEl) {
      titleEl.textContent = folderPickerSingleOpts
        ? String(folderPickerSingleOpts.title || 'Select Server Folder')
        : (folderPickerSource === 'phone' ? 'Phone Music Folders' : 'Server Music Folders');
    }
    if (subEl) {
      subEl.textContent = folderPickerSingleOpts
        ? String(folderPickerSingleOpts.sub || 'Pick one folder then tap Save')
        : (folderPickerSource === 'phone'
          ? 'Select local storage folders to scan'
          : 'Select Server folders to scan without limits');
    }
    openMsSheet('msFoldersSheet');
    renderSelectedFolderChips();
    loadFolderPickerDir(folderPickerSource === 'phone' ? '/storage/emulated/0' : '');
  }

  async function rescanLibrary(notify, opts) {
    var forceRestart = Boolean(opts && opts.forceRestart);
    if (isScanning && !forceRestart) return;
    var myScanSeq = ++scanRunSeq;
    isScanning = true;
    failedCoverSet = Object.create(null);
    failedCoverCount = 0;
    var badge = $('profileSyncBadge');
    if (badge) badge.textContent = 'Scanning';
    renderLists();
    try {
      var prevKey = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx].key : '';
      var prevQueueKeys = queueOrder.map(function (i) { return (TRACKS[i] && TRACKS[i].key) ? TRACKS[i].key : ''; }).filter(Boolean);
      var prevOrigKeys = originalQueueOrder.map(function (i) { return (TRACKS[i] && TRACKS[i].key) ? TRACKS[i].key : ''; }).filter(Boolean);
      var prevFolderKeys = folderPlaybackQueue ? folderPlaybackQueue.map(function (i) { return (TRACKS[i] && TRACKS[i].key) ? TRACKS[i].key : ''; }).filter(Boolean) : null;
      var results = await Promise.all([scanServerAudio(), scanPhoneAudio()]);
      if (myScanSeq !== scanRunSeq) return;
      TRACKS = dedupeTrackList(results[0].concat(results[1]));
      p3DataRev++;
      p3CacheSig = '';
      curatedQuickCache = {
        server: { sig: '', indices: [] },
        phone: { sig: '', indices: [] }
      };
      if (activeQueueContext && prevQueueKeys.length) {
        var remappedQueue = remapTrackIndicesByKeys(prevQueueKeys);
        var remappedOrig = remapTrackIndicesByKeys(prevOrigKeys);
        if (remappedQueue.length) {
          queueOrder = remappedQueue;
          originalQueueOrder = remappedOrig.length ? remappedOrig : remappedQueue.slice();
        } else {
          queueOrder = TRACKS.map(function (_, i) { return i; });
          originalQueueOrder = queueOrder.slice();
          activeQueueContext = null;
          activeCuratedId = '';
          if (isShuffle && queueOrder.length > 1) applyShuffleToQueueOrder(curIdx);
        }
      } else {
        queueOrder = TRACKS.map(function (_, i) { return i; });
        originalQueueOrder = queueOrder.slice();
        if (isShuffle && queueOrder.length > 1) applyShuffleToQueueOrder(curIdx);
      }
      if (prevFolderKeys !== null) {
        var remappedFolder = remapTrackIndicesByKeys(prevFolderKeys);
        folderPlaybackQueue = remappedFolder.length ? remappedFolder : null;
      }
      curIdx = prevKey ? TRACKS.findIndex(function (t) { return t.key === prevKey; }) : -1;
      if (curIdx === -1) {
        var lp = loadLastPlayed();
        if (lp && lp.key) {
          var restoredIdx = TRACKS.findIndex(function (t) { return t.key === lp.key; });
          if (restoredIdx >= 0) {
            curIdx = restoredIdx;
            curTime = lp.time;
            pendingResumeSeek = lp.time;
          }
        }
      }
      hasScannedOnce = true;
      saveTrackCache();
      if (badge) badge.textContent = 'Online';
      if (notify) msToast('Library synced: ' + TRACKS.length + ' tracks');
      hydrateTrackTagsInBackground(TRACKS);
    } catch (_) {
      if (myScanSeq !== scanRunSeq) return;
      if (badge) badge.textContent = 'Offline';
      if (notify) msToast('Library scan failed');
    } finally {
      if (myScanSeq === scanRunSeq) {
        isScanning = false;
        renderLists();
        syncNowPlaying();
      }
    }
  }

  function msToast(msg) {
    var box = $('msToastBox');
    if (!box) return;
    var el = document.createElement('div');
    el.className = 'ms-toast-msg';
    el.textContent = msg;
    box.appendChild(el);
    setTimeout(function () { el.remove(); }, 1800);
  }

  function closeMsProfilePopover() {
    msProfilePopoverOpen = false;
    var pop = $('msProfilePopover');
    var bd = $('msProfileBackdrop');
    if (msProfileCloseTimer) { clearTimeout(msProfileCloseTimer); msProfileCloseTimer = null; }
    if (bd) {
      bd.classList.remove('is-open');
      bd.setAttribute('aria-hidden', 'true');
    }
    if (pop) {
      pop.classList.remove('is-open');
      pop.setAttribute('aria-hidden', 'true');
    }
    if (isReducedMotion()) {
      if (bd) bd.hidden = true;
      if (pop) pop.hidden = true;
      return;
    }
    msProfileCloseTimer = setTimeout(function () {
      msProfileCloseTimer = null;
      if (!msProfilePopoverOpen) {
        if (bd) bd.hidden = true;
        if (pop) pop.hidden = true;
      }
    }, 250);
  }

  function openMsProfilePopover(triggerEl) {
    if (msProfilePopoverOpen) {
      closeMsProfilePopover();
      return;
    }
    hideAllMsSheets();
    syncProfileFromHost();
    var pop = $('msProfilePopover');
    var bd = $('msProfileBackdrop');
    if (!pop) return;
    if (msProfileCloseTimer) { clearTimeout(msProfileCloseTimer); msProfileCloseTimer = null; }
    if (bd) {
      bd.hidden = false;
      bd.setAttribute('aria-hidden', 'false');
    }
    pop.hidden = false;
    pop.setAttribute('aria-hidden', 'false');
    var vw = window.innerWidth || 390;
    var vh = window.innerHeight || 844;
    var popW = Math.min(340, vw - 24);
    var popH = pop.offsetHeight || 268;
    var left = vw - popW - 16;
    var top = 66;
    var originX = popW - 22;
    var originY = -10;
    var popDx = 14;
    var popDy = -12;
    if (triggerEl && triggerEl.getBoundingClientRect) {
      var rect = triggerEl.getBoundingClientRect();
      if (vw >= 880 && triggerEl.id === 'btnP1DockProfile') {
        left = rect.right + 16;
        left = Math.max(12, Math.min(left, vw - popW - 12));
        top = Math.max(16, Math.min(rect.bottom - popH, vh - popH - 16));
      } else {
        left = rect.right - popW;
        left = Math.max(12, Math.min(left, vw - popW - 12));
        top = rect.bottom + 10;
        if (top + popH > vh - 12) {
          top = Math.max(12, rect.top - popH - 10);
        }
      }
      var trigCx = rect.left + rect.width / 2;
      var trigCy = rect.top + rect.height / 2;
      originX = Math.max(0, Math.min(popW, trigCx - left));
      originY = trigCy < top ? -8 : Math.min(popH + 8, Math.max(-8, trigCy - top));
      popDx = Math.max(-24, Math.min(24, Math.round((trigCx - (left + popW / 2)) * 0.14)));
      popDy = trigCy < top ? -14 : 14;
    }
    pop.style.left = Math.round(left) + 'px';
    pop.style.right = 'auto';
    pop.style.top = Math.round(top) + 'px';
    pop.style.setProperty('--pop-origin', Math.round(originX) + 'px ' + Math.round(originY) + 'px');
    pop.style.setProperty('--pop-dx', popDx + 'px');
    pop.style.setProperty('--pop-dy', popDy + 'px');
    msProfilePopoverOpen = true;
    void pop.offsetWidth;
    if (bd) bd.classList.add('is-open');
    pop.classList.add('is-open');
  }

  var msAlbumMarqueeTimer = null;

  function resetAlbumTitleMarquee() {
    if (msAlbumMarqueeTimer) { clearTimeout(msAlbumMarqueeTimer); msAlbumMarqueeTimer = null; }
    var wrap = $('msAlbumTitleWrap');
    if (!wrap) return;
    wrap.classList.remove('is-marquee-run');
    wrap.style.removeProperty('--ms-mq-shift');
    wrap.style.removeProperty('--ms-mq-dur');
  }

  function measureAlbumTitleMarquee() {
    resetAlbumTitleMarquee();
    var wrap = $('msAlbumTitleWrap');
    var titleEl = $('msAlbumTitle');
    if (!wrap || !titleEl) return;
    var overflow = Math.ceil(wrap.scrollWidth - wrap.clientWidth);
    if (overflow <= 4 || isReducedMotion()) return;
    var shift = overflow + 6;
    var dur = Math.max(4.5, Math.min(14, (shift + 28) / 34));
    wrap.style.setProperty('--ms-mq-shift', '-' + shift + 'px');
    wrap.style.setProperty('--ms-mq-dur', dur.toFixed(2) + 's');
    msAlbumMarqueeTimer = setTimeout(function () {
      msAlbumMarqueeTimer = null;
      var sheetEl = $('msAlbumSheet');
      if (!sheetEl || sheetEl.hidden || !sheetEl.classList.contains('is-open')) return;
      wrap.classList.add('is-marquee-run');
    }, 1100);
  }

  function resetTrackTitleMarquee() {
    if (msTrackMarqueeTimer) {
      clearTimeout(msTrackMarqueeTimer);
      msTrackMarqueeTimer = null;
    }
    var wrap = $('msTrackTitleWrap');
    if (!wrap) return;
    wrap.classList.remove('is-marquee-run');
    wrap.style.removeProperty('--ms-mq-shift');
    wrap.style.removeProperty('--ms-mq-dur');
  }

  function measureTrackTitleMarquee() {
    resetTrackTitleMarquee();
    var wrap = $('msTrackTitleWrap');
    var titleEl = $('msTrackTitle');
    if (!wrap || !titleEl) return;
    var overflow = Math.ceil(wrap.scrollWidth - wrap.clientWidth);
    if (overflow <= 4) return;
    if (isReducedMotion()) return;
    var shift = overflow + 6;
    var dur = Math.max(4.5, Math.min(14, (shift + 28) / 34));
    wrap.style.setProperty('--ms-mq-shift', '-' + shift + 'px');
    wrap.style.setProperty('--ms-mq-dur', dur.toFixed(2) + 's');
    msTrackMarqueeTimer = setTimeout(function () {
      msTrackMarqueeTimer = null;
      var sheetEl = $('msTrackSheet');
      if (!sheetEl || sheetEl.hidden || !sheetEl.classList.contains('is-open')) return;
      wrap.classList.add('is-marquee-run');
    }, 1100);
  }

  function hideMsConfirmImmediate() {
    msConfirmOpen = false;
    msConfirmCallbacks = null;
    if (msConfirmOpenRafId) {
      cancelAnimationFrame(msConfirmOpenRafId);
      msConfirmOpenRafId = 0;
    }
    if (msConfirmCloseTimer) {
      clearTimeout(msConfirmCloseTimer);
      msConfirmCloseTimer = null;
    }
    var bd = $('msConfirmBackdrop');
    var dlg = $('msConfirmDialog');
    if (bd) {
      bd.classList.remove('is-open');
      bd.hidden = true;
      bd.setAttribute('aria-hidden', 'true');
    }
    if (dlg) {
      dlg.classList.remove('is-open');
      dlg.hidden = true;
    }
  }

  function openMsConfirm(opts) {
    hideMsConfirmImmediate();
    var bd = $('msConfirmBackdrop');
    var dlg = $('msConfirmDialog');
    if (!bd || !dlg) {
      if (opts && typeof opts.onConfirm === 'function') opts.onConfirm();
      return;
    }
    var titleEl = $('msConfirmTitle');
    var descEl = $('msConfirmDesc');
    var okBtn = $('btnMsConfirmOk');
    var cancelBtn = $('btnMsConfirmCancel');
    if (titleEl) titleEl.textContent = (opts && opts.title) ? opts.title : 'Are you sure?';
    if (descEl) descEl.textContent = (opts && opts.desc) ? opts.desc : '';
    if (okBtn) okBtn.textContent = (opts && opts.confirmText) ? opts.confirmText : 'Remove';
    if (cancelBtn) cancelBtn.textContent = (opts && opts.cancelText) ? opts.cancelText : 'Cancel';
    msConfirmCallbacks = {
      onConfirm: (opts && typeof opts.onConfirm === 'function') ? opts.onConfirm : null,
      onCancel: (opts && typeof opts.onCancel === 'function') ? opts.onCancel : null
    };
    msConfirmOpen = true;
    bd.hidden = false;
    bd.setAttribute('aria-hidden', 'false');
    dlg.hidden = false;
    if (isReducedMotion()) {
      bd.classList.add('is-open');
      dlg.classList.add('is-open');
      return;
    }
    msConfirmOpenRafId = requestAnimationFrame(function () {
      msConfirmOpenRafId = requestAnimationFrame(function () {
        msConfirmOpenRafId = 0;
        if (!msConfirmOpen) return;
        bd.classList.add('is-open');
        dlg.classList.add('is-open');
      });
    });
  }

  function closeMsConfirm(confirmed) {
    if (!msConfirmOpen) return;
    var cbs = msConfirmCallbacks;
    msConfirmOpen = false;
    msConfirmCallbacks = null;
    if (msConfirmOpenRafId) {
      cancelAnimationFrame(msConfirmOpenRafId);
      msConfirmOpenRafId = 0;
    }
    if (msConfirmCloseTimer) {
      clearTimeout(msConfirmCloseTimer);
      msConfirmCloseTimer = null;
    }
    var bd = $('msConfirmBackdrop');
    var dlg = $('msConfirmDialog');
    if (bd) {
      bd.classList.remove('is-open');
      bd.setAttribute('aria-hidden', 'true');
    }
    if (dlg) dlg.classList.remove('is-open');
    var finish = function () {
      msConfirmCloseTimer = null;
      if (!msConfirmOpen) {
        if (bd) bd.hidden = true;
        if (dlg) dlg.hidden = true;
      }
      if (cbs) {
        if (confirmed && cbs.onConfirm) cbs.onConfirm();
        else if (!confirmed && cbs.onCancel) cbs.onCancel();
      }
    };
    if (isReducedMotion()) {
      finish();
      return;
    }
    msConfirmCloseTimer = setTimeout(finish, 180);
  }

  function hasOpenSheet() {
    if (msConfirmOpen) return true;
    if (msProfilePopoverOpen) return true;
    for (var i = 0; i < SHEET_IDS.length; i++) {
      var el = $(SHEET_IDS[i]);
      if (el && !el.hidden && el.classList.contains('is-open')) return true;
    }
    return false;
  }

  function hideAllMsSheets() {
    hideMsConfirmImmediate();
    resetTrackTitleMarquee();
    resetAlbumTitleMarquee();
    stopGmPollTimer();
    resetActiveQueueDrag(false);
    msProfilePopoverOpen = false;
    if (msProfileCloseTimer) { clearTimeout(msProfileCloseTimer); msProfileCloseTimer = null; }
    var pPop = $('msProfilePopover');
    var pBd = $('msProfileBackdrop');
    if (pPop) { pPop.classList.remove('is-open'); pPop.hidden = true; pPop.setAttribute('aria-hidden', 'true'); }
    if (pBd) { pBd.classList.remove('is-open'); pBd.hidden = true; pBd.setAttribute('aria-hidden', 'true'); }
    if (sheetOpenRafId) {
      cancelAnimationFrame(sheetOpenRafId);
      sheetOpenRafId = 0;
    }
    if (sheetCloseTimer) {
      clearTimeout(sheetCloseTimer);
      sheetCloseTimer = null;
    }
    if (queuePreloadObserver) {
      queuePreloadObserver.disconnect();
      queuePreloadObserver = null;
    }
    if (albumPreloadObserver) {
      albumPreloadObserver.disconnect();
      albumPreloadObserver = null;
    }
    var bd = $('msSheetBackdrop');
    if (bd) {
      bd.classList.remove('is-open');
      bd.hidden = true;
    }
    SHEET_IDS.forEach(function (id) {
      var el = $(id);
      if (el) {
        el.classList.remove('is-open');
        el.hidden = true;
      }
    });
    syncMpDesktopSearchDock(false);
  }

  function closeAllMsSheets() {
    hideMsConfirmImmediate();
    resetTrackTitleMarquee();
    resetActiveQueueDrag(false);
    playlistTargetIdx = -1;
    detailsTargetIdx = -1;
    if (msProfilePopoverOpen) closeMsProfilePopover();
    if (sheetOpenRafId) {
      cancelAnimationFrame(sheetOpenRafId);
      sheetOpenRafId = 0;
    }
    if (sheetCloseTimer) {
      clearTimeout(sheetCloseTimer);
      sheetCloseTimer = null;
    }
    if (queuePreloadObserver) {
      queuePreloadObserver.disconnect();
      queuePreloadObserver = null;
    }
    if (albumPreloadObserver) {
      albumPreloadObserver.disconnect();
      albumPreloadObserver = null;
    }
    var bd = $('msSheetBackdrop');
    if (bd) bd.classList.remove('is-open');
    SHEET_IDS.forEach(function (id) {
      var el = $(id);
      if (el) el.classList.remove('is-open');
    });
    syncMpDesktopSearchDock(false);
    setDockActive(curPhoneId === 'p3' ? 1 : 0);
    if (isReducedMotion()) {
      if (bd) bd.hidden = true;
      SHEET_IDS.forEach(function (id) {
        var el = $(id);
        if (el) el.hidden = true;
      });
      return;
    }
    sheetCloseTimer = setTimeout(function () {
      sheetCloseTimer = null;
      var anyOpen = false;
      SHEET_IDS.forEach(function (id) {
        var el = $(id);
        if (!el) return;
        if (el.classList.contains('is-open')) anyOpen = true;
        else el.hidden = true;
      });
      if (bd && !anyOpen) bd.hidden = true;
    }, 280);
  }

  function openMsSheet(id) {
    hideAllMsSheets();
    var el = $(id);
    if (!el) return;
    var bd = $('msSheetBackdrop');
    if (bd) bd.hidden = false;
    el.hidden = false;
    if (id === 'msMoreSheet') {
      var t = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
      var subEl = $('msMoreTrackSub');
      if (subEl) subEl.textContent = t ? (t.title + ' \u00B7 ' + (t.source === 'phone' ? 'Phone' : 'Server')) : 'My-Server Music';
      var eqBadge = $('menuEqBadge');
      if (eqBadge) eqBadge.textContent = eqPreset;
      var timerBadge = $('menuTimerBadge');
      if (timerBadge) timerBadge.textContent = sleepMode === 'countdown' ? fmt(sleepRemaining) : (sleepMode === 'eot' ? 'End' : playbackSpeed + 'x');
      var qBadge = $('menuQueueBadge');
      if (qBadge) qBadge.textContent = String(queueOrder.length);
      var cacheBadge = $('menuCacheBadge');
      if (cacheBadge) cacheBadge.textContent = (t && (t.downloaded || t.source === 'phone')) ? 'Offline' : 'Cache';
      var plBadge = $('menuPlBadge');
      if (plBadge) plBadge.textContent = String(msPlaylists.length);
    } else if (id === 'msLyricsSheet') {
      var lyrTrack = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
      if (lyrTrack && !lyricsStateByKey[lyrTrack.key]) {
        fetchLyricsForTrack(lyrTrack, {});
      }
      renderFullLyrics();
    } else if (id === 'msLyricsProvidersSheet') {
      var lpTrack = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
      renderLyricsProvidersSheet();
      if (lpTrack && !lyricsStateByKey[lpTrack.key]) {
        fetchLyricsForTrack(lpTrack, {});
      }
    } else if (id === 'msEqSheet') {
      renderEqControls();
    } else if (id === 'msQueueSheet') {
      queueRenderLimit = LIST_BATCH_SIZE;
      renderQueueSheet({ preserveScroll: false });
    } else if (id === 'msCastSheet') {
      connectMusicSyncWs();
      renderCastSheet();
    } else if (id === 'msPlaylistsSheet') {
      renderPlaylistsSheet();
    } else if (id === 'msDetailsSheet') {
      renderDetailsSheet();
    } else if (id === 'msEditMetaSheet') {
      renderEditMetaSheet();
    }
    if (isReducedMotion()) {
      if (bd) bd.classList.add('is-open');
      el.classList.add('is-open');
      if (id === 'msQueueSheet' && !el.hidden) {
        centerActiveQueueRow($('msQueueList'));
      } else if (id === 'msTrackSheet' && !el.hidden) {
        measureTrackTitleMarquee();
      }
      return;
    }
    sheetOpenRafId = requestAnimationFrame(function () {
      sheetOpenRafId = requestAnimationFrame(function () {
        sheetOpenRafId = 0;
        if (bd && !bd.hidden) bd.classList.add('is-open');
        if (!el.hidden) {
          el.classList.add('is-open');
          if (id === 'msQueueSheet') {
            centerActiveQueueRow($('msQueueList'));
          } else if (id === 'msTrackSheet') {
            measureTrackTitleMarquee();
          }
        }
      });
    });
  }

  function renderFullLyrics() {
    var t = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
    var titleEl = $('lyricsSheetTitle');
    var subEl = $('lyricsSheetSub');
    var timingLbl = $('btnLyricsTimingVal');
    var box = $('msLyricsScroll');
    var st = getTrackLyricsState(t);
    if (titleEl) titleEl.textContent = t ? t.title : 'Lyrics';
    if (subEl) {
      if (!t) subEl.textContent = 'No track selected';
      else if (st && st.loading) subEl.textContent = (t.artist || '') + ' \u00B7 Searching providers...';
      else if (st && st.activeProvider) {
        subEl.textContent = (t.artist || '') + ' \u00B7 ' + providerDisplayName(st.activeProvider) + (st.isSynced ? ' \u00B7 Synced' : ' \u00B7 Plain');
      } else subEl.textContent = t.artist || 'No lyrics found';
    }
    if (timingLbl) {
      var off = (st && st.timingOffsetMs) ? st.timingOffsetMs : 0;
      timingLbl.textContent = off === 0 ? 'Timing' : formatOffsetMs(off);
    }
    if (!box) return;
    if (!t) {
      box.innerHTML = renderEmptyHtml('No track selected', 'Play a song to view synced lyrics.', false);
      return;
    }
    if (st && st.loading) {
      box.innerHTML = '<div class="ms-lyrics-skel" aria-label="Loading lyrics"><i></i><i></i><i></i><i></i><i></i><i></i><i></i><i></i></div>';
      return;
    }
    var parsed = (st && st.parsed && st.parsed.lines.length) ? st.parsed : null;
    if (!parsed) {
      box.innerHTML = renderEmptyHtml('No lyrics found', 'Tap Providers to edit the search query or retry other sources.', false);
      return;
    }
    lyricsLastActiveLineIdx = -1;
    if (!parsed.isSynced) {
      box.innerHTML = parsed.lines.map(function (ln, i) {
        var disp = formatLyricDisplay(st, i, ln.text);
        return '<div class="ms-lyric-item is-plain">' + escapeHtml(disp.main) + (disp.sub ? ('<span class="ms-lyric-rom">' + escapeHtml(disp.sub) + '</span>') : '') + '</div>';
      }).join('');
      return;
    }
    var active = findActiveLyricIdx(parsed, curTime, st.timingOffsetMs || 0);
    lyricsLastActiveLineIdx = active;
    box.innerHTML = parsed.lines.map(function (ln, i) {
      var sec = Math.max(0, (ln.timeMs + (st.timingOffsetMs || 0)) / 1000);
      var disp = formatLyricDisplay(st, i, ln.text);
      return '<button type="button" class="ms-lyric-item ' + (i === active ? 'is-active' : '') + '" data-seek-sec="' + sec.toFixed(2) + '">' + escapeHtml(disp.main) + (disp.sub ? ('<span class="ms-lyric-rom">' + escapeHtml(disp.sub) + '</span>') : '') + '</button>';
    }).join('');
  }

  function renderLyricsProvidersSheet() {
    var t = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
    var st = getTrackLyricsState(t);
    setImgWithFallback($('msLpArt'), $('msLpArtBox') ? $('msLpArtBox').querySelector('.mp-art-fallback') : null, t ? (t.coverUrl || '') : '', t ? t.title : '');
    if ($('msLpTitle')) $('msLpTitle').textContent = t ? t.title : 'Lyrics Providers';
    if ($('msLpSub')) $('msLpSub').textContent = t ? (t.artist || 'Unknown Artist') : 'Select a song';
    var qInp = $('msLyricsQueryInput');
    if (qInp && document.activeElement !== qInp) {
      qInp.value = (st && st.queryUsed) ? st.queryUsed : (t ? ((t.artist && t.artist !== 'Unknown Artist' ? t.artist + ' ' : '') + (t.title || '')) : '');
    }
    var valEl = $('msLyricsTimingVal');
    if (valEl) valEl.textContent = formatOffsetMs(st ? st.timingOffsetMs : 0);
    var listEl = $('msLyricsProviderList');
    if (!listEl) return;
    if (!t) {
      listEl.innerHTML = renderEmptyHtml('No track playing', 'Play a song first to choose a lyrics provider.', false);
      return;
    }
    if (st && st.loading) {
      listEl.innerHTML = '<div class="ms-lyrics-skel" aria-label="Searching providers"><i></i><i></i><i></i><i></i><i></i></div>';
      return;
    }
    var list = (st && Array.isArray(st.providers) && st.providers.length)
      ? st.providers
      : LYRICS_PROVIDER_DEFS.filter(function (d) { return lyricsConfig.enabled_providers.indexOf(d.id) !== -1; }).map(function (d) {
          return { id: d.id, name: d.name, status: 'not_found', is_synced: false, is_current: false, note: 'Not searched yet' };
        });
    var checkSvg = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>';
    var xSvg = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>';
    var noteSvg = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="2.5"/><circle cx="18" cy="16" r="2.5"/></svg>';
    listEl.innerHTML = list.map(function (p) {
      var found = p.status === 'found';
      var cur = Boolean(p.is_current && found);
      var cls = 'ms-lp-row' + (cur ? ' is-current' : (found ? ' is-available' : ''));
      var ico = cur ? checkSvg : (found ? noteSvg : xSvg);
      var sub = cur ? 'Current provider' : (found ? 'Tap to switch' : (p.note || 'Lyrics not found'));
      var badge = found ? ('<span class="ms-lp-badge">' + (p.is_synced ? 'Synced' : 'Plain') + '</span>') : '';
      return '<button type="button" class="' + cls + '" data-lyrics-pick="' + escapeHtml(p.id) + '"' + (found ? '' : ' disabled') + '>' +
        '<span class="ms-lp-ico" aria-hidden="true">' + ico + '</span>' +
        '<span class="ms-lp-copy"><span class="ms-lp-name">' + escapeHtml(p.name || p.id) + '</span><span class="ms-lp-sub">' + escapeHtml(sub) + '</span></span>' +
        badge +
      '</button>';
    }).join('');
  }

  function renderEqControls() {
    var prBox = $('msEqPresets');
    if (prBox) {
      prBox.innerHTML = Object.keys(EQ_PRESETS).map(function (name) {
        return '<button type="button" class="chip ' + (eqPreset === name ? 'is-lime' : '') + '" data-ms-preset="' + escapeHtml(name) + '">' + escapeHtml(name) + '</button>';
      }).join('');
    }
    var g = $('msEqBands');
    if (g) {
      g.classList.toggle('is-disabled', !eqEnabled);
      g.innerHTML = EQ_LABELS.map(function (lbl, i) {
        var v = eqBands[i];
        return '<div class="ms-eq-band"><span class="ms-eq-db" id="msEqDb' + i + '">' + (v > 0 ? '+' : '') + v + '</span>' +
          '<div class="ms-eq-slot"><input type="range" class="ms-eq-range" min="-12" max="12" step="1" value="' + v + '" data-ms-band="' + i + '" aria-label="Band ' + lbl + '"></div>' +
          '<span class="ms-eq-freq">' + lbl + '</span></div>';
      }).join('');
    }
    var bassEl = $('msBassVal');
    if (bassEl) bassEl.textContent = '+' + bassBoost + ' dB';
  }

  function fisherYatesShuffle(arr) {
    for (var i = arr.length - 1; i > 0; i--) {
      var j = Math.floor(Math.random() * (i + 1));
      var tmp = arr[i];
      arr[i] = arr[j];
      arr[j] = tmp;
    }
    return arr;
  }

  function updateQueueSubLabel(loadedCount, totalCount) {
    var pillEl = $('msQueueCountPill');
    if (pillEl) pillEl.textContent = String(totalCount || 0);
    var subEl = $('msQueueSub');
    if (!subEl) return;
    var ctxPrefix = isInListenTogetherRoom()
      ? ('Room Queue' + (syncRoom && syncRoom.room_name ? (' \u00B7 ' + syncRoom.room_name) : '') + ' \u00B7 ')
      : ((activeQueueContext && activeQueueContext.title) ? (activeQueueContext.title + ' \u00B7 ') : '');
    if (!totalCount) {
      subEl.textContent = ctxPrefix + '0 tracks \u00B7 Drag handle to reorder';
      return;
    }
    subEl.textContent = ctxPrefix + (loadedCount < totalCount ? (loadedCount + ' / ' + totalCount) : String(totalCount))
      + (totalCount === 1 ? ' track' : ' tracks') + ' \u00B7 Drag handle to reorder';
  }

  function renderQueueRowHtml(tr, ti, qi) {
    var coverSrc = getActiveCoverUrl(tr);
    var thumbHtml = coverSrc
      ? '<img src="' + escapeHtml(coverSrc) + '" alt="' + escapeHtml(tr.title) + '" loading="lazy" decoding="async" /><span class="mp-art-fallback" hidden>' + NOTE_ICON_SVG + '</span>'
      : '<span class="mp-art-fallback">' + NOTE_ICON_SVG + '</span>';
    return '<div class="ms-queue-row' + (ti === curIdx ? ' is-playing' : '') + '" data-qi="' + qi + '">' +
      '<button type="button" class="ms-drag-handle" aria-label="Reorder ' + escapeHtml(tr.title) + '">' +
        '<svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="9" cy="6" r="1.5"/><circle cx="15" cy="6" r="1.5"/><circle cx="9" cy="12" r="1.5"/><circle cx="15" cy="12" r="1.5"/><circle cx="9" cy="18" r="1.5"/><circle cx="15" cy="18" r="1.5"/></svg>' +
      '</button>' +
      '<span class="ms-q-num" aria-hidden="true">' + (qi + 1) + '</span>' +
      '<div class="ms-q-thumb">' + thumbHtml + '</div>' +
      '<button type="button" class="track-hit" data-play-idx="' + ti + '" style="flex:1;min-width:0">' +
        '<div class="track-info"><div class="track-name" style="color:' + (ti === curIdx ? 'var(--brand-green)' : 'var(--ink)') + '">' + escapeHtml(tr.title) + '</div><div class="track-sub">' + escapeHtml(tr.artist) + '</div></div>' +
      '</button>' +
      '<button type="button" class="ms-q-remove" data-q-remove="' + qi + '" aria-label="Remove"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button>' +
    '</div>';
  }

  function renderQueueBatchHtml(start, end) {
    var html = '';
    var safeEnd = Math.min(queueOrder.length, end);
    var hasMore = safeEnd < queueOrder.length;
    var triggerIdx = hasMore ? Math.max(start, safeEnd - (LIST_BATCH_SIZE - LIST_PRELOAD_AT) - 1) : -1;
    for (var qi = start; qi < safeEnd; qi++) {
      var ti = queueOrder[qi];
      var tr = TRACKS[ti];
      if (tr) html += renderQueueRowHtml(tr, ti, qi);
      if (qi === triggerIdx) {
        html += '<div class="mp-preload-sentinel" data-mp-batch="queue" aria-hidden="true"></div>';
      }
    }
    return html;
  }

  function observeQueuePreloadSentinel() {
    var list = $('msQueueList');
    if (!list) return;
    if (queuePreloadObserver) {
      queuePreloadObserver.disconnect();
      queuePreloadObserver = null;
    }
    var sentinel = list.querySelector('.mp-preload-sentinel[data-mp-batch="queue"]');
    if (!sentinel || typeof IntersectionObserver !== 'function') return;
    queuePreloadObserver = new IntersectionObserver(function (entries) {
      for (var i = 0; i < entries.length; i++) {
        if (entries[i].isIntersecting) {
          appendNextQueueBatch();
          break;
        }
      }
    }, { root: list, rootMargin: '180px 0px' });
    queuePreloadObserver.observe(sentinel);
  }

  function appendNextQueueBatch() {
    var list = $('msQueueList');
    if (!list || queueRenderLimit >= queueOrder.length) return;
    var oldSentinel = list.querySelector('.mp-preload-sentinel[data-mp-batch="queue"]');
    if (oldSentinel) oldSentinel.remove();
    var start = queueRenderLimit;
    var nextLimit = Math.min(queueOrder.length, start + LIST_BATCH_SIZE);
    queueRenderLimit = nextLimit;
    list.insertAdjacentHTML('beforeend', renderQueueBatchHtml(start, nextLimit));
    updateQueueSubLabel(nextLimit, queueOrder.length);
    observeQueuePreloadSentinel();
  }

  function resetActiveQueueDrag(commit) {
    if (typeof activeQueueDragCleanup === 'function') {
      var fn = activeQueueDragCleanup;
      activeQueueDragCleanup = null;
      fn(Boolean(commit));
    }
    if (queueDragDropTimer) {
      clearTimeout(queueDragDropTimer);
      queueDragDropTimer = null;
    }
    isQueueDragging = false;
    pendingQueueRerender = false;
    if (typeof document !== 'undefined' && document.body) {
      document.body.classList.remove('is-queue-dragging');
    }
    if (typeof document !== 'undefined' && document.querySelectorAll) {
      document.querySelectorAll('.ms-queue-drag-ghost').forEach(function (g) {
        if (g && g.parentNode) g.parentNode.removeChild(g);
      });
    }
    var listEl = $('msQueueList');
    if (listEl) {
      listEl.classList.remove('is-dragging-queue');
      listEl.querySelectorAll('.ms-queue-row.is-drag-placeholder').forEach(function (r) {
        r.classList.remove('is-drag-placeholder');
      });
    }
  }

  function bindQueueDragDelegation(list) {
    if (!list || queueDragBound) return;
    queueDragBound = true;
    list.addEventListener('pointerdown', function (e) {
      if (e.pointerType === 'mouse' && e.button !== 0) return;
      var h = e.target && e.target.closest ? e.target.closest('.ms-drag-handle') : null;
      if (!h || !list.contains(h)) return;
      var row = h.closest('.ms-queue-row');
      if (!row) return;
      e.preventDefault();
      resetActiveQueueDrag(false);
      var from = Array.prototype.indexOf.call(list.querySelectorAll('.ms-queue-row'), row);
      if (from < 0) return;

      var activePtrId = e.pointerId;
      var baseRect = row.getBoundingClientRect();
      var startY = e.clientY;
      var lastClientY = e.clientY;
      var lastSwapTs = 0;
      var autoScrollRaf = 0;
      var finished = false;

      var ghost = row.cloneNode(true);
      ghost.removeAttribute('id');
      if (ghost.querySelectorAll) {
        ghost.querySelectorAll('[id]').forEach(function (el) { el.removeAttribute('id'); });
      }
      ghost.classList.remove('is-drag-placeholder', 'is-drop');
      ghost.classList.add('ms-queue-drag-ghost');
      ghost.style.setProperty('--ghost-w', Math.round(baseRect.width) + 'px');
      ghost.style.setProperty('--ghost-h', Math.round(baseRect.height) + 'px');
      ghost.style.left = Math.round(baseRect.left) + 'px';
      ghost.style.top = Math.round(baseRect.top) + 'px';
      ghost.style.width = Math.round(baseRect.width) + 'px';
      ghost.style.height = Math.round(baseRect.height) + 'px';
      ghost.style.transform = 'translate3d(0, 0, 0) scale(1.02)';
      (overlayEl || document.body).appendChild(ghost);

      isQueueDragging = true;
      row.classList.add('is-drag-placeholder');
      list.classList.add('is-dragging-queue');
      if (document.body) document.body.classList.add('is-queue-dragging');
      try {
        if (list.setPointerCapture && activePtrId !== undefined) {
          list.setPointerCapture(activePtrId);
        }
      } catch (_) {}

      var reorderByClientY = function (clientY, force) {
        var now = Date.now();
        if (!force && now - lastSwapTs < 36) return;
        var siblings = list.querySelectorAll('.ms-queue-row:not(.is-drag-placeholder)');
        for (var i = 0; i < siblings.length; i++) {
          var sib = siblings[i];
          var sr = sib.getBoundingClientRect();
          var mid = sr.top + sr.height / 2;
          if (clientY < mid - 6) {
            if (row.nextElementSibling !== sib) {
              list.insertBefore(row, sib);
              lastSwapTs = now;
            }
            return;
          }
          if (clientY <= mid + 6) {
            return;
          }
        }
        var lastSib = siblings.length ? siblings[siblings.length - 1] : null;
        if (lastSib && lastSib.nextElementSibling !== row) {
          var sentinel = list.querySelector('.mp-preload-sentinel');
          if (sentinel) list.insertBefore(row, sentinel);
          else list.appendChild(row);
          lastSwapTs = now;
        }
      };

      var stepAutoScroll = function () {
        autoScrollRaf = 0;
        if (finished || !isQueueDragging) return;
        var listRect = list.getBoundingClientRect();
        var edge = 44;
        var delta = 0;
        if (lastClientY < listRect.top + edge) {
          delta = -Math.max(2, Math.round((listRect.top + edge - lastClientY) * 0.22));
        } else if (lastClientY > listRect.bottom - edge) {
          delta = Math.max(2, Math.round((lastClientY - (listRect.bottom - edge)) * 0.22));
        }
        if (delta !== 0) {
          list.scrollTop += delta;
          reorderByClientY(lastClientY, false);
          autoScrollRaf = requestAnimationFrame(stepAutoScroll);
        }
      };

      var onWindowMove = function (ev) {
        if (finished) return;
        if (ev && ev.pointerId !== undefined && activePtrId !== undefined && ev.pointerId !== activePtrId) return;
        if (ev && ev.cancelable) ev.preventDefault();
        lastClientY = ev.clientY;
        var dy = ev.clientY - startY;
        ghost.style.transform = 'translate3d(0, ' + dy.toFixed(1) + 'px, 0) scale(1.02)';
        reorderByClientY(ev.clientY, false);
        if (!autoScrollRaf) {
          var lr = list.getBoundingClientRect();
          if (lastClientY < lr.top + 44 || lastClientY > lr.bottom - 44) {
            autoScrollRaf = requestAnimationFrame(stepAutoScroll);
          }
        }
      };

      var onTouchBlock = function (ev) {
        if (isQueueDragging && ev && ev.cancelable) {
          ev.preventDefault();
        }
      };

      var finishDrag = function (commit) {
        if (finished) return;
        finished = true;
        if (activeQueueDragCleanup === finishDrag) activeQueueDragCleanup = null;
        if (autoScrollRaf) { cancelAnimationFrame(autoScrollRaf); autoScrollRaf = 0; }
        window.removeEventListener('pointermove', onWindowMove);
        window.removeEventListener('pointerup', onWindowEnd);
        window.removeEventListener('pointercancel', onWindowCancel);
        window.removeEventListener('touchmove', onTouchBlock);
        window.removeEventListener('blur', onWindowCancel);
        document.removeEventListener('visibilitychange', onVisibilityCancel);
        try {
          if (list.hasPointerCapture && list.releasePointerCapture && activePtrId !== undefined && list.hasPointerCapture(activePtrId)) {
            list.releasePointerCapture(activePtrId);
          }
        } catch (_) {}
        if (document.body) document.body.classList.remove('is-queue-dragging');
        list.classList.remove('is-dragging-queue');
        var over = Array.prototype.indexOf.call(list.querySelectorAll('.ms-queue-row'), row);

        var finalize = function () {
          if (queueDragDropTimer) {
            clearTimeout(queueDragDropTimer);
            queueDragDropTimer = null;
          }
          if (ghost && ghost.parentNode) ghost.parentNode.removeChild(ghost);
          row.classList.remove('is-drag-placeholder');
          isQueueDragging = false;
          if (commit && from !== over && from >= 0 && from < queueOrder.length && over >= 0 && over < queueOrder.length) {
            var moved = queueOrder.splice(from, 1)[0];
            queueOrder.splice(over, 0, moved);
            if (!isShuffle) originalQueueOrder = queueOrder.slice();
            pendingQueueRerender = false;
            renderQueueSheet({ preserveScroll: true, force: true });
            pushRoomQueueSync();
            msToast('Queue updated');
          } else if (pendingQueueRerender) {
            pendingQueueRerender = false;
            renderQueueSheet({ preserveScroll: true, force: true });
          }
        };

        if (commit && ghost && ghost.parentNode && !isReducedMotion()) {
          var destRect = row.getBoundingClientRect();
          var finalDy = destRect.top - baseRect.top;
          ghost.style.transition = 'transform 160ms cubic-bezier(0.22, 1, 0.36, 1), opacity 140ms ease';
          void ghost.offsetWidth;
          ghost.style.transform = 'translate3d(0, ' + finalDy.toFixed(1) + 'px, 0) scale(1)';
          queueDragDropTimer = setTimeout(finalize, 165);
        } else {
          finalize();
        }
      };

      var onWindowEnd = function (ev) {
        if (ev && ev.pointerId !== undefined && activePtrId !== undefined && ev.pointerId !== activePtrId) return;
        finishDrag(true);
      };
      var onWindowCancel = function (ev) {
        if (ev && ev.pointerId !== undefined && activePtrId !== undefined && ev.pointerId !== activePtrId) return;
        finishDrag(false);
      };
      var onVisibilityCancel = function () {
        if (document.hidden) finishDrag(false);
      };

      activeQueueDragCleanup = finishDrag;
      window.addEventListener('pointermove', onWindowMove, { passive: false });
      window.addEventListener('pointerup', onWindowEnd);
      window.addEventListener('pointercancel', onWindowCancel);
      window.addEventListener('touchmove', onTouchBlock, { passive: false });
      window.addEventListener('blur', onWindowCancel);
      document.addEventListener('visibilitychange', onVisibilityCancel);
    });
  }

  function centerActiveQueueRow(list) {
    if (!list) return;
    var activeRow = list.querySelector('.ms-queue-row.is-playing');
    if (!activeRow) return;
    var listRect = list.getBoundingClientRect();
    var rowRect = activeRow.getBoundingClientRect();
    if (!listRect.height) return;
    var targetTop = list.scrollTop + (rowRect.top - listRect.top) - Math.max(0, (listRect.height - rowRect.height) / 2);
    list.scrollTop = Math.max(0, Math.round(targetTop));
  }

  function bindQueueListScroll(list) {
    if (!list || list.dataset.mpQueueScrollBound === '1') return;
    list.dataset.mpQueueScrollBound = '1';
    list.addEventListener('scroll', function () {
      if (queueRenderLimit >= queueOrder.length) return;
      var threshold = list.scrollHeight * 0.72;
      if (list.scrollTop + list.clientHeight >= threshold) {
        appendNextQueueBatch();
      }
    }, { passive: true });
  }

  function renderQueueSheet(opts) {
    var list = $('msQueueList');
    if (!list) return;
    if (isQueueDragging && !(opts && opts.force)) {
      pendingQueueRerender = true;
      return;
    }
    resetActiveQueueDrag(false);
    bindQueueDragDelegation(list);
    bindQueueListScroll(list);
    var preserveScroll = Boolean(opts && opts.preserveScroll);
    var prevScrollTop = preserveScroll ? list.scrollTop : 0;
    if (!queueOrder.length) {
      if (queuePreloadObserver) {
        queuePreloadObserver.disconnect();
        queuePreloadObserver = null;
      }
      queueRenderLimit = LIST_BATCH_SIZE;
      updateQueueSubLabel(0, 0);
      list.innerHTML = renderEmptyHtml('Queue is empty', 'Select tracks from Server or Phone to build a queue.', false);
      return;
    }
    var curQPos = curIdx >= 0 ? queueOrder.indexOf(curIdx) : -1;
    var minLimit = Math.max(LIST_BATCH_SIZE, queueRenderLimit);
    if (curQPos >= 0 && (curQPos + 20) >= minLimit) {
      minLimit = Math.ceil((curQPos + 20) / LIST_BATCH_SIZE) * LIST_BATCH_SIZE;
    }
    var limit = Math.min(queueOrder.length, minLimit);
    queueRenderLimit = limit;
    updateQueueSubLabel(limit, queueOrder.length);
    list.innerHTML = renderQueueBatchHtml(0, limit);
    if (preserveScroll) {
      list.scrollTop = prevScrollTop;
    } else if (curQPos > 2) {
      centerActiveQueueRow(list);
    } else {
      list.scrollTop = 0;
    }
    observeQueuePreloadSentinel();
  }

  function renderSearch(q) {
    var box = $('msSearchResults');
    if (!box) return;
    q = String(q || '').trim().toLowerCase();
    var hits = collapseCrossSourceDuplicates(TRACKS.map(function (t, i) { return { t: t, i: i }; }).filter(function (x) {
      if (!q) return true;
      return x.t.title.toLowerCase().indexOf(q) !== -1 || x.t.artist.toLowerCase().indexOf(q) !== -1;
    }));
    overlaySearchHits = hits;
    overlaySearchRenderLimit = Math.min(hits.length, LIST_BATCH_SIZE);
    box.innerHTML = hits.length
      ? renderBatchHtml(hits, 0, overlaySearchRenderLimit, true, 'overlaySearch')
      : '<div style="padding:18px;text-align:center;color:var(--ink-muted);font-size:13px">No tracks found</div>';
    if (hits.length > overlaySearchRenderLimit) {
      observeSearchPreloadSentinel(box, 'overlaySearch');
    }
  }

  function ensureSyncDeviceId() {
    if (syncDeviceId) return syncDeviceId;
    try {
      var saved = localStorage.getItem(SYNC_DEVICE_ID_KEY);
      if (saved && /^[a-zA-Z0-9_-]{6,48}$/.test(saved)) {
        syncDeviceId = saved;
        return syncDeviceId;
      }
    } catch (_) {}
    syncDeviceId = 'dev_' + Math.random().toString(36).slice(2, 10) + Date.now().toString(36).slice(-4);
    try { localStorage.setItem(SYNC_DEVICE_ID_KEY, syncDeviceId); } catch (_) {}
    return syncDeviceId;
  }

  function getSyncDeviceName() {
    if (IS_ANDROID_HOST) {
      return (window.matchMedia && window.matchMedia('(min-width: 880px)').matches) ? 'Android Tablet' : 'Android Phone';
    }
    if (IS_DESKTOP_HOST) {
      var dName = '';
      try {
        if (typeof window.__MYSERVER_DESKTOP_DEVICE_NAME__ === 'string') {
          dName = window.__MYSERVER_DESKTOP_DEVICE_NAME__.trim();
        } else if (window.MyServerDesktopBridge && typeof window.MyServerDesktopBridge.getDeviceName === 'function') {
          dName = String(window.MyServerDesktopBridge.getDeviceName() || '').trim();
        }
      } catch (_) {}
      return dName || 'MyServer Desktop';
    }
    var ua = String(navigator.userAgent || '');
    if (/iPad/i.test(ua) || (/Macintosh/i.test(ua) && navigator.maxTouchPoints > 1)) return 'iPad Browser';
    if (/iPhone/i.test(ua)) return 'iPhone Browser';
    if (/Android/i.test(ua)) return 'Android Browser';
    return 'Desktop Browser';
  }

  function getSyncAuthToken() {
    try {
      if (typeof authToken !== 'undefined' && authToken) return String(authToken);
      if (window.authToken) return String(window.authToken);
    } catch (_) {}
    return '';
  }

  function getSyncWsUrl() {
    var tok = getSyncAuthToken();
    var directOrigin = (typeof window.__MYSERVER_ACTIVE_SERVER_URL__ === 'string' && window.__MYSERVER_ACTIVE_SERVER_URL__)
      ? String(window.__MYSERVER_ACTIVE_SERVER_URL__)
      : '';
    var origin = directOrigin || ((typeof backendOrigin !== 'undefined' && backendOrigin) ? String(backendOrigin) : String(window.location.origin || ''));
    if (!tok || !origin) return '';
    var wsOrigin = origin.replace(/^http:\/\//i, 'ws://').replace(/^https:\/\//i, 'wss://').replace(/\/+$/, '');
    var q = [
      'token=' + encodeURIComponent(tok),
      'device_id=' + encodeURIComponent(ensureSyncDeviceId()),
      'device_name=' + encodeURIComponent(getSyncDeviceName()),
      'platform=' + encodeURIComponent(IS_ANDROID_HOST ? 'android' : (IS_DESKTOP_HOST ? 'desktop' : 'web'))
    ].join('&');
    return wsOrigin + '/api/v1/music-sync/ws?' + q;
  }

  function syncP2CastButtonState() {
    var btn = $('btnP2Cast');
    if (!btn) return;
    var inRoom = Boolean(syncRoom && syncRoom.code);
    var isRem = remoteDeviceId !== 'phone';
    btn.classList.toggle('is-active', inRoom || isRem);
    btn.classList.toggle('is-in-room', inRoom);
    btn.setAttribute('title', inRoom ? ('Listen Together: ' + syncRoom.code) : (isRem ? 'Casting to Remote Device' : 'Listen Together & Devices'));
  }

  function updateSyncStatusPill() {
    var state = syncWs ? syncWs.readyState : -1;
    var text = state === 1 ? 'Online' : (state === 0 ? 'Connecting' : 'Offline');
    var online = state === 1;
    ['msSyncStatusPill', 'msRoomSyncPill'].forEach(function (pid) {
      var pill = $(pid);
      if (!pill) return;
      pill.textContent = text;
      pill.classList.toggle('is-online', online);
    });
    syncP2CastButtonState();
  }

  function monoNowMs() {
    return (typeof performance !== 'undefined' && typeof performance.now === 'function')
      ? performance.now()
      : Date.now();
  }

  function detectClockSleepJump(triggerPings) {
    var nowMono = monoNowMs();
    var wallMono = Date.now() - nowMono;
    if (syncLastWallMonoDeltaMs === null) {
      syncLastWallMonoDeltaMs = wallMono;
      return false;
    }
    var signedJump = wallMono - syncLastWallMonoDeltaMs;
    if (Math.abs(signedJump) > 1500) {
      syncLastWallMonoDeltaMs = wallMono;
      if (syncClockMonoOffsetMs !== 0) {
        syncClockMonoOffsetMs += signedJump;
        syncClockOffsetMs = syncClockMonoOffsetMs;
      }
      syncClockReady = false;
      syncPingSamples = [];
      syncRecentRtts = [];
      syncMinRttMs = Infinity;
      syncClockResetMonoMs = nowMono;
      syncWakeRecalUntilMs = Date.now() + 3200;
      if (triggerPings && syncWs && syncWs.readyState === 1 && (nowMono - syncLastClockBurstMonoMs > 2000)) {
        syncLastClockBurstMonoMs = nowMono;
        burstSyncClockPings(true);
      }
      return true;
    }
    syncLastWallMonoDeltaMs = syncLastWallMonoDeltaMs * 0.95 + wallMono * 0.05;
    return false;
  }

  function estServerNowSec() {
    detectClockSleepJump(true);
    if (!syncClockReady && syncClockMonoOffsetMs === 0) {
      return Date.now() / 1000;
    }
    return (monoNowMs() + syncClockMonoOffsetMs) / 1000;
  }

  function isRoomHost() {
    return Boolean(syncRoom && syncRoom.host_device_id === ensureSyncDeviceId());
  }

  var preRoomLocalPlaybackSnap = null;
  var applyingRoomQueueMeta = false;

  function isInListenTogetherRoom() {
    return Boolean(syncRoom && syncRoom.code);
  }

  function isGuestLockedInRoom() {
    return Boolean(syncRoom && syncRoom.code && !canControlRoom());
  }

  function isGuestAutoplayResumeAvailable() {
    return Boolean(
      syncRoom
      && syncRoom.code
      && syncRoom.is_playing
      && !syncRoom.awaiting_ready
      && (syncAutoplayBlocked || (!roomBufPlaying && (!audioEl || audioEl.paused)))
    );
  }

  function guardRoomControlAction(customMsg) {
    if (isGuestLockedInRoom()) {
      msToast(customMsg || 'Only host can control playback');
      return false;
    }
    return true;
  }

  function syncRoomControlLocks() {
    var locked = isGuestLockedInRoom();
    var playLocked = locked && !isGuestAutoplayResumeAvailable();
    if (overlayEl) overlayEl.classList.toggle('is-room-guest-locked', locked);
    var p2El = $('phone-p2');
    if (p2El) p2El.classList.toggle('is-room-guest-locked', locked);

    var setLocked = function (el, flag, useDisabled) {
      if (!el) return;
      el.classList.toggle('is-room-locked', Boolean(flag));
      el.setAttribute('aria-disabled', flag ? 'true' : 'false');
      if (useDisabled) el.disabled = Boolean(flag);
    };
    setLocked($('btnP2Queue'), locked, true);
    setLocked($('btnP2Repeat'), locked, false);
    setLocked($('btnP2Shuffle'), locked, false);
    setLocked($('btnP3Shuffle'), locked, false);
    setLocked($('btnP2Next'), locked, false);
    setLocked($('btnP2Prev'), locked, false);
    setLocked($('p2SeekRange'), locked, true);
    setLocked($('btnP2Play'), playLocked, false);
    setLocked($('btnP1MiniPlay'), playLocked, false);
    setLocked($('btnP3Play'), playLocked, false);
    var qMoreRow = overlayEl ? overlayEl.querySelector('#msMoreSheet [data-open-ms="msQueueSheet"]') : null;
    setLocked(qMoreRow, locked, false);

    if (locked) {
      var qSheet = $('msQueueSheet');
      if (qSheet && !qSheet.hidden) {
        closeAllMsSheets();
        msToast('Host disabled guest controls');
      }
    }
  }

  function serializeRoomQueuePayload() {
    var sourceIndices = (queueOrder && queueOrder.length) ? queueOrder : (curIdx >= 0 ? [curIdx] : []);
    var out = [];
    var seen = Object.create(null);
    for (var i = 0; i < sourceIndices.length && out.length < 200; i++) {
      var tr = TRACKS[sourceIndices[i]];
      if (!tr || tr.source !== 'server' || !tr.path || seen[tr.path]) continue;
      var sTr = serializeSyncTrack(tr);
      if (sTr) {
        seen[tr.path] = true;
        out.push(sTr);
      }
    }
    return out;
  }

  function pushRoomQueueSync(extra) {
    if (applyingRoomQueueMeta || applyingRemoteSync) return;
    if (!syncRoom || !syncRoom.code || !canControlRoom()) return;
    var payload = Object.assign({
      type: 'room_queue_sync',
      queue: serializeRoomQueuePayload(),
      is_shuffle: Boolean(isShuffle),
      repeat_mode: Number(repeatIdx) || 0,
      queue_title: (activeQueueContext && activeQueueContext.title) || ''
    }, extra || {});
    sendSyncMsg(payload);
  }

  function applyRoomMetaFromState(msg) {
    if (!msg) return;
    if (!isRoomHost() && !preRoomLocalPlaybackSnap) {
      preRoomLocalPlaybackSnap = {
        queueOrder: queueOrder.slice(),
        originalQueueOrder: originalQueueOrder.slice(),
        isShuffle: Boolean(isShuffle),
        repeatIdx: Number(repeatIdx) || 0,
        activeQueueContext: activeQueueContext ? Object.assign({}, activeQueueContext) : null
      };
    }
    applyingRoomQueueMeta = true;
    try {
      if (typeof msg.repeat_mode === 'number') {
        repeatIdx = Math.max(0, Math.min(2, Math.floor(msg.repeat_mode)));
      }
      if (typeof msg.is_shuffle === 'boolean') {
        isShuffle = Boolean(msg.is_shuffle);
      }
      if (Array.isArray(msg.queue) && msg.queue.length) {
        var mapped = [];
        for (var i = 0; i < msg.queue.length; i++) {
          var idx = ensureTrackForSync(msg.queue[i], '');
          if (idx >= 0 && mapped.indexOf(idx) === -1) mapped.push(idx);
        }
        if (mapped.length) {
          queueOrder = mapped;
          originalQueueOrder = mapped.slice();
          activeQueueContext = {
            type: 'room',
            id: 'room:' + String(msg.code || ''),
            title: String(msg.queue_title || msg.room_name || 'Listen Together'),
            curatedId: ''
          };
        }
      }
    } finally {
      applyingRoomQueueMeta = false;
    }
    var qSheet = $('msQueueSheet');
    if (qSheet && !qSheet.hidden) {
      renderQueueSheet({ preserveScroll: true });
    }
    syncNowPlaying();
    if (isOverlayOpen && curPhoneId === 'p2') {
      preloadP2AdjacentCovers();
    }
  }

  function restorePreRoomPlaybackSnap() {
    if (!preRoomLocalPlaybackSnap) return;
    var snap = preRoomLocalPlaybackSnap;
    preRoomLocalPlaybackSnap = null;
    applyingRoomQueueMeta = true;
    try {
      isShuffle = Boolean(snap.isShuffle);
      repeatIdx = Math.max(0, Math.min(2, Number(snap.repeatIdx) || 0));
      queueOrder = filterValidTrackIndices(snap.queueOrder || []);
      originalQueueOrder = filterValidTrackIndices(snap.originalQueueOrder || []);
      activeQueueContext = snap.activeQueueContext || null;
    } finally {
      applyingRoomQueueMeta = false;
    }
    syncNowPlaying();
  }

  function canControlRoom() {
    if (!syncRoom || !syncRoom.code) return true;
    return isRoomHost() || Boolean(syncRoom.allow_guest_control);
  }

  function serializeSyncTrack(t) {
    if (!t || t.source !== 'server' || !t.path) return null;
    return {
      key: t.key || ('server:' + t.path),
      title: t.title || 'Track',
      artist: t.artist || 'Server Library',
      format: t.format || '',
      folder: t.folder || 'Server',
      path: t.path,
      mtime: Number(t.mtime) || 0,
      duration: Number(t.duration) || curDuration || 0,
      size: Number(t.size) || 0,
      source: 'server'
    };
  }

  function sendSyncMsg(obj, queueIfConnecting) {
    if (!syncWs || syncWs.readyState !== 1) {
      if (queueIfConnecting) {
        syncPendingQueue.push(obj);
        if (syncPendingQueue.length > 8) syncPendingQueue.shift();
        connectMusicSyncWs();
      }
      return false;
    }
    try {
      syncWs.send(JSON.stringify(obj));
      return true;
    } catch (_) {
      return false;
    }
  }

  function recordSyncPong(t0, serverMs) {
    detectClockSleepJump(false);
    var t1 = monoNowMs();
    var t0Num = Number(t0);
    if (!Number.isFinite(t0Num) || t0Num <= 0 || t0Num > t1 + 5) return;
    if (t0Num < syncClockResetMonoMs - 5) return;
    var rtt = Math.max(0, t1 - t0Num);
    if (rtt > 2500 && syncClockReady) return;
    var sampleOffset = Number(serverMs) - (t0Num + rtt * 0.5);
    if (!Number.isFinite(sampleOffset)) return;
    syncRecentRtts.push({ rtt: rtt, ts: t1 });
    syncRecentRtts = syncRecentRtts.filter(function (s) { return (t1 - s.ts) <= 60000; });
    if (syncRecentRtts.length > 16) syncRecentRtts = syncRecentRtts.slice(syncRecentRtts.length - 16);
    var winMinRtt = rtt;
    for (var ri = 0; ri < syncRecentRtts.length; ri++) {
      if (syncRecentRtts[ri].rtt < winMinRtt) winMinRtt = syncRecentRtts[ri].rtt;
    }
    if (!syncClockReady || rtt < syncMinRttMs) {
      syncMinRttMs = rtt;
    } else if (t1 - syncLastGoodPingMonoMs > 25000) {
      syncMinRttMs = Math.min(rtt, Math.max(winMinRtt, syncMinRttMs * 1.25 + 12));
    } else if (syncRecentRtts.length >= 4 && winMinRtt > syncMinRttMs + 8) {
      syncMinRttMs = syncMinRttMs * 0.85 + winMinRtt * 0.15;
    }
    var maxAllowedRtt = Math.max(syncMinRttMs * 1.6 + 25, syncMinRttMs + 40);
    if (syncClockReady && rtt > maxAllowedRtt) return;
    syncPingSamples.push({ rtt: rtt, offset: sampleOffset, ts: t1 });
    syncPingSamples = syncPingSamples.filter(function (s) { return (t1 - s.ts) <= 120000; });
    if (syncPingSamples.length > 16) syncPingSamples = syncPingSamples.slice(syncPingSamples.length - 16);
    syncLastGoodPingMonoMs = t1;
    var sorted = syncPingSamples.slice().sort(function (a, b) { return a.rtt - b.rtt; });
    var topK = sorted.slice(0, Math.min(5, sorted.length));
    var topOffsets = topK.map(function (s) { return s.offset; }).sort(function (a, b) { return a - b; });
    var mid = Math.floor(topOffsets.length / 2);
    var targetOffset = topOffsets.length === 0
      ? sampleOffset
      : (topOffsets.length % 2 === 1 ? topOffsets[mid] : (topOffsets[mid - 1] + topOffsets[mid]) * 0.5);
    if (!syncClockReady) {
      syncClockMonoOffsetMs = targetOffset;
      syncClockReady = true;
    } else {
      var delta = targetOffset - syncClockMonoOffsetMs;
      if (Math.abs(delta) > 800 || (Date.now() < syncWakeRecalUntilMs && syncPingSamples.length <= 5)) {
        syncClockMonoOffsetMs = targetOffset;
      } else {
        syncClockMonoOffsetMs += delta * 0.25;
      }
    }
    syncClockOffsetMs = syncClockMonoOffsetMs;
    syncLastBestRtt = sorted.length ? sorted[0].rtt : rtt;
  }

  function burstSyncClockPings(force) {
    var now = monoNowMs();
    if (!force && syncPingSamples.some(function (s) { return (now - s.ts) < 15000; })) return;
    [0, 100, 220, 380].forEach(function (d) {
      setTimeout(function () { sendSyncMsg({ type: 'ping', t0: monoNowMs() }); }, d);
    });
  }

  function ensureSilentWavBlobUrl() {
    if (roomAndroidAnchorUrl) return roomAndroidAnchorUrl;
    try {
      var sr = 8000;
      var numSamples = sr * 10;
      var dataBytes = numSamples * 2;
      var buf = new ArrayBuffer(44 + dataBytes);
      var view = new DataView(buf);
      var writeStr = function (off, s) {
        for (var i = 0; i < s.length; i++) view.setUint8(off + i, s.charCodeAt(i));
      };
      writeStr(0, 'RIFF');
      view.setUint32(4, 36 + dataBytes, true);
      writeStr(8, 'WAVE');
      writeStr(12, 'fmt ');
      view.setUint32(16, 16, true);
      view.setUint16(20, 1, true);
      view.setUint16(22, 1, true);
      view.setUint32(24, sr, true);
      view.setUint32(28, sr * 2, true);
      view.setUint16(32, 2, true);
      view.setUint16(34, 16, true);
      writeStr(36, 'data');
      view.setUint32(40, dataBytes, true);
      var blob = new Blob([buf], { type: 'audio/wav' });
      roomAndroidAnchorUrl = URL.createObjectURL(blob);
    } catch (_) {
      roomAndroidAnchorUrl = '';
    }
    return roomAndroidAnchorUrl;
  }

  function startAndroidRoomMediaAnchor() {
    if (!IS_ANDROID_HOST) return;
    try {
      if (!roomAndroidAnchorEl) {
        var url = ensureSilentWavBlobUrl();
        if (!url) return;
        roomAndroidAnchorEl = new Audio();
        roomAndroidAnchorEl.loop = true;
        roomAndroidAnchorEl.preload = 'auto';
        roomAndroidAnchorEl.muted = false;
        roomAndroidAnchorEl.volume = 0.01;
        roomAndroidAnchorEl.src = url;
      }
      if (roomAndroidAnchorEl.paused) {
        var ap = roomAndroidAnchorEl.play();
        if (ap && typeof ap.catch === 'function') ap.catch(function () {});
      }
    } catch (_) {}
  }

  function stopAndroidRoomMediaAnchor() {
    if (!roomAndroidAnchorEl) return;
    try {
      if (!roomAndroidAnchorEl.paused) roomAndroidAnchorEl.pause();
    } catch (_) {}
  }

  function startRoomAudioKeepalive(forceAllow) {
    if (roomKeepaliveNode || (!forceAllow && (!syncRoom || !syncRoom.code))) return;
    var ctx = ensureRoomAudioCtx();
    if (!ctx || ctx.state === 'closed') return;
    try {
      var sr = Math.max(8000, Math.min(96000, Number(ctx.sampleRate) || 44100));
      var len = Math.max(1024, Math.min(48000, sr));
      var silentBuf = ctx.createBuffer(1, len, sr);
      var ch0 = silentBuf.getChannelData(0);
      for (var ki = 0; ki < len; ki += 64) {
        ch0[ki] = ((ki & 64) ? 1e-5 : -1e-5);
      }
      var node = ctx.createBufferSource();
      var gain = ctx.createGain();
      gain.gain.value = 1;
      node.buffer = silentBuf;
      node.loop = true;
      node.connect(gain);
      gain.connect(ctx.destination);
      node.start(0);
      roomKeepaliveNode = node;
      roomKeepaliveGain = gain;
    } catch (_) {
      roomKeepaliveNode = null;
      roomKeepaliveGain = null;
    }
  }

  function stopRoomAudioKeepalive() {
    if (roomKeepaliveNode) {
      try { roomKeepaliveNode.stop(); } catch (_) {}
      try { roomKeepaliveNode.disconnect(); } catch (_) {}
      roomKeepaliveNode = null;
    }
    if (roomKeepaliveGain) {
      try { roomKeepaliveGain.disconnect(); } catch (_) {}
      roomKeepaliveGain = null;
    }
  }

  function getRoomDacCtxNow(ctx) {
    if (!ctx) return 0;
    var renderNow = Number(ctx.currentTime) || 0;
    try {
      if (typeof ctx.getOutputTimestamp === 'function') {
        var ts = ctx.getOutputTimestamp();
        if (ts && Number(ts.contextTime) > 0 && Number(ts.performanceTime) > 0) {
          var perfDiff = monoNowMs() - Number(ts.performanceTime);
          if (Math.abs(perfDiff) < 1500) {
            var est = Number(ts.contextTime) + perfDiff / 1000;
            if (Number.isFinite(est) && est <= renderNow + 0.05 && est >= renderNow - 0.6) {
              var rawLat = Math.max(0, Math.min(0.6, renderNow - est));
              roomDacLatEma = (roomDacLatEma === null) ? rawLat : (roomDacLatEma * 0.85 + rawLat * 0.15);
              return Math.max(0, renderNow - roomDacLatEma);
            }
          }
        }
      }
    } catch (_) {}
    var outLat = Number(ctx.outputLatency) || 0;
    var baseLat = Number(ctx.baseLatency) || 0;
    var totalLat = outLat + baseLat;
    if (Number.isFinite(totalLat) && totalLat >= 0 && totalLat <= 0.6) {
      roomDacLatEma = (roomDacLatEma === null) ? totalLat : (roomDacLatEma * 0.85 + totalLat * 0.15);
      return Math.max(0, renderNow - roomDacLatEma);
    }
    return Math.max(0, renderNow);
  }

  function resetRoomAudioCtx() {
    stopRoomBufSource(false);
    stopRoomAudioKeepalive();
    var oldCtx = roomAudioCtx;
    roomAudioCtx = null;
    roomGainNode = null;
    roomDacLatEma = null;
    roomAudioWasInterrupted = false;
    roomAudioNeedsRecreate = false;
    roomBufCache = [];
    if (oldCtx && oldCtx.state !== 'closed' && typeof oldCtx.close === 'function') {
      try {
        var cp = oldCtx.close();
        if (cp && typeof cp.catch === 'function') cp.catch(function () {});
      } catch (_) {}
    }
  }

  function ensureRoomAudioCtx() {
    var AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return null;
    if (roomAudioCtx && roomAudioCtx.state === 'closed') {
      roomAudioCtx = null;
      roomGainNode = null;
      roomKeepaliveNode = null;
      roomKeepaliveGain = null;
    }
    if (!roomAudioCtx) {
      try {
        if (typeof navigator !== 'undefined' && navigator.audioSession && navigator.audioSession.type !== 'playback') {
          try { navigator.audioSession.type = 'playback'; } catch (_) {}
        }
        roomAudioCtx = new AC();
        var thisCtx = roomAudioCtx;
        roomGainNode = thisCtx.createGain();
        roomGainNode.gain.value = (syncRoom && syncRoom.code) ? computeEffectiveRoomGain() : localAudioVolume;
        roomGainNode.connect(thisCtx.destination);
        if (typeof thisCtx.addEventListener === 'function') {
          thisCtx.addEventListener('statechange', function () {
            if (!roomAudioCtx || roomAudioCtx !== thisCtx) return;
            if (thisCtx.state === 'interrupted' || thisCtx.state === 'suspended') {
              if (thisCtx.state === 'interrupted') {
                roomAudioNeedsRecreate = true;
              }
              if (syncRoom && syncRoom.code && syncRoom.is_playing) {
                roomAudioWasInterrupted = true;
              }
              if (thisCtx.state === 'interrupted' && document.hidden && syncRoom && syncRoom.code) {
                syncReportedAsleep = true;
                sendSyncMsg({ type: 'device_state', asleep: true });
              }
              if ((!document.hidden || IS_ANDROID_HOST) && syncRoom && syncRoom.code && syncRoom.is_playing && !syncRoom.awaiting_ready) {
                if (IS_ANDROID_HOST) startAndroidRoomMediaAnchor();
                try {
                  var pr = thisCtx.resume();
                  if (pr && typeof pr.catch === 'function') pr.catch(function () {});
                } catch (_) {}
              }
            } else if (thisCtx.state === 'running' && roomAudioWasInterrupted) {
              roomAudioWasInterrupted = false;
              if (syncRoom && syncRoom.code && syncRoom.is_playing && !syncRoom.awaiting_ready && roomBufActive) {
                var reTr = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
                var reBuf = reTr ? getCachedRoomBuffer(reTr.path) : null;
                if (reBuf) scheduleRoomBufAt(reBuf, 0, 0);
              }
            }
          });
        }
      } catch (_) {
        roomAudioCtx = null;
        roomGainNode = null;
        return null;
      }
    }
    return roomAudioCtx;
  }

  function unlockAudioElQuietly() {
    try {
      var aeU = ensureAudioEl();
      if (aeU && aeU.src && aeU.paused) {
        aeU.muted = true;
        var pU = aeU.play();
        if (pU && typeof pU.then === 'function') {
          pU.then(function () { aeU.pause(); aeU.muted = false; }).catch(function () { aeU.muted = false; });
        } else {
          aeU.pause();
          aeU.muted = false;
        }
      }
    } catch (_) {}
  }

  function unlockRoomAudioCtx(forceRecreate) {
    if (!forceRecreate && roomBufPlaying && roomAudioCtx && roomAudioCtx.state === 'running') {
      return;
    }
    var mustRecreate = Boolean(
      forceRecreate
      || roomAudioNeedsRecreate
      || (roomAudioCtx && (roomAudioCtx.state === 'interrupted' || roomAudioCtx.state === 'closed'))
    );
    if (mustRecreate && roomAudioCtx) {
      resetRoomAudioCtx();
    }
    var ctx = ensureRoomAudioCtx();
    if (!ctx) return;
    try {
      if (typeof navigator !== 'undefined' && navigator.audioSession && navigator.audioSession.type !== 'playback') {
        try { navigator.audioSession.type = 'playback'; } catch (_) {}
      }
      if (ctx.state === 'suspended' || ctx.state === 'interrupted') {
        var rp = ctx.resume();
        if (rp && typeof rp.catch === 'function') rp.catch(function () {});
      }
      var silent = ctx.createBuffer(1, 1, ctx.sampleRate || 44100);
      var s = ctx.createBufferSource();
      s.buffer = silent;
      s.connect(ctx.destination);
      s.start(0);
      if ((syncRoom && syncRoom.code) || forceRecreate || roomJoinInFlightUntil > Date.now()) {
        startRoomAudioKeepalive(true);
        if (IS_ANDROID_HOST) startAndroidRoomMediaAnchor();
      }
    } catch (_) {}
  }

  function showAutoplayResumeToast() {
    var now = Date.now();
    if (now - syncAutoplayToastAt < 4000) return;
    syncAutoplayToastAt = now;
    msToast('Tap Play to resume room audio');
  }

  function resumeLocalRoomAudioFromGesture() {
    syncAutoplayBlocked = false;
    roomJoinInFlightUntil = Date.now() + 8000;
    unlockRoomAudioCtx(true);
    unlockAudioElQuietly();
    detectClockSleepJump(false);
    ensureFreshSyncWs(true);
    sendSyncMsg({ type: 'device_meta', audio_ready: true });
    sendSyncMsg({ type: 'device_state', asleep: false });
    if (syncRoom && syncRoom.track) {
      applySyncedPlayback(
        syncRoom.track,
        isRoomHost() ? '' : (syncRoom.stream_token || ''),
        Boolean(syncRoom.is_playing),
        liveRoomCanonicalPosSecAt(estServerNowSec()),
        0,
        true,
        Boolean(syncRoom.awaiting_ready),
        Number(syncRoom.ready_rev) || 0
      );
    }
    syncNowPlaying();
    updatePlayingRowState();
    renderCastSheet();
  }

  function decodeAudioDataCompat(ctx, arrayBuf) {
    return new Promise(function (resolve, reject) {
      try {
        var p = ctx.decodeAudioData(
          arrayBuf,
          function (decoded) { resolve(decoded); },
          function (err) { reject(err || new Error('decode failed')); }
        );
        if (p && typeof p.then === 'function') {
          p.then(resolve, reject);
        }
      } catch (e) {
        reject(e);
      }
    });
  }

  function getCachedRoomBuffer(path) {
    var p = String(path || '');
    for (var i = 0; i < roomBufCache.length; i++) {
      if (roomBufCache[i].path === p) return roomBufCache[i].buffer;
    }
    return null;
  }

  function putCachedRoomBuffer(path, buffer) {
    var p = String(path || '');
    if (!p || !buffer) return;
    for (var i = roomBufCache.length - 1; i >= 0; i--) {
      if (roomBufCache[i].path === p) roomBufCache.splice(i, 1);
    }
    roomBufCache.push({ path: p, buffer: buffer });
    var maxEntries = IS_IOS_SAFARI ? 1 : 2;
    while (roomBufCache.length > maxEntries) roomBufCache.shift();
  }

  function abortRoomBufFetch() {
    roomBufLoadingPath = '';
    if (roomBufFetchCtrl) {
      try { roomBufFetchCtrl.abort(); } catch (_) {}
      roomBufFetchCtrl = null;
    }
  }

  function clearStaleAudioElForTrack(track) {
    if (!audioEl) return;
    var targetUrl = (track && track.streamUrl) ? String(track.streamUrl) : '';
    if (!targetUrl || !isSameAudioSrc(audioEl, targetUrl)) {
      try {
        audioEl.pause();
        audioEl.removeAttribute('src');
        audioEl.load();
      } catch (_) {}
      pendingResumeSeek = 0;
    }
  }

  function getAwakeRoomMemberCount() {
    if (!syncRoom || !Array.isArray(syncRoom.members)) return 0;
    var count = 0;
    for (var i = 0; i < syncRoom.members.length; i++) {
      if (syncRoom.members[i] && !syncRoom.members[i].asleep) count++;
    }
    return count;
  }

  function stopRoomBufSource(preserveCanonicalPos) {
    roomBufSchedToken++;
    if (preserveCanonicalPos !== false && roomBufActive && roomBufPlaying && roomAudioCtx) {
      roomBufOffset = Math.max(0, getRoomBufRawPosSigned() - getDeviceOffsetSec());
    }
    if (roomBufSource) {
      try { roomBufSource.onended = null; } catch (_) {}
      try { roomBufSource.stop(); } catch (_) {}
      try { roomBufSource.disconnect(); } catch (_) {}
      roomBufSource = null;
    }
    roomBufPlaying = false;
    roomBufScheduled = false;
    roomBufActiveRate = playbackSpeed || 1;
  }

  function startRoomUiTicker() {
    if (roomUiTicker) return;
    roomUiTicker = setInterval(function () {
      if (!roomBufActive) { stopRoomUiTicker(); return; }
      if (isSeeking || Date.now() < seekCommitGuardUntil) return;
      var dacNow = roomAudioCtx ? getRoomDacCtxNow(roomAudioCtx) : 0;
      var wasRoomPlaying = isPlaying;
      if (roomBufPlaying && roomAudioCtx && dacNow >= roomBufStartCtxTime) {
        roomBufScheduled = false;
        isPlaying = true;
      }
      var pos = (roomBufScheduled && roomAudioCtx && dacNow < roomBufStartCtxTime)
        ? Math.max(0, roomBufOffset)
        : getRoomBufCurrentPos();
      curTime = Math.max(0, pos);
      if (roomBufDuration > 0) {
        curDuration = roomBufDuration;
        if (curIdx >= 0 && TRACKS[curIdx]) TRACKS[curIdx].duration = roomBufDuration;
      }
      saveLastPlayed(false);
      if (wasRoomPlaying !== isPlaying) syncNowPlaying();
      else syncPlaybackProgressTick();
    }, 200);
  }

  function stopRoomUiTicker() {
    if (roomUiTicker) {
      clearInterval(roomUiTicker);
      roomUiTicker = null;
    }
  }

  function exitRoomWebAudioToElement(resumePlay) {
    roomBufLoadToken++;
    abortRoomBufFetch();
    stopRoomUiTicker();
    stopRoomAudioKeepalive();
    stopAndroidRoomMediaAnchor();
    roomAudioWasInterrupted = false;
    roomAwaitingLocalEcho = false;
    var wasRoomBuf = Boolean(roomBufActive || roomBufPlaying);
    var pos = wasRoomBuf ? Math.max(0, getRoomBufCurrentPos()) : (curTime || 0);
    stopRoomBufSource();
    roomBufActive = false;
    roomBufTrackPath = '';
    roomStreamFallbackNotified = false;
    roomLastDriftMs = null;
    curTime = pos;
    if (!resumePlay || !syncRoom) {
      if (audioEl) {
        try {
          audioEl.volume = Math.max(0, Math.min(1, localAudioVolume));
          audioEl.muted = false;
        } catch (_) {}
      }
      if (eqGainNode && audioCtx) {
        try { eqGainNode.gain.value = Math.max(0, Math.min(1, localAudioVolume)); } catch (_) {}
      }
      if (roomGainNode && roomAudioCtx) {
        try { roomGainNode.gain.value = Math.max(0, Math.min(1, localAudioVolume)); } catch (_) {}
      }
    }
    if (audioEl && curIdx >= 0 && TRACKS[curIdx] && TRACKS[curIdx].streamUrl) {
      var curStreamUrl = TRACKS[curIdx].streamUrl;
      var sameSrc = isSameAudioSrc(audioEl, curStreamUrl);
      if (wasRoomBuf || resumePlay || !sameSrc) {
        if (!sameSrc) {
          audioEl.src = curStreamUrl;
          pendingResumeSeek = pos;
        } else if (wasRoomBuf) {
          pendingResumeSeek = pos;
          try {
            if (audioEl.readyState >= 1) audioEl.currentTime = pos;
          } catch (_) {}
        }
        if (resumePlay) {
          audioEl.play().catch(function () {});
        }
      }
    }
    syncNowPlaying();
    updatePlayingRowState();
  }

  function setRoomBufRateAnchored(newRate) {
    if (!roomBufSource || !roomAudioCtx || !roomBufPlaying || roomBufScheduled) return;
    var safeRate = Math.max(0.25, Math.min(3.0, Number(newRate) || (playbackSpeed || 1)));
    if (Math.abs(safeRate - roomBufActiveRate) < 0.00015) return;
    var renderNow = Number(roomAudioCtx.currentTime) || 0;
    if (renderNow > roomBufStartCtxTime) {
      roomBufOffset = roomBufOffset + (renderNow - roomBufStartCtxTime) * roomBufActiveRate;
      roomBufStartCtxTime = renderNow;
    }
    roomBufActiveRate = safeRate;
    try {
      if (roomBufSource.playbackRate && typeof roomBufSource.playbackRate.setValueAtTime === 'function') {
        roomBufSource.playbackRate.setValueAtTime(safeRate, renderNow);
      } else if (roomBufSource.playbackRate) {
        roomBufSource.playbackRate.value = safeRate;
      }
    } catch (_) {
      try { roomBufSource.playbackRate.value = safeRate; } catch (_2) {}
    }
  }

  function getRoomBufRawPosSigned() {
    if (!roomBufActive) return curTime || 0;
    if (roomBufPlaying && roomAudioCtx) {
      return roomBufOffset + (getRoomDacCtxNow(roomAudioCtx) - roomBufStartCtxTime) * (roomBufActiveRate || playbackSpeed || 1);
    }
    return roomBufOffset;
  }

  function getRoomBufCurrentPos() {
    var raw = getRoomBufRawPosSigned();
    var maxDur = roomBufDuration > 0 ? roomBufDuration : (curDuration > 0 ? curDuration : 999999);
    return Math.max(0, Math.min(maxDur, raw));
  }

  function loadRoomAudioBuffer(track, streamUrl, token) {
    if (!track || !track.path || !streamUrl) return Promise.resolve(null);
    if (Number(track.size) > ROOM_WEBAUDIO_MAX_BYTES) return Promise.resolve(null);
    var cached = getCachedRoomBuffer(track.path);
    if (cached) {
      if (Number.isFinite(cached.duration) && cached.duration > 0) {
        track.duration = cached.duration;
        if (curIdx >= 0 && TRACKS[curIdx] && TRACKS[curIdx].path === track.path) {
          curDuration = cached.duration;
          syncNowPlaying();
        }
      }
      return Promise.resolve(cached);
    }
    var ctx = ensureRoomAudioCtx();
    if (!ctx || typeof fetch !== 'function') return Promise.resolve(null);
    abortRoomBufFetch();
    var ctrl = typeof AbortController === 'function' ? new AbortController() : null;
    roomBufFetchCtrl = ctrl;
    return fetch(streamUrl, ctrl ? { signal: ctrl.signal } : undefined)
      .then(function (res) {
        if (!res || !res.ok) return null;
        var cl = Number(res.headers.get('Content-Length') || 0);
        if (cl > ROOM_WEBAUDIO_MAX_BYTES) {
          if (ctrl) try { ctrl.abort(); } catch (_) {}
          return null;
        }
        return res.arrayBuffer();
      })
      .then(function (ab) {
        if (roomBufFetchCtrl === ctrl) roomBufFetchCtrl = null;
        if (!ab || token !== roomBufLoadToken) return null;
        if (ab.byteLength > ROOM_WEBAUDIO_MAX_BYTES) return null;
        return decodeAudioDataCompat(ctx, ab);
      })
      .then(function (decoded) {
        if (!decoded || token !== roomBufLoadToken) return null;
        putCachedRoomBuffer(track.path, decoded);
        if (Number.isFinite(decoded.duration) && decoded.duration > 0) {
          track.duration = decoded.duration;
          if (curIdx >= 0 && TRACKS[curIdx] && TRACKS[curIdx].path === track.path) {
            curDuration = decoded.duration;
            syncNowPlaying();
          }
        }
        return decoded;
      })
      .catch(function () {
        if (roomBufFetchCtrl === ctrl) roomBufFetchCtrl = null;
        return null;
      });
  }

  function handleRoomTrackEnded() {
    if (!syncRoom || !syncRoom.code) return;
    if (!isRoomHost()) {
      stopRoomBufSource();
      isPlaying = false;
      syncNowPlaying();
      updatePlayingRowState();
      return;
    }
    if (sleepMode === 'eot') {
      sleepMode = 'off';
      var slVal = $('msSleepVal');
      if (slVal) slVal.textContent = 'Off';
      setPlaying(false);
      msToast('Sleep timer stopped playback');
      return;
    }
    if (repeatIdx === 2 && curIdx >= 0) {
      sendUnifiedRoomSeek(0);
      return;
    }
    if (repeatIdx === 0 && !isShuffle) {
      var endPool = getPlaybackPool();
      var endPos = endPool.indexOf(curIdx);
      if (endPos === -1 || endPos >= endPool.length - 1) {
        setPlaying(false);
        return;
      }
    }
    nextTrack();
  }

  function scheduleRoomBufAt(buffer, canonicalPosSec, playAtServerSec) {
    if (!buffer) return false;
    var ctx = ensureRoomAudioCtx();
    if (!ctx) return false;
    if (audioEl) {
      try { audioEl.pause(); } catch (_) {}
    }
    stopRoomBufSource(false);
    var mySchedToken = ++roomBufSchedToken;
    startRoomAudioKeepalive();

    var commitSchedule = function () {
      if (mySchedToken !== roomBufSchedToken) return false;
      if (!syncRoom || !syncRoom.code || !syncRoom.is_playing || syncRoom.awaiting_ready) return false;
      var dacNow = getRoomDacCtxNow(ctx);
      var renderNow = Number(ctx.currentTime) || 0;
      var minSafeStart = renderNow + 0.12;
      var offsetSec = getDeviceOffsetSec();
      var rate = playbackSpeed || 1;
      var startCtxTime = minSafeStart;
      var startOffset = 0;
      var usePlayAt = Number(playAtServerSec) > 0;
      if (usePlayAt) {
        var waitCheck = (Number(playAtServerSec) - offsetSec) - estServerNowSec();
        if (waitCheck > 4.0) {
          burstSyncClockPings(true);
          usePlayAt = false;
        } else if (waitCheck < -2.5) {
          usePlayAt = false;
        }
      }
      if (usePlayAt) {
        var basePos = Math.max(0, Number(canonicalPosSec) || 0);
        var waitSec = (Number(playAtServerSec) - offsetSec) - estServerNowSec();
        var targetStart = dacNow + waitSec;
        if (targetStart >= minSafeStart) {
          startCtxTime = targetStart;
          startOffset = basePos;
        } else {
          startCtxTime = minSafeStart;
          startOffset = basePos + (minSafeStart - targetStart) * rate;
        }
      } else {
        startCtxTime = Math.max(dacNow + 0.15, minSafeStart);
        var futureFromDac = startCtxTime - dacNow;
        var desiredPos = liveRoomCanonicalPosSecAt(estServerNowSec() + futureFromDac) + offsetSec;
        if (desiredPos < 0) {
          startCtxTime += (-desiredPos) / rate;
          desiredPos = 0;
        }
        startOffset = desiredPos;
      }
      var safeDur = Math.max(0.05, Number(buffer.duration) || 0.05);
      startOffset = Math.max(0, Math.min(safeDur - 0.05, startOffset));
      try {
        var src = ctx.createBufferSource();
        src.buffer = buffer;
        src.playbackRate.value = rate;
        if (roomGainNode) {
          roomGainNode.gain.value = (syncRoom && syncRoom.code) ? computeEffectiveRoomGain() : localAudioVolume;
          src.connect(roomGainNode);
        } else {
          src.connect(ctx.destination);
        }
        roomBufSource = src;
        roomBufActive = true;
        roomBufPlaying = true;
        roomBufScheduled = startCtxTime > dacNow + 0.02;
        roomBufStartCtxTime = startCtxTime;
        roomBufOffset = startOffset;
        roomBufActiveRate = rate;
        roomBufDuration = buffer.duration;
        roomBufErrEma = null;
        roomBufDriftStreak = 0;
        roomStreamFallbackNotified = false;
        isPlaying = true;
        syncAutoplayBlocked = false;
        curTime = Math.max(0, startOffset);
        if (curIdx >= 0 && TRACKS[curIdx]) {
          roomBufTrackPath = TRACKS[curIdx].path;
          TRACKS[curIdx].duration = buffer.duration;
          curDuration = buffer.duration;
        }
        src.onended = function () {
          if (roomBufSource !== src) return;
          roomBufSource = null;
          roomBufPlaying = false;
          roomBufScheduled = false;
          handleRoomTrackEnded();
        };
        src.start(startCtxTime, startOffset);
        if (IS_ANDROID_HOST) startAndroidRoomMediaAnchor();
        var wdStartCtxTime = Number(ctx.currentTime) || 0;
        var wdCtxRef = ctx;
        setTimeout(function () {
          if (mySchedToken !== roomBufSchedToken) return;
          if (!syncRoom || !syncRoom.code || !syncRoom.is_playing || syncRoom.awaiting_ready) return;
          if (!roomBufActive || !roomBufPlaying || roomAudioCtx !== wdCtxRef) return;
          if (wdCtxRef.state !== 'running' || (Number(wdCtxRef.currentTime) || 0) <= wdStartCtxTime + 0.01) {
            roomAudioNeedsRecreate = true;
            stopRoomBufSource(false);
            syncAutoplayBlocked = true;
            isPlaying = false;
            syncNowPlaying();
            updatePlayingRowState();
            renderCastSheet();
            showAutoplayResumeToast();
          } else if (wdCtxRef.state === 'running' && (Number(wdCtxRef.currentTime) || 0) > wdStartCtxTime + 0.05) {
            roomAudioNeedsRecreate = false;
          }
        }, 500);
        startRoomUiTicker();
        syncNowPlaying();
        updatePlayingRowState();
        renderCastSheet();
        return true;
      } catch (_) {
        stopRoomBufSource(false);
        return false;
      }
    };

    if (ctx.state !== 'running') {
      try {
        var rp = ctx.resume();
        if (rp && typeof rp.then === 'function') {
          rp.then(function () {
            if (mySchedToken === roomBufSchedToken && ctx.state === 'running') {
              commitSchedule();
            }
          }).catch(function () {});
        }
      } catch (_) {}
      setTimeout(function () {
        if (mySchedToken === roomBufSchedToken && ctx.state !== 'running') {
          if (ctx.state === 'interrupted' || IS_IOS_SAFARI) {
            roomAudioNeedsRecreate = true;
          }
          roomBufActive = true;
          roomBufDuration = buffer.duration;
          roomBufOffset = Math.max(0, Number(canonicalPosSec) || 0);
          syncAutoplayBlocked = true;
          isPlaying = false;
          syncNowPlaying();
          updatePlayingRowState();
          renderCastSheet();
          showAutoplayResumeToast();
        }
      }, 350);
      return false;
    }

    return commitSchedule();
  }

  function applyLiveRoomOffsetNow() {
    resetSyncDriftState();
    if (!syncRoom || !syncRoom.code || !syncRoom.is_playing || syncRoom.awaiting_ready) return;
    if (roomBufActive) {
      var curT = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
      var buf = curT ? getCachedRoomBuffer(curT.path) : null;
      if (buf) {
        scheduleRoomBufAt(buf, 0, 0);
        return;
      }
    }
    if (isRoomHost()) {
      sendFreshHostHeartbeat();
    } else if (audioEl && Math.abs(liveRoomTargetPosSec() - (Number(audioEl.currentTime) || 0)) > 0.08) {
      startPreRollCatchUp();
    }
  }

  function sendUnifiedRoomSeek(targetSec) {
    if (!syncRoom || !syncRoom.code) return;
    if (!canControlRoom()) {
      msToast('Only host can control playback');
      return;
    }
    var safeTarget = Math.max(0, Number(targetSec) || 0);
    cancelSyncPlaybackTasks();
    resetSyncDriftState();
    stopRoomBufSource(false);
    if (audioEl) {
      try { audioEl.pause(); } catch (_) {}
    }
    roomBufOffset = safeTarget;
    curTime = safeTarget;
    isPlaying = false;
    seekCommitGuardUntil = Date.now() + 1800;
    roomAwaitingLocalEcho = true;
    sendSyncMsg({ type: 'room_sync', action: 'seek', position_sec: safeTarget });
    saveLastPlayed(true);
    syncNowPlaying();
    syncNativeMusicNotification(true);
    emitMusicState(true);
  }

  function getDeviceOffsetSec() {
    return (Number(syncManualOffsetMs) || 0) / 1000;
  }

  function getCanonicalAudioPos() {
    if (roomBufActive) {
      if (!(roomBufPlaying && roomAudioCtx)) {
        return Math.max(0, Number(roomBufOffset) || 0);
      }
      return Math.max(0, getRoomBufRawPosSigned() - getDeviceOffsetSec());
    }
    var rawPos = (audioEl && audioEl.readyState >= 1) ? (Number(audioEl.currentTime) || 0) : (curTime || 0);
    return Math.max(0, rawPos - getDeviceOffsetSec());
  }

  function sendFreshHostHeartbeat() {
    if (!syncRoom || !syncRoom.code || !isRoomHost()) return;
    if (syncRoom.awaiting_ready || isSeeking || Date.now() < seekCommitGuardUntil) return;
    if (roomBufScheduled) return;
    if (audioEl && audioEl.seeking) return;
    if (syncRoom.play_at_ts && estServerNowSec() < Number(syncRoom.play_at_ts) + 0.35) return;
    if (roomBufActive && isPlaying) return;
    sendSyncMsg({
      type: 'room_heartbeat',
      is_playing: Boolean(isPlaying),
      position_sec: getCanonicalAudioPos(),
      client_server_ts: estServerNowSec(),
      engine: roomBufActive ? 'webaudio' : 'stream'
    });
  }

  function cancelSyncPlaybackTasks() {
    if (syncPlayTimer) { clearTimeout(syncPlayTimer); syncPlayTimer = null; }
    if (syncBarrierFallbackTimer) { clearTimeout(syncBarrierFallbackTimer); syncBarrierFallbackTimer = null; }
    if (syncCanPlayCleanup) { syncCanPlayCleanup(); syncCanPlayCleanup = null; }
    if (syncCatchUpCleanup) { syncCatchUpCleanup(); syncCatchUpCleanup = null; }
    syncCatchUpInFlight = false;
  }

  function resetSyncDriftState() {
    syncDriftEma = null;
    syncDriftTicks = 0;
    syncRateHoldUntil = 0;
    roomBufDriftStreak = 0;
    roomBufErrEma = null;
    roomLastDriftMs = null;
  }

  function liveRoomCanonicalPosSecAt(serverSec) {
    if (!syncRoom) return 0;
    var base = Number(syncRoom.position_sec || 0);
    if (syncRoom.is_playing && !syncRoom.awaiting_ready) {
      var anchorTs = Math.max(Number(syncRoom.server_ts || 0), Number(syncRoom.play_at_ts || 0));
      if (anchorTs > 0 && serverSec > anchorTs) {
        base += (serverSec - anchorTs) * (playbackSpeed || 1);
      }
    }
    return Math.max(0, base);
  }

  function liveRoomTargetPosSec() {
    return Math.max(0, liveRoomCanonicalPosSecAt(estServerNowSec()) + getDeviceOffsetSec());
  }

  function stopSyncLoops() {
    if (syncDriftTimer) { clearInterval(syncDriftTimer); syncDriftTimer = null; }
    if (syncHostBeatTimer) { clearInterval(syncHostBeatTimer); syncHostBeatTimer = null; }
    cancelSyncPlaybackTasks();
    resetSyncDriftState();
    syncAudioPreloadMode();
    if (audioEl && Math.abs((audioEl.playbackRate || 1) - playbackSpeed) > 0.005) {
      audioEl.playbackRate = playbackSpeed;
    }
  }

  function computeWebAudioPllAction(errEma, baseSpeed, absStreak) {
    var err = Number(errEma) || 0;
    var absErr = Math.abs(err);
    var safeBase = Number(baseSpeed) || 1;
    var streak = Number(absStreak) || 0;
    if (absErr > 0.12) {
      streak++;
      return { action: streak >= 2 ? 'resync' : 'hold_resync', rate: safeBase, streak: streak };
    }
    if (absErr <= 0.08) streak = 0;
    if (absErr > 0.012) {
      var mag = Math.max(0.0012, Math.min(0.0045, absErr * 0.08));
      return { action: 'nudge', rate: safeBase * (1 + (err > 0 ? mag : -mag)), streak: streak };
    }
    if (absErr <= 0.006) {
      return { action: 'lock', rate: safeBase, streak: streak };
    }
    return { action: 'keep', rate: null, streak: streak };
  }

  function ensureSyncLoops() {
    syncAudioPreloadMode();
    if (!syncRoom || !syncRoom.code) {
      stopSyncLoops();
      return;
    }
    if (syncPingTimer) clearInterval(syncPingTimer);
    syncPingTimer = setInterval(function () {
      sendSyncMsg({ type: 'ping', t0: monoNowMs() });
    }, 8000);
    burstSyncClockPings();
    if (isRoomHost()) {
      if (!syncHostBeatTimer) {
        syncHostBeatTimer = setInterval(function () {
          sendFreshHostHeartbeat();
        }, 3000);
      }
    } else if (syncHostBeatTimer) {
      clearInterval(syncHostBeatTimer);
      syncHostBeatTimer = null;
    }
    if (!syncDriftTimer) {
      syncDriftTimer = setInterval(function () {
        if (!syncRoom || !syncRoom.code || !syncRoom.is_playing || syncAutoplayBlocked) return;
        if (syncRoom.awaiting_ready || syncCatchUpInFlight || isSeeking || Date.now() < seekCommitGuardUntil) return;
        if (syncRoom.play_at_ts && estServerNowSec() < Number(syncRoom.play_at_ts) + 0.5) return;
        if (roomBufActive) {
          if (!roomBufPlaying || roomBufScheduled || !roomBufSource) return;
          var rawBufErr = (liveRoomCanonicalPosSecAt(estServerNowSec()) + getDeviceOffsetSec()) - getRoomBufCurrentPos();
          roomLastDriftMs = Math.round(rawBufErr * 1000);
          roomBufErrEma = (roomBufErrEma === null) ? rawBufErr : (roomBufErrEma * 0.55 + rawBufErr * 0.45);
          var pll = computeWebAudioPllAction(roomBufErrEma, playbackSpeed || 1, roomBufDriftStreak);
          roomBufDriftStreak = pll.streak;
          if (pll.action === 'resync') {
            if (Date.now() >= roomBufNextResyncAt) {
              roomBufDriftStreak = 0;
              roomBufErrEma = null;
              roomBufNextResyncAt = Date.now() + 6000;
              var curTrB = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
              var curBuf = curTrB ? getCachedRoomBuffer(curTrB.path) : null;
              if (curBuf) scheduleRoomBufAt(curBuf, 0, 0);
            }
            return;
          }
          if ((pll.action === 'nudge' || pll.action === 'lock') && pll.rate !== null) {
            setRoomBufRateAnchored(pll.rate);
          }
          return;
        }
        if (isRoomHost()) return;
        if (!audioEl || audioEl.paused || audioEl.seeking || audioEl.readyState < 2) return;
        var rawErr = liveRoomTargetPosSec() - (Number(audioEl.currentTime) || 0);
        syncDriftEma = (syncDriftEma === null) ? rawErr : (syncDriftEma * 0.55 + rawErr * 0.45);
        syncDriftTicks++;
        if (syncDriftTicks < 2) return;
        try {
          audioEl.preservesPitch = true;
          if ('webkitPreservesPitch' in audioEl) audioEl.webkitPreservesPitch = true;
        } catch (_) {}
        var hardThresh = IS_IOS_SAFARI ? 0.85 : 0.65;
        var nowMs = Date.now();
        if (Math.abs(syncDriftEma) > hardThresh && nowMs >= syncNextCatchUpAllowedAt) {
          startPreRollCatchUp();
          return;
        }
        var enterThresh = IS_IOS_SAFARI ? 0.18 : 0.06;
        var exitThresh = IS_IOS_SAFARI ? 0.06 : 0.025;
        var curDelta = (audioEl.playbackRate || playbackSpeed) - playbackSpeed;
        if (Math.abs(syncDriftEma) > enterThresh) {
          var dir = syncDriftEma > 0 ? 1 : -1;
          var step = IS_IOS_SAFARI ? 0.02 : Math.min(0.03, Math.max(0.015, Math.abs(syncDriftEma) * 0.08));
          if (!IS_IOS_SAFARI || nowMs >= syncRateHoldUntil || Math.abs(curDelta) <= 0.004) {
            audioEl.playbackRate = Math.max(0.92, Math.min(1.08, playbackSpeed + dir * step));
            if (IS_IOS_SAFARI) syncRateHoldUntil = nowMs + 2500;
          }
        } else if (Math.abs(syncDriftEma) < exitThresh && Math.abs(curDelta) > 0.004) {
          if (!IS_IOS_SAFARI || nowMs >= syncRateHoldUntil) {
            audioEl.playbackRate = playbackSpeed;
            if (IS_IOS_SAFARI) syncRateHoldUntil = nowMs + 1500;
          }
        }
      }, 1000);
    }
  }

  function ensureTrackForSync(raw, streamToken) {
    if (!raw || !raw.path) return -1;
    var relPath = normalizeTrackPath(raw.path, 'server');
    if (!relPath) return -1;
    var origin = (typeof backendOrigin !== 'undefined' && backendOrigin) ? String(backendOrigin) : '';
    var tok = streamToken ? String(streamToken) : '';
    var buildUrl = function (endpoint, extra) {
      if (!origin) return '';
      var u = origin + endpoint + '?path=' + encodeURIComponent(relPath) + (extra || '');
      if (tok) return u + '&token=' + encodeURIComponent(tok);
      return typeof withAuthToken === 'function' ? withAuthToken(u) : u;
    };
    var buildDirectThumb = function (extra) {
      var o = getDirectServerOrigin();
      if (!o) return '';
      var u = o + '/api/v1/storage/thumbnail?path=' + encodeURIComponent(relPath) + (extra || '');
      if (tok) return u + '&token=' + encodeURIComponent(tok);
      return typeof withAuthToken === 'function' ? withAuthToken(u) : u;
    };
    var streamUrl = buildServerStreamUrl(relPath, tok);
    var mParam = Number(raw.mtime) > 0 ? ('&m=' + encodeURIComponent(String(Math.floor(Number(raw.mtime))))) : '';
    var coverUrl = buildDirectThumb('&size=256' + mParam + '&v=4');

    var idx = TRACKS.findIndex(function (t) { return t.source === 'server' && t.path === relPath; });
    if (idx >= 0) {
      if (tok) {
        TRACKS[idx].streamUrl = streamUrl;
        if (!TRACKS[idx].coverUrl || failedCoverSet[TRACKS[idx].coverUrl]) {
          TRACKS[idx].coverUrl = coverUrl;
        }
      }
      return idx;
    }
    var item = {
      key: raw.key || ('server:' + relPath),
      title: raw.title || relPath.split('/').pop() || 'Track',
      artist: raw.artist || 'Server Library',
      metaArtist: raw.artist || '',
      format: raw.format || '',
      folder: raw.folder || 'Server',
      parentDir: getParentDir(relPath),
      path: relPath,
      size: Number(raw.size) || 0,
      mtime: Number(raw.mtime) || 0,
      source: 'server',
      streamUrl: streamUrl,
      coverUrl: coverUrl,
      coverPath: '',
      duration: Number(raw.duration) || 0,
      liked: Boolean(likedSet[raw.key || ('server:' + relPath)]),
      downloaded: false,
      lyrics: []
    };
    TRACKS.push(item);
    return TRACKS.length - 1;
  }

  function waitForBarrierReady(ae, didSeek, timeoutMs, cb) {
    if (syncCanPlayCleanup) { syncCanPlayCleanup(); syncCanPlayCleanup = null; }
    if (!ae) return;
    if (!didSeek && !ae.seeking && ae.readyState >= 2) {
      cb();
      return;
    }
    var done = false;
    var sawSeeked = !didSeek;
    var finish = function () {
      if (done) return;
      done = true;
      if (syncCanPlayCleanup) { syncCanPlayCleanup(); syncCanPlayCleanup = null; }
      cb();
    };
    var check = function () {
      if (sawSeeked && !ae.seeking && ae.readyState >= (didSeek ? 3 : 2)) finish();
    };
    var onSeeked = function () {
      sawSeeked = true;
      if (!ae.seeking && ae.readyState >= 2) finish();
    };
    var tmo = setTimeout(function () {
      if (done) return;
      if (!ae.seeking && ae.readyState >= 2) {
        finish();
      } else {
        done = true;
        if (syncCanPlayCleanup) { syncCanPlayCleanup(); syncCanPlayCleanup = null; }
      }
    }, timeoutMs);
    var safetyChk = didSeek ? setTimeout(function () {
      if (!done && !ae.seeking && ae.readyState >= 3) finish();
    }, 450) : null;
    ae.addEventListener('seeked', onSeeked);
    ae.addEventListener('canplay', check);
    ae.addEventListener('loadeddata', check);
    syncCanPlayCleanup = function () {
      clearTimeout(tmo);
      if (safetyChk) clearTimeout(safetyChk);
      ae.removeEventListener('seeked', onSeeked);
      ae.removeEventListener('canplay', check);
      ae.removeEventListener('loadeddata', check);
    };
  }

  function startPreRollCatchUp() {
    cancelSyncPlaybackTasks();
    resetSyncDriftState();
    syncCatchUpInFlight = true;
    syncNextCatchUpAllowedAt = Date.now() + 6000;
    var ae = ensureAudioEl();
    if (!ae || !syncRoom || !syncRoom.is_playing) {
      syncCatchUpInFlight = false;
      return;
    }
    ae.pause();
    ae.playbackRate = playbackSpeed;
    pendingResumeSeek = 0;

    var performSeekCatchUp = function () {
      if (!syncRoom || !syncRoom.is_playing || syncRoom.awaiting_ready) {
        syncCatchUpInFlight = false;
        return;
      }
      var leadSec = IS_IOS_SAFARI ? 1.5 : 1.0;
      var rawTarget = liveRoomTargetPosSec() + leadSec;
      var catchPos = (Number.isFinite(ae.duration) && ae.duration > 1)
        ? Math.min(rawTarget, ae.duration - 0.5)
        : rawTarget;
      seekCommitGuardUntil = Date.now() + 2000;
      curTime = Math.max(0, catchPos - getDeviceOffsetSec());
      try { ae.currentTime = catchPos; } catch (_) {}
      waitForBarrierReady(ae, true, 3000, function () {
        if (!syncRoom || !syncRoom.is_playing || syncRoom.awaiting_ready) {
          syncCatchUpInFlight = false;
          return;
        }
        var remMs = Math.round((catchPos - liveRoomTargetPosSec()) * 1000);
        var firePlay = function () {
          syncPlayTimer = null;
          syncCatchUpInFlight = false;
          resetSyncDriftState();
          ae.playbackRate = playbackSpeed;
          if (audioCtx && audioCtx.state === 'suspended') audioCtx.resume().catch(function () {});
          ae.play().then(function () {
            syncAutoplayBlocked = false;
            renderCastSheet();
          }).catch(function () {
            syncAutoplayBlocked = true;
            isPlaying = false;
            syncNowPlaying();
            renderCastSheet();
          });
        };
        if (remMs > 15 && remMs <= 3200) {
          syncPlayTimer = setTimeout(firePlay, remMs);
        } else {
          firePlay();
        }
      });
    };

    if (ae.readyState >= 1) {
      performSeekCatchUp();
    } else {
      var firedMeta = false;
      var onMeta = function () {
        if (firedMeta) return;
        firedMeta = true;
        if (syncCatchUpCleanup) { syncCatchUpCleanup(); syncCatchUpCleanup = null; }
        performSeekCatchUp();
      };
      var metaTmo = setTimeout(onMeta, 4000);
      ae.addEventListener('loadedmetadata', onMeta, { once: true });
      syncCatchUpCleanup = function () {
        clearTimeout(metaTmo);
        ae.removeEventListener('loadedmetadata', onMeta);
      };
    }
  }

  function startSyncPlaybackAt(playAtSec, isRoomMode) {
    cancelSyncPlaybackTasks();
    resetSyncDriftState();
    var ae = ensureAudioEl();
    if (!ae) return;
    var firePlay = function () {
      syncPlayTimer = null;
      var curT = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
      if (curT && curT.streamUrl && !isSameAudioSrc(ae, curT.streamUrl)) {
        ae.src = curT.streamUrl;
        ae.load();
        if (isRoomMode && syncRoom && syncRoom.is_playing) {
          startPreRollCatchUp();
          return;
        }
      }
      var livePos = isRoomMode && syncRoom ? liveRoomTargetPosSec() : (Number(ae.currentTime) || curTime || 0);
      if (!ae.seeking && ae.readyState >= 2 && Math.abs((ae.currentTime || 0) - livePos) <= 0.35) {
        ae.playbackRate = playbackSpeed;
        if (audioCtx && audioCtx.state === 'suspended') audioCtx.resume().catch(function () {});
        ae.play().then(function () {
          syncAutoplayBlocked = false;
          renderCastSheet();
        }).catch(function () {
          syncAutoplayBlocked = true;
          isPlaying = false;
          syncNowPlaying();
          renderCastSheet();
        });
      } else if (isRoomMode && syncRoom && syncRoom.is_playing) {
        startPreRollCatchUp();
      } else {
        waitForBarrierReady(ae, false, 2200, function () {
          ae.playbackRate = playbackSpeed;
          if (audioCtx && audioCtx.state === 'suspended') audioCtx.resume().catch(function () {});
          ae.play().then(function () {
            syncAutoplayBlocked = false;
            renderCastSheet();
          }).catch(function () {
            syncAutoplayBlocked = true;
            isPlaying = false;
            syncNowPlaying();
            renderCastSheet();
          });
        });
      }
    };
    var devicePlayAt = (Number(playAtSec) > 0) ? (Number(playAtSec) - getDeviceOffsetSec()) : 0;
    var delayMs = (devicePlayAt > 0) ? Math.round((devicePlayAt - estServerNowSec()) * 1000) : 0;
    if (delayMs > 15 && delayMs <= 3000) {
      syncPlayTimer = setTimeout(firePlay, delayMs);
    } else {
      firePlay();
    }
  }

  function applySyncedPlayback(rawTrack, streamToken, wantPlay, targetPos, playAtSec, isRoomMode, awaitingReady, readyRev) {
    cancelSyncPlaybackTasks();
    resetSyncDriftState();
    if (!rawTrack || !rawTrack.path) return;
    var idx = ensureTrackForSync(rawTrack, streamToken);
    if (idx < 0) return;
    applyingRemoteSync = true;
    try {
      var ae = ensureAudioEl();
      syncAudioPreloadMode();
      var trackChanged = idx !== curIdx;
      var t = TRACKS[idx];
      var safeCanonicalPos = Math.max(0, Number(targetPos) || 0);

      if (isRoomMode && syncRoom && syncRoom.code && t.source === 'server') {
        var myToken = ++roomBufLoadToken;
        if (ae) {
          try { ae.pause(); } catch (_) {}
        }
        clearStaleAudioElForTrack(t);
        curIdx = idx;
        curDuration = Number(t.duration) || 0;
        var fallbackToElement = function () {
          if (myToken !== roomBufLoadToken || !syncRoom || !syncRoom.code) return;
          roomBufActive = false;
          stopRoomUiTicker();
          if (!roomStreamFallbackNotified) {
            roomStreamFallbackNotified = true;
            msToast('Large track: using stream sync mode');
          }
          if (ae && t.streamUrl && (trackChanged || !isSameAudioSrc(ae, t.streamUrl))) {
            crossOriginRetryKey = '';
            ae.src = t.streamUrl;
            ae.load();
          }
          if (wantPlay && awaitingReady && readyRev && ae) {
            ae.pause();
            ae.playbackRate = playbackSpeed;
            var needBarrierSeek = trackChanged || Math.abs((ae.currentTime || 0) - safeCanonicalPos) > 0.04;
            if (needBarrierSeek) {
              seekCommitGuardUntil = Date.now() + 1800;
              if (ae.readyState >= 1) {
                try { ae.currentTime = safeCanonicalPos; } catch (_) { pendingResumeSeek = safeCanonicalPos; }
              } else {
                pendingResumeSeek = safeCanonicalPos;
              }
            }
            curTime = safeCanonicalPos;
            waitForBarrierReady(ae, needBarrierSeek, 8500, function () {
              if (myToken !== roomBufLoadToken || !syncRoom || !syncRoom.awaiting_ready || syncRoom.ready_rev !== readyRev) return;
              syncLastReadyRev = readyRev;
              sendSyncMsg({ type: 'room_ready', ready_rev: readyRev });
            });
          } else if (wantPlay && !awaitingReady && ae) {
            startPreRollCatchUp();
          } else if (ae) {
            ae.pause();
            ae.playbackRate = playbackSpeed;
            if (ae.readyState >= 1) {
              try { ae.currentTime = safeCanonicalPos; } catch (_) { pendingResumeSeek = safeCanonicalPos; }
            } else {
              pendingResumeSeek = safeCanonicalPos;
            }
            curTime = safeCanonicalPos;
          }
          syncNowPlaying();
          updatePlayingRowState();
        };

        if (wantPlay && awaitingReady && readyRev) {
          stopRoomBufSource(false);
          roomBufOffset = safeCanonicalPos;
          curTime = safeCanonicalPos;
          isPlaying = false;
          syncNowPlaying();
          updatePlayingRowState();
          roomBufLoadingPath = t.path;
          loadRoomAudioBuffer(t, t.streamUrl, myToken).then(function (buf) {
            if (roomBufLoadingPath === t.path) roomBufLoadingPath = '';
            if (myToken !== roomBufLoadToken || !syncRoom || !syncRoom.code) return;
            if (buf) {
              roomBufActive = true;
              roomBufTrackPath = t.path;
              roomBufDuration = buf.duration;
              if (syncRoom.awaiting_ready && syncRoom.ready_rev === readyRev) {
                roomBufOffset = safeCanonicalPos;
                syncLastReadyRev = readyRev;
                sendSyncMsg({ type: 'room_ready', ready_rev: readyRev });
              } else if (!syncRoom.awaiting_ready && syncRoom.is_playing) {
                scheduleRoomBufAt(buf, syncRoom.position_sec, syncRoom.play_at_ts || 0);
              } else {
                roomBufOffset = Math.max(0, Number(syncRoom.position_sec) || safeCanonicalPos);
                curTime = roomBufOffset;
                syncNowPlaying();
              }
            } else {
              fallbackToElement();
            }
          });
          syncBarrierFallbackTimer = setTimeout(function () {
            syncBarrierFallbackTimer = null;
            if (syncRoom && syncRoom.awaiting_ready && syncRoom.is_playing && syncRoom.ready_rev === readyRev) {
              syncRoom.awaiting_ready = false;
              var cBuf = getCachedRoomBuffer(t.path);
              if (cBuf && roomBufActive) scheduleRoomBufAt(cBuf, safeCanonicalPos, 0);
              else startSyncPlaybackAt(0, true);
            }
          }, 6000);
          return;
        }

        if (wantPlay && !awaitingReady) {
          stopRoomBufSource(false);
          curTime = safeCanonicalPos;
          syncNowPlaying();
          roomBufLoadingPath = t.path;
          loadRoomAudioBuffer(t, t.streamUrl, myToken).then(function (buf) {
            if (roomBufLoadingPath === t.path) roomBufLoadingPath = '';
            if (myToken !== roomBufLoadToken || !syncRoom || !syncRoom.code || !syncRoom.is_playing || syncRoom.awaiting_ready) return;
            if (buf) {
              scheduleRoomBufAt(buf, safeCanonicalPos, Number(playAtSec) || 0);
            } else {
              fallbackToElement();
            }
          });
          return;
        }

        stopRoomBufSource(false);
        roomBufOffset = safeCanonicalPos;
        curTime = safeCanonicalPos;
        isPlaying = false;
        syncNowPlaying();
        updatePlayingRowState();
        if (Number(t.size) <= ROOM_WEBAUDIO_MAX_BYTES && !getCachedRoomBuffer(t.path)) {
          loadRoomAudioBuffer(t, t.streamUrl, myToken).then(function (buf) {
            if (myToken !== roomBufLoadToken || !syncRoom || !syncRoom.code) return;
            if (buf) {
              roomBufActive = true;
              roomBufTrackPath = t.path;
              roomBufDuration = buf.duration;
              roomBufOffset = safeCanonicalPos;
              if (Number.isFinite(buf.duration) && buf.duration > 0) {
                t.duration = buf.duration;
                curDuration = buf.duration;
              }
              syncNowPlaying();
            }
          });
        }
        return;
      }

      if (trackChanged) {
        curIdx = idx;
        curDuration = Number(t.duration) || 0;
        if (ae && t.streamUrl) {
          crossOriginRetryKey = '';
          ae.src = t.streamUrl;
          ae.load();
        }
      } else if (ae && t.streamUrl && streamToken && ae.src.indexOf(encodeURIComponent(streamToken)) === -1) {
        ae.src = t.streamUrl;
        ae.load();
      }
      var safePos = safeCanonicalPos;
      if (wantPlay && ae) {
        var needPlaySeek = trackChanged || Math.abs((ae.currentTime || 0) - safePos) > 0.25;
        if (needPlaySeek) {
          seekCommitGuardUntil = Date.now() + 900;
          if (ae.readyState >= 1) {
            try { ae.currentTime = safePos; } catch (_) { pendingResumeSeek = safePos; }
          } else {
            pendingResumeSeek = safePos;
          }
        }
        curTime = Math.max(0, safePos - getDeviceOffsetSec());
        startSyncPlaybackAt(playAtSec, false);
      } else if (ae) {
        ae.pause();
        ae.playbackRate = playbackSpeed;
        if (trackChanged || Math.abs((ae.currentTime || 0) - safePos) > 0.08) {
          seekCommitGuardUntil = Date.now() + 900;
          if (ae.readyState >= 1) {
            try { ae.currentTime = safePos; } catch (_) { pendingResumeSeek = safePos; }
          } else {
            pendingResumeSeek = safePos;
          }
        }
        curTime = Math.max(0, safePos - getDeviceOffsetSec());
      }
      syncNowPlaying();
    } finally {
      applyingRemoteSync = false;
    }
  }

  function loadRoomOffsetsMap() {
    try {
      var raw = localStorage.getItem(SYNC_ROOM_OFFSETS_KEY);
      if (!raw) return {};
      var parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== 'object') return {};
      var out = {};
      Object.keys(parsed).forEach(function (k) {
        var n = Number(parsed[k]);
        if (!isNaN(n)) out[String(k).toUpperCase()] = Math.max(-500, Math.min(500, Math.round(n)));
      });
      return out;
    } catch (_) {
      return {};
    }
  }

  function saveRoomOffsetLocal(code, ms) {
    var clamped = Math.max(-500, Math.min(500, Math.round(Number(ms) || 0)));
    var c = String(code || '').toUpperCase().trim();
    if (c) {
      syncRoomOffsetsMap[c] = clamped;
      try { localStorage.setItem(SYNC_ROOM_OFFSETS_KEY, JSON.stringify(syncRoomOffsetsMap)); } catch (_) {}
    }
    try { localStorage.setItem(SYNC_OFFSET_KEY, String(clamped)); } catch (_) {}
    return clamped;
  }

  function removeRoomOffsetLocal(code) {
    var c = String(code || '').toUpperCase().trim();
    if (c && Object.prototype.hasOwnProperty.call(syncRoomOffsetsMap, c)) {
      delete syncRoomOffsetsMap[c];
      try { localStorage.setItem(SYNC_ROOM_OFFSETS_KEY, JSON.stringify(syncRoomOffsetsMap)); } catch (_) {}
    }
  }

  function mergeSavedRoomsOffsets(list) {
    if (!Array.isArray(list)) return;
    var changed = false;
    list.forEach(function (r) {
      if (!r || !r.code) return;
      var c = String(r.code).toUpperCase();
      if (typeof r.my_offset_ms === 'number' && !isNaN(r.my_offset_ms)) {
        syncRoomOffsetsMap[c] = Math.max(-500, Math.min(500, Math.round(r.my_offset_ms)));
        changed = true;
      }
    });
    if (changed) {
      try { localStorage.setItem(SYNC_ROOM_OFFSETS_KEY, JSON.stringify(syncRoomOffsetsMap)); } catch (_) {}
    }
  }

  function getSavedOffsetForRoom(code) {
    var c = String(code || '').toUpperCase().trim();
    if (c) {
      for (var i = 0; i < syncSavedRooms.length; i++) {
        var r = syncSavedRooms[i];
        if (r && String(r.code).toUpperCase() === c && typeof r.my_offset_ms === 'number' && !isNaN(r.my_offset_ms)) {
          return Math.max(-500, Math.min(500, Math.round(r.my_offset_ms)));
        }
      }
      if (Object.prototype.hasOwnProperty.call(syncRoomOffsetsMap, c)) {
        return Math.max(-500, Math.min(500, Math.round(syncRoomOffsetsMap[c])));
      }
    }
    return 0;
  }

  function loadAutoDelayPref() {
    try {
      return localStorage.getItem(SYNC_AUTO_DELAY_KEY) === '1';
    } catch (_) {
      return false;
    }
  }

  function saveAutoDelayPref(on) {
    syncAutoDelayEnabled = Boolean(on);
    try { localStorage.setItem(SYNC_AUTO_DELAY_KEY, syncAutoDelayEnabled ? '1' : '0'); } catch (_) {}
  }

  function loadOutputOffsetsMap() {
    try {
      var raw = localStorage.getItem(SYNC_OUTPUT_OFFSETS_KEY);
      if (!raw) return {};
      var parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== 'object') return {};
      var out = {};
      Object.keys(parsed).forEach(function (k) {
        var n = Number(parsed[k]);
        if (!isNaN(n)) out[String(k)] = Math.max(-500, Math.min(500, Math.round(n)));
      });
      return out;
    } catch (_) {
      return {};
    }
  }

  function saveOutputOffsetProfile(roomCode, outputId, ms) {
    var oid = String(outputId || (syncCurrentOutput && syncCurrentOutput.id) || '').trim();
    if (!oid) return;
    var clamped = Math.max(-500, Math.min(500, Math.round(Number(ms) || 0)));
    syncOutputOffsetsMap[oid] = clamped;
    var c = String(roomCode || '').toUpperCase().trim();
    if (c) syncOutputOffsetsMap[c + '::' + oid] = clamped;
    try { localStorage.setItem(SYNC_OUTPUT_OFFSETS_KEY, JSON.stringify(syncOutputOffsetsMap)); } catch (_) {}
  }

  function detectAudioOutputSync() {
    if (IS_ANDROID_HOST && window.MyServerNativeAndroid && typeof window.MyServerNativeAndroid.getAudioOutputInfo === 'function') {
      try {
        var parsed = JSON.parse(window.MyServerNativeAndroid.getAudioOutputInfo() || '{}');
        if (parsed && parsed.id) {
          return {
            kind: String(parsed.kind || 'speaker'),
            id: String(parsed.id),
            label: String(parsed.label || 'Phone Speaker'),
            defaultEstimateMs: Math.max(-500, Math.min(500, Math.round(Number(parsed.defaultEstimateMs) || 0)))
          };
        }
      } catch (_) {}
      return { kind: 'speaker', id: 'speaker', label: 'Phone Speaker', defaultEstimateMs: 0 };
    }
    return {
      kind: 'speaker',
      id: IS_IOS_SAFARI ? 'web:ios' : 'web:desktop',
      label: IS_IOS_SAFARI ? 'iPad / iPhone Output' : 'Browser Output',
      defaultEstimateMs: 0
    };
  }

  function resolveAutoOffsetForCurrentOutput(roomCode) {
    var c = String(roomCode || '').toUpperCase().trim();
    var oid = syncCurrentOutput && syncCurrentOutput.id ? syncCurrentOutput.id : 'default';
    if (c && Object.prototype.hasOwnProperty.call(syncOutputOffsetsMap, c + '::' + oid)) {
      return syncOutputOffsetsMap[c + '::' + oid];
    }
    if (Object.prototype.hasOwnProperty.call(syncOutputOffsetsMap, oid)) {
      return syncOutputOffsetsMap[oid];
    }
    if (c && Object.prototype.hasOwnProperty.call(syncRoomOffsetsMap, c)) {
      return Math.max(-500, Math.min(500, Math.round(syncRoomOffsetsMap[c])));
    }
    if (c) {
      for (var i = 0; i < syncSavedRooms.length; i++) {
        var r = syncSavedRooms[i];
        if (r && String(r.code).toUpperCase() === c && typeof r.my_offset_ms === 'number' && !isNaN(r.my_offset_ms)) {
          return Math.max(-500, Math.min(500, Math.round(r.my_offset_ms)));
        }
      }
    }
    return Math.max(-500, Math.min(500, Math.round(Number(syncCurrentOutput && syncCurrentOutput.defaultEstimateMs) || 0)));
  }

  function applyAutoDelayIfEnabled(opts) {
    if (!syncAutoDelayEnabled) {
      updateOffsetUi();
      return;
    }
    var code = (syncRoom && syncRoom.code) ? String(syncRoom.code).toUpperCase().trim() : '';
    var nextOff = resolveAutoOffsetForCurrentOutput(code);
    var changed = nextOff !== syncManualOffsetMs;
    syncManualOffsetMs = saveRoomOffsetLocal(code, nextOff);
    updateOffsetUi();
    if (changed) {
      if (code) sendSyncMsg({ type: 'room_set_device_offset', code: code, offset_ms: syncManualOffsetMs });
      applyLiveRoomOffsetNow();
      if (opts && opts.toast) {
        msToast('Auto Sync Delay: ' + syncCurrentOutput.label + ' (' + (syncManualOffsetMs > 0 ? '+' : '') + syncManualOffsetMs + ' ms)');
      }
    }
  }

  function bindAudioOutputWatcherOnce() {
    if (audioOutputWatcherBound) return;
    audioOutputWatcherBound = true;
    if (!IS_ANDROID_HOST && typeof navigator !== 'undefined' && navigator.mediaDevices && typeof navigator.mediaDevices.addEventListener === 'function') {
      try {
        navigator.mediaDevices.addEventListener('devicechange', function () {
          refreshAudioOutputInfo(true);
        });
      } catch (_) {}
    }
  }

  function refreshAudioOutputInfo(applyIfChanged) {
    var prevId = syncCurrentOutput ? syncCurrentOutput.id : '';
    var syncInfo = detectAudioOutputSync();
    syncCurrentOutput = syncInfo;
    if (applyIfChanged && prevId && prevId !== syncInfo.id) {
      applyAutoDelayIfEnabled({ toast: Boolean(syncRoom && syncRoom.code) });
    } else {
      updateOffsetUi();
    }
    if (!IS_ANDROID_HOST && typeof navigator !== 'undefined' && navigator.mediaDevices && typeof navigator.mediaDevices.enumerateDevices === 'function') {
      navigator.mediaDevices.enumerateDevices().then(function (devs) {
        if (!Array.isArray(devs)) return;
        var outs = devs.filter(function (d) { return d && d.kind === 'audiooutput' && d.label; });
        var btRe = /bluetooth|airpods|buds|jbl|sony|bose|marshall|beats|tws|headset|wireless/i;
        var picked = null;
        for (var i = 0; i < outs.length; i++) {
          if (btRe.test(outs[i].label)) { picked = outs[i]; break; }
        }
        if (picked) {
          var cleanId = 'bt:' + String(picked.label).toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '').slice(0, 40);
          var prev2 = syncCurrentOutput ? syncCurrentOutput.id : '';
          syncCurrentOutput = { kind: 'bluetooth', id: cleanId || 'bt:device', label: String(picked.label).trim().slice(0, 40), defaultEstimateMs: 140 };
          if (applyIfChanged && prev2 !== syncCurrentOutput.id) {
            applyAutoDelayIfEnabled({ toast: Boolean(syncRoom && syncRoom.code) });
          } else {
            updateOffsetUi();
          }
        }
      }).catch(function () {});
    }
  }

  function handleAudioOutputChanged(rawJson) {
    var prevId = syncCurrentOutput ? syncCurrentOutput.id : '';
    try {
      var parsed = (typeof rawJson === 'string') ? JSON.parse(rawJson || '{}') : (rawJson || {});
      if (parsed && parsed.id) {
        syncCurrentOutput = {
          kind: String(parsed.kind || 'speaker'),
          id: String(parsed.id),
          label: String(parsed.label || 'Phone Speaker'),
          defaultEstimateMs: Math.max(-500, Math.min(500, Math.round(Number(parsed.defaultEstimateMs) || 0)))
        };
      } else {
        syncCurrentOutput = detectAudioOutputSync();
      }
    } catch (_) {
      syncCurrentOutput = detectAudioOutputSync();
    }
    if (prevId !== syncCurrentOutput.id) {
      applyAutoDelayIfEnabled({ toast: Boolean(syncRoom && syncRoom.code) });
    } else {
      updateOffsetUi();
    }
  }

  function handleMicPermissionResult(granted) {
    var fn = pendingMicPermResolve;
    pendingMicPermResolve = null;
    if (typeof fn === 'function') fn(Boolean(granted));
  }

  function buildCalibrationChirpTemplates(sampleRate) {
    var sr = Math.max(8000, Number(sampleRate) || 48000);
    var dur = 0.09;
    var n = Math.max(32, Math.round(sr * dur));
    var f0 = 1200;
    var f1 = 4200;
    var play = new Float32Array(n);
    var refI = new Float32Array(n);
    var refQ = new Float32Array(n);
    var normI = 0;
    var normQ = 0;
    for (var i = 0; i < n; i++) {
      var t = i / sr;
      var hann = 0.5 * (1 - Math.cos((2 * Math.PI * i) / (n - 1)));
      var phi = 2 * Math.PI * (f0 * t + (0.5 * (f1 - f0) * t * t) / dur);
      var ri = hann * Math.cos(phi);
      var rq = hann * Math.sin(phi);
      play[i] = 0.55 * ri;
      refI[i] = ri;
      refQ[i] = rq;
      normI += ri * ri;
      normQ += rq * rq;
    }
    return {
      play: play,
      refI: refI,
      refQ: refQ,
      normI: normI || 1,
      normQ: normQ || 1,
      sampleRate: sr,
      length: n,
      durationSec: dur
    };
  }

  function decimateSignal4x(samples) {
    var srcLen = samples ? samples.length : 0;
    var outLen = Math.floor(srcLen / 4);
    var out = new Float32Array(outLen);
    for (var i = 0; i < outLen; i++) {
      var j = i * 4;
      out[i] = 0.25 * (samples[j] + samples[j + 1] + samples[j + 2] + samples[j + 3]);
    }
    return out;
  }

  function decimateSignal2x(samples) {
    var srcLen = samples ? samples.length : 0;
    var outLen = Math.floor(srcLen / 2);
    var out = new Float32Array(outLen);
    for (var i = 0; i < outLen; i++) {
      var j = i * 2;
      out[i] = 0.5 * (samples[j] + samples[j + 1]);
    }
    return out;
  }

  function prepareCalibrationSignal(pcm, sampleRate) {
    var sr = Math.max(8000, Number(sampleRate) || 48000);
    var decPcm;
    var decRate;
    if (sr >= 38000) {
      decPcm = decimateSignal4x(pcm);
      decRate = sr / 4;
    } else if (sr >= 20000) {
      decPcm = decimateSignal2x(pcm);
      decRate = sr / 2;
    } else {
      decPcm = pcm;
      decRate = sr;
    }
    var tpl = buildCalibrationChirpTemplates(decRate);
    var prefixSq = new Float64Array(decPcm.length + 1);
    for (var pi = 0; pi < decPcm.length; pi++) {
      var pv = decPcm[pi];
      prefixSq[pi + 1] = prefixSq[pi] + pv * pv;
    }
    return { decPcm: decPcm, decRate: decRate, tpl: tpl, prefixSq: prefixSq };
  }

  function decodeBase64Pcm16ToFloat32(b64) {
    var s = String(b64 || '');
    if (!s || typeof atob !== 'function') return new Float32Array(0);
    var bin = atob(s);
    var sampleCount = Math.floor(bin.length / 2);
    var out = new Float32Array(sampleCount);
    for (var i = 0; i < sampleCount; i++) {
      var lo = bin.charCodeAt(i * 2) & 0xFF;
      var hi = bin.charCodeAt(i * 2 + 1) & 0xFF;
      var val = (hi << 8) | lo;
      if (val >= 0x8000) val -= 0x10000;
      out[i] = val / 32768.0;
    }
    return out;
  }

  function detectChirpArrivalSec(recordedPcm, sampleRate, recStartServerSec, slotChirpServerSec, precomputed) {
    var decPcm = (precomputed && precomputed.decPcm) ? precomputed.decPcm : decimateSignal4x(recordedPcm);
    var decRate = (precomputed && precomputed.decRate) ? precomputed.decRate : (sampleRate / 4);
    var tpl = (precomputed && precomputed.tpl) ? precomputed.tpl : buildCalibrationChirpTemplates(decRate);
    var L = tpl.length;
    var N = decPcm.length;
    if (N <= L + 4) {
      return { detected: false, arrivalSec: 0, deltaMs: 0, peakVal: 0, snr: 0 };
    }
    var prefixSq = (precomputed && precomputed.prefixSq) ? precomputed.prefixSq : null;
    if (!prefixSq) {
      prefixSq = new Float64Array(N + 1);
      for (var pi = 0; pi < N; pi++) {
        var pv = decPcm[pi];
        prefixSq[pi + 1] = prefixSq[pi] + pv * pv;
      }
    }
    var startLag = Math.max(0, Math.floor((slotChirpServerSec - 0.25 - recStartServerSec) * decRate));
    var endLag = Math.min(N - L - 1, Math.ceil((slotChirpServerSec + 0.70 - recStartServerSec) * decRate));
    if (endLag <= startLag) {
      return { detected: false, arrivalSec: 0, deltaMs: 0, peakVal: 0, snr: 0 };
    }
    var refI = tpl.refI;
    var refQ = tpl.refQ;
    var invSqrtI = 1 / Math.sqrt(tpl.normI);
    var invSqrtQ = 1 / Math.sqrt(tpl.normQ);

    var nccAt = function (m) {
      var winE = prefixSq[m + L] - prefixSq[m];
      if (winE < 1e-8) return 0;
      var invW = 1 / Math.sqrt(winE);
      var dotI = 0;
      var dotQ = 0;
      for (var k = 0; k < L; k++) {
        var s = decPcm[m + k];
        dotI += s * refI[k];
        dotQ += s * refQ[k];
      }
      var ni = dotI * invW * invSqrtI;
      var nq = dotQ * invW * invSqrtQ;
      return Math.sqrt(ni * ni + nq * nq);
    };

    var coarseVals = [];
    var coarseCandidates = [];
    var stride = 4;
    for (var m = startLag; m <= endLag; m += stride) {
      var v = nccAt(m);
      coarseVals.push(v);
      coarseCandidates.push({ lag: m, val: v });
    }
    coarseVals.sort(function (a, b) { return a - b; });
    var medianNoise = coarseVals.length ? coarseVals[Math.floor(coarseVals.length * 0.5)] : 0;

    coarseCandidates.sort(function (a, b) { return b.val - a.val; });
    var topPeaks = [];
    var minSep = Math.max(8, Math.floor(L * 0.5));
    for (var ci = 0; ci < coarseCandidates.length && topPeaks.length < 3; ci++) {
      var cand = coarseCandidates[ci];
      var tooClose = false;
      for (var ti = 0; ti < topPeaks.length; ti++) {
        if (Math.abs(cand.lag - topPeaks[ti].lag) < minSep) { tooClose = true; break; }
      }
      if (!tooClose) topPeaks.push(cand);
    }

    var bestLag = startLag;
    var bestVal = -1;
    for (var p = 0; p < topPeaks.length; p++) {
      var lo = Math.max(startLag, topPeaks[p].lag - 12);
      var hi = Math.min(endLag, topPeaks[p].lag + 12);
      for (var fm = lo; fm <= hi; fm++) {
        var fv = nccAt(fm);
        if (fv > bestVal) {
          bestVal = fv;
          bestLag = fm;
        }
      }
    }

    var fracLag = bestLag;
    if (bestLag > startLag && bestLag < endLag) {
      var vL = nccAt(bestLag - 1);
      var vC = bestVal;
      var vR = nccAt(bestLag + 1);
      var denom = (vL - 2 * vC + vR);
      if (Math.abs(denom) > 1e-9) {
        var delta = 0.5 * (vL - vR) / denom;
        if (delta >= -1 && delta <= 1) fracLag = bestLag + delta;
      }
    }

    var snr = bestVal / (medianNoise + 1e-6);
    var detected = bestVal >= 0.14 && snr >= 3.2;
    var arrivalSec = recStartServerSec + fracLag / decRate;
    var deltaMs = (arrivalSec - slotChirpServerSec) * 1000;
    return { detected: detected, arrivalSec: arrivalSec, deltaMs: deltaMs, peakVal: bestVal, snr: snr };
  }

  function computeRelativeCalibrationOffsets(measurements) {
    var arr = Array.isArray(measurements) ? measurements : [];
    var detected = [];
    var missing = [];
    for (var i = 0; i < arr.length; i++) {
      var item = arr[i];
      if (!item) continue;
      if (item.detected && Number.isFinite(item.deltaMs)) {
        detected.push(item);
      } else {
        missing.push(String(item.device_name || item.device_id || 'Device'));
      }
    }
    if (detected.length < 2) {
      return { ok: false, offsets: {}, missing: missing, refMs: 0 };
    }
    var minD = detected[0].deltaMs;
    var maxD = detected[0].deltaMs;
    for (var j = 1; j < detected.length; j++) {
      if (detected[j].deltaMs < minD) minD = detected[j].deltaMs;
      if (detected[j].deltaMs > maxD) maxD = detected[j].deltaMs;
    }
    var refD = (maxD - minD > 480) ? ((minD + maxD) * 0.5) : minD;
    var offsets = {};
    for (var k = 0; k < detected.length; k++) {
      var raw = detected[k].deltaMs - refD;
      var rounded = Math.round(raw / 5) * 5;
      offsets[String(detected[k].device_id)] = Math.max(-500, Math.min(500, rounded));
    }
    return { ok: true, offsets: offsets, missing: missing, refMs: refD };
  }

  function updateCalUi(busy, text) {
    var calBtn = $('btnMsRoomCalibrate');
    if (calBtn) {
      calBtn.classList.toggle('is-busy', Boolean(busy));
      calBtn.textContent = busy ? 'Calibrating...' : 'Auto Calibrate';
    }
    var stBox = $('msRoomCalStatus');
    var stTxt = $('msRoomCalStatusText');
    if (stBox) stBox.hidden = !busy;
    if (stTxt && text) stTxt.textContent = text;
  }

  function cleanupCalibration() {
    var st = syncCalState;
    syncCalState = null;
    if (st) {
      if (Array.isArray(st.timerIds)) {
        st.timerIds.forEach(function (tid) { clearTimeout(tid); });
      }
      if (Array.isArray(st.chirpSources)) {
        st.chirpSources.forEach(function (cs) {
          try { cs.stop(); } catch (_) {}
          try { cs.disconnect(); } catch (_) {}
        });
      }
      if (st.useNativeMic && window.MyServerNativeAndroid && typeof window.MyServerNativeAndroid.stopNativeCalCapture === 'function') {
        try { window.MyServerNativeAndroid.stopNativeCalCapture(); } catch (_) {}
      }
      if (st.procNode) {
        try { st.procNode.onaudioprocess = null; } catch (_) {}
        try { st.procNode.disconnect(); } catch (_) {}
      }
      if (st.srcNode) {
        try { st.srcNode.disconnect(); } catch (_) {}
      }
      if (st.muteGain) {
        try { st.muteGain.disconnect(); } catch (_) {}
      }
      if (st.stream && typeof st.stream.getTracks === 'function') {
        try {
          st.stream.getTracks().forEach(function (tr) {
            try { tr.stop(); } catch (_) {}
          });
        } catch (_) {}
      }
    }
    updateCalUi(false, '');
  }

  function hasNativeCalMic() {
    return Boolean(
      IS_ANDROID_HOST
      && window.MyServerNativeAndroid
      && typeof window.MyServerNativeAndroid.startNativeCalCapture === 'function'
      && typeof window.MyServerNativeAndroid.takeNativeCalAudioPayload === 'function'
    );
  }

  function canUseMicForCalibration() {
    return Boolean(
      hasNativeCalMic()
      || (typeof navigator !== 'undefined' && navigator.mediaDevices && typeof navigator.mediaDevices.getUserMedia === 'function')
    );
  }

  function ensureNativeMicPermission() {
    if (!IS_ANDROID_HOST || !window.MyServerNativeAndroid || typeof window.MyServerNativeAndroid.hasRecordAudioPermission !== 'function') {
      return Promise.resolve(true);
    }
    try {
      if (window.MyServerNativeAndroid.hasRecordAudioPermission()) return Promise.resolve(true);
    } catch (_) {}
    return new Promise(function (resolve) {
      var settled = false;
      var done = function (ok) {
        if (settled) return;
        settled = true;
        clearTimeout(tmo);
        if (pendingMicPermResolve === done) pendingMicPermResolve = null;
        resolve(Boolean(ok));
      };
      var tmo = setTimeout(function () { done(false); }, 20000);
      pendingMicPermResolve = done;
      try {
        window.MyServerNativeAndroid.requestRecordAudioPermission();
      } catch (_) {
        done(false);
      }
    });
  }

  function requestCalibrationMicStream() {
    return ensureNativeMicPermission().then(function (ok) {
      if (!ok) {
        var e = new Error('mic_denied');
        e.code = 'mic_denied';
        throw e;
      }
      if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== 'function') {
        var e2 = new Error('mic_unavailable');
        e2.code = 'mic_unavailable';
        throw e2;
      }
      return navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: false,
          noiseSuppression: false,
          autoGainControl: false
        }
      });
    });
  }

  function combineMultiPassChirpDetections(passResults) {
    var arr = Array.isArray(passResults) ? passResults : [];
    var det = arr.filter(function (r) { return r && r.detected && Number.isFinite(r.deltaMs); });
    if (!det.length) {
      var bestMiss = null;
      for (var mi = 0; mi < arr.length; mi++) {
        var mr = arr[mi];
        if (mr && (!bestMiss || (Number(mr.snr) || 0) > (Number(bestMiss.snr) || 0))) bestMiss = mr;
      }
      return bestMiss || { detected: false, arrivalSec: 0, deltaMs: 0, peakVal: 0, snr: 0 };
    }
    if (det.length === 1) return det[0];
    det.sort(function (a, b) { return (Number(b.snr) || 0) - (Number(a.snr) || 0); });
    if (det.length === 2) {
      if (Math.abs(det[0].deltaMs - det[1].deltaMs) <= 45) {
        return {
          detected: true,
          arrivalSec: (Number(det[0].arrivalSec) + Number(det[1].arrivalSec)) * 0.5,
          deltaMs: (det[0].deltaMs + det[1].deltaMs) * 0.5,
          peakVal: ((Number(det[0].peakVal) || 0) + (Number(det[1].peakVal) || 0)) * 0.5,
          snr: ((Number(det[0].snr) || 0) + (Number(det[1].snr) || 0)) * 0.5
        };
      }
      return det[0];
    }
    var deltas = det.map(function (r) { return r.deltaMs; }).sort(function (a, b) { return a - b; });
    var mIdx = Math.floor(deltas.length / 2);
    var medDelta = deltas.length % 2 === 1 ? deltas[mIdx] : (deltas[mIdx - 1] + deltas[mIdx]) * 0.5;
    return {
      detected: true,
      arrivalSec: det[0].arrivalSec,
      deltaMs: medDelta,
      peakVal: det[0].peakVal,
      snr: det[0].snr
    };
  }

  function finishCalibrationAnalysis(calId, slotList, pcm, sampleRate, recStartServerSec) {
    if (!pcm || !pcm.length) {
      sendSyncMsg({ type: 'room_calibrate_cancel', cal_id: calId, reason: 'No microphone audio captured' });
      return;
    }
    var precomp = prepareCalibrationSignal(pcm, sampleRate);
    var measurements = slotList.map(function (sl) {
      var tsList = (Array.isArray(sl.chirp_ts_list) && sl.chirp_ts_list.length) ? sl.chirp_ts_list : [sl.chirp_ts];
      var passResults = tsList.map(function (cts) {
        return detectChirpArrivalSec(null, sampleRate, recStartServerSec, Number(cts), precomp);
      });
      var det = combineMultiPassChirpDetections(passResults);
      return {
        device_id: sl.device_id,
        device_name: sl.device_name,
        detected: det.detected,
        deltaMs: det.deltaMs,
        peakVal: det.peakVal,
        snr: det.snr
      };
    });
    var rel = computeRelativeCalibrationOffsets(measurements);
    if (rel.ok) {
      sendSyncMsg({
        type: 'room_calibrate_result',
        cal_id: calId,
        offsets: rel.offsets,
        missing: rel.missing
      });
    } else {
      sendSyncMsg({
        type: 'room_calibrate_cancel',
        cal_id: calId,
        reason: 'Could not hear enough devices. Raise volume and place devices closer.'
      });
    }
  }

  function handleNativeCalAudioReady(calId) {
    if (!syncCalState || syncCalState.calId !== calId || !syncCalState.isListener) return;
    var slotList = syncCalState.slots;
    var rawJson = '';
    try {
      rawJson = window.MyServerNativeAndroid.takeNativeCalAudioPayload() || '';
    } catch (_) {
      rawJson = '';
    }
    var curSt = syncCalState;
    if (curSt) curSt.useNativeMic = false;
    cleanupCalibration();
    if (!rawJson) {
      sendSyncMsg({ type: 'room_calibrate_cancel', cal_id: calId, reason: 'No microphone audio captured' });
      return;
    }
    try {
      var payload = JSON.parse(rawJson);
      var pcm = decodeBase64Pcm16ToFloat32(payload.pcm16B64);
      var sr = Math.max(8000, Number(payload.sampleRate) || 16000);
      var recStartServerSec = (Number(payload.startWallMs) / 1000) + (estServerNowSec() - Date.now() / 1000);
      finishCalibrationAnalysis(calId, slotList, pcm, sr, recStartServerSec);
    } catch (_) {
      sendSyncMsg({ type: 'room_calibrate_cancel', cal_id: calId, reason: 'Could not decode microphone audio' });
    }
  }

  function handleNativeCalAudioError(calId, errMsg) {
    if (!syncCalState || syncCalState.calId !== calId) return;
    var curSt = syncCalState;
    if (curSt) curSt.useNativeMic = false;
    cleanupCalibration();
    sendSyncMsg({ type: 'room_calibrate_cancel', cal_id: calId, reason: String(errMsg || 'Native microphone error') });
  }

  function startAcousticCalibration() {
    if (!syncRoom || !syncRoom.code) {
      msToast('Join a room first');
      return;
    }
    if (syncCalState) {
      msToast('Calibration already in progress');
      return;
    }
    if (getAwakeRoomMemberCount() < 2) {
      msToast('Need at least 2 awake devices in the room');
      return;
    }
    if (!canUseMicForCalibration()) {
      msToast('Start Auto Calibrate from your Android phone (mic requires HTTPS)');
      return;
    }
    unlockRoomAudioCtx(Boolean(!roomBufPlaying || roomAudioNeedsRecreate || IS_IOS_SAFARI));
    detectClockSleepJump(false);
    ensureFreshSyncWs(true);
    updateCalUi(true, 'Requesting microphone...');
    if (hasNativeCalMic()) {
      ensureNativeMicPermission().then(function (ok) {
        if (!ok) {
          updateCalUi(false, '');
          msToast('Microphone permission denied');
          return;
        }
        if (!syncRoom || !syncRoom.code) {
          updateCalUi(false, '');
          return;
        }
        syncCalState = {
          pending: true,
          useNativeMic: true,
          calId: '',
          isListener: true,
          stream: null,
          timerIds: [],
          chirpSources: [],
          chunks: [],
          totalSamples: 0,
          sampleRate: 16000,
          startEstimates: []
        };
        var guardIdN = setTimeout(function () {
          if (syncCalState && syncCalState.pending) {
            cleanupCalibration();
            msToast('Calibration timed out');
          }
        }, 6000);
        syncCalState.timerIds.push(guardIdN);
        updateCalUi(true, 'Starting calibration...');
        if (!sendSyncMsg({ type: 'room_calibrate_start' }, true)) {
          cleanupCalibration();
          msToast('Sync offline, try again');
        }
      });
      return;
    }
    requestCalibrationMicStream().then(function (stream) {
      if (!syncRoom || !syncRoom.code) {
        stream.getTracks().forEach(function (tr) { try { tr.stop(); } catch (_) {} });
        updateCalUi(false, '');
        return;
      }
      syncCalState = {
        pending: true,
        useNativeMic: false,
        calId: '',
        isListener: true,
        stream: stream,
        timerIds: [],
        chirpSources: [],
        chunks: [],
        totalSamples: 0,
        sampleRate: 48000,
        startEstimates: []
      };
      var guardId = setTimeout(function () {
        if (syncCalState && syncCalState.pending) {
          cleanupCalibration();
          msToast('Calibration timed out');
        }
      }, 6000);
      syncCalState.timerIds.push(guardId);
      updateCalUi(true, 'Starting calibration...');
      if (!sendSyncMsg({ type: 'room_calibrate_start' }, true)) {
        cleanupCalibration();
        msToast('Sync offline, try again');
      }
    }).catch(function (err) {
      updateCalUi(false, '');
      var eName = (err && (err.code || err.name)) ? String(err.code || err.name) : '';
      if (eName === 'mic_denied' || eName === 'NotAllowedError' || eName === 'PermissionDeniedError') {
        msToast('Microphone permission denied');
      } else {
        msToast('Microphone unavailable' + (eName ? (' (' + eName + ')') : ''));
      }
    });
  }

  function handleCalibratePlan(msg) {
    if (!msg || !msg.cal_id || !syncRoom || msg.code !== syncRoom.code) return;
    var myId = ensureSyncDeviceId();
    var isListener = msg.listener_device_id === myId;
    var useNativeMic = Boolean(isListener && syncCalState && syncCalState.useNativeMic && hasNativeCalMic());
    var preStream = (isListener && !useNativeMic && syncCalState && syncCalState.stream) ? syncCalState.stream : null;
    if (syncCalState) {
      if (Array.isArray(syncCalState.timerIds)) {
        syncCalState.timerIds.forEach(function (tid) { clearTimeout(tid); });
      }
      if (!preStream && syncCalState.stream) {
        try { syncCalState.stream.getTracks().forEach(function (tr) { tr.stop(); }); } catch (_) {}
      }
    }
    cancelSyncPlaybackTasks();
    stopRoomBufSource(true);
    if (audioEl) {
      try { audioEl.pause(); } catch (_) {}
    }
    isPlaying = false;
    syncNowPlaying();
    updatePlayingRowState();

    var ctx = ensureRoomAudioCtx();
    var slots = Array.isArray(msg.slots) ? msg.slots : [];
    var calState = {
      pending: false,
      useNativeMic: useNativeMic,
      calId: msg.cal_id,
      isListener: isListener,
      slots: slots,
      startTs: Number(msg.start_ts) || estServerNowSec(),
      endTs: Number(msg.end_ts) || (estServerNowSec() + 4.5),
      stream: preStream,
      srcNode: null,
      procNode: null,
      muteGain: null,
      chunks: [],
      totalSamples: 0,
      sampleRate: ctx ? (Number(ctx.sampleRate) || 48000) : 48000,
      startEstimates: [],
      timerIds: [],
      chirpSources: []
    };
    syncCalState = calState;
    syncPingSamples = [];
    syncRecentRtts = [];
    syncMinRttMs = Infinity;
    syncClockResetMonoMs = monoNowMs();
    syncWakeRecalUntilMs = Date.now() + 2600;
    [0, 110, 230, 370, 540].forEach(function (d) {
      calState.timerIds.push(setTimeout(function () {
        if (syncCalState === calState) sendSyncMsg({ type: 'ping', t0: monoNowMs() });
      }, d));
    });

    var progressEvents = [];
    slots.forEach(function (sl, idx) {
      var tsList = (Array.isArray(sl.chirp_ts_list) && sl.chirp_ts_list.length) ? sl.chirp_ts_list : [sl.chirp_ts];
      tsList.forEach(function (cts, pIdx) {
        progressEvents.push({ ts: Number(cts), order: pIdx * slots.length + idx + 1 });
      });
    });
    progressEvents.sort(function (a, b) { return a.ts - b.ts; });
    var totalChirps = progressEvents.length || slots.length;
    updateCalUi(true, 'Syncing clock... (0/' + totalChirps + ')');

    progressEvents.forEach(function (pe, peIdx) {
      var waitProgressMs = Math.max(0, Math.round((pe.ts - estServerNowSec()) * 1000));
      calState.timerIds.push(setTimeout(function () {
        if (syncCalState !== calState) return;
        updateCalUi(true, 'Calibrating... (' + (peIdx + 1) + '/' + totalChirps + ')');
      }, waitProgressMs));
    });

    if (ctx) {
      if (ctx.state !== 'running') {
        try {
          var rp = ctx.resume();
          if (rp && typeof rp.catch === 'function') rp.catch(function () {});
        } catch (_) {}
      }
      var ownSlot = null;
      for (var si = 0; si < slots.length; si++) {
        if (slots[si] && slots[si].device_id === myId) { ownSlot = slots[si]; break; }
      }
      if (ownSlot) {
        var tplPlay = null;
        try {
          tplPlay = buildCalibrationChirpTemplates(ctx.sampleRate);
        } catch (_) {}
        var ownTsList = (Array.isArray(ownSlot.chirp_ts_list) && ownSlot.chirp_ts_list.length) ? ownSlot.chirp_ts_list : [ownSlot.chirp_ts];
        if (tplPlay) {
          ownTsList.forEach(function (cts) {
            var schedDelayMs = Math.max(0, Math.round((Number(cts) - estServerNowSec() - 0.30) * 1000));
            calState.timerIds.push(setTimeout(function () {
              if (syncCalState !== calState) return;
              try {
                var cBuf = ctx.createBuffer(1, tplPlay.length, tplPlay.sampleRate);
                cBuf.getChannelData(0).set(tplPlay.play);
                var cSrc = ctx.createBufferSource();
                var cGain = ctx.createGain();
                cGain.gain.value = 1;
                cSrc.buffer = cBuf;
                cSrc.connect(cGain);
                cGain.connect(ctx.destination);
                var dacNow = getRoomDacCtxNow(ctx);
                var whenCtx = Math.max(Number(ctx.currentTime) + 0.04, dacNow + (Number(cts) - estServerNowSec()));
                cSrc.start(whenCtx);
                calState.chirpSources.push(cSrc);
              } catch (_) {}
            }, schedDelayMs));
          });
        }
      }

      if (isListener && !useNativeMic && preStream && typeof ctx.createMediaStreamSource === 'function' && typeof ctx.createScriptProcessor === 'function') {
        try {
          var srcNode = ctx.createMediaStreamSource(preStream);
          var procNode = ctx.createScriptProcessor(4096, 1, 1);
          var muteGain = ctx.createGain();
          muteGain.gain.value = 0;
          procNode.onaudioprocess = function (ev) {
            if (syncCalState !== calState) return;
            var inp = ev.inputBuffer.getChannelData(0);
            var copy = new Float32Array(inp.length);
            copy.set(inp);
            calState.chunks.push(copy);
            calState.totalSamples += copy.length;
            var srvNow = estServerNowSec();
            calState.startEstimates.push({
              est: srvNow - (calState.totalSamples / calState.sampleRate),
              srvNow: srvNow
            });
          };
          srcNode.connect(procNode);
          procNode.connect(muteGain);
          muteGain.connect(ctx.destination);
          calState.srcNode = srcNode;
          calState.procNode = procNode;
          calState.muteGain = muteGain;
        } catch (_) {
          cleanupCalibration();
          sendSyncMsg({ type: 'room_calibrate_cancel', cal_id: msg.cal_id, reason: 'Could not start microphone capture' });
          return;
        }
      }
    }

    if (isListener && useNativeMic) {
      var recDurMs = Math.max(1500, Math.min(12000, Math.round((calState.endTs - estServerNowSec()) * 1000) + 250));
      var startedOk = false;
      try {
        startedOk = Boolean(window.MyServerNativeAndroid.startNativeCalCapture(msg.cal_id, recDurMs));
      } catch (_) {
        startedOk = false;
      }
      if (!startedOk) {
        cleanupCalibration();
        sendSyncMsg({ type: 'room_calibrate_cancel', cal_id: msg.cal_id, reason: 'Could not start native microphone' });
        return;
      }
      calState.timerIds.push(setTimeout(function () {
        if (syncCalState === calState) {
          cleanupCalibration();
          sendSyncMsg({ type: 'room_calibrate_cancel', cal_id: msg.cal_id, reason: 'Microphone capture timed out' });
        }
      }, recDurMs + 4500));
    } else if (isListener) {
      var finishWaitMs = Math.max(600, Math.round((calState.endTs - estServerNowSec()) * 1000));
      calState.timerIds.push(setTimeout(function () {
        if (syncCalState !== calState) return;
        var chunks = calState.chunks;
        var total = calState.totalSamples;
        var sr = calState.sampleRate;
        var rawEsts = calState.startEstimates.slice();
        var postBurst = rawEsts.filter(function (x) { return x && x.srvNow >= calState.startTs - 0.35; });
        var ests = (postBurst.length ? postBurst : rawEsts).map(function (x) {
          return (x && typeof x === 'object') ? x.est : Number(x);
        }).sort(function (a, b) { return a - b; });
        var calId = calState.calId;
        var slotList = calState.slots;
        cleanupCalibration();
        if (!total || !ests.length) {
          sendSyncMsg({ type: 'room_calibrate_cancel', cal_id: calId, reason: 'No microphone audio captured' });
          return;
        }
        var pcm = new Float32Array(total);
        var pos = 0;
        for (var ci = 0; ci < chunks.length; ci++) {
          pcm.set(chunks[ci], pos);
          pos += chunks[ci].length;
        }
        var recStart = ests[Math.floor(ests.length * 0.5)];
        finishCalibrationAnalysis(calId, slotList, pcm, sr, recStart);
      }, finishWaitMs));
    } else {
      var nonListMs = Math.max(1000, Math.round((calState.endTs - estServerNowSec()) * 1000) + 4000);
      calState.timerIds.push(setTimeout(function () {
        if (syncCalState === calState) cleanupCalibration();
      }, nonListMs));
    }
  }

  function handleCalibrateApplied(msg) {
    cleanupCalibration();
    if (!msg || !syncRoom || msg.code !== syncRoom.code) return;
    var myId = ensureSyncDeviceId();
    var offsets = (msg.offsets && typeof msg.offsets === 'object') ? msg.offsets : {};
    var missing = Array.isArray(msg.missing) ? msg.missing : [];
    if (Object.prototype.hasOwnProperty.call(offsets, myId)) {
      var myOff = Math.max(-500, Math.min(500, Math.round(Number(offsets[myId]) || 0)));
      syncManualOffsetMs = saveRoomOffsetLocal(syncRoom.code, myOff);
      saveOutputOffsetProfile(syncRoom.code, syncCurrentOutput.id, myOff);
      updateOffsetUi();
      var summary = 'Calibrated: ' + (myOff > 0 ? '+' : '') + myOff + ' ms';
      if (missing.length) summary += ' (missed: ' + missing.join(', ') + ')';
      msToast(summary);
    } else if (missing.length) {
      msToast('Calibration finished (could not hear: ' + missing.join(', ') + ')');
    } else {
      msToast('Calibration applied');
    }
  }

  function handleCalibrateCancelled(msg) {
    cleanupCalibration();
    msToast((msg && msg.reason) ? msg.reason : 'Calibration cancelled');
  }

  function updateOffsetUi() {
    if ($('msRoomOffsetSlider')) $('msRoomOffsetSlider').value = String(syncManualOffsetMs);
    if ($('msRoomOffsetVal')) $('msRoomOffsetVal').textContent = (syncManualOffsetMs > 0 ? '+' : '') + syncManualOffsetMs + ' ms';
    var autoBtn = $('btnMsRoomAutoDelay');
    if (autoBtn) {
      autoBtn.classList.toggle('is-on', syncAutoDelayEnabled);
      autoBtn.setAttribute('aria-checked', String(syncAutoDelayEnabled));
    }
    var outSub = $('msRoomOutputSub');
    if (outSub) {
      outSub.textContent = syncAutoDelayEnabled
        ? ('Output: ' + (syncCurrentOutput && syncCurrentOutput.label ? syncCurrentOutput.label : 'Default'))
        : 'Remember delay per audio output';
    }
    var hint = $('msRoomOffsetHint');
    if (hint) {
      hint.textContent = syncAutoDelayEnabled
        ? ('Auto \u00B7 ' + (syncCurrentOutput && syncCurrentOutput.label ? syncCurrentOutput.label : 'Default'))
        : 'Auto-saved for this room & device';
    }
  }

  function applyRoomOffsetForCode(code) {
    var c = String(code || '').toUpperCase().trim();
    syncManualOffsetMs = syncAutoDelayEnabled
      ? resolveAutoOffsetForCurrentOutput(c)
      : getSavedOffsetForRoom(c);
    lastAppliedOffsetRoomCode = c;
    updateOffsetUi();
  }

  function findSavedRoom(code) {
    var c = String(code || '').toUpperCase().trim();
    if (!c) return null;
    for (var i = 0; i < syncSavedRooms.length; i++) {
      if (syncSavedRooms[i] && String(syncSavedRooms[i].code).toUpperCase() === c) return syncSavedRooms[i];
    }
    return null;
  }

  function stopRemoteUiTicker() {
    if (remoteUiTicker) {
      clearInterval(remoteUiTicker);
      remoteUiTicker = null;
    }
  }

  function startRemoteUiTicker() {
    if (remoteUiTicker) return;
    remoteUiTicker = setInterval(function () {
      if (remoteDeviceId === 'phone' || !isPlaying) {
        stopRemoteUiTicker();
        return;
      }
      if (isSeeking) return;
      var dur = (curIdx >= 0 && TRACKS[curIdx] ? Number(TRACKS[curIdx].duration) || 0 : 0) || curDuration || 0;
      var nextPos = remoteMirrorAnchorPos + (monoNowMs() - remoteMirrorAnchorMonoMs) / 1000;
      curTime = dur > 0 ? Math.max(0, Math.min(dur, nextPos)) : Math.max(0, nextPos);
      syncPlaybackProgressTick();
    }, 500);
  }

  function applyRemoteDeviceMirror() {
    if (remoteDeviceId === 'phone') return;
    var rem = syncOwnDevices.find(function (d) { return d.device_id === remoteDeviceId; });
    if (!rem) return;
    var prevPath = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx].path : '';
    if (rem.track && rem.track.path) {
      var rIdx = ensureTrackForSync(rem.track, '');
      if (rIdx >= 0) {
        curIdx = rIdx;
        if (Number(rem.duration_sec) > 0) {
          TRACKS[rIdx].duration = Number(rem.duration_sec);
          curDuration = Number(rem.duration_sec);
        } else if (Number(rem.track.duration) > 0) {
          curDuration = Number(rem.track.duration);
        }
      }
    }
    var trackSwitched = Boolean(rem.track && rem.track.path && rem.track.path !== prevPath);
    if (trackSwitched || Date.now() >= remoteCmdGuardUntil) {
      var rPos = Math.max(0, Number(rem.position_sec) || 0);
      if (rem.is_playing && Number(rem.updated_at) > 0) {
        rPos += Math.max(0, Math.min(8, estServerNowSec() - Number(rem.updated_at)));
      }
      if (curDuration > 0) rPos = Math.min(curDuration, rPos);
      if (!isSeeking) curTime = rPos;
      isPlaying = Boolean(rem.is_playing);
      remoteMirrorAnchorPos = rPos;
      remoteMirrorAnchorMonoMs = monoNowMs();
      if (isPlaying) startRemoteUiTicker();
      else stopRemoteUiTicker();
    }
    if (typeof rem.volume === 'number' && !isNaN(rem.volume)) {
      var volPct = Math.round(Math.max(0, Math.min(1, rem.volume)) * 100);
      if ($('msCastVolSlider')) $('msCastVolSlider').value = String(volPct);
      if ($('msCastVolVal')) $('msCastVolVal').textContent = volPct + '%';
    }
    syncNowPlaying();
    updatePlayingRowState();
  }

  function returnAudioToLocal(opts) {
    var oldRemId = remoteDeviceId;
    var pauseRemote = !(opts && opts.remoteDisconnected);
    var remDev = oldRemId !== 'phone'
      ? syncOwnDevices.find(function (d) { return d.device_id === oldRemId; })
      : null;
    stopRemoteUiTicker();
    if (pauseRemote && oldRemId !== 'phone') {
      sendSyncMsg({ type: 'remote_cmd', target_device_id: oldRemId, action: 'pause' });
    }
    remoteDeviceId = 'phone';
    remoteCmdGuardUntil = 0;
    var targetPos = curTime || 0;
    var wantResume = false;
    if (remDev) {
      if (remDev.track && remDev.track.path) {
        var retIdx = ensureTrackForSync(remDev.track, '');
        if (retIdx >= 0) {
          curIdx = retIdx;
          if (Number(remDev.duration_sec) > 0) {
            TRACKS[retIdx].duration = Number(remDev.duration_sec);
            curDuration = Number(remDev.duration_sec);
          } else if (Number(remDev.track.duration) > 0) {
            curDuration = Number(remDev.track.duration);
          }
        }
      }
      targetPos = Math.max(0, Number(remDev.position_sec) || 0);
      if (remDev.is_playing && Number(remDev.updated_at) > 0) {
        targetPos += Math.max(0, Math.min(8, estServerNowSec() - Number(remDev.updated_at)));
      }
      if (curDuration > 0) targetPos = Math.min(curDuration, targetPos);
      wantResume = Boolean(remDev.is_playing && pauseRemote);
    }
    scheduleBuffering(false);
    var ae = ensureAudioEl();
    if (ae && curIdx >= 0 && TRACKS[curIdx] && TRACKS[curIdx].streamUrl) {
      var tLocal = TRACKS[curIdx];
      curDuration = Number(tLocal.duration) || (remDev ? Number(remDev.duration_sec) || 0 : 0) || curDuration;
      curTime = Math.max(0, targetPos);
      crossOriginRetryKey = '';
      try { ae.pause(); } catch (_) {}
      pendingResumeSeek = curTime;
      ae.src = tLocal.streamUrl;
      ae.load();
      ae.playbackRate = playbackSpeed;
      if (wantResume) {
        if (audioCtx && audioCtx.state === 'suspended') audioCtx.resume().catch(function () {});
        ae.play().catch(function () {
          isPlaying = false;
          syncNowPlaying();
        });
      } else {
        isPlaying = false;
      }
    } else {
      isPlaying = false;
    }
    syncNowPlaying();
    updatePlayingRowState();
    renderCastSheet();
    pushSyncPlaybackStatusNow(true);
  }

  function pushSyncPlaybackStatusNow(force) {
    if (remoteDeviceId !== 'phone') return;
    var now = monoNowMs();
    if (!force && now - lastStatusPushMonoMs < 150) return;
    lastStatusPushMonoMs = now;
    sendSyncPlaybackStatus();
  }

  function handleSyncMessage(msg) {
    if (!msg || !msg.type) return;
    if (msg.type === 'srv_ping') {
      sendSyncMsg({ type: 'srv_pong', ts: msg.ts });
      return;
    }
    if (msg.type === 'pong') {
      recordSyncPong(msg.t0, msg.server_ms);
      return;
    }
    if (msg.type === 'hello_ack') {
      if (Array.isArray(msg.devices)) syncOwnDevices = msg.devices;
      if (Array.isArray(msg.saved_rooms)) {
        syncSavedRooms = msg.saved_rooms;
        mergeSavedRoomsOffsets(syncSavedRooms);
      }
      detectClockSleepJump(false);
      syncPingSamples = [];
      syncRecentRtts = [];
      syncMinRttMs = Infinity;
      if (msg.server_ms != null) {
        var approxOffset = Number(msg.server_ms) - monoNowMs();
        if (!syncClockReady || Math.abs(approxOffset - syncClockMonoOffsetMs) > 500) {
          syncClockMonoOffsetMs = approxOffset;
          syncClockOffsetMs = approxOffset;
          syncClockReady = false;
          syncClockResetMonoMs = monoNowMs();
          syncWakeRecalUntilMs = Date.now() + 3200;
        }
      }
      syncReportedAsleep = false;
      var srvRoomCode = String(msg.room_code || '').toUpperCase().trim();
      if (syncRoom && syncRoom.code && srvRoomCode !== String(syncRoom.code).toUpperCase().trim()) {
        var keepJoinKa = roomJoinInFlightUntil > Date.now();
        roomBufLoadToken++;
        abortRoomBufFetch();
        stopRoomUiTicker();
        stopRoomBufSource(false);
        if (!keepJoinKa) stopRoomAudioKeepalive();
        stopAndroidRoomMediaAnchor();
        roomBufActive = false;
        roomBufTrackPath = '';
        roomLastDriftMs = null;
        roomAwaitingLocalEcho = false;
        syncRoom = null;
        lastAppliedOffsetRoomCode = '';
        syncAutoplayBlocked = false;
        syncLastReadyRev = 0;
        stopSyncLoops();
        if (IS_IOS_SAFARI) roomAudioNeedsRecreate = true;
        syncNowPlaying();
        updatePlayingRowState();
        if (!keepJoinKa) msToast('Disconnected from room while asleep');
      }
      [0, 90, 200, 340, 520, 750].forEach(function (d) {
        setTimeout(function () { sendSyncMsg({ type: 'ping', t0: monoNowMs() }); }, d);
      });
      updateSyncStatusPill();
      renderCastSheet();
      return;
    }
    if (msg.type === 'saved_rooms_update') {
      syncSavedRooms = Array.isArray(msg.saved_rooms) ? msg.saved_rooms : [];
      mergeSavedRoomsOffsets(syncSavedRooms);
      renderCastSheet();
      return;
    }
    if (msg.type === 'room_saved_ack') {
      if ($('msSavedRoomNewForm')) $('msSavedRoomNewForm').hidden = true;
      if ($('msSavedRoomNewName')) $('msSavedRoomNewName').value = '';
      if ($('msRoomSaveNameInput')) $('msRoomSaveNameInput').value = '';
      msToast('Saved room: ' + (msg.name || msg.code));
      return;
    }
    if (msg.type === 'devices_update') {
      var prevDevCount = syncOwnDevices.length;
      syncOwnDevices = Array.isArray(msg.devices) ? msg.devices : [];
      if (remoteDeviceId !== 'phone' && !syncOwnDevices.some(function (d) { return d.device_id === remoteDeviceId; })) {
        returnAudioToLocal({ remoteDisconnected: true });
        msToast('Remote device disconnected');
        return;
      }
      if (remoteDeviceId !== 'phone') {
        applyRemoteDeviceMirror();
      } else if (syncOwnDevices.length > 1 && syncOwnDevices.length > prevDevCount) {
        pushSyncPlaybackStatusNow(true);
      }
      renderCastSheet();
      return;
    }
    if (msg.type === 'handoff_sent') {
      var wasPlayingH = Boolean(isPlaying);
      remoteDeviceId = msg.target_device_id || 'phone';
      scheduleBuffering(false);
      clearStaleAudioElForTrack(null);
      isPlaying = wasPlayingH;
      remoteMirrorAnchorPos = Math.max(0, Number(curTime) || 0);
      remoteMirrorAnchorMonoMs = monoNowMs();
      remoteCmdGuardUntil = Date.now() + 1200;
      if (isPlaying) startRemoteUiTicker();
      else stopRemoteUiTicker();
      syncNowPlaying();
      renderCastSheet();
      msToast('Playing on ' + (msg.target_device_name || 'device'));
      return;
    }
    if (msg.type === 'handoff_receive') {
      stopRemoteUiTicker();
      remoteDeviceId = 'phone';
      remoteCmdGuardUntil = 0;
      var volIn = Number(msg.volume);
      if (!isNaN(volIn) && audioEl) {
        localAudioVolume = Math.max(0, Math.min(1, volIn));
        audioEl.volume = localAudioVolume;
        if (eqGainNode) eqGainNode.gain.value = localAudioVolume;
      }
      applySyncedPlayback(msg.track, '', Boolean(msg.is_playing), Number(msg.position_sec) || 0, 0);
      pushSyncPlaybackStatusNow(true);
      renderCastSheet();
      msToast('Handed off from ' + (msg.from_device_name || 'device'));
      if (curPhoneId !== 'p2' && msg.track) focusPhone('p2');
      return;
    }
    if (msg.type === 'remote_cmd') {
      var act = msg.action;
      if (act === 'play') setPlaying(true);
      else if (act === 'pause') setPlaying(false);
      else if (act === 'next') nextTrack();
      else if (act === 'prev') prevTrack();
      else if (act === 'play_track' && msg.track) {
        applySyncedPlayback(msg.track, '', Boolean(msg.is_playing !== false), Number(msg.position_sec) || 0, 0);
      } else if (act === 'seek' && audioEl) {
        var sv = Math.max(0, Number(msg.value) || 0);
        try { audioEl.currentTime = sv; } catch (_) {}
        curTime = sv;
        syncNowPlaying();
      } else if (act === 'volume' && audioEl) {
        var vv = Math.max(0, Math.min(1, Number(msg.value) / 100));
        localAudioVolume = vv;
        if (syncRoom && syncRoom.code) {
          applyEffectiveRoomGain(true);
        } else {
          audioEl.volume = vv;
          audioEl.muted = vv <= 0.001;
          if (eqGainNode) eqGainNode.gain.value = vv;
          if (roomGainNode) roomGainNode.gain.value = vv;
        }
      }
      pushSyncPlaybackStatusNow(true);
      return;
    }
    if (msg.type === 'room_ping_host') {
      if (syncRoom && msg.code === syncRoom.code && isRoomHost()) {
        sendFreshHostHeartbeat();
      }
      return;
    }
    if (msg.type === 'room_volume_update') {
      if (syncRoom && msg.code === syncRoom.code) {
        if (msg.master_volume !== undefined) syncRoom.master_volume = clampVolPct(msg.master_volume, 100);
        if (msg.master_muted !== undefined) syncRoom.master_muted = Boolean(msg.master_muted);
        if (msg.scope === 'device' && msg.target_device_id && Array.isArray(syncRoom.members)) {
          for (var vi = 0; vi < syncRoom.members.length; vi++) {
            if (syncRoom.members[vi] && syncRoom.members[vi].device_id === msg.target_device_id) {
              if (msg.volume !== undefined) syncRoom.members[vi].volume = clampVolPct(msg.volume, 100);
              if (msg.muted !== undefined) syncRoom.members[vi].muted = Boolean(msg.muted);
              break;
            }
          }
        }
        applyEffectiveRoomGain(true);
        patchRoomVolumeDomOnly();
      }
      return;
    }
    if (msg.type === 'room_state') {
      roomJoinInFlightUntil = 0;
      if (!msg.force_apply && syncRoom && msg.code === syncRoom.code && Number(msg.state_rev || 0) < Number(syncRoom.state_rev || 0)) {
        return;
      }
      if (msg.meta_only && syncRoom && msg.code === syncRoom.code) {
        syncRoom.members = msg.members;
        syncRoom.allow_guest_control = msg.allow_guest_control;
        syncRoom.host_device_id = msg.host_device_id;
        if (msg.room_name !== undefined) syncRoom.room_name = msg.room_name;
        if (Array.isArray(msg.queue)) syncRoom.queue = msg.queue;
        if (typeof msg.is_shuffle === 'boolean') syncRoom.is_shuffle = msg.is_shuffle;
        if (typeof msg.repeat_mode === 'number') syncRoom.repeat_mode = msg.repeat_mode;
        if (msg.queue_title !== undefined) syncRoom.queue_title = msg.queue_title;
        syncRoom.state_rev = msg.state_rev;
        if (msg.notice) msToast(msg.notice);
        if (msg.actor_device_id !== ensureSyncDeviceId()) {
          applyRoomMetaFromState(msg);
        }
        syncRoomControlLocks();
        renderCastSheet();
        return;
      }
      var wasInThisRoom = Boolean(syncRoom && syncRoom.code === msg.code);
      var incomingCode = String(msg.code || '').toUpperCase();
      if (incomingCode && incomingCode !== lastAppliedOffsetRoomCode) {
        applyRoomOffsetForCode(incomingCode);
      }
      syncRoom = msg;
      if (msg.notice) msToast(msg.notice);
      startRoomAudioKeepalive();
      if (IS_ANDROID_HOST) {
        if (msg.is_playing) startAndroidRoomMediaAnchor();
        else stopAndroidRoomMediaAnchor();
      }
      ensureSyncLoops();
      var myId = ensureSyncDeviceId();
      var hostFlag = isRoomHost();
      var shouldApply = Boolean(
        msg.track && (
          !wasInThisRoom
          || Boolean(msg.force_apply)
          || !hostFlag
          || msg.awaiting_ready
          || roomAwaitingLocalEcho
          || (msg.actor_device_id && msg.actor_device_id !== myId)
        )
      );
      roomAwaitingLocalEcho = false;
      if (
        shouldApply
        && wasInThisRoom
        && !msg.awaiting_ready
        && msg.is_playing
        && msg.track
        && roomBufActive
        && roomBufPlaying
        && !roomBufScheduled
        && roomAudioCtx
        && roomAudioCtx.state === 'running'
        && curIdx >= 0
        && TRACKS[curIdx]
        && TRACKS[curIdx].path === msg.track.path
        && !(Number(msg.play_at_ts) > estServerNowSec() + 0.1)
      ) {
        var curLiveDrift = Math.abs((liveRoomCanonicalPosSecAt(estServerNowSec()) + getDeviceOffsetSec()) - getRoomBufCurrentPos());
        if (curLiveDrift < 0.045) {
          shouldApply = false;
        }
      }
      if (shouldApply) {
        applySyncedPlayback(
          msg.track,
          hostFlag ? '' : (msg.stream_token || ''),
          Boolean(msg.is_playing),
          liveRoomCanonicalPosSecAt(estServerNowSec()),
          Number(msg.play_at_ts) || 0,
          true,
          Boolean(msg.awaiting_ready),
          Number(msg.ready_rev) || 0
        );
      }
      if (!wasInThisRoom || Boolean(msg.force_apply) || (msg.actor_device_id && msg.actor_device_id !== myId)) {
        applyRoomMetaFromState(msg);
      }
      applyEffectiveRoomGain(false);
      syncRoomControlLocks();
      renderCastSheet();
      return;
    }
    if (msg.type === 'room_go') {
      if (syncRoom && msg.code === syncRoom.code && Number(msg.state_rev || 0) >= Number(syncRoom.state_rev || 0)) {
        syncRoom.state_rev = Number(msg.state_rev || syncRoom.state_rev || 0);
        syncRoom.awaiting_ready = false;
        syncRoom.is_playing = Boolean(msg.is_playing);
        syncRoom.position_sec = Number(msg.position_sec || 0);
        syncRoom.server_ts = Number(msg.server_ts || estServerNowSec());
        syncRoom.play_at_ts = Number(msg.play_at_ts || 0);
        if (msg.is_playing) {
          var goTr = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
          var goBuf = goTr ? getCachedRoomBuffer(goTr.path) : null;
          if (roomBufActive && goBuf) {
            scheduleRoomBufAt(goBuf, syncRoom.position_sec, syncRoom.play_at_ts);
          } else if (goTr && roomBufLoadingPath === goTr.path) {
            // In-flight loadRoomAudioBuffer will schedule directly on decode completion.
          } else {
            startSyncPlaybackAt(syncRoom.play_at_ts, true);
          }
        }
      }
      return;
    }
    if (msg.type === 'room_anchor') {
      if (
        syncRoom
        && msg.code === syncRoom.code
        && !isRoomHost()
        && !syncRoom.awaiting_ready
        && Number(msg.state_rev || 0) >= Number(syncRoom.state_rev || 0)
      ) {
        syncRoom.is_playing = Boolean(msg.is_playing);
        syncRoom.position_sec = Number(msg.position_sec || 0);
        syncRoom.server_ts = Number(msg.server_ts || estServerNowSec());
        syncRoom.play_at_ts = 0;
      }
      return;
    }
    if (msg.type === 'room_calibrate_plan') {
      handleCalibratePlan(msg);
      return;
    }
    if (msg.type === 'room_calibrate_applied') {
      handleCalibrateApplied(msg);
      return;
    }
    if (msg.type === 'room_calibrate_cancelled') {
      handleCalibrateCancelled(msg);
      return;
    }
    if (msg.type === 'room_ended') {
      cleanupCalibration();
      var wasPlayingEnded = Boolean(isPlaying);
      exitRoomWebAudioToElement(Boolean(msg.continue_local && wasPlayingEnded));
      syncRoom = null;
      lastAppliedOffsetRoomCode = '';
      syncAutoplayBlocked = false;
      syncLastReadyRev = 0;
      syncReportedAsleep = false;
      restorePreRoomPlaybackSnap();
      syncRoomControlLocks();
      applyEffectiveRoomGain(false);
      stopSyncLoops();
      syncNativeMusicNotification(true);
      renderCastSheet();
      msToast(msg.reason || 'Room ended');
      return;
    }
    if (msg.type === 'error') {
      if (syncCalState && syncCalState.pending) {
        cleanupCalibration();
      }
      if (!syncRoom) {
        roomJoinInFlightUntil = 0;
        stopRoomAudioKeepalive();
      }
      msToast(msg.message || 'Sync error');
    }
  }

  function sendSyncPlaybackStatus() {
    if (remoteDeviceId !== 'phone') return;
    if (!syncWs || syncWs.readyState !== 1) return;
    var t = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
    sendSyncMsg({
      type: 'playback_status',
      track: serializeSyncTrack(t),
      is_playing: Boolean(isPlaying),
      position_sec: Math.max(0, curTime || 0),
      duration: t ? (Number(t.duration) || curDuration || 0) : 0,
      volume: audioEl ? Number(audioEl.volume) : 1
    });
  }

  function clearSyncWsProbeTimer() {
    if (syncWsProbeTimer) {
      clearTimeout(syncWsProbeTimer);
      syncWsProbeTimer = null;
    }
  }

  function forceReconnectSyncWs() {
    clearSyncWsProbeTimer();
    if (syncPingTimer) { clearInterval(syncPingTimer); syncPingTimer = null; }
    if (syncStatusTimer) { clearInterval(syncStatusTimer); syncStatusTimer = null; }
    if (syncReconnectTimer) { clearTimeout(syncReconnectTimer); syncReconnectTimer = null; }
    if (syncWs) {
      var dead = syncWs;
      syncWs = null;
      dead.onopen = null;
      dead.onmessage = null;
      dead.onclose = null;
      dead.onerror = null;
      try { dead.close(); } catch (_) {}
    }
    syncReconnectAttempt = 0;
    connectMusicSyncWs();
  }

  function ensureFreshSyncWs(forUserAction) {
    if (!syncWs || syncWs.readyState >= 2) {
      connectMusicSyncWs();
      return false;
    }
    if (syncWs.readyState === 0) {
      return false;
    }
    var ageMs = syncLastWsRxWallMs > 0 ? (Date.now() - syncLastWsRxWallMs) : 0;
    if (syncLastWsRxWallMs > 0 && ageMs > 26000) {
      forceReconnectSyncWs();
      return false;
    }
    if (ageMs > 5000 || forUserAction) {
      var markRx = syncLastWsRxWallMs;
      var probeSock = syncWs;
      sendSyncMsg({ type: 'ping', t0: monoNowMs() });
      clearSyncWsProbeTimer();
      syncWsProbeTimer = setTimeout(function () {
        syncWsProbeTimer = null;
        if (syncWs === probeSock && syncWs.readyState === 1 && syncLastWsRxWallMs <= markRx) {
          forceReconnectSyncWs();
        }
      }, 2500);
    }
    return true;
  }

  function connectMusicSyncWs() {
    var wsUrl = getSyncWsUrl();
    if (!wsUrl) return;
    if (syncWs && (syncWs.readyState === 0 || syncWs.readyState === 1)) return;
    if (syncReconnectTimer) { clearTimeout(syncReconnectTimer); syncReconnectTimer = null; }
    try {
      syncWs = new WebSocket(wsUrl);
      updateSyncStatusPill();
    } catch (_) {
      syncWs = null;
      updateSyncStatusPill();
      return;
    }
    syncWs.onopen = function () {
      syncReconnectAttempt = 0;
      syncLastWsRxWallMs = Date.now();
      clearSyncWsProbeTimer();
      updateSyncStatusPill();
      sendSyncPlaybackStatus();
      while (syncPendingQueue.length) {
        sendSyncMsg(syncPendingQueue.shift());
      }
      if (syncPingTimer) clearInterval(syncPingTimer);
      syncPingTimer = setInterval(function () {
        sendSyncMsg({ type: 'ping', t0: monoNowMs() });
      }, 20000);
      if (syncStatusTimer) clearInterval(syncStatusTimer);
      syncStatusTimer = setInterval(function () {
        if (remoteDeviceId === 'phone' && isPlaying && syncOwnDevices.length > 1) {
          sendSyncPlaybackStatus();
        }
      }, 3000);
    };
    syncWs.onmessage = function (ev) {
      syncLastWsRxWallMs = Date.now();
      clearSyncWsProbeTimer();
      try {
        handleSyncMessage(JSON.parse(ev.data));
      } catch (_) {}
    };
    syncWs.onclose = function (ev) {
      clearSyncWsProbeTimer();
      syncWs = null;
      updateSyncStatusPill();
      if (syncPingTimer) { clearInterval(syncPingTimer); syncPingTimer = null; }
      if (syncStatusTimer) { clearInterval(syncStatusTimer); syncStatusTimer = null; }
      var code = ev && typeof ev.code === 'number' ? ev.code : 0;
      if (code === 4000) return;
      if (code === 4001) {
        var refreshFn = (typeof refreshActiveAccountToken === 'function')
          ? refreshActiveAccountToken
          : (typeof window.refreshActiveAccountToken === 'function' ? window.refreshActiveAccountToken : null);
        if (refreshFn && !resettingAccount) {
          var seqAtClose = accountSyncSeq;
          Promise.resolve(refreshFn()).then(function (refreshed) {
            if (resettingAccount || seqAtClose !== accountSyncSeq) return;
            if (refreshed && refreshed.access_token && (isOverlayOpen || (syncRoom && syncRoom.code) || remoteDeviceId !== 'phone')) {
              syncReconnectAttempt = 0;
              connectMusicSyncWs();
            }
          }).catch(function () {});
        }
        return;
      }
      if (isOverlayOpen || (syncRoom && syncRoom.code) || remoteDeviceId !== 'phone') {
        var delays = [2000, 5000, 10000, 20000];
        var d = delays[Math.min(syncReconnectAttempt++, delays.length - 1)];
        syncReconnectTimer = setTimeout(connectMusicSyncWs, d);
      }
    };
    syncWs.onerror = function () {
      updateSyncStatusPill();
    };
  }

  function disconnectMusicSyncWsIfIdle() {
    if ((syncRoom && syncRoom.code) || remoteDeviceId !== 'phone') return;
    if (syncReconnectTimer) { clearTimeout(syncReconnectTimer); syncReconnectTimer = null; }
    if (syncPingTimer) { clearInterval(syncPingTimer); syncPingTimer = null; }
    if (syncStatusTimer) { clearInterval(syncStatusTimer); syncStatusTimer = null; }
    if (syncWs) {
      try { syncWs.close(); } catch (_) {}
      syncWs = null;
    }
  }

  function renderCastSheet() {
    updateSyncStatusPill();
    var castSheetEl = $('msCastSheet');
    if (castSheetEl && castSheetEl.hidden) return;
    var curT = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
    var isLocalPhoneTrack = Boolean(curT && curT.source === 'phone');
    var localNote = $('msCastLocalNote');
    if (localNote) localNote.hidden = !isLocalPhoneTrack;
    updateOffsetUi();

    var myId = ensureSyncDeviceId();
    var list = $('msCastList');
    if (list) {
      var rows = [];
      var localActive = remoteDeviceId === 'phone';
      rows.push(
        '<button type="button" class="ms-menu-row" data-ms-cast="phone">' +
          '<span><div class="ms-row-title">' + escapeHtml(CAST_DEVICES[0].name) + '</div><div class="ms-row-sub">' + escapeHtml(CAST_DEVICES[0].sub) + '</div></span>' +
          (localActive ? '<span class="ms-menu-badge">Output</span>' : '') +
        '</button>'
      );
      syncOwnDevices.forEach(function (d) {
        if (d.device_id === myId) return;
        var act = d.device_id === remoteDeviceId;
        var sub = (d.platform === 'android' ? 'Android' : 'Browser') + (d.is_playing && d.track ? (' \u00B7 ' + d.track.title) : ' \u00B7 Online');
        rows.push(
          '<button type="button" class="ms-menu-row' + (isLocalPhoneTrack ? ' is-disabled' : '') + '" data-ms-cast="' + escapeHtml(d.device_id) + '">' +
            '<span><div class="ms-row-title">' + escapeHtml(d.device_name || 'Device') + '</div><div class="ms-row-sub">' + escapeHtml(sub) + '</div></span>' +
            (act ? '<span class="ms-menu-badge">Output</span>' : '') +
          '</button>'
        );
      });
      list.innerHTML = rows.join('');
    }
    var isRem = remoteDeviceId !== 'phone';
    var inRoom = Boolean(syncRoom && syncRoom.code);
    var volGroup = $('msCastVolGroup');
    var actGroup = $('msCastActions');
    var sheetTitleEl = $('msCastSheetTitle');
    var sheetSubEl = $('msCastSub');
    var devSecHead = $('msCastDevicesSecHead');
    var savedSecHead = $('msCastSavedHead');
    var savedNewForm = $('msSavedRoomNewForm');
    var savedListWrap = $('msSavedRoomsList');
    var roomSyncPill = $('msRoomSyncPill');

    if (castSheetEl) castSheetEl.classList.toggle('is-room-only', inRoom);
    if (devSecHead) devSecHead.hidden = inRoom;
    if (list) list.hidden = inRoom;
    if (volGroup) volGroup.hidden = inRoom || !isRem;
    if (actGroup) actGroup.hidden = inRoom || !isRem;
    if (savedSecHead) savedSecHead.hidden = inRoom;
    if (savedListWrap) savedListWrap.hidden = inRoom;
    if (inRoom && savedNewForm) savedNewForm.hidden = true;
    if (roomSyncPill) roomSyncPill.hidden = !inRoom;

    var roomIdle = $('msRoomIdle');
    var roomActive = $('msRoomActive');
    var countPill = $('msRoomCountPill');
    var createBtn = $('btnMsRoomCreate');
    if (createBtn) createBtn.classList.toggle('is-disabled', isLocalPhoneTrack);
    if (inRoom) {
      if (roomIdle) roomIdle.hidden = true;
      if (roomActive) roomActive.hidden = false;
      var savedActive = findSavedRoom(syncRoom.code);
      var activeNameEl = $('msRoomActiveName');
      var dispName = syncRoom.room_name || (savedActive ? savedActive.name : '');
      if (activeNameEl) {
        activeNameEl.textContent = dispName;
        activeNameEl.hidden = !dispName;
      }
      var saveRowEl = $('msRoomSaveRow');
      if (saveRowEl) {
        saveRowEl.hidden = Boolean(savedActive);
      }
      var members = Array.isArray(syncRoom.members) ? syncRoom.members : [];
      if (sheetTitleEl) sheetTitleEl.textContent = dispName || 'Listen Together Room';
      if (sheetSubEl) sheetSubEl.textContent = 'Live room \u00B7 ' + members.length + (members.length === 1 ? ' device' : ' devices') + ' in sync';
      if (countPill) {
        countPill.hidden = false;
        countPill.textContent = String(members.length);
      }
      if ($('btnMsRoomCopyCode')) $('btnMsRoomCopyCode').textContent = syncRoom.code;
      var hostFlag = isRoomHost();
      if ($('msRoomRoleBadge')) $('msRoomRoleBadge').textContent = hostFlag ? 'Host' : 'Guest';
      if ($('msRoomGuestCtrlRow')) $('msRoomGuestCtrlRow').hidden = !hostFlag;
      var gcBtn = $('btnMsRoomGuestCtrl');
      if (gcBtn) {
        var on = Boolean(syncRoom.allow_guest_control);
        gcBtn.classList.toggle('is-on', on);
        gcBtn.setAttribute('aria-checked', String(on));
      }
      if ($('btnMsRoomLeave')) $('btnMsRoomLeave').textContent = hostFlag ? 'End Room' : 'Leave Room';
      if ($('msRoomAutoplayBar')) $('msRoomAutoplayBar').hidden = !syncAutoplayBlocked;
      var mList = $('msRoomMembers');
      if (mList) {
        var masterVol = getRoomMasterVolState();
        var canCtrlAll = hostFlag || Boolean(syncRoom.allow_guest_control);
        mList.innerHTML = members.map(function (m) {
          var did = String(m.device_id || '');
          var dv = clampVolPct(m.volume, 100);
          var dm = Boolean(m.muted);
          var dIsMuted = dm || dv <= 0;
          var effPct = (masterVol.muted || dm) ? 0 : Math.round((masterVol.volume * dv) / 100);
          var canCtrlDev = (did === myId) || canCtrlAll;
          var label = (m.display_name || m.username || 'User') + (m.device_name ? (' \u00B7 ' + m.device_name) : '');
          var sub = '@' + (m.username || '');
          if (did === myId) {
            var eng = roomBufActive ? 'WebAudio' : 'Stream';
            var rttTxt = (Number.isFinite(syncMinRttMs) && syncMinRttMs < 9999) ? (Math.round(syncMinRttMs) + 'ms') : '--';
            var driftTxt = (isPlaying && roomLastDriftMs !== null) ? (' \u00B7 ' + (roomLastDriftMs > 0 ? '+' : '') + roomLastDriftMs + 'ms') : '';
            sub += ' \u00B7 ' + eng + ' \u00B7 RTT ' + rttTxt + driftTxt;
          } else if (m.asleep) {
            sub += ' \u00B7 Sleeping';
          }
          var valTxt = dm ? 'Muted' : (masterVol.muted ? (dv + '% (0%)') : (masterVol.volume < 100 ? (dv + '% \u00B7 ' + effPct + '%') : (dv + '%')));
          return '<div class="ms-room-member-item">' +
            '<div class="ms-room-member-top">' +
              '<div class="ms-room-member-info"><div class="ms-row-title">' + escapeHtml(label) + '</div><div class="ms-row-sub">' + escapeHtml(sub) + '</div></div>' +
              '<span class="ms-val ms-vol-val" data-room-vol-val="' + escapeHtml(did) + '">' + escapeHtml(valTxt) + '</span>' +
              (m.is_host ? '<span class="ms-menu-badge">Host</span>' : '') +
            '</div>' +
            '<div class="ms-vol-row ms-room-member-vol">' +
              '<button type="button" class="ms-vol-mute-btn' + (dIsMuted ? ' is-muted' : '') + '" data-room-mute-btn="' + escapeHtml(did) + '" aria-pressed="' + String(dIsMuted) + '" aria-label="' + escapeHtml((dIsMuted ? 'Unmute ' : 'Mute ') + (m.device_name || 'device')) + '"' + (canCtrlDev ? '' : ' disabled') + '>' + getVolumeIconSvg(dv, dm) + '</button>' +
              '<input type="range" class="ms-range" data-room-vol-slider="' + escapeHtml(did) + '" min="0" max="100" step="1" value="' + String(dm ? 0 : dv) + '" aria-label="' + escapeHtml((m.device_name || 'Device') + ' volume') + '"' + (canCtrlDev ? '' : ' disabled') + ' />' +
            '</div>' +
          '</div>';
        }).join('');
      }
      patchRoomVolumeDomOnly();
    } else {
      if (sheetTitleEl) sheetTitleEl.textContent = 'Devices & Listen Together';
      if (sheetSubEl) sheetSubEl.textContent = 'Handoff or listen together in sync';
      if (roomIdle) roomIdle.hidden = false;
      if (roomActive) roomActive.hidden = true;
      if (countPill) countPill.hidden = true;
    }

    var savedPill = $('msSavedRoomsCountPill');
    if (savedPill) {
      savedPill.hidden = !syncSavedRooms.length;
      savedPill.textContent = String(syncSavedRooms.length);
    }
    var savedListEl = $('msSavedRoomsList');
    if (savedListEl) {
      if (!syncSavedRooms.length) {
        savedListEl.innerHTML = '<div class="ms-saved-rooms-empty">No saved rooms yet. Tap <strong>+ New Setup</strong> or save an active room to keep reusable room codes and per-room audio delays.</div>';
      } else {
        savedListEl.innerHTML = syncSavedRooms.map(function (r) {
          var code = String(r.code || '').toUpperCase();
          var inThis = Boolean(syncRoom && String(syncRoom.code).toUpperCase() === code);
          var offMs = getSavedOffsetForRoom(code);
          var offText = (offMs > 0 ? '+' : '') + offMs + ' ms';
          var liveBadge = r.is_live
            ? '<span class="ms-saved-room-live">Live' + (r.member_count > 0 ? (' \u00B7 ' + r.member_count) : '') + '</span>'
            : '';
          var primaryBtn;
          if (inThis) {
            primaryBtn = '<button type="button" class="ms-action-btn is-in-room" disabled>In Room</button>';
          } else if (r.is_live) {
            primaryBtn = '<button type="button" class="ms-action-btn is-primary" data-saved-room-join="' + escapeHtml(code) + '">Join</button>';
          } else {
            primaryBtn = '<button type="button" class="ms-action-btn is-primary' + (isLocalPhoneTrack ? ' is-disabled' : '') + '" data-saved-room-start="' + escapeHtml(code) + '">Start</button>';
          }
          var sMVol = clampVolPct(r.master_volume, 100);
          var sMMuted = Boolean(r.master_muted);
          var sIsMuted = sMMuted || sMVol <= 0;
          var savedVolRow = inThis ? '' : (
            '<div class="ms-saved-room-vol">' +
              '<div class="ms-saved-room-vol-head">' +
                '<span>All Devices Volume</span>' +
                '<span class="ms-val ms-vol-val" data-saved-vol-val="' + escapeHtml(code) + '">' + escapeHtml(sMMuted ? 'Muted' : (sMVol + '%')) + '</span>' +
              '</div>' +
              '<div class="ms-vol-row">' +
                '<button type="button" class="ms-vol-mute-btn' + (sIsMuted ? ' is-muted' : '') + '" data-saved-mute-btn="' + escapeHtml(code) + '" aria-pressed="' + String(sIsMuted) + '" aria-label="' + escapeHtml((sIsMuted ? 'Unmute ' : 'Mute ') + (r.name || code)) + '">' + getVolumeIconSvg(sMVol, sMMuted) + '</button>' +
                '<input type="range" class="ms-range" data-saved-vol-slider="' + escapeHtml(code) + '" min="0" max="100" step="1" value="' + String(sMMuted ? 0 : sMVol) + '" aria-label="' + escapeHtml((r.name || code) + ' universal volume') + '" />' +
              '</div>' +
            '</div>'
          );
          return '<div class="ms-saved-room-row">' +
            '<div class="ms-saved-room-top">' +
              '<div class="ms-saved-room-info">' +
                '<div class="ms-row-title">' + escapeHtml(r.name || 'Saved Room') + '</div>' +
                '<div class="ms-row-sub">' + (r.allow_guest_control ? 'Guests can control' : 'Host controls playback') + '</div>' +
              '</div>' +
              '<div class="ms-saved-room-badges">' +
                liveBadge +
                '<span class="ms-saved-room-code">' + escapeHtml(code) + '</span>' +
                '<span class="ms-saved-room-delay">' + escapeHtml(offText) + '</span>' +
              '</div>' +
            '</div>' +
            savedVolRow +
            '<div class="ms-saved-room-actions">' +
              primaryBtn +
              '<button type="button" class="ms-saved-room-del" data-saved-room-del="' + escapeHtml(code) + '" aria-label="Delete saved room ' + escapeHtml(r.name || code) + '">' +
                '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>' +
              '</button>' +
            '</div>' +
          '</div>';
        }).join('');
      }
    }
  }

  function renderDotBar(svg, pct) {
    if (!svg) return;
    var w = Math.max(180, (svg.parentElement ? svg.parentElement.clientWidth - 32 : 280));
    var rows = 3;
    var pitch = 8.4;
    var cols = Math.max(18, Math.floor(w / pitch));
    var lit = Math.round((pct / 100) * cols * rows);
    svg.setAttribute('viewBox', '0 0 ' + w + ' 22');
    var x0 = (w - (cols - 1) * pitch) / 2;
    var y0 = 3.8;
    var out = '';
    var idx = 0;
    for (var c = 0; c < cols; c++) {
      for (var r = rows - 1; r >= 0; r--) {
        out += '<circle cx="' + (x0 + c * pitch).toFixed(1) + '" cy="' + (y0 + r * 7.2).toFixed(1) + '" r="2.6" fill="' + (idx < lit ? 'var(--brand-green)' : 'var(--card-alt)') + '"/>';
        idx++;
      }
    }
    svg.innerHTML = out;
  }

  function startCacheTrack(idx) {
    var t = (idx >= 0 && TRACKS[idx]) ? TRACKS[idx] : null;
    closeAllMsSheets();
    if (!t) { msToast('No track selected'); return; }
    if (t.downloaded || t.source === 'phone') { msToast('Already available offline'); return; }
    if (typeof window.downloadFileByPath === 'function') {
      window.downloadFileByPath(t.path);
      return;
    }
    if (cacheJob.timer) clearInterval(cacheJob.timer);
    cacheJob.pct = 0;
    var card = $('msCacheCard');
    var titleEl = $('msCacheTitle');
    var pctEl = $('msCachePct');
    var svg = $('msCacheDotBar');
    if (!card) return;
    card.hidden = false;
    if (titleEl) titleEl.textContent = 'Caching: ' + t.title;
    renderDotBar(svg, 0);
    if (pctEl) pctEl.textContent = '0%';
    msToast('Offline download requires My-Server download handler');
    setTimeout(function () { card.hidden = true; }, 1200);
  }

  function startCacheCurrent() {
    startCacheTrack(curIdx);
  }

  function getPlaylistTargetTrack() {
    var i = (playlistTargetIdx >= 0 && TRACKS[playlistTargetIdx]) ? playlistTargetIdx : curIdx;
    return (i >= 0 && TRACKS[i]) ? TRACKS[i] : null;
  }

  function getDetailsTargetTrack() {
    var i = (detailsTargetIdx >= 0 && TRACKS[detailsTargetIdx]) ? detailsTargetIdx : curIdx;
    return (i >= 0 && TRACKS[i]) ? TRACKS[i] : null;
  }

  function renderPlaylistsSheet() {
    var list = $('msPlaylistsList');
    if (!list) return;
    if (!msPlaylists.length) {
      list.innerHTML = renderEmptyHtml('No playlists yet', 'Create a playlist above to save tracks.', false);
      return;
    }
    var tgt = getPlaylistTargetTrack();
    var addHint = (tgt && tgt.title) ? ('Tap to add "' + escapeHtml(tgt.title) + '"') : 'Tap to add current';
    list.innerHTML = msPlaylists.map(function (pl, pi) {
      var cnt = Array.isArray(pl.tracks) ? pl.tracks.length : 0;
      return '<div class="ms-menu-row">' +
        '<button type="button" data-ms-pl-add="' + pi + '" style="text-align:left;flex:1"><div class="ms-row-title">' + escapeHtml(pl.name) + '</div><div class="ms-row-sub">' + cnt + (cnt === 1 ? ' track' : ' tracks') + ' \u00B7 ' + addHint + '</div></button>' +
        '<button type="button" class="ms-q-remove" data-ms-pl-del="' + pi + '" aria-label="Delete playlist">&times;</button>' +
      '</div>';
    }).join('');
  }

  function renderDetailsSheet() {
    var t = getDetailsTargetTrack();
    var titleEl = $('msDetailsTitle');
    var bodyEl = $('msDetailsBody');
    var editBtn = $('btnMsEditTrackMeta');
    if (titleEl) titleEl.textContent = t ? t.title : 'Track Details';
    if (editBtn) editBtn.hidden = !t;
    if (!bodyEl) return;
    if (!t) {
      bodyEl.innerHTML = renderEmptyHtml('No track selected', 'Select an audio file to view metadata and storage path.', false);
      return;
    }
    var rows = [
      ['Title', t.title || 'Untitled'],
      ['Artist', t.artist || t.metaArtist || 'Unknown Artist']
    ];
    if (t.metaAlbum) rows.push(['Album', t.metaAlbum]);
    if (t.albumArtist) rows.push(['Album Artist', t.albumArtist]);
    if (t.genre) rows.push(['Genre', t.genre]);
    if (t.year > 0) rows.push(['Year', String(t.year)]);
    if (t.trackNo > 0) rows.push(['Track #', String(t.trackNo)]);
    if (t.discNo > 0) rows.push(['Disc #', String(t.discNo)]);
    if (t.composer) rows.push(['Composer', t.composer]);
    if (t.comment) rows.push(['Comment', t.comment]);
    rows.push(['Format', t.format]);
    rows.push(['Source', t.source === 'phone' ? 'Phone Storage' : 'My-Server Storage']);
    rows.push(['Offline', (t.downloaded || t.source === 'phone') ? 'Local File' : 'Stream Only']);
    rows.push(['Duration', t.duration > 0 ? fmt(t.duration) : 'Loading...']);
    rows.push(['Path', t.path || '']);
    bodyEl.innerHTML = rows.map(function (r) {
      return '<div class="ms-kv-row"><span class="ms-kv-k">' + escapeHtml(r[0]) + '</span><span class="ms-kv-v">' + escapeHtml(r[1]) + '</span></div>';
    }).join('');
  }

  function showEditMetaError(msg) {
    var errEl = $('msEditMetaError');
    if (!errEl) return;
    if (!msg) {
      errEl.hidden = true;
      errEl.textContent = '';
      errEl.classList.remove('shake-error');
      return;
    }
    errEl.textContent = msg;
    errEl.hidden = false;
    errEl.classList.remove('shake-error');
    if (!isReducedMotion()) {
      void errEl.offsetWidth;
      errEl.classList.add('shake-error');
    }
  }

  function renderEditMetaSheet() {
    var t = (editMetaTargetIdx >= 0 && TRACKS[editMetaTargetIdx]) ? TRACKS[editMetaTargetIdx] : getDetailsTargetTrack();
    if (!t) return;
    showEditMetaError('');
    editMetaSaving = false;
    var fname = String(t.path || '').split('/').pop() || t.title || 'Audio file';
    if ($('msEditMetaSub')) $('msEditMetaSub').textContent = fname + ' \u00B7 ' + (t.format || 'AUDIO');
    if ($('emTitle')) $('emTitle').value = t.title || '';
    if ($('emArtist')) $('emArtist').value = t.artist || t.metaArtist || '';
    if ($('emAlbum')) $('emAlbum').value = t.metaAlbum || '';
    if ($('emAlbumArtist')) $('emAlbumArtist').value = t.albumArtist || '';
    if ($('emGenre')) $('emGenre').value = t.genre || '';
    if ($('emYear')) $('emYear').value = t.year > 0 ? String(t.year) : '';
    if ($('emTrackNo')) {
      $('emTrackNo').value = t.trackNo > 0 ? String(t.trackNo) : '';
      var suggestedNo = 0;
      if (!(t.trackNo > 0) && albumCachedItems && albumCachedItems.length) {
        for (var ai = 0; ai < albumCachedItems.length; ai++) {
          if (albumCachedItems[ai] && albumCachedItems[ai].t && albumCachedItems[ai].t.key === t.key) {
            suggestedNo = ai + 1;
            break;
          }
        }
      }
      $('emTrackNo').placeholder = suggestedNo > 0 ? String(suggestedNo) : 'e.g. 1';
    }
    if ($('emDiscNo')) $('emDiscNo').value = t.discNo > 0 ? String(t.discNo) : '';
    if ($('emComposer')) $('emComposer').value = t.composer || '';
    if ($('emComment')) $('emComment').value = t.comment || '';
    if ($('emLyrics')) $('emLyrics').value = t.rawLyrics || (Array.isArray(t.lyrics) ? t.lyrics.join('\n') : '');
    var isPhone = t.source === 'phone';
    var wfRow = $('emWriteFileRow');
    if (wfRow) wfRow.hidden = isPhone;
    var loNote = $('emLocalOnlyNote');
    if (loNote) loNote.hidden = !isPhone;
    setToggle('emWriteFileToggle', !isPhone);
    var resetBtn = $('btnMsEditMetaReset');
    if (resetBtn) resetBtn.hidden = !t.metaOverride;
    var autoBanner = $('emAutoTagBanner');
    if (autoBanner) autoBanner.hidden = !t.isAutoTagged;
    var qInp = $('emOnlineQuery');
    if (qInp) qInp.value = '';
    var toBtn = $('btnEmTitleOnly');
    if (toBtn) {
      toBtn.classList.remove('is-on');
      toBtn.setAttribute('aria-pressed', 'false');
    }
    emStagedArtwork = { mode: 'keep', value: '', previewUrl: '' };
    emOnlineCandidates = [];
    setImgWithFallback($('emArtPreviewImg'), $('emArtPreviewBox') ? $('emArtPreviewBox').querySelector('.mp-art-fallback') : null, t.coverUrl || '', t.title || '');
    var resBox = $('emOnlineResults');
    if (resBox) { resBox.hidden = true; resBox.innerHTML = ''; }
    var fileInp = $('emArtFileInput');
    if (fileInp) fileInp.value = '';
    var saveBtn = $('btnMsEditMetaSave');
    if (saveBtn) {
      saveBtn.disabled = false;
      saveBtn.textContent = 'Save Changes';
    }
  }

  function returnToDetailsFromEditMeta() {
    var idx = editMetaTargetIdx;
    detailsTargetIdx = idx;
    openMsSheet('msDetailsSheet');
  }

  async function saveEditMetaChanges(resetToFile) {
    if (editMetaSaving) return;
    var t = (editMetaTargetIdx >= 0 && TRACKS[editMetaTargetIdx]) ? TRACKS[editMetaTargetIdx] : null;
    if (!t) return;
    showEditMetaError('');

    var yrRaw = $('emYear') ? String($('emYear').value || '').trim() : '';
    var yrVal = 0;
    if (!resetToFile && yrRaw !== '') {
      yrVal = Number(yrRaw);
      if (!Number.isInteger(yrVal) || yrVal < 1900 || yrVal > 2100) {
        showEditMetaError('Year must be between 1900 and 2100 (or left blank).');
        return;
      }
    }
    var trkRaw = $('emTrackNo') ? String($('emTrackNo').value || '').trim() : '';
    var trkVal = trkRaw ? Math.max(0, Math.min(999, Math.floor(Number(trkRaw) || 0))) : 0;
    var discRaw = $('emDiscNo') ? String($('emDiscNo').value || '').trim() : '';
    var discVal = discRaw ? Math.max(0, Math.min(99, Math.floor(Number(discRaw) || 0))) : 0;

    var payload = {
      title: $('emTitle') ? String($('emTitle').value || '').trim() : '',
      artist: $('emArtist') ? String($('emArtist').value || '').trim() : '',
      album: $('emAlbum') ? String($('emAlbum').value || '').trim() : '',
      album_artist: $('emAlbumArtist') ? String($('emAlbumArtist').value || '').trim() : '',
      genre: $('emGenre') ? String($('emGenre').value || '').trim() : '',
      year: yrVal,
      track_no: trkVal,
      disc_no: discVal,
      composer: $('emComposer') ? String($('emComposer').value || '').trim() : '',
      comment: $('emComment') ? String($('emComment').value || '').trim() : '',
      lyrics: $('emLyrics') ? String($('emLyrics').value || '').trim() : ''
    };

    var saveBtn = $('btnMsEditMetaSave');
    editMetaSaving = true;
    if (saveBtn) {
      saveBtn.disabled = true;
      saveBtn.textContent = resetToFile ? 'Resetting...' : 'Saving...';
    }

    try {
      if (t.source === 'phone') {
        if (resetToFile) {
          writeLocalMetaOverride(t.key, null);
          t.metaOverride = false;
          t.tagsHydrated = false;
          t.coverUrl = buildTrackCoverUrl('phone', t.path, t.mtime || 0, t.coverPath || '');
          await hydrateTrackTagsInBackground([t]);
          msToast('Reset to device file tags');
        } else {
          var prevOvr = readLocalMetaOverrides()[t.key] || null;
          var ovrTags = Object.assign({}, payload, { is_override: true });
          if (emStagedArtwork.mode === 'base64' && emStagedArtwork.value) {
            ovrTags.customCover = emStagedArtwork.value;
            t.coverUrl = emStagedArtwork.value;
          } else if (emStagedArtwork.mode === 'url' && emStagedArtwork.value) {
            ovrTags.customCover = emStagedArtwork.value;
            t.coverUrl = emStagedArtwork.value;
          } else if (emStagedArtwork.mode === 'remove') {
            ovrTags.customCover = '';
            t.coverUrl = '';
          } else if (prevOvr && typeof prevOvr.customCover === 'string') {
            ovrTags.customCover = prevOvr.customCover;
          }
          writeLocalMetaOverride(t.key, ovrTags);
          applyAudioTagsToTrack(t, ovrTags, true);
          saveTrackCache();
          p3DataRev++;
          p3CacheSig = '';
          renderLists();
          refreshOpenCollectionSheet();
          syncNowPlaying();
          msToast('Saved to My-Server library');
        }
        emStagedArtwork = { mode: 'keep', value: '', previewUrl: '' };
        emOnlineCandidates = [];
        returnToDetailsFromEditMeta();
        return;
      }

      if (typeof authFetch !== 'function' || typeof backendOrigin === 'undefined' || !backendOrigin) {
        throw new Error('Server connection is unavailable.');
      }
      var wfBtn = $('emWriteFileToggle');
      var writeFileTags = Boolean(wfBtn && wfBtn.classList.contains('is-on'));
      var body = Object.assign({ path: t.path, write_file_tags: writeFileTags, reset_to_file: Boolean(resetToFile) }, payload);
      var res = await authFetch(backendOrigin + '/api/v1/storage/audio-meta/update', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body)
      });
      var data = await res.json().catch(function () { return null; });
      if (!res.ok) {
        var detail = (data && data.detail) ? String(data.detail) : ('Save failed (' + res.status + ')');
        if (res.status === 403) detail = 'You do not have permission to edit tags on this file.';
        showEditMetaError(detail);
        return;
      }
      if (data && data.tags) {
        applyAudioTagsToTrack(t, data.tags, true);
        delete lyricsStateByKey[t.key];
      }
      if (!resetToFile && emStagedArtwork.mode !== 'keep') {
        var artBody = { path: t.path, embed_into_file: writeFileTags };
        if (emStagedArtwork.mode === 'base64') artBody.artwork_base64 = emStagedArtwork.value;
        else if (emStagedArtwork.mode === 'url') artBody.artwork_url = emStagedArtwork.value;
        else if (emStagedArtwork.mode === 'remove') artBody.remove_artwork = true;
        var aRes = await authFetch(backendOrigin + '/api/v1/storage/audio-meta/artwork', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(artBody)
        });
        if (aRes && aRes.ok) {
          var aData = await aRes.json().catch(function () { return null; });
          var ver = (aData && aData.cover_version) ? aData.cover_version : Date.now();
          if (emStagedArtwork.mode === 'remove') {
            t.coverUrl = buildTrackCoverUrl(t.source, t.path, ver, t.coverPath || '');
          } else {
            var baseCov = buildTrackCoverUrl(t.source, t.path, ver, t.coverPath || '');
            t.coverUrl = baseCov + (baseCov.indexOf('?') >= 0 ? '&' : '?') + 'v=' + ver;
          }
          clearP2SwingTransient(true);
        } else {
          var aErr = aRes ? await aRes.json().catch(function () { return null; }) : null;
          var aMsg = (aErr && aErr.detail) ? String(aErr.detail) : 'album art update failed';
          msToast('Tags saved, but ' + aMsg);
        }
      }
      emStagedArtwork = { mode: 'keep', value: '', previewUrl: '' };
      emOnlineCandidates = [];
      saveTrackCache();
      p3DataRev++;
      p3CacheSig = '';
      renderLists();
      refreshOpenCollectionSheet();
      syncNowPlaying();
      if (resetToFile) {
        msToast('Reset to audio file tags');
      } else if (data && data.file_tags_written) {
        msToast('Metadata saved to file & library');
      } else {
        msToast('Metadata saved to library');
      }
      returnToDetailsFromEditMeta();
    } catch (err) {
      showEditMetaError((err && err.message) ? err.message : 'Unable to save metadata.');
    } finally {
      editMetaSaving = false;
      if (saveBtn) {
        saveBtn.disabled = false;
        saveBtn.textContent = 'Save Changes';
      }
    }
  }

  // ==================== GROUP METADATA, AUTO-TAG & SNAPSHOT UNDO CONTROLLER ====================
  var LOCAL_PHONE_BATCHES_KEY = 'myserver_phone_meta_batches_v1';
  var gmContext = { mode: 'group', scopeType: 'album', scopeLabel: '', items: [], activeTab: 'shared' };
  var gmStagedCover = { mode: 'keep', value: '', previewUrl: '' };
  var gmCoverCandidates = [];
  var gmActiveJobId = '';
  var gmActiveJob = null;
  var gmPollTimer = null;
  var gmCurrentBucket = 'high';
  var gmSortMode = 'risk';
  var gmReviewItems = [];
  var gmExpandedBatchId = '';
  var gmBatchItemsCache = Object.create(null);

  function stopGmPollTimer() {
    if (gmPollTimer) {
      clearTimeout(gmPollTimer);
      gmPollTimer = null;
    }
  }

  function readPhoneMetaBatches() {
    try {
      var raw = localStorage.getItem(LOCAL_PHONE_BATCHES_KEY);
      var parsed = raw ? JSON.parse(raw) : [];
      return Array.isArray(parsed) ? parsed : [];
    } catch (_) {
      return [];
    }
  }

  function writePhoneMetaBatches(list) {
    try {
      localStorage.setItem(LOCAL_PHONE_BATCHES_KEY, JSON.stringify((list || []).slice(0, 20)));
    } catch (_) {}
  }

  function showGmSharedError(msg) {
    var el = $('msGmSharedError');
    if (!el) return;
    if (!msg) { el.hidden = true; el.textContent = ''; return; }
    el.textContent = msg;
    el.hidden = false;
  }

  function setGmTab(tab) {
    if (gmContext.mode === 'library' && tab === 'shared') tab = 'autotag';
    gmContext.activeTab = tab;
    var tabsWrap = $('msGmTabs');
    if (tabsWrap) {
      tabsWrap.querySelectorAll('[data-gm-tab]').forEach(function (b) {
        var on = b.dataset.gmTab === tab;
        b.classList.toggle('is-active', on);
        b.setAttribute('aria-selected', String(on));
      });
    }
    if ($('msGmPanelShared')) $('msGmPanelShared').hidden = tab !== 'shared';
    if ($('msGmPanelAutoTag')) $('msGmPanelAutoTag').hidden = tab !== 'autotag';
    if ($('msGmPanelHistory')) $('msGmPanelHistory').hidden = tab !== 'history';
    if (tab === 'history') loadBatchHistory();
    if (tab === 'autotag' && gmActiveJobId) pollAutoTagJob(true);
    else if (tab !== 'autotag') stopGmPollTimer();
  }

  function computeGroupContext(items, scopeType, scopeLabel) {
    var artistCounts = Object.create(null);
    var albumCounts = Object.create(null);
    (items || []).forEach(function (x) {
      var t = x && x.t ? x.t : null;
      if (!t) return;
      var a = String(t.metaArtist || t.artist || '').trim();
      if (a && a.toLowerCase() !== 'unknown artist') artistCounts[a] = (artistCounts[a] || 0) + 1;
      var alb = String(t.metaAlbum || '').trim();
      if (alb) albumCounts[alb] = (albumCounts[alb] || 0) + 1;
    });
    var pickTop = function (map) {
      var best = '', bestN = 0;
      Object.keys(map).forEach(function (k) { if (map[k] > bestN) { best = k; bestN = map[k]; } });
      return best;
    };
    return {
      album: scopeType === 'album' ? scopeLabel : pickTop(albumCounts),
      dominant_artist: scopeType === 'artist' ? scopeLabel : pickTop(artistCounts),
      track_count: (items || []).length
    };
  }

  function applyUpdatedTagsMap(updatedMap, coverVersion, isRestoring) {
    if (!updatedMap || typeof updatedMap !== 'object') return;
    var ver = coverVersion || Date.now();
    var anyChanged = false;
    var coverChangedAny = false;
    for (var i = 0; i < TRACKS.length; i++) {
      var tr = TRACKS[i];
      if (!tr || tr.source !== 'server' || !updatedMap[tr.path]) continue;
      var patch = updatedMap[tr.path];
      if (applyAudioTagsToTrack(tr, patch, Boolean(isRestoring))) anyChanged = true;
      if (patch.is_auto_tagged !== undefined) tr.isAutoTagged = Boolean(patch.is_auto_tagged);
      if (patch.cover_changed) {
        var baseCov = buildTrackCoverUrl(tr.source, tr.path, ver, tr.coverPath || '');
        tr.coverUrl = baseCov + (baseCov.indexOf('?') >= 0 ? '&' : '?') + 'v=' + ver;
        coverChangedAny = true;
        anyChanged = true;
      }
    }
    if (coverChangedAny) clearP2SwingTransient(true);
    if (anyChanged) {
      saveTrackCache();
      p3DataRev++;
      p3CacheSig = '';
      renderLists();
      refreshOpenCollectionSheet();
      syncNowPlaying();
    }
  }

  function syncGmCoverStatus() {
    var el = $('gmCoverStatusText');
    if (!el) return;
    if (gmStagedCover.mode === 'base64') el.textContent = 'New photo selected';
    else if (gmStagedCover.mode === 'url') el.textContent = 'Online cover selected';
    else if (gmStagedCover.mode === 'remove') el.textContent = 'Cover will be removed';
    else el.textContent = 'Keep existing cover';
  }

  function syncGmSharedApplyButton() {
    var btn = $('btnGmApplyShared');
    if (!btn) return;
    var count = 0;
    if ($('gmChkArtist') && $('gmChkArtist').checked) count++;
    if ($('gmChkAlbum') && $('gmChkAlbum').checked) count++;
    if ($('gmChkAlbumArtist') && $('gmChkAlbumArtist').checked) count++;
    if ($('gmChkYear') && $('gmChkYear').checked) count++;
    if ($('gmChkGenre') && $('gmChkGenre').checked) count++;
    if ($('gmChkCover') && $('gmChkCover').checked && gmStagedCover.mode !== 'keep') count++;
    var totalTracks = (gmContext && Array.isArray(gmContext.items)) ? gmContext.items.length : 0;
    if (count === 0) {
      btn.textContent = 'Check a Field to Apply';
      btn.disabled = true;
    } else {
      btn.disabled = totalTracks === 0;
      btn.textContent = 'Apply ' + count + (count === 1 ? ' Change' : ' Changes') + ' to ' + totalTracks + (totalTracks === 1 ? ' Track' : ' Tracks');
    }
  }

  function openGroupMetaSheet(opts) {
    opts = opts || {};
    var mode = opts.mode === 'library' ? 'library' : 'group';
    var items = Array.isArray(opts.items) ? opts.items : [];
    var scopeType = String(opts.scopeType || (mode === 'library' ? 'library' : 'collection'));
    var scopeLabel = String(opts.scopeLabel || (mode === 'library' ? 'Server Library' : 'Collection'));
    gmContext = { mode: mode, scopeType: scopeType, scopeLabel: scopeLabel, items: items, activeTab: opts.tab || (mode === 'library' ? 'autotag' : 'shared') };
    gmStagedCover = { mode: 'keep', value: '', previewUrl: '' };
    gmCoverCandidates = [];
    showGmSharedError('');

    var tabsWrap = $('msGmTabs');
    var sharedTabBtn = tabsWrap ? tabsWrap.querySelector('[data-gm-tab="shared"]') : null;
    if (sharedTabBtn) sharedTabBtn.hidden = mode === 'library';
    if (tabsWrap) tabsWrap.classList.toggle('is-two-tab', mode === 'library');

    if ($('msGmTitle')) $('msGmTitle').textContent = mode === 'library' ? 'Bulk Auto-Tag & History' : 'Edit Group Metadata';
    var srvCnt = items.filter(function (x) { return x && x.t && x.t.source === 'server'; }).length;
    var phCnt = items.filter(function (x) { return x && x.t && x.t.source === 'phone'; }).length;
    if ($('msGmSub')) {
      $('msGmSub').textContent = mode === 'library'
        ? 'Server library queue & snapshot undo'
        : (scopeLabel + ' \u00B7 ' + items.length + (items.length === 1 ? ' track' : ' tracks'));
    }
    if ($('msGmScopeNote')) {
      var noteParts = [];
      if (srvCnt > 0 && phCnt > 0) noteParts.push(srvCnt + ' Server + ' + phCnt + ' Phone tracks (Phone edits save locally).');
      else if (phCnt > 0) noteParts.push('Phone tracks only: saved locally with undo snapshots.');
      else noteParts.push('Edit any field below and it checks automatically. Title & Track # are never overwritten.');
      $('msGmScopeNote').textContent = noteParts.join(' ');
    }
    if ($('msGmAtIntroNote')) {
      $('msGmAtIntroNote').textContent = mode === 'library'
        ? 'Scans online databases for your Server library in the background. Nothing changes until you review and tap Apply.'
        : ('Scans online databases for ' + srvCnt + (srvCnt === 1 ? ' Server track' : ' Server tracks') + '. Nothing changes until you review and tap Apply.');
    }

    var gCtx = computeGroupContext(items, scopeType, scopeLabel);
    var resetChk = function (id, val) { var el = $(id); if (el) el.checked = Boolean(val); };
    var setVal = function (id, val) { var el = $(id); if (el) el.value = String(val || ''); };
    resetChk('gmChkCover', false);
    resetChk('gmChkArtist', scopeType === 'artist');
    resetChk('gmChkAlbum', false);
    resetChk('gmChkAlbumArtist', false);
    resetChk('gmChkYear', false);
    resetChk('gmChkGenre', false);
    setVal('gmArtist', scopeType === 'artist' ? scopeLabel : (scopeType === 'album' ? gCtx.dominant_artist : ''));
    setVal('gmAlbum', scopeType === 'album' ? scopeLabel : '');
    setVal('gmAlbumArtist', scopeType === 'album' ? gCtx.dominant_artist : '');
    setVal('gmYear', '');
    setVal('gmGenre', '');
    setToggle('gmToggleFillEmpty', false);
    setToggle('gmToggleSkipManual', false);
    setToggle('gmToggleEmbedFile', false);
    setToggle('gmAtToggleMissing', mode === 'library');
    setToggle('gmAtToggleSkipManual', true);
    setToggle('gmAtToggleFillEmpty', true);
    setToggle('gmAtToggleEmbedFile', false);

    var covUrl = items.length && items[0].t ? (items[0].t.coverUrl || '') : '';
    setImgWithFallback($('gmArtPreviewImg'), $('gmArtPreviewBox') ? $('gmArtPreviewBox').querySelector('.mp-art-fallback') : null, covUrl, scopeLabel);
    var covRes = $('gmCoverResults');
    if (covRes) { covRes.hidden = true; covRes.innerHTML = ''; }
    var covInp = $('gmArtFileInput');
    if (covInp) covInp.value = '';

    syncGmCoverStatus();
    syncGmSharedApplyButton();
    setGmTab(gmContext.activeTab);
    openMsSheet('msGroupMetaSheet');
    checkActiveAutoTagJobs();
  }

  function isSwitchOn(id) {
    var el = $(id);
    return Boolean(el && el.classList.contains('is-on'));
  }

  async function applyGmSharedFields() {
    showGmSharedError('');
    var items = gmContext.items || [];
    if (!items.length) { showGmSharedError('No tracks selected.'); return; }
    var fields = {};
    if ($('gmChkArtist') && $('gmChkArtist').checked) fields.artist = String(($('gmArtist') && $('gmArtist').value) || '').trim();
    if ($('gmChkAlbum') && $('gmChkAlbum').checked) fields.album = String(($('gmAlbum') && $('gmAlbum').value) || '').trim();
    if ($('gmChkAlbumArtist') && $('gmChkAlbumArtist').checked) fields.album_artist = String(($('gmAlbumArtist') && $('gmAlbumArtist').value) || '').trim();
    if ($('gmChkGenre') && $('gmChkGenre').checked) fields.genre = String(($('gmGenre') && $('gmGenre').value) || '').trim();
    if ($('gmChkYear') && $('gmChkYear').checked) {
      var yrRaw = String(($('gmYear') && $('gmYear').value) || '').trim();
      var yr = yrRaw ? Number(yrRaw) : 0;
      if (yr !== 0 && (!Number.isInteger(yr) || yr < 1900 || yr > 2100)) {
        showGmSharedError('Year must be between 1900 and 2100.');
        return;
      }
      fields.year = yr;
    }
    var applyCover = Boolean($('gmChkCover') && $('gmChkCover').checked && gmStagedCover.mode !== 'keep');
    if (!Object.keys(fields).length && !applyCover) {
      showGmSharedError('Check at least one field or cover art option to update.');
      return;
    }

    var fillOnly = isSwitchOn('gmToggleFillEmpty');
    var skipManual = isSwitchOn('gmToggleSkipManual');
    var embedFile = isSwitchOn('gmToggleEmbedFile');
    var btn = $('btnGmApplyShared');
    if (btn) { btn.disabled = true; btn.textContent = 'Applying...'; }

    var serverPaths = [];
    var phoneTracks = [];
    items.forEach(function (x) {
      if (!x || !x.t || !x.t.path) return;
      if (x.t.source === 'phone') phoneTracks.push(x.t);
      else serverPaths.push(x.t.path);
    });
    var totalApplied = 0;

    try {
      if (serverPaths.length && typeof authFetch === 'function' && typeof backendOrigin !== 'undefined' && backendOrigin) {
        var body = {
          paths: serverPaths,
          label: 'Shared Edit: ' + (gmContext.scopeLabel || 'Group'),
          fields: fields,
          fill_empty_only: fillOnly,
          skip_manual_overrides: skipManual,
          embed_into_file: embedFile
        };
        if (applyCover) {
          if (gmStagedCover.mode === 'remove') body.remove_artwork = true;
          else if (gmStagedCover.mode === 'base64') body.artwork_base64 = gmStagedCover.value;
          else if (gmStagedCover.mode === 'url') body.artwork_url = gmStagedCover.value;
        }
        var res = await authFetch(backendOrigin + '/api/v1/music-autotag/batch-edit', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body)
        });
        var data = await res.json().catch(function () { return null; });
        if (!res.ok) throw new Error((data && data.detail) ? String(data.detail) : 'Failed to apply group edit');
        if (data && data.updated_items) {
          applyUpdatedTagsMap(data.updated_items, data.cover_version, false);
          totalApplied += Number(data.applied_count) || 0;
        }
      }

      if (phoneTracks.length) {
        var ovrMap = readLocalMetaOverrides();
        var batchSnapItems = [];
        var nowMs = Date.now();
        phoneTracks.forEach(function (tr) {
          if (skipManual && tr.metaOverride && !tr.isAutoTagged) return;
          var bef = {
            title: tr.title || '', artist: tr.artist || '', album: tr.metaAlbum || '',
            album_artist: tr.albumArtist || '', genre: tr.genre || '', year: tr.year || 0,
            track_no: tr.trackNo || 0, disc_no: tr.discNo || 0, composer: tr.composer || '',
            comment: tr.comment || '', lyrics: tr.rawLyrics || '', is_override: Boolean(tr.metaOverride),
            customCover: tr.coverUrl || ''
          };
          var aft = Object.assign({}, bef);
          var changed = false;
          Object.keys(fields).forEach(function (k) {
            if (k === 'year') {
              if (fillOnly && Number(bef.year) > 0) return;
              if (Number(bef.year) !== Number(fields.year)) { aft.year = Number(fields.year); changed = true; }
            } else {
              var curV = String(bef[k] || '').trim();
              if (fillOnly && curV && curV.toLowerCase() !== 'unknown artist') return;
              if (curV !== String(fields[k])) { aft[k] = String(fields[k]); changed = true; }
            }
          });
          if (applyCover) {
            if (gmStagedCover.mode === 'remove') { aft.customCover = ''; changed = true; }
            else if (gmStagedCover.mode === 'base64') { aft.customCover = gmStagedCover.value; changed = true; }
          }
          if (!changed) return;
          aft.is_override = true;
          ovrMap[tr.key] = aft;
          applyAudioTagsToTrack(tr, aft, true);
          batchSnapItems.push({ path: tr.key, before: bef, after: aft, reverted: false });
          totalApplied++;
        });
        if (batchSnapItems.length) {
          try { localStorage.setItem(LOCAL_META_OVERRIDES_KEY, JSON.stringify(ovrMap)); } catch (_) {}
          var pBatches = readPhoneMetaBatches();
          pBatches.unshift({
            id: 'pbat_' + nowMs,
            batch_type: 'phone_shared',
            label: 'Phone Edit: ' + (gmContext.scopeLabel || 'Group'),
            item_count: batchSnapItems.length,
            undone: false,
            created_at: nowMs,
            items: batchSnapItems
          });
          writePhoneMetaBatches(pBatches);
          saveTrackCache();
          p3DataRev++;
          p3CacheSig = '';
          renderLists();
          syncNowPlaying();
        }
      }

      if (totalApplied > 0) {
        refreshOpenCollectionSheet();
        if (applyCover && $('msAlbumArt') && albumCachedItems.length && albumCachedItems[0].t) {
          setImgWithFallback($('msAlbumArt'), $('msAlbumArtBox') ? $('msAlbumArtBox').querySelector('.mp-art-fallback') : null, albumCachedItems[0].t.coverUrl || '', (albumSheetMeta && albumSheetMeta.title) || '');
        }
        msToast('Updated ' + totalApplied + (totalApplied === 1 ? ' track' : ' tracks') + ' (Undo in History)');
        setGmTab('history');
        loadBatchHistory();
      } else {
        msToast('No tracks changed (already up to date or skipped by options)');
      }
    } catch (err) {
      showGmSharedError((err && err.message) ? err.message : 'Unable to apply shared fields.');
    } finally {
      if (btn) { btn.disabled = false; syncGmSharedApplyButton(); }
    }
  }

  async function findGmSharedCover() {
    var resBox = $('gmCoverResults');
    var btn = $('btnGmFindCover');
    var gCtx = computeGroupContext(gmContext.items, gmContext.scopeType, gmContext.scopeLabel);
    var albumQ = String(($('gmAlbum') && $('gmAlbum').value) || gCtx.album || '').trim();
    var artistQ = String(($('gmArtist') && $('gmArtist').value) || gCtx.dominant_artist || '').trim();
    if (!albumQ && !artistQ) {
      showGmSharedError('Enter an Album or Artist name to search cover art.');
      return;
    }
    if (typeof authFetch !== 'function' || typeof backendOrigin === 'undefined' || !backendOrigin) return;
    showGmSharedError('');
    if (btn) { btn.disabled = true; btn.textContent = 'Searching...'; }
    if (resBox) { resBox.hidden = false; resBox.innerHTML = '<div class="ms-lyrics-skel" style="padding:4px 0;"><i></i><i></i></div>'; }
    try {
      var res = await authFetch(backendOrigin + '/api/v1/storage/audio-meta/lookup-online', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ album: albumQ, artist: artistQ, query: (artistQ + ' ' + albumQ).trim() })
      });
      var data = await res.json().catch(function () { return null; });
      var list = (data && Array.isArray(data.candidates)) ? data.candidates.filter(function (c) { return Boolean(c.artwork_url); }) : [];
      gmCoverCandidates = list;
      if (!resBox) return;
      if (!list.length) { resBox.innerHTML = '<p class="ms-em-note">No covers found.</p>'; return; }
      resBox.innerHTML = list.slice(0, 6).map(function (c, i) {
        return '<div class="ms-em-cand"><img class="ms-em-cand-art" src="' + escapeHtml(c.artwork_thumb_url || c.artwork_url) + '" alt="" loading="lazy" />' +
          '<div class="ms-em-cand-copy"><div class="ms-em-cand-title">' + escapeHtml(c.album || c.title || 'Cover') + '</div><div class="ms-em-cand-sub">' + escapeHtml([c.artist, c.source].filter(Boolean).join(' \u00B7 ')) + '</div></div>' +
          '<button type="button" class="ms-em-mini-btn is-accent" data-gm-pick-cover="' + i + '">Use</button></div>';
      }).join('');
    } catch (_) {
      if (resBox) resBox.innerHTML = '<p class="ms-em-note">Cover search failed.</p>';
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = 'Search Cover'; }
    }
  }

  async function loadAutoTagCapabilities() {
    if (typeof authFetch !== 'function' || typeof backendOrigin === 'undefined' || !backendOrigin) return;
    try {
      var res = await authFetch(backendOrigin + '/api/v1/music-autotag/capabilities');
      var data = await res.json().catch(function () { return null; });
      var fpBadge = $('msSettingsFpBadge');
      if (fpBadge && data && data.status === 'ok') {
        if (data.fpcalc_available && data.acoustid_configured) fpBadge.textContent = 'Active';
        else if (data.fpcalc_available) fpBadge.textContent = 'No API Key';
        else fpBadge.textContent = 'Optional';
      }
    } catch (_) {}
  }

  async function checkActiveAutoTagJobs() {
    if (typeof authFetch !== 'function' || typeof backendOrigin === 'undefined' || !backendOrigin) return;
    try {
      var res = await authFetch(backendOrigin + '/api/v1/music-autotag/jobs');
      var data = await res.json().catch(function () { return null; });
      var jobs = (data && Array.isArray(data.jobs)) ? data.jobs : [];
      var running = jobs.find(function (j) { return j.status === 'running' || j.status === 'paused'; });
      var setBadge = $('msSettingsAutoTagBadge');
      if (setBadge) {
        setBadge.hidden = !running;
        if (running) setBadge.textContent = running.processed_count + '/' + running.total_count;
      }
      if (!gmActiveJobId && jobs.length) {
        var targetJob = running || jobs[0];
        if (targetJob && (gmContext.mode === 'library' || targetJob.scope_label === gmContext.scopeLabel)) {
          gmActiveJobId = targetJob.id;
          gmActiveJob = targetJob;
          renderGmJobProgress(targetJob);
          if (gmContext.activeTab === 'autotag') {
            loadAutoTagItems();
            if (targetJob.status === 'running') pollAutoTagJob(false);
          }
        }
      }
    } catch (_) {}
  }

  function renderGmJobProgress(job) {
    var prog = $('msGmAtProgress');
    var revWrap = $('msGmAtReviewWrap');
    if (!job) {
      if (prog) prog.hidden = true;
      if (revWrap) revWrap.hidden = true;
      return;
    }
    if (prog) prog.hidden = false;
    var pct = job.total_count > 0 ? Math.min(100, Math.round((job.processed_count / job.total_count) * 100)) : 0;
    if ($('gmAtStatusBadge')) $('gmAtStatusBadge').textContent = job.status.charAt(0).toUpperCase() + job.status.slice(1);
    if ($('gmAtCounter')) $('gmAtCounter').textContent = job.processed_count + ' / ' + job.total_count;
    if ($('gmAtProgFill')) $('gmAtProgFill').style.width = pct + '%';
    if ($('gmAtSummarySub')) $('gmAtSummarySub').textContent = job.ready_count + ' ready \u00B7 ' + job.review_count + ' review \u00B7 ' + job.skipped_count + ' skipped';
    var prBtn = $('btnGmAtPauseResume');
    if (prBtn) {
      prBtn.hidden = job.status === 'completed' || job.status === 'cancelled' || job.status === 'failed';
      prBtn.textContent = job.status === 'paused' ? 'Resume' : 'Pause';
    }
    if ($('btnGmAtCancel')) $('btnGmAtCancel').hidden = job.status === 'completed' || job.status === 'cancelled';
    if ($('gmAtBucketHigh')) $('gmAtBucketHigh').textContent = 'Ready (' + job.ready_count + ')';
    if ($('gmAtBucketReview')) $('gmAtBucketReview').textContent = 'Review (' + job.review_count + ')';
    if ($('gmAtBucketSkipped')) $('gmAtBucketSkipped').textContent = 'Skipped (' + job.skipped_count + ')';
    if (revWrap) revWrap.hidden = (job.ready_count + job.review_count + job.skipped_count) === 0;
    var setBadge = $('msSettingsAutoTagBadge');
    if (setBadge) {
      setBadge.hidden = job.status !== 'running' && job.status !== 'paused';
      setBadge.textContent = job.processed_count + '/' + job.total_count;
    }
  }

  async function startGmAutoTagJob() {
    if (typeof authFetch !== 'function' || typeof backendOrigin === 'undefined' || !backendOrigin) return;
    var btn = $('btnGmAtStart');
    if (btn) { btn.disabled = true; btn.textContent = 'Starting...'; }
    try {
      var tracks = [];
      if (gmContext.mode !== 'library') {
        gmContext.items.forEach(function (x) {
          if (x && x.t && x.t.source === 'server' && x.t.path) {
            tracks.push({ path: x.t.path, duration: Number(x.t.duration) || 0 });
          }
        });
        if (!tracks.length) {
          msToast('Auto-Tag queue supports Server tracks only');
          return;
        }
      }
      var res = await authFetch(backendOrigin + '/api/v1/music-autotag/jobs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          scope_type: gmContext.mode === 'library' ? 'library' : gmContext.scopeType,
          scope_label: gmContext.scopeLabel || 'Server Library',
          tracks: tracks,
          group_context: computeGroupContext(gmContext.items, gmContext.scopeType, gmContext.scopeLabel),
          missing_only: isSwitchOn('gmAtToggleMissing'),
          skip_manual_overrides: isSwitchOn('gmAtToggleSkipManual')
        })
      });
      var data = await res.json().catch(function () { return null; });
      if (!res.ok) throw new Error((data && data.detail) ? String(data.detail) : 'Could not start auto-tag');
      gmActiveJob = data.job;
      gmActiveJobId = data.job.id;
      renderGmJobProgress(gmActiveJob);
      loadAutoTagItems();
      pollAutoTagJob(false);
      msToast('Auto-Tag started in background');
    } catch (err) {
      msToast((err && err.message) ? err.message : 'Unable to start auto-tag');
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = 'Start Auto-Tag'; }
    }
  }

  async function pollAutoTagJob(immediate) {
    stopGmPollTimer();
    var sheet = $('msGroupMetaSheet');
    if (!gmActiveJobId || !sheet || sheet.hidden || gmContext.activeTab !== 'autotag') return;
    var run = async function () {
      try {
        var res = await authFetch(backendOrigin + '/api/v1/music-autotag/jobs/' + encodeURIComponent(gmActiveJobId));
        var data = await res.json().catch(function () { return null; });
        if (data && data.job) {
          var prevProc = gmActiveJob ? gmActiveJob.processed_count : -1;
          gmActiveJob = data.job;
          renderGmJobProgress(gmActiveJob);
          if (gmActiveJob.processed_count !== prevProc) loadAutoTagItems();
          if (gmActiveJob.status === 'running') {
            pollAutoTagJob(false);
          }
        }
      } catch (_) {}
    };
    if (immediate) run();
    else gmPollTimer = setTimeout(run, 1500);
  }

  async function loadAutoTagItems() {
    var listEl = $('msGmAtItemsList');
    if (!listEl || !gmActiveJobId) return;
    if (typeof authFetch !== 'function' || typeof backendOrigin === 'undefined' || !backendOrigin) return;
    try {
      var res = await authFetch(
        backendOrigin + '/api/v1/music-autotag/jobs/' + encodeURIComponent(gmActiveJobId) +
        '/items?bucket=' + encodeURIComponent(gmCurrentBucket) +
        '&sort=' + encodeURIComponent(gmSortMode) + '&limit=80'
      );
      var data = await res.json().catch(function () { return null; });
      gmReviewItems = (data && Array.isArray(data.items)) ? data.items : [];
      var checkedCount = gmReviewItems.filter(function (x) { return x.checked && (x.status === 'high' || x.status === 'review'); }).length;
      if ($('btnGmAtApplySelected')) {
        $('btnGmAtApplySelected').textContent = 'Apply Selected (' + checkedCount + ')';
        $('btnGmAtApplySelected').disabled = checkedCount === 0;
      }
      if (!gmReviewItems.length) {
        listEl.innerHTML = '<p class="ms-em-note" style="padding:12px 4px;text-align:center;">No items in this bucket yet.</p>';
        return;
      }
      listEl.innerHTML = gmReviewItems.map(function (it) {
        var cur = it.current_meta || {};
        var best = it.best_candidate || {};
        var artHtml = best.artwork_thumb_url ? ('<img class="ms-gm-item-art" src="' + escapeHtml(best.artwork_thumb_url) + '" alt="" loading="lazy" />') : '<div class="ms-gm-item-art"></div>';
        var oldTitle = cur.title || String(it.path || '').split('/').pop() || 'Track';
        var newTitle = best.title || 'No match';
        var oldSub = [cur.artist || 'Unknown', cur.album || ''].filter(Boolean).join(' \u00B7 ');
        var newSub = [best.artist || '', best.album || '', best.year > 0 ? String(best.year) : ''].filter(Boolean).join(' \u00B7 ');
        var flagsHtml = (it.risk_flags || []).map(function (f) {
          var cls = (f === 'duration_mismatch' || f === 'large_change' || f === 'duplicate_match') ? 'is-err' : 'is-warn';
          return '<span class="ms-gm-pill ' + cls + '">' + escapeHtml(String(f).replace(/_/g, ' ')) + '</span>';
        }).join('');
        var confPill = '<span class="ms-gm-pill">' + it.confidence + '%</span>';
        var durPill = (typeof it.duration_diff_sec === 'number') ? ('<span class="ms-gm-pill' + (it.duration_diff_sec > 10 ? ' is-err' : '') + '">\u0394' + it.duration_diff_sec.toFixed(1) + 's</span>') : '';
        var candsHtml = '';
        if (Array.isArray(it.candidates) && it.candidates.length > 1) {
          candsHtml = '<div class="ms-gm-cand-strip">' + it.candidates.slice(0, 4).map(function (c, ci) {
            return '<button type="button" class="ms-gm-cand-chip' + (ci === it.selected_candidate_idx ? ' is-active' : '') + '" data-gm-cand-item="' + it.id + '" data-gm-cand-idx="' + ci + '">' + escapeHtml((c.title || '?') + ' (' + (c.confidence || 0) + '%)') + '</button>';
          }).join('') + '</div>';
        }
        return '<div class="ms-gm-review-item">' +
          '<div class="ms-gm-item-top">' +
            '<input type="checkbox" data-gm-check-item="' + it.id + '"' + (it.checked ? ' checked' : '') + (it.status === 'skipped' ? ' disabled' : '') + ' />' +
            artHtml +
            '<div class="ms-gm-item-copy">' +
              '<div class="ms-gm-diff-line">' + escapeHtml(oldTitle + ' \u2192 ' + newTitle) + '</div>' +
              '<div class="ms-gm-diff-sub">' + escapeHtml(oldSub + (newSub ? (' \u2192 ' + newSub) : '')) + '</div>' +
            '</div>' +
            '<button type="button" class="ms-em-mini-btn" data-gm-play-path="' + escapeHtml(it.path) + '" aria-label="Preview track">Play</button>' +
          '</div>' +
          '<div class="ms-gm-item-actions">' + confPill + durPill + flagsHtml + '</div>' +
          candsHtml +
        '</div>';
      }).join('');
    } catch (_) {}
  }

  async function applyGmAutoTagSelected() {
    if (!gmActiveJobId) return;
    var btn = $('btnGmAtApplySelected');
    if (btn) { btn.disabled = true; btn.textContent = 'Applying...'; }
    try {
      var res = await authFetch(backendOrigin + '/api/v1/music-autotag/jobs/' + encodeURIComponent(gmActiveJobId) + '/apply', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          fill_empty_only: isSwitchOn('gmAtToggleFillEmpty'),
          embed_into_file: isSwitchOn('gmAtToggleEmbedFile')
        })
      });
      var data = await res.json().catch(function () { return null; });
      if (!res.ok) throw new Error((data && data.detail) ? String(data.detail) : 'Apply failed');
      if (data && data.updated_items) applyUpdatedTagsMap(data.updated_items, data.cover_version, false);
      msToast('Applied ' + (data.applied_count || 0) + ' auto-tagged tracks (Undo in History)');
      pollAutoTagJob(true);
      loadAutoTagItems();
    } catch (err) {
      msToast((err && err.message) ? err.message : 'Unable to apply matches');
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function loadBatchHistory() {
    var listEl = $('msGmHistoryList');
    if (!listEl) return;
    var srvBatches = [];
    if (typeof authFetch === 'function' && typeof backendOrigin !== 'undefined' && backendOrigin) {
      try {
        var res = await authFetch(backendOrigin + '/api/v1/music-autotag/batches');
        var data = await res.json().catch(function () { return null; });
        if (data && Array.isArray(data.batches)) srvBatches = data.batches;
      } catch (_) {}
    }
    var phoneBatches = readPhoneMetaBatches();
    var all = srvBatches.concat(phoneBatches).sort(function (a, b) { return (b.created_at || 0) - (a.created_at || 0); });
    if (!all.length) {
      listEl.innerHTML = '<p class="ms-em-note" style="padding:14px 4px;text-align:center;">No metadata batches yet.</p>';
      return;
    }
    listEl.innerHTML = all.map(function (b) {
      var dt = new Date(b.created_at || Date.now());
      var dtTxt = dt.toLocaleDateString() + ' ' + dt.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
      var isExp = gmExpandedBatchId === b.id;
      var itemsHtml = '';
      if (isExp) {
        var cached = (b.batch_type === 'phone_shared') ? (b.items || []) : (gmBatchItemsCache[b.id] || []);
        itemsHtml = '<div class="ms-gm-history-items">' + (cached.length ? cached.map(function (it) {
          var oT = (it.before && it.before.title) || String(it.path || '').split('/').pop() || 'Track';
          var nA = (it.after && it.after.artist) || '';
          var oA = (it.before && it.before.artist) || '';
          var diff = oA !== nA ? (oA + ' \u2192 ' + nA) : ((it.after && it.after.album) || 'Metadata updated');
          return '<div class="ms-gm-hist-row">' +
            '<div class="ms-gm-item-copy"><div class="ms-gm-diff-line">' + escapeHtml(oT) + '</div><div class="ms-gm-diff-sub">' + escapeHtml(diff) + '</div></div>' +
            (it.reverted ? '<span class="ms-gm-pill">Reverted</span>' : '<button type="button" class="ms-em-mini-btn" data-gm-revert-batch="' + escapeHtml(b.id) + '" data-gm-revert-item="' + escapeHtml(String(it.id !== undefined ? it.id : it.path)) + '">Revert</button>') +
          '</div>';
        }).join('') : '<p class="ms-em-note">Loading items...</p>') + '</div>';
      }
      return '<div class="ms-gm-history-card">' +
        '<div class="ms-gm-history-head">' +
          '<div class="ms-gm-item-copy">' +
            '<div class="ms-gm-history-title">' + escapeHtml(b.label || 'Batch') + '</div>' +
            '<div class="ms-gm-diff-sub">' + escapeHtml(b.item_count + (b.item_count === 1 ? ' track' : ' tracks') + ' \u00B7 ' + dtTxt) + '</div>' +
          '</div>' +
          '<span class="ms-gm-pill' + (b.undone ? ' is-warn' : '') + '">' + (b.undone ? 'Undone' : 'Applied') + '</span>' +
        '</div>' +
        '<div class="ms-gm-card-actions' + (b.undone ? ' is-single' : '') + '">' +
          '<button type="button" class="ms-em-mini-btn" data-gm-expand-batch="' + escapeHtml(b.id) + '">' + (isExp ? 'Hide Details' : 'Details') + '</button>' +
          (b.undone ? '' : '<button type="button" class="ms-em-mini-btn is-danger" data-gm-undo-batch="' + escapeHtml(b.id) + '">Undo Batch</button>') +
        '</div>' +
        itemsHtml +
      '</div>';
    }).join('');
  }

  /* ==================== AUTO-MOVE DOWNLOADS CONTROLLER ==================== */
  var amState = {
    isAdmin: false,
    activeUserId: null,
    isRunning: false,
    maxParallel: 1,
    rule: null,
    users: [],
    allRules: [],
    logs: [],
    pollTimer: null,
    lastKnownMovedAt: 0
  };

  function setAmError(msg) {
    var el = $('msAmError');
    if (!el) return;
    var txt = String(msg || '').trim();
    el.textContent = txt;
    el.hidden = !txt;
  }

  function stopAmPoll() {
    if (amState.pollTimer) {
      clearInterval(amState.pollTimer);
      amState.pollTimer = null;
    }
  }

  function formatAmBytes(b) {
    var n = Number(b || 0);
    if (!n || n <= 0) return '0 B';
    var units = ['B', 'KB', 'MB', 'GB', 'TB'];
    var i = Math.min(units.length - 1, Math.floor(Math.log(n) / Math.log(1024)));
    return (n / Math.pow(1024, i)).toFixed(i === 0 ? 0 : 1) + ' ' + units[i];
  }

  function formatAmRelTime(sec) {
    var s = Number(sec || 0);
    if (!s) return 'Never';
    try {
      return new Date(s * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
    } catch (_) {
      return 'Recently';
    }
  }

  function syncAmSettingsBadge() {
    var badge = $('profileAutoMoveBadge');
    if (!badge) return;
    var r = amState.rule;
    if (amState.isRunning) {
      badge.textContent = 'Moving...';
    } else if (r && r.enabled) {
      badge.textContent = 'Every ' + (r.interval_minutes >= 60 ? (r.interval_minutes / 60) + 'h' : r.interval_minutes + 'm');
    } else {
      badge.textContent = 'Off';
    }
  }

  function renderAutoMoveUi() {
    var r = amState.rule || {};
    var userRow = $('msAmUserSelectRow');
    var userSel = $('msAmUserSelect');
    if (userRow && userSel) {
      userRow.hidden = !amState.isAdmin || !amState.users.length;
      if (amState.isAdmin && amState.users.length) {
        userSel.innerHTML = amState.users.map(function (u) {
          var sel = Number(u.id) === Number(amState.activeUserId) ? ' selected' : '';
          return '<option value="' + u.id + '"' + sel + '>' + escapeHtml(u.username + (u.role === 'admin' ? ' (Admin)' : '')) + '</option>';
        }).join('');
      }
    }

    setToggle('msAmToggleEnabled', Boolean(r.enabled));
    if ($('msAmSourcePath')) $('msAmSourcePath').value = String(r.source_path || '');
    if ($('msAmDestPath')) $('msAmDestPath').value = String(r.dest_path || '');
    if ($('msAmInterval')) $('msAmInterval').value = String(r.interval_minutes || 15);
    if ($('msAmConflictMode')) $('msAmConflictMode').value = String(r.conflict_mode || 'replace_always');
    if ($('msAmBandwidth')) $('msAmBandwidth').value = String(r.bandwidth_mbps != null ? r.bandwidth_mbps : 40);

    var stBadge = $('msAmStatusBadge');
    if (stBadge) {
      var st = amState.isRunning ? 'running' : String(r.last_status || 'idle');
      stBadge.className = 'ms-status-pill';
      if (st === 'running') { stBadge.textContent = 'Running'; stBadge.classList.add('is-live'); }
      else if (st === 'ok') { stBadge.textContent = 'Healthy'; stBadge.classList.add('is-ok'); }
      else if (st === 'error' || st === 'partial') { stBadge.textContent = st === 'error' ? 'Error' : 'Partial'; stBadge.classList.add('is-err'); }
      else { stBadge.textContent = 'Idle'; }
    }
    var sumEl = $('msAmLastSummary');
    if (sumEl) {
      if (amState.isRunning) sumEl.textContent = 'Moving settled music downloads safely...';
      else if (r.last_summary) sumEl.textContent = r.last_summary + (r.last_run_at ? ' (' + formatAmRelTime(r.last_run_at) + ')' : '');
      else sumEl.textContent = 'Waits 45s after download finishes before moving.';
    }
    var runBtn = $('btnMsAmRunNow');
    if (runBtn) {
      runBtn.disabled = amState.isRunning || !String(r.source_path || '').trim() || !String(r.dest_path || '').trim();
      runBtn.textContent = amState.isRunning ? 'Running...' : 'Run Now';
    }

    var adminCard = $('msAmAdminCard');
    if (adminCard) adminCard.hidden = !amState.isAdmin;
    if ($('msAmMaxParallel')) $('msAmMaxParallel').value = String(amState.maxParallel || 1);
    var allList = $('msAmAllRulesList');
    if (allList && amState.isAdmin) {
      if (!amState.allRules.length) {
        allList.innerHTML = '<div class="ms-am-empty">No user rules configured yet.</div>';
      } else {
        allList.innerHTML = amState.allRules.map(function (ar) {
          var badgeTxt = ar.is_running ? 'Moving' : (ar.enabled ? 'On' : 'Off');
          var badgeCls = ar.is_running ? ' is-live' : (ar.enabled ? ' is-ok' : '');
          return '<button type="button" class="ms-am-rule-item" data-am-pick-user="' + ar.user_id + '">' +
            '<div class="ms-am-rule-copy">' +
              '<div class="ms-am-rule-title">' + escapeHtml(ar.username || ('User #' + ar.user_id)) + '</div>' +
              '<div class="ms-am-rule-sub">' + escapeHtml((ar.source_path || 'No source') + ' -> ' + (ar.dest_path || 'No dest')) + '</div>' +
            '</div>' +
            '<span class="ms-status-pill' + badgeCls + '">' + badgeTxt + '</span>' +
          '</button>';
        }).join('');
      }
    }

    var logsEl = $('msAmLogsList');
    if (logsEl) {
      if (!amState.logs.length) {
        logsEl.innerHTML = '<div class="ms-am-empty">No runs recorded yet.</div>';
      } else {
        logsEl.innerHTML = amState.logs.slice(0, 6).map(function (lg) {
          var cls = lg.status === 'error' ? ' is-err' : (lg.status === 'ok' ? ' is-ok' : '');
          return '<div class="ms-am-log-row">' +
            '<div class="ms-am-rule-copy">' +
              '<div class="ms-am-log-title">' + escapeHtml(lg.summary || lg.status || 'Run') + '</div>' +
              '<div class="ms-am-rule-sub">' + escapeHtml(formatAmRelTime(lg.finished_at) + (lg.bytes_moved > 0 ? ' · ' + formatAmBytes(lg.bytes_moved) : '')) + '</div>' +
            '</div>' +
            '<span class="ms-status-pill' + cls + '">' + escapeHtml(String(lg.status || 'ok').toUpperCase()) + '</span>' +
          '</div>';
        }).join('');
      }
    }
    syncAmSettingsBadge();
  }

  async function loadAutoMoveStatus(targetUserId) {
    if (typeof authFetch !== 'function' || typeof backendOrigin === 'undefined' || !backendOrigin) return;
    try {
      var qs = targetUserId ? ('?target_user_id=' + encodeURIComponent(String(targetUserId))) : '';
      var res = await authFetch(backendOrigin + '/api/v1/music-automove/status' + qs);
      if (!res || !res.ok) return;
      var data = await res.json().catch(function () { return null; });
      if (!data || !data.ok) return;
      var prevRunning = amState.isRunning;
      amState.isAdmin = Boolean(data.is_admin);
      amState.activeUserId = data.active_user_id;
      amState.isRunning = Boolean(data.is_running);
      amState.maxParallel = Number(data.max_parallel_jobs || 1);
      amState.rule = data.rule || null;
      amState.users = Array.isArray(data.users) ? data.users : [];
      amState.allRules = Array.isArray(data.all_rules) ? data.all_rules : [];
      amState.logs = Array.isArray(data.logs) ? data.logs : [];
      renderAutoMoveUi();

      var movedNow = amState.rule ? Number(amState.rule.last_moved_count || 0) + Number(amState.rule.last_replaced_count || 0) : 0;
      var runAt = amState.rule ? Number(amState.rule.last_run_at || 0) : 0;
      if (prevRunning && !amState.isRunning && movedNow > 0 && runAt !== amState.lastKnownMovedAt) {
        amState.lastKnownMovedAt = runAt;
        rescanLibrary(false);
      } else if (runAt > 0 && !amState.lastKnownMovedAt) {
        amState.lastKnownMovedAt = runAt;
      }

      if (amState.isRunning && !amState.pollTimer) {
        amState.pollTimer = setInterval(function () {
          var sheet = $('msAutoMoveSheet');
          if (!sheet || sheet.hidden) { stopAmPoll(); return; }
          loadAutoMoveStatus(amState.activeUserId);
        }, 2000);
      } else if (!amState.isRunning && amState.pollTimer) {
        stopAmPoll();
      }
    } catch (_) {}
  }

  async function saveAutoMoveRule() {
    setAmError('');
    var btn = $('btnMsAmSave');
    var payload = {
      enabled: Boolean($('msAmToggleEnabled') && $('msAmToggleEnabled').classList.contains('is-on')),
      source_path: String(($('msAmSourcePath') && $('msAmSourcePath').value) || '').trim(),
      dest_path: String(($('msAmDestPath') && $('msAmDestPath').value) || '').trim(),
      interval_minutes: Number(($('msAmInterval') && $('msAmInterval').value) || 15),
      conflict_mode: String(($('msAmConflictMode') && $('msAmConflictMode').value) || 'replace_always'),
      bandwidth_mbps: Number(($('msAmBandwidth') && $('msAmBandwidth').value) || 40)
    };
    if (amState.isAdmin && amState.activeUserId != null) payload.target_user_id = Number(amState.activeUserId);
    if (btn) { btn.disabled = true; btn.textContent = 'Saving...'; }
    try {
      var res = await authFetch(backendOrigin + '/api/v1/music-automove/rule', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      var data = await res.json().catch(function () { return {}; });
      if (!res.ok) {
        setAmError(data.detail || 'Failed to save rule.');
        return;
      }
      amState.rule = data.rule || amState.rule;
      renderAutoMoveUi();
      msToast('Auto-Move rule saved');
      if (amState.isAdmin) loadAutoMoveStatus(amState.activeUserId);
    } catch (_) {
      setAmError('Connection failed.');
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = 'Save Rule'; }
    }
  }

  async function runAutoMoveNow() {
    setAmError('');
    var body = (amState.isAdmin && amState.activeUserId != null) ? { target_user_id: Number(amState.activeUserId) } : {};
    try {
      var res = await authFetch(backendOrigin + '/api/v1/music-automove/run', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body)
      });
      var data = await res.json().catch(function () { return {}; });
      if (!res.ok) {
        setAmError(data.detail || 'Failed to start Auto-Move.');
        return;
      }
      amState.isRunning = true;
      renderAutoMoveUi();
      msToast(data.started ? 'Auto-Move started' : 'Auto-Move already running');
      if (!amState.pollTimer) {
        amState.pollTimer = setInterval(function () {
          var sheet = $('msAutoMoveSheet');
          if (!sheet || sheet.hidden) { stopAmPoll(); return; }
          loadAutoMoveStatus(amState.activeUserId);
        }, 1600);
      }
    } catch (_) {
      setAmError('Connection failed.');
    }
  }

  function initAutoMoveController() {
    var openBtn = $('btnProfileAutoMove');
    if (openBtn) {
      openBtn.addEventListener('click', function () {
        setAmError('');
        openMsSheet('msAutoMoveSheet');
        loadAutoMoveStatus(amState.activeUserId);
      });
    }
    var toggleEl = $('msAmToggleEnabled');
    if (toggleEl) {
      toggleEl.addEventListener('click', function () {
        setToggle('msAmToggleEnabled', !toggleEl.classList.contains('is-on'));
      });
    }
    if ($('btnMsAmPickSource')) {
      $('btnMsAmPickSource').addEventListener('click', function () {
        var cur = String(($('msAmSourcePath') && $('msAmSourcePath').value) || '').trim();
        openFolderPicker('server', {
          title: 'Select Source Watch Folder',
          sub: 'SSD folder where downloads finish',
          initialPath: cur,
          reopenSheet: 'msAutoMoveSheet',
          onSelect: function (p) { if ($('msAmSourcePath')) $('msAmSourcePath').value = p; }
        });
      });
    }
    if ($('btnMsAmPickDest')) {
      $('btnMsAmPickDest').addEventListener('click', function () {
        var cur = String(($('msAmDestPath') && $('msAmDestPath').value) || '').trim();
        openFolderPicker('server', {
          title: 'Select Destination HDD Folder',
          sub: 'Library folder where music is moved',
          initialPath: cur,
          reopenSheet: 'msAutoMoveSheet',
          onSelect: function (p) { if ($('msAmDestPath')) $('msAmDestPath').value = p; }
        });
      });
    }
    if ($('btnMsAmSave')) $('btnMsAmSave').addEventListener('click', saveAutoMoveRule);
    if ($('btnMsAmRunNow')) $('btnMsAmRunNow').addEventListener('click', runAutoMoveNow);
    if ($('msAmUserSelect')) {
      $('msAmUserSelect').addEventListener('change', function (e) {
        var uid = Number(e.target.value || 0);
        if (uid > 0) loadAutoMoveStatus(uid);
      });
    }
    if ($('msAmAllRulesList')) {
      $('msAmAllRulesList').addEventListener('click', function (e) {
        var btn = e.target.closest('[data-am-pick-user]');
        if (!btn) return;
        var uid = Number(btn.dataset.amPickUser || 0);
        if (uid > 0) loadAutoMoveStatus(uid);
      });
    }
    if ($('msAmMaxParallel')) {
      $('msAmMaxParallel').addEventListener('change', async function (e) {
        var val = Number(e.target.value || 1);
        try {
          var res = await authFetch(backendOrigin + '/api/v1/music-automove/global-config', {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ max_parallel_jobs: val })
          });
          if (res && res.ok) {
            amState.maxParallel = val;
            msToast('Max parallel jobs: ' + val);
          }
        } catch (_) {}
      });
    }
    // Load lightweight badge status lazily after overlay opens
    setTimeout(function () { if (isOverlayOpen) loadAutoMoveStatus(); }, 1800);
  }

  function initGroupMetaController() {
    var bindSwitch = function (id) {
      var el = $(id);
      if (!el) return;
      el.addEventListener('click', function () {
        setToggle(id, !el.classList.contains('is-on'));
      });
    };
    ['gmToggleFillEmpty', 'gmToggleSkipManual', 'gmToggleEmbedFile', 'gmAtToggleMissing', 'gmAtToggleSkipManual', 'gmAtToggleFillEmpty', 'gmAtToggleEmbedFile'].forEach(bindSwitch);

    if ($('msGmTabs')) {
      $('msGmTabs').addEventListener('click', function (e) {
        var btn = e.target.closest('[data-gm-tab]');
        if (btn) setGmTab(btn.dataset.gmTab);
      });
    }
    if ($('btnMsOpenLibraryAutoTag')) {
      $('btnMsOpenLibraryAutoTag').addEventListener('click', function () {
        openGroupMetaSheet({ mode: 'library', tab: 'autotag' });
      });
    }
    if ($('btnMsOpenBatchHistory')) {
      $('btnMsOpenBatchHistory').addEventListener('click', function () {
        openGroupMetaSheet({ mode: 'library', tab: 'history' });
      });
    }
    if ($('btnGmApplyShared')) $('btnGmApplyShared').addEventListener('click', applyGmSharedFields);
    [
      ['gmArtist', 'gmChkArtist'],
      ['gmAlbum', 'gmChkAlbum'],
      ['gmAlbumArtist', 'gmChkAlbumArtist'],
      ['gmYear', 'gmChkYear'],
      ['gmGenre', 'gmChkGenre']
    ].forEach(function (pair) {
      var inpEl = $(pair[0]);
      var chkEl = $(pair[1]);
      if (inpEl && chkEl) {
        inpEl.addEventListener('input', function () {
          if (!chkEl.checked) chkEl.checked = true;
          syncGmSharedApplyButton();
        });
      }
      if (chkEl) {
        chkEl.addEventListener('change', syncGmSharedApplyButton);
      }
    });
    if ($('gmChkCover')) $('gmChkCover').addEventListener('change', syncGmSharedApplyButton);
    if ($('btnGmFindCover')) $('btnGmFindCover').addEventListener('click', findGmSharedCover);
    if ($('btnGmRemoveCover')) {
      $('btnGmRemoveCover').addEventListener('click', function () {
        gmStagedCover = { mode: 'remove', value: '', previewUrl: '' };
        if ($('gmChkCover')) $('gmChkCover').checked = true;
        setImgWithFallback($('gmArtPreviewImg'), $('gmArtPreviewBox') ? $('gmArtPreviewBox').querySelector('.mp-art-fallback') : null, '', '');
        syncGmCoverStatus();
        syncGmSharedApplyButton();
      });
    }
    if ($('btnGmChoosePhoto') && $('gmArtFileInput')) {
      $('btnGmChoosePhoto').addEventListener('click', function () { $('gmArtFileInput').click(); });
      $('gmArtFileInput').addEventListener('change', function (e) {
        var file = e.target && e.target.files ? e.target.files[0] : null;
        if (!file) return;
        var reader = new FileReader();
        reader.onload = function () {
          var img = new Image();
          img.onload = function () {
            var scale = Math.min(1, 720 / Math.max(img.width || 1, img.height || 1));
            var cv = document.createElement('canvas');
            cv.width = Math.max(1, Math.round(img.width * scale));
            cv.height = Math.max(1, Math.round(img.height * scale));
            cv.getContext('2d').drawImage(img, 0, 0, cv.width, cv.height);
            var url = cv.toDataURL('image/jpeg', 0.85);
            gmStagedCover = { mode: 'base64', value: url, previewUrl: url };
            if ($('gmChkCover')) $('gmChkCover').checked = true;
            setImgWithFallback($('gmArtPreviewImg'), $('gmArtPreviewBox') ? $('gmArtPreviewBox').querySelector('.mp-art-fallback') : null, url, file.name);
            syncGmCoverStatus();
            syncGmSharedApplyButton();
          };
          img.src = String(reader.result || '');
        };
        reader.readAsDataURL(file);
      });
    }
    if ($('gmCoverResults')) {
      $('gmCoverResults').addEventListener('click', function (e) {
        var b = e.target.closest('[data-gm-pick-cover]');
        if (!b) return;
        var cand = gmCoverCandidates[Number(b.dataset.gmPickCover)];
        if (!cand || !cand.artwork_url) return;
        gmStagedCover = { mode: 'url', value: cand.artwork_url, previewUrl: cand.artwork_thumb_url || cand.artwork_url };
        if ($('gmChkCover')) $('gmChkCover').checked = true;
        setImgWithFallback($('gmArtPreviewImg'), $('gmArtPreviewBox') ? $('gmArtPreviewBox').querySelector('.mp-art-fallback') : null, gmStagedCover.previewUrl, cand.album || '');
        syncGmCoverStatus();
        syncGmSharedApplyButton();
        msToast('Cover selected');
      });
    }
    if ($('btnGmAtStart')) $('btnGmAtStart').addEventListener('click', startGmAutoTagJob);
    if ($('btnGmAtPauseResume')) {
      $('btnGmAtPauseResume').addEventListener('click', async function () {
        if (!gmActiveJobId || !gmActiveJob) return;
        var act = gmActiveJob.status === 'paused' ? 'resume' : 'pause';
        var res = await authFetch(backendOrigin + '/api/v1/music-autotag/jobs/' + encodeURIComponent(gmActiveJobId) + '/' + act, { method: 'POST' });
        var data = await res.json().catch(function () { return null; });
        if (data && data.job) {
          gmActiveJob = data.job;
          renderGmJobProgress(gmActiveJob);
          if (gmActiveJob.status === 'running') pollAutoTagJob(false);
          else stopGmPollTimer();
        }
      });
    }
    if ($('btnGmAtCancel')) {
      $('btnGmAtCancel').addEventListener('click', async function () {
        if (!gmActiveJobId) return;
        stopGmPollTimer();
        var res = await authFetch(backendOrigin + '/api/v1/music-autotag/jobs/' + encodeURIComponent(gmActiveJobId) + '/cancel', { method: 'POST' });
        var data = await res.json().catch(function () { return null; });
        if (data && data.job) { gmActiveJob = data.job; renderGmJobProgress(gmActiveJob); }
      });
    }
    ['gmAtBucketHigh', 'gmAtBucketReview', 'gmAtBucketSkipped'].forEach(function (id) {
      var el = $(id);
      if (!el) return;
      el.addEventListener('click', function () {
        gmCurrentBucket = el.dataset.gmBucket;
        ['gmAtBucketHigh', 'gmAtBucketReview', 'gmAtBucketSkipped'].forEach(function (bid) {
          var b = $(bid);
          if (b) b.classList.toggle('is-active', bid === id);
        });
        loadAutoTagItems();
      });
    });
    if ($('btnGmAtSortRisk')) {
      $('btnGmAtSortRisk').addEventListener('click', function (e) {
        gmSortMode = gmSortMode === 'risk' ? 'order' : 'risk';
        e.currentTarget.classList.toggle('is-on', gmSortMode === 'risk');
        e.currentTarget.textContent = gmSortMode === 'risk' ? 'Riskiest First' : 'Original Order';
        loadAutoTagItems();
      });
    }
    if ($('btnGmAtApplySelected')) $('btnGmAtApplySelected').addEventListener('click', applyGmAutoTagSelected);
    if ($('msGmAtItemsList')) {
      $('msGmAtItemsList').addEventListener('change', async function (e) {
        var chk = e.target.closest('[data-gm-check-item]');
        if (!chk || !gmActiveJobId) return;
        var itemId = Number(chk.dataset.gmCheckItem);
        await authFetch(backendOrigin + '/api/v1/music-autotag/jobs/' + encodeURIComponent(gmActiveJobId) + '/items/' + itemId + '/select', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ checked: chk.checked })
        });
        loadAutoTagItems();
      });
      $('msGmAtItemsList').addEventListener('click', async function (e) {
        var playBtn = e.target.closest('[data-gm-play-path]');
        if (playBtn) {
          var idx = TRACKS.findIndex(function (t) { return t && t.source === 'server' && t.path === playBtn.dataset.gmPlayPath; });
          if (idx >= 0) selectTrack(idx, { skipFocus: true });
          return;
        }
        var candBtn = e.target.closest('[data-gm-cand-item]');
        if (candBtn && gmActiveJobId) {
          await authFetch(backendOrigin + '/api/v1/music-autotag/jobs/' + encodeURIComponent(gmActiveJobId) + '/items/' + Number(candBtn.dataset.gmCandItem) + '/select', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ selected_candidate_idx: Number(candBtn.dataset.gmCandIdx), checked: true })
          });
          loadAutoTagItems();
        }
      });
    }
    if ($('btnGmHistoryRefresh')) $('btnGmHistoryRefresh').addEventListener('click', loadBatchHistory);
    if ($('msGmHistoryList')) {
      $('msGmHistoryList').addEventListener('click', async function (e) {
        var expBtn = e.target.closest('[data-gm-expand-batch]');
        if (expBtn) {
          var bid = expBtn.dataset.gmExpandBatch;
          gmExpandedBatchId = (gmExpandedBatchId === bid) ? '' : bid;
          if (gmExpandedBatchId && bid.indexOf('pbat_') !== 0 && typeof authFetch === 'function' && backendOrigin) {
            try {
              var iRes = await authFetch(backendOrigin + '/api/v1/music-autotag/batches/' + encodeURIComponent(bid) + '/items');
              var iData = await iRes.json().catch(function () { return null; });
              if (iData && Array.isArray(iData.items)) gmBatchItemsCache[bid] = iData.items;
            } catch (_) {}
          }
          loadBatchHistory();
          return;
        }
        var undoBtn = e.target.closest('[data-gm-undo-batch]');
        if (undoBtn) {
          var uBid = undoBtn.dataset.gmUndoBatch;
          if (uBid.indexOf('pbat_') === 0) {
            var pBatches = readPhoneMetaBatches();
            var pb = pBatches.find(function (x) { return x.id === uBid; });
            if (pb && !pb.undone) {
              var ovrMap = readLocalMetaOverrides();
              (pb.items || []).forEach(function (it) {
                if (it.reverted) return;
                ovrMap[it.path] = it.before;
                var tr = TRACKS.find(function (t) { return t && t.key === it.path; });
                if (tr) applyAudioTagsToTrack(tr, it.before, true);
                it.reverted = true;
              });
              pb.undone = true;
              try { localStorage.setItem(LOCAL_META_OVERRIDES_KEY, JSON.stringify(ovrMap)); } catch (_) {}
              writePhoneMetaBatches(pBatches);
              saveTrackCache(); p3DataRev++; p3CacheSig = ''; renderLists(); syncNowPlaying();
              msToast('Phone batch undone');
              loadBatchHistory();
            }
            return;
          }
          var uRes = await authFetch(backendOrigin + '/api/v1/music-autotag/batches/' + encodeURIComponent(uBid) + '/undo', { method: 'POST' });
          var uData = await uRes.json().catch(function () { return null; });
          if (uRes.ok && uData) {
            applyUpdatedTagsMap(uData.restored_items, uData.cover_version, true);
            delete gmBatchItemsCache[uBid];
            msToast('Restored ' + (uData.restored_count || 0) + ' tracks');
            loadBatchHistory();
          }
          return;
        }
        var revBtn = e.target.closest('[data-gm-revert-item]');
        if (revBtn) {
          var rBid = revBtn.dataset.gmRevertBatch;
          var rItem = revBtn.dataset.gmRevertItem;
          if (rBid.indexOf('pbat_') === 0) {
            var pBs = readPhoneMetaBatches();
            var pB = pBs.find(function (x) { return x.id === rBid; });
            var hit = pB ? (pB.items || []).find(function (it) { return it.path === rItem; }) : null;
            if (hit) {
              var om = readLocalMetaOverrides();
              om[hit.path] = hit.before;
              var trObj = TRACKS.find(function (t) { return t && t.key === hit.path; });
              if (trObj) applyAudioTagsToTrack(trObj, hit.before, true);
              hit.reverted = true;
              try { localStorage.setItem(LOCAL_META_OVERRIDES_KEY, JSON.stringify(om)); } catch (_) {}
              writePhoneMetaBatches(pBs);
              saveTrackCache(); p3DataRev++; p3CacheSig = ''; renderLists(); syncNowPlaying();
              msToast('Track reverted');
              loadBatchHistory();
            }
            return;
          }
          var rRes = await authFetch(backendOrigin + '/api/v1/music-autotag/batches/' + encodeURIComponent(rBid) + '/items/' + encodeURIComponent(rItem) + '/revert', { method: 'POST' });
          var rData = await rRes.json().catch(function () { return null; });
          if (rRes.ok && rData && rData.restored_meta) {
            var map = {}; map[rData.path] = rData.restored_meta;
            applyUpdatedTagsMap(map, rData.cover_version, true);
            delete gmBatchItemsCache[rBid];
            msToast('Track reverted');
            loadBatchHistory();
          }
        }
      });
    }
    loadAutoTagCapabilities();
  }

  function mountAmbientIfNeeded() {
    if (ambientInstances.length > 0 || !window.MyServerAmbientBg) return;
    try {
      [
        { screen: 'p1', id: 'p1AmbientCanvas' },
        { screen: 'p3', id: 'p3AmbientCanvas' },
        { screen: 'settings', id: 'p4AmbientCanvas' }
      ].forEach(function (item) {
        var cv = $(item.id);
        if (cv) {
          var inst = window.MyServerAmbientBg.mount(cv, {
            theme: currentBgTheme,
            colorMode: currentTheme,
            opacity: currentBgOpacity,
            paused: true
          });
          ambientInstances.push(inst);
          ambientByScreen[item.screen] = inst;
        }
      });
    } catch (_) {}
  }

  function syncHostAmbientPause() {
    if (typeof window.syncAmbientBgRuntimePause === 'function') {
      try { window.syncAmbientBgRuntimePause(); } catch (_) {}
    }
  }

  function syncHostDashboardPolling() {
    if (typeof window.syncDashboardPollingForOverlay === 'function') {
      try { window.syncDashboardPollingForOverlay(); } catch (_) {}
    }
  }

  function clearOverlaySettled() {
    if (overlaySettleTimer) {
      clearTimeout(overlaySettleTimer);
      overlaySettleTimer = null;
    }
    document.documentElement.classList.remove('is-music-overlay-settled');
  }

  function scheduleOverlaySettled() {
    clearOverlaySettled();
    if (!isOverlayOpen || isOverlayClosing || launchedFromFileManager) return;
    overlaySettleTimer = setTimeout(function () {
      overlaySettleTimer = null;
      if (isOverlayOpen && !isOverlayClosing && !launchedFromFileManager) {
        document.documentElement.classList.add('is-music-overlay-settled');
      }
    }, isReducedMotion() ? 0 : 520);
  }

  function clearP2UnderSettled() {
    if (p2UnderSettleTimer) {
      clearTimeout(p2UnderSettleTimer);
      p2UnderSettleTimer = null;
    }
    if (!overlayEl) return;
    overlayEl.querySelectorAll('.phone.is-p2-settled').forEach(function (ph) {
      ph.classList.remove('is-p2-settled');
    });
  }

  function scheduleP2UnderSettled() {
    clearP2UnderSettled();
    if (!overlayEl || !isOverlayOpen || curPhoneId !== 'p2' || launchedFromFileManager) return;
    p2UnderSettleTimer = setTimeout(function () {
      p2UnderSettleTimer = null;
      var p2 = $('phone-p2');
      if (!overlayEl || !isOverlayOpen || curPhoneId !== 'p2' || launchedFromFileManager || (p2 && p2.classList.contains('is-p2-dragging'))) return;
      overlayEl.querySelectorAll('.phone.is-under-p2.is-p2-open').forEach(function (ph) {
        ph.classList.add('is-p2-settled');
      });
    }, isReducedMotion() ? 0 : 410);
  }

  function syncMusicAmbientActive(forcePaused) {
    var pauseAll = Boolean(
      forcePaused === true ||
      !isOverlayOpen ||
      isOverlayClosing ||
      document.hidden ||
      curPhoneId === 'p2' ||
      currentBgTheme === 'off'
    );
    var activeScreen = (curPhoneId === 'p1' || curPhoneId === 'p3' || curPhoneId === 'settings') ? curPhoneId : '';
    Object.keys(ambientByScreen).forEach(function (screen) {
      var inst = ambientByScreen[screen];
      if (!inst) return;
      var shouldPause = pauseAll || screen !== activeScreen;
      try {
        if (shouldPause && typeof inst.pause === 'function') inst.pause();
        else if (!shouldPause && typeof inst.resume === 'function') inst.resume();
        else if (typeof inst.setOptions === 'function') inst.setOptions({ paused: shouldPause });
      } catch (_) {}
    });
  }

  function updateAllAmbient(opts) {
    ambientInstances.forEach(function (inst) {
      try {
        if (inst && typeof inst.setOptions === 'function') inst.setOptions(opts);
      } catch (_) {}
    });
    syncMusicAmbientActive();
  }

  function setAmbientPaused(paused) {
    syncMusicAmbientActive(Boolean(paused));
  }

  function syncThemeFromHost() {
    currentTheme = readHostTheme();
    var badge = $('profileThemeBadge');
    if (badge) badge.textContent = currentTheme === 'dark' ? 'Dark' : 'Light';
    updateAllAmbient({ colorMode: currentTheme });
    syncNativeBarsForMusic();
    kickMgWaveLoop();
    applyMgColorCssVars();
  }

  function bindEventsOnce() {
    if (!overlayEl) return;

    overlayEl.addEventListener('error', function (ev) {
      var img = ev.target;
      if (!img || img.tagName !== 'IMG') return;
      var badUrl = img.getAttribute('src') || '';
      if (badUrl && (badUrl.indexOf('/_local_audio_art') !== -1 || badUrl.indexOf('/storage/thumbnail') !== -1 || badUrl.indexOf('/_local_media') !== -1)) {
        markCoverFailed(badUrl);
      }
      if (img.classList.contains('dc-portrait')) {
        img.hidden = true;
        var card = img.closest('.discover-card');
        if (card) {
          card.classList.add('no-portrait', 'has-motif');
          var motif = card.querySelector('.dc-art-motif');
          if (motif) motif.hidden = false;
        }
        return;
      }
      if (img.id === 'p2ArtImg' || img.id === 'p2ArtImgB') {
        img.classList.remove('is-bg-active');
        return;
      }
      img.hidden = true;
      var sib = img.nextElementSibling;
      if (sib && (sib.classList.contains('mp-art-fallback') || sib.classList.contains('mp-mini-fallback-ico'))) {
        sib.hidden = false;
      }
    }, true);

    overlayEl.addEventListener('click', function (e) {
      var target = e.target;
      if (!target || !target.closest) return;

      var radAct = target.closest('[data-mg-rad]');
      if (radAct) {
        var rAct = radAct.dataset.mgRad;
        var rIdx = mgRadialTrackIdx;
        closeMgRadialMenu();
        var rObj = TRACKS[rIdx];
        if (!rObj) return;
        targetTrackIdx = rIdx;
        if (rAct === 'play-next') {
          if (!guardRoomControlAction()) return;
          if (isInListenTogetherRoom() && rObj.source !== 'server') {
            msToast('Server tracks only in Listen Together');
            return;
          }
          if (!queueOrder.length) queueOrder = getPlaybackPool().slice();
          if (rIdx !== curIdx) {
            var exN = queueOrder.indexOf(rIdx);
            if (exN !== -1) queueOrder.splice(exN, 1);
          }
          var cpN = queueOrder.indexOf(curIdx);
          queueOrder.splice(cpN >= 0 ? cpN + 1 : 0, 0, rIdx);
          if (originalQueueOrder.indexOf(rIdx) === -1) originalQueueOrder.push(rIdx);
          pushRoomQueueSync();
          msToast('Playing next: ' + rObj.title);
        } else if (rAct === 'add-queue') {
          if (!guardRoomControlAction()) return;
          if (isInListenTogetherRoom() && rObj.source !== 'server') {
            msToast('Server tracks only in Listen Together');
            return;
          }
          if (!queueOrder.length && curIdx >= 0) queueOrder = [curIdx];
          queueOrder.push(rIdx);
          if (originalQueueOrder.indexOf(rIdx) === -1) originalQueueOrder.push(rIdx);
          pushRoomQueueSync();
          msToast('Added to queue');
        } else if (rAct === 'fav') {
          rObj.liked = !rObj.liked;
          likedSet[rObj.key] = rObj.liked;
          saveLikes();
          pushFavoriteToggleToServer(rObj.key, rObj.liked);
          renderLists();
          syncNowPlaying();
          msToast(rObj.liked ? 'Added to Favorites' : 'Removed from Favorites');
        } else if (rAct === 'details') {
          detailsTargetIdx = rIdx;
          openMsSheet('msDetailsSheet');
        }
        return;
      }

      var ctrlThemeBtn = target.closest('[data-control-theme]');
      if (ctrlThemeBtn) {
        applyControlTheme(ctrlThemeBtn.dataset.controlTheme, true);
        msToast('Icon theme: ' + (controlTheme === 'materialglass' ? 'MaterialGlass' : 'Default'));
        return;
      }

      var seekStyleBtn = target.closest('[data-seekbar-style]');
      if (seekStyleBtn) {
        applySeekbarStyle(seekStyleBtn.dataset.seekbarStyle, true);
        var seekLabel = seekbarStyle === 'wavy' ? 'Material Pill' : (seekbarStyle === 'wavy-dot' ? 'Material Round' : 'Default');
        msToast('Seekbar style: ' + seekLabel);
        return;
      }

      var mgModeBtn = target.closest('[data-mg-color-mode]');
      if (mgModeBtn) {
        mgColorMode = mgModeBtn.dataset.mgColorMode || 'default';
        try { localStorage.setItem(MG_COLOR_MODE_KEY, mgColorMode); } catch (_) {}
        if (mgColorMode === 'material' && !readMaterialYouPalette()) {
          msToast('System Material You accent unavailable on this device');
        }
        applyMgColorCssVars();
        return;
      }

      var mgPillModeBtn = target.closest('[data-mg-pill-mode]');
      if (mgPillModeBtn) {
        mgPillMode = mgPillModeBtn.dataset.mgPillMode === 'custom' ? 'custom' : 'match';
        try { localStorage.setItem(MG_PILL_MODE_KEY, mgPillMode); } catch (_) {}
        applyMgColorCssVars();
        return;
      }

      var mgSwatch = target.closest('.ms-mg-swatch');
      if (mgSwatch) {
        var grp = mgSwatch.closest('.ms-mg-swatches');
        var hexVal = String(mgSwatch.dataset.mgHex || '#A6D957').toUpperCase();
        if (grp && grp.dataset.mgSwatchTarget === 'pill') {
          mgPillMode = 'custom';
          mgPillHex = hexVal;
          try {
            localStorage.setItem(MG_PILL_MODE_KEY, mgPillMode);
            localStorage.setItem(MG_PILL_HEX_KEY, mgPillHex);
          } catch (_) {}
        } else {
          mgColorMode = 'custom';
          mgCustomHex = hexVal;
          try {
            localStorage.setItem(MG_COLOR_MODE_KEY, mgColorMode);
            localStorage.setItem(MG_CUSTOM_HEX_KEY, mgCustomHex);
          } catch (_) {}
        }
        applyMgColorCssVars();
        return;
      }

      var rescanTrigger = target.closest('[data-mp-rescan]');
      if (rescanTrigger) { rescanLibrary(true); return; }

      var fOpen = target.closest('[data-mp-folder-open]');
      if (fOpen) {
        var fpOpen = '';
        try { fpOpen = decodeURIComponent(fOpen.dataset.mpFolderOpen || ''); } catch (_) { fpOpen = fOpen.dataset.mpFolderOpen || ''; }
        loadFolderPickerDir(fpOpen);
        return;
      }

      var fTog = target.closest('[data-mp-folder-toggle]');
      if (fTog) {
        var fpTog = '';
        try { fpTog = decodeURIComponent(fTog.dataset.mpFolderToggle || ''); } catch (_) { fpTog = fTog.dataset.mpFolderToggle || ''; }
        fpTog = normalizeTrackPath(fpTog, folderPickerSource);
        if (folderPickerSource !== 'phone') fpTog = fpTog.replace(/^\/+|\/+$/g, '');
        var existIdx = folderPickerDraft.indexOf(fpTog);
        if (existIdx >= 0) folderPickerDraft.splice(existIdx, 1);
        else if (fpTog) folderPickerDraft.push(fpTog);
        folderPickerDraft = normalizeScanFolderList(folderPickerDraft, folderPickerSource);
        renderSelectedFolderChips();
        var nowSelected = folderPickerDraft.indexOf(fpTog) !== -1;
        fTog.classList.toggle('is-selected', nowSelected);
        fTog.innerHTML = nowSelected ? '&check;' : '+';
        return;
      }

      var fRem = target.closest('[data-mp-folder-remove]');
      if (fRem) {
        var remIdx = Number(fRem.dataset.mpFolderRemove);
        if (remIdx >= 0 && remIdx < folderPickerDraft.length) folderPickerDraft.splice(remIdx, 1);
        renderSelectedFolderChips();
        loadFolderPickerDir(folderPickerPath);
        return;
      }

      var cl = target.closest('[data-close-ms]');
      if (cl) {
        closeAllMsSheets();
        if (cl.dataset.jump) focusPhone(cl.dataset.jump);
        return;
      }

      var op = target.closest('[data-open-ms]');
      if (op) {
        if (op.dataset.openMs === 'msQueueSheet' && !guardRoomControlAction('Only host can view and edit queue')) return;
        if (op.dataset.openMs === 'msPlaylistsSheet') playlistTargetIdx = -1;
        if (op.dataset.openMs === 'msDetailsSheet') detailsTargetIdx = -1;
        openMsSheet(op.dataset.openMs);
        return;
      }

      var curatedPlay = target.closest('[data-curated-play]');
      if (curatedPlay) {
        if (!guardRoomControlAction()) return;
        var cardP = curatedCards[curatedPlay.dataset.curatedPlay];
        if (!cardP || !cardP.indices || !cardP.indices.length) {
          msToast(cardP && cardP.id === 'liked-mix' ? 'Heart or play tracks to build this mix' : 'No audio files loaded yet');
          return;
        }
        if (cardP.id === activeCuratedId && cardP.indices.indexOf(curIdx) !== -1) {
          var willPlay = !isPlaying;
          setPlaying(willPlay);
          if (willPlay && curPhoneId !== 'p2') focusPhone('p2');
          return;
        }
        var prevShufP = isShuffle;
        isShuffle = false;
        setPlaybackContext(cardP.indices, {
          type: 'curated',
          id: 'curated:' + sourceTab + ':' + cardP.id,
          title: cardP.title,
          curatedId: cardP.id
        });
        if (prevShufP) saveAudioPrefs();
        var startIdx = cardP.indices[0];
        if (startIdx === curIdx) {
          if (!isPlaying) setPlaying(true);
          else {
            syncNowPlaying();
            updatePlayingRowState();
          }
          focusPhone('p2');
          return;
        }
        selectTrack(startIdx, { keepCurated: true, openNowPlaying: true, contextChanged: true });
        return;
      }

      var curatedShuffle = target.closest('[data-curated-shuffle]');
      if (curatedShuffle) {
        if (!guardRoomControlAction()) return;
        var shId = curatedShuffle.dataset.curatedShuffle;
        var cardS = curatedCards[shId];
        if (!cardS) return;
        var nextIndices;
        var origCuratedIds = (cardS.indices || []).slice();
        if (shId === 'quick-mix') {
          var srcTabItems = TRACKS.map(function (t, i) { return { t: t, i: i }; }).filter(function (item) {
            return item.t.source === sourceTab;
          });
          nextIndices = buildQuickMixIndices(srcTabItems, sourceTab, true);
          origCuratedIds = nextIndices.slice();
          renderCuratedRail();
          cardS = curatedCards[shId] || cardS;
        } else {
          nextIndices = fisherYatesShuffle((cardS.indices || []).slice());
        }
        if (!nextIndices.length) {
          msToast(cardS.id === 'liked-mix' ? 'Heart or play tracks to build this mix' : 'No audio files loaded yet');
          return;
        }
        isShuffle = true;
        setPlaybackContext(nextIndices, {
          type: 'curated',
          id: 'curated:' + sourceTab + ':' + shId,
          title: cardS.title,
          curatedId: shId
        }, { preShuffled: true, originalIndices: origCuratedIds });
        saveAudioPrefs();
        curIdx = -1;
        selectTrack(queueOrder[0], { keepCurated: true, openNowPlaying: true, contextChanged: true });
        msToast((shId === 'quick-mix' ? 'New Quick Mix: ' : ('Shuffling ' + cardS.title + ': ')) + queueOrder.length + (queueOrder.length === 1 ? ' track' : ' tracks'));
        return;
      }

      var curatedQueue = target.closest('[data-curated-queue]');
      if (curatedQueue) {
        if (!guardRoomControlAction()) return;
        var cardQ = curatedCards[curatedQueue.dataset.curatedQueue];
        if (!cardQ || !cardQ.indices || !cardQ.indices.length) {
          msToast('No tracks to add');
          return;
        }
        if (!queueOrder.length && curIdx >= 0) queueOrder = [curIdx];
        var existingMap = Object.create(null);
        for (var eqi = 0; eqi < queueOrder.length; eqi++) existingMap[queueOrder[eqi]] = true;
        var added = 0;
        for (var cqi = 0; cqi < cardQ.indices.length; cqi++) {
          var idxToAdd = cardQ.indices[cqi];
          if (!existingMap[idxToAdd]) {
            queueOrder.push(idxToAdd);
            if (originalQueueOrder.indexOf(idxToAdd) === -1) originalQueueOrder.push(idxToAdd);
            existingMap[idxToAdd] = true;
            added++;
          }
        }
        if (added > 0) pushRoomQueueSync();
        var qSheet = $('msQueueSheet');
        if (qSheet && !qSheet.hidden) renderQueueSheet({ preserveScroll: true });
        msToast(added > 0
          ? ('Added ' + added + (added === 1 ? ' track' : ' tracks') + ' from ' + cardQ.title + ' to queue')
          : ('All tracks from ' + cardQ.title + ' are already in queue'));
        return;
      }

      var curatedOpenBtn = target.closest('[data-curated-open]');
      var curatedCardSurface = (!curatedOpenBtn && !target.closest('button')) ? target.closest('[data-curated-card]') : null;
      if (curatedOpenBtn || curatedCardSurface) {
        var openId = curatedOpenBtn ? curatedOpenBtn.dataset.curatedOpen : curatedCardSurface.dataset.curatedCard;
        var cardO = curatedCards[openId];
        if (!cardO) return;
        if (!cardO.indices || !cardO.indices.length) {
          msToast(cardO.sub || 'No tracks in this mix yet');
          return;
        }
        var openItems = cardO.indices.map(function (i) { return { t: TRACKS[i], i: i }; }).filter(function (x) { return Boolean(x.t); });
        openCollectionSheet({
          title: cardO.title,
          sub: cardO.sub,
          coverUrl: pickCoverForIndices(cardO.indices),
          items: openItems,
          curatedId: cardO.id,
          contextType: 'curated',
          contextId: 'curated:' + sourceTab + ':' + cardO.id
        });
        return;
      }

      var play = target.closest('[data-play-idx]');
      if (play) {
        if (Date.now() < mgRadialSuppressClickUntil) return;
        if (!guardRoomControlAction()) return;
        var clickedIdx = Number(play.dataset.playIdx);
        var isMiniPlayBtn = play.classList.contains('row-play-btn');
        var nextCtx = null;
        var nextPool = null;
        var keepCuratedFlag = false;
        var shouldCloseSheets = false;

        if (play.closest('#msAlbumTracks')) {
          shouldCloseSheets = true;
          if (albumCachedItems.length) {
            nextPool = albumCachedItems.map(function (x) { return x.i; });
          }
          nextCtx = albumSheetMeta ? {
            type: albumSheetMeta.type,
            id: albumSheetMeta.id,
            title: albumSheetMeta.title,
            curatedId: albumSheetMeta.curatedId
          } : null;
          keepCuratedFlag = Boolean(nextCtx && nextCtx.curatedId);
        } else if (play.closest('#msSearchResults')) {
          shouldCloseSheets = true;
          var sqOv = ($('msSearchInput') ? $('msSearchInput').value : '').trim().toLowerCase();
          if (overlaySearchHits.length) {
            nextPool = overlaySearchHits.map(function (x) { return x.i; });
          }
          nextCtx = {
            type: 'search',
            id: 'search:' + sqOv,
            title: 'Search Results',
            curatedId: ''
          };
        } else if (play.closest('#mpDockSearchResults')) {
          closeMpDockSearch();
          var sqDk = ($('mpDockSearchInput') ? $('mpDockSearchInput').value : '').trim().toLowerCase();
          if (dockSearchHits.length) {
            nextPool = dockSearchHits.map(function (x) { return x.i; });
          }
          nextCtx = {
            type: 'search',
            id: 'search:' + sqDk,
            title: 'Search Results',
            curatedId: ''
          };
        } else if (play.closest('#p1TrackList')) {
          if (lastP1PoolIndices.length) {
            nextPool = lastP1PoolIndices.slice();
          }
          nextCtx = {
            type: 'home',
            id: 'home:' + sourceTab + ':' + p1Filter,
            title: (sourceTab === 'phone' ? 'Phone' : 'Server') + (p1Filter !== 'All' ? (' \u00B7 ' + p1Filter) : ' Library'),
            curatedId: ''
          };
        } else if (play.closest('#p3TrackList')) {
          if (lastP3PoolIndices.length) {
            nextPool = lastP3PoolIndices.slice();
          }
          nextCtx = {
            type: 'library',
            id: 'library:' + p3Filter + ':' + p3Sort,
            title: p3Filter,
            curatedId: ''
          };
        } else if (play.closest('#msQueueList')) {
          keepCuratedFlag = Boolean(activeCuratedId);
          if (curPhoneId !== 'p2') {
            shouldCloseSheets = true;
          }
        }

        var contextChanged = Boolean(nextCtx && !isSameQueueContext(activeQueueContext, nextCtx));
        var keepFixedShuffledQueue = Boolean(
          !contextChanged &&
          isShuffle &&
          queueOrder.length > 0 &&
          queueOrder.indexOf(clickedIdx) !== -1
        );
        if (nextPool && nextPool.length && !keepFixedShuffledQueue) {
          setPlaybackContext(nextPool, nextCtx, { anchorIdx: clickedIdx });
          if (clickedIdx >= 0 && clickedIdx < TRACKS.length && queueOrder.indexOf(clickedIdx) === -1) {
            queueOrder.unshift(clickedIdx);
          }
          if (clickedIdx >= 0 && clickedIdx < TRACKS.length && originalQueueOrder.indexOf(clickedIdx) === -1) {
            originalQueueOrder.unshift(clickedIdx);
          }
        }

        if (clickedIdx === curIdx) {
          if (isMiniPlayBtn && !contextChanged && isPlaying) {
            selectTrack(clickedIdx, { keepCurated: keepCuratedFlag });
          } else {
            if (shouldCloseSheets) closeAllMsSheets();
            selectTrack(clickedIdx, {
              keepCurated: keepCuratedFlag,
              ensurePlay: true,
              openNowPlaying: true,
              contextChanged: contextChanged
            });
          }
        } else {
          if (shouldCloseSheets) closeAllMsSheets();
          selectTrack(clickedIdx, {
            keepCurated: keepCuratedFlag,
            openNowPlaying: true,
            contextChanged: contextChanged
          });
        }
        return;
      }

      var lpPick = target.closest('[data-lyrics-pick]');
      if (lpPick) {
        var trPick = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
        if (trPick) selectLyricsProviderForTrack(trPick, lpPick.dataset.lyricsPick);
        return;
      }

      var lpCfgChip = target.closest('[data-lyrics-cfg-prov]');
      if (lpCfgChip) {
        var pid = lpCfgChip.dataset.lyricsCfgProv;
        var nextEn = lyricsConfig.enabled_providers.slice();
        var posEn = nextEn.indexOf(pid);
        if (posEn >= 0) {
          if (nextEn.length <= 1) {
            msToast('Keep at least one lyrics provider enabled');
            return;
          }
          nextEn.splice(posEn, 1);
        } else {
          nextEn.push(pid);
        }
        lyricsConfig.enabled_providers = nextEn;
        syncLyricsSettingsUi();
        saveLyricsConfigPatch({ enabled_providers: nextEn });
        return;
      }

      var candArt = target.closest('[data-em-apply-art]');
      if (candArt) {
        var cIdx = Number(candArt.dataset.emApplyArt);
        var cand = emOnlineCandidates[cIdx];
        if (!cand || !cand.artwork_url) return;
        emStagedArtwork = { mode: 'url', value: cand.artwork_url, previewUrl: cand.artwork_thumb_url || cand.artwork_url };
        setImgWithFallback($('emArtPreviewImg'), $('emArtPreviewBox') ? $('emArtPreviewBox').querySelector('.mp-art-fallback') : null, emStagedArtwork.previewUrl, cand.title || '');
        msToast('Cover selected (tap Save Changes)');
        return;
      }

      var candAll = target.closest('[data-em-apply-all]');
      if (candAll) {
        var caIdx = Number(candAll.dataset.emApplyAll);
        var cObj = emOnlineCandidates[caIdx];
        if (!cObj) return;
        if (cObj.title && $('emTitle')) $('emTitle').value = cObj.title;
        if (cObj.artist && $('emArtist')) $('emArtist').value = cObj.artist;
        if (cObj.album && $('emAlbum')) $('emAlbum').value = cObj.album;
        if (cObj.album_artist && $('emAlbumArtist')) $('emAlbumArtist').value = cObj.album_artist;
        if (cObj.genre && $('emGenre')) $('emGenre').value = cObj.genre;
        if (cObj.year > 0 && $('emYear')) $('emYear').value = String(cObj.year);
        if (cObj.track_no > 0 && $('emTrackNo')) $('emTrackNo').value = String(cObj.track_no);
        if (cObj.disc_no > 0 && $('emDiscNo')) $('emDiscNo').value = String(cObj.disc_no);
        if (cObj.artwork_url) {
          emStagedArtwork = { mode: 'url', value: cObj.artwork_url, previewUrl: cObj.artwork_thumb_url || cObj.artwork_url };
          setImgWithFallback($('emArtPreviewImg'), $('emArtPreviewBox') ? $('emArtPreviewBox').querySelector('.mp-art-fallback') : null, emStagedArtwork.previewUrl, cObj.title || '');
        }
        msToast('Metadata & cover applied (tap Save Changes)');
        return;
      }

      var lyrStep = target.closest('[data-lyrics-step]');
      if (lyrStep) {
        var val = lyrStep.dataset.lyricsStep;
        if (val === 'reset') adjustActiveLyricsTiming(0, true);
        else adjustActiveLyricsTiming(Number(val) || 0, false);
        return;
      }

      var seek = target.closest('[data-seek-sec]');
      if (seek && curIdx >= 0) {
        var sec = Number(seek.dataset.seekSec);
        if (!applyingRemoteSync && syncRoom && syncRoom.code) {
          unlockRoomAudioCtx();
          sendUnifiedRoomSeek(sec);
          return;
        }
        if (audioEl) {
          audioEl.currentTime = sec;
          curTime = sec;
          syncNowPlaying();
        }
        return;
      }

      var dockSheet = target.closest('[data-dock-sheet]');
      if (dockSheet) {
        if (dockSheet.dataset.dockIdx !== undefined) setDockActive(Number(dockSheet.dataset.dockIdx));
        openMsSheet(dockSheet.dataset.dockSheet);
        return;
      }

      var jump = target.closest('[data-jump], [data-dock]');
      if (jump) {
        if (jump.closest('#p1MiniBar') && Date.now() < miniSwipeSuppressClickUntil) return;
        var dest = jump.dataset.jump || jump.dataset.dock;
        if (curPhoneId === 'p2' && dest === 'p1') {
          dismissNowPlaying();
          return;
        }
        if (dest === 'p2' && curIdx < 0) {
          msToast('Select a song to play');
          return;
        }
        if (jump.dataset.dockFilter) {
          p3Filter = jump.dataset.dockFilter;
          overlayEl.querySelectorAll('[data-p3-chip]').forEach(function (c) {
            c.classList.toggle('is-lime', c.dataset.p3Chip === p3Filter);
            c.setAttribute('aria-selected', String(c.dataset.p3Chip === p3Filter));
          });
          renderLists();
        }
        if (jump.dataset.dockIdx !== undefined) setDockActive(Number(jump.dataset.dockIdx));
        focusPhone(dest);
        return;
      }

      var srcTab = target.closest('[data-source-tab]');
      if (srcTab) {
        var bar = $('p1SourceSegBar');
        sourceTab = srcTab.dataset.sourceTab === 'phone' ? 'phone' : 'server';
        if (bar) bar.classList.toggle('pos-1', sourceTab === 'phone');
        overlayEl.querySelectorAll('[data-source-tab]').forEach(function (b) {
          var act = b === srcTab;
          b.classList.toggle('is-active', act);
          b.setAttribute('aria-selected', String(act));
        });
        renderLists();
        triggerP1ListSwitch(true);
        return;
      }

      var p1c = target.closest('[data-p1-chip]');
      if (p1c) {
        p1Filter = p1c.dataset.p1Chip || 'All';
        overlayEl.querySelectorAll('[data-p1-chip]').forEach(function (c) {
          c.classList.toggle('is-lime', c === p1c);
          c.setAttribute('aria-selected', String(c === p1c));
        });
        renderLists();
        triggerP1ListSwitch(false);
        return;
      }

      var p3c = target.closest('[data-p3-chip]');
      if (p3c) {
        p3Filter = p3c.dataset.p3Chip;
        p3RenderLimit = LIST_BATCH_SIZE;
        overlayEl.querySelectorAll('[data-p3-chip]').forEach(function (c) {
          c.classList.toggle('is-lime', c === p3c);
          c.setAttribute('aria-selected', String(c === p3c));
        });
        renderLists();
        triggerP3ListSwitch();
        return;
      }

      var pr = target.closest('[data-ms-preset]');
      if (pr) {
        eqPreset = pr.dataset.msPreset;
        eqBands = EQ_PRESETS[eqPreset].slice();
        maybeConnectWebAudioEq();
        syncEqNodes();
        renderEqControls();
        syncMoreFxIndicator();
        saveAudioPrefs();
        return;
      }

      var sp = target.closest('[data-speed]');
      if (sp) {
        playbackSpeed = Number(sp.dataset.speed);
        overlayEl.querySelectorAll('[data-speed]').forEach(function (b) { b.classList.toggle('is-lime', b === sp); });
        if ($('msSpeedVal')) $('msSpeedVal').textContent = playbackSpeed + 'x';
        if (audioEl) audioEl.playbackRate = playbackSpeed;
        if (roomBufSource) setRoomBufRateAnchored(playbackSpeed);
        syncMoreFxIndicator();
        saveAudioPrefs();
        return;
      }

      var sl = target.closest('[data-sleep]');
      if (sl) {
        overlayEl.querySelectorAll('[data-sleep]').forEach(function (b) { b.classList.toggle('is-lime', b === sl); });
        var v = sl.dataset.sleep;
        var slVal = $('msSleepVal');
        if (v === '0') { sleepMode = 'off'; sleepRemaining = 0; if (slVal) slVal.textContent = 'Off'; }
        else if (v === 'eot') { sleepMode = 'eot'; sleepRemaining = 0; if (slVal) slVal.textContent = 'End'; }
        else if (v === '10s') { sleepMode = 'countdown'; sleepRemaining = 10; if (slVal) slVal.textContent = '0:10'; }
        else { sleepMode = 'countdown'; sleepRemaining = Number(v); if (slVal) slVal.textContent = fmt(sleepRemaining); }
        startSleepTickerIfNeeded();
        syncMoreFxIndicator();
        msToast('Sleep timer: ' + (slVal ? slVal.textContent : 'Off'));
        return;
      }

      var rm = target.closest('[data-q-remove]');
      if (rm) {
        if (!guardRoomControlAction()) return;
        var rmPos = Number(rm.dataset.qRemove);
        var removedIdx = queueOrder.splice(rmPos, 1)[0];
        if (removedIdx !== undefined) {
          var origRmPos = originalQueueOrder.indexOf(removedIdx);
          if (origRmPos !== -1) originalQueueOrder.splice(origRmPos, 1);
        }
        renderQueueSheet({ preserveScroll: true });
        pushRoomQueueSync();
        return;
      }

      var c = target.closest('[data-ms-cast]');
      if (c) {
        var picked = c.dataset.msCast;
        if (picked === 'phone') {
          returnAudioToLocal();
          msToast('Output: ' + CAST_DEVICES[0].name);
          return;
        }
        var curT = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
        if (curT && curT.source === 'phone') {
          msToast('Server tracks only');
          return;
        }
        if (!sendSyncMsg({
          type: 'handoff',
          target_device_id: picked,
          track: serializeSyncTrack(curT),
          is_playing: Boolean(isPlaying),
          position_sec: Math.max(0, curTime || 0),
          volume: audioEl ? Number(audioEl.volume) : 1
        }, true)) {
          msToast('Sync connecting, will send...');
        }
        return;
      }

      var pa = target.closest('[data-ms-pl-add]');
      if (pa) {
        var pl = msPlaylists[Number(pa.dataset.msPlAdd)];
        var curTrack = getPlaylistTargetTrack();
        if (pl && curTrack) {
          if (!Array.isArray(pl.tracks)) pl.tracks = [];
          if (pl.tracks.indexOf(curTrack.key) === -1) {
            pl.tracks.push(curTrack.key);
            savePlaylists();
            pushPlaylistUpsertToServer(pl);
          }
        }
        renderPlaylistsSheet();
        renderHomePlaylists();
        if (pl) msToast(curTrack ? ('Added to ' + pl.name) : 'Select a track first');
        return;
      }

      var oa = target.closest('[data-open-album]');
      if (oa) {
        var albKey = String(oa.dataset.openAlbum || '');
        var grp = p3AlbumsByKey[albKey];
        if (!grp) {
          var rebuiltAlbums = buildAlbumGroups(TRACKS.map(function (t, i) { return { t: t, i: i }; }));
          p3AlbumsByKey = rebuiltAlbums.byKey;
          grp = p3AlbumsByKey[albKey];
        }
        if (!grp || !grp.items || !grp.items.length) return;
        var albCover = grp.sample ? (getActiveCoverUrl(grp.sample) || grp.sample.coverUrl || '') : '';
        openCollectionSheet({
          title: grp.title,
          sub: grp.sub + ' \u00B7 ' + grp.items.length + (grp.items.length === 1 ? ' Song' : ' Songs'),
          coverUrl: albCover,
          items: grp.items,
          contextType: 'album',
          contextId: 'album:' + albKey
        });
        return;
      }

      var pd = target.closest('[data-ms-pl-del]');
      if (pd) {
        var removedPl = msPlaylists.splice(Number(pd.dataset.msPlDel), 1)[0];
        savePlaylists();
        if (removedPl && removedPl.id) pushPlaylistDeleteToServer(removedPl.id);
        renderPlaylistsSheet();
        renderHomePlaylists();
        msToast('Playlist deleted');
        return;
      }

      var tm = target.closest('[data-track-more]');
      if (tm) {
        e.stopPropagation();
        targetTrackIdx = Number(tm.dataset.trackMore);
        var tr = TRACKS[targetTrackIdx];
        if (!tr) return;
        setImgWithFallback($('msTrackArt'), $('msTrackArtBox') ? $('msTrackArtBox').querySelector('.mp-art-fallback') : null, tr.coverUrl || '', tr.title);
        var trTitleEl = $('msTrackTitle');
        if (trTitleEl) {
          trTitleEl.textContent = tr.title;
          trTitleEl.setAttribute('title', tr.title);
        }
        if ($('msTrackSub')) $('msTrackSub').textContent = tr.artist || tr.metaArtist || 'Unknown Artist';
        var favBtn = $('msTrackFavBtn');
        if (favBtn) favBtn.classList.toggle('is-liked', Boolean(tr.liked));
        if ($('msTrackFavLabel')) $('msTrackFavLabel').textContent = tr.liked ? 'Favorited' : 'Favorite';
        var cacheLbl = $('msTrackCacheLabel');
        if (cacheLbl) cacheLbl.textContent = (tr.downloaded || tr.source === 'phone') ? 'Cached' : 'Cache Offline';
        var rmPlRow = $('msTrackRemovePlRow');
        var albShEl = $('msAlbumSheet');
        var showRmPl = Boolean(albShEl && !albShEl.hidden && albumSheetMeta && albumSheetMeta.type === 'playlist');
        if (rmPlRow) rmPlRow.hidden = !showRmPl;
        var menuListEl = $('msTrackMenuList');
        if (menuListEl) menuListEl.classList.toggle('is-playlist-hidden', !showRmPl);
        openMsSheet('msTrackSheet');
        return;
      }

      var ta = target.closest('[data-tr-act]');
      if (ta) {
        var act = ta.dataset.trAct;
        var tObj = TRACKS[targetTrackIdx];
        if (act === 'remove-playlist') {
          var plObj = findPlaylistForAlbumSheet();
          var plName = (plObj && plObj.name) ? plObj.name : 'this playlist';
          var rmKey = tObj ? tObj.key : '';
          var rmTitle = tObj ? tObj.title : 'this track';
          var reopenPl = Boolean(albumSheetMeta && albumSheetMeta.type === 'playlist');
          closeAllMsSheets();
          if (!rmKey) return;
          openMsConfirm({
            title: 'Remove from playlist?',
            desc: 'Remove "' + rmTitle + '" from "' + plName + '"?',
            confirmText: 'Remove',
            cancelText: 'Cancel',
            onConfirm: function () {
              removeTrackFromOpenPlaylist(rmKey);
              if (reopenPl && albumSheetMeta && albumSheetMeta.type === 'playlist') {
                openMsSheet('msAlbumSheet');
                setTimeout(measureAlbumTitleMarquee, 180);
                if (albumCachedItems.length > albumRenderLimit) observeAlbumPreloadSentinel();
              }
            },
            onCancel: function () {
              if (reopenPl && albumSheetMeta && albumSheetMeta.type === 'playlist') {
                openMsSheet('msAlbumSheet');
                setTimeout(measureAlbumTitleMarquee, 180);
                if (albumCachedItems.length > albumRenderLimit) observeAlbumPreloadSentinel();
              }
            }
          });
          return;
        }
        closeAllMsSheets();
        if (!tObj) return;
        if (act === 'play-next') {
          if (!guardRoomControlAction()) return;
          if (isInListenTogetherRoom() && tObj.source !== 'server') {
            msToast('Server tracks only in Listen Together');
            return;
          }
          if (!queueOrder.length) queueOrder = getPlaybackPool().slice();
          if (targetTrackIdx !== curIdx) {
            var existingNextIdx = queueOrder.indexOf(targetTrackIdx);
            if (existingNextIdx !== -1) queueOrder.splice(existingNextIdx, 1);
          }
          var curPosNext = queueOrder.indexOf(curIdx);
          queueOrder.splice(curPosNext >= 0 ? curPosNext + 1 : 0, 0, targetTrackIdx);
          if (originalQueueOrder.indexOf(targetTrackIdx) === -1) originalQueueOrder.push(targetTrackIdx);
          pushRoomQueueSync();
          msToast('Playing next: ' + tObj.title);
        }
        else if (act === 'add-queue') {
          if (!guardRoomControlAction()) return;
          if (isInListenTogetherRoom() && tObj.source !== 'server') {
            msToast('Server tracks only in Listen Together');
            return;
          }
          if (!queueOrder.length && curIdx >= 0) queueOrder = [curIdx];
          if (targetTrackIdx === curIdx || queueOrder.indexOf(targetTrackIdx) !== -1) {
            msToast('Already in queue');
            return;
          }
          queueOrder.push(targetTrackIdx);
          if (originalQueueOrder.indexOf(targetTrackIdx) === -1) originalQueueOrder.push(targetTrackIdx);
          pushRoomQueueSync();
          msToast('Added to queue');
        }
        else if (act === 'add-playlist') { playlistTargetIdx = targetTrackIdx; openMsSheet('msPlaylistsSheet'); }
        else if (act === 'cache') { startCacheTrack(targetTrackIdx); }
        else if (act === 'fav') {
          tObj.liked = !tObj.liked;
          likedSet[tObj.key] = tObj.liked;
          saveLikes();
          pushFavoriteToggleToServer(tObj.key, tObj.liked);
          renderLists();
          syncNowPlaying();
          refreshOpenLikedPlaylistSheet();
          msToast(tObj.liked ? 'Added to Favorites' : 'Removed from Favorites');
        }
        else if (act === 'details') { detailsTargetIdx = targetTrackIdx; openMsSheet('msDetailsSheet'); }
        return;
      }

      var oart = target.closest('[data-open-artist]');
      if (oart) {
        var aName = oart.dataset.openArtist;
        var listA = TRACKS.map(function (t, i) { return { t: t, i: i }; }).filter(function (x) { return x.t.metaArtist === aName; });
        openCollectionSheet({
          title: aName,
          sub: 'Artist \u00B7 ' + listA.length + (listA.length === 1 ? ' Song' : ' Songs'),
          coverUrl: listA.length ? (listA[0].t.coverUrl || '') : '',
          items: listA,
          contextType: 'artist',
          contextId: 'artist:' + aName
        });
        return;
      }

      var ofld = target.closest('[data-open-folder]');
      if (ofld) {
        var rawKey = '';
        try { rawKey = decodeURIComponent(ofld.dataset.openFolder || ''); } catch (_) { rawKey = ofld.dataset.openFolder || ''; }
        var sepIdx = rawKey.indexOf('::');
        var fSrc = sepIdx >= 0 ? rawKey.slice(0, sepIdx) : rawKey;
        var fDir = sepIdx >= 0 ? rawKey.slice(sepIdx + 2) : '';
        var listF = TRACKS.map(function (t, i) { return { t: t, i: i }; }).filter(function (x) {
          if (x.t.source !== fSrc) return false;
          if (!fDir) return true;
          return (x.t.parentDir || x.t.folder || 'Root') === fDir;
        });
        if (listF.some(function (x) { return x.t && x.t.trackNo > 0; })) {
          listF.sort(compareTrackEntriesByMeta);
        } else {
          listF.sort(function (a, b) {
            return String((a.t && a.t.title) || '').localeCompare(String((b.t && b.t.title) || ''), undefined, { numeric: true, sensitivity: 'base' });
          });
        }
        var fldTitle = listF.length ? (listF[0].t.folder || fDir) : (fSrc === 'phone' ? 'Phone' : 'Server');
        openCollectionSheet({
          title: fldTitle,
          sub: (fSrc === 'phone' ? 'Phone' : 'Server') + ' \u00B7 ' + listF.length + (listF.length === 1 ? ' track' : ' tracks'),
          coverUrl: listF.length ? (listF[0].t.coverUrl || '') : '',
          items: listF,
          contextType: 'folder',
          contextId: 'folder:' + fSrc + '::' + fDir
        });
        return;
      }

      var opl = target.closest('[data-open-playlist]');
      if (opl) {
        if (opl.dataset.openPlaylist === '__liked__') {
          var likedList = getLikedPlaylistItems();
          openCollectionSheet({
            title: 'Liked Songs',
            sub: 'Auto Playlist \u00B7 ' + likedList.length + (likedList.length === 1 ? ' track' : ' tracks'),
            coverUrl: likedList.length ? (likedList[0].t.coverUrl || '') : '',
            items: likedList,
            contextType: 'liked-playlist',
            contextId: 'playlist:__liked__'
          });
          return;
        }
        var plObj = msPlaylists[Number(opl.dataset.openPlaylist)];
        if (!plObj) return;
        var plKeys = Array.isArray(plObj.tracks) ? plObj.tracks : [];
        var plIdxByKey = Object.create(null);
        for (var pti = 0; pti < TRACKS.length; pti++) {
          var pTr = TRACKS[pti];
          if (pTr && pTr.key && plIdxByKey[pTr.key] === undefined) {
            plIdxByKey[pTr.key] = pti;
          }
        }
        var listP = [];
        var plSeen = Object.create(null);
        for (var pki = 0; pki < plKeys.length; pki++) {
          var pKey = plKeys[pki];
          if (!pKey || plSeen[pKey]) continue;
          plSeen[pKey] = true;
          var pIdx = plIdxByKey[pKey];
          if (pIdx !== undefined && TRACKS[pIdx]) {
            listP.push({ t: TRACKS[pIdx], i: pIdx });
          }
        }
        var plIdxNum = Number(opl.dataset.openPlaylist);
        openCollectionSheet({
          title: plObj.name || 'Playlist',
          sub: 'Playlist \u00B7 ' + listP.length + (listP.length === 1 ? ' track' : ' tracks'),
          coverUrl: listP.length ? (listP[0].t.coverUrl || '') : '',
          items: listP,
          contextType: 'playlist',
          contextId: 'playlist:' + (plObj.id || plObj.name || opl.dataset.openPlaylist),
          playlistId: plObj.id || '',
          playlistIndex: plIdxNum
        });
        return;
      }
    });

    if ($('btnP1BackHub')) $('btnP1BackHub').addEventListener('click', closeMusicPlayer);
    if ($('btnP1MiniPlay')) $('btnP1MiniPlay').addEventListener('click', function () { setPlaying(!isPlaying); });
    if ($('btnP2Play')) $('btnP2Play').addEventListener('click', function () { setPlaying(!isPlaying); });
    if ($('btnP3Play')) $('btnP3Play').addEventListener('click', function () { setPlaying(!isPlaying); });
    if ($('btnP2Next')) $('btnP2Next').addEventListener('click', nextTrack);
    if ($('btnP2Prev')) $('btnP2Prev').addEventListener('click', prevTrack);
    if ($('btnP2Shuffle')) $('btnP2Shuffle').addEventListener('click', function () {
      if (!guardRoomControlAction()) return;
      setShuffleMode(!isShuffle);
      msToast('Shuffle: ' + (isShuffle ? 'On' : 'Off'));
    });
    if ($('btnP3Shuffle')) $('btnP3Shuffle').addEventListener('click', function () {
      if (!guardRoomControlAction()) return;
      setShuffleMode(!isShuffle);
      msToast('Shuffle: ' + (isShuffle ? 'On' : 'Off'));
    });
    if ($('btnP2Heart')) {
      $('btnP2Heart').addEventListener('click', function () {
        if (curIdx < 0 || !TRACKS[curIdx]) return;
        var t = TRACKS[curIdx];
        t.liked = !t.liked;
        likedSet[t.key] = t.liked;
        saveLikes();
        pushFavoriteToggleToServer(t.key, t.liked);
        if (!isReducedMotion()) {
          var hb = $('btnP2Heart');
          hb.classList.remove('is-heart-pop');
          void hb.offsetWidth;
          hb.classList.add('is-heart-pop');
          setTimeout(function () { hb.classList.remove('is-heart-pop'); }, 340);
        }
        syncNowPlaying();
        renderLists();
        refreshOpenLikedPlaylistSheet();
        msToast(t.liked ? 'Added to Favorites' : 'Removed from Favorites');
      });
    }
    if ($('btnP1Heart')) {
      $('btnP1Heart').addEventListener('click', function () {
        p3Filter = 'Liked Songs';
        overlayEl.querySelectorAll('[data-p3-chip]').forEach(function (c) {
          c.classList.toggle('is-lime', c.dataset.p3Chip === 'Liked Songs');
          c.setAttribute('aria-selected', String(c.dataset.p3Chip === 'Liked Songs'));
        });
        renderLists();
        focusPhone('p3');
      });
    }
    if ($('btnP1PlaylistsSeeAll')) {
      $('btnP1PlaylistsSeeAll').addEventListener('click', function () {
        p3Filter = 'Playlists';
        overlayEl.querySelectorAll('[data-p3-chip]').forEach(function (c) {
          c.classList.toggle('is-lime', c.dataset.p3Chip === 'Playlists');
          c.setAttribute('aria-selected', String(c.dataset.p3Chip === 'Playlists'));
        });
        renderLists();
        focusPhone('p3');
      });
    }
    var p2SeekEl = $('p2SeekRange');
    if (p2SeekEl) {
      var beginSeek = function () {
        if (isGuestLockedInRoom()) return;
        isSeeking = true;
        seekPreviewVal = Number(p2SeekEl.value) || 0;
      };
      var commitSeek = function () {
        if (isGuestLockedInRoom()) {
          isSeeking = false;
          syncPlaybackProgressTick();
          msToast('Only host can control playback');
          return;
        }
        isSeeking = false;
        var t = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
        var dur = t ? (Number(t.duration) || curDuration || 0) : 0;
        var rawVal = Number(p2SeekEl.value) || 0;
        var targetSec = dur > 0 ? Math.max(0, Math.min(dur, rawVal)) : Math.max(0, rawVal);
        var nowMs = Date.now();
        var isDupSeek = (nowMs - lastLocalRoomSeekTs < 150) && Math.abs(targetSec - lastLocalRoomSeekPos) < 0.25;
        if (isDupSeek) return;
        lastLocalRoomSeekTs = nowMs;
        lastLocalRoomSeekPos = targetSec;
        var roomWasPlaying = Boolean(isPlaying || (syncRoom && syncRoom.is_playing));
        var inRoomControl = Boolean(!applyingRemoteSync && syncRoom && syncRoom.code);
        if (inRoomControl) {
          unlockRoomAudioCtx();
          sendUnifiedRoomSeek(targetSec);
          return;
        }
        if (!applyingRemoteSync && remoteDeviceId !== 'phone') {
          seekCommitGuardUntil = nowMs + 1800;
          remoteCmdGuardUntil = nowMs + 1200;
          curTime = targetSec;
          remoteMirrorAnchorPos = targetSec;
          remoteMirrorAnchorMonoMs = monoNowMs();
          sendSyncMsg({ type: 'remote_cmd', target_device_id: remoteDeviceId, action: 'seek', value: targetSec });
          syncNowPlaying();
          return;
        }
        if (audioEl && curIdx >= 0) {
          if (audioEl.readyState >= 1) {
            try { audioEl.currentTime = targetSec; } catch (_) { pendingResumeSeek = targetSec; }
          } else {
            pendingResumeSeek = targetSec;
          }
        }
        seekCommitGuardUntil = nowMs + 1800;
        curTime = targetSec;
        saveLastPlayed(true);
        syncNowPlaying();
        syncNativeMusicNotification(true);
        emitMusicState(true);
      };
      var cancelSeek = function () {
        if (!isSeeking) return;
        isSeeking = false;
        syncNowPlaying();
      };
      p2SeekEl.addEventListener('pointerdown', beginSeek);
      p2SeekEl.addEventListener('touchstart', beginSeek, { passive: true });
      p2SeekEl.addEventListener('input', function (e) {
        isSeeking = true;
        seekPreviewVal = Number(e.target.value) || 0;
        var t = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
        var dur = t ? (Number(t.duration) || curDuration || 0) : 0;
        var pct = dur > 0 ? Math.min(100, (seekPreviewVal / dur) * 100) : 0;
        p2SeekEl.style.setProperty('--pct', pct.toFixed(1) + '%');
        lastP2SeekPctStr = pct.toFixed(1) + '%';
        setMiniProgressPct(pct);
        var elapTxt = fmt(seekPreviewVal);
        var remTxt = '-' + fmt(Math.max(0, dur - seekPreviewVal));
        lastP2ElapsedText = elapTxt;
        lastP2RemainText = remTxt;
        if ($('p2Elapsed')) $('p2Elapsed').textContent = elapTxt;
        if ($('p2Remain')) $('p2Remain').textContent = remTxt;
        kickMgWaveLoop(true);
      });
      p2SeekEl.addEventListener('change', commitSeek);
      p2SeekEl.addEventListener('pointercancel', cancelSeek);
    }

    if ($('msSheetBackdrop')) $('msSheetBackdrop').addEventListener('click', closeAllMsSheets);
    if ($('msConfirmBackdrop')) $('msConfirmBackdrop').addEventListener('click', function () { closeMsConfirm(false); });
    if ($('btnMsConfirmCancel')) $('btnMsConfirmCancel').addEventListener('click', function () { closeMsConfirm(false); });
    if ($('btnMsConfirmOk')) $('btnMsConfirmOk').addEventListener('click', function () { closeMsConfirm(true); });
    if ($('mgRadialBackdrop')) $('mgRadialBackdrop').addEventListener('click', closeMgRadialMenu);

    // MaterialGlass long-press GlassRadialMenu on track rows & Now Playing More button
    var mgStartX = 0;
    var mgStartY = 0;
    overlayEl.addEventListener('touchstart', function (ev) {
      if (controlTheme !== 'materialglass' || !ev.touches || ev.touches.length !== 1) return;
      var moreBtn = ev.target.closest && ev.target.closest('#btnP2More');
      var rowHit = ev.target.closest && ev.target.closest('.track-row .track-hit[data-play-idx]');
      if (!moreBtn && !rowHit) return;
      var idxForMenu = moreBtn ? curIdx : Number(rowHit.dataset.playIdx);
      if (idxForMenu < 0 || !TRACKS[idxForMenu]) return;
      mgStartX = ev.touches[0].clientX;
      mgStartY = ev.touches[0].clientY;
      if (mgRadialLpTimer) clearTimeout(mgRadialLpTimer);
      mgRadialLpTimer = setTimeout(function () {
        mgRadialLpTimer = null;
        mgRadialSuppressClickUntil = Date.now() + 500;
        openMgRadialMenu(mgStartX, mgStartY, idxForMenu);
      }, 420);
    }, { passive: true });
    overlayEl.addEventListener('touchmove', function (ev) {
      if (!mgRadialLpTimer || !ev.touches || !ev.touches[0]) return;
      if (Math.hypot(ev.touches[0].clientX - mgStartX, ev.touches[0].clientY - mgStartY) > 10) {
        clearTimeout(mgRadialLpTimer);
        mgRadialLpTimer = null;
      }
    }, { passive: true });
    overlayEl.addEventListener('touchend', function () {
      if (mgRadialLpTimer) {
        clearTimeout(mgRadialLpTimer);
        mgRadialLpTimer = null;
      }
    }, { passive: true });
    overlayEl.addEventListener('touchcancel', function () {
      if (mgRadialLpTimer) {
        clearTimeout(mgRadialLpTimer);
        mgRadialLpTimer = null;
      }
    }, { passive: true });
    overlayEl.addEventListener('contextmenu', function (ev) {
      if (controlTheme !== 'materialglass') return;
      var rowHit = ev.target.closest && ev.target.closest('.track-row .track-hit[data-play-idx]');
      var moreBtn = ev.target.closest && ev.target.closest('#btnP2More');
      if (!rowHit && !moreBtn) return;
      var idxForMenu = moreBtn ? curIdx : Number(rowHit.dataset.playIdx);
      if (idxForMenu < 0 || !TRACKS[idxForMenu]) return;
      ev.preventDefault();
      openMgRadialMenu(ev.clientX, ev.clientY, idxForMenu);
    });
    if ($('btnP1DockSearch')) $('btnP1DockSearch').addEventListener('click', openMpDockSearch);
    if ($('btnCloseMpDockSearch')) $('btnCloseMpDockSearch').addEventListener('click', closeMpDockSearch);
    if ($('mpSearchBackdrop')) $('mpSearchBackdrop').addEventListener('click', closeMpDockSearch);
    if ($('mpDockSearchInput')) {
      $('mpDockSearchInput').addEventListener('input', function (e) { renderMpDockSearch(e.target.value); });
      $('mpDockSearchInput').addEventListener('keydown', function (e) {
        if (e.key === 'Escape') { e.preventDefault(); closeMpDockSearch(); }
      });
    }
    if ($('btnCloseMsSearch')) $('btnCloseMsSearch').addEventListener('click', closeAllMsSheets);
    if ($('msSearchInput')) $('msSearchInput').addEventListener('input', function (e) { renderSearch(e.target.value); });

    if ($('btnP1DockProfile')) $('btnP1DockProfile').addEventListener('click', function (e) { openMsProfilePopover(e.currentTarget); });
    if ($('btnP1TopAvatar')) $('btnP1TopAvatar').addEventListener('click', function (e) { openMsProfilePopover(e.currentTarget); });
    if ($('btnP3TopAvatar')) $('btnP3TopAvatar').addEventListener('click', function (e) { openMsProfilePopover(e.currentTarget); });
    if ($('btnP3Heart')) {
      $('btnP3Heart').addEventListener('click', function () {
        p3Filter = 'Liked Songs';
        overlayEl.querySelectorAll('[data-p3-chip]').forEach(function (c) {
          c.classList.toggle('is-lime', c.dataset.p3Chip === 'Liked Songs');
          c.setAttribute('aria-selected', String(c.dataset.p3Chip === 'Liked Songs'));
        });
        renderLists();
        var p3Sc = overlayEl.querySelector('#phone-p3 .p3-scroll');
        if (p3Sc) p3Sc.scrollTop = 0;
      });
    }
    if ($('msProfileBackdrop')) $('msProfileBackdrop').addEventListener('click', closeMsProfilePopover);
    if ($('btnMsProfileOpenSettings')) $('btnMsProfileOpenSettings').addEventListener('click', function () { closeMsProfilePopover(); focusPhone('settings'); });
    if ($('btnMsProfileRescan')) $('btnMsProfileRescan').addEventListener('click', function () { closeMsProfilePopover(); rescanLibrary(true); });
    if ($('btnMsProfileDevices')) $('btnMsProfileDevices').addEventListener('click', function () { closeMsProfilePopover(); openMsSheet('msCastSheet'); });
    if ($('btnMsProfileExit')) $('btnMsProfileExit').addEventListener('click', function () { closeMsProfilePopover(); closeMusicPlayer(); });

    if ($('btnProfileToggleTheme')) {
      $('btnProfileToggleTheme').addEventListener('click', function (ev) {
        if (typeof window.toggleTheme === 'function') {
          window.toggleTheme(ev);
          setTimeout(syncThemeFromHost, 20);
        } else {
          currentTheme = currentTheme === 'dark' ? 'light' : 'dark';
          document.documentElement.setAttribute('data-theme', currentTheme);
          if (!lyricsConfig.loaded) loadLyricsConfig();
      syncThemeFromHost();
        }
      });
    }

    if ($('profileBgSelect')) {
      $('profileBgSelect').addEventListener('change', function (e) {
        bgUserOverridden = true;
        currentBgTheme = e.target.value;
        if ($('profileBgBadge')) $('profileBgBadge').textContent = BG_LABELS[currentBgTheme] || currentBgTheme;
        updateAllAmbient({ theme: currentBgTheme });
      });
    }

    if ($('btnProfileAudioQuality')) {
      $('btnProfileAudioQuality').addEventListener('click', function () {
        qualityIdx = (qualityIdx + 1) % qualityModes.length;
        if ($('profileQualityBadge')) $('profileQualityBadge').textContent = qualityModes[qualityIdx];
        saveAudioPrefs();
        msToast('Streaming quality: ' + qualityModes[qualityIdx]);
      });
    }

    ['msToggleReplayGain', 'msToggleSkipSilence'].forEach(function (id) {
      var el = $(id);
      if (!el) return;
      el.addEventListener('click', function () {
        var on = !el.classList.contains('is-on');
        el.classList.toggle('is-on', on);
        el.setAttribute('aria-checked', String(on));
        if (id === 'msToggleReplayGain') replayGainEnabled = on;
        else skipSilenceEnabled = on;
        saveAudioPrefs();
        msToast((id === 'msToggleReplayGain' ? 'ReplayGain ' : 'Skip Silence ') + (on ? 'on' : 'off'));
      });
    });

    if ($('btnProfileClearCache')) {
      $('btnProfileClearCache').addEventListener('click', function () {
        clearTrackCache();
        msToast('Scan cache cleared');
      });
    }

    if ($('btnMsLyricsRefetch')) {
      $('btnMsLyricsRefetch').addEventListener('click', function () {
        var t = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
        if (t) {
          msToast('Refreshing lyrics...');
          fetchLyricsForTrack(t, { force: true });
        }
      });
    }
    if ($('btnMsLyricsSearch')) {
      $('btnMsLyricsSearch').addEventListener('click', function () {
        var t = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
        var q = $('msLyricsQueryInput') ? String($('msLyricsQueryInput').value || '').trim() : '';
        if (t) fetchLyricsForTrack(t, { force: true, query: q });
      });
    }
    if ($('msLyricsQueryInput')) {
      $('msLyricsQueryInput').addEventListener('keydown', function (e) {
        if (e.key === 'Enter') {
          e.preventDefault();
          var t = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
          if (t) fetchLyricsForTrack(t, { force: true, query: String($('msLyricsQueryInput').value || '').trim() });
        }
      });
    }
    if ($('msLyricsScroll')) {
      $('msLyricsScroll').addEventListener('touchstart', function () { lyricsManualScrollUntil = Date.now() + 4000; }, { passive: true });
      $('msLyricsScroll').addEventListener('wheel', function () { lyricsManualScrollUntil = Date.now() + 4000; }, { passive: true });
    }
    if ($('msToggleLyricsAutoFetch')) {
      $('msToggleLyricsAutoFetch').addEventListener('click', function () {
        lyricsConfig.auto_fetch = !lyricsConfig.auto_fetch;
        syncLyricsSettingsUi();
        saveLyricsConfigPatch({ auto_fetch: lyricsConfig.auto_fetch });
        msToast('Auto-fetch lyrics ' + (lyricsConfig.auto_fetch ? 'on' : 'off'));
      });
    }
    if ($('msToggleLyricsSaveLrc')) {
      $('msToggleLyricsSaveLrc').addEventListener('click', function () {
        lyricsConfig.save_lrc_sidecar = !lyricsConfig.save_lrc_sidecar;
        syncLyricsSettingsUi();
        saveLyricsConfigPatch({ save_lrc_sidecar: lyricsConfig.save_lrc_sidecar });
        msToast('Save .lrc beside audio ' + (lyricsConfig.save_lrc_sidecar ? 'on' : 'off'));
      });
    }
    if ($('btnSaveGeniusToken')) {
      $('btnSaveGeniusToken').addEventListener('click', function () {
        var inp = $('msLyricsGeniusToken');
        var val = inp ? String(inp.value || '').trim() : '';
        if (!val) { msToast('Enter a Genius API token first'); return; }
        saveLyricsConfigPatch({ genius_token: val }).then(function () {
          if (inp) inp.value = '';
          msToast('Genius API token saved');
        });
      });
    }
    if ($('btnClearGeniusToken')) {
      $('btnClearGeniusToken').addEventListener('click', function () {
        saveLyricsConfigPatch({ clear_genius_token: true }).then(function () {
          msToast('Genius API token cleared');
        });
      });
    }
    if ($('btnMsClearLyricsCache')) {
      $('btnMsClearLyricsCache').addEventListener('click', function () {
        lyricsStateByKey = Object.create(null);
        try { localStorage.removeItem(LOCAL_LYRICS_CACHE_KEY); } catch (_) {}
        if (typeof authFetch === 'function' && typeof backendOrigin !== 'undefined' && backendOrigin) {
          authFetch(backendOrigin + '/api/v1/lyrics/clear-cache', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}'
          }).catch(function () {});
        }
        msToast('Lyrics cache cleared');
      });
    }
    syncLyricsSettingsUi();
    loadLyricsConfig();
    if ($('btnMsEditTrackMeta')) {
      $('btnMsEditTrackMeta').addEventListener('click', function () {
        var idx = (detailsTargetIdx >= 0 && TRACKS[detailsTargetIdx]) ? detailsTargetIdx : curIdx;
        if (idx < 0 || !TRACKS[idx]) return;
        editMetaTargetIdx = idx;
        openMsSheet('msEditMetaSheet');
      });
    }
    if ($('btnMsEditMetaCancel')) $('btnMsEditMetaCancel').addEventListener('click', returnToDetailsFromEditMeta);
    if ($('btnMsEditMetaSave')) $('btnMsEditMetaSave').addEventListener('click', function () { saveEditMetaChanges(false); });
    if ($('btnMsEditMetaReset')) $('btnMsEditMetaReset').addEventListener('click', function () { saveEditMetaChanges(true); });
    if ($('emWriteFileToggle')) {
      $('emWriteFileToggle').addEventListener('click', function () {
        var on = !$('emWriteFileToggle').classList.contains('is-on');
        setToggle('emWriteFileToggle', on);
      });
    }
    if ($('btnProfileRescan')) {
      $('btnProfileRescan').addEventListener('click', function () { rescanLibrary(true); });
    }
    if ($('btnProfileServerFolders')) {
      $('btnProfileServerFolders').addEventListener('click', function () { openFolderPicker('server'); });
    }
    if ($('btnProfilePhoneFolders')) {
      $('btnProfilePhoneFolders').addEventListener('click', function () { openFolderPicker('phone'); });
    }
    if ($('btnMsFolderUp')) {
      $('btnMsFolderUp').addEventListener('click', function () {
        if (folderPickerSource === 'phone') {
          if (!folderPickerPath || folderPickerPath === '/storage/emulated/0') return;
          var parentPh = getParentDir(folderPickerPath) || '/storage/emulated/0';
          if (parentPh.length < '/storage/emulated/0'.length) parentPh = '/storage/emulated/0';
          loadFolderPickerDir(parentPh);
        } else {
          if (!folderPickerPath) return;
          loadFolderPickerDir(getParentDir(folderPickerPath));
        }
      });
    }
    if ($('btnMsFolderAddCurrent')) {
      $('btnMsFolderAddCurrent').addEventListener('click', function () {
        if (!folderPickerPath) return;
        var normCur = normalizeTrackPath(folderPickerPath, folderPickerSource);
        if (folderPickerSource !== 'phone') normCur = normCur.replace(/^\/+|\/+$/g, '');
        if (folderPickerSingleOpts) {
          folderPickerDraft = normCur ? [normCur] : [];
          renderSelectedFolderChips();
          msToast('Folder selected');
          return;
        }
        if (normCur && folderPickerDraft.indexOf(normCur) === -1) {
          folderPickerDraft.push(normCur);
          folderPickerDraft = normalizeScanFolderList(folderPickerDraft, folderPickerSource);
          renderSelectedFolderChips();
          msToast('Folder added');
        }
      });
    }
    if ($('btnMsFoldersReset')) {
      $('btnMsFoldersReset').addEventListener('click', function () {
        folderPickerDraft = [];
        renderSelectedFolderChips();
        loadFolderPickerDir(folderPickerPath);
      });
    }
    if ($('btnMsFoldersSave')) {
      $('btnMsFoldersSave').addEventListener('click', function () {
        if (folderPickerSingleOpts) {
          var chosen = folderPickerDraft.length
            ? folderPickerDraft[folderPickerDraft.length - 1]
            : normalizeTrackPath(folderPickerPath || '', 'server').replace(/^\/+|\/+$/g, '');
          var cb = folderPickerSingleOpts.onSelect;
          var reopenSheet = folderPickerSingleOpts.reopenSheet || '';
          folderPickerSingleOpts = null;
          closeAllMsSheets();
          try { cb(chosen); } catch (_) {}
          if (reopenSheet) openMsSheet(reopenSheet);
          return;
        }
        var rawDraft = folderPickerDraft.slice();
        if (!rawDraft.length && folderPickerPath && !(folderPickerSource === 'phone' && folderPickerPath === '/storage/emulated/0')) {
          rawDraft.push(folderPickerPath);
        }
        var cleaned = normalizeScanFolderList(rawDraft, folderPickerSource);
        if (folderPickerSource === 'phone') phoneScanFolders = cleaned;
        else serverScanFolders = cleaned;
        saveScanFolders({ skipRemote: folderPickerSource === 'phone' });
        clearTrackCache();
        syncFolderSettingsBadges();

        // Immediately prune TRACKS from unchecked folders so stale items disappear at once
        if (cleaned.length > 0) {
          var prevKeyF = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx].key : '';
          var pruned = TRACKS.filter(function (t) {
            if (!t) return false;
            if (t.source !== folderPickerSource) return true;
            return isPathInScanFolders(t.path, cleaned, folderPickerSource);
          });
          TRACKS = pruned;
          curIdx = prevKeyF ? TRACKS.findIndex(function (t) { return t.key === prevKeyF; }) : -1;
          queueOrder = TRACKS.map(function (_, i) { return i; });
          originalQueueOrder = queueOrder.slice();
          if (isShuffle && queueOrder.length > 1) applyShuffleToQueueOrder(curIdx);
          p3DataRev++;
          p3CacheSig = '';
          p3AlbumsByKey = Object.create(null);
          renderLists();
          syncNowPlaying();
        }

        closeAllMsSheets();
        if (cleaned.length === 0) {
          msToast(folderPickerSource === 'phone'
            ? 'Default mode active: scanning Phone music folders'
            : 'Auto mode active: scanning all Server Music folders');
        } else {
          msToast('Scanning ' + cleaned.length + (cleaned.length === 1 ? ' selected folder' : ' selected folders'));
        }
        rescanLibrary(true, { forceRestart: true });
      });
    }

    if ($('btnP2More')) $('btnP2More').addEventListener('click', function () { openMsSheet('msMoreSheet'); });
    if ($('btnP2Repeat')) {
      $('btnP2Repeat').addEventListener('click', function () {
        if (!guardRoomControlAction()) return;
        repeatIdx = (repeatIdx + 1) % repeatModes.length;
        var mode = repeatModes[repeatIdx];
        syncNowPlaying();
        saveAudioPrefs();
        pushRoomQueueSync();
        msToast('Repeat: ' + mode);
      });
    }
    window.addEventListener('resize', function () {
      if (curPhoneId !== 'p2') return;
      if (p2OverflowResizeTimer) clearTimeout(p2OverflowResizeTimer);
      p2OverflowResizeTimer = setTimeout(function () {
        p2OverflowResizeTimer = null;
        if (curPhoneId === 'p2') {
          syncP2BodyOverflow();
          scheduleP2TitleMarquee(true);
        }
      }, 120);
    }, { passive: true });
    if ($('btnP2Queue')) $('btnP2Queue').addEventListener('click', function () {
      if (!guardRoomControlAction('Only host can view and edit queue')) return;
      openMsSheet('msQueueSheet');
    });

    if ($('btnP2ToggleLyrics')) {
      $('btnP2ToggleLyrics').addEventListener('click', function () {
        setP2LyricsMode(!p2LyricsMode);
      });
    }
    if ($('btnP2StageRom')) $('btnP2StageRom').addEventListener('click', toggleLyricsRomanize);
    if ($('btnLyricsSheetRom')) $('btnLyricsSheetRom').addEventListener('click', toggleLyricsRomanize);
    if ($('msToggleLyricsInline')) $('msToggleLyricsInline').addEventListener('click', toggleLyricsInline);
    if ($('msToggleLyricsRoman')) $('msToggleLyricsRoman').addEventListener('click', toggleLyricsRomanize);
    if ($('msToggleLyricsRomanBoth')) $('msToggleLyricsRomanBoth').addEventListener('click', toggleLyricsRomanWithOriginal);
    if ($('msLpToggleInline')) $('msLpToggleInline').addEventListener('click', toggleLyricsInline);
    if ($('msLpToggleRoman')) $('msLpToggleRoman').addEventListener('click', toggleLyricsRomanize);
    if ($('msLpToggleRomanBoth')) $('msLpToggleRomanBoth').addEventListener('click', toggleLyricsRomanWithOriginal);
    if ($('p2LyricsStageScroll')) {
      $('p2LyricsStageScroll').addEventListener('touchstart', function () { p2StageManualScrollUntil = Date.now() + 4000; }, { passive: true });
      $('p2LyricsStageScroll').addEventListener('wheel', function () { p2StageManualScrollUntil = Date.now() + 4000; }, { passive: true });
    }
    if ($('btnEmChoosePhoto') && $('emArtFileInput')) {
      $('btnEmChoosePhoto').addEventListener('click', function () { $('emArtFileInput').click(); });
      $('emArtFileInput').addEventListener('change', function (e) {
        var file = e.target && e.target.files ? e.target.files[0] : null;
        if (!file) return;
        var reader = new FileReader();
        reader.onload = function () {
          var img = new Image();
          img.onload = function () {
            try {
              var tr = (editMetaTargetIdx >= 0 && TRACKS[editMetaTargetIdx]) ? TRACKS[editMetaTargetIdx] : null;
              var maxSide = (tr && tr.source === 'phone') ? 360 : 720;
              var scale = Math.min(1, maxSide / Math.max(img.width || 1, img.height || 1));
              var cv = document.createElement('canvas');
              cv.width = Math.max(1, Math.round(img.width * scale));
              cv.height = Math.max(1, Math.round(img.height * scale));
              var cx = cv.getContext('2d');
              cx.drawImage(img, 0, 0, cv.width, cv.height);
              var dataUrl = cv.toDataURL('image/jpeg', tr && tr.source === 'phone' ? 0.72 : 0.88);
              emStagedArtwork = { mode: 'base64', value: dataUrl, previewUrl: dataUrl };
              setImgWithFallback($('emArtPreviewImg'), $('emArtPreviewBox') ? $('emArtPreviewBox').querySelector('.mp-art-fallback') : null, dataUrl, file.name);
              msToast('Photo selected (tap Save Changes)');
            } catch (_) {
              showEditMetaError('Could not process selected image.');
            }
          };
          img.src = String(reader.result || '');
        };
        reader.readAsDataURL(file);
      });
    }
    if ($('btnEmRemoveArt')) {
      $('btnEmRemoveArt').addEventListener('click', function () {
        emStagedArtwork = { mode: 'remove', value: '', previewUrl: '' };
        setImgWithFallback($('emArtPreviewImg'), $('emArtPreviewBox') ? $('emArtPreviewBox').querySelector('.mp-art-fallback') : null, '', '');
        msToast('Cover will be removed on Save');
      });
    }
    if ($('btnEmTitleOnly')) {
      $('btnEmTitleOnly').addEventListener('click', function (e) {
        var next = !e.currentTarget.classList.contains('is-on');
        e.currentTarget.classList.toggle('is-on', next);
        e.currentTarget.setAttribute('aria-pressed', String(next));
      });
    }
    if ($('btnEmDismissAutoTag')) {
      $('btnEmDismissAutoTag').addEventListener('click', async function () {
        var t = (editMetaTargetIdx >= 0 && TRACKS[editMetaTargetIdx]) ? TRACKS[editMetaTargetIdx] : null;
        if (!t) return;
        t.isAutoTagged = false;
        if (t.source === 'phone') {
          writeLocalMetaOverride(t.key, Object.assign({}, readLocalMetaOverrides()[t.key] || {}, { is_auto_tagged: false }));
        } else if (typeof authFetch === 'function' && typeof backendOrigin !== 'undefined' && backendOrigin) {
          try {
            await authFetch(backendOrigin + '/api/v1/music-autotag/dismiss-auto-tag', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ path: t.path })
            });
          } catch (_) {}
        }
        if ($('emAutoTagBanner')) $('emAutoTagBanner').hidden = true;
        renderLists();
        msToast('Auto-tagged label dismissed');
      });
    }
    if ($('btnEmFindOnline')) {
      $('btnEmFindOnline').addEventListener('click', async function () {
        var resBox = $('emOnlineResults');
        var btn = $('btnEmFindOnline');
        var tr = (editMetaTargetIdx >= 0 && TRACKS[editMetaTargetIdx]) ? TRACKS[editMetaTargetIdx] : null;
        var titleQ = $('emTitle') ? String($('emTitle').value || '').trim() : '';
        var artistQ = $('emArtist') ? String($('emArtist').value || '').trim() : '';
        var albumQ = $('emAlbum') ? String($('emAlbum').value || '').trim() : '';
        var customQ = $('emOnlineQuery') ? String($('emOnlineQuery').value || '').trim() : '';
        var titleOnly = Boolean($('btnEmTitleOnly') && $('btnEmTitleOnly').classList.contains('is-on'));
        if (!customQ && !titleQ && !artistQ && !albumQ) {
          showEditMetaError('Enter at least a Title to search online.');
          return;
        }
        if (typeof authFetch !== 'function' || typeof backendOrigin === 'undefined' || !backendOrigin) {
          showEditMetaError('Server connection is unavailable.');
          return;
        }
        showEditMetaError('');
        btn.disabled = true;
        btn.textContent = 'Searching...';
        if (resBox) {
          resBox.hidden = false;
          resBox.innerHTML = '<div class="ms-lyrics-skel" style="padding:4px 0;"><i></i><i></i><i></i></div>';
        }
        try {
          var res = await authFetch(backendOrigin + '/api/v1/storage/audio-meta/lookup-online', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              title: titleQ,
              artist: titleOnly ? '' : artistQ,
              album: titleOnly ? '' : albumQ,
              query: customQ,
              title_only: titleOnly,
              duration: tr ? (Number(tr.duration) || 0) : 0
            })
          });
          var data = await res.json().catch(function () { return null; });
          var list = (data && Array.isArray(data.candidates)) ? data.candidates : [];
          emOnlineCandidates = list;
          if (!resBox) return;
          if (!list.length) {
            resBox.innerHTML = '<p class="ms-em-note">No matches found. Try Title Only or a shorter query.</p>';
            return;
          }
          resBox.innerHTML = list.map(function (c, idx) {
            var parts = [c.artist, c.album, c.year > 0 ? String(c.year) : '', c.source];
            if (typeof c.confidence === 'number') parts.push(c.confidence + '%');
            if (typeof c.duration_diff_sec === 'number') parts.push('\u0394' + c.duration_diff_sec.toFixed(1) + 's');
            var metaLine = parts.filter(Boolean).join(' \u00B7 ');
            var imgHtml = c.artwork_thumb_url ? ('<img class="ms-em-cand-art" src="' + escapeHtml(c.artwork_thumb_url) + '" alt="" loading="lazy" />') : '<span class="ms-em-cand-art"></span>';
            return '<div class="ms-em-cand">' + imgHtml +
              '<div class="ms-em-cand-copy"><div class="ms-em-cand-title">' + escapeHtml(c.title || 'Untitled') + '</div><div class="ms-em-cand-sub">' + escapeHtml(metaLine) + '</div></div>' +
              '<div class="ms-em-cand-acts">' +
                '<button type="button" class="ms-em-mini-btn" data-em-apply-art="' + idx + '">Art Only</button>' +
                '<button type="button" class="ms-em-mini-btn is-accent" data-em-apply-all="' + idx + '">Apply All</button>' +
              '</div></div>';
          }).join('');
        } catch (_) {
          if (resBox) resBox.innerHTML = '<p class="ms-em-note">Online search failed. Check server internet connection.</p>';
        } finally {
          btn.disabled = false;
          btn.textContent = 'Find Art & Tags';
        }
      });
    }
    syncLyricsRomanizeUi();
    initGroupMetaController();
    initAutoMoveController();

    if ($('p2Lyrics')) {
      $('p2Lyrics').addEventListener('click', function (e) {
        if (e.target.closest('[data-open-ms]')) return;
        if (!e.target.closest('[data-seek-sec]')) openMsSheet('msLyricsSheet');
      });
    }

    if ($('msToggleEq')) {
      $('msToggleEq').addEventListener('click', function (e) {
        eqEnabled = !eqEnabled;
        e.currentTarget.classList.toggle('is-on', eqEnabled);
        e.currentTarget.setAttribute('aria-checked', String(eqEnabled));
        if ($('msEqBands')) $('msEqBands').classList.toggle('is-disabled', !eqEnabled);
        syncEqNodes();
        syncMoreFxIndicator();
        saveAudioPrefs();
      });
    }

    if ($('msEqBands')) {
      $('msEqBands').addEventListener('input', function (e) {
        if (e.target.dataset.msBand === undefined) return;
        var i = Number(e.target.dataset.msBand);
        var val = Number(e.target.value);
        eqBands[i] = val;
        eqPreset = 'Custom';
        if ($('msEqDb' + i)) $('msEqDb' + i).textContent = (val > 0 ? '+' : '') + val;
        overlayEl.querySelectorAll('[data-ms-preset]').forEach(function (c) { c.classList.remove('is-lime'); });
        maybeConnectWebAudioEq();
        syncEqNodes();
        syncMoreFxIndicator();
        saveAudioPrefs();
      });
    }

    if ($('msBassSlider')) {
      $('msBassSlider').addEventListener('input', function (e) {
        bassBoost = Number(e.target.value);
        if ($('msBassVal')) $('msBassVal').textContent = '+' + bassBoost + ' dB';
        maybeConnectWebAudioEq();
        syncEqNodes();
        syncMoreFxIndicator();
        saveAudioPrefs();
      });
    }

    ['msToggleGapless', 'msToggleCrossfade'].forEach(function (id) {
      var el = $(id);
      if (!el) return;
      el.addEventListener('click', function () {
        var on = !el.classList.contains('is-on');
        el.classList.toggle('is-on', on);
        el.setAttribute('aria-checked', String(on));
        if (id === 'msToggleGapless') gaplessEnabled = on;
        else crossfadeEnabled = on;
        saveAudioPrefs();
      });
    });

    if ($('btnMsQueueShuffle')) {
      $('btnMsQueueShuffle').addEventListener('click', function () {
        if (!guardRoomControlAction()) return;
        if (!originalQueueOrder.length) {
          originalQueueOrder = filterValidTrackIndices(queueOrder.length ? queueOrder : getPlaybackPool());
        }
        isShuffle = true;
        applyShuffleToQueueOrder(curIdx);
        queueRenderLimit = LIST_BATCH_SIZE;
        renderQueueSheet({ preserveScroll: false });
        syncNowPlaying();
        saveAudioPrefs();
        pushRoomQueueSync();
        msToast('Queue shuffled');
      });
    }

    if ($('btnMsQueueClear')) {
      $('btnMsQueueClear').addEventListener('click', function (e) {
        if (!guardRoomControlAction()) return;
        var b = e.currentTarget;
        if (!clearQueueArmed) {
          clearQueueArmed = true;
          b.classList.add('is-armed');
          b.textContent = 'Sure?';
          clearQueueTimer = setTimeout(function () {
            clearQueueArmed = false;
            b.classList.remove('is-armed');
            b.textContent = 'Clear';
          }, 2400);
          return;
        }
        clearTimeout(clearQueueTimer);
        clearQueueArmed = false;
        b.classList.remove('is-armed');
        b.textContent = 'Clear';
        queueOrder = curIdx >= 0 ? [curIdx] : [];
        originalQueueOrder = queueOrder.slice();
        queueRenderLimit = LIST_BATCH_SIZE;
        renderQueueSheet({ preserveScroll: false });
        pushRoomQueueSync();
        msToast('Queue cleared');
      });
    }

    if ($('btnMenuCacheOffline')) $('btnMenuCacheOffline').addEventListener('click', startCacheCurrent);
    if ($('btnMsCancelCache')) {
      $('btnMsCancelCache').addEventListener('click', function () {
        if (cacheJob.timer) clearInterval(cacheJob.timer);
        cacheJob.timer = null;
        if ($('msCacheCard')) $('msCacheCard').hidden = true;
        msToast('Cache cancelled');
      });
    }
    if ($('msCastVolSlider')) {
      $('msCastVolSlider').addEventListener('input', function (e) {
        if ($('msCastVolVal')) $('msCastVolVal').textContent = e.target.value + '%';
        if (remoteDeviceId !== 'phone') {
          sendSyncMsg({ type: 'remote_cmd', target_device_id: remoteDeviceId, action: 'volume', value: Number(e.target.value) });
        }
      });
    }
    if ($('btnMsCastDisconnect')) {
      $('btnMsCastDisconnect').addEventListener('click', function () {
        returnAudioToLocal();
        msToast('Back to ' + CAST_DEVICES[0].name);
      });
    }
    if ($('profileMgCustomColor')) {
      $('profileMgCustomColor').addEventListener('input', function (e) {
        mgColorMode = 'custom';
        mgCustomHex = String(e.target.value || '#A6D957').toUpperCase();
        try {
          localStorage.setItem(MG_COLOR_MODE_KEY, mgColorMode);
          localStorage.setItem(MG_CUSTOM_HEX_KEY, mgCustomHex);
        } catch (_) {}
        applyMgColorCssVars();
      });
    }
    if ($('profileMgPillColor')) {
      $('profileMgPillColor').addEventListener('input', function (e) {
        mgPillMode = 'custom';
        mgPillHex = String(e.target.value || '#A6D957').toUpperCase();
        try {
          localStorage.setItem(MG_PILL_MODE_KEY, mgPillMode);
          localStorage.setItem(MG_PILL_HEX_KEY, mgPillHex);
        } catch (_) {}
        applyMgColorCssVars();
      });
    }
    if ($('btnMsRoomCreate')) {
      $('btnMsRoomCreate').addEventListener('click', function () {
        roomJoinInFlightUntil = Date.now() + 8000;
        unlockRoomAudioCtx(Boolean(!roomBufPlaying || roomAudioNeedsRecreate || IS_IOS_SAFARI));
        detectClockSleepJump(false);
        ensureFreshSyncWs(true);
        var curT = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
        if (curT && curT.source === 'phone') {
          msToast('Server tracks only');
          return;
        }
        if (!sendSyncMsg({
          type: 'room_create',
          track: serializeSyncTrack(curT),
          is_playing: Boolean(isPlaying),
          position_sec: getCanonicalAudioPos(),
          queue: serializeRoomQueuePayload(),
          is_shuffle: Boolean(isShuffle),
          repeat_mode: Number(repeatIdx) || 0,
          queue_title: (activeQueueContext && activeQueueContext.title) || ''
        }, true)) {
          msToast('Connecting to server sync...');
        } else {
          syncReportedAsleep = false;
        }
      });
    }
    var joinRoomAction = function () {
      var inp = $('msRoomCodeInput');
      var code = inp ? inp.value.replace(/[^a-zA-Z0-9]/g, '').toUpperCase().slice(0, 6) : '';
      if (!code) { msToast('Enter a room code'); return; }
      roomJoinInFlightUntil = Date.now() + 8000;
      unlockRoomAudioCtx(Boolean(!roomBufPlaying || roomAudioNeedsRecreate || IS_IOS_SAFARI));
      unlockAudioElQuietly();
      detectClockSleepJump(false);
      ensureFreshSyncWs(true);
      syncReportedAsleep = false;
      if (!sendSyncMsg({ type: 'room_join', code: code }, true)) {
        msToast('Connecting to server sync...');
      }
    };
    if ($('btnMsRoomJoin')) $('btnMsRoomJoin').addEventListener('click', joinRoomAction);
    if ($('msRoomCodeInput')) {
      $('msRoomCodeInput').addEventListener('keydown', function (e) {
        if (e.key === 'Enter') { e.preventDefault(); joinRoomAction(); }
      });
    }
    if ($('btnMsRoomCopyCode')) {
      $('btnMsRoomCopyCode').addEventListener('click', function () {
        if (!syncRoom || !syncRoom.code) return;
        try {
          if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(syncRoom.code).catch(function () {});
          }
        } catch (_) {}
        msToast('Room code copied: ' + syncRoom.code);
      });
    }
    if ($('btnMsRoomEnableAudio')) {
      $('btnMsRoomEnableAudio').addEventListener('click', function () {
        resumeLocalRoomAudioFromGesture();
      });
    }
    if ($('btnMsRoomAutoDelay')) {
      $('btnMsRoomAutoDelay').addEventListener('click', function () {
        saveAutoDelayPref(!syncAutoDelayEnabled);
        if (syncAutoDelayEnabled) {
          refreshAudioOutputInfo(false);
          applyAutoDelayIfEnabled({ toast: true });
        } else {
          updateOffsetUi();
          msToast('Auto Sync Delay: Off (manual)');
        }
      });
    }
    if ($('btnMsRoomCalibrate')) {
      $('btnMsRoomCalibrate').addEventListener('click', function () {
        startAcousticCalibration();
      });
    }
    if ($('btnMsRoomCalCancel')) {
      $('btnMsRoomCalCancel').addEventListener('click', function () {
        var cid = (syncCalState && syncCalState.calId) ? syncCalState.calId : '';
        cleanupCalibration();
        if (cid) sendSyncMsg({ type: 'room_calibrate_cancel', cal_id: cid, reason: 'Calibration cancelled' });
      });
    }
    if ($('msRoomOffsetSlider')) {
      $('msRoomOffsetSlider').addEventListener('input', function (e) {
        var nextOff = Math.max(-500, Math.min(500, Number(e.target.value) || 0));
        syncManualOffsetMs = saveRoomOffsetLocal(syncRoom && syncRoom.code ? syncRoom.code : '', nextOff);
        updateOffsetUi();
        if (roomOffsetLiveTimer) clearTimeout(roomOffsetLiveTimer);
        roomOffsetLiveTimer = setTimeout(function () {
          roomOffsetLiveTimer = null;
          applyLiveRoomOffsetNow();
        }, 60);
      });
      $('msRoomOffsetSlider').addEventListener('change', function () {
        if (roomOffsetLiveTimer) { clearTimeout(roomOffsetLiveTimer); roomOffsetLiveTimer = null; }
        var curCode = (syncRoom && syncRoom.code) ? syncRoom.code : '';
        saveOutputOffsetProfile(curCode, syncCurrentOutput.id, syncManualOffsetMs);
        if (curCode) {
          sendSyncMsg({ type: 'room_set_device_offset', code: curCode, offset_ms: syncManualOffsetMs });
        }
        applyLiveRoomOffsetNow();
      });
    }
    if ($('msRoomOffsetVal')) {
      $('msRoomOffsetVal').addEventListener('click', function () {
        if (roomOffsetLiveTimer) { clearTimeout(roomOffsetLiveTimer); roomOffsetLiveTimer = null; }
        var curCode = (syncRoom && syncRoom.code) ? syncRoom.code : '';
        syncManualOffsetMs = saveRoomOffsetLocal(curCode, 0);
        saveOutputOffsetProfile(curCode, syncCurrentOutput.id, 0);
        updateOffsetUi();
        if (curCode) {
          sendSyncMsg({ type: 'room_set_device_offset', code: curCode, offset_ms: 0 });
        }
        applyLiveRoomOffsetNow();
        msToast('Sync delay reset to 0 ms');
      });
    }
    var saveActiveRoomAction = function () {
      if (!syncRoom || !syncRoom.code) return;
      var inp = $('msRoomSaveNameInput');
      var name = inp ? inp.value.trim() : '';
      if (!name) { msToast('Enter a room name'); if (inp) inp.focus(); return; }
      saveRoomOffsetLocal(syncRoom.code, syncManualOffsetMs);
      if (!sendSyncMsg({
        type: 'room_save',
        code: syncRoom.code,
        name: name,
        allow_guest_control: Boolean(syncRoom.allow_guest_control),
        offset_ms: syncManualOffsetMs
      }, true)) {
        msToast('Connecting to server sync...');
      }
    };
    if ($('btnMsRoomSave')) $('btnMsRoomSave').addEventListener('click', saveActiveRoomAction);
    if ($('msRoomSaveNameInput')) {
      $('msRoomSaveNameInput').addEventListener('keydown', function (e) {
        if (e.key === 'Enter') { e.preventDefault(); saveActiveRoomAction(); }
      });
    }
    if ($('btnMsSavedRoomToggleNew')) {
      $('btnMsSavedRoomToggleNew').addEventListener('click', function () {
        var form = $('msSavedRoomNewForm');
        if (!form) return;
        form.hidden = !form.hidden;
        if (!form.hidden && $('msSavedRoomNewName')) $('msSavedRoomNewName').focus();
      });
    }
    var createSavedRoomAction = function () {
      var inp = $('msSavedRoomNewName');
      var name = inp ? inp.value.trim() : '';
      if (!name) { msToast('Enter a setup name'); if (inp) inp.focus(); return; }
      if (!sendSyncMsg({ type: 'room_save', create_new: true, name: name, offset_ms: 0 }, true)) {
        msToast('Connecting to server sync...');
      }
    };
    if ($('btnMsSavedRoomCreate')) $('btnMsSavedRoomCreate').addEventListener('click', createSavedRoomAction);
    if ($('msSavedRoomNewName')) {
      $('msSavedRoomNewName').addEventListener('keydown', function (e) {
        if (e.key === 'Enter') { e.preventDefault(); createSavedRoomAction(); }
      });
    }
    if ($('msSavedRoomsList')) {
      var handleSavedRoomVolEvent = function (target, immediate) {
        var sld = target.closest && target.closest('[data-saved-vol-slider]');
        if (!sld) return;
        var sCode = String(sld.dataset.savedVolSlider || '').toUpperCase();
        var vol = clampVolPct(sld.value, 100);
        if (vol > 0) roomVolLastNonZero.saved[sCode] = vol;
        var muted = vol <= 0;
        var rec = findSavedRoom(sCode);
        if (rec) { rec.master_volume = vol; rec.master_muted = muted; }
        var vEl = $('msSavedRoomsList').querySelector('[data-saved-vol-val="' + cssEscapeAttr(sCode) + '"]');
        if (vEl) vEl.textContent = muted ? 'Muted' : (vol + '%');
        var bEl = $('msSavedRoomsList').querySelector('[data-saved-mute-btn="' + cssEscapeAttr(sCode) + '"]');
        if (bEl) {
          bEl.innerHTML = getVolumeIconSvg(vol, muted);
          bEl.classList.toggle('is-muted', muted);
          bEl.setAttribute('aria-pressed', String(muted));
        }
        sendThrottledRoomVolume('saved:' + sCode, { type: 'room_saved_set_volume', code: sCode, volume: vol, muted: muted }, immediate);
      };
      $('msSavedRoomsList').addEventListener('input', function (e) { handleSavedRoomVolEvent(e.target, false); });
      $('msSavedRoomsList').addEventListener('change', function (e) { handleSavedRoomVolEvent(e.target, true); });
      $('msSavedRoomsList').addEventListener('click', function (e) {
        var sMuteBtn = e.target.closest && e.target.closest('[data-saved-mute-btn]');
        if (sMuteBtn) {
          var smCode = String(sMuteBtn.dataset.savedMuteBtn || '').toUpperCase();
          var rec = findSavedRoom(smCode);
          var curV = rec ? clampVolPct(rec.master_volume, 100) : 100;
          var curM = rec ? Boolean(rec.master_muted) : false;
          var nextM = !(curM || curV <= 0);
          var nextV = nextM ? (curV > 0 ? curV : (roomVolLastNonZero.saved[smCode] || 100)) : (curV > 0 ? curV : (roomVolLastNonZero.saved[smCode] || 100));
          if (!nextM && nextV <= 0) nextV = 100;
          if (curV > 0) roomVolLastNonZero.saved[smCode] = curV;
          if (rec) { rec.master_volume = nextV; rec.master_muted = nextM; }
          var vEl = $('msSavedRoomsList').querySelector('[data-saved-vol-val="' + cssEscapeAttr(smCode) + '"]');
          if (vEl) vEl.textContent = nextM ? 'Muted' : (nextV + '%');
          sMuteBtn.innerHTML = getVolumeIconSvg(nextV, nextM);
          sMuteBtn.classList.toggle('is-muted', nextM);
          sMuteBtn.setAttribute('aria-pressed', String(nextM));
          var sld = $('msSavedRoomsList').querySelector('[data-saved-vol-slider="' + cssEscapeAttr(smCode) + '"]');
          if (sld) sld.value = String(nextM ? 0 : nextV);
          sendThrottledRoomVolume('saved:' + smCode, { type: 'room_saved_set_volume', code: smCode, volume: nextV, muted: nextM }, true);
          return;
        }
        var startBtn = e.target.closest && e.target.closest('[data-saved-room-start]');
        if (startBtn) {
          roomJoinInFlightUntil = Date.now() + 8000;
          unlockRoomAudioCtx(Boolean(!roomBufPlaying || roomAudioNeedsRecreate || IS_IOS_SAFARI));
          detectClockSleepJump(false);
          ensureFreshSyncWs(true);
          var sCode = startBtn.dataset.savedRoomStart;
          var curT = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
          if (curT && curT.source === 'phone') {
            msToast('Server tracks only');
            return;
          }
          var sMeta = findSavedRoom(sCode);
          applyRoomOffsetForCode(sCode);
          syncReportedAsleep = false;
          if (!sendSyncMsg({
            type: 'room_create',
            code: sCode,
            room_name: sMeta ? sMeta.name : '',
            allow_guest_control: sMeta ? Boolean(sMeta.allow_guest_control) : false,
            track: serializeSyncTrack(curT),
            is_playing: Boolean(isPlaying),
            position_sec: getCanonicalAudioPos(),
            queue: serializeRoomQueuePayload(),
            is_shuffle: Boolean(isShuffle),
            repeat_mode: Number(repeatIdx) || 0,
            queue_title: (activeQueueContext && activeQueueContext.title) || ''
          }, true)) {
            msToast('Connecting to server sync...');
          }
          return;
        }
        var joinBtn = e.target.closest && e.target.closest('[data-saved-room-join]');
        if (joinBtn) {
          roomJoinInFlightUntil = Date.now() + 8000;
          unlockRoomAudioCtx(Boolean(!roomBufPlaying || roomAudioNeedsRecreate || IS_IOS_SAFARI));
          unlockAudioElQuietly();
          detectClockSleepJump(false);
          ensureFreshSyncWs(true);
          var jCode = joinBtn.dataset.savedRoomJoin;
          applyRoomOffsetForCode(jCode);
          syncReportedAsleep = false;
          if (!sendSyncMsg({ type: 'room_join', code: jCode }, true)) {
            msToast('Connecting to server sync...');
          }
          return;
        }
        var delBtn = e.target.closest && e.target.closest('[data-saved-room-del]');
        if (delBtn) {
          var dCode = delBtn.dataset.savedRoomDel;
          removeRoomOffsetLocal(dCode);
          sendSyncMsg({ type: 'room_saved_delete', code: dCode }, true);
          msToast('Saved room removed');
        }
      });
    }
    if ($('btnMsRoomGuestCtrl')) {
      $('btnMsRoomGuestCtrl').addEventListener('click', function () {
        if (!syncRoom || !isRoomHost()) return;
        sendSyncMsg({ type: 'room_settings', allow_guest_control: !syncRoom.allow_guest_control });
      });
    }
    if ($('msRoomMasterVolSlider')) {
      var handleMasterVolSlider = function (val, persist) {
        if (!syncRoom || !syncRoom.code) return;
        if (!(isRoomHost() || Boolean(syncRoom.allow_guest_control))) return;
        var nextV = clampVolPct(val, 100);
        if (nextV > 0) roomVolLastNonZero.master = nextV;
        var nextM = nextV <= 0;
        syncRoom.master_volume = nextV;
        syncRoom.master_muted = nextM;
        applyEffectiveRoomGain(true);
        patchRoomVolumeDomOnly();
        sendThrottledRoomVolume('master', { type: 'room_set_volume', scope: 'universal', volume: nextV, muted: nextM, persist: Boolean(persist) }, Boolean(persist));
      };
      $('msRoomMasterVolSlider').addEventListener('input', function (e) { handleMasterVolSlider(e.target.value, false); });
      $('msRoomMasterVolSlider').addEventListener('change', function (e) { handleMasterVolSlider(e.target.value, true); });
    }
    if ($('btnMsRoomMasterMute')) {
      $('btnMsRoomMasterMute').addEventListener('click', function () {
        if (!syncRoom || !syncRoom.code) return;
        if (!(isRoomHost() || Boolean(syncRoom.allow_guest_control))) return;
        var cur = getRoomMasterVolState();
        var nextM = !(cur.muted || cur.volume <= 0);
        var nextV = cur.volume > 0 ? cur.volume : (roomVolLastNonZero.master || 100);
        if (cur.volume > 0) roomVolLastNonZero.master = cur.volume;
        syncRoom.master_volume = nextV;
        syncRoom.master_muted = nextM;
        applyEffectiveRoomGain(true);
        patchRoomVolumeDomOnly();
        sendThrottledRoomVolume('master', { type: 'room_set_volume', scope: 'universal', volume: nextV, muted: nextM, persist: true }, true);
      });
    }
    if ($('msRoomMembers')) {
      var handleMemberVolSlider = function (target, persist) {
        if (!syncRoom || !syncRoom.code) return;
        var sld = target.closest && target.closest('[data-room-vol-slider]');
        if (!sld) return;
        var did = sld.dataset.roomVolSlider;
        if (!did) return;
        var myId = ensureSyncDeviceId();
        if (did !== myId && !(isRoomHost() || Boolean(syncRoom.allow_guest_control))) return;
        var nextV = clampVolPct(sld.value, 100);
        if (nextV > 0) roomVolLastNonZero.devices[did] = nextV;
        var nextM = nextV <= 0;
        if (Array.isArray(syncRoom.members)) {
          for (var i = 0; i < syncRoom.members.length; i++) {
            if (syncRoom.members[i] && syncRoom.members[i].device_id === did) {
              syncRoom.members[i].volume = nextV;
              syncRoom.members[i].muted = nextM;
              break;
            }
          }
        }
        if (did === myId) applyEffectiveRoomGain(true);
        patchRoomVolumeDomOnly();
        sendThrottledRoomVolume('dev:' + did, { type: 'room_set_volume', scope: 'device', target_device_id: did, volume: nextV, muted: nextM, persist: Boolean(persist) }, Boolean(persist));
      };
      $('msRoomMembers').addEventListener('input', function (e) { handleMemberVolSlider(e.target, false); });
      $('msRoomMembers').addEventListener('change', function (e) { handleMemberVolSlider(e.target, true); });
      $('msRoomMembers').addEventListener('click', function (e) {
        var mBtn = e.target.closest && e.target.closest('[data-room-mute-btn]');
        if (!mBtn || !syncRoom || !syncRoom.code) return;
        var did = mBtn.dataset.roomMuteBtn;
        var myId = ensureSyncDeviceId();
        if (did !== myId && !(isRoomHost() || Boolean(syncRoom.allow_guest_control))) return;
        var cur = getRoomMemberVolState(did);
        var nextM = !(cur.muted || cur.volume <= 0);
        var nextV = cur.volume > 0 ? cur.volume : (roomVolLastNonZero.devices[did] || 100);
        if (cur.volume > 0) roomVolLastNonZero.devices[did] = cur.volume;
        if (Array.isArray(syncRoom.members)) {
          for (var i = 0; i < syncRoom.members.length; i++) {
            if (syncRoom.members[i] && syncRoom.members[i].device_id === did) {
              syncRoom.members[i].volume = nextV;
              syncRoom.members[i].muted = nextM;
              break;
            }
          }
        }
        if (did === myId) applyEffectiveRoomGain(true);
        patchRoomVolumeDomOnly();
        sendThrottledRoomVolume('dev:' + did, { type: 'room_set_volume', scope: 'device', target_device_id: did, volume: nextV, muted: nextM, persist: true }, true);
      });
    }
    if ($('btnMsRoomLeave')) {
      $('btnMsRoomLeave').addEventListener('click', function () {
        if (!syncRoom) return;
        cleanupCalibration();
        var wasPlayingLeave = Boolean(isPlaying);
        sendSyncMsg({ type: isRoomHost() ? 'room_end' : 'room_leave' });
        exitRoomWebAudioToElement(wasPlayingLeave);
        syncRoom = null;
        lastAppliedOffsetRoomCode = '';
        syncAutoplayBlocked = false;
        syncReportedAsleep = false;
        restorePreRoomPlaybackSnap();
        syncRoomControlLocks();
        applyEffectiveRoomGain(false);
        stopSyncLoops();
        syncNativeMusicNotification(true);
        renderCastSheet();
      });
    }
    if ($('btnMsCreatePl')) {
      $('btnMsCreatePl').addEventListener('click', function () {
        var inp = $('msNewPlInput');
        if (!inp) return;
        var name = inp.value.trim();
        if (!name) return;
        var curTrack = getPlaylistTargetTrack();
        var newPl = {
          id: 'pl_' + Date.now() + '_' + Math.random().toString(36).slice(2, 7),
          name: name,
          tracks: curTrack ? [curTrack.key] : []
        };
        msPlaylists.push(newPl);
        savePlaylists();
        pushPlaylistUpsertToServer(newPl);
        inp.value = '';
        renderPlaylistsSheet();
        renderHomePlaylists();
        msToast('Playlist created');
      });
    }
    if ($('btnP3Sort')) {
      $('btnP3Sort').addEventListener('click', function () {
        var order = ['title', 'artist', 'newest'];
        p3Sort = order[(order.indexOf(p3Sort) + 1) % order.length];
        p3RenderLimit = LIST_BATCH_SIZE;
        if ($('p3SortLabel')) $('p3SortLabel').textContent = p3Sort === 'title' ? 'Title' : (p3Sort === 'artist' ? 'Artist' : 'Newest');
        renderLists();
        triggerP3ListSwitch();
      });
    }
    if ($('btnP3ShuffleAll')) {
      $('btnP3ShuffleAll').addEventListener('click', function () {
        var pool = (p3Filter === 'Albums' || p3Filter === 'Artists' || p3Filter === 'Folders' || p3Filter === 'Playlists' || !lastP3PoolIndices.length)
          ? TRACKS.map(function (_, i) { return i; })
          : lastP3PoolIndices.slice();
        if (!pool.length) {
          msToast('No tracks to shuffle');
          return;
        }
        var origP3Pool = pool.slice();
        fisherYatesShuffle(pool);
        isShuffle = true;
        setPlaybackContext(pool, {
          type: 'library',
          id: 'library:shuffle:' + p3Filter,
          title: p3Filter,
          curatedId: ''
        }, { preShuffled: true, originalIndices: origP3Pool });
        saveAudioPrefs();
        selectTrack(queueOrder[0], { openNowPlaying: true, ensurePlay: true, contextChanged: true });
        msToast('Shuffling ' + queueOrder.length + (queueOrder.length === 1 ? ' track' : ' tracks'));
      });
    }

    // Swipe-down to dismiss Now Playing sheet (1:1) & horizontal Swing (3) Next/Prev
    var p2El = $('phone-p2');
    if (p2El) {
      var p2StartX = 0;
      var p2StartY = 0;
      var p2PrevY = 0;
      var p2PrevTs = 0;
      var p2LastY = 0;
      var p2LastTs = 0;
      var p2StartDxOffset = 0;
      var p2CurDx = 0;
      var p2CurDy = 0;
      var p2Axis = '';
      var p2TouchSamples = [];
      p2El.addEventListener('touchstart', function (e) {
        if (curPhoneId !== 'p2' || !e.touches || e.touches.length !== 1) return;
        if (e.target.closest && e.target.closest('input, button')) return;
        if (p2LyricsMode && e.target.closest && e.target.closest('.p2-lyrics-stage')) return;
        var p2Body = p2El.querySelector('.p2-body');
        if (p2Body && p2Body.scrollTop > 2) return;
        var now = Date.now();
        var perfNow = (window.performance && performance.now) ? performance.now() : now;
        p2StartX = e.touches[0].clientX;
        p2StartY = e.touches[0].clientY;
        p2PrevY = p2StartY;
        p2LastY = p2StartY;
        p2PrevTs = now;
        p2LastTs = now;
        p2StartDxOffset = 0;
        p2CurDx = 0;
        p2CurDy = 0;
        p2Axis = '';
        p2TouchSamples = [{ x: p2StartX, t: perfNow }];
      }, { passive: true });
      p2El.addEventListener('touchmove', function (e) {
        if (p2StartY <= 0 || !e.touches || e.touches.length !== 1) return;
        var x = e.touches[0].clientX;
        var y = e.touches[0].clientY;
        var dx = x - p2StartX;
        var dy = y - p2StartY;
        if (!p2Axis) {
          if (dy > 10 && dy > Math.abs(dx) * 1.15) {
            p2Axis = 'y';
            clearP2UnderSettled();
            p2El.classList.add('is-p2-dragging');
          } else if (Math.abs(dx) > 7 && Math.abs(dx) > Math.abs(dy) * 1.25) {
            p2Axis = 'x';
            p2StartDxOffset = dx;
            p2SwingBeginHorizontal(dx > 0 ? 1 : -1);
          } else if (dy < -12) {
            p2StartY = 0;
            return;
          } else {
            var p2BodyGuard = p2El.querySelector('.p2-body');
            if (dy > 0 && !(e.target && e.target.closest && e.target.closest('.p2-lyrics-stage')) && (!p2BodyGuard || !p2BodyGuard.classList.contains('is-p2-scrollable'))) {
              if (e.cancelable) e.preventDefault();
            }
            return;
          }
        }
        if (p2Axis === 'x') {
          var effDx = dx - p2StartDxOffset;
          p2CurDx = effDx;
          var perfNow = (window.performance && performance.now) ? performance.now() : Date.now();
          p2TouchSamples.push({ x: x, t: perfNow });
          while (p2TouchSamples.length > 5 || (p2TouchSamples.length > 2 && perfNow - p2TouchSamples[0].t > 100)) {
            p2TouchSamples.shift();
          }
          if (e.cancelable) e.preventDefault();
          p2SwingUpdateHorizontal(effDx);
          return;
        }
        var clampedDy = Math.max(0, dy);
        var now = Date.now();
        if (now - p2LastTs >= 16) {
          p2PrevY = p2LastY;
          p2PrevTs = p2LastTs;
          p2LastY = y;
          p2LastTs = now;
        }
        p2CurDy = clampedDy;
        if (e.cancelable) e.preventDefault();
        p2El.style.transform = 'translate3d(0, ' + clampedDy.toFixed(1) + 'px, 0)';
      }, { passive: false });
      var endP2Drag = function (ev) {
        if (p2StartY <= 0 && !p2Axis) return;
        var isCancel = Boolean(ev && ev.type === 'touchcancel');
        p2StartY = 0;
        var axis = p2Axis;
        var finalDx = p2CurDx;
        var finalSamples = p2TouchSamples;
        p2Axis = '';
        p2StartDxOffset = 0;
        p2CurDx = 0;
        p2TouchSamples = [];
        if (!axis) return;
        if (axis === 'x') {
          p2SwingFinishHorizontal(isCancel, finalDx, finalSamples);
          return;
        }
        p2El.classList.remove('is-p2-dragging');
        var vel = (p2LastY - p2PrevY) / Math.max(1, p2LastTs - p2PrevTs);
        if (p2CurDy >= 95 || (p2CurDy >= 48 && vel >= 0.55)) {
          p2El.style.transform = '';
          dismissNowPlaying();
        } else {
          p2El.style.transform = '';
          scheduleP2UnderSettled();
        }
      };
      p2El.addEventListener('touchend', endP2Drag, { passive: true });
      p2El.addEventListener('touchcancel', endP2Drag, { passive: true });

      // Mouse-only pointer drag on album art stage for Desktop Swing (3) parity
      var p2ArtStageEl = $('p2ArtStage');
      if (p2ArtStageEl) {
        var p2MouseActive = false;
        var p2MousePointerId = null;
        var p2MouseStartX = 0;
        var p2MouseStartDxOffset = 0;
        var p2MouseDx = 0;
        var p2MouseEngaged = false;
        var p2MouseSamples = [];
        p2ArtStageEl.addEventListener('dragstart', function (e) { e.preventDefault(); });
        p2ArtStageEl.addEventListener('pointerdown', function (e) {
          if (e.pointerType !== 'mouse' || e.button !== 0 || curPhoneId !== 'p2') return;
          if (e.target.closest && e.target.closest('input, button')) return;
          if (p2LyricsMode && e.target.closest && e.target.closest('.p2-lyrics-stage')) return;
          p2MouseActive = true;
          p2MousePointerId = e.pointerId;
          p2MouseStartX = e.clientX;
          p2MouseStartDxOffset = 0;
          p2MouseDx = 0;
          p2MouseEngaged = false;
          var perfNow = (window.performance && performance.now) ? performance.now() : Date.now();
          p2MouseSamples = [{ x: e.clientX, t: perfNow }];
          try { p2ArtStageEl.setPointerCapture(e.pointerId); } catch (_) {}
        });
        p2ArtStageEl.addEventListener('pointermove', function (e) {
          if (!p2MouseActive || e.pointerId !== p2MousePointerId) return;
          p2MouseDx = e.clientX - p2MouseStartX;
          var perfNow = (window.performance && performance.now) ? performance.now() : Date.now();
          p2MouseSamples.push({ x: e.clientX, t: perfNow });
          while (p2MouseSamples.length > 5 || (p2MouseSamples.length > 2 && perfNow - p2MouseSamples[0].t > 100)) {
            p2MouseSamples.shift();
          }
          if (!p2MouseEngaged && Math.abs(p2MouseDx) >= P2_SWING_LOCK_PX) {
            p2MouseEngaged = true;
            p2MouseStartDxOffset = p2MouseDx;
            p2SwingBeginHorizontal(p2MouseDx > 0 ? 1 : -1);
            return;
          }
          if (p2MouseEngaged) p2SwingUpdateHorizontal(p2MouseDx - p2MouseStartDxOffset);
        });
        var endP2Mouse = function (e) {
          if (!p2MouseActive || e.pointerId !== p2MousePointerId) return;
          var isCancel = e.type === 'pointercancel';
          try { p2ArtStageEl.releasePointerCapture(e.pointerId); } catch (_) {}
          var engaged = p2MouseEngaged;
          var effDx = p2MouseDx - p2MouseStartDxOffset;
          var s = p2MouseSamples;
          p2MouseActive = false;
          p2MousePointerId = null;
          p2MouseEngaged = false;
          p2MouseStartDxOffset = 0;
          p2MouseDx = 0;
          p2MouseSamples = [];
          if (engaged) p2SwingFinishHorizontal(isCancel, effDx, s);
        };
        p2ArtStageEl.addEventListener('pointerup', endP2Mouse);
        p2ArtStageEl.addEventListener('pointercancel', endP2Mouse);
      }
    }
    var p1MiniBarEl = $('p1MiniBar');
    if (p1MiniBarEl) {
      var mbStartX = 0;
      var mbStartY = 0;
      var mbStartTs = 0;
      var mbPrevY = 0;
      var mbPrevTs = 0;
      var mbLastY = 0;
      var mbLastTs = 0;
      var mbDx = 0;
      var mbPullY = 0;
      var mbDownY = 0;
      var mbAxis = '';
      var mbActive = false;
      var mbUnderEl = null;
      var runMiniDismiss = function () {
        if (isInListenTogetherRoom()) {
          p1MiniBarEl.classList.remove('is-entering', 'is-swiping');
          p1MiniBarEl.style.transform = '';
          p1MiniBarEl.style.opacity = '';
          msToast('Leave room in Listen Together to stop');
          return;
        }
        if (miniDismissTimer) {
          clearTimeout(miniDismissTimer);
          miniDismissTimer = null;
        }
        var activeTr = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
        miniDismissTrackIdx = curIdx;
        miniDismissTrackKey = activeTr ? String(activeTr.key || '') : '';
        p1MiniBarEl.classList.remove('is-entering', 'is-swiping');
        if (isReducedMotion()) {
          stopMusicSession();
          return;
        }
        p1MiniBarEl.classList.add('is-dismissing');
        p1MiniBarEl.style.transform = 'translate3d(-50%, 64px, 0) scale(0.92)';
        p1MiniBarEl.style.opacity = '0';
        miniDismissTimer = setTimeout(function () {
          miniDismissTimer = null;
          stopMusicSession();
        }, 200);
      };
      p1MiniBarEl.addEventListener('touchstart', function (e) {
        if (!e.touches || e.touches.length !== 1) return;
        if (e.target.closest && e.target.closest('#btnP1MiniPlay')) return;
        if (p1MiniBarEl.classList.contains('is-dismissing')) return;
        var now = Date.now();
        mbStartX = e.touches[0].clientX;
        mbStartY = e.touches[0].clientY;
        mbStartTs = now;
        mbPrevY = mbStartY;
        mbLastY = mbStartY;
        mbPrevTs = now;
        mbLastTs = now;
        mbDx = 0;
        mbPullY = 0;
        mbDownY = 0;
        mbAxis = '';
        mbActive = true;
        mbUnderEl = null;
      }, { passive: true });
      p1MiniBarEl.addEventListener('touchmove', function (e) {
        if (!mbActive || !e.touches || e.touches.length !== 1) return;
        var x = e.touches[0].clientX;
        var y = e.touches[0].clientY;
        var dx = x - mbStartX;
        var dy = y - mbStartY;
        if (!mbAxis) {
          if (Math.abs(dx) > 10 && Math.abs(dx) > Math.abs(dy) * 1.2) {
            mbAxis = 'x';
            p1MiniBarEl.classList.remove('is-entering');
            p1MiniBarEl.classList.add('is-swiping');
          } else if (dy < -10 && Math.abs(dy) > Math.abs(dx) * 1.15 && curIdx >= 0 && curPhoneId !== 'p2' && !hasOpenSheet()) {
            mbAxis = 'y';
            p1MiniBarEl.classList.remove('is-entering');
            p1MiniBarEl.classList.add('is-swiping');
            if (p2OpenRafId) { cancelAnimationFrame(p2OpenRafId); p2OpenRafId = 0; }
            if (p2CloseTimer) { clearTimeout(p2CloseTimer); p2CloseTimer = null; }
            var p2StartEl = $('phone-p2');
            if (p2StartEl && !isReducedMotion()) {
              var backId = curPhoneId === 'p3' ? 'p3' : 'p1';
              mbUnderEl = $('phone-' + backId);
              if (mbUnderEl) mbUnderEl.classList.add('is-focused', 'is-under-p2');
              p2StartEl.classList.add('is-p2-dragging', 'is-p2-peeking');
            }
          } else if (dy > 10 && Math.abs(dy) > Math.abs(dx) * 1.15 && curIdx >= 0 && curPhoneId !== 'p2' && !hasOpenSheet()) {
            mbAxis = 'y-down';
            p1MiniBarEl.classList.remove('is-entering');
            p1MiniBarEl.classList.add('is-swiping');
          } else {
            return;
          }
        }
        if (mbAxis === 'x') {
          mbDx = dx;
          var shiftPx = Math.max(-24, Math.min(24, dx * 0.35));
          if (e.cancelable) e.preventDefault();
          p1MiniBarEl.style.transform = 'translate3d(calc(-50% + ' + shiftPx.toFixed(1) + 'px), 0, 0)';
          return;
        }
        if (mbAxis === 'y-down') {
          var downNow = Date.now();
          if (downNow - mbLastTs >= 12) {
            mbPrevY = mbLastY;
            mbPrevTs = mbLastTs;
            mbLastY = y;
            mbLastTs = downNow;
          }
          mbDownY = Math.max(0, dy);
          if (e.cancelable) e.preventDefault();
          var dropPx = Math.min(82, mbDownY * 0.90);
          var dropScale = Math.max(0.92, 1 - (mbDownY / 520));
          var dropOpacity = Math.max(0.18, 1 - (mbDownY / 88));
          p1MiniBarEl.style.transform = 'translate3d(-50%, ' + dropPx.toFixed(1) + 'px, 0) scale(' + dropScale.toFixed(3) + ')';
          p1MiniBarEl.style.opacity = dropOpacity.toFixed(2);
          return;
        }
        var pullY = Math.max(0, -dy);
        var now = Date.now();
        if (now - mbLastTs >= 16) {
          mbPrevY = mbLastY;
          mbPrevTs = mbLastTs;
          mbLastY = y;
          mbLastTs = now;
        }
        mbPullY = pullY;
        if (e.cancelable) e.preventDefault();
        var miniLift = Math.min(28, pullY * 0.24);
        var miniOpacity = Math.max(0.45, 1 - (pullY / 240));
        p1MiniBarEl.style.transform = 'translate3d(-50%, ' + (-miniLift).toFixed(1) + 'px, 0)';
        p1MiniBarEl.style.opacity = miniOpacity.toFixed(2);
        var p2MoveEl = $('phone-p2');
        if (p2MoveEl && !isReducedMotion()) {
          var vh = window.innerHeight || 780;
          var offsetY = Math.max(0, vh - pullY);
          p2MoveEl.style.transform = 'translate3d(0, ' + offsetY.toFixed(1) + 'px, 0)';
        }
      }, { passive: false });
      var endMiniSwipe = function (ev) {
        if (!mbActive && !mbAxis) return;
        var axis = mbAxis;
        var finalDx = mbDx;
        var finalPullY = mbPullY;
        var underEl = mbUnderEl;
        var isCancel = Boolean(ev && ev.type === 'touchcancel');
        var endNow = Date.now();
        var endTouch = (ev && ev.changedTouches && ev.changedTouches[0]) ? ev.changedTouches[0] : null;
        var endY = endTouch ? endTouch.clientY : mbLastY;
        var finalDownY = Math.max(mbDownY, endY - mbStartY);
        var instDownVel = (endY - mbPrevY) / Math.max(1, endNow - mbPrevTs);
        var avgDownVel = (endY - mbStartY) / Math.max(1, endNow - mbStartTs);
        var upVel = (mbPrevY - endY) / Math.max(1, endNow - mbPrevTs);
        var downVel = Math.max(instDownVel, avgDownVel);
        mbActive = false;
        mbAxis = '';
        mbDx = 0;
        mbPullY = 0;
        mbDownY = 0;
        mbUnderEl = null;
        if (axis === 'y-down') {
          miniSwipeSuppressClickUntil = Date.now() + 340;
          if (!isCancel && (finalDownY >= 30 || (finalDownY >= 18 && downVel >= 0.30))) {
            runMiniDismiss();
          } else {
            p1MiniBarEl.classList.remove('is-swiping');
            p1MiniBarEl.style.transform = '';
            p1MiniBarEl.style.opacity = '';
          }
          return;
        }
        p1MiniBarEl.classList.remove('is-swiping');
        p1MiniBarEl.style.transform = '';
        p1MiniBarEl.style.opacity = '';
        if (axis === 'x') {
          if (!isCancel && Math.abs(finalDx) >= 48) {
            miniSwipeSuppressClickUntil = Date.now() + 320;
            if (finalDx < 0) nextTrack();
            else prevTrack();
          }
          return;
        }
        if (axis === 'y') {
          miniSwipeSuppressClickUntil = Date.now() + 340;
          if (!isCancel && (finalPullY >= 72 || (finalPullY >= 34 && upVel >= 0.45))) {
            commitNowPlayingFromPull(underEl);
          } else {
            var p2EndEl = $('phone-p2');
            if (p2EndEl) {
              p2EndEl.classList.remove('is-p2-dragging');
              p2EndEl.style.transform = '';
              if (isReducedMotion()) {
                p2EndEl.classList.remove('is-p2-peeking');
                if (underEl && curPhoneId !== 'p2') underEl.classList.remove('is-under-p2', 'is-p2-open');
              } else {
                if (p2CloseTimer) clearTimeout(p2CloseTimer);
                p2CloseTimer = setTimeout(function () {
                  p2CloseTimer = null;
                  if (curPhoneId === 'p2') return;
                  var pe = $('phone-p2');
                  if (pe) pe.classList.remove('is-p2-peeking');
                  if (overlayEl) {
                    overlayEl.querySelectorAll('.phone.is-under-p2').forEach(function (ph) {
                      ph.classList.remove('is-under-p2', 'is-p2-open');
                    });
                  }
                }, 330);
              }
            }
          }
        }
      };
      p1MiniBarEl.addEventListener('touchend', endMiniSwipe, { passive: true });
      p1MiniBarEl.addEventListener('touchcancel', endMiniSwipe, { passive: true });

      var mdActive = false;
      var mdDragging = false;
      var mdStartX = 0;
      var mdStartY = 0;
      var mdStartTs = 0;
      var mdPrevY = 0;
      var mdPrevTs = 0;
      var mdLastY = 0;
      var mdLastTs = 0;
      var mdDownY = 0;
      var onMiniMouseMove = function (e) {
        if (!mdActive) return;
        var dx = e.clientX - mdStartX;
        var dy = e.clientY - mdStartY;
        if (!mdDragging) {
          if (dy > 10 && Math.abs(dy) > Math.abs(dx) * 1.15 && curIdx >= 0 && curPhoneId !== 'p2' && !hasOpenSheet()) {
            mdDragging = true;
            p1MiniBarEl.classList.remove('is-entering');
            p1MiniBarEl.classList.add('is-swiping');
          } else {
            return;
          }
        }
        var now = Date.now();
        if (now - mdLastTs >= 12) {
          mdPrevY = mdLastY;
          mdPrevTs = mdLastTs;
          mdLastY = e.clientY;
          mdLastTs = now;
        }
        mdDownY = Math.max(0, dy);
        var dropPx = Math.min(82, mdDownY * 0.90);
        var dropScale = Math.max(0.92, 1 - (mdDownY / 520));
        var dropOpacity = Math.max(0.18, 1 - (mdDownY / 88));
        p1MiniBarEl.style.transform = 'translate3d(-50%, ' + dropPx.toFixed(1) + 'px, 0) scale(' + dropScale.toFixed(3) + ')';
        p1MiniBarEl.style.opacity = dropOpacity.toFixed(2);
      };
      var onMiniMouseUp = function (e) {
        if (!mdActive) return;
        var wasDragging = mdDragging;
        var endNow = Date.now();
        var endY = (e && typeof e.clientY === 'number') ? e.clientY : mdLastY;
        var finalDownY = Math.max(mdDownY, endY - mdStartY);
        var instVel = (endY - mdPrevY) / Math.max(1, endNow - mdPrevTs);
        var avgVel = (endY - mdStartY) / Math.max(1, endNow - mdStartTs);
        var downVel = Math.max(instVel, avgVel);
        mdActive = false;
        mdDragging = false;
        mdDownY = 0;
        window.removeEventListener('mousemove', onMiniMouseMove);
        window.removeEventListener('mouseup', onMiniMouseUp);
        if (!wasDragging) return;
        miniSwipeSuppressClickUntil = Date.now() + 340;
        if (finalDownY >= 30 || (finalDownY >= 18 && downVel >= 0.30)) {
          runMiniDismiss();
        } else {
          p1MiniBarEl.classList.remove('is-swiping');
          p1MiniBarEl.style.transform = '';
          p1MiniBarEl.style.opacity = '';
        }
      };
      p1MiniBarEl.addEventListener('mousedown', function (e) {
        if (e.button !== 0) return;
        if (e.target.closest && e.target.closest('#btnP1MiniPlay')) return;
        if (p1MiniBarEl.classList.contains('is-dismissing')) return;
        var now = Date.now();
        mdActive = true;
        mdDragging = false;
        mdStartX = e.clientX;
        mdStartY = e.clientY;
        mdStartTs = now;
        mdPrevY = e.clientY;
        mdLastY = e.clientY;
        mdPrevTs = now;
        mdLastTs = now;
        mdDownY = 0;
        window.addEventListener('mousemove', onMiniMouseMove);
        window.addEventListener('mouseup', onMiniMouseUp);
      });
    }
    var p1Scroller = overlayEl.querySelector('#phone-p1 .p1-scroll');
    if (p1Scroller) {
      p1Scroller.addEventListener('scroll', function () {
        updateP1TopScrim();
        kickMgGl(100);
      }, { passive: true });
    }
    var p1ChipRow = overlayEl.querySelector('#phone-p1 .chip-row');
    if (p1ChipRow) {
      p1ChipRow.addEventListener('scroll', function () {
        kickMgGl(100);
      }, { passive: true });
    }
    var p1PlRail = $('p1PlaylistsRail');
    if (p1PlRail) {
      p1PlRail.addEventListener('scroll', function () {
        kickMgGl(100);
      }, { passive: true });
    }
    overlayEl.addEventListener('pointerdown', function (ev) {
      if (syncRoom && syncRoom.code && (!roomBufPlaying || !roomAudioCtx || roomAudioCtx.state !== 'running')) unlockRoomAudioCtx();
      if (controlTheme !== 'materialglass') return;
      var pid = mgPressIdForTarget(ev.target);
      if (!pid) return;
      mgGetPress(pid);
      mgPressed[pid] = true;
      mgPendingRel[pid] = false;
      kickMgGl(500);
    }, true);
    var releaseAllMgPress = function () {
      var keys = Object.keys(mgPressed);
      var changed = false;
      for (var i = 0; i < keys.length; i++) {
        if (mgPressed[keys[i]]) {
          mgPressed[keys[i]] = false;
          mgPendingRel[keys[i]] = true;
          changed = true;
        }
      }
      if (changed) kickMgGl(520);
    };
    overlayEl.addEventListener('pointerup', releaseAllMgPress, true);
    overlayEl.addEventListener('pointercancel', releaseAllMgPress, true);
    overlayEl.addEventListener('pointerleave', releaseAllMgPress, false);
    var p3ScrollerEl = overlayEl.querySelector('#phone-p3 .p3-scroll');
    if (p3ScrollerEl) {
      p3ScrollerEl.addEventListener('scroll', function () {
        updateP1TopScrim();
        kickMgGl(100);
        if (p3RenderLimit < p3CachedItems.length) {
          var threshold = p3ScrollerEl.scrollHeight * 0.72;
          if (p3ScrollerEl.scrollTop + p3ScrollerEl.clientHeight >= threshold) {
            appendNextP3Batch();
          }
        }
      }, { passive: true });
    }
    var p4ScrollerEl = overlayEl.querySelector('#phone-settings .p3-scroll');
    if (p4ScrollerEl) {
      p4ScrollerEl.addEventListener('scroll', function () {
        updateP1TopScrim();
        kickMgGl(100);
      }, { passive: true });
    }
    var dockSearchScroller = overlayEl.querySelector('#mpSearchResultsPanel .mp-search-res-scroll');
    if (dockSearchScroller) {
      dockSearchScroller.addEventListener('scroll', function () {
        if (dockSearchRenderLimit < dockSearchHits.length &&
            dockSearchScroller.scrollTop + dockSearchScroller.clientHeight >= dockSearchScroller.scrollHeight * 0.72) {
          appendNextSearchBatch('dockSearch');
        }
      }, { passive: true });
    }
    var overlaySearchScroller = overlayEl.querySelector('#msSearchOverlay .ms-search-results');
    if (overlaySearchScroller) {
      overlaySearchScroller.addEventListener('scroll', function () {
        if (overlaySearchRenderLimit < overlaySearchHits.length &&
            overlaySearchScroller.scrollTop + overlaySearchScroller.clientHeight >= overlaySearchScroller.scrollHeight * 0.72) {
          appendNextSearchBatch('overlaySearch');
        }
      }, { passive: true });
    }
    bindMediaSessionHandlers();
    window.addEventListener('resize', function () {
      syncDockPill();
      kickMgGl(180);
      if (isOverlayOpen && curPhoneId === 'p2') scheduleP2TitleMarquee(false);
    });
    if (IS_IOS_SAFARI) {
      window.addEventListener('pagehide', function () {
        if (syncRoom && syncRoom.code) {
          syncReportedAsleep = true;
          sendSyncMsg({ type: 'device_state', asleep: true });
        }
      });
    }
    var clearWakeCheckTimers = function () {
      while (syncWakeCheckTimers.length) {
        clearTimeout(syncWakeCheckTimers.pop());
      }
    };
    var handleWakeFromSleep = function () {
      var nowWake = Date.now();
      if (nowWake - syncWakeGuardTs < 350) return;
      syncWakeGuardTs = nowWake;
      clearWakeCheckTimers();
      if (audioCtx && audioCtx.state === 'suspended' && isPlaying && audioEl && !audioEl.paused) {
        audioCtx.resume().catch(function () {});
      }
      var jumped = detectClockSleepJump(false);
      var alreadyPlayingHealthy = Boolean(
        syncRoom && syncRoom.code
        && !jumped
        && !syncReportedAsleep
        && !roomAudioWasInterrupted
        && !syncAutoplayBlocked
        && syncRoom.is_playing
        && !syncRoom.awaiting_ready
        && roomBufActive
        && roomBufPlaying
        && !roomBufScheduled
        && roomAudioCtx
        && roomAudioCtx.state === 'running'
        && curIdx >= 0 && TRACKS[curIdx] && syncRoom.track && TRACKS[curIdx].path === syncRoom.track.path
      );
      if (IS_IOS_SAFARI && !alreadyPlayingHealthy && (jumped || roomAudioWasInterrupted || (roomAudioCtx && roomAudioCtx.state !== 'running'))) {
        roomAudioNeedsRecreate = true;
      }
      if (syncRoom && syncRoom.code) {
        var wsAlive = ensureFreshSyncWs(false);
        if (alreadyPlayingHealthy && wsAlive) {
          burstSyncClockPings(false);
          syncWakeCheckTimers.push(setTimeout(function () {
            if (!syncRoom || !syncRoom.code || !syncRoom.is_playing || syncRoom.awaiting_ready) return;
            if (!roomBufActive || !roomBufPlaying || roomBufScheduled) return;
            var gDrift = Math.abs((liveRoomCanonicalPosSecAt(estServerNowSec()) + getDeviceOffsetSec()) - getRoomBufCurrentPos());
            if (gDrift > 0.045) {
              var gTr = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
              var gBuf = gTr ? getCachedRoomBuffer(gTr.path) : null;
              if (gBuf) scheduleRoomBufAt(gBuf, 0, 0);
            }
          }, 900));
          return;
        }
        syncWakeRecalUntilMs = Date.now() + 3200;
        if (wsAlive) {
          if (syncReportedAsleep) {
            syncReportedAsleep = false;
            sendSyncMsg({ type: 'device_state', asleep: false }, true);
          } else {
            sendSyncMsg({ type: 'room_resync' }, true);
          }
          [0, 120, 260, 440, 680].forEach(function (d) {
            syncWakeCheckTimers.push(setTimeout(function () {
              sendSyncMsg({ type: 'ping', t0: monoNowMs() });
            }, d));
          });
        }
        if (roomAudioCtx && roomAudioCtx.state !== 'running' && syncRoom.is_playing) {
          try {
            var vp = roomAudioCtx.resume();
            if (vp && typeof vp.then === 'function') {
              vp.then(function () {
                if (IS_ANDROID_HOST && syncRoom && syncRoom.code && syncRoom.is_playing && !syncRoom.awaiting_ready && !roomBufPlaying) {
                  var rTr = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
                  var rBuf = rTr ? getCachedRoomBuffer(rTr.path) : null;
                  if (rBuf) scheduleRoomBufAt(rBuf, 0, 0);
                }
              }).catch(function () {});
            } else if (vp && typeof vp.catch === 'function') {
              vp.catch(function () {});
            }
          } catch (_) {}
        }
        if (IS_ANDROID_HOST && syncRoom.is_playing && !syncRoom.awaiting_ready) {
          startAndroidRoomMediaAnchor();
        }
        [950, 2200].forEach(function (delayMs) {
          syncWakeCheckTimers.push(setTimeout(function () {
            if (!syncRoom || !syncRoom.code || !syncRoom.is_playing || syncRoom.awaiting_ready) return;
            if (!roomBufActive || roomBufScheduled) return;
            var drift = Math.abs((liveRoomCanonicalPosSecAt(estServerNowSec()) + getDeviceOffsetSec()) - getRoomBufCurrentPos());
            if ((IS_ANDROID_HOST && !roomBufPlaying) || (roomBufPlaying && drift > 0.025)) {
              var vTr = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx] : null;
              var vBuf = vTr ? getCachedRoomBuffer(vTr.path) : null;
              if (vBuf) scheduleRoomBufAt(vBuf, 0, 0);
            }
          }, delayMs));
        });
      } else {
        if (remoteDeviceId === 'phone' && curIdx >= 0 && TRACKS[curIdx] && TRACKS[curIdx].source === 'phone' && audioEl && audioEl.error && isPlaying) {
          setPlaying(true);
        }
        if (isOverlayOpen || remoteDeviceId !== 'phone') {
          ensureFreshSyncWs(false);
        }
      }
    };
    window.addEventListener('pageshow', function () {
      if (!document.hidden) handleWakeFromSleep();
    });
    document.addEventListener('visibilitychange', function () {
      if (isOverlayOpen) {
        syncMusicAmbientActive();
        if (!document.hidden) {
          kickMgGl(180);
          kickMgWaveLoop(true);
          if (!isScanning && !isScanCacheFresh()) {
            rescanLibrary(false);
          }
        } else {
          stopMgWaveLoop();
          if (mgGlRafId) { cancelAnimationFrame(mgGlRafId); mgGlRafId = 0; }
        }
      }
      if (document.hidden) {
        if (IS_IOS_SAFARI && syncRoom && syncRoom.code) {
          syncReportedAsleep = true;
          sendSyncMsg({ type: 'device_state', asleep: true });
        }
        return;
      }
      handleWakeFromSleep();
    });
    window.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && isOverlayOpen) {
        e.preventDefault();
        e.stopPropagation();
        handleMusicPlayerBack();
      }
    }, true);

    if (typeof MutationObserver !== 'undefined') {
      themeObserver = new MutationObserver(function () {
        if (isOverlayOpen) syncThemeFromHost();
      });
      themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    }
  }

  function ensureInit() {
    overlayEl = $('musicPlayerOverlay');
    if (!overlayEl) return false;
    if (!initialized) {
      initialized = true;
      loadControlTheme();
      if (!IS_ANDROID_HOST) {
        overlayEl.classList.add('is-server-only');
        sourceTab = 'server';
      }
      currentTheme = readHostTheme();
      var initBgPrefs = readHostAmbientPrefs();
      currentBgTheme = initBgPrefs.theme;
      currentBgOpacity = initBgPrefs.opacity;
      loadUserPrefs();
      syncProfileFromHost();
      bindAudioOutputWatcherOnce();
      refreshAudioOutputInfo(false);
      applyControlTheme(controlTheme, false);
      applySeekbarStyle(seekbarStyle, false);
      syncAudioPrefsUi();
      renderLists();
      syncNowPlaying();
      bindEventsOnce();
      mountAmbientIfNeeded();
      syncDockPill();
      if ($('profileThemeBadge')) $('profileThemeBadge').textContent = currentTheme === 'dark' ? 'Dark' : 'Light';
      if ($('profileBgBadge')) $('profileBgBadge').textContent = BG_LABELS[currentBgTheme] || currentBgTheme;
      if ($('profileBgSelect')) $('profileBgSelect').value = currentBgTheme;
    }
    return true;
  }

  var directFolderHydrateSeq = 0;

  function ensureTrackFromFolderItem(it, src, folderCoverUrl, indexByKey) {
    var p = normalizeTrackPath(src === 'phone' ? (it.path || '') : (it.relative_path || it.path || ''), src);
    if (!p) return -1;
    var key = src + ':' + p;
    if (indexByKey[key] !== undefined) {
      var existingIdx = indexByKey[key];
      if (TRACKS[existingIdx] && !TRACKS[existingIdx].coverUrl && folderCoverUrl) {
        TRACKS[existingIdx].coverUrl = folderCoverUrl;
      }
      return existingIdx;
    }
    var parts = p.split('/').filter(Boolean);
    var folder = parts.length > 1 ? parts[parts.length - 2] : (src === 'phone' ? 'Phone Music' : 'Server Music');
    var parsed = parseTrackName(it.name || parts[parts.length - 1] || '', folder, src);
    var streamUrl = src === 'phone'
      ? buildStreamUrlForTrack('phone', p)
      : buildServerStreamUrl(p, '');
    var mtimeVal = Number(it.mtime || it.modified || it.mtime_ms || 0);
    TRACKS.push({
      key: key,
      title: parsed.title,
      artist: parsed.artist,
      metaArtist: parsed.metaArtist,
      format: parsed.format,
      folder: folder,
      parentDir: getParentDir(p),
      path: p,
      size: Number(it.size) || 0,
      mtime: mtimeVal,
      source: src,
      streamUrl: streamUrl,
      coverUrl: folderCoverUrl || buildTrackCoverUrl(src, p, mtimeVal, ''),
      coverPath: '',
      duration: 0,
      trackNo: 0,
      discNo: 0,
      liked: Boolean(likedSet[key]),
      downloaded: src === 'phone',
      lyrics: []
    });
    var newIdx = TRACKS.length - 1;
    indexByKey[key] = newIdx;
    return newIdx;
  }

  async function hydrateDirectFolderQueueAsync(src, parentDir, ctxId) {
    var seq = ++directFolderHydrateSeq;
    var rawItems = null;
    if (src === 'server') {
      if (typeof authFetch !== 'function' || typeof backendOrigin === 'undefined' || !backendOrigin) return;
      try {
        var res = await authFetch(backendOrigin + '/api/v1/storage/browse-files?path=' + encodeURIComponent(parentDir || ''));
        if (!res || !res.ok) return;
        var data = await res.json().catch(function () { return null; });
        rawItems = (data && Array.isArray(data.items)) ? data.items : [];
      } catch (_) {
        return;
      }
    } else if (src === 'phone') {
      var lf = (window.MyServerAndroidBridge && window.MyServerAndroidBridge.localFiles) || null;
      if (!lf) return;
      try {
        var phRes = typeof lf.listDirAsync === 'function'
          ? await lf.listDirAsync(parentDir || '', false)
          : (typeof lf.listDir === 'function' ? lf.listDir(parentDir || '', false) : null);
        if (phRes && phRes.ok !== false && Array.isArray(phRes.items)) rawItems = phRes.items;
      } catch (_) {
        return;
      }
    }
    if (seq !== directFolderHydrateSeq || !Array.isArray(rawItems) || !rawItems.length) return;
    if (!activeQueueContext || activeQueueContext.id !== ctxId) return;

    var folderCoverUrl = '';
    for (var c = 0; c < rawItems.length; c++) {
      var cit = rawItems[c];
      if (!cit || cit.is_dir || !isCoverImageName(cit.name)) continue;
      var cp = normalizeTrackPath(src === 'phone' ? (cit.path || '') : (cit.relative_path || cit.path || ''), src);
      if (!cp || getParentDir(cp) !== parentDir) continue;
      folderCoverUrl = src === 'phone'
        ? ('/_local_media?path=' + encodeURIComponent(cp))
        : (typeof withAuthToken === 'function' && getDirectServerOrigin()
          ? withAuthToken(getDirectServerOrigin() + '/api/v1/storage/thumbnail?path=' + encodeURIComponent(cp) + '&size=256&v=4')
          : '');
      if (folderCoverUrl) break;
    }

    var audioItems = rawItems.filter(function (it) {
      if (!it || it.is_dir || !isAudioFile(it.name)) return false;
      var p = normalizeTrackPath(src === 'phone' ? (it.path || '') : (it.relative_path || it.path || ''), src);
      return Boolean(p && getParentDir(p) === parentDir);
    });
    if (!audioItems.length) return;

    var indexByKey = Object.create(null);
    for (var ti = 0; ti < TRACKS.length; ti++) {
      if (TRACKS[ti] && TRACKS[ti].key) indexByKey[TRACKS[ti].key] = ti;
    }
    var siblingIndices = [];
    var seen = Object.create(null);
    for (var ai = 0; ai < audioItems.length; ai++) {
      var idx = ensureTrackFromFolderItem(audioItems[ai], src, folderCoverUrl, indexByKey);
      if (idx >= 0 && !seen[idx]) {
        seen[idx] = true;
        siblingIndices.push(idx);
      }
    }
    if (!siblingIndices.length) return;
    if (siblingIndices.some(function (i) { return TRACKS[i] && TRACKS[i].trackNo > 0; })) {
      siblingIndices.sort(function (a, b) { return compareTrackEntriesByMeta(TRACKS[a], TRACKS[b]); });
    } else {
      siblingIndices.sort(function (a, b) {
        return String((TRACKS[a] && TRACKS[a].path) || '').localeCompare(String((TRACKS[b] && TRACKS[b].path) || ''), undefined, { numeric: true, sensitivity: 'base' });
      });
    }
    if (!activeQueueContext || activeQueueContext.id !== ctxId) return;

    originalQueueOrder = filterValidTrackIndices(siblingIndices);
    if (isShuffle) {
      var existing = filterValidTrackIndices(queueOrder);
      var exSeen = Object.create(null);
      existing.forEach(function (i) { exSeen[i] = true; });
      var extras = originalQueueOrder.filter(function (i) { return !exSeen[i]; });
      fisherYatesShuffle(extras);
      queueOrder = existing.concat(extras);
    } else {
      queueOrder = originalQueueOrder.slice();
    }
    var qSheet = $('msQueueSheet');
    if (qSheet && !qSheet.hidden) renderQueueSheet({ preserveScroll: true });
    syncNowPlaying();
    hydrateTrackTagsInBackground(siblingIndices.map(function (i) { return TRACKS[i]; }).filter(Boolean));
  }

  function openFromFolder(clickedItem, folderItems, source) {
    if (!clickedItem || !ensureInit()) return;
    loadUserPrefs();
    syncProfileFromHost();
    var src = (source === 'phone' || clickedItem.is_local) ? 'phone' : 'server';
    var clickedPath = normalizeTrackPath(src === 'phone'
      ? (clickedItem.path || '')
      : (clickedItem.relative_path || clickedItem.path || ''), src);
    if (!clickedPath) return;
    var clickedParent = getParentDir(clickedPath);
    var rawList = (Array.isArray(folderItems) && folderItems.length) ? folderItems : [clickedItem];

    var folderCoverUrl = '';
    for (var c = 0; c < rawList.length; c++) {
      var cit = rawList[c];
      if (!cit || cit.is_dir || !isCoverImageName(cit.name)) continue;
      var cPath = normalizeTrackPath(src === 'phone' ? (cit.path || '') : (cit.relative_path || cit.path || ''), src);
      if (!cPath) continue;
      if (getParentDir(cPath) !== clickedParent) continue;
      folderCoverUrl = src === 'phone'
        ? ('/_local_media?path=' + encodeURIComponent(cPath))
        : (typeof withAuthToken === 'function' && getDirectServerOrigin()
          ? withAuthToken(getDirectServerOrigin() + '/api/v1/storage/thumbnail?path=' + encodeURIComponent(cPath) + '&size=256&v=4')
          : '');
      if (folderCoverUrl) break;
    }

    var audioItems = rawList.filter(function (it) {
      if (!it || it.is_dir || !isAudioFile(it.name)) return false;
      var p = normalizeTrackPath(src === 'phone' ? (it.path || '') : (it.relative_path || it.path || ''), src);
      if (!p) return false;
      return getParentDir(p) === clickedParent;
    });
    var hasClicked = audioItems.some(function (it) {
      var p = normalizeTrackPath(src === 'phone' ? (it.path || '') : (it.relative_path || it.path || ''), src);
      return p === clickedPath;
    });
    if (!hasClicked) audioItems.unshift(clickedItem);

    var indexByKey = Object.create(null);
    for (var ti = 0; ti < TRACKS.length; ti++) {
      if (TRACKS[ti] && TRACKS[ti].key) indexByKey[TRACKS[ti].key] = ti;
    }

    var folderIndices = [];
    var seenIdx = Object.create(null);
    var targetIdx = -1;
    audioItems.forEach(function (it) {
      var p = normalizeTrackPath(src === 'phone' ? (it.path || '') : (it.relative_path || it.path || ''), src);
      var idx = ensureTrackFromFolderItem(it, src, folderCoverUrl, indexByKey);
      if (idx < 0 || seenIdx[idx]) return;
      seenIdx[idx] = true;
      folderIndices.push(idx);
      if (p === clickedPath) targetIdx = idx;
    });

    if (folderIndices.length <= 1) {
      for (var si = 0; si < TRACKS.length; si++) {
        var sTr = TRACKS[si];
        if (!sTr || sTr.source !== src || seenIdx[si]) continue;
        if (getParentDir(sTr.path) === clickedParent) {
          seenIdx[si] = true;
          folderIndices.push(si);
        }
      }
      if (folderIndices.length > 1) {
        if (folderIndices.some(function (i) { return TRACKS[i] && TRACKS[i].trackNo > 0; })) {
          folderIndices.sort(function (a, b) { return compareTrackEntriesByMeta(TRACKS[a], TRACKS[b]); });
        } else {
          folderIndices.sort(function (a, b) {
            return String((TRACKS[a] && TRACKS[a].path) || '').localeCompare(String((TRACKS[b] && TRACKS[b].path) || ''), undefined, { numeric: true, sensitivity: 'base' });
          });
        }
      }
    }

    if (targetIdx < 0 && folderIndices.length) targetIdx = folderIndices[0];
    if (targetIdx < 0) return;

    if (closeOverlayTimer) {
      clearTimeout(closeOverlayTimer);
      closeOverlayTimer = null;
    }
    if (closeReturnAnimTimer) {
      clearTimeout(closeReturnAnimTimer);
      closeReturnAnimTimer = null;
    }
    if (mpEnterOverlayTimer) {
      clearTimeout(mpEnterOverlayTimer);
      mpEnterOverlayTimer = null;
    }
    if (mpEnterNetTimer) {
      clearTimeout(mpEnterNetTimer);
      mpEnterNetTimer = null;
    }
    isOverlayClosing = false;
    overlayEl.classList.remove('is-closing', 'is-entering-overlay');
    overlayEl.querySelectorAll('.phone').forEach(function (ph) {
      ph.classList.remove('is-exiting', 'is-under-p2', 'is-p2-open');
      if (ph.id !== 'phone-p2') ph.classList.remove('is-focused');
    });
    overlayEl.querySelectorAll('.is-morphing-out, .is-pop-out').forEach(function (el) { el.classList.remove('is-morphing-out', 'is-pop-out'); });
    overlayEl.querySelectorAll('.mp-icon-swap-out').forEach(function (el) { el.classList.remove('mp-icon-swap-out'); });
    if (typeof window.v3AnimateEnterOverlay === 'function') {
      try { window.v3AnimateEnterOverlay(); } catch (_) {}
    }
    launchedFromFileManager = true;
    var folderCtx = {
      type: 'file-folder',
      id: 'file-folder:' + src + '::' + clickedParent,
      title: (TRACKS[targetIdx] && TRACKS[targetIdx].folder) ? TRACKS[targetIdx].folder : 'Folder',
      curatedId: ''
    };
    setPlaybackContext(folderIndices, folderCtx, { anchorIdx: targetIdx });
    sourceTab = src;
    syncAccountMusicLibrary(false);
    isOverlayOpen = true;
    overlayEl.hidden = false;
    overlayEl.classList.add('is-open', 'is-direct-np');
    document.documentElement.classList.add('is-music-player-open');
    clearOverlaySettled();
    if (!lyricsConfig.loaded) loadLyricsConfig();
    mountAmbientIfNeeded();
    syncHostDashboardPolling();
    syncHostAmbientPause();
    syncMusicAmbientActive();
    syncSharedShell();
    syncThemeFromHost();
    if (typeof window.syncOverlayScrollLock === 'function') window.syncOverlayScrollLock();
    if (typeof window.pushSpaOverlayState === 'function') window.pushSpaOverlayState('overlay:music-player');

    curIdx = -1;
    selectTrack(targetIdx, { keepFolderQueue: true, skipFocus: true });
    openNowPlayingSheet();
    if (rawList.length <= 1) {
      hydrateDirectFolderQueueAsync(src, clickedParent, folderCtx.id);
    }
  }

  function openMusicPlayer() {
    if (!ensureInit()) return;
    if (closeOverlayTimer) {
      clearTimeout(closeOverlayTimer);
      closeOverlayTimer = null;
    }
    if (closeReturnAnimTimer) {
      clearTimeout(closeReturnAnimTimer);
      closeReturnAnimTimer = null;
    }
    if (mpEnterOverlayTimer) {
      clearTimeout(mpEnterOverlayTimer);
      mpEnterOverlayTimer = null;
    }
    if (mpEnterNetTimer) {
      clearTimeout(mpEnterNetTimer);
      mpEnterNetTimer = null;
    }
    isOverlayClosing = false;
    overlayEl.classList.remove('is-closing', 'is-entering-overlay');
    overlayEl.querySelectorAll('.phone.is-exiting').forEach(function (ph) { ph.classList.remove('is-exiting'); });
    overlayEl.querySelectorAll('.is-morphing-out, .is-pop-out').forEach(function (el) { el.classList.remove('is-morphing-out', 'is-pop-out'); });
    overlayEl.querySelectorAll('.mp-icon-swap-out').forEach(function (el) { el.classList.remove('mp-icon-swap-out'); });
    if (typeof window.v3AnimateEnterOverlay === 'function') {
      try { window.v3AnimateEnterOverlay(); } catch (_) {}
    }
    if (p2OpenRafId) {
      cancelAnimationFrame(p2OpenRafId);
      p2OpenRafId = 0;
    }
    if (p2CloseTimer) {
      clearTimeout(p2CloseTimer);
      p2CloseTimer = null;
    }
    launchedFromFileManager = false;
    overlayEl.classList.remove('is-direct-np');
    isOverlayOpen = true;
    loadUserPrefs();
    syncProfileFromHost();
    syncAmbientPrefsFromHost(false);
    overlayEl.hidden = false;
    overlayEl.classList.add('is-open');
    document.documentElement.classList.add('is-music-player-open');
    curPhoneId = 'p1';
    overlayEl.querySelectorAll('.phone').forEach(function (ph) {
      ph.classList.remove('is-under-p2', 'is-p2-open', 'is-p2-dragging', 'is-p2-peeking', 'is-exiting');
      if (ph.id === 'phone-p2') {
        ph.style.transform = '';
        ph.classList.remove('is-focused');
      } else {
        ph.classList.toggle('is-focused', ph.id === 'phone-p1');
      }
    });
    setDockActive(0);
    syncSharedShell();
    syncThemeFromHost();
    mountAmbientIfNeeded();
    syncHostDashboardPolling();
    syncHostAmbientPause();
    syncMusicAmbientActive();
    scheduleOverlaySettled();
    syncDockPill();
    updateP1TopScrim();
    syncNativeBarsForMusic();
    kickMgGl(460);
    if (mpEnterNetTimer) {
      clearTimeout(mpEnterNetTimer);
      mpEnterNetTimer = null;
    }
    mpEnterNetTimer = setTimeout(function () {
      mpEnterNetTimer = null;
      if (!isOverlayOpen || isOverlayClosing) return;
      syncAccountMusicLibrary(false);
      connectMusicSyncWs();
    }, isReducedMotion() ? 0 : 280);
    if (!isReducedMotion()) {
      overlayEl.classList.add('is-entering-overlay');
      mpEnterOverlayTimer = setTimeout(function () {
        mpEnterOverlayTimer = null;
        if (overlayEl) overlayEl.classList.remove('is-entering-overlay');
      }, 220);
      overlayEl.querySelectorAll('#p1Dock .dock-item > svg, #btnP1DockSearch svg').forEach(function (ic) {
        ic.classList.remove('mp-dock-icon-morph-out');
      });
      triggerScreenStagger('p1', true, true);
      animateMpDockPill('in');
      animateMpTopbarBtns('in');
    }
    if (typeof window.syncOverlayScrollLock === 'function') window.syncOverlayScrollLock();
    if (typeof window.pushSpaOverlayState === 'function') window.pushSpaOverlayState('overlay:music-player');
    if (!TRACKS.length) {
      var cached = loadTrackCache();
      if (cached.length) {
        TRACKS = cached;
        queueOrder = TRACKS.map(function (_, i) { return i; });
        originalQueueOrder = queueOrder.slice();
        if (isShuffle && queueOrder.length > 1) applyShuffleToQueueOrder(curIdx);
        var lp = loadLastPlayed();
        if (lp && lp.key) {
          var rIdx = TRACKS.findIndex(function (t) { return t.key === lp.key; });
          if (rIdx >= 0) {
            curIdx = rIdx;
            curTime = lp.time;
            pendingResumeSeek = lp.time;
          }
        }
        renderLists();
        syncNowPlaying();
        hydrateTrackTagsInBackground(TRACKS);
      }
    }
    if (!idbCacheLoaded) {
      idbCacheLoaded = true;
      loadTrackCacheIdbAsync().then(function (idbData) {
        if (idbData && idbData.tracks && idbData.tracks.length && idbData.tracks.length >= TRACKS.length) {
          var prevKeyIdb = (curIdx >= 0 && TRACKS[curIdx]) ? TRACKS[curIdx].key : '';
          var prevQueueKeysIdb = queueOrder.map(function (i) { return (TRACKS[i] && TRACKS[i].key) ? TRACKS[i].key : ''; }).filter(Boolean);
          var prevOrigKeysIdb = originalQueueOrder.map(function (i) { return (TRACKS[i] && TRACKS[i].key) ? TRACKS[i].key : ''; }).filter(Boolean);
          var prevFolderKeysIdb = folderPlaybackQueue ? folderPlaybackQueue.map(function (i) { return (TRACKS[i] && TRACKS[i].key) ? TRACKS[i].key : ''; }).filter(Boolean) : null;
          scanCachedAt = idbData.cachedAt;
          scanCacheFolderSig = idbData.folderSig;
          TRACKS = idbData.tracks;
          if (activeQueueContext && prevQueueKeysIdb.length) {
            var remappedIdbQueue = remapTrackIndicesByKeys(prevQueueKeysIdb);
            var remappedIdbOrig = remapTrackIndicesByKeys(prevOrigKeysIdb);
            if (remappedIdbQueue.length) {
              queueOrder = remappedIdbQueue;
              originalQueueOrder = remappedIdbOrig.length ? remappedIdbOrig : remappedIdbQueue.slice();
            } else {
              queueOrder = TRACKS.map(function (_, i) { return i; });
              originalQueueOrder = queueOrder.slice();
              activeQueueContext = null;
              activeCuratedId = '';
              if (isShuffle && queueOrder.length > 1) applyShuffleToQueueOrder(curIdx);
            }
          } else {
            queueOrder = TRACKS.map(function (_, i) { return i; });
            originalQueueOrder = queueOrder.slice();
            if (isShuffle && queueOrder.length > 1) applyShuffleToQueueOrder(curIdx);
          }
          if (prevFolderKeysIdb !== null) {
            var remappedIdbFolder = remapTrackIndicesByKeys(prevFolderKeysIdb);
            folderPlaybackQueue = remappedIdbFolder.length ? remappedIdbFolder : null;
          }
          curIdx = prevKeyIdb ? TRACKS.findIndex(function (t) { return t.key === prevKeyIdb; }) : -1;
          if (curIdx === -1) {
            var lp2 = loadLastPlayed();
            if (lp2 && lp2.key) {
              var rIdx2 = TRACKS.findIndex(function (t) { return t.key === lp2.key; });
              if (rIdx2 >= 0) {
                curIdx = rIdx2;
                curTime = lp2.time;
                pendingResumeSeek = lp2.time;
              }
            }
          }
          renderLists();
          syncNowPlaying();
          hydrateTrackTagsInBackground(TRACKS);
        }
        if (!hasScannedOnce && !isScanCacheFresh()) {
          rescanLibrary(false);
        } else if (!hasScannedOnce) {
          hasScannedOnce = true;
        }
      }).catch(function () {
        if (!hasScannedOnce && !isScanCacheFresh()) rescanLibrary(false);
      });
    } else if (!isScanning && !isScanCacheFresh()) {
      rescanLibrary(false);
    }
  }

  function stopMusicSession() {
    if (isInListenTogetherRoom()) {
      msToast('Leave room in Listen Together to stop');
      return;
    }
    if (miniDismissTimer) {
      clearTimeout(miniDismissTimer);
      miniDismissTimer = null;
    }
    miniDismissTrackIdx = -1;
    miniDismissTrackKey = '';
    if (preloadNextTimer) {
      clearTimeout(preloadNextTimer);
      preloadNextTimer = null;
    }
    if (preloadAudioEl) {
      try { preloadAudioEl.removeAttribute('src'); preloadAudioEl.load(); } catch (_) {}
      preloadedUrl = '';
    }
    clearServerAudioRetry();
    serverAudioRetryKey = '';
    if (audioEl) {
      try {
        audioEl.pause();
        audioEl.removeAttribute('src');
        audioEl.load();
      } catch (_) {}
    }
    if (syncRoom && syncRoom.code) {
      try { cleanupCalibration(); } catch (_) {}
      try { sendSyncMsg({ type: isRoomHost() ? 'room_end' : 'room_leave' }); } catch (_) {}
      try { exitRoomWebAudioToElement(false); } catch (_) {}
      syncRoom = null;
      lastAppliedOffsetRoomCode = '';
      syncAutoplayBlocked = false;
      syncReportedAsleep = false;
      try { stopSyncLoops(); } catch (_) {}
      try { renderCastSheet(); } catch (_) {}
    } else if (roomBufActive || roomBufPlaying || roomBufLoadingPath || roomBufFetchCtrl) {
      try { exitRoomWebAudioToElement(false); } catch (_) {}
    }
    try { stopAndroidRoomMediaAnchor(); } catch (_) {}
    isPlaying = false;
    scheduleEqCtxIdleSuspend();
    curIdx = -1;
    curTime = 0;
    curDuration = 0;
    pendingResumeSeek = 0;
    lastRenderedP2Key = '';
    notifDismissed = true;
    activeQueueContext = null;
    activeCuratedId = '';
    folderPlaybackQueue = null;
    try { localStorage.removeItem(getStorageKey('last_played')); } catch (_) {}
    setMiniProgressPct(0);
    syncNowPlaying();
    cancelMiniDismiss(true);
    clearP2SwingTransient(false);
    renderLists();
    syncMediaSession();
    syncNativeMusicNotification(true);
    emitMusicState(true);
    msToast('Playback stopped');
  }

  function finalizeCloseMusicPlayer() {
    if (!overlayEl) return;
    if (mpEnterNetTimer) {
      clearTimeout(mpEnterNetTimer);
      mpEnterNetTimer = null;
    }
    resetActiveQueueDrag(false);
    resetP2TitleMarquee();
    if (p2OpenRafId) {
      cancelAnimationFrame(p2OpenRafId);
      p2OpenRafId = 0;
    }
    if (p2CloseTimer) {
      clearTimeout(p2CloseTimer);
      p2CloseTimer = null;
    }
    saveLastPlayed(true);
    cleanupCalibration();
    closeMpDockSearch();
    closeMgRadialMenu();
    closeMsProfilePopover();
    hideAllMsSheets();
    stopMgWaveLoop();
    if (mgGlRafId) {
      cancelAnimationFrame(mgGlRafId);
      mgGlRafId = 0;
    }
    launchedFromFileManager = false;
    isOverlayOpen = false;
    isOverlayClosing = false;
    curPhoneId = 'p1';
    overlayEl.querySelectorAll('.phone').forEach(function (ph) {
      ph.classList.remove('is-under-p2', 'is-p2-open', 'is-p2-dragging', 'is-p2-peeking', 'is-exiting');
      if (ph.id === 'phone-p2') {
        ph.style.transform = '';
        ph.classList.remove('is-focused');
      }
    });
    overlayEl.querySelectorAll('#p1Dock .dock-item > svg, #btnP1DockSearch svg').forEach(function (ic) {
      ic.classList.remove('mp-dock-icon-morph', 'mp-dock-icon-morph-out', 'd-1', 'd-2', 'd-3', 'd-4');
    });
    overlayEl.querySelectorAll('.is-morphing, .is-morphing-out, .is-pop-in, .is-pop-out').forEach(function (el) {
      el.classList.remove('is-morphing', 'is-morphing-out', 'is-pop-in', 'is-pop-out');
      el.style.animationDelay = '';
    });
    if (mpEnterOverlayTimer) {
      clearTimeout(mpEnterOverlayTimer);
      mpEnterOverlayTimer = null;
    }
    if (mpEnterNetTimer) {
      clearTimeout(mpEnterNetTimer);
      mpEnterNetTimer = null;
    }
    if (mpDockPillAnimTimer) {
      clearTimeout(mpDockPillAnimTimer);
      mpDockPillAnimTimer = null;
    }
    if (p1BackMorphTimer) {
      clearTimeout(p1BackMorphTimer);
      p1BackMorphTimer = null;
    }
    mgHeaderMorphStartTs = 0;
    overlayEl.classList.remove('is-open', 'is-direct-np', 'is-closing', 'is-entering-overlay');
    overlayEl.hidden = true;
    document.documentElement.classList.remove('is-music-player-open');
    clearOverlaySettled();
    clearP2UnderSettled();
    syncMusicAmbientActive(true);
    syncHostAmbientPause();
    syncHostDashboardPolling();
    if (!isPlaying) scheduleEqCtxIdleSuspend();
    if (preloadNextTimer) { clearTimeout(preloadNextTimer); preloadNextTimer = null; }
    if (queuePreloadObserver) {
      queuePreloadObserver.disconnect();
      queuePreloadObserver = null;
    }
    if (albumPreloadObserver) {
      albumPreloadObserver.disconnect();
      albumPreloadObserver = null;
    }
    if (preloadAudioEl) {
      try { preloadAudioEl.removeAttribute('src'); preloadAudioEl.load(); } catch (_) {}
      preloadedUrl = '';
    }
    if ((!syncRoom || !syncRoom.code) && (roomBufActive || roomBufPlaying || roomBufLoadingPath || roomBufFetchCtrl)) {
      exitRoomWebAudioToElement(false);
    }
    clearP2SwingTransient(IS_IOS_SAFARI);
    disconnectMusicSyncWsIfIdle();
    if (typeof window.syncOverlayScrollLock === 'function') window.syncOverlayScrollLock();
    try {
      if (typeof window.syncViewerBodyLock === 'function') window.syncViewerBodyLock();
      else if (typeof window.__syncNativeSystemBars === 'function') window.__syncNativeSystemBars();
    } catch (_) {}
  }

  function closeMusicPlayer(immediate) {
    if (!overlayEl) return;
    if (!isOverlayOpen && !isOverlayClosing && overlayEl.hidden) return;
    var isImmediate = immediate === true;
    if (isImmediate || isReducedMotion() || launchedFromFileManager) {
      if (closeOverlayTimer) {
        clearTimeout(closeOverlayTimer);
        closeOverlayTimer = null;
      }
      if (closeReturnAnimTimer) {
        clearTimeout(closeReturnAnimTimer);
        closeReturnAnimTimer = null;
      }
      isOverlayClosing = false;
      overlayEl.classList.remove('is-closing');
      var wasFromFile = launchedFromFileManager;
      finalizeCloseMusicPlayer();
      if (!isImmediate && wasFromFile && typeof window.v3AnimateReturnFromOverlay === 'function') {
        try { window.v3AnimateReturnFromOverlay({ skipDockIcons: false, skipTopbarMorph: false }); } catch (_) {}
      }
      return;
    }
    if (isOverlayClosing) return;
    if (mpEnterNetTimer) {
      clearTimeout(mpEnterNetTimer);
      mpEnterNetTimer = null;
    }
    isOverlayOpen = false;
    isOverlayClosing = true;
    clearP2UnderSettled();
    syncMusicAmbientActive(true);
    closeMpDockSearch();
    closeMgRadialMenu();
    closeMsProfilePopover();
    hideAllMsSheets();
    saveLastPlayed(true);
    try {
      if (typeof window.syncViewerBodyLock === 'function') window.syncViewerBodyLock();
      else if (typeof window.__syncNativeSystemBars === 'function') window.__syncNativeSystemBars();
    } catch (_) {}
    var activePh = $('phone-' + curPhoneId) || $('phone-p1');
    if (activePh) {
      activePh.classList.remove('is-entering', 'is-exiting');
      activePh.classList.add('is-exiting');
    }
    animateMpTopbarBtns('out');
    animateMpDockPill('out');
    animateMpDockIcons('out');
    overlayEl.classList.remove('is-entering-overlay');
    overlayEl.classList.add('is-closing');
    // Reveal #app-frame at the exact moment My-Server stagger-in starts (zero flash, zero forced reflow at frame 0)
    closeReturnAnimTimer = setTimeout(function () {
      closeReturnAnimTimer = null;
      clearOverlaySettled();
      if (typeof window.v3AnimateReturnFromOverlay === 'function') {
        try { window.v3AnimateReturnFromOverlay({ skipDockIcons: true, skipTopbarMorph: false }); } catch (_) {}
      }
    }, 32);
    closeOverlayTimer = setTimeout(function () {
      closeOverlayTimer = null;
      isOverlayClosing = false;
      finalizeCloseMusicPlayer();
      if (typeof window.v3AnimateReturnFromOverlay === 'function') {
        try { window.v3AnimateReturnFromOverlay({ skipViewStagger: true, skipDockIcons: false, skipTopbarMorph: true }); } catch (_) {}
      }
    }, 200);
  }

  function handleMusicPlayerBack() {
    if (!isOverlayOpen) return false;
    if (mgRadialOpen) {
      closeMgRadialMenu();
      return true;
    }
    if (mpDockSearchOpen) {
      closeMpDockSearch();
      return true;
    }
    if (msProfilePopoverOpen) {
      closeMsProfilePopover();
      return true;
    }
    if (msConfirmOpen) {
      closeMsConfirm(false);
      return true;
    }
    if (hasOpenSheet()) {
      closeAllMsSheets();
      return true;
    }
    if (curPhoneId === 'p2') {
      dismissNowPlaying();
      return true;
    }
    if (curPhoneId !== 'p1') {
      focusPhone('p1');
      return true;
    }
    closeMusicPlayer();
    return true;
  }

  function openNowPlayingFromOutside(opts) {
    if (!ensureInit()) return;
    if (curIdx < 0) {
      openMusicPlayer();
      return;
    }
    if (!isOverlayOpen) {
      if (closeOverlayTimer) {
        clearTimeout(closeOverlayTimer);
        closeOverlayTimer = null;
      }
      if (closeReturnAnimTimer) {
        clearTimeout(closeReturnAnimTimer);
        closeReturnAnimTimer = null;
      }
      isOverlayClosing = false;
      overlayEl.classList.remove('is-closing');
      overlayEl.querySelectorAll('.phone').forEach(function (ph) {
        ph.classList.remove('is-exiting', 'is-under-p2', 'is-p2-open');
        if (ph.id !== 'phone-p2') ph.classList.remove('is-focused');
      });
      launchedFromFileManager = true;
      overlayEl.classList.add('is-direct-np');
      var curTr = TRACKS[curIdx];
      if (curTr && (queueOrder.length <= 1 || (opts && opts.folderQueue))) {
        var trSrc = curTr.source === 'phone' ? 'phone' : 'server';
        var trParent = getParentDir(curTr.path);
        var sibs = [curIdx];
        var sibSeen = Object.create(null);
        sibSeen[curIdx] = true;
        for (var si = 0; si < TRACKS.length; si++) {
          var sTr = TRACKS[si];
          if (!sTr || sTr.source !== trSrc || sibSeen[si]) continue;
          if (getParentDir(sTr.path) === trParent) {
            sibSeen[si] = true;
            sibs.push(si);
          }
        }
        if (sibs.some(function (i) { return TRACKS[i] && TRACKS[i].trackNo > 0; })) {
          sibs.sort(function (a, b) { return compareTrackEntriesByMeta(TRACKS[a], TRACKS[b]); });
        } else {
          sibs.sort(function (a, b) {
            return String((TRACKS[a] && TRACKS[a].path) || '').localeCompare(String((TRACKS[b] && TRACKS[b].path) || ''), undefined, { numeric: true, sensitivity: 'base' });
          });
        }
        var folderCtx = {
          type: 'file-folder',
          id: 'file-folder:' + trSrc + '::' + trParent,
          title: curTr.folder || 'Folder',
          curatedId: ''
        };
        setPlaybackContext(sibs, folderCtx, { anchorIdx: curIdx });
        hydrateDirectFolderQueueAsync(trSrc, trParent, folderCtx.id);
      }
      isOverlayOpen = true;
      loadUserPrefs();
      syncProfileFromHost();
      syncAmbientPrefsFromHost(false);
      overlayEl.hidden = false;
      overlayEl.classList.add('is-open');
      document.documentElement.classList.add('is-music-player-open');
      clearOverlaySettled();
      syncSharedShell();
      if (!lyricsConfig.loaded) loadLyricsConfig();
      syncThemeFromHost();
      mountAmbientIfNeeded();
      syncHostDashboardPolling();
      syncHostAmbientPause();
      syncMusicAmbientActive();
      syncDockPill();
      if (typeof window.syncOverlayScrollLock === 'function') window.syncOverlayScrollLock();
      if (typeof window.pushSpaOverlayState === 'function') window.pushSpaOverlayState('overlay:music-player');
    }
    openNowPlayingSheet();
  }

  function resetForAccountSwitch() {
    resettingAccount = true;
    accountSyncSeq++;
    audioMetaRunSeq++;
    if (accountStatePushTimer) {
      clearTimeout(accountStatePushTimer);
      accountStatePushTimer = null;
    }
    pendingAccountStatePatch = null;
    try { stopAmPoll(); } catch (_) {}
    amState = {
      isAdmin: false,
      activeUserId: null,
      isRunning: false,
      maxParallel: 1,
      rule: null,
      users: [],
      allRules: [],
      logs: [],
      pollTimer: null,
      lastKnownMovedAt: 0
    };
    try { stopGmPollTimer(); } catch (_) {}
    gmActiveJobId = '';
    gmActiveJob = null;
    gmReviewItems = [];
    gmExpandedBatchId = '';
    gmBatchItemsCache = Object.create(null);
    gmCoverCandidates = [];
    gmStagedCover = { mode: 'keep', value: '', previewUrl: '' };
    if (sleepTimer) {
      clearInterval(sleepTimer);
      sleepTimer = null;
    }
    sleepMode = 'off';
    sleepRemaining = 0;
    var slValReset = $('msSleepVal');
    if (slValReset) slValReset.textContent = 'Off';
    try { cleanupCalibration(); } catch (_) {}
    try { stopSyncLoops(); } catch (_) {}
    try { exitRoomWebAudioToElement(false); } catch (_) {}
    roomBufCache = [];
    if (syncReconnectTimer) { clearTimeout(syncReconnectTimer); syncReconnectTimer = null; }
    syncReconnectAttempt = 0;
    syncRoom = null;
    syncOwnDevices = [];
    syncSavedRooms = [];
    remoteDeviceId = 'phone';
    lastAppliedOffsetRoomCode = '';
    p2PreblurredBackdropCache = Object.create(null);
    p2PreblurredBackdropKeys = [];
    syncAutoplayBlocked = false;
    syncReportedAsleep = false;
    Object.keys(roomVolSendTimers).forEach(function (k) { clearTimeout(roomVolSendTimers[k]); delete roomVolSendTimers[k]; });
    applyEffectiveRoomGain(false);
    try { disconnectMusicSyncWsIfIdle(); } catch (_) {}
    if (syncWs) {
      try { syncWs.close(); } catch (_) {}
      syncWs = null;
    }
    clearServerAudioRetry();
    serverAudioRetryKey = '';
    if (audioEl) {
      try {
        audioEl.pause();
        audioEl.removeAttribute('src');
        audioEl.load();
      } catch (_) {}
    }
    cancelMiniDismiss(true);
    clearP2SwingTransient(true);
    if (preloadAudioEl) {
      try { preloadAudioEl.removeAttribute('src'); preloadAudioEl.load(); } catch (_) {}
      preloadedUrl = '';
    }
    if (isOverlayOpen || isOverlayClosing) {
      try { closeMusicPlayer(true); } catch (_) {}
    }
    TRACKS = [];
    curIdx = -1;
    curTime = 0;
    curDuration = 0;
    pendingResumeSeek = 0;
    isPlaying = false;
    isScanning = false;
    hasScannedOnce = false;
    idbCacheLoaded = false;
    scanCachedAt = 0;
    scanCacheFolderSig = '';
    queueOrder = [];
    originalQueueOrder = [];
    lastShuffleOrderSig = '';
    folderPlaybackQueue = null;
    activeCuratedId = '';
    activeQueueContext = null;
    albumSheetMeta = null;
    p3AlbumsByKey = Object.create(null);
    albumCachedItems = [];
    lastP1PoolIndices = [];
    lastP3PoolIndices = [];
    playlistTargetIdx = -1;
    detailsTargetIdx = -1;
    editMetaTargetIdx = -1;
    editMetaSaving = false;
    emStagedArtwork = { mode: 'keep', value: '', previewUrl: '' };
    emOnlineCandidates = [];
    p2LyricsMode = false;
    p2StageLastActiveIdx = -1;
    var p2Node = $('phone-p2');
    if (p2Node) p2Node.classList.remove('is-lyrics-mode');
    var p2LyrBtn = $('btnP2ToggleLyrics');
    if (p2LyrBtn) p2LyrBtn.classList.remove('is-active');
    lyricsStateByKey = Object.create(null);
    lyricsInFlightByKey = Object.create(null);
    lyricsLastActiveLineIdx = -1;
    lyricsConfig.loaded = false;
    targetTrackIdx = -1;
    likedSet = Object.create(null);
    msPlaylists = [];
    playCounts = Object.create(null);
    recentlyPlayedMap = Object.create(null);
    serverScanFolders = [];
    phoneScanFolders = [];
    legacyRecoveredForKey = '';
    curatedQuickCache = {
      server: { sig: '', indices: [] },
      phone: { sig: '', indices: [] }
    };
    p3DataRev++;
    p3CacheSig = '';
    eqEnabled = true;
    eqPreset = 'Flat';
    eqBands = [0, 0, 0, 0, 0];
    bassBoost = 0;
    playbackSpeed = 1;
    repeatIdx = 0;
    isShuffle = false;
    qualityIdx = 0;
    replayGainEnabled = true;
    skipSilenceEnabled = false;
    gaplessEnabled = true;
    crossfadeEnabled = false;
    resettingAccount = false;
    if (initialized) {
      syncAudioPrefsUi();
      syncFolderSettingsBadges();
      renderLists();
      syncNowPlaying();
    }
    try { syncNativeMusicNotification(true); } catch (_) {}
    try { emitMusicState(true); } catch (_) {}
  }

  window.MusicPlayerUI = {
    open: openMusicPlayer,
    openNowPlaying: openNowPlayingFromOutside,
    openFromFolder: openFromFolder,
    close: closeMusicPlayer,
    resetForAccountSwitch: resetForAccountSwitch,
    syncAccountLibrary: syncAccountMusicLibrary,
    isOpen: function () { return isOverlayOpen; },
    handleBack: handleMusicPlayerBack,
    syncTheme: syncThemeFromHost,
    onKeyboardInset: onKeyboardInset,
    onNativeMediaAction: handleNativeMediaAction,
    onAudioOutputChanged: handleAudioOutputChanged,
    onMicPermissionResult: handleMicPermissionResult,
    onNativeCalAudioReady: handleNativeCalAudioReady,
    onNativeCalAudioError: handleNativeCalAudioError,
    _calDsp: {
      buildCalibrationChirpTemplates: buildCalibrationChirpTemplates,
      decimateSignal4x: decimateSignal4x,
      prepareCalibrationSignal: prepareCalibrationSignal,
      decodeBase64Pcm16ToFloat32: decodeBase64Pcm16ToFloat32,
      detectChirpArrivalSec: detectChirpArrivalSec,
      combineMultiPassChirpDetections: combineMultiPassChirpDetections,
      computeRelativeCalibrationOffsets: computeRelativeCalibrationOffsets
    },
    _syncDebug: {
      recordSyncPong: recordSyncPong,
      getClockState: function () {
        return {
          ready: syncClockReady,
          offsetMs: syncClockMonoOffsetMs,
          minRttMs: syncMinRttMs,
          sampleCount: syncPingSamples.length,
          recentRttCount: syncRecentRtts.length
        };
      },
      resetClockForTest: function () {
        syncClockReady = false;
        syncClockMonoOffsetMs = 0;
        syncClockOffsetMs = 0;
        syncPingSamples = [];
        syncRecentRtts = [];
        syncMinRttMs = Infinity;
        syncLastGoodPingMonoMs = 0;
        syncClockResetMonoMs = 0;
        syncWakeRecalUntilMs = 0;
        syncLastWallMonoDeltaMs = null;
      },
      getRoomDacCtxNow: getRoomDacCtxNow,
      resetDacLatEma: function () { roomDacLatEma = null; },
      computeWebAudioPllAction: computeWebAudioPllAction
    },
    control: handleNativeMediaAction,
    reconnectSyncWs: function () {
      if (syncWs || syncReconnectTimer) {
        forceReconnectSyncWs();
      }
    },
    getPlaybackState: getPlaybackState,
    rescan: function () { return rescanLibrary(true); }
  };
  window.openMusicPlayer = openMusicPlayer;
  window.closeMusicPlayer = closeMusicPlayer;
})();
