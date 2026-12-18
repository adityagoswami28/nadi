#!/usr/bin/env node
// dev/shots.mjs: screenshots of Nadi on a phone, a tablet and a desktop, in light and
// dark, for every view and every mock scenario, plus a contact sheet (index.html).
// It also fails when a page logs an error, so it doubles as a smoke test of the page.
//
// One-time setup. Playwright is not a dependency of Nadi: install it in any folder outside
// the repo. playwright-core downloads no browser by itself; the second command fetches the
// two this script uses (skip it if Playwright's browsers are already on this computer).
//
//   npm install --prefix "$PW" playwright-core@1.66.0      # PW = any folder outside the repo
//   (cd "$PW" && npx playwright-core install chromium webkit)
//
// Run (mock server:  python3 dev/mock_server.py --port 10810 --scenario calm):
//
//   node dev/shots.mjs --pw "$PW" --base http://127.0.0.1:10810 --out /tmp/nadi-shots \
//        --scenarios calm,busy,hot,on-battery,trouble,sparse,bare
//
// Against a running Nadi, leave --scenarios out (nothing is switched, files are named "live-…").
// Put your own server's address in place of the example one:
//
//   node dev/shots.mjs --pw "$PW" --base http://100.64.0.10:10800 --out /tmp/nadi-live
//
// Options
//   --base <url>         where Nadi is served (required)
//   --out <dir>          where the PNGs and index.html go (required; created if missing)
//   --scenarios a,b      mock scenarios; each is set with GET /dev/scenario?name=<a>
//   --views a,b          home,cpu,memory,storage,battery,temperature,network,uptime,logs,rewind (default: all)
//                        logs = the logs panel over the page, on the first service that has a log
//                        (one that is down first); where no log may be read, the page alone
//   --devices a,b        phone,tablet,desktop (default: all)
//   --themes a,b         light,dark (default: both)
//   --pw <dir>           folder that holds node_modules/playwright-core (or set NADI_PW)
//   --browser <name>     force chromium or webkit for every device (default: per device)
//   --scale css|device   device (default) saves real pixels (@2x/@3x); css saves 1x, smaller files
//   --settle <ms>        wait after the page is ready (default 2500)
//   --concurrency <n>    pages at once (default 6)
//   --no-fail            exit 0 even when problems were found
//
// Files: <scenario>-<view>-<device>-<theme>.png, the screen as it first shows. The page is four
// rooms at every width, so for home there is also …-<room>.png, each room from top to bottom: on a
// phone the room alone (the rooms stand side by side), from a tablet up the whole page with that
// room chosen. The rewind view is home turned back: the time bar out on 7 days, the handle on the
// worst minute it shows, and its rooms the same way (where Rewind is not offered it shows now).
// Exit code: 0 clean, 1 problems found (console errors, page errors, failed requests, CSP
// violations, a page that never became ready), 2 could not run at all.

import { createRequire } from 'node:module';
import { pathToFileURL } from 'node:url';
import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';
import process from 'node:process';

const PLAYWRIGHT_VERSION = '1.66.0';
const ALL_VIEWS = ['home', 'cpu', 'memory', 'storage', 'battery', 'temperature', 'network', 'uptime', 'logs', 'rewind'];
const PAGE_VIEWS = ['home', 'rewind'];      // the whole page with its rooms; the others are one sheet
// views that are not a #/view of their own: the page, with something opened over it once it is ready
const OVER_HOME = ['logs'];
const READY_TIMEOUT_MS = 15000;
const MAX_ISSUES_PER_PAGE = 25;

