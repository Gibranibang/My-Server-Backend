import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { chromium } = require('playwright');

const BACKEND_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC_ROOT = path.join(BACKEND_ROOT, 'app', 'static');
const TEMPLATE_PATH = path.join(BACKEND_ROOT, 'app', 'templates', 'explorer.html');
const SCREENSHOT_DIR = '/root/.gemini/antigravity/brain/027983a1-7924-4327-ade7-9d0265c03830/scratch/fase2_screenshots';

fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.mjs': 'application/javascript; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.woff2': 'font/woff2',
  '.json': 'application/json; charset=utf-8',
};

const VIEWPORTS = [
  { name: 'mobile-360', width: 360, height: 800, isMobile: true, hasTouch: true, save: false },
  { name: 'mobile-390', width: 390, height: 844, isMobile: true, hasTouch: true, save: true },
  { name: 'mobile-412', width: 412, height: 915, isMobile: true, hasTouch: true, save: false },
  { name: 'tablet-768', width: 768, height: 1024, isMobile: false, hasTouch: true, save: true },
  { name: 'tablet-1024', width: 1024, height: 768, isMobile: false, hasTouch: false, save: true },
  { name: 'desktop-1280', width: 1280, height: 800, isMobile: false, hasTouch: false, save: false },
  { name: 'desktop-1440', width: 1440, height: 900, isMobile: false, hasTouch: false, save: true },
];

const MOCK_TARGETS = [
  {
    device_id: 'pc-studio-01',
    device_name: 'Workstation-Windows-11-Gaming-Rig-With-Super-Long-Hostname-For-Clamp-Test',
    platform: 'windows',
    target_kind: 'pc_host',
    online: true,
    trusted: true,
    require_pin_every_session: false,
  },
  {
    device_id: 'android-pixel-01',
    device_name: 'Android-Foldable-Reference-Phone-With-Very-Long-Label-For-Overflow-Guard',
    platform: 'android',
    target_kind: 'android_host',
    online: true,
    trusted: false,
    require_pin_every_session: true,
    turbo_mode: true,
  },
];

const MOCK_PEERS_SEED = () => ([
  {
    id: 101,
    owner_user_id: 1,
    host_device_id: 'pc-studio-01',
    client_device_id: 'and-long-id-01',
    client_name: 'Very-Long-Trusted-Device-Name-Without-Spaces-To-Verify-Two-Line-Clamp-And-Revoke-Safety',
  },
]);

function parseRgb(str) {
  const m = String(str || '').match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
  if (!m) return null;
  return [Number(m[1]), Number(m[2]), Number(m[3])];
}

function relLuminance([r, g, b]) {
  const norm = [r, g, b].map((v) => {
    const c = v / 255;
    return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
  });
  return 0.2126 * norm[0] + 0.7152 * norm[1] + 0.0722 * norm[2];
}

function contrastRatio(rgbA, rgbB) {
  const l1 = relLuminance(rgbA);
  const l2 = relLuminance(rgbB);
  const hi = Math.max(l1, l2);
  const lo = Math.min(l1, l2);
  return (hi + 0.05) / (lo + 0.05);
}

function assert(cond, msg) {
  if (!cond) throw new Error(`ASSERT FAIL: ${msg}`);
}

