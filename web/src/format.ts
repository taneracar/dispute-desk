const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });

/** Integer cents to "$1,234.56". Never goes through floating-point arithmetic on the amount. */
export function money(cents: number): string {
  const sign = cents < 0 ? "-" : "";
  const abs = Math.abs(cents);
  const dollars = Math.trunc(abs / 100);
  const rest = abs % 100;
  return sign + usd.format(dollars).replace(/\.00$/, "") + "." + String(rest).padStart(2, "0");
}

/** Parses "12.34" / "$1,200" into cents, or null when it isn't a clean amount. */
export function parseCents(input: string): number | null {
  const cleaned = input.replace(/[$,\s]/g, "");
  const m = /^(\d{1,9})(?:\.(\d{1,2}))?$/.exec(cleaned);
  if (!m) return null;
  return Number(m[1]) * 100 + Number((m[2] ?? "").padEnd(2, "0"));
}

export type Urgency = "overdue" | "today" | "soon" | "ok" | "none";

export function deadline(daysLeft: number | null): { label: string; urgency: Urgency } {
  if (daysLeft === null) return { label: "No deadline", urgency: "none" };
  if (daysLeft < 0) {
    const n = -daysLeft;
    return { label: `Overdue ${n} business day${n === 1 ? "" : "s"}`, urgency: "overdue" };
  }
  if (daysLeft === 0) return { label: "Due today", urgency: "today" };
  return {
    label: `${daysLeft} business day${daysLeft === 1 ? "" : "s"} left`,
    urgency: daysLeft <= 2 ? "soon" : "ok",
  };
}

export const STATE_LABEL: Record<string, string> = {
  awaiting_merchant: "Waiting on merchant",
  under_review: "Under review",
  awaiting_consumer: "Waiting on customer",
  resolved_consumer: "Resolved: customer",
  resolved_merchant: "Resolved: merchant",
  resolved_partial: "Resolved: partial",
  withdrawn: "Withdrawn",
};

export const REASON_LABEL: Record<string, string> = {
  item_not_received: "Item not received",
  not_as_described: "Not as described",
  returned_not_refunded: "Returned, not refunded",
  charged_twice: "Charged twice",
};

export const EVENT_LABEL: Record<string, string> = {
  dispute_opened: "Dispute opened",
  evidence_submitted: "Merchant submitted evidence",
  info_requested: "Agent asked the customer",
  consumer_responded: "Customer responded",
  resolved: "Resolved",
  withdrawn: "Withdrawn by customer",
  note_added: "Internal note",
};

export const ACTION_LABEL: Record<string, string> = {
  accept: "Accept and credit customer",
  submit_evidence: "Submit evidence",
  request_info: "Ask customer for info",
  respond: "Send response",
  decide: "Decide",
  withdraw: "Withdraw dispute",
  add_note: "Add internal note",
};
