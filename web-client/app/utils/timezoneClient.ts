import type {
  TimezoneSettingsResponse,
  TimezoneSettingsUpdateRequest,
} from '../types/generated/types.gen'
import { createHostHttpClient, type AuthorizedFetchFn } from './hostHttpClient'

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

export function fetchTimezoneSettings(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
): Promise<TimezoneSettingsResponse> {
  return createHostHttpClient(hostUrl, authorizedFetch).getTimezone()
}

export function updateTimezoneSettings(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  body: TimezoneSettingsUpdateRequest,
): Promise<TimezoneSettingsResponse> {
  return createHostHttpClient(hostUrl, authorizedFetch).setTimezone(body)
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