function startServer() {
  let peers = MOCK_PEERS_SEED();
  const server = http.createServer((req, res) => {
    const urlObj = new URL(req.url || '/', 'http://127.0.0.1');
    const p = urlObj.pathname;

    if (p === '/' || p === '/index.html') {
      const html = fs.readFileSync(TEMPLATE_PATH, 'utf8');
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end(html);
      return;
    }

    if (p === '/api/v1/screen-stream/reset-mocks') {
      peers = MOCK_PEERS_SEED();
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true }));
      return;
    }

    if (p === '/api/v1/screen-stream/targets') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ targets: MOCK_TARGETS }));
      return;
    }

    if (p === '/api/v1/screen-stream/trusted-peers' && req.method === 'GET') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ peers }));
      return;
    }

    if (p.startsWith('/api/v1/screen-stream/trusted-peers/') && req.method === 'DELETE') {
      const id = Number(p.split('/').pop());
      peers = peers.filter((x) => x.id !== id);
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true, revoked_peer_id: id }));
      return;
    }

    if (p === '/api/v1/screen-stream/guest-pin' || p === '/api/v1/screen-stream/pair-pin') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ pin: 'K7M4P9X2', ttl_sec: 180 }));
      return;
    }

    if (p === '/api/v1/screen-stream/ice-config') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ice_servers: [] }));
      return;
    }

    if (p === '/api/v1/auth/me') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ username: 'tester', role: 'admin', is_admin: true }));
      return;
    }

    if (p === '/api/v1/events/stream') {
      res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' });
      res.write(': ok\n\n');
      return;
    }

    if (p.startsWith('/api/')) {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true, items: [], disks: [], servers: [], users: [] }));
      return;
    }

    if (p === '/sw.js') {
      res.writeHead(200, { 'Content-Type': 'application/javascript; charset=utf-8' });
      res.end('/* mock sw */');
      return;
    }

    if (p.startsWith('/static/')) {
      const rel = p.slice('/static/'.length);
      const abs = path.join(STATIC_ROOT, rel);
      if (abs.startsWith(STATIC_ROOT) && fs.existsSync(abs) && fs.statSync(abs).isFile()) {
        const ext = path.extname(abs).toLowerCase();
        res.writeHead(200, { 'Content-Type': MIME[ext] || 'application/octet-stream' });
        fs.createReadStream(abs).pipe(res);
        return;
      }
    }

    res.writeHead(204);
    res.end();
  });

  return new Promise((resolve) => {
    server.listen(0, '127.0.0.1', () => {
      const addr = server.address();
      resolve({ server, baseUrl: `http://127.0.0.1:${addr.port}` });
    });
  });
}

