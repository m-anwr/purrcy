export type ThemePreference = 'system' | 'light' | 'dark'
export type ResolvedTheme = 'light' | 'dark'

export interface ThemeOption {
  id: ThemePreference
  label: string
  description: string
}

export const THEME_OPTIONS: readonly ThemeOption[] = [
  {
    id: 'system',
    label: 'System',
    description: 'Match your device or OS color scheme automatically.',
  },
  {
    id: 'light',
    label: 'Light',
    description: 'Always use the bright light theme on this device.',
  },
  {
    id: 'dark',
    label: 'Dark',
    description: 'Always use the low-glare dark theme on this device.',
  },
]

export function normalizeThemePreference(value: string | null | undefined): ThemePreference {
  if (value === 'light' || value === 'dark' || value === 'system') {
    return value
  }
  return 'system'
}

export function normalizeResolvedTheme(value: string | null | undefined): ResolvedTheme {
  return value === 'dark' ? 'dark' : 'light'
}

export function resolveColorSchemeMeta(preference: ThemePreference): 'light dark' | 'light' | 'dark' {
  if (preference === 'light') return 'light'
  if (preference === 'dark') return 'dark'
  return 'light dark'
}

/**
 * Two-state quick toggle rule:
 * Always switch to the opposite of the currently rendered scheme.
 * If that target matches the current system preference, return `'system'`
 * so the site resumes following future OS changes instead of invisibly pinning.
 */
export function computeQuickTogglePreference(
  rendered: ResolvedTheme,
  system: ResolvedTheme,
): ThemePreference {
  const target: ResolvedTheme = rendered === 'dark' ? 'light' : 'dark'
  return target === system ? 'system' : target
}

export function syncColorSchemeMeta(
  preference: ThemePreference,
  doc?: Document | null,
): void {
  const targetDoc = doc ?? (typeof document !== 'undefined' ? document : null)
  if (!targetDoc?.head) {
    return
  }
  const content = resolveColorSchemeMeta(preference)
  let meta = targetDoc.head.querySelector<HTMLMetaElement>('meta[name="color-scheme"]')
  if (!meta) {
    meta = targetDoc.createElement('meta')
    meta.name = 'color-scheme'
    targetDoc.head.appendChild(meta)
  }
  if (meta.content !== content) {
    meta.content = content
  }
}
