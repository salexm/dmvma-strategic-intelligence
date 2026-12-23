import { describe, expect, it, vi } from 'vitest'
import { problem, serve, Status } from '../test/server'
import { ApiClient, ApiError } from './client'

describe('ApiClient', () => {
  it('leaves out empty filters and repeats lists', async () => {
    const calls = serve({ 'GET /x': {} })
    await new ApiClient().get('/x', { q: '', tier: null, page: 0, on: false, area: ['a', 'b'] })
    expect(calls[0]?.query.toString()).toBe('page=0&on=false&area=a&area=b')
  })

  it('renews an expired token once and repeats the request', async () => {
    let token = 'old'
    const calls = serve({
      'GET /x': (c: { token: string | null }) =>
        c.token === 'new' ? { ok: true } : problem(401, 'unauthorized', 'Sign in'),
    })
    const renew = vi.fn(() => {
      token = 'new'
      return Promise.resolve(true)
    })
    const api = new ApiClient({ token: () => Promise.resolve(token), renew })
    await expect(api.get('/x')).resolves.toEqual({ ok: true })
    expect(calls.map((c) => c.token)).toEqual(['old', 'new'])
  })

  it('gives up after one renewal', async () => {
    const calls = serve({ 'GET /x': problem(401, 'unauthorized', 'Sign in') })
    const api = new ApiClient({
      token: () => Promise.resolve('t'),
      renew: () => Promise.resolve(true),
    })
    await expect(api.get('/x')).rejects.toMatchObject({ status: 401 })
    expect(calls).toHaveLength(2)
  })

  it('keeps the server’s explanation, and survives answers it cannot read', async () => {
    serve({ 'GET /x': problem(409, 'conflict', 'Changed meanwhile', ['Reload']), 'GET /y': new Status(502) })
    await expect(new ApiClient().get('/x')).rejects.toMatchObject({
      status: 409,
      message: 'Changed meanwhile',
      details: ['Reload'],
    })
    await expect(new ApiClient().get('/y')).rejects.toMatchObject({ code: 'unreadable' })
  })

  it('reports an unreachable server as status 0', async () => {
    vi.stubGlobal('fetch', () => Promise.reject(new TypeError('network')))
    const failure = await new ApiClient().get('/x').catch((e: unknown) => e)
    expect(failure).toBeInstanceOf(ApiError)
    expect(failure).toMatchObject({ status: 0 })
  })
})
