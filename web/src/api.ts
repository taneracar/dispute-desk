export type Installment = { seq: number; due: string; amount_cents: number; status: string };

export type DisputeSummary = {
  id: string;
  loan_id: string;
  merchant_id: string;
  consumer_id: string;
  reason: string;
  amount_cents: number;
  state: string;
  version: number;
  opened_on: string;
  respond_by: string | null;
  business_days_left: number | null;
  credited_cents: number;
  refund_cents: number;
};

export type DisputeEvent = {
  seq: number;
  type: string;
  actor: string;
  at: string;
  data: Record<string, unknown>;
};

export type DisputeDetail = DisputeSummary & {
  description: string;
  merchant_name: string;
  item: string;
  loan: { id: string; outstanding_cents: number; installments: Installment[] };
  events: DisputeEvent[];
  allowed_actions: string[];
};

export type Loan = {
  id: string;
  merchant_name: string;
  item: string;
  outstanding_cents: number;
  disputable_cents: number;
  installments: Installment[];
};

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly body: Record<string, unknown> = {},
  ) {
    super(message);
  }
}

export type Fetcher = typeof fetch;

export function makeApi(actor: string, fetcher: Fetcher = (...a) => fetch(...a)) {
  async function call<T>(path: string, init: RequestInit = {}, idempotencyKey?: string): Promise<T> {
    const headers: Record<string, string> = { "X-Actor": actor };
    if (init.body) headers["Content-Type"] = "application/json";
    if (idempotencyKey) headers["Idempotency-Key"] = idempotencyKey;
    const res = await fetcher(`/api${path}`, { ...init, headers });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) {
      const detail = typeof body.message === "string" ? body.message : `HTTP ${res.status}`;
      throw new ApiError(res.status, String(body.error ?? "http_error"), detail, body);
    }
    return body as T;
  }

  return {
    listDisputes: (state?: string) => call<DisputeSummary[]>(`/disputes${state ? `?state=${state}` : ""}`),
    getDispute: (id: string) => call<DisputeDetail>(`/disputes/${encodeURIComponent(id)}`),
    listLoans: () => call<Loan[]>("/loans"),
    act: (id: string, action: string, version: number, payload: Record<string, unknown>, key: string) =>
      call<DisputeDetail>(
        `/disputes/${encodeURIComponent(id)}/actions/${action}`,
        { method: "POST", body: JSON.stringify({ expected_version: version, ...payload }) },
        key,
      ),
    open: (loanId: string, payload: Record<string, unknown>, key: string) =>
      call<DisputeDetail>(
        `/loans/${encodeURIComponent(loanId)}/disputes`,
        { method: "POST", body: JSON.stringify(payload) },
        key,
      ),
    sweep: () => call<{ resolved: string[] }>("/system/sweep", { method: "POST" }),
  };
}

export type Api = ReturnType<typeof makeApi>;
