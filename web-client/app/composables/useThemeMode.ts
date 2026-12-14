import {
  THEME_OPTIONS,
  computeQuickTogglePreference,
  normalizeResolvedTheme,
  normalizeThemePreference,
  syncColorSchemeMeta,
  type ResolvedTheme,
  type ThemePreference,
} from '~/utils/themeMode'

let mediaQueryListenerAttached = false

export function useThemeMode() {
  const colorMode = useColorMode()
  const systemTheme = useState<ResolvedTheme>('purrcy:systemTheme', () => {
    if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
      return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
    }
    return 'light'
  })

  if (typeof window !== 'undefined' && typeof window.matchMedia === 'function' && !mediaQueryListenerAttached) {
    mediaQueryListenerAttached = true
    const mq = window.matchMedia('(prefers-color-scheme: dark)')
    systemTheme.value = mq.matches ? 'dark' : 'light'
    mq.addEventListener('change', (event) => {
      systemTheme.value = event.matches ? 'dark' : 'light'
    })
  }

  const preference = computed<ThemePreference>(() =>
    normalizeThemePreference(colorMode.preference),
  )

  const resolvedTheme = computed<ResolvedTheme>(() => {
    if (colorMode.value === 'dark' || colorMode.value === 'light') {
      return colorMode.value
    }
    return preference.value === 'system'
      ? systemTheme.value
      : normalizeResolvedTheme(preference.value)
  })

  const isDark = computed(() => resolvedTheme.value === 'dark')

  function setTheme(next: ThemePreference): void {
    colorMode.preference = next
    syncColorSchemeMeta(next)
  }

  function toggleTheme(): void {
    const next = computeQuickTogglePreference(resolvedTheme.value, systemTheme.value)
    setTheme(next)
  }

  return {
    preference,
    resolvedTheme,
    systemTheme: readonly(systemTheme),
    isDark,
    options: THEME_OPTIONS,
    setTheme,
    toggleTheme,
  }
}
