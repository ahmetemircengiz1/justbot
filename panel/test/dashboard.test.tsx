/* eslint-disable @typescript-eslint/no-non-null-assertion -- a test reads what it just made; a missing element fails it either way */
// Dashboard (#112, Spec 05 section 6.1): every member reads the last 7 or 30 days; the chart has a table equivalent.
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "../src/App";
import { forgetDashboardWindow } from "../src/pages/Overview";
import { dashboardBody, fakeServer, INSTITUTION, json, OTHER, problem } from "./fakeServer";

const PATH = `/institutions/${INSTITUTION.id}/dashboard`;

function busy(days = 7) {
  const body = dashboardBody({ days });
  const daily = (body.daily as { day: string }[]).map((d, i) => ({ ...d, questions: i === 2 ? 8 : i, answered: i, refused: 0 }));
  return {
    ...body,
    daily,
    questions: 29,
    answered: 18,
    refused: 2,
    interrupted: 1,
    search_only: 4,
    thumbs_up: 3,
    thumbs_down: 1,
    traced: 20,
    cache_hits: 5,
    tokens_in: 12000,
    tokens_out: 3400,
    cost_micro_usd: 1_234_567,
    top_documents: [
      { bot_id: "bot_" + "C".repeat(22), bot_name: "Öğrenci İşleri", title: "Lisans Yönetmeliği <script>x</script>", answers: 7 },
      { bot_id: "bot_" + "C".repeat(22), bot_name: "Öğrenci İşleri", title: "Burs Yönergesi [TCKN]", answers: 2 },
    ],
    budget: { period: "2026-12", used: 24_000_000, reserved: 24_000_000, limit: 30_000_000 },
  };
}

