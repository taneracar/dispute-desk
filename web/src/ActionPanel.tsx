import { useId, useRef, useState, type FormEvent } from "react";
import { ApiError, type Api, type DisputeDetail } from "./api";
import { ACTION_LABEL, money, parseCents } from "./format";

type Props = {
  dispute: DisputeDetail;
  api: Api;
  onUpdated: (d: DisputeDetail) => void;
  onReload: () => Promise<void>;
  newKey?: () => string;
};

const TEXT_FIELD: Record<string, { name: string; label: string; required: boolean } | undefined> = {
  submit_evidence: { name: "text", label: "Evidence for the reviewer", required: true },
  request_info: { name: "question", label: "Question for the customer", required: true },
  respond: { name: "text", label: "Your answer", required: true },
  withdraw: { name: "text", label: "Reason (optional)", required: false },
  add_note: { name: "text", label: "Note (only agents see this)", required: true },
};

export function ActionPanel({ dispute, api, onUpdated, onReload, newKey = () => crypto.randomUUID() }: Props) {
  const [active, setActive] = useState<string | null>(null);
  const [text, setText] = useState("");
  const [outcome, setOutcome] = useState("consumer");
  const [credit, setCredit] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ kind: "error" | "info"; text: string } | null>(null);
  // One key per intent: a retry after a network failure reuses it, so the server applies the action once.
  const key = useRef<string | null>(null);
  const ids = useId();

  const actions = dispute.allowed_actions;
  if (actions.length === 0) {
    return <p className="muted">No actions available to you on this case.</p>;
  }

  function choose(action: string) {
    setActive(action === active ? null : action);
    setText("");
    setCredit("");
    setOutcome("consumer");
    setMessage(null);
    key.current = null;
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!active) return;
    const payload: Record<string, unknown> = {};
    const field = TEXT_FIELD[active];
    if (field) payload[field.name] = text;
    if (active === "decide") {
      payload.outcome = outcome;
      payload.note = text;
      if (outcome === "partial") {
        const cents = parseCents(credit);
        if (cents === null || cents <= 0 || cents >= dispute.amount_cents) {
          setMessage({ kind: "error", text: `Enter a credit between $0.01 and ${money(dispute.amount_cents - 1)}.` });
          return;
        }
        payload.credit_cents = cents;
      }
    }
    key.current ??= newKey();
    setBusy(true);
    setMessage(null);
    try {
      const updated = await api.act(dispute.id, active, dispute.version, payload, key.current);
      key.current = null;
      setActive(null);
      setText("");
      onUpdated(updated);
    } catch (err) {
      if (err instanceof ApiError && err.code === "version_conflict") {
        key.current = null;
        setActive(null);
        await onReload();
        setMessage({ kind: "info", text: "This case changed while you had it open. Showing the latest version." });
      } else if (err instanceof ApiError) {
        key.current = null; // the server rejected it; a corrected request is a new intent
        setMessage({ kind: "error", text: err.message });
      } else {
        setMessage({ kind: "error", text: "Network problem. Your action was not confirmed; trying again is safe." });
      }
    } finally {
      setBusy(false);
    }
  }

  const field = active ? TEXT_FIELD[active] : undefined;

  return (
    <section aria-labelledby={`${ids}-h`} className="actions">
      <h3 id={`${ids}-h`}>Actions</h3>
      <div className="action-buttons">
        {actions.map((a) => (
          <button key={a} type="button" aria-pressed={a === active} onClick={() => choose(a)}>
            {ACTION_LABEL[a] ?? a}
          </button>
        ))}
      </div>
      {message && (
        <p role={message.kind === "error" ? "alert" : "status"} className={`msg ${message.kind}`}>
          {message.text}
        </p>
      )}
      {active && (
        <form onSubmit={submit} className="action-form" aria-label={ACTION_LABEL[active] ?? active}>
          {active === "accept" && (
            <p>
              The customer gets {money(dispute.amount_cents)} back: unpaid installments are reduced from the last one,
              and anything already paid is refunded.
            </p>
          )}
          {active === "decide" && (
            <fieldset>
              <legend>Outcome</legend>
              {[
                ["consumer", `Customer wins (credit ${money(dispute.amount_cents)})`],
                ["merchant", "Merchant wins (payments resume)"],
                ["partial", "Partial credit"],
              ].map(([value, label]) => (
                <label key={value} className="radio">
                  <input
                    type="radio"
                    name="outcome"
                    value={value}
                    checked={outcome === value}
                    onChange={() => setOutcome(value)}
                  />
                  {label}
                </label>
              ))}
              {outcome === "partial" && (
                <label className="stack">
                  Credit amount (USD)
                  <input inputMode="decimal" value={credit} onChange={(e) => setCredit(e.target.value)} required />
                </label>
              )}
            </fieldset>
          )}
          {(field || active === "decide") && (
            <label className="stack">
              {active === "decide" ? "Decision note (kept in the audit trail)" : field!.label}
              <textarea
                value={text}
                onChange={(e) => setText(e.target.value)}
                required={active === "decide" || field!.required}
                maxLength={2000}
                rows={3}
              />
            </label>
          )}
          <button type="submit" className="primary" disabled={busy}>
            {busy ? "Sending…" : `Confirm: ${ACTION_LABEL[active] ?? active}`}
          </button>
        </form>
      )}
    </section>
  );
}
