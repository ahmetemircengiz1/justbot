// Builds the hosted chat page (served by app/routers/hosted_page.py) and the widget.js loader
// (served by app/routers/widget_loader.py) into the backend's static folder.
// The output is committed: the backend image needs no Node, and CI rebuilds it and fails on any
// difference, so what is served is always what this source builds.
import { build } from "esbuild";
import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { gzipSync } from "node:zlib";

const OUT = "../backend/app/static/chat";
const BUDGET_GZIP = 60 * 1024; // API-040

const result = await build({
  entryPoints: ["src/main.ts"],
  bundle: true,
  minify: true,
  format: "iife",
  target: ["es2020"],
  write: false,
  legalComments: "none",
  charset: "utf8",
});
const js = result.outputFiles[0].contents;
// LF whatever the checkout did, so the name is the same on every machine.
const css = Buffer.from(readFileSync("src/app.css", "utf8").replace(/\r\n/g, "\n"));

const hash = (bytes) => createHash("sha256").update(bytes).digest("hex").slice(0, 16);
mkdirSync(OUT, { recursive: true });
for (const name of readdirSync(OUT)) {
  if (/^app\.[0-9a-f]{16}\.(js|css)$/.test(name)) rmSync(`${OUT}/${name}`);
}
const files = { js: `app.${hash(js)}.js`, css: `app.${hash(css)}.css` };
writeFileSync(`${OUT}/${files.js}`, js);
writeFileSync(`${OUT}/${files.css}`, css);
writeFileSync(`${OUT}/manifest.json`, JSON.stringify(files, null, 2) + "\n");

const gzipped = gzipSync(Buffer.concat([Buffer.from(js), css])).length;
console.log(`hosted page: ${files.js} + ${files.css}, ${gzipped} bytes gzip (budget ${BUDGET_GZIP})`);
if (gzipped > BUDGET_GZIP) {
  console.error("hosted page over its size budget (API-040)");
  process.exit(1);
}

// widget.js (API-030): one file per version at /widget/<version>/widget.js, pinned by the embedder
// with SRI (SEC-103). Its sha384 goes into the manifest the backend checks every file against.
// loader-release.json names the version being built and pins each released one: a released
// version's file may never change (every snippet's `integrity` would stop matching), so a build
// that would change it fails here and the change has to ship as a new version. Older versions'
// files and manifest entries are kept as they are.
const LOADER_OUT = "../backend/app/static/loader";
const LOADER_BUDGET_GZIP = 10 * 1024;
const release = JSON.parse(readFileSync("loader-release.json", "utf8"));
if (!/^v[1-9][0-9]{0,2}$/.test(release.current)) {
  console.error("loader-release.json: current must look like v1");
  process.exit(1);
}
const loader = await build({
  entryPoints: ["src/loader/index.ts"],
  bundle: true,
  minify: true,
  format: "iife",
  target: ["es2020"],
  write: false,
  legalComments: "none",
  charset: "utf8",
});
const loaderJs = loader.outputFiles[0].contents;
const integrity = "sha384-" + createHash("sha384").update(loaderJs).digest("base64");
const pinned = release.released?.[release.current];
if (pinned && pinned !== integrity) {
  console.error(`widget.js ${release.current} is released (${pinned}) and this build differs: ship it as a new version`);
  process.exit(1);
}
let loaderManifest = {};
try {
  loaderManifest = JSON.parse(readFileSync(`${LOADER_OUT}/manifest.json`, "utf8"));
} catch {
  loaderManifest = {};
}
mkdirSync(`${LOADER_OUT}/${release.current}`, { recursive: true });
writeFileSync(`${LOADER_OUT}/${release.current}/widget.js`, loaderJs);
// `released` tells the backend the version is pinned; production refuses to start with one that
// is not (app/routers/widget_loader.py), so the first live snippet can only carry a frozen file.
loaderManifest[release.current] = { file: `${release.current}/widget.js`, integrity, released: pinned === integrity };
const ordered = Object.fromEntries(Object.entries(loaderManifest).sort(([a], [b]) => Number(a.slice(1)) - Number(b.slice(1))));
writeFileSync(`${LOADER_OUT}/manifest.json`, JSON.stringify(ordered, null, 2) + "\n");
const loaderGzip = gzipSync(loaderJs).length;
console.log(`loader: ${release.current}/widget.js ${integrity}, ${loaderGzip} bytes gzip (budget ${LOADER_BUDGET_GZIP})`);
if (loaderGzip > LOADER_BUDGET_GZIP) {
  console.error("widget.js over its size budget (API-030)");
  process.exit(1);
}
