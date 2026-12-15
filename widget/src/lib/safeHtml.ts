// The one place a bot answer becomes page content (SEC-024, SEC-026).
//
// The server sends Markdown in a small grammar (backend/app/services/guard/sanitizer.py): bold
// and italic, lists, line breaks, links to allowed https targets, citation brackets ("[S1]") and
// masks ("[TELEFON]"); every other Markdown or HTML character arrives backslash-escaped. This
// renderer reads exactly that grammar and builds DOM nodes from it: no HTML string is ever
// parsed, so markup in an answer can only ever show as text. As the contract asks, nothing that
// merely looks like an address becomes a link (no autolink literals): only "[text](https://...)".

const PUNCTUATION = new Set("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~");
const LIST_ITEM = /^(\s{0,3})([-*+]|(\d{1,9})[.)])\s+(.*)$/;
const CITATION = /^S\d+/;
const CITED_ID = /S(\d+)(?:\s*[-–]\s*S?(\d+))?/g;
const MAX_RANGE = 20; // "[S1-S9999]" is no list of sources

export type Cite = (id: string) => Node | null;

/** The answer as nodes; `cite` makes the badge for a source id ("S1") or null for an unknown one. */
export function renderAnswer(doc: Document, text: string, cite: Cite): DocumentFragment {
  const out = doc.createDocumentFragment();
  const lines = text.replace(/\r\n?/g, "\n").split("\n");
  let paragraph: string[] = [];
  let list: { ordered: boolean; el: HTMLElement; item: HTMLElement | null } | null = null;

  const flushParagraph = () => {
    if (paragraph.length === 0) return;
    const p = doc.createElement("p");
    paragraph.forEach((line, i) => {
      if (i > 0) p.appendChild(doc.createElement("br"));
      p.appendChild(inline(doc, line, cite, false));
    });
    out.appendChild(p);
    paragraph = [];
  };
  const flushList = () => {
    if (list) out.appendChild(list.el);
    list = null;
  };

  for (const line of lines) {
    const item = LIST_ITEM.exec(line);
    if (item) {
      flushParagraph();
      const ordered = item[3] !== undefined;
      if (!list || list.ordered !== ordered) {
        flushList();
        const el: HTMLElement = doc.createElement(ordered ? "ol" : "ul");
        if (ordered && item[3] !== "1") el.setAttribute("start", String(Number(item[3])));
        list = { ordered, el, item: null };
      }
      const li = doc.createElement("li");
      li.appendChild(inline(doc, item[4] ?? "", cite, false));
      list.el.appendChild(li);
      list.item = li;
      continue;
    }
    if (line.trim() === "") {
      flushParagraph();
      flushList();
      continue;
    }
    if (list && list.item && /^\s+\S/.test(line)) {
      // An indented line goes on with the item above it.
      list.item.appendChild(doc.createElement("br"));
      list.item.appendChild(inline(doc, line.trim(), cite, false));
      continue;
    }
    flushList();
    paragraph.push(line.trim());
  }
  flushParagraph();
  flushList();
  return out;
}

function inline(doc: Document, text: string, cite: Cite, inLink: boolean): DocumentFragment {
  const out = doc.createDocumentFragment();
  let buffer = "";
  const flush = () => {
    if (buffer) out.appendChild(doc.createTextNode(buffer));
    buffer = "";
  };
  let i = 0;
  while (i < text.length) {
    const ch = text[i] as string;
    if (ch === "\\" && i + 1 < text.length && PUNCTUATION.has(text[i + 1] as string)) {
      buffer += text[i + 1];
      i += 2;
      continue;
    }
    if (ch === "[") {
      const close = closing(text, i + 1, "]");
      if (close !== -1) {
        const label = text.slice(i + 1, close);
        if (!inLink && text[close + 1] === "(") {
          const end = closing(text, close + 2, ")");
          if (end !== -1) {
            flush();
            out.appendChild(link(doc, label, unescape(text.slice(close + 2, end)), cite));
            i = end + 1;
            continue;
          }
        }
        if (CITATION.test(label)) {
          const badges = citations(doc, label, cite);
          if (badges) {
            flush();
            out.appendChild(badges);
            i = close + 1;
            continue;
          }
        }
      }
      buffer += ch;
      i += 1;
      continue;
    }
    if (ch === "*" || ch === "_") {
      const run = text[i + 1] === ch ? 2 : 1;
      const end = emphasisEnd(text, i, ch, run);
      if (end !== -1) {
        flush();
        const el = doc.createElement(run === 2 ? "strong" : "em");
        el.appendChild(inline(doc, text.slice(i + run, end), cite, inLink));
        out.appendChild(el);
        i = end + run;
        continue;
      }
      buffer += text.slice(i, i + run);
      i += run;
      continue;
    }
    buffer += ch;
    i += 1;
  }
  flush();
  return out;
}

