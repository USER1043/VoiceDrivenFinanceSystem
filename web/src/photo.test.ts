import { describe, expect, it } from 'vitest'
import { fitWithin } from './photo'

describe('fitWithin', () => {
  it('leaves small pictures alone', () => {
    expect(fitWithin(800, 600)).toEqual({ width: 800, height: 600 })
  })
  it('scales by the long side and keeps the shape', () => {
    expect(fitWithin(3000, 4000)).toEqual({ width: 1500, height: 2000 })
    expect(fitWithin(4000, 3000)).toEqual({ width: 2000, height: 1500 })
  })
  it('never rounds a side down to zero', () => {
    expect(fitWithin(1, 10000)).toEqual({ width: 1, height: 2000 })
  })
})
