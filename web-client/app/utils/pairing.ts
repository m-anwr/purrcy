export interface LocationLike {
  pathname: string
  search: string
  hash: string
}

export interface HistoryLike {
  replaceState(data: unknown, unused: string, url?: string | URL | null): void
}

export interface ParsedPairingFragment {
  hostUrl: string | null
  code: string | null
  replaceConfirmed?: boolean
}

/**
 * Parse `#host=...&code=...` from the URL fragment and immediately strip the fragment
 * via `history.replaceState` so the Pairing Code never lingers in browser history.
 */
export function parseAndStripPairingFragment(
  locationLike: LocationLike,
  historyLike: HistoryLike,
): ParsedPairingFragment {
  const rawHash = locationLike.hash ?? ''
  if (!rawHash || rawHash === '#') {
    return { hostUrl: null, code: null }
  }

  const params = new URLSearchParams(rawHash.startsWith('#') ? rawHash.slice(1) : rawHash)
  const hostUrl = params.get('host')?.trim() || null
  const code = params.get('code')?.trim() || null
  const replaceConfirmed = params.get('confirmed') === '1'

  const cleanUrl = `${locationLike.pathname}${locationLike.search}`
  historyLike.replaceState(null, '', cleanUrl)

  return replaceConfirmed ? { hostUrl, code, replaceConfirmed: true } : { hostUrl, code }
}

/**
 * Parse a pairing deep link or QR payload such as
 * `purrcy://pair#host=...&code=...` or `https://.../pair#host=...&code=...`.
 */
export function parsePairingQrPayload(raw: string): ParsedPairingFragment {
  const trimmed = raw.trim()
  if (!trimmed) {
    return { hostUrl: null, code: null }
  }
  try {
    const url = new URL(trimmed)
    const hashParams = new URLSearchParams(url.hash.startsWith('#') ? url.hash.slice(1) : url.hash)
    const hostUrl = hashParams.get('host')?.trim() || url.searchParams.get('host')?.trim() || null
    const code = hashParams.get('code')?.trim() || url.searchParams.get('code')?.trim() || null
    return { hostUrl, code }
  } catch {
    const hashIndex = trimmed.indexOf('#')
    if (hashIndex === -1) {
      return { hostUrl: null, code: null }
    }
    const params = new URLSearchParams(trimmed.slice(hashIndex + 1))
    return {
      hostUrl: params.get('host')?.trim() || null,
      code: params.get('code')?.trim() || null,
    }
  }
}

export function suggestDeviceName(userAgent?: string): string {
  const ua = userAgent ?? (typeof navigator !== 'undefined' ? navigator.userAgent : '')
  if (!ua) {
    return 'Web Browser'
  }

  let browser = 'Browser'
  if (/Edg\//i.test(ua)) browser = 'Edge'
  else if (/Firefox\//i.test(ua)) browser = 'Firefox'
  else if (/Chrome\//i.test(ua)) browser = 'Chrome'
  else if (/Safari\//i.test(ua)) browser = 'Safari'

  let os = ''
  if (/iPhone/i.test(ua)) os = 'iPhone'
  else if (/iPad/i.test(ua)) os = 'iPad'
  else if (/Android/i.test(ua)) os = 'Android'
  else if (/Mac OS X|Macintosh/i.test(ua)) os = 'macOS'
  else if (/Windows/i.test(ua)) os = 'Windows'
  else if (/Linux/i.test(ua)) os = 'Linux'

  return os ? `${browser} on ${os}` : browser
}

export function isAndroidBrowser(userAgent?: string): boolean {
  const ua = userAgent ?? (typeof navigator !== 'undefined' ? navigator.userAgent : '')
  return /Android/i.test(ua)
}

export function buildAndroidPairingDeepLink(hostUrl: string, code: string): string {
  const parts: string[] = []
  const trimmedHost = hostUrl.trim()
  const trimmedCode = code.trim()
  if (trimmedHost) {
    parts.push(`host=${encodeURIComponent(trimmedHost)}`)
  }
  if (trimmedCode) {
    parts.push(`code=${encodeURIComponent(trimmedCode)}`)
  }
  return parts.length > 0 ? `purrcy://pair#${parts.join('&')}` : 'purrcy://pair'
}

export function getPairingErrorHint(status: number): string {
  if (status === 401) {
    return 'Invalid Pairing Code. Double-check the code printed by `purrcy pair` on your Host Node.'
  }
  if (status === 410) {
    return 'This Pairing Code has expired or was already used. Run `purrcy pair` on your Host Node to generate a new code.'
  }
  if (status === 429) {
    return 'Too many pairing attempts. Wait a minute before trying again.'
  }
  return `Pairing failed (HTTP ${status}). Verify your Host Node URL and try again.`
}
