import { useState } from 'react'
import type { Recurring } from '../api'
import { daysUntil, dueLabel } from '../dates'
import { formatINR, parseRupees } from '../money'
import { useBillAction } from '../queries'

/** A bill with its due state and the two actions people take: paid, or skip this one. */
export default function BillRow({ bill, onEdit }: { bill: Recurring; onEdit?: (bill: Recurring) => void }) {
  const act = useBillAction()
  const [asking, setAsking] = useState(false) // a varying bill asks how much this time
  const [amount, setAmount] = useState('')
  const days = daysUntil(bill.next_due_on)
  const tone = days < 0 ? 'critical' : days <= bill.remind_days_before ? 'warning' : 'good'
  const icon = days < 0 ? '✕' : days <= bill.remind_days_before ? '!' : '✓'
  const paise = parseRupees(amount)

  function paid() {
    if (bill.amount_paise === null && !asking) {
      setAsking(true)
      return
    }
    act.mutate(
      { id: bill.id, action: 'paid', amount: paise ?? undefined },
      { onSuccess: () => (setAsking(false), setAmount('')) },
    )
  }

  return (
    <li className="bill">
      <button type="button" className="bill-main" onClick={() => onEdit?.(bill)} disabled={!onEdit}>
        <span className="cat-row">
          <span>{bill.name}</span>
          <span>{bill.amount_paise ? formatINR(bill.amount_paise, { whole: true }) : <span className="muted">Varies</span>}</span>
        </span>
        {bill.active ? (
          <span className={`status ${tone}`}>
            <span aria-hidden="true" className="status-icon">
              {icon}
            </span>
            {dueLabel(bill.next_due_on)}
          </span>
        ) : (
          <span className="muted small">Paused</span>
        )}
      </button>
      {bill.active && (
        <div className="bill-actions">
          {asking && (
            <input
              inputMode="decimal"
              placeholder="₹ this time"
              aria-label={`Amount paid for ${bill.name}`}
              value={amount}
              aria-invalid={amount !== '' && paise === null}
              onChange={(e) => setAmount(e.target.value)}
              autoFocus
            />
          )}
          <button
            type="button"
            className="secondary"
            onClick={paid}
            disabled={act.isPending || (asking && paise === null)}
          >
            {asking ? 'Save' : 'Paid'}
          </button>
          {!asking && (
            <button
              type="button"
              className="secondary"
              onClick={() => act.mutate({ id: bill.id, action: 'skip' })}
              disabled={act.isPending}
              aria-label={`Skip this ${bill.name} payment`}
            >
              Skip
            </button>
          )}
        </div>
      )}
      {act.isError && <p className="error">{act.error.message}</p>}
    </li>
  )
}
