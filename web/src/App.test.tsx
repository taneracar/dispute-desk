import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { App } from "./App";
import { ApiError, type Api, type DisputeDetail } from "./api";

const CASE: DisputeDetail = {
  id: "dsp_a",
  loan_id: "ln_1",
  merchant_id: "m_lumen",
  consumer_id: "c_ava",
  reason: "item_not_received",
  amount_cents: 138000,
  state: "awaiting_merchant",
  version: 1,
  opened_on: "2026-11-21",
  respond_by: "2026-12-07",
  business_days_left: 2,
  credited_cents: 0,
  refund_cents: 0,
  description: "Never arrived",
  merchant_name: "Lumen Bikes",
  item: "Commuter e-bike",
  loan: {
    id: "ln_1",
    outstanding_cents: 138000,
    installments: [
      { seq: 1, due: "2026-11-19", amount_cents: 46000, status: "paid" },
      { seq: 2, due: "2026-12-03", amount_cents: 46000, status: "on_hold" },
    ],
  },
  events: [{ seq: 1, type: "dispute_opened", actor: "consumer:c_ava", at: "2026-11-21T16:00:00+00:00", data: {} }],
  allowed_actions: ["add_note"],
};

/** In-memory stand-in for the HTTP API that enforces the same visibility rule. */
function fakeApiFor(actor: string): Api {
  const [role, id] = actor.split(":");
  const visible = role === "agent" || id === CASE.merchant_id || id === CASE.consumer_id;
  return {
    listDisputes: async () => (visible ? [CASE] : []),
    getDispute: async () => {
      if (!visible) throw new ApiError(404, "not_found", "dispute not found");
      return { ...CASE, allowed_actions: role === "merchant" ? ["accept", "submit_evidence"] : CASE.allowed_actions };
    },
    listLoans: async () => [],
    act: async () => CASE,
    open: async () => CASE,
    sweep: async () => ({ resolved: [] }),
  };
}

it("shows the queue with deadline urgency, then the case detail", async () => {
  const user = userEvent.setup();
  render(<App apiFor={fakeApiFor} />);
  const item = await screen.findByRole("button", { name: /item not received/i });
  expect(item).toHaveTextContent("$1,380.00");
  expect(item).toHaveTextContent("2 business days left");
  await user.click(item);
  expect(await screen.findByRole("heading", { name: /commuter e-bike/i })).toBeInTheDocument();
  const schedule = screen.getByRole("region", { name: "Payment schedule" });
  expect(within(schedule).getAllByRole("row")).toHaveLength(3);
  expect(within(schedule).getByText("on hold")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Add internal note" })).toBeInTheDocument();
});

it("switching to a viewer who cannot see the case clears it", async () => {
  const user = userEvent.setup();
  render(<App apiFor={fakeApiFor} />);
  await user.click(await screen.findByRole("button", { name: /item not received/i }));
  await screen.findByRole("heading", { name: /commuter e-bike/i });
  await user.selectOptions(screen.getByRole("combobox", { name: /viewing as/i }), "merchant:m_northpeak");
  expect(await screen.findByText("No disputes here.")).toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: /commuter e-bike/i })).not.toBeInTheDocument();
});

it("the owning merchant sees merchant actions on the same case", async () => {
  const user = userEvent.setup();
  render(<App apiFor={fakeApiFor} />);
  await user.selectOptions(screen.getByRole("combobox", { name: /viewing as/i }), "merchant:m_lumen");
  await user.click(await screen.findByRole("button", { name: /item not received/i }));
  expect(await screen.findByRole("button", { name: "Accept and credit customer" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Run deadline sweep" })).not.toBeInTheDocument();
});
