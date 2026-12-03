import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { ActionPanel } from "./ActionPanel";
import { ApiError, makeApi, type Api, type DisputeDetail, type DisputeSummary, type Loan } from "./api";
import { deadline, EVENT_LABEL, money, parseCents, REASON_LABEL, STATE_LABEL } from "./format";

export const ACTORS = [
  { id: "agent:sam", label: "Sam (dispute agent)" },
  { id: "merchant:m_lumen", label: "Lumen Bikes (merchant)" },
  { id: "merchant:m_northpeak", label: "Northpeak Outdoor (merchant)" },
  { id: "consumer:c_ava", label: "Ava (customer)" },
  { id: "consumer:c_ben", label: "Ben (customer)" },
];

export function App({ apiFor = (a: string) => makeApi(a) }: { apiFor?: (actor: string) => Api }) {
  const [actor, setActor] = useState(ACTORS[0].id);
  const api = useMemo(() => apiFor(actor), [actor, apiFor]);
  const [filter, setFilter] = useState("open");
  const [list, setList] = useState<DisputeSummary[] | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<DisputeDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const refreshList = useCallback(async () => {
    try {
      setList(await api.listDisputes(filter === "all" ? undefined : filter));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load disputes");
    }
  }, [api, filter]);

  const loadDetail = useCallback(
    async (id: string) => {
      try {
        setDetail(await api.getDispute(id));
      } catch (e) {
        setDetail(null);
        if (e instanceof ApiError && e.status === 404) setSelected(null);
        else setError(e instanceof Error ? e.message : "Could not load the case");
      }
    },
    [api],
  );

  useEffect(() => {
    void refreshList();
  }, [refreshList]);

  useEffect(() => {
    if (selected) void loadDetail(selected);
    else setDetail(null);
  }, [selected, loadDetail]);

  function switchActor(next: string) {
    setActor(next);
    setNotice(null);
    // Keep the open case if the new viewer may see it; loadDetail clears it on 404.
  }

  async function sweep() {
    const res = await api.sweep();
    setNotice(
      res.resolved.length
        ? `Deadline sweep closed ${res.resolved.length} case${res.resolved.length === 1 ? "" : "s"}.`
        : "Deadline sweep: nothing past due.",
    );
    await refreshList();
    if (selected) await loadDetail(selected);
  }

  const role = actor.split(":")[0];

  return (
    <div className="shell">
      <header className="topbar">
        <h1>Dispute Desk</h1>
        <label className="viewer">
          Viewing as
          <select value={actor} onChange={(e) => switchActor(e.target.value)}>
            {ACTORS.map((a) => (
              <option key={a.id} value={a.id}>
                {a.label}
              </option>
            ))}
          </select>
        </label>
      </header>
      <p className="demo-note">Demo data is synthetic. The viewer switch stands in for real sign-in.</p>
      {error && (
        <p role="alert" className="msg error">
          {error}
        </p>
      )}
      {notice && (
        <p role="status" className="msg info">
          {notice}
        </p>
      )}
      <main className="layout">
        <section className="queue" aria-labelledby="queue-h">
          <div className="queue-head">
            <h2 id="queue-h">{role === "agent" ? "Queue" : "Your disputes"}</h2>
            <label>
              <span className="sr-only">Show</span>
              <select value={filter} onChange={(e) => setFilter(e.target.value)}>
                <option value="open">Open</option>
                <option value="all">All</option>
              </select>
            </label>
          </div>
          {role === "agent" && (
            <button type="button" onClick={() => void sweep()}>
              Run deadline sweep
            </button>
          )}
          {list === null ? (
            <p className="muted">Loading…</p>
          ) : list.length === 0 ? (
            <p className="muted">No disputes here.</p>
          ) : (
            <ul className="cases">
              {list.map((d) => {
                const due = deadline(d.business_days_left);
                return (
                  <li key={d.id}>
                    <button
                      type="button"
                      className="case"
                      aria-current={d.id === selected ? "true" : undefined}
                      onClick={() => setSelected(d.id)}
                    >
                      <span className="case-top">
                        <strong>{REASON_LABEL[d.reason] ?? d.reason}</strong>
                        <span>{money(d.amount_cents)}</span>
                      </span>
                      <span className="case-bottom">
                        <span className={`pill s-${d.state}`}>{STATE_LABEL[d.state] ?? d.state}</span>
                        {due.urgency !== "none" && <span className={`due u-${due.urgency}`}>{due.label}</span>}
                      </span>
                      <span className="mono muted">{d.id}</span>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
          {role === "consumer" && (
            <OpenDispute
              api={api}
              onOpened={async (d) => {
                await refreshList();
                setSelected(d.id);
                setDetail(d);
              }}
            />
          )}
        </section>
        <section className="detail" aria-label="Case detail">
          {detail ? (
            <CaseDetail
              key={detail.id}
              d={detail}
              api={api}
              onUpdated={(d) => {
                setDetail(d);
                void refreshList();
              }}
              onReload={async () => {
                await loadDetail(detail.id);
                await refreshList();
              }}
            />
          ) : (
            <p className="muted">Pick a case to see its timeline and payment schedule.</p>
          )}
        </section>
      </main>
    </div>
  );
}

function CaseDetail({
  d,
  api,
  onUpdated,
  onReload,
}: {
  d: DisputeDetail;
  api: Api;
  onUpdated: (d: DisputeDetail) => void;
  onReload: () => Promise<void>;
}) {
  const due = deadline(d.business_days_left);
  const resolved = d.state.startsWith("resolved");
  return (
    <article>
      <header className="detail-head">
        <h2>
          {d.item} · {d.merchant_name}
        </h2>
        <p>
          <span className={`pill s-${d.state}`}>{STATE_LABEL[d.state] ?? d.state}</span>{" "}
          {d.respond_by && (
            <span className={`due u-${due.urgency}`}>
              {due.label} (respond by {d.respond_by})
            </span>
          )}
        </p>
      </header>
      <dl className="facts">
        <dt>Reason</dt>
        <dd>{REASON_LABEL[d.reason] ?? d.reason}</dd>
        <dt>Disputed</dt>
        <dd>{money(d.amount_cents)}</dd>
        <dt>Opened</dt>
        <dd>{d.opened_on}</dd>
        {resolved && (
          <>
            <dt>Credited to loan</dt>
            <dd>{money(d.credited_cents)}</dd>
            <dt>Refunded</dt>
            <dd>{money(d.refund_cents)}</dd>
          </>
        )}
      </dl>
      <blockquote>{d.description}</blockquote>

      <ActionPanel dispute={d} api={api} onUpdated={onUpdated} onReload={onReload} />

      <h3>Payment schedule</h3>
      <div className="table-wrap" tabIndex={0} role="region" aria-label="Payment schedule">
        <table>
          <thead>
            <tr>
              <th scope="col">#</th>
              <th scope="col">Due</th>
              <th scope="col">Amount</th>
              <th scope="col">Status</th>
            </tr>
          </thead>
          <tbody>
            {d.loan.installments.map((i) => (
              <tr key={i.seq}>
                <td>{i.seq}</td>
                <td>{i.due}</td>
                <td className="num">{money(i.amount_cents)}</td>
                <td>
                  <span className={`pill i-${i.status}`}>{i.status.replace("_", " ")}</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="muted">Outstanding: {money(d.loan.outstanding_cents)}</p>

      <h3>Timeline</h3>
      <ol className="timeline">
        {d.events.map((e) => (
          <li key={e.seq}>
            <div>
              <strong>{EVENT_LABEL[e.type] ?? e.type}</strong> <span className="muted">by {e.actor}</span>
            </div>
            <time dateTime={e.at} className="muted">
              {e.at.slice(0, 16).replace("T", " ")} UTC
            </time>
            <EventBody e={e} />
          </li>
        ))}
      </ol>
    </article>
  );
}

function EventBody({ e }: { e: DisputeDetail["events"][number] }) {
  const d = e.data;
  const text = (d.text ?? d.question ?? d.description ?? d.note) as string | undefined;
  return (
    <>
      {e.type === "resolved" && (
        <p>
          Outcome: {String(d.outcome)}, credit {money(Number(d.credit_cents))} ({String(d.cause).replaceAll("_", " ")})
        </p>
      )}
      {typeof d.respond_by === "string" && <p>Respond by {d.respond_by}</p>}
      {text ? <p className="quote">{text}</p> : null}
    </>
  );
}

function OpenDispute({ api, onOpened }: { api: Api; onOpened: (d: DisputeDetail) => Promise<void> }) {
  const [loans, setLoans] = useState<Loan[]>([]);
  const [loanId, setLoanId] = useState("");
  const [reason, setReason] = useState("item_not_received");
  const [amount, setAmount] = useState("");
  const [description, setDescription] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [key, setKey] = useState(() => crypto.randomUUID());

  useEffect(() => {
    api.listLoans().then((l) => {
      setLoans(l);
      setLoanId(l[0]?.id ?? "");
    }, () => setLoans([]));
  }, [api]);

  const loan = loans.find((l) => l.id === loanId);

  async function submit(e: FormEvent) {
    e.preventDefault();
    const cents = parseCents(amount);
    if (!loan || cents === null || cents <= 0 || cents > loan.disputable_cents) {
      setError(`Enter an amount up to ${loan ? money(loan.disputable_cents) : "the purchase total"}.`);
      return;
    }
    try {
      const d = await api.open(loanId, { reason, amount_cents: cents, description }, key);
      setKey(crypto.randomUUID());
      setAmount("");
      setDescription("");
      setError(null);
      await onOpened(d);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not open the dispute");
      if (err instanceof ApiError) setKey(crypto.randomUUID());
    }
  }

  if (loans.length === 0) return null;
  return (
    <form className="open-form" onSubmit={submit} aria-labelledby="open-h">
      <h2 id="open-h">Report a problem with a purchase</h2>
      <label className="stack">
        Purchase
        <select value={loanId} onChange={(e) => setLoanId(e.target.value)}>
          {loans.map((l) => (
            <option key={l.id} value={l.id}>
              {l.item} · {l.merchant_name}
            </option>
          ))}
        </select>
      </label>
      <label className="stack">
        What went wrong
        <select value={reason} onChange={(e) => setReason(e.target.value)}>
          {Object.entries(REASON_LABEL).map(([v, l]) => (
            <option key={v} value={v}>
              {l}
            </option>
          ))}
        </select>
      </label>
      <label className="stack">
        Amount in question (USD)
        <input inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} required />
      </label>
      <label className="stack">
        Tell us what happened
        <textarea value={description} onChange={(e) => setDescription(e.target.value)} required maxLength={2000} />
      </label>
      {error && (
        <p role="alert" className="msg error">
          {error}
        </p>
      )}
      <button type="submit" className="primary">
        Open dispute
      </button>
      <p className="muted">Payments on this purchase pause while we look into it.</p>
    </form>
  );
}