// The three screens. Phone and tablet run in WebKit, the engine of every iPhone/iPad browser.
// A real iPad sends a desktop Safari user agent, so the tablet keeps WebKit's default one.
const DEVICES = {
  phone: {
    engine: 'webkit', label: 'phone 390×844 @3x', tileWidth: 195,
    context: { viewport: { width: 390, height: 844 }, deviceScaleFactor: 3, isMobile: true, hasTouch: true },
    userAgentFrom: 'iPhone 14',
    userAgentFallback: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1',
  },
  tablet: {
    engine: 'webkit', label: 'tablet 820×1180 @2x', tileWidth: 300,
    context: { viewport: { width: 820, height: 1180 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true },
  },
  desktop: {
    engine: 'chromium', label: 'desktop 1440×900 @2x', tileWidth: 480,
    context: { viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 },
  },
};

// ------------------------------------------------------------------ arguments

function usage() {
  return [
    'usage: node dev/shots.mjs --base <url> --out <dir> [--scenarios calm,hot,…]',
    '         [--views home,cpu,…] [--devices phone,tablet,desktop] [--themes light,dark]',
    '         [--pw <dir>] [--browser chromium|webkit] [--scale css|device] [--settle <ms>]',
    '         [--concurrency <n>] [--no-fail]',
    'The comment at the top of this file has the setup command and examples.',
  ].join('\n');
}

function fail(message) {
  console.error(`shots: ${message}`);
  process.exit(2);
}

function parseArgs(argv) {
  const opts = {
    base: null, out: null, scenarios: null, views: ALL_VIEWS, devices: Object.keys(DEVICES),
    themes: ['light', 'dark'], pw: process.env.NADI_PW || null, browser: null, scale: 'device',
    settle: 2500, concurrency: 6, noFail: false,
  };
  const list = (v) => v.split(',').map((s) => s.trim()).filter(Boolean);
  for (let i = 0; i < argv.length; i++) {
    let arg = argv[i];
    let value = null;
    if (arg.startsWith('--') && arg.includes('=')) {
      value = arg.slice(arg.indexOf('=') + 1);
      arg = arg.slice(0, arg.indexOf('='));
    }
    const next = () => {
      if (value !== null) return value;
      if (i + 1 >= argv.length) fail(`${arg} needs a value\n${usage()}`);
      return argv[++i];
    };
    switch (arg) {
      case '--base': opts.base = next().replace(/\/+$/, ''); break;
      case '--out': opts.out = path.resolve(next()); break;
      case '--scenarios': opts.scenarios = list(next()); break;
      case '--views': opts.views = list(next()); break;
      case '--devices': opts.devices = list(next()); break;
      case '--themes': opts.themes = list(next()); break;
      case '--pw': opts.pw = next(); break;
      case '--browser': opts.browser = next(); break;
      case '--scale': opts.scale = next(); break;
      case '--settle': opts.settle = Number(next()); break;
      case '--concurrency': opts.concurrency = Number(next()); break;
      case '--no-fail': opts.noFail = true; break;
      case '-h': case '--help': console.log(usage()); process.exit(0); break;
      default: fail(`unknown argument ${arg}\n${usage()}`);
    }
  }
  if (!opts.base || !opts.out) fail(`--base and --out are required\n${usage()}`);
  if (!/^https?:\/\//.test(opts.base)) fail('--base must start with http:// or https://');
  const check = (name, values, allowed) => {
    if (values.length === 0) fail(`--${name} is empty`);
    for (const v of values) if (!allowed.includes(v)) fail(`--${name}: unknown "${v}" (known: ${allowed.join(', ')})`);
  };
  check('views', opts.views, ALL_VIEWS);
  check('devices', opts.devices, Object.keys(DEVICES));
  check('themes', opts.themes, ['light', 'dark']);
  if (opts.browser) check('browser', [opts.browser], ['chromium', 'webkit']);
  check('scale', [opts.scale], ['css', 'device']);
  if (opts.scenarios) {
    if (opts.scenarios.length === 0) fail('--scenarios is empty');
    for (const s of opts.scenarios) if (!/^[a-z0-9][a-z0-9_-]*$/i.test(s)) fail(`--scenarios: odd name "${s}"`);
  }
  if (!(opts.settle >= 0)) fail('--settle must be a number of milliseconds');
  if (!(opts.concurrency >= 1)) fail('--concurrency must be 1 or more');
  return opts;
}

// ------------------------------------------------------------------ playwright

// Playwright is not a dependency of this repo. Look in --pw / NADI_PW first, then wherever
// Node would normally find it.
function loadPlaywright(dir) {
  const places = [];
  if (dir) places.push(pathToFileURL(path.resolve(dir) + path.sep).href);
  places.push(import.meta.url, pathToFileURL(process.cwd() + path.sep).href);
  for (const place of places) {
    const require = createRequire(place);
    for (const name of ['playwright-core', 'playwright']) {
      try {
        return { pw: require(name), version: require(`${name}/package.json`).version };
      } catch { /* try the next place */ }
    }
  }
  return null;
}

const INSTALL_HINT =
  `Install it once, outside the repo:\n` +
  `  npm install --prefix <folder> playwright-core@${PLAYWRIGHT_VERSION}\n` +
  `  (cd <folder> && npx playwright-core install chromium webkit)\n` +
  `then pass that folder:  --pw <folder>   (or set NADI_PW)`;

// ------------------------------------------------------------------ one page

function shotName(job, full = false) {
  return `${job.scenario}-${job.view}-${job.device}-${job.theme}${full ? '-full' : ''}.png`;
}

async function shootPage(browser, pw, opts, job) {
  const device = DEVICES[job.device];
  const result = { ...job, file: shotName(job), fullFile: null, roomFiles: [], issues: [], warnings: [], ready: false, ms: 0 };
  const started = Date.now();
  const seen = new Map();
  let listening = true;
  const issue = (kind, text) => {
    const clean = String(text).replace(/\s+/g, ' ').trim().slice(0, 400);
    const key = `${kind}|${clean}`;
    const prior = seen.get(key);
    if (prior) { prior.count += 1; return; }
    if (result.issues.length >= MAX_ISSUES_PER_PAGE) return;
    const entry = { kind, text: clean, count: 1 };
    seen.set(key, entry);
    result.issues.push(entry);
  };
  // What the page itself does wrong. Switched off before the screenshots and the close,
  // because both make noise of their own (see below).
  const pageIssue = (kind, text) => { if (listening) issue(kind, text); };

  const contextOptions = { ...device.context, colorScheme: job.theme };
  if (device.userAgentFrom) {
    contextOptions.userAgent = pw.devices[device.userAgentFrom]?.userAgent || device.userAgentFallback;
  }
  let context;
  try {
    context = await browser.newContext(contextOptions);
    // CSP violations fire an event in the page; pass each one out to this script.
    await context.exposeBinding('__nadiShotsCsp', (_source, v) => {
      pageIssue('csp', `${v.directive} blocked ${v.blocked || '(inline)'}${v.source ? ` at ${v.source}:${v.line}` : ''}${v.reportOnly ? ' (report-only)' : ''}`);
    });
    await context.addInitScript(() => {
      document.addEventListener('securitypolicyviolation', (e) => {
        try {
          window.__nadiShotsCsp({
            directive: e.effectiveDirective || e.violatedDirective, blocked: e.blockedURI,
            source: e.sourceFile, line: e.lineNumber, reportOnly: e.disposition === 'report',
          });
        } catch { /* the page is going away */ }
      });
    });
    const page = await context.newPage();
    // the logs panel waits out a 429 and asks again (API.md "Logs"); pages at once share the mock's one-a-second limit
    const logsWait = (url, status) => status === 429 && /\/api\/logs$/.test(new URL(url || 'about:blank', opts.base).pathname);
    page.on('console', (m) => {
      if (m.type() === 'error' && /status of 429/.test(m.text()) && logsWait(m.location()?.url, 429)) return;
      if (m.type() === 'error') pageIssue('console error', m.text());
      else if (m.type() === 'warning' && listening && result.warnings.length < 10) result.warnings.push(m.text().slice(0, 300));
    });
    page.on('pageerror', (e) => pageIssue('page error', e?.stack?.split('\n').slice(0, 2).join(' ') || String(e)));
    page.on('requestfailed', (r) => pageIssue('failed request', `${r.method()} ${r.url()} (${r.failure()?.errorText || 'failed'})`));
    page.on('response', (r) => {
      if (r.status() < 400) return;
      if (logsWait(r.url(), r.status())) return;
      pageIssue('failed request', `${r.request().method()} ${r.url()} (HTTP ${r.status()})`);
    });

    // ?theme= before the #/view: the hash must come last in a URL.
    const url = `${opts.base}/?theme=${job.theme}${PAGE_VIEWS.includes(job.view) || OVER_HOME.includes(job.view) ? '' : `#/${job.view}`}`;
    result.url = url;
    try {
      await page.goto(url, { waitUntil: 'load', timeout: READY_TIMEOUT_MS });
    } catch (e) {
      issue('navigation', e.message.split('\n')[0]);
    }
    try {
      await page.waitForSelector('html[data-ready="1"]', { state: 'attached', timeout: READY_TIMEOUT_MS });
      result.ready = true;
    } catch {
      issue('not ready', `html[data-ready="1"] did not appear within ${READY_TIMEOUT_MS / 1000} s; screenshot taken anyway`);
    }
    if (job.view === 'logs' && result.ready) {
      // the logs panel, opened the way the page's other parts open it (logs.js openLogs)
      result.opened = await page.evaluate(async () => {
        const m = await import(new URL('js/logs.js', document.baseURI).href);
        const svcs = (await (await fetch('api/now', { cache: 'no-store' })).json()).services || [];
        const pick = svcs.find((s) => s.logs === true && s.ok === false) || svcs.find((s) => s.logs === true);
        if (!pick || !m.mayReadLogs({ kind: 'service', key: pick.key })) return null;
        m.openLogs({ kind: 'service', key: pick.key });
        return pick.key;
      }).catch((e) => { issue('logs', e.message.split('\n')[0]); return null; });
    }
    await page.waitForTimeout(opts.settle);   // let animations finish and a tick or two arrive
    if (job.view === 'rewind') await rewind(page, result);

    // Stop collecting here. To hide the text cursor Playwright adds a <style> to the page,
    // which a strict CSP blocks in WebKit: a violation caused by this tool, not by Nadi.
    // caret: 'initial' avoids adding it at all; closing the page later aborts the live
    // stream, which is not a failure either.
    listening = false;
    try {
      const shot = { scale: opts.scale, caret: 'initial', animations: 'allow' };
      await page.screenshot({ ...shot, path: path.join(opts.out, result.file) });
      const rooms = !PAGE_VIEWS.includes(job.view) ? [] : await page.evaluate(() =>
        document.documentElement.classList.contains('has-rooms') ? [...document.querySelectorAll('.tab[data-room]')].map((t) => t.dataset.room) : []);
      const paged = await page.evaluate(() => document.documentElement.classList.contains('is-paged'));
      if (rooms.length && !paged) {
        // From a tablet up the chosen room shows under a strip of tabs and the page scrolls: one
        // picture of the whole page for each room, taken from the top.
        for (const room of rooms) {
          listening = true;
          await page.locator(`.tab[data-room="${room}"]`).click();
          await page.evaluate(() => window.scrollTo(0, 0));
          await page.waitForTimeout(600);
          listening = false;
          const file = shotName(job).replace(/\.png$/, `-${room}.png`);
          await page.screenshot({ ...shot, path: path.join(opts.out, file), fullPage: true });
          result.roomFiles.push({ room, file });
        }
      } else if (rooms.length) {
        // A phone shows the page as rooms, and the page itself does not scroll: go to each room by
        // its tab and make the window as tall as the room, so one picture holds all of it. The
        // page is listened to again while it moves between rooms.
        const { width, height } = page.viewportSize();
        for (const room of rooms) {
          listening = true;
          await page.locator(`.tab[data-room="${room}"]`).click();
          await page.waitForTimeout(600);
          const tall = await page.evaluate((name) => {
            const el = document.querySelector(`.room[data-room="${name}"]`);
            return window.innerHeight + el.scrollHeight - el.clientHeight;
          }, room);
          await page.setViewportSize({ width, height: Math.ceil(tall) });
          await page.waitForTimeout(400);
          listening = false;
          const file = shotName(job).replace(/\.png$/, `-${room}.png`);
          await page.screenshot({ ...shot, path: path.join(opts.out, file) });
          result.roomFiles.push({ room, file });
          await page.setViewportSize({ width, height });
        }
      } else if (PAGE_VIEWS.includes(job.view)) {
        result.fullFile = shotName(job, true);
        await page.screenshot({ ...shot, path: path.join(opts.out, result.fullFile), fullPage: true });
      }
    } catch (e) {
      issue('screenshot', e.message.split('\n')[0]);
    }
  } catch (e) {
    issue('harness', e.message.split('\n')[0]);
  } finally {
    listening = false;
    if (context) await context.close().catch(() => {});
  }
  result.ms = Date.now() - started;
  return result;
}

/**
 * Turn the page back: open the time bar, choose 7 days and press the worst mark on its strip (a
 * minute that was kept, so the moment is there). Where Rewind is not offered the page shows now.
 */
async function rewind(page, result) {
  try {
    if (!(await page.locator('#rewind-btn').isVisible())) {
      result.warnings.push('Rewind is not offered here: the page shows now');
      return;
    }
    await page.locator('#rewind-btn').click();
    await page.locator('.tb-range [data-range="7d"]').click();
    await page.waitForTimeout(900);
    const box = await page.evaluate(() => {
      const marks = ['crit', 'warn', 'watch', 'ok'].map((lv) => document.querySelector(`.tb-mark[data-level="${lv}"]`)).filter(Boolean);
      const r = marks[0]?.getBoundingClientRect();
      return r ? { x: r.left + r.width / 2, y: r.top + r.height / 2 } : null;
    });
    if (!box) {
      result.warnings.push('Rewind has no minute kept yet: the page shows now');
      return;
    }
    await page.mouse.click(box.x, box.y);
    await page.waitForSelector('html[data-rewound]', { state: 'attached', timeout: 5000 });
    await page.waitForTimeout(1200);
  } catch (e) {
    result.issues.push({ kind: 'rewind', text: e.message.split('\n')[0], count: 1 });
  }
}

async function runPool(jobs, limit, worker) {
  const results = new Array(jobs.length);
  let nextIndex = 0;
  const runners = Array.from({ length: Math.min(limit, jobs.length) }, async () => {
    while (nextIndex < jobs.length) {
      const i = nextIndex++;
      results[i] = await worker(jobs[i]);
    }
  });
  await Promise.all(runners);
  return results;
}

// ------------------------------------------------------------------ contact sheet

const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

function contactSheet(opts, results, runIssues, meta) {
  const scenarios = [...new Set(results.map((r) => r.scenario))];
  const flagged = results.filter((r) => r.issues.length > 0);
  const tile = (r) => {
    const width = DEVICES[r.device].tileWidth;
    const problems = r.issues.length
      ? `<ul>${r.issues.map((i) => `<li><b>${esc(i.kind)}</b> ${esc(i.text)}${i.count > 1 ? ` ×${i.count}` : ''}</li>`).join('')}</ul>`
      : '';
    const full = (r.fullFile ? ` · <a href="${esc(r.fullFile)}">full page</a>` : '') +
      r.roomFiles.map((f) => ` · <a href="${esc(f.file)}">${esc(f.room)}</a>`).join('');
    return `<figure class="${r.issues.length ? 'bad' : ''}" style="width:${width}px">` +
      `<a href="${esc(r.file)}"><img loading="lazy" src="${esc(r.file)}" width="${width}" alt="${esc(r.file)}"></a>` +
      `<figcaption>${esc(r.device)} · ${esc(r.theme)}${full}${problems}</figcaption></figure>`;
  };
  const sections = scenarios.map((scenario) => {
    const views = [...new Set(results.filter((r) => r.scenario === scenario).map((r) => r.view))];
    const rows = views.map((view) => {
      const tiles = results.filter((r) => r.scenario === scenario && r.view === view).map(tile).join('\n');
      return `<h3 id="${esc(scenario)}-${esc(view)}">${esc(view)}</h3>\n<div class="row">${tiles}</div>`;
    }).join('\n');
    return `<section><h2 id="${esc(scenario)}">${esc(scenario)}</h2>\n${rows}</section>`;
  }).join('\n');
  const nav = scenarios.map((s) => `<a href="#${esc(s)}">${esc(s)}</a>`).join(' ');
  const runProblems = runIssues.length ? `<ul class="run">${runIssues.map((t) => `<li>${esc(t)}</li>`).join('')}</ul>` : '';
  const flaggedList = flagged.length
    ? `<p class="flag">${flagged.length} of ${results.length} pages have problems: ` +
      flagged.map((r) => `<a href="#${esc(r.scenario)}-${esc(r.view)}">${esc(r.file.replace(/\.png$/, ''))}</a>`).join(', ') + '</p>'
    : `<p>No problems on ${results.length} pages.</p>`;
  return `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Nadi shots</title>
<style>
  body { margin: 0; padding: 20px 24px 60px; background: #8a8d91; color: #111; font: 13px/1.4 -apple-system, system-ui, sans-serif; }
  header { position: sticky; top: 0; z-index: 1; margin: -20px -24px 12px; padding: 10px 24px; background: #f2f2f2; border-bottom: 1px solid #999; }
  header a { margin-right: 10px; }
  h1 { font-size: 15px; margin: 0 0 2px; } h2 { font-size: 20px; margin: 28px 0 0; } h3 { font-size: 13px; margin: 14px 0 6px; }
  p { margin: 2px 0; } .flag, .run { color: #a00000; } .run { margin: 2px 0; padding-left: 18px; }
  .row { display: flex; flex-wrap: wrap; gap: 12px; align-items: flex-start; }
  figure { margin: 0; background: #f2f2f2; border: 3px solid transparent; }
  figure.bad { border-color: #d00000; }
  img { display: block; height: auto; }
  figcaption { padding: 4px 6px; overflow-wrap: anywhere; }
  figcaption ul { margin: 4px 0 0; padding-left: 16px; color: #a00000; }
</style></head><body>
<header><h1>Nadi shots · ${esc(opts.base)} · ${esc(meta.when)}</h1>
<p>${nav}</p>${flaggedList}${runProblems}</header>
${sections}
</body></html>
`;
}

// ------------------------------------------------------------------ main

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  const loaded = loadPlaywright(opts.pw);
  if (!loaded) fail(`cannot find playwright-core${opts.pw ? ` in ${opts.pw}` : ''}.\n${INSTALL_HINT}`);
  const { pw, version } = loaded;
  if (version !== PLAYWRIGHT_VERSION) {
    console.error(`shots: note: found playwright ${version}; this script was written against ${PLAYWRIGHT_VERSION}.`);
  }

  // Is anything there at all? Better one clear message than 84 identical failures.
  try {
    await fetch(`${opts.base}/`, { signal: AbortSignal.timeout(5000) });
  } catch (e) {
    fail(`nothing answers at ${opts.base} (${e.cause?.code || e.name}). Is the server running?`);
  }
  await mkdir(opts.out, { recursive: true });

  // One browser per engine, started when first needed. If WebKit cannot start, say so and
  // use Chromium for those devices rather than produce nothing.
  const runIssues = [];
  const browsers = new Map();
  const browserFor = async (deviceName) => {
    const engine = opts.browser || DEVICES[deviceName].engine;
    if (!browsers.has(engine)) {
      browsers.set(engine, (async () => {
        try {
          return await pw[engine].launch();
        } catch (e) {
          const reason = e.message.split('\n')[0];
          if (engine === 'chromium') throw new Error(`cannot start chromium: ${reason}\n${INSTALL_HINT}`);
          runIssues.push(`could not start ${engine} (${reason}); used chromium instead`);
          console.error(`shots: ${runIssues[runIssues.length - 1]}`);
          if (!browsers.has('chromium')) browsers.set('chromium', pw.chromium.launch());
          return browsers.get('chromium');
        }
      })());
    }
    return browsers.get(engine);
  };

  const scenarios = opts.scenarios || ['live'];
  const perScenario = opts.views.length * opts.devices.length * opts.themes.length;
  console.log(`shots: ${scenarios.length} scenario(s) × ${opts.views.length} view(s) × ${opts.devices.length} device(s) × ${opts.themes.length} theme(s) = ${scenarios.length * perScenario} pages -> ${opts.out}`);

  const results = [];
  try {
    for (const scenario of scenarios) {
      if (opts.scenarios) {
        // The mock server holds one scenario at a time, so scenarios run one after another.
        let problem = null;
        try {
          const res = await fetch(`${opts.base}/dev/scenario?name=${encodeURIComponent(scenario)}`, { signal: AbortSignal.timeout(5000) });
          if (!res.ok) problem = `HTTP ${res.status}`;
        } catch (e) {
          problem = e.cause?.code || e.message;
        }
        if (problem) {
          runIssues.push(`scenario "${scenario}" could not be set (${problem}); its pages were skipped`);
          console.log(`\n[${scenario}] SKIPPED: /dev/scenario?name=${scenario} failed (${problem})`);
          continue;
        }
        await new Promise((r) => setTimeout(r, 300));
      }
      console.log(`\n[${scenario}]`);
      const jobs = [];
      for (const view of opts.views) for (const device of opts.devices) for (const theme of opts.themes) {
        jobs.push({ scenario, view, device, theme });
      }
      const done = await runPool(jobs, opts.concurrency, async (job) => {
        const r = await shootPage(await browserFor(job.device), pw, opts, job);
        const mark = r.issues.length ? 'FAIL' : 'ok  ';
        const lines = [`  ${mark} ${r.file}  (${(r.ms / 1000).toFixed(1)} s)`];
        for (const i of r.issues) lines.push(`         ${i.kind}: ${i.text}${i.count > 1 ? `  (×${i.count})` : ''}`);
        for (const w of r.warnings) lines.push(`         (console warning, not counted: ${w})`);
        console.log(lines.join('\n'));
        return r;
      });
      results.push(...done);
    }
  } finally {
    for (const b of new Set(await Promise.all([...browsers.values()].map((p) => p.catch(() => null))))) {
      if (b) await b.close().catch(() => {});
    }
  }

  const meta = { when: new Date().toISOString().replace('T', ' ').slice(0, 16) + ' UTC' };
  await writeFile(path.join(opts.out, 'index.html'), contactSheet(opts, results, runIssues, meta));

  const flagged = results.filter((r) => r.issues.length > 0);
  const byKind = {};
  for (const r of flagged) for (const i of r.issues) byKind[i.kind] = (byKind[i.kind] || 0) + 1;
  console.log(`\nshots: ${results.length} pages, ${flagged.length} with problems` +
    (flagged.length ? ` (${Object.entries(byKind).map(([k, n]) => `${k}: ${n}`).join(', ')})` : ''));
  for (const t of runIssues) console.log(`shots: ${t}`);
  console.log(`shots: contact sheet: ${path.join(opts.out, 'index.html')}`);

  const problems = flagged.length > 0 || runIssues.length > 0 || results.length === 0;
  if (problems && opts.noFail) console.log('shots: problems found, exit 0 because of --no-fail');
  process.exit(problems && !opts.noFail ? 1 : 0);
}

main().catch((e) => fail(e.stack || e.message));
