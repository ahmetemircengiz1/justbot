// The one place the panel turns text into markup (frontend rules, SEC-026): the preview of an
// institution note (Spec 02, tier 1). The note subset is small Markdown (headings, paragraphs,
// lists, quotes, code, emphasis, links); the server refuses raw HTML, images and links other than
// http(s)/mailto/tel (services/content/sources.py: check_note_markdown). This renderer builds DOM
// nodes directly: no HTML string is ever parsed, so anything that looks like markup shows as text.
// It is a preview, not the indexer: what gets searched is what the backend parses.

const ALLOWED_LINK = /^(https?:\/\/|mailto:|tel:)/i;
// Linear on any line: the closing "#"s are stripped with string operations, not backtracking.
const HEADING = /^(#{1,6})\s+(.*)$/s;
const BULLET = /^\s{0,3}[-*+]\s+(.*)$/s;
const ORDERED = /^\s{0,3}\d{1,9}[.)]\s+(.*)$/s;
const QUOTE = /^\s{0,3}>\s?(.*)$/s;
const FENCE = /^\s{0,3}(```|~~~)/;
const RULE = /^\s{0,3}([-*_])(\s*\1){2,}\s*$/;
const ESCAPABLE = new Set("\\`*_{}[]()#+-.!>~|");

// Quotes nest at most this deep; deeper markers stay as text (each level re-reads its lines, so an
// unbounded depth would mean unbounded recursion on a line of ">").
export const MAX_QUOTE_DEPTH = 8;

/** The note as nodes, appended to a fresh fragment. */
export function renderNote(doc: Document, markdown: string): DocumentFragment {
  return blocks(doc, markdown, 0);
}

function blocks(doc: Document, markdown: string, depth: number): DocumentFragment {
  const out = doc.createDocumentFragment();
  const lines = markdown.replace(/\r\n?/g, "\n").split("\n");
  let i = 0;
  while (i < lines.length) {
    const line = lines[i] ?? "";
    if (line.trim() === "") {
      i += 1;
      continue;
    }
    if (FENCE.test(line)) {
      const fence = (FENCE.exec(line)?.[1] ?? "```").slice(0, 3);
      const code: string[] = [];
      i += 1;
      while (i < lines.length && !(lines[i] ?? "").trimStart().startsWith(fence)) {
        code.push(lines[i] ?? "");
        i += 1;
      }
      i += 1; // the closing fence (or the end)
      const pre = doc.createElement("pre");
      const el = doc.createElement("code");
      el.textContent = code.join("\n");
      pre.appendChild(el);
      out.appendChild(pre);
      continue;
    }
    const heading = HEADING.exec(line);
    if (heading) {
      const h = doc.createElement(`h${Math.min(6, (heading[1] ?? "#").length + 2)}`); // under the page's own h1/h2
      h.appendChild(inline(doc, headingText(heading[2] ?? "")));
      out.appendChild(h);
      i += 1;
      continue;
    }
    if (RULE.test(line)) {
      out.appendChild(doc.createElement("hr"));
      i += 1;
      continue;
    }
    if (depth < MAX_QUOTE_DEPTH && QUOTE.test(line)) {
      const quoted: string[] = [];
      while (i < lines.length && QUOTE.test(lines[i] ?? "")) {
        quoted.push(QUOTE.exec(lines[i] ?? "")?.[1] ?? "");
        i += 1;
      }
      const block = doc.createElement("blockquote");
      block.appendChild(blocks(doc, quoted.join("\n"), depth + 1));
      out.appendChild(block);
      continue;
    }
    const listKind = BULLET.test(line) ? BULLET : ORDERED.test(line) ? ORDERED : null;
    if (listKind) {
      const list = doc.createElement(listKind === BULLET ? "ul" : "ol");
      while (i < lines.length && listKind.test(lines[i] ?? "")) {
        const item = doc.createElement("li");
        item.appendChild(inline(doc, listKind.exec(lines[i] ?? "")?.[1] ?? ""));
        list.appendChild(item);
        i += 1;
      }
      out.appendChild(list);
      continue;
    }
    const paragraph: string[] = [];
    while (i < lines.length) {
      const next = lines[i] ?? "";
      // The first line always joins (a block it starts was ruled out above), so the loop moves on.
      if (paragraph.length > 0 && (next.trim() === "" || HEADING.test(next) || FENCE.test(next) || (depth < MAX_QUOTE_DEPTH && QUOTE.test(next)) || BULLET.test(next) || ORDERED.test(next) || RULE.test(next))) break;
      paragraph.push(next.trim());
      i += 1;
    }
    const p = doc.createElement("p");
    p.appendChild(inline(doc, paragraph.join(" ")));
    out.appendChild(p);
  }
  return out;
}

/** A heading's text without the optional closing run of "#" (CommonMark: it must follow a space). */
function headingText(text: string): string {
  const trimmed = text.trimEnd();
  const stripped = trimmed.replace(/#+$/, "");
  if (stripped === "") return "";
  return stripped === trimmed || /\s$/.test(stripped) ? stripped.trimEnd() : trimmed;
}

/** Emphasis, code and links inside a block; everything else is text. */
function inline(doc: Document, text: string): DocumentFragment {
  const out = doc.createDocumentFragment();
  let buffer = "";
  const flush = () => {
    if (buffer) out.appendChild(doc.createTextNode(buffer));
    buffer = "";
  };
  let i = 0;
  while (i < text.length) {
    const ch = text[i] ?? "";
    if (ch === "\\" && ESCAPABLE.has(text[i + 1] ?? "")) {
      buffer += text[i + 1];
      i += 2;
      continue;
    }
    if (ch === "`") {
      const end = text.indexOf("`", i + 1);
      if (end > i) {
        flush();
        const code = doc.createElement("code");
        code.textContent = text.slice(i + 1, end);
        out.appendChild(code);
        i = end + 1;
        continue;
      }
    }
    if ((ch === "*" || ch === "_") && text[i + 1] === ch) {
      const end = text.indexOf(ch + ch, i + 2);
      if (end > i + 2) {
        flush();
        const strong = doc.createElement("strong");
        strong.appendChild(inline(doc, text.slice(i + 2, end)));
        out.appendChild(strong);
        i = end + 2;
        continue;
      }
    }
    if (ch === "*" || ch === "_") {
      const end = text.indexOf(ch, i + 1);
      if (end > i + 1 && text[i + 1] !== " ") {
        flush();
        const em = doc.createElement("em");
        em.appendChild(inline(doc, text.slice(i + 1, end)));
        out.appendChild(em);
        i = end + 1;
        continue;
      }
    }
    if (ch === "[") {
      const close = text.indexOf("](", i + 1);
      const end = close > i ? closingParen(text, close + 2) : -1;
      if (close > i && end > close) {
        const label = text.slice(i + 1, close);
        const target = text.slice(close + 2, end).trim();
        flush();
        if (ALLOWED_LINK.test(target)) {
          const a = doc.createElement("a");
          a.setAttribute("href", target);
          a.setAttribute("rel", "noopener noreferrer nofollow");
          a.setAttribute("target", "_blank");
          a.appendChild(inline(doc, label));
          out.appendChild(a);
        } else {
          out.appendChild(inline(doc, label)); // a refused target: the label stays, as text
        }
        i = end + 1;
        continue;
      }
    }
    buffer += ch;
    i += 1;
  }
  flush();
  return out;
}

// The server's note rules, checked before sending (the server checks again).
const RAW_HTML = /<[A-Za-z!?/]/;
const IMAGE = /!\[/;
/** The ")" that closes a link target, allowing balanced parentheses inside it (CommonMark). */
function closingParen(text: string, from: number): number {
  let depth = 0;
  for (let j = from; j < text.length; j += 1) {
    const c = text[j];
    if (c === "\\") j += 1;
    else if (c === "(") depth += 1;
    else if (c === ")") {
      if (depth === 0) return j;
      depth -= 1;
    }
  }
  return -1;
}

const INLINE_LINK = /\]\(\s*<?([^)\s>]*)/g;
const REFERENCE_LINK = /\]:[ \t]*(?:\r?\n[ \t]*)?<?([^\s>]*)/g;

export type NoteProblem = "rawHtml" | "image" | "linkScheme";

/** What the server would refuse in a note body, or null. */
export function noteProblem(markdown: string): NoteProblem | null {
  if (RAW_HTML.test(markdown)) return "rawHtml";
  if (IMAGE.test(markdown)) return "image";
  for (const pattern of [INLINE_LINK, REFERENCE_LINK]) {
    for (const match of markdown.matchAll(pattern)) {
      const target = (match[1] ?? "").toLowerCase();
      if (!/^(https?:\/\/|mailto:|tel:)/.test(target)) return "linkScheme";
    }
  }
  return null;
}
