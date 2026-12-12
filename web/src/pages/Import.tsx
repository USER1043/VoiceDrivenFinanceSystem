import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type FormEvent, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type ImportBatch, type ImportPreview, type ImportResult, type ImportRow } from '../api'
import { defaultDecision, summarise, toCommitRows, type Choice, type Decision } from '../importReview'
import { formatINR } from '../money'
import { categoryLabel, groupedCategories, useAccounts, useCategories } from '../queries'

type Filter = 'all' | 'new' | 'match' | 'skipped'

const STATUS_LABEL: Record<ImportRow['status'], string> = {
  new: 'New',
  match: 'Already logged?',
  duplicate: 'Imported before',
  transfer: 'Cash withdrawal',
}

const SOURCE_LABEL = { history: 'from past entries', alias: 'from category words', ai: 'suggested by AI' } as const

function dateLabel(on: string) {
  const [y, m, d] = on.split('-').map(Number)
  return new Date(y, m - 1, d).toLocaleDateString('en-IN', { day: 'numeric', month: 'short' })
}

function useImports() {
  return useQuery({ queryKey: ['imports'], queryFn: () => api.get<ImportBatch[]>('/imports') })
}

function useInvalidateAfterImport() {
  const client = useQueryClient()
  return () =>
    Promise.all([
      client.invalidateQueries({ queryKey: ['imports'] }),
      client.invalidateQueries({ queryKey: ['transactions'] }),
      client.invalidateQueries({ queryKey: ['summary'] }),
    ])
}

function Upload({ onPreview }: { onPreview: (p: ImportPreview) => void }) {
  const accounts = useAccounts()
  const usable = (accounts.data ?? []).filter((a) => !a.archived)
  const fallback = usable.find((a) => a.kind === 'bank') ?? usable.find((a) => a.is_default) ?? usable[0]
  const [accountId, setAccountId] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [password, setPassword] = useState('')
  const chosen = accountId || (fallback ? String(fallback.id) : '')
  const read = useMutation({
    mutationFn: () => {
      const form = new FormData()
      form.append('file', file as File)
      form.append('account_id', chosen)
      if (password) form.append('password', password)
      return api.upload<ImportPreview>('/imports/preview', form)
    },
    onSuccess: onPreview,
  })
  const isPdf = file?.name.toLowerCase().endsWith('.pdf') ?? false
  const needsPassword = read.error?.message.toLowerCase().includes('password') ?? false

  function submit(event: FormEvent) {
    event.preventDefault()
    if (file && chosen) read.mutate()
  }

  return (
    <section className="card">
      <h2>Import a bank statement</h2>
      <p className="muted small">
        Download a statement from your bank's app or net banking as CSV, Excel or PDF. You'll review every line before
        anything is saved, and entries you already logged by voice are matched so nothing is counted twice.
      </p>
      <form className="form" onSubmit={submit}>
        <label className="field">
          <span>Statement file</span>
          <input
            type="file"
            accept=".csv,.txt,.xls,.xlsx,.pdf,text/csv,application/pdf,application/vnd.ms-excel,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            onChange={(e) => setFile(e.target.files?.[0] ?? null)}
            required
          />
        </label>
        <label className="field">
          <span>Which account is this statement for?</span>
          <select value={chosen} onChange={(e) => setAccountId(e.target.value)}>
            {usable.map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
              </option>
            ))}
          </select>
        </label>
        {(isPdf || needsPassword) && (
          <label className="field">
            <span>PDF password (if it has one)</span>
            <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="off" maxLength={100} />
          </label>
        )}
        <p className="muted small">
          Tip: add your bank as an account in <Link to="/settings">Settings</Link> (type Bank) to keep statement entries
          separate from UPI and cash.
        </p>
        {read.isError && <p className="error">{read.error.message}</p>}
        <button type="submit" disabled={!file || !chosen || read.isPending}>
          {read.isPending ? 'Reading…' : 'Read statement'}
        </button>
      </form>
    </section>
  )
}

