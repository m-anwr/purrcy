import type {
  MemoryEntryItem,
  MemoryListResponse,
  MemoryUpdateRequest,
  RollingSummaryResponse,
} from '../types/generated/types.gen'
import { createHostHttpClient, type AuthorizedFetchFn, type MemoryListParams } from './hostHttpClient'

export type MemoryCategory = MemoryEntryItem['category']
export type MemoryQueryOptions = MemoryListParams

export function fetchRollingSummary(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
): Promise<RollingSummaryResponse> {
  return createHostHttpClient(hostUrl, authorizedFetch).getRollingSummary()
}

export function resetRollingSummary(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
): Promise<RollingSummaryResponse> {
  return createHostHttpClient(hostUrl, authorizedFetch).resetRollingSummary()
}

export function fetchMemories(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  options: MemoryQueryOptions = {},
): Promise<MemoryListResponse> {
  return createHostHttpClient(hostUrl, authorizedFetch).listMemories(options)
}

export function updateMemory(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  memoryId: string,
  body: MemoryUpdateRequest,
): Promise<MemoryEntryItem> {
  return createHostHttpClient(hostUrl, authorizedFetch).updateMemory(memoryId, body)
}

export function deleteMemory(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  memoryId: string,
  reason?: string,
): Promise<MemoryEntryItem> {
  return createHostHttpClient(hostUrl, authorizedFetch).deleteMemory(memoryId, reason)
}
