import type { HealthResponse } from '../types/generated/types.gen'

export type HostHealthResult =
  | { ok: true; health: HealthResponse }
  | { ok: false; error: string }

export type FetchLike = (
  input: string | URL | Request,
  init?: RequestInit,
) => Promise<Response>

export async function fetchHostHealth(
  hostUrl: string,
  fetchFn: FetchLike = fetch,
): Promise<HostHealthResult> {
  const normalizedBase = hostUrl.replace(/\/+$/, '')
  try {
    const response = await fetchFn(`${normalizedBase}/api/health`, {
      headers: { Accept: 'application/json' },
    })
    if (!response.ok) {
      return {
        ok: false,
        error: `Host Node responded with HTTP ${response.status}`,
      }
    }
    const health = (await response.json()) as HealthResponse
    return { ok: true, health }
  } catch (err) {
    const message = err instanceof Error ? err.message : 'Unable to reach Host Node'
    return { ok: false, error: message }
  }
}
