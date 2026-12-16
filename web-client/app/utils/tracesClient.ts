import type {
  BackgroundTaskCancelResponse,
  BackgroundTaskListResponse,
  BackgroundTaskTraceResponse,
  TurnTraceResponse,
} from '../types/generated/types.gen'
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

export async function fetchBackgroundTasks(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  params: { limit?: number; activeOnly?: boolean } = {},
): Promise<BackgroundTaskListResponse> {
  const search = new URLSearchParams()
  if (params.limit !== undefined) {
    search.set('limit', String(params.limit))
  }
  if (params.activeOnly) {
    search.set('active_only', 'true')
  }
  const query = search.toString()
  const response = await authorizedFetch(
    hostUrl,
    `/api/background-tasks${query ? `?${query}` : ''}`,
    { method: 'GET' },
  )
  if (!response.ok) {
    throw new Error(`Failed to load Background Tasks (${response.status})`)
  }
  return (await response.json()) as BackgroundTaskListResponse
}

export async function fetchBackgroundTaskTrace(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  taskId: string,
): Promise<BackgroundTaskTraceResponse> {
  const response = await authorizedFetch(
    hostUrl,
    `/api/background-tasks/${encodeURIComponent(taskId)}`,
    { method: 'GET' },
  )
  if (!response.ok) {
    let detail = `Failed to load Background Task trace (${response.status})`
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
  return (await response.json()) as BackgroundTaskTraceResponse
}

export async function cancelBackgroundTaskRest(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  taskId: string,
): Promise<BackgroundTaskCancelResponse> {
  const response = await authorizedFetch(
    hostUrl,
    `/api/background-tasks/${encodeURIComponent(taskId)}/cancel`,
    { method: 'POST' },
  )
  if (!response.ok) {
    throw new Error(`Failed to cancel Background Task (${response.status})`)
  }
  return (await response.json()) as BackgroundTaskCancelResponse
}

export type TraceScreenshotFetchResult =
  | { status: 'ok'; blob: Blob }
  | { status: 'expired' }

export async function fetchTraceScreenshot(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  toolRunId: string,
): Promise<TraceScreenshotFetchResult> {
  const response = await authorizedFetch(
    hostUrl,
    `/api/browser/traces/${encodeURIComponent(toolRunId)}/screenshot`,
    {
      method: 'GET',
      headers: { Accept: 'image/*' },
    },
  )
  if (response.status === 404 || response.status === 410) {
    return { status: 'expired' }
  }
  if (!response.ok) {
    throw new Error(`Failed to load screenshot (${response.status})`)
  }
  return { status: 'ok', blob: await response.blob() }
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
