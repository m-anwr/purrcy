import type {
  AutonomySettingsResponse,
  StandingApprovalRequest,
} from '../types/generated/types.gen'
import type { AuthorizedFetchFn } from './providersClient'

async function extractErrorDetail(response: Response, fallback: string): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: string }
    if (body.detail) {
      return body.detail
    }
  }
  catch {
    // Ignore non-JSON error bodies
  }
  return `${fallback} (${response.status})`
}

export async function fetchAutonomySettings(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
): Promise<AutonomySettingsResponse> {
  const response = await authorizedFetch(hostUrl, '/api/settings/autonomy', { method: 'GET' })
  if (!response.ok) {
    throw new Error(await extractErrorDetail(response, 'Failed to load Autonomy settings'))
  }
  return (await response.json()) as AutonomySettingsResponse
}

export async function updateAutonomyLevel(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  level: AutonomySettingsResponse['level'],
): Promise<AutonomySettingsResponse> {
  const response = await authorizedFetch(hostUrl, '/api/settings/autonomy', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ level }),
  })
  if (!response.ok) {
    throw new Error(await extractErrorDetail(response, 'Failed to update Autonomy Level'))
  }
  return (await response.json()) as AutonomySettingsResponse
}

export async function addStandingApproval(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  body: StandingApprovalRequest,
): Promise<AutonomySettingsResponse> {
  const response = await authorizedFetch(hostUrl, '/api/settings/autonomy/standing-approvals', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!response.ok) {
    throw new Error(await extractErrorDetail(response, 'Failed to add Standing Approval'))
  }
  return (await response.json()) as AutonomySettingsResponse
}

export async function removeStandingApproval(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  kind: string,
  value: string,
): Promise<AutonomySettingsResponse> {
  const query = `kind=${encodeURIComponent(kind)}&value=${encodeURIComponent(value)}`
  const response = await authorizedFetch(
    hostUrl,
    `/api/settings/autonomy/standing-approvals?${query}`,
    { method: 'DELETE' },
  )
  if (!response.ok) {
    throw new Error(await extractErrorDetail(response, 'Failed to revoke Standing Approval'))
  }
  return (await response.json()) as AutonomySettingsResponse
}