// Builds the hosted chat page into the backend's static folder (served by app/routers/hosted_page.py).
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
