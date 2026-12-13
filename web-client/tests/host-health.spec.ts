import { afterEach, describe, expect, it, vi } from 'vitest'
import { fetchHostHealth } from '../app/utils/hostHealth'

describe('fetchHostHealth', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('returns Host Node health metadata when /api/health succeeds', async () => {
    const mockFetch = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          status: 'ok',
          version: '0.1.0',
          protocol_version: 1,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    )

    const result = await fetchHostHealth('http://127.0.0.1:8787/', mockFetch)

    expect(mockFetch).toHaveBeenCalledWith('http://127.0.0.1:8787/api/health', {
      headers: { Accept: 'application/json' },
    })
    expect(result).toEqual({
      ok: true,
      health: {
        status: 'ok',
        version: '0.1.0',
        protocol_version: 1,
      },
    })
  })

  it('returns an error state when the Host Node is unreachable', async () => {
    const mockFetch = vi.fn().mockRejectedValue(new TypeError('Failed to fetch'))

    const result = await fetchHostHealth('http://127.0.0.1:8787', mockFetch)

    expect(result).toEqual({
      ok: false,
      error: 'Failed to fetch',
    })
  })

  it('returns an error state on non-2xx HTTP status', async () => {
    const mockFetch = vi.fn().mockResolvedValue(
      new Response('Service Unavailable', { status: 503 }),
    )

    const result = await fetchHostHealth('http://127.0.0.1:8787', mockFetch)

    expect(result).toEqual({
      ok: false,
      error: 'Host Node responded with HTTP 503',
    })
  })
})
