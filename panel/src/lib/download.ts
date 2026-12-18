import type { Download } from "../api/client";

/** Hands a fetched file to the browser as a download (never rendered as a page, SEC-072). The
 * server's name comes first: it carries the right extension. */
export function saveDownload(download: Download, fallback: string): void {
  const url = URL.createObjectURL(download.blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = download.filename ?? fallback;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}
