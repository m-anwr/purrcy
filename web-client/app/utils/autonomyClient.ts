import type {
  AutonomySettingsResponse,
  StandingApprovalRequest,
} from '../types/generated/types.gen'
import { createHostHttpClient, type AuthorizedFetchFn } from './hostHttpClient'

export function fetchAutonomySettings(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
): Promise<AutonomySettingsResponse> {
  return createHostHttpClient(hostUrl, authorizedFetch).getAutonomy()
}

export function updateAutonomyLevel(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  level: AutonomySettingsResponse['level'],
): Promise<AutonomySettingsResponse> {
  return createHostHttpClient(hostUrl, authorizedFetch).setAutonomyLevel(level)
}

export function addStandingApproval(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  body: StandingApprovalRequest,
): Promise<AutonomySettingsResponse> {
  return createHostHttpClient(hostUrl, authorizedFetch).addStandingApproval(body)
}

export function removeStandingApproval(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  kind: string,
  value: string,
): Promise<AutonomySettingsResponse> {
  return createHostHttpClient(hostUrl, authorizedFetch).removeStandingApproval(kind, value)
}