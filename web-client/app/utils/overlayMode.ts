import type { AppMode } from '~/utils/appMode'

type QueryValue = string | null | undefined | Array<string | null | undefined>

export function isOverlayModeQuery(query: Record<string, QueryValue> | null | undefined): boolean {
  const raw = query?.overlay
  const first = Array.isArray(raw) ? raw[0] : raw
  return first === '1' || first === 'true'
}

export function resolveEffectiveAppMode(savedMode: AppMode, isOverlay: boolean): AppMode {
  return isOverlay ? 'chat' : savedMode
}