function ReviewRow({
  row,
  decision,
  onChange,
}: {
  row: ImportRow
  decision: Decision
  onChange: (d: Decision) => void
}) {
  const categories = useCategories()
  const skipped = decision.choice === 'skip' || row.status === 'duplicate'
  const choices: { value: Choice; label: string }[] =
    row.status === 'duplicate'
      ? []
      : [
          ...(row.match ? [{ value: 'link' as const, label: 'Same entry' }] : []),
          { value: 'add', label: row.match ? 'Add new' : 'Add' },
          { value: 'skip', label: 'Skip' },
        ]

  return (
    <li className={skipped ? 'import-row skipped' : 'import-row'}>
      <div className="import-head">
        <span className="txn-main">
          <span className="txn-title">{row.merchant || row.narration}</span>
          <span className="txn-sub">
            {dateLabel(row.on)} · <span className={`badge status-${row.status}`}>{STATUS_LABEL[row.status]}</span>
          </span>
        </span>
        <span className={row.kind === 'income' ? 'txn-amount income' : 'txn-amount'}>
          {row.kind === 'income' ? '+' : '−'}
          {formatINR(row.amount_paise)}
        </span>
      </div>
      {row.merchant && <p className="muted small truncate" title={row.narration}>{row.narration}</p>}
      {row.match && decision.choice === 'link' && (
        <p className="muted small">
          Matches your entry on {new Date(row.match.occurred_at).toLocaleDateString('en-IN', { day: 'numeric', month: 'short' })}
          {row.match.merchant ? ` (${row.match.merchant})` : ''} in {categoryLabel(categories.data, row.match.category_id)}.
          It will be kept and marked as seen on the statement.
        </p>
      )}
      {choices.length > 0 && (
        <div className="import-controls">
          <div className="segmented small" role="group" aria-label="What to do with this line">
            {choices.map((c) => (
              <button
                key={c.value}
                type="button"
                className={decision.choice === c.value ? 'active' : ''}
                onClick={() => onChange({ ...decision, choice: c.value })}
              >
                {c.label}
              </button>
            ))}
          </div>
          {decision.choice === 'add' && (
            <select
              aria-label="Category"
              value={decision.category_id ?? ''}
              onChange={(e) => onChange({ ...decision, category_id: e.target.value ? Number(e.target.value) : null })}
            >
              <option value="">Uncategorised</option>
              {groupedCategories(categories.data ?? [], row.kind).map(({ parent, children }) => [
                <option key={parent.id} value={parent.id}>
                  {parent.name}
                </option>,
                ...children.map((c) => (
                  <option key={c.id} value={c.id}>
                    {'  '}
                    {c.name}
                  </option>
                )),
              ])}
            </select>
          )}
        </div>
      )}
      {decision.choice === 'add' && row.category_source && decision.category_id === row.category_id && (
        <p className="muted small">Category {SOURCE_LABEL[row.category_source]}</p>
      )}
    </li>
  )
}