async function runMatrix() {
  const { server, baseUrl } = await startServer();
  const browser = await chromium.launch({ headless: true });
  let passedChecks = 0;

  try {
    for (const theme of ['light', 'dark']) {
      for (const vp of VIEWPORTS) {
        await fetch(`${baseUrl}/api/v1/screen-stream/reset-mocks`);
        const context = await browser.newContext({
          viewport: { width: vp.width, height: vp.height },
          isMobile: vp.isMobile,
          hasTouch: vp.hasTouch,
        });
        await context.addInitScript((th) => {
          localStorage.setItem('myserver_theme', th);
          localStorage.setItem('theme', th);
          localStorage.setItem('myserver_token', 'fake-jwt-playwright');
          localStorage.setItem('token', 'fake-jwt-playwright');
          localStorage.setItem('myserver_lang', 'en');
        }, theme);

        const page = await context.newPage();
        const pageErrors = [];
        const consoleErrors = [];
        page.on('pageerror', (err) => pageErrors.push(err.message));
        page.on('console', (msg) => {
          if (msg.type() === 'error') {
            const loc = msg.location()?.url || '';
            if (!loc.includes('127.0.0.1') && loc.startsWith('http')) return;
            const text = msg.text();
            if (/favicon|manifest\.webmanifest|WebSocket/i.test(text)) return;
            consoleErrors.push(text);
          }
        });

        await page.goto(baseUrl, { waitUntil: 'domcontentloaded' });
        await page.waitForTimeout(350);

        await page.evaluate((th) => {
          document.documentElement.setAttribute('data-theme', th);
          document.documentElement.classList.remove('is-auth-active');
          const auth = document.getElementById('authOverlay');
          if (auth) auth.classList.remove('active');
          window.authToken = 'fake-jwt-playwright';
          if (typeof window.openToolsView === 'function') {
            window.openToolsView(true);
          } else {
            const tools = document.getElementById('toolsView');
            if (tools) tools.style.display = 'flex';
          }
        }, theme);
        await page.waitForTimeout(200);

        // 1. Tools grid breakpoint & isolation check
        const toolsAudit = await page.evaluate(() => {
          const tools = document.getElementById('toolsView');
          const grid = tools?.querySelector('.tools-grid');
          const cols = grid ? getComputedStyle(grid).gridTemplateColumns.split(' ').filter(Boolean).length : 0;
          const legacyRemote = Boolean(tools?.querySelector('[onclick*="openRemoteTouchpadModal"]'));
          const screenCard = Boolean(document.getElementById('v3ToolScreenStreamCard'));
          const overflow = document.documentElement.scrollWidth > window.innerWidth + 1;
          return { cols, legacyRemote, screenCard, overflow };
        });
        const expectedCols = vp.width < 880 ? 2 : 4;
        assert(toolsAudit.cols === expectedCols, `${vp.name}/${theme}: tools grid cols=${toolsAudit.cols}, expected=${expectedCols}`);
        assert(toolsAudit.legacyRemote, `${vp.name}/${theme}: legacy Remote Control card missing`);
        assert(toolsAudit.screenCard, `${vp.name}/${theme}: Screen Stream card missing`);
        assert(!toolsAudit.overflow, `${vp.name}/${theme}: horizontal overflow on #toolsView`);

        // 2. Open full-screen #screenStreamView via clicking Tools card
        await page.click('#v3ToolScreenStreamCard');
        await page.waitForTimeout(400);

        const viewAudit = await page.evaluate(() => {
          const view = document.getElementById('screenStreamView');
          const modalGone = !document.getElementById('screenStreamModal');
          const tools = document.getElementById('toolsView');
          const title = document.getElementById('ssPageTitle');
          const countPill = document.getElementById('ssTargetCountPill');
          const mainGrid = view?.querySelector('.ss-main-grid');
          const mainCols = mainGrid ? getComputedStyle(mainGrid).gridTemplateColumns.split(' ').filter(Boolean).length : 0;
          const card = view?.querySelector('.ss-device-card');
          const head = card?.querySelector('.ss-device-head');
          const connectBtn = card?.querySelector('[data-ss-connect]');
          const primaryStyle = connectBtn ? getComputedStyle(connectBtn) : null;
          const cardRect = card ? card.getBoundingClientRect() : null;
          const headRect = head ? head.getBoundingClientRect() : null;
          const btnRect = connectBtn ? connectBtn.getBoundingClientRect() : null;
          const revBtn = view?.querySelector('[data-ss-revoke]');
          const revRow = revBtn?.closest('.ss-row');
          const revRowRect = revRow ? revRow.getBoundingClientRect() : null;
          const revBtnRect = revBtn ? revBtn.getBoundingClientRect() : null;
          const backBtn = document.getElementById('v3TopbarLeftBtn');
          const navTools = document.getElementById('v3NavTools');
          const tStyle = title ? getComputedStyle(title) : null;
          const cStyle = countPill ? getComputedStyle(countPill) : null;
          const cardBg = card ? getComputedStyle(card).backgroundColor : '';
          const h1Count = view ? [...view.querySelectorAll('h1')].filter((h) => getComputedStyle(h).display !== 'none').length : 0;
          const badOnclick = view ? view.querySelectorAll('div[onclick], span[onclick]').length : 0;
          const hasEmDash = view ? view.textContent.includes('\u2014') : false;
          const hasOldAndroidPhrase = view ? /your\s+android\s+phone/i.test(view.textContent) : false;
          const headingText = document.getElementById('lblSsTargetsHeading')?.textContent?.trim() || '';

          return {
            modalGone,
            viewVisible: Boolean(view && getComputedStyle(view).display === 'flex'),
            toolsHidden: Boolean(!tools || getComputedStyle(tools).display === 'none'),
            locked: document.documentElement.classList.contains('is-overlay-scroll-locked'),
            overflow: document.documentElement.scrollWidth > window.innerWidth + 1,
            backVisible: Boolean(backBtn && getComputedStyle(backBtn).display !== 'none' && getComputedStyle(backBtn).visibility !== 'hidden'),
            toolsDockActive: navTools?.getAttribute('aria-current') === 'page',
            h1Count,
            mainCols,
            btnBelowHead: Boolean(headRect && btnRect && btnRect.top >= headRect.bottom - 1),
            btnFullWidth: Boolean(cardRect && btnRect && btnRect.width >= cardRect.width - 36),
            revInside: revRowRect && revBtnRect ? (revBtnRect.right <= revRowRect.right + 2) : true,
            titleFont: tStyle?.fontFamily || '',
            titleColor: tStyle?.color || '',
            canvasBg: getComputedStyle(document.body).backgroundColor,
            cardBg,
            pillFont: cStyle?.fontFamily || '',
            pillColor: cStyle?.color || '',
            pillBg: cStyle?.backgroundColor || '',
            primaryColor: primaryStyle?.color || '',
            primaryBg: primaryStyle?.backgroundColor || '',
            badOnclick,
            hasEmDash,
            hasOldAndroidPhrase,
            headingText,
          };
        });

        assert(viewAudit.modalGone, `${vp.name}/${theme}: legacy #screenStreamModal should not exist`);
        assert(viewAudit.viewVisible && viewAudit.toolsHidden, `${vp.name}/${theme}: #screenStreamView did not open full-screen`);
        assert(!viewAudit.locked, `${vp.name}/${theme}: full-screen #screenStreamView must NOT lock page scroll`);
        assert(!viewAudit.overflow, `${vp.name}/${theme}: horizontal overflow on #screenStreamView`);
        assert(viewAudit.backVisible, `${vp.name}/${theme}: .v3-topbar Back button must be visible`);
        assert(viewAudit.toolsDockActive, `${vp.name}/${theme}: Tools dock tab must stay active`);
        assert(viewAudit.h1Count === 1, `${vp.name}/${theme}: expected 1 visible h1, got ${viewAudit.h1Count}`);
        assert(viewAudit.badOnclick === 0, `${vp.name}/${theme}: found onclick on div/span`);
        assert(!viewAudit.hasEmDash, `${vp.name}/${theme}: found forbidden em-dash`);
        assert(!viewAudit.hasOldAndroidPhrase, `${vp.name}/${theme}: found forbidden "Your Android Phone" phrase`);
        assert(viewAudit.headingText === 'Available PCs', `${vp.name}/${theme}: unexpected PC heading (${viewAudit.headingText})`);
        assert(viewAudit.btnBelowHead, `${vp.name}/${theme}: Connect button must be BELOW PC device card info`);
        assert(viewAudit.btnFullWidth, `${vp.name}/${theme}: Connect button must span full card inner width`);
        assert(viewAudit.revInside, `${vp.name}/${theme}: revoke button overflowed long-text row`);
        assert(viewAudit.titleFont.toLowerCase().includes('doto'), `${vp.name}/${theme}: h1 missing Doto font (${viewAudit.titleFont})`);
        assert(viewAudit.pillFont.toLowerCase().includes('doto'), `${vp.name}/${theme}: count pill missing Doto font (${viewAudit.pillFont})`);

        const expectedMainCols = vp.width < 880 ? 1 : 2;
        assert(viewAudit.mainCols === expectedMainCols, `${vp.name}/${theme}: .ss-main-grid cols=${viewAudit.mainCols}, expected=${expectedMainCols}`);

        // WCAG AA contrast checks (>= 4.5:1)
        const cTitle = contrastRatio(parseRgb(viewAudit.titleColor), parseRgb(viewAudit.cardBg));
        const cPill = contrastRatio(parseRgb(viewAudit.pillColor), parseRgb(viewAudit.pillBg));
        const cPrimary = contrastRatio(parseRgb(viewAudit.primaryColor), parseRgb(viewAudit.primaryBg));
        assert(cTitle >= 4.5, `${vp.name}/${theme}: title contrast too low (${cTitle.toFixed(2)})`);
        assert(cPill >= 4.5, `${vp.name}/${theme}: pill contrast too low (${cPill.toFixed(2)})`);
        assert(cPrimary >= 4.5, `${vp.name}/${theme}: primary button contrast too low (${cPrimary.toFixed(2)})`);

        // 3. Switch to Remote Phone tab and verify copy + bottom Connect button
        await page.click('#btnSsTabPhone');
        await page.waitForTimeout(200);
        const phoneAudit = await page.evaluate(() => {
          const view = document.getElementById('screenStreamView');
          const heading = document.getElementById('lblSsTargetsHeading')?.textContent?.trim() || '';
          const tabLabel = document.getElementById('lblSsTabPhone')?.textContent?.trim() || '';
          const card = view?.querySelector('.ss-device-card');
          const head = card?.querySelector('.ss-device-head');
          const btn = card?.querySelector('[data-ss-connect]');
          const hRect = head?.getBoundingClientRect();
          const bRect = btn?.getBoundingClientRect();
          const cRect = card?.getBoundingClientRect();
          return {
            heading,
            tabLabel,
            hasOldPhrase: Boolean(view && /your\s+android\s+phone|mirror\s*hp/i.test(view.textContent)),
            btnBelowHead: Boolean(hRect && bRect && bRect.top >= hRect.bottom - 1),
            btnFullWidth: Boolean(cRect && bRect && bRect.width >= cRect.width - 36),
          };
        });
        assert(phoneAudit.tabLabel === 'Remote Phone', `${vp.name}/${theme}: unexpected tab label (${phoneAudit.tabLabel})`);
        assert(phoneAudit.heading === 'Available Phones', `${vp.name}/${theme}: unexpected Remote Phone heading (${phoneAudit.heading})`);
        assert(!phoneAudit.hasOldPhrase, `${vp.name}/${theme}: Remote Phone still mentions forbidden phrase ("Your Android Phone" or "Mirror HP")`);
        assert(phoneAudit.btnBelowHead && phoneAudit.btnFullWidth, `${vp.name}/${theme}: Phone card Connect button must be full-width below card info`);

        await page.click('#btnSsGeneratePin');
        await page.waitForTimeout(200);
        const pinCode = (await page.textContent('#ssPinCode'))?.trim();
        assert(pinCode === 'K7M4P9X2', `${vp.name}/${theme}: generated PIN mismatch (${pinCode})`);

        await page.evaluate(() => {
          window.ScreenStreamUI.showHostConfirm({
            session_id: 's-pw-1',
            client_device_id: 'guest-99',
            client_name: 'Guest-Tablet-User',
            mode: 'control',
            timeout_sec: 45,
          });
        });
        await page.waitForTimeout(150);

        if (vp.save) {
          await page.evaluate(() => window.scrollTo(0, 0));
          await page.waitForTimeout(120);
          await page.screenshot({
            path: path.join(SCREENSHOT_DIR, `hub_${vp.name}_${theme}.png`),
            fullPage: false,
          });
        }

        const flexEq = await page.evaluate(() => {
          const row = document.querySelector('#ssHostConfirmCard .settings-btn-flex-row');
          if (!row) return false;
          const btns = [...row.querySelectorAll('button')];
          if (btns.length !== 2) return false;
          const w0 = btns[0].getBoundingClientRect().width;
          const w1 = btns[1].getBoundingClientRect().width;
          return Math.abs(w0 - w1) <= 2;
        });
        assert(flexEq, `${vp.name}/${theme}: .settings-btn-flex-row buttons not symmetrical`);

        // 2-tap armed danger check
        await page.click('[data-ss-revoke="101"]');
        await page.waitForTimeout(120);
        const armedStyle = await page.evaluate(() => {
          const btn = document.querySelector('[data-ss-revoke="101"]');
          const s = btn ? getComputedStyle(btn) : null;
          return { armed: Boolean(btn?.classList.contains('is-armed')), bg: s?.backgroundColor, fg: s?.color };
        });
        assert(armedStyle.armed, `${vp.name}/${theme}: revoke button did not arm on first tap`);
        assert(armedStyle.bg === 'rgb(220, 38, 38)', `${vp.name}/${theme}: armed bg expected #DC2626, got ${armedStyle.bg}`);
        assert(armedStyle.fg === 'rgb(255, 255, 255)', `${vp.name}/${theme}: armed color expected #FFFFFF, got ${armedStyle.fg}`);
        await page.click('[data-ss-revoke="101"]');
        await page.waitForTimeout(200);
        const peersLeft = await page.locator('[data-ss-revoke]').count();
        assert(peersLeft === 0, `${vp.name}/${theme}: revoke did not remove peer on second tap`);

        // 4. Open Viewer & verify dark stage + Doto HUD + scroll lock + hierarchical back
        await page.evaluate(() => {
          window.ScreenStreamUI.openViewer({
            device_id: 'pc-studio-01',
            device_name: 'Workstation-PC',
            target_kind: 'pc_host',
          });
        });
        await page.waitForTimeout(250);
        const viewerAudit = await page.evaluate(() => {
          const v = document.getElementById('screenStreamViewer');
          const hud = document.getElementById('ssViewerHud');
          const stopBtn = document.getElementById('btnSsViewerStop');
          const stopRect = stopBtn ? stopBtn.getBoundingClientRect() : null;
          return {
            active: Boolean(v?.classList.contains('active')),
            locked: document.documentElement.classList.contains('is-overlay-scroll-locked'),
            bg: v ? getComputedStyle(v).backgroundColor : '',
            hudFont: hud ? getComputedStyle(hud).fontFamily : '',
            stopVisible: stopRect ? (stopRect.right <= window.innerWidth + 0.5 && stopRect.left >= 0) : false,
            overflow: document.documentElement.scrollWidth > window.innerWidth + 1,
          };
        });
        assert(viewerAudit.active, `${vp.name}/${theme}: viewer did not open`);
        assert(viewerAudit.locked, `${vp.name}/${theme}: viewer must lock underlying scroll`);
        assert(viewerAudit.bg === 'rgb(13, 15, 16)', `${vp.name}/${theme}: viewer stage not #0D0F10`);
        assert(viewerAudit.hudFont.toLowerCase().includes('doto'), `${vp.name}/${theme}: viewer HUD missing Doto`);
        assert(viewerAudit.stopVisible, `${vp.name}/${theme}: viewer Stop button clipped off-screen`);
        assert(!viewerAudit.overflow, `${vp.name}/${theme}: overflow in viewer`);

        if (vp.save && theme === 'dark' && (vp.name === 'mobile-390' || vp.name === 'desktop-1440')) {
          await page.screenshot({
            path: path.join(SCREENSHOT_DIR, `viewer_${vp.name}_${theme}.png`),
            fullPage: false,
          });
        }

        // Hierarchical Back: 1st closes Viewer (stays on #screenStreamView), 2nd returns to #toolsView
        await page.evaluate(() => {
          window.v3HandleHierarchicalBack(false);
        });
        await page.waitForTimeout(150);
        const afterBack1 = await page.evaluate(() => ({
          viewerOpen: window.ScreenStreamUI.isViewerOpen(),
          viewOpen: window.ScreenStreamUI.isOpen(),
          locked: document.documentElement.classList.contains('is-overlay-scroll-locked'),
        }));
        assert(!afterBack1.viewerOpen && afterBack1.viewOpen && !afterBack1.locked, `${vp.name}/${theme}: first back should close viewer & unlock scroll while staying in screen-stream`);

        await page.evaluate(() => {
          window.v3HandleHierarchicalBack(false);
        });
        await page.waitForTimeout(150);
        const afterBack2 = await page.evaluate(() => ({
          viewOpen: window.ScreenStreamUI.isOpen(),
          toolsVisible: getComputedStyle(document.getElementById('toolsView')).display === 'flex',
        }));
        assert(!afterBack2.viewOpen && afterBack2.toolsVisible, `${vp.name}/${theme}: second back should return to #toolsView`);

        assert(pageErrors.length === 0, `${vp.name}/${theme}: pageerrors: ${pageErrors.join(' | ')}`);
        assert(consoleErrors.length === 0, `${vp.name}/${theme}: console errors: ${consoleErrors.join(' | ')}`);

        await context.close();
        passedChecks++;
        console.log(`[PASS] ${vp.name} (${theme})`);
      }
    }

    // 5. Reduced motion check
    const rmCtx = await browser.newContext({
      viewport: { width: 390, height: 844 },
      reducedMotion: 'reduce',
    });
    const rmPage = await rmCtx.newPage();
    await rmPage.goto(baseUrl, { waitUntil: 'domcontentloaded' });
    await rmPage.evaluate(() => {
      document.documentElement.classList.remove('is-auth-active');
      window.ScreenStreamUI.open();
    });
    await rmPage.waitForTimeout(100);
    const dur = await rmPage.evaluate(() => getComputedStyle(document.querySelector('#screenStreamView .ss-seg-pill')).transitionDuration);
    assert(parseFloat(dur) <= 0.001, `prefers-reduced-motion did not shorten transition (${dur})`);
    await rmCtx.close();
    console.log('[PASS] prefers-reduced-motion');

    console.log(`ALL PLAYWRIGHT CHECKS PASSED: ${passedChecks} viewport/theme runs + reduced-motion`);
  } finally {
    await browser.close();
    server.close();
  }
}

runMatrix().catch((err) => {
  console.error(err);
  process.exit(1);
});
