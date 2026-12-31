// Guard: every rule in a dashboard's own stylesheet is scoped under a class that only that page uses.
//
// Why: each dashboard's CSS ships in a lazy chunk, and once a page has been opened its CSS stays in the document
// for the rest of the session. A page rule whose selector can match elements on another screen (a bare `.sn`, a
// shared `tl-` prefix, a `.st-armed`) therefore leaks into that screen, and only after the page was visited, so
// the bug depends on visit order. Scoping every selector under a page-exclusive class makes that impossible.
//
// A class is exclusive to page P when no other stylesheet uses it in any selector and, if it contains a hyphen,
// no non-test .ts/.tsx file outside P's folder uses it as a whole word.
//
// Limitation: an unhyphenated root (`.hb`, `.it`) is checked against other stylesheets only; words like `tr` or
// `el` are too common in code to scan for. An unhyphenated root that another component uses as a className with
// no CSS of its own is not caught.

import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative, sep } from "node:path";
import { describe, expect, it } from "vitest";

const SRC = join(__dirname, "..", "..");
const DASH = join(SRC, "dashboards");

function walk(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    if (name === "node_modules") continue;
    const p = join(dir, name);
    if (statSync(p).isDirectory()) walk(p, out);
    else out.push(p);
  }
  return out;
}

const rel = (p: string) => relative(SRC, p).split(sep).join("/");

/** The page slug when `file` is src/dashboards/<slug>/*.css (exactly one folder below dashboards/), else null. */
function pageOf(file: string): string | null {
  const parts = relative(DASH, file).split(sep);
  return !relative(DASH, file).startsWith("..") && parts.length === 2 ? parts[0] : null;
}

/** The dashboards/<slug> folder a file sits under (any depth), else null. */
function folderOf(file: string): string | null {
  const r = relative(DASH, file);
  return r.startsWith("..") ? null : r.split(sep)[0];
}

/** Every selector (comma-split, whitespace-collapsed) in a stylesheet, minus keyframe bodies. */
function selectorsOf(css: string): string[] {
  let s = css.replace(/\/\*[\s\S]*?\*\//g, "");
  // Drop @keyframes blocks (one nested brace level).
  s = s.replace(/@(?:-\w+-)?keyframes[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}/g, "");
  // Unwrap @media / @supports openers so their inner rules read as top-level.
  s = s.replace(/@(?:media|supports)[^{]*\{/g, "");
  const out: string[] = [];
  const re = /([^{}]+)\{[^{}]*\}/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(s))) {
    for (const part of m[1].split(",")) {
      const sel = part.replace(/\s+/g, " ").trim();
      if (sel && !sel.startsWith("@")) out.push(sel);
    }
  }
  return out;
}

const classesOf = (sel: string): string[] => [...sel.matchAll(/\.(-?[_a-zA-Z][\w-]*)/g)].map((m) => m[1]);

const files = walk(SRC);
const cssFiles = files.filter((f) => f.endsWith(".css"));
const codeFiles = files.filter(
  (f) => /\.tsx?$/.test(f) && !/\.test\.tsx?$/.test(f) && !f.includes(`${sep}__tests__${sep}`),
);

const perSheet = new Map<string, Set<string>>(); // css file -> classes used in any of its selectors
const sheetSelectors = new Map<string, string[]>();
for (const f of cssFiles) {
  const sels = selectorsOf(readFileSync(f, "utf8"));
  sheetSelectors.set(f, sels);
  perSheet.set(f, new Set(sels.flatMap(classesOf)));
}

// the folder is worked out once per file: `relative` per class and file took most of this test's time
const codeText = codeFiles.map((f) => ({ f, folder: folderOf(f), text: readFileSync(f, "utf8") }));
const wordCache = new Map<string, Set<string>>();
function wordsOf(f: string, text: string): Set<string> {
  let w = wordCache.get(f);
  if (!w) {
    w = new Set(text.match(/[\w-]+/g) ?? []);
    wordCache.set(f, w);
  }
  return w;
}

/** Where else (other stylesheets, other code) the class is used, for page `page` whose sheet is `own`. Remembered
 *  per sheet and class: a page's root class sits in most of its selectors. */
const clashCache = new Map<string, string[]>();
function clashes(cls: string, own: string, page: string): string[] {
  const key = `${own} ${cls}`;
  const known = clashCache.get(key);
  if (known) return known;
  const where: string[] = [];
  clashCache.set(key, where);
  for (const [f, set] of perSheet) if (f !== own && set.has(cls)) where.push(rel(f));
  if (cls.includes("-")) {
    for (const { f, folder, text } of codeText) {
      if (folder === page) continue; // the page's own code
      if (wordsOf(f, text).has(cls)) where.push(rel(f));
    }
  }
  return where;
}

describe("page stylesheets stay scoped", () => {
  it("scopes every selector under a class no other stylesheet or component uses", () => {
    const failures: string[] = [];
    for (const [file, sels] of sheetSelectors) {
      const page = pageOf(file);
      if (!page) continue;
      for (const sel of sels) {
        const cls = classesOf(sel);
        const exclusive = cls.some((c) => clashes(c, file, page).length === 0);
        if (exclusive) continue;
        const also = [...new Set(cls.flatMap((c) => clashes(c, file, page)))];
        failures.push(`${page}: ${sel} (clashing classes also in: ${also.join(", ") || "none: no class in the selector"})`);
      }
    }
    expect(failures).toEqual([]);
  });
});
