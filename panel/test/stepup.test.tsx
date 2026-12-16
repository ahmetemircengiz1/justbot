import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import { Api, ApiError } from "../src/api/client";
import { useStepUp } from "../src/components/StepUp";
import { Ctx } from "../src/context";
import { messages } from "../src/i18n";
import { empty, fakeServer, problem } from "./fakeServer";

function Harness({ action }: { action: () => Promise<string> }) {
  const [run, dialog] = useStepUp();
  const [result, setResult] = useState("");
  return (
    <>
      <button type="button" onClick={() => run(action).then(setResult, (e: unknown) => setResult(e instanceof ApiError ? e.code : "?"))}>
        go
      </button>
      <output>{result}</output>
      {dialog}
    </>
  );
}

describe("step-up (SEC-045)", () => {
  it("asks for a fresh code when the server wants one, then runs the action again", async () => {
    const user = userEvent.setup();
    const server = fakeServer({ "POST /auth/mfa/step-up": () => empty() });
    const api = new Api({ fetch: server.fetch, lang: "tr", onSignedOut: () => undefined });
    let calls = 0;
    const action = async () => {
      calls += 1;
      if (calls === 1) throw new ApiError(403, "step_up_required");
      return "done";
    };
    render(
      <Ctx.Provider value={{ api, t: messages.tr, lang: "tr", setLang: () => undefined }}>
        <Harness action={action} />
      </Ctx.Provider>,
    );
    await user.click(screen.getByRole("button", { name: "go" }));
    expect(await screen.findByRole("heading", { name: "Kimliğinizi yeniden doğrulayın" })).toBeTruthy();
    await user.type(screen.getByLabelText("Doğrulama kodu"), "123456");
    await user.click(screen.getByRole("button", { name: "Doğrula" }));
    expect((await screen.findByText("done")).tagName).toBe("OUTPUT");
    expect(calls).toBe(2);
    expect(server.calls.map((c) => c.body)).toEqual([{ code: "123456" }]);
  });

  it("settles every waiting action: a code runs them all again, leaving the screen ends them (review round 2)", async () => {
    const user = userEvent.setup();
    const server = fakeServer({ "POST /auth/mfa/step-up": () => empty() });
    const api = new Api({ fetch: server.fetch, lang: "tr", onSignedOut: () => undefined });
    const ctx = { api, t: messages.tr, lang: "tr" as const, setLang: () => undefined };
    const attempts = { a: 0, b: 0 };
    const guarded = (name: "a" | "b") => async () => {
      attempts[name] += 1;
      if (attempts[name] === 1) throw new ApiError(403, "step_up_required");
      return name;
    };
    const outcomes: string[] = [];
    function Two() {
      const [run, dialog] = useStepUp();
      return (
        <>
          <button type="button" onClick={() => { void run(guarded("a")).then((v) => outcomes.push(v)); void run(guarded("b")).then((v) => outcomes.push(v)); }}>
            both
          </button>
          {dialog}
        </>
      );
    }
    const { unmount } = render(<Ctx.Provider value={ctx}><Two /></Ctx.Provider>);
    await user.click(screen.getByRole("button", { name: "both" }));
    await user.type(await screen.findByLabelText("Doğrulama kodu"), "123456");
    await user.click(screen.getByRole("button", { name: "Doğrula" }));
    await waitFor(() => expect(outcomes.sort()).toEqual(["a", "b"]));
    expect(server.calls).toHaveLength(1);
    unmount();

    let ended: unknown = null;
    function Leaving() {
      const [run, dialog] = useStepUp();
      return (
        <>
          <button type="button" onClick={() => void run(() => Promise.reject(new ApiError(403, "step_up_required"))).catch((e: unknown) => { ended = e; })}>
            go
          </button>
          {dialog}
        </>
      );
    }
    const second = render(<Ctx.Provider value={ctx}><Leaving /></Ctx.Provider>);
    await user.click(screen.getByRole("button", { name: "go" }));
    await screen.findByLabelText("Doğrulama kodu");
    second.unmount();
    await waitFor(() => expect(ended).toMatchObject({ code: "step_up_cancelled" }));
  });

  it("passes other errors through, and a cancel ends the action", async () => {
    const user = userEvent.setup();
    const server = fakeServer({ "POST /auth/mfa/step-up": () => problem(400, "invalid_mfa_code") });
    const api = new Api({ fetch: server.fetch, lang: "tr", onSignedOut: () => undefined });
    const ctx = { api, t: messages.tr, lang: "tr" as const, setLang: () => undefined };
    const { unmount } = render(
      <Ctx.Provider value={ctx}>
        <Harness action={() => Promise.reject(new ApiError(404, "not_found"))} />
      </Ctx.Provider>,
    );
    await user.click(screen.getByRole("button", { name: "go" }));
    expect(await screen.findByText("not_found")).toBeTruthy();
    unmount();
    render(
      <Ctx.Provider value={ctx}>
        <Harness action={() => Promise.reject(new ApiError(403, "step_up_required"))} />
      </Ctx.Provider>,
    );
    await user.click(screen.getByRole("button", { name: "go" }));
    await user.click(await screen.findByRole("button", { name: "Vazgeç" }));
    expect(await screen.findByText("step_up_cancelled")).toBeTruthy();
  });
});
