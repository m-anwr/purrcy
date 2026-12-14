import type { TurnTraceResponse } from '../types/generated/types.gen'
import type { AuthorizedFetchFn } from './providersClient'

export async function fetchTurnTrace(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  turnId: string,
): Promise<TurnTraceResponse> {
  const response = await authorizedFetch(
    hostUrl,
    `/api/turns/${encodeURIComponent(turnId)}/trace`,
    { method: 'GET' },
  )
  if (!response.ok) {
    let detail = `Failed to load Turn Trace (${response.status})`
    try {
      const body = (await response.json()) as { detail?: string }
      if (body.detail) {
        detail = body.detail
      }
    } catch {
      // Ignore non-JSON error bodies
    }
    throw new Error(detail)
  }
  return (await response.json()) as TurnTraceResponse
}

export function formatLatencyMs(latencyMs: number | null | undefined): string {
  if (typeof latencyMs !== 'number' || Number.isNaN(latencyMs)) {
    return '—'
  }
  if (latencyMs < 1000) {
    return `${latencyMs} ms`
  }
  return `${(latencyMs / 1000).toFixed(2)}s`
}

export function prettyPrintJson(raw: string): string {
  try {
    return JSON.stringify(JSON.parse(raw), null, 2)
  } catch {
    return raw
  }
}
