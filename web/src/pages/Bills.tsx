import { type FormEvent, useState } from 'react'
import type { Cadence, Recurring } from '../api'
import BillRow from '../components/BillRow'
import Modal from '../components/Modal'
import { todayKey } from '../dates'
import { formatINR, paiseToInput, parseRupees } from '../money'
import { groupedCategories, useAccounts, useCategories, useDeleteRecurring, useRecurring, useSaveRecurring } from '../queries'

const CADENCES: { value: Cadence; label: string }[] = [
  { value: 'monthly', label: 'Every month' },
  { value: 'weekly', label: 'Every week' },
  { value: 'yearly', label: 'Every year' },
]

function BillForm({ bill, onClose }: { bill?: Recurring; onClose: () => void }) {
  const categories = useCategories()
  const accounts = useAccounts()
  const save = useSaveRecurring()
  const remove = useDeleteRecurring()
  const [name, setName] = useState(bill?.name ?? '')
  const [amount, setAmount] = useState(bill?.amount_paise ? paiseToInput(bill.amount_paise) : '')
  const [categoryId, setCategoryId] = useState(bill?.category_id?.toString() ?? '')
  const [accountId, setAccountId] = useState(bill?.account_id?.toString() ?? '')
  const [cadence, setCadence] = useState<Cadence>(bill?.cadence ?? 'monthly')
  const [due, setDue] = useState(bill?.next_due_on ?? todayKey())
  const [remind, setRemind] = useState(String(bill?.remind_days_before ?? 1))
  const [active, setActive] = useState(bill?.active ?? true)
  const paise = parseRupees(amount)
  const amountOk = amount.trim() === '' || paise !== null

  function submit(event: FormEvent) {
    event.preventDefault()
    if (!amountOk) return
    save.mutate(
      {
        id: bill?.id,
        data: {
          name: name.trim(),
          amount_paise: amount.trim() ? paise : null,
          category_id: categoryId ? Number(categoryId) : null,
          account_id: accountId ? Number(accountId) : null,
          cadence,
          next_due_on: due,
          remind_days_before: Number(remind),
          active,
        },
      },
      { onSuccess: onClose },
    )
  }

  return (
    <Modal title={bill ? 'Edit bill' : 'New bill'} onClose={onClose}>
      <form className="form" onSubmit={submit}>
        <label className="field">
          <span>Name</span>
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Rent, Netflix, SIP…" maxLength={80} required />
        </label>
        <div className="field-row">
          <label className="field">
            <span>Amount (₹)</span>
            <input
              inputMode="decimal"
              value={amount}
              placeholder="Varies"
              aria-invalid={!amountOk}
              onChange={(e) => setAmount(e.target.value)}
            />
          </label>
          <label className="field">
            <span>Category</span>
            <select value={categoryId} onChange={(e) => setCategoryId(e.target.value)}>
              <option value="">None</option>
              {groupedCategories(categories.data ?? [], 'expense', bill?.category_id).map(({ parent, children }) => [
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
          </label>
        </div>
        <div className="field-row">
          <label className="field">
            <span>Next due</span>
            <input type="date" value={due} onChange={(e) => setDue(e.target.value)} required />
          </label>
          <label className="field">
            <span>Repeats</span>
            <select value={cadence} onChange={(e) => setCadence(e.target.value as Cadence)}>
              {CADENCES.map((c) => (
                <option key={c.value} value={c.value}>
                  {c.label}
                </option>
              ))}
            </select>
          </label>
        </div>
        <div className="field-row">
          <label className="field">
            <span>Paid from</span>
            <select value={accountId} onChange={(e) => setAccountId(e.target.value)}>
              <option value="">Default account</option>
              {accounts.data
                ?.filter((a) => !a.archived || a.id === bill?.account_id)
                .map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.name}
                  </option>
                ))}
            </select>
          </label>
          <label className="field">
            <span>Remind me</span>
            <select value={remind} onChange={(e) => setRemind(e.target.value)}>
              <option value="0">On the day</option>
              <option value="1">1 day before</option>
              <option value="2">2 days before</option>
              <option value="3">3 days before</option>
              <option value="7">A week before</option>
            </select>
          </label>
        </div>
        {bill && (
          <label className="toggle">
            <input type="checkbox" checked={active} onChange={(e) => setActive(e.target.checked)} />
            Active (untick to pause reminders)
          </label>
        )}
        {(save.isError || remove.isError) && <p className="error">{(save.error ?? remove.error)?.message}</p>}
        <div className="field-row">
          {bill && (
            <button
              type="button"
              className="secondary"
              onClick={() => remove.mutate(bill.id, { onSuccess: onClose })}
              disabled={remove.isPending}
            >
              Delete
            </button>
          )}
          <button type="submit" disabled={!name.trim() || !amountOk || save.isPending}>
            {save.isPending ? 'Saving…' : 'Save'}
          </button>
        </div>
      </form>
    </Modal>
  )
}

export default function Bills() {
  const bills = useRecurring()
  const [editing, setEditing] = useState<{ bill?: Recurring } | null>(null)
  const monthly = (bills.data ?? [])
    .filter((b) => b.active && b.amount_paise)
    .reduce(
      (sum, b) =>
        sum +
        (b.amount_paise ?? 0) * (b.cadence === 'weekly' ? 52 / 12 : b.cadence === 'yearly' ? 1 / 12 : 1),
      0,
    )

  return (
    <>
      <p className="muted small">
        Rent, recharges, subscriptions, SIPs. Tap Paid to log it and move to the next due date. Turn on notifications in
        Settings to get reminders.
        {monthly > 0 && ` Fixed bills: about ${formatINR(Math.round(monthly), { whole: true })} a month.`}
      </p>
      <section className="card">
        <div className="card-head">
          <h2>Bills</h2>
          <button type="button" className="secondary" onClick={() => setEditing({})}>
            Add bill
          </button>
        </div>
        {bills.isError && <p className="error">{bills.error.message}</p>}
        {bills.data?.length === 0 && (
          <p className="muted small">No bills yet. Add one, or say “remind me to pay rent 15000 on the 5th every month”.</p>
        )}
        <ul className="bills">
          {bills.data?.map((b) => <BillRow key={b.id} bill={b} onEdit={(bill) => setEditing({ bill })} />)}
        </ul>
      </section>
      {editing && <BillForm bill={editing.bill} onClose={() => setEditing(null)} />}
    </>
  )
}
