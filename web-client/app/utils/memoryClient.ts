import type {
  MemoryEntryItem,
  MemoryListResponse,
  MemoryUpdateRequest,
  RollingSummaryResponse,
} from '../types/generated/types.gen'
import type { AuthorizedFetchFn } from './providersClient'

export type MemoryCategory = MemoryEntryItem['category']

export interface MemoryQueryOptions {
  q?: string
  category?: MemoryCategory | 'all' | null
  includeInvalidated?: boolean
  limit?: number
  offset?: number
}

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

export async function fetchMemories(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  options: MemoryQueryOptions = {},
): Promise<MemoryListResponse> {
  const params = new URLSearchParams()
  if (options.q && options.q.trim()) {
    params.set('q', options.q.trim())
  }
  if (options.category && options.category !== 'all') {
    params.set('category', options.category)
  }
  if (options.includeInvalidated) {
    params.set('include_invalidated', 'true')
  }
  if (typeof options.limit === 'number') {
    params.set('limit', String(options.limit))
  }
  if (typeof options.offset === 'number' && options.offset > 0) {
    params.set('offset', String(options.offset))
  }
  const qs = params.toString()
  const path = qs ? `/api/memories?${qs}` : '/api/memories'
  const response = await authorizedFetch(hostUrl, path, { method: 'GET' })
  if (!response.ok) {
    throw new Error(await extractErrorDetail(response, 'Failed to load Memory Entries'))
  }
  return (await response.json()) as MemoryListResponse
}

export async function updateMemory(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  memoryId: string,
  body: MemoryUpdateRequest,
): Promise<MemoryEntryItem> {
  const response = await authorizedFetch(
    hostUrl,
    `/api/memories/${encodeURIComponent(memoryId)}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    },
  )
  if (!response.ok) {
    throw new Error(await extractErrorDetail(response, 'Failed to update Memory Entry'))
  }
  return (await response.json()) as MemoryEntryItem
}

export async function deleteMemory(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  memoryId: string,
  reason?: string,
): Promise<MemoryEntryItem> {
  const qs = reason && reason.trim() ? `?reason=${encodeURIComponent(reason.trim())}` : ''
  const response = await authorizedFetch(
    hostUrl,
    `/api/memories/${encodeURIComponent(memoryId)}${qs}`,
    { method: 'DELETE' },
  )
  if (!response.ok) {
    throw new Error(await extractErrorDetail(response, 'Failed to forget Memory Entry'))
  }
  return (await response.json()) as MemoryEntryItem
}
