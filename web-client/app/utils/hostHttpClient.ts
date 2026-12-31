/**
 * Deep Host Node HTTP client module.
 *
 * Centralizes AuthorizedFetchFn, JSON/blob/void request framing, and unified
 * FastAPI error-detail extraction behind one ports-&-adapters transport seam.
 */

import type {
  AutonomySettingsResponse,
  DiagnosticsResponse,
  MemoryEntryItem,
  MemoryListResponse,
  MemoryUpdateRequest,
  RollingSummaryResponse,
  RoutineSnapshot,
  StandingApprovalRequest,
  TimezoneSettingsResponse,
  TimezoneSettingsUpdateRequest,
} from '../types/generated/types.gen'

export type AuthorizedFetchFn = (
  hostUrl: string,
  path: string,
  init?: RequestInit,
) => Promise<Response>

export async function extractHttpErrorDetail(
  response: Response,
  fallback: string,
): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown }
    if (typeof body.detail === 'string' && body.detail.trim()) {
      return body.detail.trim()
    }
  }
  catch {
    // Ignore non-JSON error bodies
  }
  return `${fallback} (${response.status})`
}

export interface MemoryListParams {
  q?: string
  category?: MemoryEntryItem['category'] | 'all' | null
  includeInvalidated?: boolean
  limit?: number
  offset?: number
}

export class HostHttpClient {
  constructor(
    private readonly getHostUrl: () => string,
    private readonly authorizedFetch: AuthorizedFetchFn,
  ) {}

  get hostUrl(): string {
    return this.getHostUrl()
  }

  rawFetch(path: string, init?: RequestInit): Promise<Response> {
    return this.authorizedFetch(this.getHostUrl(), path, init)
  }

  async requestJson<T>(
    path: string,
    fallbackError: string,
    init: RequestInit = { method: 'GET' },
  ): Promise<T> {
    const response = await this.rawFetch(path, init)
    if (!response.ok) {
      throw new Error(await extractHttpErrorDetail(response, fallbackError))
    }
    return (await response.json()) as T
  }

  async requestVoid(
    path: string,
    fallbackError: string,
    init: RequestInit,
  ): Promise<void> {
    const response = await this.rawFetch(path, init)
    if (!response.ok) {
      throw new Error(await extractHttpErrorDetail(response, fallbackError))
    }
  }

  async sendJson<T>(
    method: 'POST' | 'PUT' | 'PATCH',
    path: string,
    body: unknown,
    fallbackError: string,
  ): Promise<T> {
    return this.requestJson<T>(path, fallbackError, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })
  }

  // ---- Autonomy ----
  getAutonomy(): Promise<AutonomySettingsResponse> {
    return this.requestJson('/api/settings/autonomy', 'Failed to load Autonomy settings')
  }

  setAutonomyLevel(level: AutonomySettingsResponse['level']): Promise<AutonomySettingsResponse> {
    return this.sendJson('PUT', '/api/settings/autonomy', { level }, 'Failed to update Autonomy Level')
  }

  addStandingApproval(body: StandingApprovalRequest): Promise<AutonomySettingsResponse> {
    return this.sendJson(
      'POST',
      '/api/settings/autonomy/standing-approvals',
      body,
      'Failed to add Standing Approval',
    )
  }

  removeStandingApproval(kind: string, value: string): Promise<AutonomySettingsResponse> {
    const query = `kind=${encodeURIComponent(kind)}&value=${encodeURIComponent(value)}`
    return this.requestJson(
      `/api/settings/autonomy/standing-approvals?${query}`,
      'Failed to revoke Standing Approval',
      { method: 'DELETE' },
    )
  }

  // ---- Timezone ----
  getTimezone(): Promise<TimezoneSettingsResponse> {
    return this.requestJson('/api/settings/timezone', 'Failed to load Time Zone settings')
  }

  setTimezone(body: TimezoneSettingsUpdateRequest): Promise<TimezoneSettingsResponse> {
    return this.sendJson('PUT', '/api/settings/timezone', body, 'Failed to update Time Zone')
  }

  // ---- Routines ----
  listRoutines(): Promise<RoutineSnapshot[]> {
    return this.requestJson('/api/routines', 'Could not load Routines')
  }

  toggleRoutine(id: string, enabled: boolean): Promise<RoutineSnapshot> {
    const verb = enabled ? 'resume' : 'pause'
    return this.sendJson(
      'PATCH',
      `/api/routines/${encodeURIComponent(id)}`,
      { enabled },
      `Could not ${verb} this Routine`,
    )
  }

  runRoutine(id: string): Promise<RoutineSnapshot> {
    return this.requestJson(
      `/api/routines/${encodeURIComponent(id)}/run`,
      'Could not run this Routine',
      { method: 'POST' },
    )
  }

  deleteRoutine(id: string): Promise<void> {
    return this.requestVoid(
      `/api/routines/${encodeURIComponent(id)}`,
      'Could not delete this Routine',
      { method: 'DELETE' },
    )
  }

  // ---- Memory ----
  getRollingSummary(): Promise<RollingSummaryResponse> {
    return this.requestJson('/api/memories/summary', 'Failed to load Rolling Summary')
  }

  resetRollingSummary(): Promise<RollingSummaryResponse> {
    return this.requestJson('/api/memories/summary', 'Failed to reset Rolling Summary', {
      method: 'DELETE',
    })
  }

  listMemories(options: MemoryListParams = {}): Promise<MemoryListResponse> {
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
    return this.requestJson(
      qs ? `/api/memories?${qs}` : '/api/memories',
      'Failed to load Memory Entries',
    )
  }

  updateMemory(memoryId: string, body: MemoryUpdateRequest): Promise<MemoryEntryItem> {
    return this.sendJson(
      'PATCH',
      `/api/memories/${encodeURIComponent(memoryId)}`,
      body,
      'Failed to update Memory Entry',
    )
  }

  deleteMemory(memoryId: string, reason?: string): Promise<MemoryEntryItem> {
    const qs = reason && reason.trim() ? `?reason=${encodeURIComponent(reason.trim())}` : ''
    return this.requestJson(
      `/api/memories/${encodeURIComponent(memoryId)}${qs}`,
      'Failed to forget Memory Entry',
      { method: 'DELETE' },
    )
  }

  // ---- Diagnostics ----
  getDiagnostics(): Promise<DiagnosticsResponse> {
    return this.requestJson('/api/diagnostics', 'Failed to load diagnostics')
  }
}

export function createHostHttpClient(
  hostUrl: string | (() => string),
  authorizedFetch: AuthorizedFetchFn,
): HostHttpClient {
  const getter = typeof hostUrl === 'function' ? hostUrl : () => hostUrl
  return new HostHttpClient(getter, authorizedFetch)
}
