import { describe, expect, it } from 'vitest'
import { isOverlayModeQuery, resolveEffectiveAppMode } from '../app/utils/overlayMode'

describe('overlayMode', () => {
  it('recognizes overlay=1 and overlay=true query values', () => {
    expect(isOverlayModeQuery({ overlay: '1' })).toBe(true)
    expect(isOverlayModeQuery({ overlay: 'true' })).toBe(true)
    expect(isOverlayModeQuery({ overlay: ['1'] })).toBe(true)
    expect(isOverlayModeQuery({ overlay: '0' })).toBe(false)
    expect(isOverlayModeQuery({ overlay: 'false' })).toBe(false)
    expect(isOverlayModeQuery({})).toBe(false)
  })

  it('forces Chat Mode in overlay without mutating stored Companion Mode', () => {
    expect(resolveEffectiveAppMode('companion', true)).toBe('chat')
    expect(resolveEffectiveAppMode('chat', true)).toBe('chat')
    expect(resolveEffectiveAppMode('companion', false)).toBe('companion')
    expect(resolveEffectiveAppMode('chat', false)).toBe('chat')
  })
})
