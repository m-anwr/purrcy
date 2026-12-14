import type { RollingSummaryResponse } from '../types/generated/types.gen'
import type { AuthorizedFetchFn } from './providersClient'

async function extractErrorDetail(response: Response, fallback: string): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: string }
    if (body.detail) {
      return body.detail
    }
  } catch {
    // Ignore non-JSON error bodies
  }
  return `${fallback} (${response.status})`
}

async function requestRollingSummary(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  method: 'GET' | 'DELETE',
  fallbackError: string,
): Promise<RollingSummaryResponse> {
  const response = await authorizedFetch(hostUrl, '/api/memories/summary', { method })
  if (!response.ok) {
    throw new Error(await extractErrorDetail(response, fallbackError))
  }
  return (await response.json()) as RollingSummaryResponse
}

export function fetchRollingSummary(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
): Promise<RollingSummaryResponse> {
  return requestRollingSummary(authorizedFetch, hostUrl, 'GET', 'Failed to load Rolling Summary')
}

export function resetRollingSummary(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
): Promise<RollingSummaryResponse> {
  return requestRollingSummary(authorizedFetch, hostUrl, 'DELETE', 'Failed to reset Rolling Summary')
}
