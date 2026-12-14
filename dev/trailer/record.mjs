#!/usr/bin/env node
// Records a Nadi film frame by frame: the 9:16 trailer (this folder) or the 16:9 demo (../demo).
//
//   node dev/trailer/record.mjs --pw <folder with node_modules/playwright-core> [options]
//
//   --film trailer|demo  which stage to record (default: trailer)
//   --out <file.mp4>     where the silent video goes (default: out/nadi-<film>-silent.mp4 in this folder)
//   --crf <number>       x264 quality of that file, lower is better and bigger (default: 13)
//   --fps <number>       draft at another frame rate, for example 15 (the film is made for 60)
//   --shots 0.5,3,12.4   do not make a video: save these moments (seconds) as PNG files in --dir
//   --dir <folder>       where --shots go (default: out/shots)
//   --to <seconds>       stop early
//   --dsf <1|2>          render at this pixel density and scale down (2 = smoother edges, slower)
//   --hud                burn the time into the corner (for checking)
//   --probe "<js>"       with --shots: print what this expression gives in the stage after the last shot
//
// It serves the page in web/ (with shim.js added) and the two film folders from a local port, opens
// the film's stage.html in headless Chromium, and for every frame asks the stage to move one step
// and takes a picture. Nothing here talks to a real server.

import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const WEB = path.resolve(HERE, "..", "..", "web");
const DEMO = path.resolve(HERE, "..", "demo");
const FILMS = {
  trailer: { page: "/trailer/stage.html", width: 1080, height: 1920 },
  demo: { page: "/demo/stage.html", width: 1920, height: 1080 },
};

const args = process.argv.slice(2);
const opt = (name, def = null) => { const i = args.indexOf("--" + name); return i < 0 ? def : (args[i + 1] && !args[i + 1].startsWith("--") ? args[i + 1] : true); };
const pw = opt("pw") || process.env.NADI_PW;
if (!pw) { console.error("Give --pw <folder that has node_modules/playwright-core>"); process.exit(2); }
const { chromium } = createRequire(path.join(path.resolve(pw), "noop.js"))("playwright-core");

const FILM_NAME = String(opt("film", "trailer"));
const FILM = FILMS[FILM_NAME];
if (!FILM) { console.error(`--film must be one of: ${Object.keys(FILMS).join(", ")}`); process.exit(2); }
const OUT = path.resolve(opt("out", path.join(HERE, "out", `nadi-${FILM_NAME}-silent.mp4`)));
const CRF = String(opt("crf", 13));
const SHOT_DIR = path.resolve(opt("dir", path.join(HERE, "out", "shots")));
const SHOTS = opt("shots") ? String(opt("shots")).split(",").map(Number) : null;
const DSF = Number(opt("dsf", 1));
const TO = opt("to") ? Number(opt("to")) : null;

const MIME = { ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
  ".mjs": "text/javascript; charset=utf-8", ".json": "application/json; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png",
  ".woff2": "font/woff2", ".webmanifest": "application/manifest+json; charset=utf-8", ".txt": "text/plain; charset=utf-8" };

