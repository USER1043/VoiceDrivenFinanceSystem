import { describe, expect, it } from 'vitest'
import { fitWithin } from './photo'

describe('fitWithin', () => {
  it('leaves small pictures alone', () => {
    expect(fitWithin(800, 600)).toEqual({ width: 800, height: 600 })
  })
  it('scales big photos down and keeps their shape', () => {
    expect(fitWithin(3000, 4000)).toEqual({ width: 1500, height: 2000 })
    expect(fitWithin(4000, 3000)).toEqual({ width: 2000, height: 1500 })
  })
  it('keeps a long receipt wide enough to read', () => {
    const { width, height } = fitWithin(1000, 5000)
    expect(width).toBeGreaterThan(750)
    expect(height).toBeLessThanOrEqual(4000)
  })
  it('never rounds a side down to zero', () => {
    expect(fitWithin(1, 100_000)).toEqual({ width: 1, height: 4000 })
  })
})