async function noViolations(): Promise<void> {
  const result = await axe.run(document.body, { rules: { "color-contrast": { enabled: false } } });
  expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.html).join(" | ")}`)).toEqual([]);
}

function server(role: "owner" | "editor" | "viewer", extra: Parameters<typeof fakeServer>[0] = {}) {
  return fakeServer({
    "GET /institutions": () => json(200, { items: [{ ...INSTITUTION, role }], next_cursor: null }),
    [`GET ${PATH}`]: (call) => json(200, busy(call.path.includes("days=30") ? 30 : 7)),
    ...extra,
  });
}

function home(s: ReturnType<typeof fakeServer>) {
  window.history.replaceState(null, "", `/admin/i/${INSTITUTION.id}`);
  return render(<App fetch={s.fetch} storage={null} languages={["tr-TR"]} />);
}

const tile = (label: string) => {
  const term = screen.getAllByText(label).find((el) => el.tagName === "DT")!;
  return term.parentElement!;
};

beforeEach(() => {
  window.history.replaceState(null, "", "/admin/");
  forgetDashboardWindow();
});

describe("the dashboard", () => {
  it("shows the window's figures as shares of what they are shares of, and passes axe", async () => {
    const s = server("viewer");
    home(s);
    await screen.findByText("Günlük soru sayısı");
    expect(within(tile("Soru")).getByText("29")).toBeTruthy();
    // 18 of 20 decided answers; the interrupted one is in neither.
    expect(within(tile("Cevaplanan")).getByText("%90")).toBeTruthy();
    expect(within(tile("Cevaplanmayan")).getByText("%10")).toBeTruthy();
    expect(within(tile("Cevaplanmayan")).getByText(/1 cevap yarıda kaldı.*4 cevap yalnız arama sonucuydu: model kullanılamadı ya da bütçe doldu/)).toBeTruthy();
    expect(within(tile("👍 oranı")).getByText("%75")).toBeTruthy();
    expect(within(tile("Önbellek isabeti")).getByText("%25")).toBeTruthy();
    expect(within(tile("Token")).getByText("15.400")).toBeTruthy();
    expect(within(tile("Maliyet")).getByText(/1,23/)).toBeTruthy();
    expect(within(tile("Maliyet")).getByText(/tahmini/)).toBeTruthy();
    const meter = screen.getByRole("meter", { name: "Aylık token bütçesi" });
    expect(meter.getAttribute("value")).toBe("24000000");
    expect(screen.getByText(/2026-12: 24\.000\.000 \/ 30\.000\.000 token \(%80\)/)).toBeTruthy();
    expect(s.calls.some((c) => c.path === `${PATH}?days=7`)).toBe(true);
    await noViolations();
  });

  it("gives the chart a table equivalent, one row per day", async () => {
    const user = userEvent.setup();
    home(server("viewer"));
    const chart = await screen.findByRole("img", { name: "Günlük soru sayısı" });
    expect(chart.getAttribute("aria-describedby")).toBeTruthy();
    expect(document.getElementById(chart.getAttribute("aria-describedby")!)!.textContent).toMatch(/en yüksek gün 8 soru/);
    await user.click(screen.getByText("Tablo olarak göster"));
    const table = screen.getAllByRole("table")[0]!;
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(7);
    expect(within(rows[2]!).getAllByRole("cell").map((c) => c.textContent)).toEqual(["8", "2", "0"]);
    // Bars: one per non-zero day, the busiest one full height.
    expect(chart.querySelectorAll("path.jb-bar")).toHaveLength(6);
    await noViolations();
  });

  it("shows a day's figures on hover", async () => {
    home(server("viewer"));
    const chart = await screen.findByRole("img", { name: "Günlük soru sayısı" });
    const targets = chart.querySelectorAll("rect");
    fireEvent.mouseEnter(targets[2]!);
    expect(screen.getByText("8 soru · 2 cevaplanan · 0 cevaplanmayan")).toBeTruthy();
    fireEvent.mouseLeave(chart);
    expect(screen.queryByText("8 soru · 2 cevaplanan · 0 cevaplanmayan")).toBeNull();
  });

  it("switches to 30 days and keeps the choice when coming back", async () => {
    const user = userEvent.setup();
    const s = server("editor");
    const view = home(s);
    await screen.findByText("Günlük soru sayısı");
    await user.click(screen.getByRole("radio", { name: "Son 30 gün" }));
    await waitFor(() => expect(s.calls.some((c) => c.path === `${PATH}?days=30`)).toBe(true));
    await user.click(await screen.findByText("Tablo olarak göster"));
    await waitFor(() => expect(within(screen.getAllByRole("table")[0]!).getAllByRole("row")).toHaveLength(31));
    view.unmount();
    home(s);
    expect((await screen.findByRole("radio", { name: "Son 30 gün" }) as HTMLInputElement).checked).toBe(true);
  });

  it("renders titles as text and lists the most cited documents", async () => {
    home(server("viewer"));
    await screen.findByText("En çok atıf alan belgeler");
    expect(screen.getByText("Lisans Yönetmeliği <script>x</script>")).toBeTruthy();
    expect(document.querySelector("main script")).toBeNull();
    expect(screen.getByText("Burs Yönergesi [TCKN]")).toBeTruthy();
  });

  it("shows dashes, not zero percent, when there is nothing to divide", async () => {
    home(server("viewer", { [`GET ${PATH}`]: () => json(200, dashboardBody()) }));
    await screen.findByText("Bu dönemde atıf yapılan belge yok.");
    expect(within(tile("Cevaplanan")).getByText("–")).toBeTruthy();
    expect(within(tile("👍 oranı")).getByText("–")).toBeTruthy();
    // No price set: no false "$0.00".
    expect(within(tile("Maliyet")).getByText("–")).toBeTruthy();
    expect(within(tile("Maliyet")).getByText("Token fiyatı tanımlı değil")).toBeTruthy();
    expect(screen.getByRole("img", { name: "Günlük soru sayısı" }).querySelectorAll("path.jb-bar")).toHaveLength(0);
    await noViolations();
  });

  it("says when the budget cannot be read and when it is used up", async () => {
    const view = home(server("viewer", { [`GET ${PATH}`]: () => json(200, dashboardBody({ budget: null })) }));
    expect(await screen.findByText(/Bütçe bilgisi şu an alınamıyor/)).toBeTruthy();
    expect(screen.queryByRole("meter")).toBeNull();
    view.unmount();
    forgetDashboardWindow();
    home(server("viewer", { [`GET ${PATH}`]: () => json(200, dashboardBody({ budget: { period: "2026-12", used: 31, reserved: 31, limit: 30 } })) }));
    expect(await screen.findByText(/Bütçe doldu/)).toBeTruthy();
  });

  it("says the budget is used up once the gate's booked count reaches it, before billing does (review round 3)", async () => {
    home(server("viewer", { [`GET ${PATH}`]: () => json(200, dashboardBody({ budget: { period: "2026-12", used: 29_500_000, reserved: 30_100_000, limit: 30_000_000 } })) }));
    expect(await screen.findByText(/Bütçe doldu/)).toBeTruthy();
    expect(screen.getByText(/Süren çağrılarla birlikte 30\.100\.000 token ayrılmış/)).toBeTruthy();
    expect(screen.getByRole("meter").getAttribute("value")).toBe("29500000");
  });

  it("shows the server's refusal and keeps the rest of the page", async () => {
    home(server("viewer", { [`GET ${PATH}`]: () => problem(503, "service_degraded", "Hizmet geçici olarak kullanılamıyor.") }));
    // A 503 is retried first; the refusal shows once the retries are spent.
    expect((await screen.findByRole("alert", {}, { timeout: 8000 })).textContent).toBe("Hizmet geçici olarak kullanılamıyor.");
    expect(screen.getByRole("heading", { name: INSTITUTION.name })).toBeTruthy();
  }, 15000);

  it("accepts a title the server cut at 200 code points, even of emoji: 400 UTF-16 units (review round 1)", async () => {
    const title = "📘".repeat(200);
    home(server("viewer", { [`GET ${PATH}`]: () => json(200, dashboardBody({ top_documents: [{ bot_id: "bot_" + "C".repeat(22), bot_name: "B", title, answers: 1 }] })) }));
    expect(await screen.findByText(title)).toBeTruthy();
  });

  it("starts another institution from its own window, not the last one's (review round 1)", async () => {
    const user = userEvent.setup();
    const s = fakeServer({ "GET /institutions": () => json(200, { items: [INSTITUTION, OTHER], next_cursor: null }) });
    home(s);
    await screen.findByText("Günlük soru sayısı");
    await user.click(screen.getByRole("radio", { name: "Son 30 gün" }));
    await waitFor(() => expect(s.calls.some((c) => c.path === `${PATH}?days=30`)).toBe(true));
    await user.selectOptions(screen.getByLabelText("Kurum"), OTHER.id);
    await screen.findByRole("heading", { name: OTHER.name });
    await waitFor(() => expect(s.calls.some((c) => c.path === `/institutions/${OTHER.id}/dashboard?days=7`)).toBe(true));
    expect((screen.getByRole("radio", { name: "Son 7 gün" }) as HTMLInputElement).checked).toBe(true);
    expect(s.calls.some((c) => c.path === `/institutions/${OTHER.id}/dashboard?days=30`)).toBe(false);
  });

  it("refuses a malformed answer instead of drawing it", async () => {
    home(server("viewer", { [`GET ${PATH}`]: () => json(200, { ...dashboardBody(), questions: -1 }) }));
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.queryByText("Günlük soru sayısı")).toBeNull();
  });
});
