/* eslint-disable @typescript-eslint/no-non-null-assertion -- a test reads what it just made; a missing element fails it either way */
// Usage and cost per bot (#161, OPS-080/081): every member reads it under the dashboard; a deleted
// bot is named as such, an unknown price is a dash, never a zero.
import { render, screen, within } from "@testing-library/react";
import axe from "axe-core";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "../src/App";
import { forgetDashboardWindow } from "../src/pages/Overview";
import { fakeServer, INSTITUTION, json, usageBody } from "./fakeServer";

const PATH = `/institutions/${INSTITUTION.id}/usage`;

function figures(questions: number, cost: number | null) {
  return {
    questions,
    answered: questions - 2,
    refused: 2,
    refused_without_llm: 1,
    search_only: 0,
    cache_hits: 1,
    tokens_in: 1000 * questions,
    tokens_out: 100 * questions,
    cost_micro_usd: cost,
    cost_per_question_micro_usd: cost === null ? null : Math.floor(cost / questions),
  };
}

function home(body: Record<string, unknown>) {
  const s = fakeServer({
    "GET /institutions": () => json(200, { items: [{ ...INSTITUTION, role: "viewer" }], next_cursor: null }),
    [`GET ${PATH}`]: () => json(200, body),
  });
  window.history.replaceState(null, "", `/admin/i/${INSTITUTION.id}`);
  render(<App fetch={s.fetch} storage={null} languages={["tr-TR"]} />);
  return s;
}

beforeEach(() => {
  window.history.replaceState(null, "", "/admin/");
  forgetDashboardWindow();
});

describe("the usage report", () => {
  it("lists each bot with its unit economics and a total row, and passes axe", async () => {
    home(
      usageBody({
        computed_at: "2026-12-07T08:00:00Z",
        totals: figures(12, 3_000_000),
        bots: [
          { bot_id: "bot_" + "C".repeat(22), bot_name: "Öğrenci İşleri <b>x</b>", ...figures(10, 2_500_000) },
          { bot_id: null, bot_name: null, ...figures(2, 500_000) },
        ],
      }),
    );
    await screen.findByText("Bot bazında kullanım ve maliyet");
    const table = (await screen.findByText("Öğrenci İşleri <b>x</b>")).closest("table")!;
    const rows = within(table).getAllByRole("row");
    expect(within(rows[1]!).getByRole("rowheader").textContent).toBe("Öğrenci İşleri <b>x</b>");
    expect(within(rows[1]!).getByText("10")).toBeTruthy();
    expect(within(rows[1]!).getAllByText("%10")).toHaveLength(2); // 1 hit and 1 refusal without the LLM of 10 answers
    expect(within(rows[1]!).getByText(/2,50/)).toBeTruthy();
    expect(within(rows[2]!).getByRole("rowheader").textContent).toBe("Silinmiş bot");
    expect(within(rows[3]!).getByRole("rowheader").textContent).toBe("Toplam");
    expect(within(rows[3]!).getByText(/3,00/)).toBeTruthy();
    const result = await axe.run(document.body, { rules: { "color-contrast": { enabled: false } } });
    expect(result.violations.map((v) => v.id)).toEqual([]);
  });

  it("shows a dash for a cost without a price, and says when nothing is computed yet", async () => {
    home(usageBody({ computed_at: "2026-12-07T08:00:00Z", totals: figures(4, null), bots: [{ bot_id: "bot_" + "D".repeat(22), bot_name: "Kütüphane", ...figures(4, null) }] }));
    const row = (await screen.findByText("Kütüphane")).closest("tr")!;
    expect(within(row).getAllByText("–")).toHaveLength(2);
  });

  it("says when nothing is computed yet", async () => {
    home(usageBody());
    expect(await screen.findByText("Bu dönem için henüz hesaplanmış kullanım yok.")).toBeTruthy();
  });
});
