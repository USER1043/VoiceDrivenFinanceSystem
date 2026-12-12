import { describe, expect, it } from 'vitest'
import type { ImportRow } from './api'
import { defaultDecision, summarise, toCommitRows, type Decision } from './importReview'

const row = (over: Partial<ImportRow>): ImportRow => ({
  row: 2,
  on: '2026-11-05',
  kind: 'expense',
  amount_paise: 18000,
  narration: 'UPI/DR/412345678901/SWIGGY',
  merchant: 'Swiggy',
  external_ref: 'ref:412345678901:dr',
  category_id: 7,
  category_source: 'alias',
  status: 'new',
  match: null,
  ...over,
})

const match = { transaction_id: 42, occurred_at: '2026-11-05T09:00:00+05:30', merchant: null, category_id: 3, account_id: 1 }

describe('statement review', () => {
  it('adds new lines, links matches and skips the rest by default', () => {
    expect(defaultDecision(row({})).choice).toBe('add')
    expect(defaultDecision(row({ status: 'match', match })).choice).toBe('link')
    expect(defaultDecision(row({ status: 'transfer' })).choice).toBe('skip')
    expect(defaultDecision(row({ status: 'duplicate' })).choice).toBe('skip')
  })

  it('builds the rows to send', () => {
    const rows = [row({}), row({ status: 'match', match, external_ref: 'b' }), row({ status: 'duplicate' }), row({ status: 'transfer', external_ref: 'atm' })]
    const decisions = new Map<number, Decision>([[3, { choice: 'add', category_id: null }]])
    const out = toCommitRows(rows, decisions)
    expect(out.map((r) => [r.external_ref, r.link_transaction_id, r.category_id])).toEqual([
      ['ref:412345678901:dr', null, 7],
      ['b', 42, null],
      ['atm', null, null],
    ])
    expect(summarise(rows, decisions)).toEqual({ add: 2, link: 1, spent: 36000 })
  })

  it('never sends duplicates, even if chosen', () => {
    const decisions = new Map<number, Decision>([[0, { choice: 'add', category_id: 1 }]])
    expect(toCommitRows([row({ status: 'duplicate' })], decisions)).toEqual([])
  })
})
