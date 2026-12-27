#!/usr/bin/env node
/**
 * Install the local viewer build into the engine, then prove it is clean.
 *
 * `next build` writes a static export to `viewer/out/`. This script copies it
 * to `../ledger/ui_dist/` (where `ledger/view.py` looks for the bundle) and
 * fails the build if the emitted files contain any cloud-only or Node-only
 * marker. The build is never committed: `out/` is ignored, and
 * `ledger/ui_dist/` ships inside the ledger release artifact.
 */
import { cp, mkdir, readdir, rm, stat } from "node:fs/promises";
import { existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "..");
const outDir = path.join(root, "out");
const targetDir = path.resolve(root, "..", "ledger", "ui_dist");

const REQUIRED = path.join(outDir, "app", "index.html");
if (!existsSync(REQUIRED)) {
  console.error(`✗ no static export at ${outDir} (missing app/index.html)`);
  process.exit(1);
}

// Text files that must never mention a cloud-only or Node-only dependency.
const TEXT_EXT = new Set([".js", ".mjs", ".cjs", ".html", ".css", ".json", ".map"]);

const FORBIDDEN = [
  { label: "supabase", pattern: /supabase/i },
  { label: "server-only", pattern: /server-only/ },
  { label: "node builtin (crypto/fs/path/http)", pattern: /node:(crypto|fs|path|http|https|stream|os)/ },
  { label: "CDN/Google font host", pattern: /(fonts\.googleapis\.com|fonts\.gstatic\.com|cdn\.jsdelivr|unpkg\.com|cdnjs\.cloudflare\.com)/i },
];

// Real outbound references only: an external href/src in HTML/CSS, or a
// runtime fetch/import of an absolute http(s) URL in JS. Bundled error-doc
// links and XML namespaces are not requests.
const EXTERNAL_REFS = [
  { ext: new Set([".html", ".css"]), pattern: /(?:href|src)\s*=\s*["']https?:\/\//i },
  { ext: new Set([".css"]), pattern: /@import\s+(?:url\()?["']?https?:\/\//i },
  { ext: new Set([".js", ".mjs", ".cjs"]), pattern: /(?:fetch|import)\s*\(\s*["']https?:\/\//i },
];

async function walk(dir) {
  const entries = await readdir(dir, { withFileTypes: true });
  const files = [];
  for (const entry of entries) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) files.push(...(await walk(full)));
    else files.push(full);
  }
  return files;
}

function human(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MiB`;
}

const files = await walk(outDir);
const problems = [];
let totalBytes = 0;

for (const file of files) {
  const info = await stat(file);
  totalBytes += info.size;
  if (!TEXT_EXT.has(path.extname(file))) continue;
  const { readFile } = await import("node:fs/promises");
  const text = await readFile(file, "utf8");
  for (const { label, pattern } of FORBIDDEN) {
    if (pattern.test(text)) {
      problems.push(`${path.relative(outDir, file)}: ${label}`);
    }
  }
  const ext = path.extname(file);
  for (const { ext: exts, pattern } of EXTERNAL_REFS) {
    if (exts.has(ext) && pattern.test(text)) {
      problems.push(`${path.relative(outDir, file)}: external reference`);
    }
  }
}

if (problems.length > 0) {
  console.error("✗ local bundle contains cloud-only or non-local markers:");
  for (const p of problems.slice(0, 40)) console.error(`  - ${p}`);
  if (problems.length > 40) console.error(`  … and ${problems.length - 40} more`);
  process.exit(1);
}

await rm(targetDir, { recursive: true, force: true });
await mkdir(targetDir, { recursive: true });
await cp(outDir, targetDir, { recursive: true });

console.log("✓ local viewer build is clean");
console.log(`  output:  ${outDir}`);
console.log(`  engine:  ${targetDir}`);
console.log(`  files:   ${files.length}, ${human(totalBytes)}`);
