import type { ImportRow, ImportRowInput } from './api'

/** What to do with one statement line on the review screen. */
export type Choice = 'add' | 'link' | 'skip'

export interface Decision {
  choice: Choice
  category_id: number | null
}

/** New lines are added; lines that match an entry already in the app are linked to it (so they
 *  aren't counted twice); duplicates and ATM withdrawals (cash moving, not spending) are skipped. */
export function defaultDecision(row: ImportRow): Decision {
  const choice: Choice = row.status === 'new' ? 'add' : row.status === 'match' ? 'link' : 'skip'
  return { choice, category_id: row.category_id }
}

export function toCommitRows(rows: ImportRow[], decisions: Map<number, Decision>): ImportRowInput[] {
  const out: ImportRowInput[] = []
  rows.forEach((row, index) => {
    const decision = decisions.get(index) ?? defaultDecision(row)
    if (decision.choice === 'skip' || row.status === 'duplicate') return
    const link = decision.choice === 'link' && row.match ? row.match.transaction_id : null
    out.push({
      on: row.on,
      kind: row.kind,
      amount_paise: row.amount_paise,
      narration: row.narration,
      merchant: row.merchant,
      external_ref: row.external_ref,
      category_id: link === null ? decision.category_id : null,
      link_transaction_id: link,
    })
  })
  return out
}

export function summarise(rows: ImportRow[], decisions: Map<number, Decision>) {
  let add = 0
  let link = 0
  let spent = 0
  rows.forEach((row, index) => {
    const decision = decisions.get(index) ?? defaultDecision(row)
    if (row.status === 'duplicate' || decision.choice === 'skip') return
    if (decision.choice === 'link' && row.match) link += 1
    else {
      add += 1
      if (row.kind === 'expense') spent += row.amount_paise
    }
  })
  return { add, link, spent }
}