/** The index of the unescaped `close` after `from`, or -1. */
function closing(text: string, from: number, close: string): number {
  for (let j = from; j < text.length; j++) {
    if (text[j] === "\\") {
      j++;
      continue;
    }
    if (text[j] === "\n") return -1;
    if (text[j] === close) return j;
  }
  return -1;
}

const WORD = /[\p{L}\p{N}]/u;
const SPACE = /\s/u;

/** Where a run of `run` `ch` opened at `start` closes, or -1 (then it is literal text). */
function emphasisEnd(text: string, start: number, ch: string, run: number): number {
  const after = text[start + run];
  if (after === undefined || SPACE.test(after)) return -1;
  if (ch === "_" && start > 0 && WORD.test(text[start - 1] as string)) return -1; // inside a word
  // From the first inner character, so an escape right after the opener is seen as one.
  for (let j = start + run; j < text.length; j++) {
    if (text[j] === "\\") {
      j++;
      continue;
    }
    if (text[j] !== ch || j === start + run) continue; // a closer needs some content first
    const runHere = text[j + 1] === ch ? 2 : 1;
    if (runHere !== run) {
      if (runHere === 2) j++;
      continue;
    }
    const before = text[j - 1] as string;
    const next = text[j + run];
    if (SPACE.test(before)) continue;
    if (ch === "_" && next !== undefined && WORD.test(next)) continue;
    return j;
  }
  return -1;
}

function unescape(text: string): string {
  return text.replace(/\\([!-/:-@[-`{-~])/g, "$1");
}

/** An https link to a public host; anything else keeps only its text. */
export function safeUrl(raw: string): string | null {
  const trimmed = raw.trim();
  if (!/^https:\/\//.test(trimmed) || /\s/.test(trimmed)) return null;
  let url: URL;
  try {
    url = new URL(trimmed);
  } catch {
    return null;
  }
  if (url.protocol !== "https:" || url.username || url.password || url.port) return null;
  return url.href;
}

function link(doc: Document, label: string, target: string, cite: Cite): Node {
  const content = inline(doc, label, cite, true);
  const href = safeUrl(target);
  if (href === null) return content;
  const a = doc.createElement("a");
  a.setAttribute("href", href);
  a.setAttribute("rel", "noopener noreferrer nofollow");
  a.setAttribute("target", "_blank");
  a.setAttribute("referrerpolicy", "no-referrer");
  a.appendChild(content);
  return a;
}

/** The badges of "[S1, S3]", "[S1-S3]" or "[S1, madde 4]"; null when none is a known source. */
function citations(doc: Document, label: string, cite: Cite): DocumentFragment | null {
  const ids: string[] = [];
  for (const m of label.matchAll(CITED_ID)) {
    const first = Number(m[1]);
    const last = m[2] !== undefined ? Number(m[2]) : first;
    if (last < first || last - first > MAX_RANGE) continue;
    for (let n = first; n <= last; n++) {
      const id = `S${n}`;
      if (!ids.includes(id)) ids.push(id);
    }
  }
  const out = doc.createDocumentFragment();
  for (const id of ids) {
    const badge = cite(id);
    if (badge) out.appendChild(badge);
  }
  return out.childNodes.length > 0 ? out : null;
}
