import type {
  DiagnosticsResponse,
  HealthResponse,
  TokenResponse,
} from '../types/generated/types.gen'
import { type AuthClient, normalizeHostUrl } from './authClient'
import type { FetchLike } from './hostHealth'
import type { AuthorizedFetchFn } from './providersClient'

async function extractErrorDetail(response: Response, fallback: string): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown; message?: unknown }
    if (typeof body.detail === 'string' && body.detail.trim()) {
      return body.detail
    }
    if (typeof body.message === 'string' && body.message.trim()) {
      return body.message
    }
  } catch {
    // ignore non-JSON body
  }
  return `${fallback} (HTTP ${response.status})`
}

export async function fetchDiagnostics(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
): Promise<DiagnosticsResponse> {
  const response = await authorizedFetch(hostUrl, '/api/diagnostics', {
    method: 'GET',
  })
  if (!response.ok) {
    throw new Error(await extractErrorDetail(response, 'Unable to load Host Node diagnostics'))
  }
  return (await response.json()) as DiagnosticsResponse
}

export type UpdateHostUrlResult =
  | { ok: true; hostUrl: string; diagnostics: DiagnosticsResponse }
  | { ok: false; error: string }

export interface UpdateHostUrlOptions {
  client: AuthClient
  currentHostUrl: string
  nextHostUrl: string
  fetchFn?: FetchLike
}

/**
 * Validate a candidate Host Node URL (e.g. after a Quick Tunnel restart) against
 * unauthenticated GET /api/health and authenticated GET /api/diagnostics using the
 * existing Paired Device tokens before migrating storage and reconnecting /ws/agent.
 */
export async function updateHostUrlWithValidation(
  options: UpdateHostUrlOptions,
): Promise<UpdateHostUrlResult> {
  const fetchFn: FetchLike =
    options.fetchFn ?? ((input, init) => globalThis.fetch(input, init))
  const currentNorm = normalizeHostUrl(options.currentHostUrl)
  const nextNorm = normalizeHostUrl(options.nextHostUrl)

  if (!nextNorm) {
    return { ok: false, error: 'Enter a valid Host Node URL (e.g. https://...trycloudflare.com).' }
  }
  try {
    const parsed = new URL(nextNorm)
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
      return { ok: false, error: 'Host Node URL must start with http:// or https://.' }
    }
  } catch {
    return { ok: false, error: 'Enter a valid http:// or https:// Host Node URL.' }
  }

  const existingTokens = options.client.getTokens(currentNorm)
  if (!existingTokens) {
    return { ok: false, error: 'This browser is not paired with a Host Node.' }
  }

  // Step 1: Validate unauthenticated GET /api/health
  try {
    const healthResp = await fetchFn(`${nextNorm}/api/health`, {
      method: 'GET',
      headers: { Accept: 'application/json' },
    })
    if (!healthResp.ok) {
      return {
        ok: false,
        error: `Health check failed at ${nextNorm}/api/health (HTTP ${healthResp.status}).`,
      }
    }
    const health = (await healthResp.json()) as Partial<HealthResponse>
    if (typeof health.protocol_version !== 'number' || !health.status) {
      return {
        ok: false,
        error: 'Target URL did not return a valid Purrcy Host Node health response.',
      }
    }
  } catch (err) {
    const detail = err instanceof Error ? err.message : 'Network error'
    return {
      ok: false,
      error: `Unable to reach ${nextNorm}/api/health (${detail}).`,
    }
  }

  // Step 2: Validate authenticated GET /api/diagnostics using existing Paired Device token
  const isNative = typeof options.client.isNativeMode === 'function' && options.client.isNativeMode()
  let accessToken =
    (isNative && typeof options.client.getAccessToken === 'function'
      ? await options.client.getAccessToken(currentNorm)
      : null) ?? existingTokens.accessToken
  let updatedTokenOverrides:
    | { accessToken: string; refreshToken: string; expiresAt: number }
    | undefined

  try {
    let diagResp = await fetchFn(`${nextNorm}/api/diagnostics`, {
      method: 'GET',
      headers: {
        Authorization: `Bearer ${accessToken}`,
        Accept: 'application/json',
      },
    })

    // If the short-lived access JWT expired, attempt one refresh (delegated on Android)
    if (diagResp.status === 401 && isNative) {
      const refreshed = await options.client.refreshSingleFlight(currentNorm)
      if (refreshed) {
        accessToken = refreshed.accessToken
        diagResp = await fetchFn(`${nextNorm}/api/diagnostics`, {
          method: 'GET',
          headers: {
            Authorization: `Bearer ${accessToken}`,
            Accept: 'application/json',
          },
        })
      }
    } else if (diagResp.status === 401 && existingTokens.refreshToken) {
      const refreshResp = await fetchFn(`${nextNorm}/api/auth/refresh`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Accept: 'application/json',
        },
        body: JSON.stringify({ refresh_token: existingTokens.refreshToken }),
      })
      if (refreshResp.ok) {
        const refreshed = (await refreshResp.json()) as TokenResponse
        accessToken = refreshed.access_token
        updatedTokenOverrides = {
          accessToken: refreshed.access_token,
          refreshToken: refreshed.refresh_token,
          expiresAt: Date.now() + refreshed.expires_in * 1000,
        }
        diagResp = await fetchFn(`${nextNorm}/api/diagnostics`, {
          method: 'GET',
          headers: {
            Authorization: `Bearer ${accessToken}`,
            Accept: 'application/json',
          },
        })
      }
    }

    if (!diagResp.ok) {
      const reason =
        diagResp.status === 401
          ? 'The target Host Node rejected this Paired Device token. Make sure it is the same Host Node or re-pair.'
          : await extractErrorDetail(diagResp, 'Diagnostics check failed')
      return { ok: false, error: reason }
    }

    const diagnostics = (await diagResp.json()) as DiagnosticsResponse
    options.client.migrateHostUrl(currentNorm, nextNorm, updatedTokenOverrides)
    return { ok: true, hostUrl: nextNorm, diagnostics }
  } catch (err) {
    const detail = err instanceof Error ? err.message : 'Network error'
    return {
      ok: false,
      error: `Diagnostics verification failed at ${nextNorm} (${detail}).`,
    }
  }
}
