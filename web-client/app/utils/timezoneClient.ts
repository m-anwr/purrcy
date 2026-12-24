import type {
  TimezoneSettingsResponse,
  TimezoneSettingsUpdateRequest,
} from '../types/generated/types.gen'
import type { AuthorizedFetchFn } from './providersClient'

const FALLBACK_TIMEZONES = [
  'UTC',
  'America/New_York',
  'America/Chicago',
  'America/Denver',
  'America/Los_Angeles',
  'America/Toronto',
  'America/Sao_Paulo',
  'Europe/London',
  'Europe/Paris',
  'Europe/Berlin',
  'Europe/Amsterdam',
  'Europe/Madrid',
  'Europe/Rome',
  'Europe/Athens',
  'Europe/Istanbul',
  'Africa/Cairo',
  'Asia/Amman',
  'Asia/Riyadh',
  'Asia/Dubai',
  'Asia/Kolkata',
  'Asia/Bangkok',
  'Asia/Singapore',
  'Asia/Shanghai',
  'Asia/Tokyo',
  'Asia/Seoul',
  'Australia/Sydney',
  'Pacific/Auckland',
]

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

export async function fetchTimezoneSettings(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
): Promise<TimezoneSettingsResponse> {
  const response = await authorizedFetch(hostUrl, '/api/settings/timezone', { method: 'GET' })
  if (!response.ok) {
    throw new Error(await extractErrorDetail(response, 'Failed to load Time Zone settings'))
  }
  return (await response.json()) as TimezoneSettingsResponse
}

export async function updateTimezoneSettings(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  body: TimezoneSettingsUpdateRequest,
): Promise<TimezoneSettingsResponse> {
  const response = await authorizedFetch(hostUrl, '/api/settings/timezone', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!response.ok) {
    throw new Error(await extractErrorDetail(response, 'Failed to update Time Zone'))
  }
  return (await response.json()) as TimezoneSettingsResponse
}

export function detectDeviceTimezone(): string | null {
  try {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone
    return zone && zone.trim() ? zone.trim() : null
  }
  catch {
    return null
  }
}

export function listSupportedTimezones(): string[] {
  try {
    const intlWithSupported = Intl as typeof Intl & {
      supportedValuesOf?: (key: string) => string[]
    }
    if (typeof intlWithSupported.supportedValuesOf === 'function') {
      const zones = intlWithSupported.supportedValuesOf('timeZone')
      if (zones.length > 0) {
        return zones.includes('UTC') ? zones : ['UTC', ...zones]
      }
    }
  }
  catch {
    // Fall back to curated common zones
  }
  return FALLBACK_TIMEZONES
}
