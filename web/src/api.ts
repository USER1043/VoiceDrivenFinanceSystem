export class ApiError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

type Detail = string | { msg: string; loc?: (string | number)[] }[]

function describe(detail: Detail | undefined, fallback: string): string {
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail) && detail.length) {
    // FastAPI validation errors: [{loc: ["body", "amount_paise"], msg: "..."}]
    return detail.map((d) => `${d.loc?.slice(-1)[0] ?? 'value'}: ${d.msg}`).join('; ')
  }
  return fallback
}

// Same origin in production (the session cookie is sent automatically);
// proxied to the API by Vite in development.
async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const response = await fetch(`/api${path}`, {
    method,
    credentials: 'same-origin',
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`
    try {
      message = describe(((await response.json()) as { detail?: Detail }).detail, message)
    } catch {
      // not JSON; keep the status text
    }
    throw new ApiError(response.status, message)
  }
  return (response.status === 204 ? undefined : await response.json()) as T
}

const inFlight = new Map<string, Promise<unknown>>()

/**
 * A double tap fires twice before the button can disable itself, which would save an entry (or
 * pay a bill) twice. While a POST is running, an identical one shares its result instead.
 */
function postOnce<T>(path: string, body?: unknown): Promise<T> {
  const key = `${path} ${JSON.stringify(body)}`
  const running = inFlight.get(key)
  if (running) return running as Promise<T>
  const started = request<T>('POST', path, body).finally(() => inFlight.delete(key))
  inFlight.set(key, started)
  return started
}

async function upload<T>(path: string, form: FormData): Promise<T> {
  const response = await fetch(`/api${path}`, { method: 'POST', credentials: 'same-origin', body: form })
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`
    try {
      message = describe(((await response.json()) as { detail?: Detail }).detail, message)
    } catch {
      // not JSON
    }
    throw new ApiError(response.status, message)
  }
  return (await response.json()) as T
}

export const api = {
  upload,
  get: <T>(path: string) => request<T>('GET', path),
  post: <T = void>(path: string, body?: unknown) => postOnce<T>(path, body),
  put: <T = void>(path: string, body?: unknown) => request<T>('PUT', path, body),
  patch: <T = void>(path: string, body?: unknown) => request<T>('PATCH', path, body),
  delete: (path: string) => request<void>('DELETE', path),
}

export interface Me {
  email: string
  name: string | null
  timezone: string
  is_admin: boolean
  has_password: boolean
  has_google: boolean
}

export interface AuthOptions {
  signup: boolean
  google: boolean
}

export interface AdminUserRow {
  id: number
  email: string
  name: string | null
  is_admin: boolean
  disabled: boolean
  has_password: boolean
  has_google: boolean
  created_at: string
  last_seen_at: string | null
  transactions: number
  last_transaction_at: string | null
  commands_last_30_days: number
}

export type AccountKind = 'upi' | 'cash' | 'card' | 'bank'
export type Kind = 'expense' | 'income'

export interface Account {
  id: number
  name: string
  kind: AccountKind
  is_default: boolean
  archived: boolean
}

export interface Category {
  id: number
  name: string
  kind: Kind
  parent_id: number | null
  aliases: string[]
  archived: boolean
}

export interface Transaction {
  id: number
  kind: Kind
  amount_paise: number
  occurred_at: string
  account_id: number
  category_id: number | null
  merchant: string | null
  note: string | null
  source: 'voice' | 'text' | 'manual' | 'import' | 'receipt'
}

export type TransactionInput = Omit<Transaction, 'id' | 'source'>

export interface TransactionPage {
  items: Transaction[]
  total: number
}

export interface Budget {
  category_id: number
  amount_paise: number
}

export interface Summary {
  month: string
  income_paise: number
  expense_paise: number
  previous_expense_paise: number
  by_category: { category_id: number | null; name: string; spent_paise: number }[]
  budgets: { category_id: number; name: string; amount_paise: number; spent_paise: number }[]
  daily: { day: string; expense_paise: number }[]
}

export interface VoiceStatus {
  server_stt: boolean
  llm: string[]
  receipts: boolean
}

export interface TransactionDraft {
  kind: Kind
  amount_paise: number
  category_id: number | null
  account_id: number
  occurred_at: string
  merchant: string | null
  note: string | null
}

export interface BudgetDraft {
  category_id: number
  amount_paise: number
}

export type Cadence = 'monthly' | 'weekly' | 'yearly'

export interface Recurring {
  id: number
  name: string
  amount_paise: number | null
  category_id: number | null
  account_id: number | null
  cadence: Cadence
  next_due_on: string // YYYY-MM-DD
  remind_days_before: number
  active: boolean
}

export type RecurringInput = Omit<Recurring, 'id'>

export interface ReminderDraft {
  name: string
  amount_paise: number | null
  category_id: number | null
  account_id: number | null
  cadence: Cadence
  next_due_on: string
  remind_days_before: number
}

export type EntryDraft = TransactionDraft & { transaction_id: number }

export type PendingAction =
  | { id: number; tool: 'add_transaction'; data: TransactionDraft; expires_at: string }
  | { id: number; tool: 'edit_transaction'; data: EntryDraft; expires_at: string }
  | { id: number; tool: 'delete_transaction'; data: EntryDraft; expires_at: string }
  | { id: number; tool: 'set_budget'; data: BudgetDraft; expires_at: string }
  | { id: number; tool: 'create_reminder'; data: ReminderDraft; expires_at: string }

export interface BudgetAlert {
  category_id: number
  name: string
  level: 'warning' | 'over'
  spent_paise: number
  amount_paise: number
  message: string
}

export interface TransactionSaved extends Transaction {
  alerts: BudgetAlert[]
}

export interface AnswerItem {
  label: string
  amount_paise: number
  limit_paise: number | null
}

export interface CommandOut {
  status: 'proposal' | 'answer' | 'clarify' | 'unsupported'
  transcript: string
  message: string
  parser: string
  action: PendingAction | null
  answer: { total_paise: number | null; items: AnswerItem[] } | null
}

export interface ConfirmOut {
  tool: PendingAction['tool']
  message: string
  transaction: Transaction | null
  budget: Budget | null
  recurring: Recurring | null
  alerts: BudgetAlert[]
}

export interface PushConfig {
  enabled: boolean
  public_key: string
}

// ---------- Statement import (M5) ----------

export type ImportStatus = 'new' | 'match' | 'duplicate' | 'transfer'

export interface ImportRow {
  row: number
  on: string // YYYY-MM-DD
  kind: Kind
  amount_paise: number
  narration: string
  merchant: string | null
  external_ref: string
  category_id: number | null
  category_source: 'history' | 'alias' | 'ai' | null
  status: ImportStatus
  match: {
    transaction_id: number
    occurred_at: string
    merchant: string | null
    category_id: number | null
    account_id: number
  } | null
}

export interface ImportPreview {
  account_id: number
  filename: string
  format: string
  rows: ImportRow[]
  skipped_lines: number
  counts: Record<ImportStatus, number>
}

export interface ImportRowInput {
  on: string
  kind: Kind
  amount_paise: number
  narration: string
  merchant: string | null
  external_ref: string
  category_id: number | null
  link_transaction_id: number | null
}

export interface ImportResult {
  batch_id: number
  created: number
  linked: number
  duplicates: number
}

export interface ImportBatch {
  id: number
  account_id: number
  filename: string
  created_count: number
  linked_count: number
  created_at: string
}
