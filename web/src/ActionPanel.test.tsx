import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ActionPanel } from "./ActionPanel";
import { ApiError, type Api, type DisputeDetail } from "./api";

function dispute(over: Partial<DisputeDetail> = {}): DisputeDetail {
  return {
    id: "dsp_1",
    loan_id: "ln_1",
    merchant_id: "m_1",
    consumer_id: "c_1",
    reason: "item_not_received",
    amount_cents: 5000,
    state: "under_review",
    version: 3,
    opened_on: "2026-12-01",
    respond_by: null,
    business_days_left: null,
    credited_cents: 0,
    refund_cents: 0,
    description: "x",
    merchant_name: "Shop",
    item: "Thing",
    loan: { id: "ln_1", outstanding_cents: 7500, installments: [] },
    events: [],
    allowed_actions: ["request_info", "decide", "add_note"],
    ...over,
  };
}

function fakeApi(act: Api["act"]): Api {
  return { act } as unknown as Api;
}

function setup(d: DisputeDetail, act: Api["act"]) {
  const onUpdated = vi.fn();
  const onReload = vi.fn(async () => {});
  let n = 0;
  render(
    <ActionPanel dispute={d} api={fakeApi(act)} onUpdated={onUpdated} onReload={onReload} newKey={() => `k${++n}`} />,
  );
  return { onUpdated, onReload, user: userEvent.setup() };
}

it("shows only the actions the server allows", () => {
  setup(dispute({ allowed_actions: ["withdraw"] }), vi.fn());
  expect(screen.getAllByRole("button").map((b) => b.textContent)).toEqual(["Withdraw dispute"]);
});

it("says so when there is nothing to do", () => {
  setup(dispute({ allowed_actions: [] }), vi.fn());
  expect(screen.getByText(/no actions available/i)).toBeInTheDocument();
});

it("sends a partial decision in integer cents with the version it was based on", async () => {
  const act = vi.fn(async () => dispute({ state: "resolved_partial", allowed_actions: ["add_note"] }));
  const { user, onUpdated } = setup(dispute(), act);
  await user.click(screen.getByRole("button", { name: "Decide" }));
  await user.click(screen.getByRole("radio", { name: /partial/i }));
  await user.type(screen.getByRole("textbox", { name: /credit amount/i }), "20.29");
  await user.type(screen.getByRole("textbox", { name: /decision note/i }), "split");
  await user.click(screen.getByRole("button", { name: /confirm/i }));
  expect(act).toHaveBeenCalledWith(
    "dsp_1",
    "decide",
    3,
    { outcome: "partial", note: "split", credit_cents: 2029 },
    "k1",
  );
  expect(onUpdated).toHaveBeenCalledOnce();
});

it("blocks a partial credit that is not below the disputed amount", async () => {
  const act = vi.fn();
  const { user } = setup(dispute(), act);
  await user.click(screen.getByRole("button", { name: "Decide" }));
  await user.click(screen.getByRole("radio", { name: /partial/i }));
  await user.type(screen.getByRole("textbox", { name: /credit amount/i }), "50");
  await user.type(screen.getByRole("textbox", { name: /decision note/i }), "n");
  await user.click(screen.getByRole("button", { name: /confirm/i }));
  expect(act).not.toHaveBeenCalled();
  expect(screen.getByRole("alert")).toHaveTextContent("between $0.01 and $49.99");
});

it("on a version conflict it reloads and explains instead of showing an error", async () => {
  const act = vi.fn(async () => {
    throw new ApiError(409, "version_conflict", "someone else changed this dispute", { current_version: 4 });
  });
  const { user, onReload, onUpdated } = setup(dispute(), act);
  await user.click(screen.getByRole("button", { name: "Add internal note" }));
  await user.type(screen.getByRole("textbox"), "hi");
  await user.click(screen.getByRole("button", { name: /confirm/i }));
  expect(onReload).toHaveBeenCalledOnce();
  expect(onUpdated).not.toHaveBeenCalled();
  expect(screen.getByRole("status")).toHaveTextContent(/changed while you had it open/);
});

it("reuses the idempotency key when retrying after a network failure", async () => {
  const act = vi
    .fn<Api["act"]>()
    .mockRejectedValueOnce(new TypeError("Failed to fetch"))
    .mockResolvedValueOnce(dispute());
  const { user } = setup(dispute(), act);
  await user.click(screen.getByRole("button", { name: "Add internal note" }));
  await user.type(screen.getByRole("textbox"), "hi");
  await user.click(screen.getByRole("button", { name: /confirm/i }));
  expect(screen.getByRole("alert")).toHaveTextContent(/trying again is safe/);
  await user.click(screen.getByRole("button", { name: /confirm/i }));
  expect(act.mock.calls.map((c) => c[4])).toEqual(["k1", "k1"]);
});

it("uses a fresh key after the server rejects a request", async () => {
  const act = vi
    .fn<Api["act"]>()
    .mockRejectedValueOnce(new ApiError(422, "validation", "text is required"))
    .mockResolvedValueOnce(dispute());
  const { user } = setup(dispute(), act);
  await user.click(screen.getByRole("button", { name: "Add internal note" }));
  await user.type(screen.getByRole("textbox"), "hi");
  await user.click(screen.getByRole("button", { name: /confirm/i }));
  expect(screen.getByRole("alert")).toHaveTextContent("text is required");
  await user.click(screen.getByRole("button", { name: /confirm/i }));
  expect(act.mock.calls.map((c) => c[4])).toEqual(["k1", "k2"]);
});
