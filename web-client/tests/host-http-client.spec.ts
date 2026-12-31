import { describe, expect, it, vi } from 'vitest'
import { createHostHttpClient, extractHttpErrorDetail } from '../app/utils/hostHttpClient'

describe('HostHttpClient', () => {
  it('extracts JSON detail or falls back to status text', async () => {
    const jsonErr = new Response(JSON.stringify({ detail: 'Invalid cron expression' }), {
      status: 422,
      headers: { 'Content-Type': 'application/json' },
    })
    await expect(extractHttpErrorDetail(jsonErr, 'Failed')).resolves.toBe('Invalid cron expression')

    const textErr = new Response('Bad Gateway', { status: 502 })
    await expect(extractHttpErrorDetail(textErr, 'Failed')).resolves.toBe('Failed (502)')
  })

  it('routes autonomy, timezone, routines, and memory through one transport adapter', async () => {
    const calls: Array<{ hostUrl: string, path: string, method: string }> = []
    const authorizedFetch = vi.fn(async (hostUrl: string, path: string, init?: RequestInit) => {
      calls.push({ hostUrl, path, method: init?.method ?? 'GET' })
      if (path === '/api/routines/rt_1' && init?.method === 'DELETE') {
        return new Response(null, { status: 204 })
      }
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    })

    const api = createHostHttpClient('https://host.local', authorizedFetch)
    await api.getAutonomy()
    await api.setTimezone({ timezone: 'UTC' })
    await api.runRoutine('rt_1')
    await api.deleteRoutine('rt_1')
    await api.listMemories({ q: 'cats', category: 'preference', limit: 10, offset: 5 })

    expect(calls).toEqual([
      { hostUrl: 'https://host.local', path: '/api/settings/autonomy', method: 'GET' },
      { hostUrl: 'https://host.local', path: '/api/settings/timezone', method: 'PUT' },
      { hostUrl: 'https://host.local', path: '/api/routines/rt_1/run', method: 'POST' },
      { hostUrl: 'https://host.local', path: '/api/routines/rt_1', method: 'DELETE' },
      {
        hostUrl: 'https://host.local',
        path: '/api/memories?q=cats&category=preference&limit=10&offset=5',
        method: 'GET',
      },
    ])
  })
})
