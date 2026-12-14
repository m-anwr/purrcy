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

export async function fetchRollingSummary(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
): Promise<RollingSummaryResponse> {
  const response = await authorizedFetch(hostUrl, '/api/memories/summary', {
    method: 'GET',
  })
  if (!response.ok) {
    throw new Error(await extractErrorDetail(response, 'Failed to load Rolling Summary'))
  }
  return (await response.json()) as RollingSummaryResponse
}

export async function resetRollingSummary(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
): Promise<RollingSummaryResponse> {
  const response = await authorizedFetch(hostUrl, '/api/memories/summary', {
    method: 'DELETE',
  })
  if (!response.ok) {
    throw new Error(await extractErrorDetail(response, 'Failed to reset Rolling Summary'))
  }
  return (await response.json()) as RollingSummaryResponse
}