const server = http.createServer((req, res) => {
  const url = new URL(req.url, "http://x");
  let root, rel;
  if (url.pathname.startsWith("/app/")) { root = WEB; rel = url.pathname.slice(5) || "index.html"; }
  else if (url.pathname.startsWith("/trailer/")) { root = HERE; rel = url.pathname.slice(9); }
  else if (url.pathname.startsWith("/demo/")) { root = DEMO; rel = url.pathname.slice(6); }
  else { res.writeHead(404).end(); return; }
  const file = path.resolve(root, decodeURIComponent(rel));
  if (!file.startsWith(root + path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) { res.writeHead(404).end(); return; }
  let body = fs.readFileSync(file);
  if (root === WEB && rel === "index.html") {
    // the only change to the page: the shim goes in before its own scripts
    body = Buffer.from(body.toString("utf8").replace("<script ", '<script src="/trailer/shim.js"></script>\n<script '));
  }
  res.writeHead(200, { "Content-Type": MIME[path.extname(file)] || "application/octet-stream", "Cache-Control": "no-store" });
  res.end(body);
});
await new Promise((r) => server.listen(0, "127.0.0.1", r));
const base = `http://127.0.0.1:${server.address().port}`;

const browser = await chromium.launch({ headless: true, args: ["--force-color-profile=srgb", "--hide-scrollbars", "--font-render-hinting=none"] });
const context = await browser.newContext({
  viewport: { width: FILM.width, height: FILM.height }, deviceScaleFactor: DSF, colorScheme: "dark", timezoneId: "UTC", locale: "en-US",
  reducedMotion: "no-preference",
});
const page = await context.newPage();
const problems = [];
page.on("console", (m) => { if (m.type() === "error" || m.type() === "warning") problems.push(`[${m.type()}] ${m.text()}`); });
page.on("pageerror", (e) => problems.push("[pageerror] " + e.message));
page.on("requestfailed", (r) => problems.push("[requestfailed] " + r.url()));
// at double density the pages need half the enlargement for the same sharpness
const query = [FILM_NAME === "trailer" ? `zp=${DSF >= 2 ? 2 : 4}` : `z=${DSF >= 2 ? 1 : 2}`];
if (opt("hud")) query.push("hud");
if (opt("fps")) query.push(`fps=${Number(opt("fps"))}`);
await page.goto(`${base}${FILM.page}?${query.join("&")}`);
await page.waitForFunction(() => window.__ready === true, null, { timeout: 60000 });
const info = await page.evaluate(() => window.__info);
const total = TO ? Math.min(info.frames, Math.round(TO * info.fps)) : info.frames;

let ff = null;
if (SHOTS) fs.mkdirSync(SHOT_DIR, { recursive: true });
else {
  fs.mkdirSync(path.dirname(OUT), { recursive: true });
  const vf = (DSF !== 1 ? `scale=${FILM.width}:${FILM.height}:flags=lanczos,` : "") + "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p";
  ff = spawn("ffmpeg", ["-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", String(info.fps), "-c:v", "png", "-i", "-",
    "-vf", vf, "-c:v", "libx264", "-preset", "slow", "-crf", CRF, "-profile:v", "high", "-bf", "2",
    "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
    "-movflags", "+faststart", OUT], { stdio: ["pipe", "inherit", "inherit"] });
}
const shotFrames = SHOTS ? new Set(SHOTS.map((s) => Math.round(s * info.fps))) : null;
const lastShot = SHOTS ? Math.max(...shotFrames) : total - 1;

const started = Date.now();
for (let i = 0; i <= Math.min(total - 1, lastShot); i++) {
  await page.evaluate((n) => window.__frame(n), i);
  if (SHOTS) {
    if (shotFrames.has(i)) await page.screenshot({ path: path.join(SHOT_DIR, `t${(i / info.fps).toFixed(2).padStart(5, "0")}.png`), type: "png" });
  } else {
    const png = await page.screenshot({ type: "png" });
    if (!ff.stdin.write(png)) await new Promise((r) => ff.stdin.once("drain", r));
    if (i % 120 === 0) process.stdout.write(`\r  ${(i / info.fps).toFixed(0)} s of ${(total / info.fps).toFixed(0)} s, ${((Date.now() - started) / 1000).toFixed(0)} s spent `);
  }
}
if (opt("probe")) console.log("probe:", JSON.stringify(await page.evaluate(String(opt("probe"))), null, 1));
if (ff) {
  ff.stdin.end();
  await new Promise((r) => ff.on("close", r));
  process.stdout.write(`\nwrote ${OUT}\n`);
}
await browser.close();
server.close();
if (problems.length) { console.log("Problems seen in the page:"); for (const p of [...new Set(problems)].slice(0, 30)) console.log("  " + p); }
else console.log("no page errors");
