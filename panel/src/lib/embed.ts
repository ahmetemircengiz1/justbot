// The embed snippet and the direct link's QR code (#110, Spec 05 section 5.1, API-033, API-070).
import qrcode from "qrcode-generator";

/** Text for a double-quoted HTML attribute: nothing in it can end the attribute or the tag. */
export function attribute(value: string): string {
  return value.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

/** The script tag an institution puts on its pages: the released loader, pinned by its integrity. */
export function embedSnippet(loader: { script_url: string; integrity: string }, widgetId: string, key: string): string {
  return (
    `<script src="${attribute(loader.script_url)}"\n` +
    `        integrity="${attribute(loader.integrity)}" crossorigin="anonymous"\n` +
    `        data-widget="${attribute(widgetId)}" data-key="${attribute(key)}" async></script>`
  );
}

/** The QR code's dark modules, row by row (error correction M: a printed code survives a smudge). */
export function qrModules(text: string): boolean[][] {
  const code = qrcode(0, "M");
  code.addData(text, "Byte");
  code.make();
  const size = code.getModuleCount();
  return Array.from({ length: size }, (_, row) => Array.from({ length: size }, (_, col) => code.isDark(row, col)));
}

/** One SVG path drawing every dark module, offset by the quiet zone (4 modules). */
export function qrPath(modules: boolean[][], quiet = 4): string {
  const parts: string[] = [];
  modules.forEach((row, y) =>
    row.forEach((dark, x) => {
      if (dark) parts.push(`M${x + quiet} ${y + quiet}h1v1h-1z`);
    }),
  );
  return parts.join("");
}
