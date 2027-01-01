import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from './api'

afterEach(() => vi.unstubAllGlobals())

function stubFetch(status = 200) {
  const fetch = vi.fn(async () => new Response(JSON.stringify({ id: 1 }), { status }))
  vi.stubGlobal('fetch', fetch)
  return fetch
}

describe('api.post', () => {
  it('sends a double tap once', async () => {
    const fetch = stubFetch()
    const results = await Promise.all([api.post('/x', { a: 1 }), api.post('/x', { a: 1 })])
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(results).toEqual([{ id: 1 }, { id: 1 }])
  })
  it('sends different entries, and the same one again later', async () => {
    const fetch = stubFetch()
    await Promise.all([api.post('/x', { a: 1 }), api.post('/x', { a: 2 }), api.post('/y', { a: 1 })])
    await api.post('/x', { a: 1 })
    expect(fetch).toHaveBeenCalledTimes(4)
  })
  it('can be retried after a failure', async () => {
    stubFetch(500)
    await expect(api.post('/x')).rejects.toThrow()
    const fetch = stubFetch()
    await api.post('/x')
    expect(fetch).toHaveBeenCalledTimes(1)
  })
})
