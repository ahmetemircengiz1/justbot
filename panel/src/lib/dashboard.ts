// Pure helpers of the dashboard: shares, money and the bar geometry of the daily chart.

/** part / whole, or null when there is nothing to divide (shown as a dash, never as 0 %). */
export function share(part: number, whole: number): number | null {
  if (!Number.isFinite(part) || !Number.isFinite(whole) || whole <= 0 || part < 0) return null;
  return Math.min(1, part / whole);
}

/** A share as a percentage; a dash when there is none. */
export function percent(value: number | null, locale: string): string {
  if (value === null) return "–";
  return new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 1 }).format(value);
}

/** Micro-dollars as dollars: cents are enough above a dollar, small sums keep four decimals. */
export function dollars(micro: number, locale: string): string {
  const value = micro / 1_000_000;
  const digits = value !== 0 && value < 1 ? 4 : 2;
  return new Intl.NumberFormat(locale, { style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: digits }).format(value);
}

export interface Bar {
  x: number;
  y: number;
  width: number;
  height: number;
}

/** One bar per value, left to right, anchored to the baseline at `height`; the largest value
 * fills the height. A 2px gap separates bars (none when a slot is too narrow for one); a zero
 * gets no bar (height 0). Every bar stays inside its slot. */
export function bars(values: readonly number[], width: number, height: number, gap = 2): Bar[] {
  if (values.length === 0 || width <= 0 || height <= 0) return [];
  const top = Math.max(0, ...values.map((v) => (Number.isFinite(v) && v > 0 ? v : 0)));
  const slot = width / values.length;
  const barWidth = slot - gap >= 1 ? slot - gap : slot; // too narrow for a gap: bars touch
  return values.map((v, i) => {
    const h = top > 0 && Number.isFinite(v) && v > 0 ? (v / top) * height : 0;
    return { x: i * slot + (slot - barWidth) / 2, y: height - h, width: barWidth, height: h };
  });
}
