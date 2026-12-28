import { mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import CompanionMascot from '../app/components/CompanionMascot.vue'
import CompanionView from '../app/components/CompanionView.vue'
import SpeechSettings from '../app/components/SpeechSettings.vue'
import {
  CAT_SOUND_STORAGE_KEY,
  DEFAULT_CAT_SOUND_PREFERENCE,
  MEOW_MAX_INTERVAL_MS,
  MEOW_MIN_INTERVAL_MS,
  MEOW_RETRY_MAX_DELAY_MS,
  MEOW_RETRY_MIN_DELAY_MS,
  MEOW_URL,
  MEOW_VOLUME,
  POST_PETTING_MEOW_MAX_DELAY_MS,
  POST_PETTING_MEOW_MIN_DELAY_MS,
  PURR_FADE_IN_MS,
  PURR_FADE_OUT_MS,
  PURR_URL,
  PURR_VOLUME,
  getCatSoundPreference,
  isCatSoundSupported,
  loadCatSoundPreference,
  normalizeCatSoundPreference,
  playMeow,
  resetCatSounds,
  saveCatSoundPreference,
  startMeowScheduler,
  startPurr,
  stopMeowScheduler,
  stopPurr,
  unlockAudio,
  updateCatSoundPreference,
} from '../app/utils/catSounds'

class MockAudio {
  static instances: MockAudio[] = []
  src: string
  loop = false
  preload = ''
  muted = false
  paused = true
  currentTime = 0
  onended: (() => void) | null = null
  onerror: (() => void) | null = null
  private _volume = 1

  play = vi.fn(() => {
    this.paused = false
    return Promise.resolve()
  })

  pause = vi.fn(() => {
    this.paused = true
  })

  cloneNode = vi.fn(() => {
    const clone = new MockAudio(this.src)
    clone.loop = this.loop
    clone.volume = this.volume
    clone.muted = this.muted
    return clone
  })

  get volume(): number {
    return this._volume
  }

  set volume(value: number) {
    this._volume = value
  }

  constructor(src = '') {
    this.src = src
    MockAudio.instances.push(this)
  }
}

function meowInstances() {
  return MockAudio.instances.filter(audio => audio.src === MEOW_URL)
}

function playedMeows() {
  return meowInstances().filter(audio => audio.play.mock.calls.length > 0)
}

function purrInstance() {
  return MockAudio.instances.find(audio => audio.src === PURR_URL)
}

beforeEach(() => {
  resetCatSounds()
  localStorage.clear()
  MockAudio.instances = []
  vi.stubGlobal('Audio', MockAudio)
})

afterEach(() => {
  resetCatSounds()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('cat sound preferences', () => {
  it('defaults both toggles on and persists changes per device', () => {
    expect(DEFAULT_CAT_SOUND_PREFERENCE).toEqual({ enabled: true, meowEnabled: true })
    expect(loadCatSoundPreference()).toEqual({ enabled: true, meowEnabled: true })
    expect(normalizeCatSoundPreference({ enabled: 'yes', meowEnabled: 0 })).toEqual({
      enabled: true,
      meowEnabled: true,
    })

    const updated = updateCatSoundPreference({ meowEnabled: false })
    expect(updated).toEqual({ enabled: true, meowEnabled: false })
    expect(getCatSoundPreference()).toEqual({ enabled: true, meowEnabled: false })
    expect(JSON.parse(localStorage.getItem(CAT_SOUND_STORAGE_KEY) ?? '{}')).toEqual({
      enabled: true,
      meowEnabled: false,
    })
    expect(loadCatSoundPreference()).toEqual({ enabled: true, meowEnabled: false })

    saveCatSoundPreference({ enabled: false, meowEnabled: true })
    expect(loadCatSoundPreference()).toEqual({ enabled: false, meowEnabled: true })
  })

  it('reports support and degrades safely when Audio is missing', () => {
    expect(isCatSoundSupported()).toBe(true)
    vi.stubGlobal('Audio', undefined)
    expect(isCatSoundSupported()).toBe(false)

    expect(() => startPurr()).not.toThrow()
    expect(() => stopPurr()).not.toThrow()
    expect(() => playMeow()).not.toThrow()
    expect(() => startMeowScheduler()).not.toThrow()
    expect(() => stopMeowScheduler()).not.toThrow()
    expect(() => unlockAudio()).not.toThrow()
    expect(MockAudio.instances).toHaveLength(0)
  })
})

describe('purr playback', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  it('starts a looping purr with a fade-in and is idempotent', () => {
    startPurr()

    expect(MockAudio.instances).toHaveLength(1)
    const audio = purrInstance()!
    expect(audio).toBeDefined()
    expect(audio.loop).toBe(true)
    expect(audio.play).toHaveBeenCalledTimes(1)
    expect(audio.volume).toBe(0)

    vi.advanceTimersByTime(PURR_FADE_IN_MS - 20)
    expect(audio.volume).toBeGreaterThan(0)
    expect(audio.volume).toBeLessThan(PURR_VOLUME)

    vi.advanceTimersByTime(20)
    expect(audio.volume).toBeCloseTo(PURR_VOLUME, 5)

    startPurr()
    expect(MockAudio.instances).toHaveLength(1)
    expect(audio.play).toHaveBeenCalledTimes(1)
  })

  it('fades out over ~500ms, pauses, and clears its interval', () => {
    startPurr()
    vi.advanceTimersByTime(PURR_FADE_IN_MS)
    const audio = purrInstance()!

    stopPurr()
    expect(audio.pause).not.toHaveBeenCalled()

    vi.advanceTimersByTime(PURR_FADE_OUT_MS - 100)
    expect(audio.volume).toBeGreaterThan(0)
    expect(audio.volume).toBeLessThan(PURR_VOLUME)

    vi.advanceTimersByTime(150)
    expect(audio.volume).toBe(0)
    expect(audio.pause).toHaveBeenCalledTimes(1)
    expect(audio.paused).toBe(true)
    expect(audio.currentTime).toBe(0)
    expect(vi.getTimerCount()).toBe(0)

    stopPurr()
    expect(audio.pause).toHaveBeenCalledTimes(1)
  })

  it('reverses a fading-out purr when petting resumes before the linger ends', () => {
    startPurr()
    vi.advanceTimersByTime(PURR_FADE_IN_MS)
    const audio = purrInstance()!

    stopPurr()
    vi.advanceTimersByTime(200)
    expect(audio.volume).toBeGreaterThan(0)
    expect(audio.volume).toBeLessThan(PURR_VOLUME)

    startPurr()
    expect(audio.pause).not.toHaveBeenCalled()
    expect(audio.play).toHaveBeenCalledTimes(1)

    vi.advanceTimersByTime(PURR_FADE_IN_MS)
    expect(audio.volume).toBeCloseTo(PURR_VOLUME, 5)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('is a no-op when disabled and stops a playing purr', () => {
    startPurr()
    vi.advanceTimersByTime(PURR_FADE_IN_MS)
    const audio = purrInstance()!

    updateCatSoundPreference({ enabled: false })
    expect(audio.pause).toHaveBeenCalledTimes(1)
    expect(audio.volume).toBe(0)
    expect(vi.getTimerCount()).toBe(0)

    startPurr()
    vi.advanceTimersByTime(1000)
    expect(MockAudio.instances).toHaveLength(1)
    expect(audio.play).toHaveBeenCalledTimes(1)

    playMeow()
    expect(MockAudio.instances).toHaveLength(1)
  })
})

describe('meow playback', () => {
  it('clones the meow element so overlapping meows can layer', () => {
    playMeow()

    const template = meowInstances()[0]!
    expect(template).toBeDefined()
    expect(MockAudio.instances).toHaveLength(2)
    const first = meowInstances()[1]!
    expect(first).not.toBe(template)
    expect(first.loop).toBe(false)
    expect(first.muted).toBe(false)
    expect(first.volume).toBe(MEOW_VOLUME)
    expect(first.play).toHaveBeenCalledTimes(1)

    playMeow()
    expect(MockAudio.instances).toHaveLength(3)
    const second = meowInstances()[2]!
    expect(second).not.toBe(first)
    expect(first.play).toHaveBeenCalledTimes(1)
    expect(second.play).toHaveBeenCalledTimes(1)
  })

  it('respects the occasional meow toggle', () => {
    updateCatSoundPreference({ meowEnabled: false })
    playMeow()
    expect(MockAudio.instances).toHaveLength(0)
  })
})

describe('autoplay unlock', () => {
  it('primes once and is safe to call repeatedly', async () => {
    unlockAudio()
    unlockAudio()
    unlockAudio()

    const templates = meowInstances()
    expect(templates).toHaveLength(1)
    expect(templates[0]!.play).toHaveBeenCalledTimes(1)

    await Promise.resolve()
    expect(templates[0]!.muted).toBe(false)
    expect(templates[0]!.pause).toHaveBeenCalled()
  })

  it('does nothing while cat sounds are disabled', () => {
    updateCatSoundPreference({ enabled: false })
    unlockAudio()
    expect(MockAudio.instances).toHaveLength(0)
  })
})

describe('meow scheduler', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  it('uses the new 1.5-4 minute background interval bounds', () => {
    expect(MEOW_MIN_INTERVAL_MS).toBe(90_000)
    expect(MEOW_MAX_INTERVAL_MS).toBe(240_000)
    expect(MEOW_RETRY_MIN_DELAY_MS).toBe(5_000)
    expect(MEOW_RETRY_MAX_DELAY_MS).toBe(15_000)
  })

  it('fires within the 1.5-4 minute bounds and never back-to-back', () => {
    const random = vi.spyOn(Math, 'random').mockReturnValue(0)

    startMeowScheduler()
    expect(vi.getTimerCount()).toBe(1)

    vi.advanceTimersByTime(MEOW_MIN_INTERVAL_MS - 1)
    expect(playedMeows()).toHaveLength(0)
    vi.advanceTimersByTime(1)
    expect(playedMeows()).toHaveLength(1)

    vi.advanceTimersByTime(MEOW_MIN_INTERVAL_MS - 1)
    expect(playedMeows()).toHaveLength(1)
    vi.advanceTimersByTime(1)
    expect(playedMeows()).toHaveLength(2)

    stopMeowScheduler()
    random.mockReturnValue(0.999999)
    startMeowScheduler()
    const before = playedMeows().length
    vi.advanceTimersByTime(MEOW_MAX_INTERVAL_MS - 1)
    expect(playedMeows()).toHaveLength(before)
    vi.advanceTimersByTime(1)
    expect(playedMeows()).toHaveLength(before + 1)
  })

  it('skips a scheduled meow while the purr is active and retries shortly after it stops', () => {
    vi.spyOn(Math, 'random').mockReturnValue(0)
    startMeowScheduler()

    vi.advanceTimersByTime(MEOW_MIN_INTERVAL_MS - 100)
    startPurr()
    vi.advanceTimersByTime(100)
    expect(playedMeows()).toHaveLength(0)

    stopPurr()
    vi.advanceTimersByTime(PURR_FADE_OUT_MS)
    expect(playedMeows()).toHaveLength(0)
    vi.advanceTimersByTime(MEOW_RETRY_MIN_DELAY_MS - PURR_FADE_OUT_MS - 1)
    expect(playedMeows()).toHaveLength(0)
    vi.advanceTimersByTime(1)
    expect(playedMeows()).toHaveLength(1)
  })

  it('skips a scheduled meow inside the cooldown after the purr stops and retries in the short window', () => {
    vi.spyOn(Math, 'random').mockReturnValue(0)
    startMeowScheduler()

    vi.advanceTimersByTime(MEOW_MIN_INTERVAL_MS - 1000)
    startPurr()
    vi.advanceTimersByTime(500)
    stopPurr()
    vi.advanceTimersByTime(500)
    expect(playedMeows()).toHaveLength(0)

    vi.advanceTimersByTime(MEOW_RETRY_MIN_DELAY_MS - 1)
    expect(playedMeows()).toHaveLength(0)
    vi.advanceTimersByTime(1)
    expect(playedMeows()).toHaveLength(1)
  })

  it('cleans up its timer on stop', () => {
    vi.spyOn(Math, 'random').mockReturnValue(0)
    startMeowScheduler()
    expect(vi.getTimerCount()).toBe(1)

    stopMeowScheduler()
    expect(vi.getTimerCount()).toBe(0)
    vi.advanceTimersByTime(MEOW_MAX_INTERVAL_MS * 2)
    expect(playedMeows()).toHaveLength(0)
  })

  it('does not schedule when cat sounds are disabled', () => {
    updateCatSoundPreference({ enabled: false })
    startMeowScheduler()
    expect(vi.getTimerCount()).toBe(0)
    vi.advanceTimersByTime(MEOW_MAX_INTERVAL_MS * 2)
    expect(MockAudio.instances).toHaveLength(0)
  })
})

describe('Companion Mode wiring', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  it('starts the purr when the mascot is petted and fades it out on release', async () => {
    const wrapper = mount(CompanionMascot, {
      props: { mascotState: 'idle' },
    })
    const mascot = wrapper.find('[data-testid="companion-mascot"]')

    await mascot.trigger('pointerdown')
    const purr = purrInstance()!
    expect(purr).toBeDefined()
    expect(purr.play).toHaveBeenCalledTimes(1)

    vi.advanceTimersByTime(PURR_FADE_IN_MS)
    expect(purr.volume).toBeCloseTo(PURR_VOLUME, 5)

    window.dispatchEvent(new Event('pointerup'))
    vi.advanceTimersByTime(PURR_FADE_OUT_MS)
    expect(purr.pause).toHaveBeenCalled()
    expect(purr.volume).toBe(0)

    wrapper.unmount()
  })

  it('meows shortly after petting ends when the 60% roll hits', async () => {
    vi.spyOn(Math, 'random').mockReturnValue(0)
    const wrapper = mount(CompanionMascot, {
      props: { mascotState: 'idle' },
    })

    await wrapper.find('[data-testid="companion-mascot"]').trigger('pointerdown')
    vi.advanceTimersByTime(PURR_FADE_IN_MS)
    window.dispatchEvent(new Event('pointerup'))
    vi.advanceTimersByTime(PURR_FADE_OUT_MS)
    const before = playedMeows().length

    vi.advanceTimersByTime(POST_PETTING_MEOW_MIN_DELAY_MS - 100)
    expect(playedMeows()).toHaveLength(before)
    vi.advanceTimersByTime(100)
    expect(playedMeows()).toHaveLength(before + 1)

    wrapper.unmount()
  })

  it('does not meow after petting when the 60% roll misses', async () => {
    vi.spyOn(Math, 'random').mockReturnValue(0.99)
    const wrapper = mount(CompanionMascot, {
      props: { mascotState: 'idle' },
    })

    await wrapper.find('[data-testid="companion-mascot"]').trigger('pointerdown')
    vi.advanceTimersByTime(PURR_FADE_IN_MS)
    window.dispatchEvent(new Event('pointerup'))
    vi.advanceTimersByTime(PURR_FADE_OUT_MS)
    const before = playedMeows().length
    vi.advanceTimersByTime(POST_PETTING_MEOW_MAX_DELAY_MS + 10_000)
    expect(playedMeows()).toHaveLength(before)

    wrapper.unmount()
  })

  it('stops a held purr when the mascot unmounts', async () => {
    const wrapper = mount(CompanionMascot, {
      props: { mascotState: 'idle' },
    })
    await wrapper.find('[data-testid="companion-mascot"]').trigger('pointerdown')
    const purr = purrInstance()!
    expect(purr.play).toHaveBeenCalledTimes(1)

    wrapper.unmount()
    vi.advanceTimersByTime(PURR_FADE_OUT_MS)
    expect(purr.pause).toHaveBeenCalled()
  })

  it('runs the meow scheduler while Companion Mode is mounted', () => {
    vi.spyOn(Math, 'random').mockReturnValue(0)
    const wrapper = mount(CompanionView, {
      props: {
        paired: true,
        connectionStatus: 'connected',
        isOffline: false,
        isDisconnected: false,
        missingProvider: false,
        statusText: 'Ready when you are.',
        mascotState: 'greeting' as const,
        activeTurnId: null,
      },
      global: {
        stubs: {
          UIcon: true,
          UButton: true,
          Markdown: { props: ['value'], template: '<div class="markdown-stub">{{ value }}</div>' },
          ApprovalGateCard: true,
          BackgroundTaskTray: true,
          AttachmentThumb: true,
          CompanionMascot: true,
        },
      },
    })

    expect(vi.getTimerCount()).toBe(1)
    vi.advanceTimersByTime(MEOW_MIN_INTERVAL_MS)
    expect(playedMeows()).toHaveLength(1)

    wrapper.unmount()
    expect(vi.getTimerCount()).toBe(0)
    vi.advanceTimersByTime(MEOW_MAX_INTERVAL_MS * 2)
    expect(playedMeows()).toHaveLength(1)
  })
})

describe('SpeechSettings cat sound controls', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  it('defaults on, persists toggles, and plays test clips', async () => {
    const wrapper = mount(SpeechSettings, {
      global: {
        stubs: {
          UIcon: true,
          UCard: { template: '<div><slot name="header" /><slot /><slot name="footer" /></div>' },
          UAlert: { props: ['description'], template: '<div role="status">{{ description }}</div>' },
          USeparator: true,
          UFormField: { template: '<div><slot name="hint" /><slot /></div>' },
          USelect: true,
          USlider: true,
          UButton: {
            props: ['disabled'],
            emits: ['click'],
            template: '<button type="button" :disabled="disabled" @click="$emit(\'click\', $event)"><slot /></button>',
          },
          USwitch: {
            props: ['modelValue', 'disabled'],
            emits: ['update:modelValue'],
            template: '<button type="button" role="switch" :aria-checked="String(modelValue)" :disabled="disabled" @click="$emit(\'update:modelValue\', !modelValue)" />',
          },
        },
      },
    })

    const soundsToggle = wrapper.find('[data-testid="cat-sounds-enabled-toggle"]')
    const meowToggle = wrapper.find('[data-testid="cat-meow-enabled-toggle"]')
    expect(soundsToggle.attributes('aria-checked')).toBe('true')
    expect(meowToggle.attributes('aria-checked')).toBe('true')

    await wrapper.find('[data-testid="cat-purr-test-btn"]').trigger('click')
    const purr = purrInstance()!
    expect(purr).toBeDefined()
    expect(purr.play).toHaveBeenCalled()
    vi.advanceTimersByTime(1200 + PURR_FADE_OUT_MS)
    expect(purr.pause).toHaveBeenCalled()

    await wrapper.find('[data-testid="cat-meow-test-btn"]').trigger('click')
    expect(playedMeows().length).toBeGreaterThan(0)

    await meowToggle.trigger('click')
    expect(wrapper.find('[data-testid="cat-meow-enabled-toggle"]').attributes('aria-checked')).toBe('false')
    expect(JSON.parse(localStorage.getItem(CAT_SOUND_STORAGE_KEY) ?? '{}').meowEnabled).toBe(false)

    await soundsToggle.trigger('click')
    expect(wrapper.find('[data-testid="cat-sounds-enabled-toggle"]').attributes('aria-checked')).toBe('false')
    expect(wrapper.find('[data-testid="cat-purr-test-btn"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-testid="cat-meow-test-btn"]').attributes('disabled')).toBeDefined()
    expect(JSON.parse(localStorage.getItem(CAT_SOUND_STORAGE_KEY) ?? '{}').enabled).toBe(false)

    wrapper.unmount()
  })
})
