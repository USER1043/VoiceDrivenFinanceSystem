import { Link } from 'react-router-dom'
import { daysUntil } from '../dates'
import { useRecurring } from '../queries'
import BillRow from './BillRow'

/** Bills overdue or due within a week, so paying them is one tap from Home. */
export default function DueSoon() {
  const bills = useRecurring()
  const soon = (bills.data ?? []).filter((b) => b.active && daysUntil(b.next_due_on) <= 7)
  if (!soon.length) return null
  return (
    <section className="card">
      <div className="card-head">
        <h2>Due soon</h2>
        <Link to="/bills">All bills</Link>
      </div>
      <ul className="bills">
        {soon.map((b) => (
          <BillRow key={b.id} bill={b} />
        ))}
      </ul>
    </section>
  )
}