function Review({ preview, onDone, onCancel }: { preview: ImportPreview; onDone: (r: ImportResult) => void; onCancel: () => void }) {
  const accounts = useAccounts()
  const invalidate = useInvalidateAfterImport()
  const [decisions, setDecisions] = useState(() => new Map<number, Decision>(preview.rows.map((r, i) => [i, defaultDecision(r)])))
  const [filter, setFilter] = useState<Filter>('all')
  const totals = useMemo(() => summarise(preview.rows, decisions), [preview.rows, decisions])
  const save = useMutation({
    mutationFn: () =>
      api.post<ImportResult>('/imports', {
        account_id: preview.account_id,
        filename: preview.filename,
        rows: toCommitRows(preview.rows, decisions),
      }),
    onSuccess: async (result) => {
      await invalidate()
      onDone(result)
    },
  })
  const account = accounts.data?.find((a) => a.id === preview.account_id)

  const visible = preview.rows
    .map((row, index) => ({ row, index }))
    .filter(({ row, index }) => {
      const choice = decisions.get(index)?.choice
      if (filter === 'new') return row.status === 'new'
      if (filter === 'match') return row.status === 'match'
      if (filter === 'skipped') return choice === 'skip' || row.status === 'duplicate'
      return true
    })

  const filters: { value: Filter; label: string }[] = [
    { value: 'all', label: `All ${preview.rows.length}` },
    { value: 'new', label: `New ${preview.counts.new}` },
    { value: 'match', label: `Logged ${preview.counts.match}` },
    { value: 'skipped', label: 'Skipped' },
  ]

  return (
    <>
      <section className="card">
        <div className="card-head">
          <h2>Review {preview.filename}</h2>
          <button type="button" className="secondary" onClick={onCancel}>
            Cancel
          </button>
        </div>
        <p className="muted small">
          {preview.rows.length} lines into {account?.name ?? 'the account'}.
          {preview.counts.duplicate > 0 && ` ${preview.counts.duplicate} were imported before and will be left alone.`}
          {preview.counts.transfer > 0 && ` ATM withdrawals are skipped because cash spending is logged separately.`}
          {preview.skipped_lines > 0 && ` ${preview.skipped_lines} rows couldn't be read.`}
        </p>
        <div className="segmented small" role="group" aria-label="Show">
          {filters.map((f) => (
            <button key={f.value} type="button" className={filter === f.value ? 'active' : ''} onClick={() => setFilter(f.value)}>
              {f.label}
            </button>
          ))}
        </div>
      </section>

      <section className="card flush">
        <ul className="import-list">
          {visible.map(({ row, index }) => (
            <ReviewRow
              key={row.external_ref}
              row={row}
              decision={decisions.get(index) ?? defaultDecision(row)}
              onChange={(d) => setDecisions(new Map(decisions).set(index, d))}
            />
          ))}
          {visible.length === 0 && <li className="import-row muted">Nothing here.</li>}
        </ul>
      </section>

      <div className="import-bar">
        <span className="small">
          Add {totals.add}
          {totals.link > 0 && ` · link ${totals.link}`}
          {totals.spent > 0 && ` · ${formatINR(totals.spent)} spent`}
        </span>
        <button type="button" disabled={save.isPending || totals.add + totals.link === 0} onClick={() => save.mutate()}>
          {save.isPending ? 'Saving…' : 'Import'}
        </button>
      </div>
      {save.isError && <p className="error">{save.error.message}</p>}
    </>
  )
}

function History() {
  const imports = useImports()
  const accounts = useAccounts()
  const invalidate = useInvalidateAfterImport()
  const undo = useMutation({ mutationFn: (id: number) => api.delete(`/imports/${id}`), onSuccess: invalidate })
  if (!imports.data?.length) return null
  return (
    <section className="card">
      <h2>Past imports</h2>
      <ul className="settings-list">
        {imports.data.map((b) => (
          <li key={b.id} className="settings-row">
            <span className="txn-main">
              <span className="truncate">{b.filename}</span>
              <span className="muted small">
                {new Date(b.created_at).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' })} ·{' '}
                {accounts.data?.find((a) => a.id === b.account_id)?.name} · {b.created_count} added
                {b.linked_count ? `, ${b.linked_count} linked` : ''}
              </span>
            </span>
            <button
              type="button"
              className="secondary"
              disabled={undo.isPending}
              onClick={() => {
                if (window.confirm(`Remove the ${b.created_count} entries this import added?`)) undo.mutate(b.id)
              }}
            >
              Undo
            </button>
          </li>
        ))}
      </ul>
      {undo.isError && <p className="error">{undo.error.message}</p>}
    </section>
  )
}

export default function Import() {
  const [preview, setPreview] = useState<ImportPreview | null>(null)
  const [result, setResult] = useState<ImportResult | null>(null)

  if (preview) {
    return (
      <Review
        preview={preview}
        onCancel={() => setPreview(null)}
        onDone={(r) => {
          setPreview(null)
          setResult(r)
        }}
      />
    )
  }
  return (
    <>
      {result && (
        <section className="card">
          <p>
            Imported {result.created} {result.created === 1 ? 'entry' : 'entries'}
            {result.linked > 0 && `, linked ${result.linked} you had already logged`}
            {result.duplicates > 0 && `, skipped ${result.duplicates} already imported`}.{' '}
            <Link to="/transactions">See transactions</Link>
          </p>
        </section>
      )}
      <Upload
        onPreview={(p) => {
          setResult(null)
          setPreview(p)
        }}
      />
      <History />
    </>
  )
}
