import { describe, expect, it } from 'vitest'
import {
  THEME_OPTIONS,
  computeQuickTogglePreference,
  normalizeResolvedTheme,
  normalizeThemePreference,
  resolveColorSchemeMeta,
  syncColorSchemeMeta,
} from '../app/utils/themeMode'

describe('themeMode utilities', () => {
  it('exposes system, light, and dark options', () => {
    expect(THEME_OPTIONS.map((o) => o.id)).toEqual(['system', 'light', 'dark'])
  })

  it('normalizes unknown preference values safely to system', () => {
    expect(normalizeThemePreference('light')).toBe('light')
    expect(normalizeThemePreference('dark')).toBe('dark')
    expect(normalizeThemePreference('system')).toBe('system')
    expect(normalizeThemePreference(null)).toBe('system')
    expect(normalizeThemePreference('sepia')).toBe('system')
  })

  it('normalizes resolved theme values to light or dark', () => {
    expect(normalizeResolvedTheme('dark')).toBe('dark')
    expect(normalizeResolvedTheme('light')).toBe('light')
    expect(normalizeResolvedTheme(undefined)).toBe('light')
  })

  it('maps preference to color-scheme meta content', () => {
    expect(resolveColorSchemeMeta('system')).toBe('light dark')
    expect(resolveColorSchemeMeta('light')).toBe('light')
    expect(resolveColorSchemeMeta('dark')).toBe('dark')
  })

  it('switches to the opposite scheme and reverts to system when matching OS preference', () => {
    // OS is light: toggling from light pins dark; toggling back reverts to system
    expect(computeQuickTogglePreference('light', 'light')).toBe('dark')
    expect(computeQuickTogglePreference('dark', 'light')).toBe('system')

    // OS is dark: toggling from dark pins light; toggling back reverts to system
    expect(computeQuickTogglePreference('dark', 'dark')).toBe('light')
    expect(computeQuickTogglePreference('light', 'dark')).toBe('system')
  })

  it('syncs <meta name="color-scheme"> in document.head', () => {
    document.head.innerHTML = ''
    syncColorSchemeMeta('dark', document)
    const meta = document.head.querySelector<HTMLMetaElement>('meta[name="color-scheme"]')
    expect(meta?.content).toBe('dark')

    syncColorSchemeMeta('light', document)
    expect(meta?.content).toBe('light')

    syncColorSchemeMeta('system', document)
    expect(meta?.content).toBe('light dark')
  })
})
