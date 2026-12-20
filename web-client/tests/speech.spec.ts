import { effectScope } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useSpeech } from '../app/composables/useSpeech'
import {
  buildSpeechChunks,
  detectLanguage,
  isSpeechSupported,
  pickVoice,
  pickVoiceTuning,
} from '../app/utils/speech'

interface FakeVoice {
  name: string
  lang: string
  voiceURI: string
  default?: boolean
}

function fakeVoice(name: string, lang: string, isDefault = false): FakeVoice {
  return { name, lang, voiceURI: `${lang}:${name}`, default: isDefault }
}

class MockUtterance {
  text: string
  lang = ''
  rate = 1
  pitch = 1
  voice: FakeVoice | null = null
  onend: ((event: Event) => void) | null = null
  onerror: ((event: Event) => void) | null = null

  constructor(text: string) {
    this.text = text
  }
}

describe('speech utilities', () => {
  it('detects Arabic and English from content characters', () => {
    expect(detectLanguage('مرحبا يا صديقي')).toBe('ar')
    expect(detectLanguage('Hello there')).toBe('en')
    expect(detectLanguage('')).toBe('en')
    expect(detectLanguage('12345 !!!')).toBe('en')
    expect(detectLanguage('مرحبا hello')).toBe('ar')
  })

  it('picks an Arabic voice for Arabic text and prefers ar-EG', () => {
    const voices = [
      fakeVoice('Microsoft David - English', 'en-US'),
      fakeVoice('Arabic Saudi', 'ar-SA'),
      fakeVoice('Arabic Egypt', 'ar-EG'),
      fakeVoice('Arabic Male', 'ar-EG'),
    ]
    expect(pickVoice(voices, 'مرحبا')?.name).toBe('Arabic Egypt')
  })

  it('prefers a feminine-sounding English voice over male voices', () => {
    const voices = [
      fakeVoice('Microsoft David - English', 'en-US'),
      fakeVoice('Microsoft Zira - English', 'en-US'),
      fakeVoice('Google UK English Male', 'en-GB'),
    ]
    expect(pickVoice(voices, 'Hello there')?.name).toBe('Microsoft Zira - English')
  })

  it('returns null when no voices are available and never throws', () => {
    expect(pickVoice([], 'Hello')).toBeNull()
    expect(pickVoice(null, 'Hello')).toBeNull()
    expect(pickVoice(undefined, 'مرحبا')).toBeNull()
  })

  it('falls back safely when Arabic text has no Arabic voice', () => {
    const voices = [
      fakeVoice('Microsoft David - English', 'en-US'),
      fakeVoice('Samantha', 'en-US'),
    ]
    const picked = pickVoice(voices, 'مرحبا')
    expect(picked?.name).toBe('Samantha')
  })

  it('returns cat-companion tuning defaults in the expected ranges', () => {
    const tuning = pickVoiceTuning()
    expect(tuning.pitch).toBeGreaterThanOrEqual(1.25)
    expect(tuning.pitch).toBeLessThanOrEqual(1.35)
    expect(tuning.rate).toBeGreaterThanOrEqual(1.0)
    expect(tuning.rate).toBeLessThanOrEqual(1.1)
  })

  it('returns no chunks for empty or whitespace-only input', () => {
    expect(buildSpeechChunks('')).toEqual([])
    expect(buildSpeechChunks('   \n\t  ')).toEqual([])
    expect(buildSpeechChunks('```ts\nconst x = 1\n```')).toEqual([])
  })

  it('skips fenced and indented code while keeping inline code text', () => {
    const markdown = [
      'Before `inline code` after.',
      '',
      '```python',
      'print("hidden")',
      '```',
      '',
      '    indentedHidden()',
      '',
      'Done.',
    ].join('\n')
    const chunks = buildSpeechChunks(markdown)
    const spoken = chunks.join(' ')
    expect(spoken).toContain('Before inline code after.')
    expect(spoken).toContain('Done.')
    expect(spoken).not.toContain('hidden')
    expect(spoken).not.toContain('print')
    expect(spoken).not.toContain('`')
  })

  it('reads link labels instead of URLs and drops markdown syntax and emoji', () => {
    const markdown = '# Heading\n\n**Bold** _text_ with [a label](https://example.com/very/long/path) 🐱\n\n- list item\n> quoted line'
    const spoken = buildSpeechChunks(markdown).join(' ')
    expect(spoken).toContain('Heading')
    expect(spoken).toContain('Bold')
    expect(spoken).toContain('text')
    expect(spoken).toContain('a label')
    expect(spoken).toContain('list item')
    expect(spoken).toContain('quoted line')
    expect(spoken).not.toContain('https://')
    expect(spoken).not.toContain('**')
    expect(spoken).not.toContain('#')
    expect(spoken).not.toContain('🐱')
  })

  it('keeps Arabic text intact', () => {
    const chunks = buildSpeechChunks('**مرحبا** يا صديقي، كيف حالك؟')
    expect(chunks.join(' ')).toContain('مرحبا')
    expect(chunks.join(' ')).toContain('كيف حالك')
  })

  it('splits long text into chunks under 200 characters', () => {
    const sentence = 'Purrcy is a small cat companion who likes to help with long tasks and keep things tidy. '
    const chunks = buildSpeechChunks(sentence.repeat(8))
    expect(chunks.length).toBeGreaterThan(1)
    for (const chunk of chunks) {
      expect(chunk.length).toBeLessThanOrEqual(200)
      expect(chunk.trim()).toBe(chunk)
    }
    expect(chunks.join(' ').replace(/\s+/g, ' ')).toBe(sentence.repeat(8).trim().replace(/\s+/g, ' '))
  })
})

describe('useSpeech composable', () => {
  let voices: FakeVoice[]
  let speakMock: ReturnType<typeof vi.fn>
  let cancelMock: ReturnType<typeof vi.fn>
  let pauseMock: ReturnType<typeof vi.fn>
  let resumeMock: ReturnType<typeof vi.fn>
  let getVoicesMock: ReturnType<typeof vi.fn>
  let addEventListenerMock: ReturnType<typeof vi.fn>
  let removeEventListenerMock: ReturnType<typeof vi.fn>
  let synth: Record<string, unknown>

  function installSpeech(initialVoices: FakeVoice[] = []) {
    voices = initialVoices
    speakMock = vi.fn()
    cancelMock = vi.fn()
    pauseMock = vi.fn()
    resumeMock = vi.fn()
    getVoicesMock = vi.fn(() => voices)
    addEventListenerMock = vi.fn()
    removeEventListenerMock = vi.fn()
    synth = {
      getVoices: getVoicesMock,
      speak: speakMock,
      cancel: cancelMock,
      pause: pauseMock,
      resume: resumeMock,
      addEventListener: addEventListenerMock,
      removeEventListener: removeEventListenerMock,
      speaking: false,
      pending: false,
      paused: false,
    }
    Object.defineProperty(window, 'speechSynthesis', {
      configurable: true,
      writable: true,
      value: synth,
    })
  }

  beforeEach(() => {
    localStorage.clear()
    vi.stubGlobal('SpeechSynthesisUtterance', MockUtterance)
  })

  afterEach(() => {
    Reflect.deleteProperty(window, 'speechSynthesis')
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  function createSpeech(initialVoices: FakeVoice[] = []) {
    installSpeech(initialVoices)
    const scope = effectScope()
    const speech = scope.run(() => useSpeech())!
    speech.updatePreference({
      enabled: true,
      autoSpeak: false,
      voiceURI: null,
      rate: 1.05,
      pitch: 1.3,
    })
    return { speech, scope }
  }

  it('reports support when speechSynthesis is present and not when absent', () => {
    installSpeech()
    expect(isSpeechSupported()).toBe(true)
    Reflect.deleteProperty(window, 'speechSynthesis')
    expect(isSpeechSupported()).toBe(false)
  })

  it('speaks chunks in order with the selected voice and tuning', () => {
    const english = fakeVoice('Samantha', 'en-US', true)
    const { speech, scope } = createSpeech([fakeVoice('David', 'en-US'), english])
    const text = 'First sentence here. ' + 'Second sentence with enough words to be readable. '.repeat(7)
    const expectedChunks = buildSpeechChunks(text)
    expect(expectedChunks.length).toBeGreaterThan(1)

    speech.speak(text)

    expect(speech.speaking.value).toBe(true)
    expect(speakMock).toHaveBeenCalledTimes(expectedChunks.length)
    const utterances = speakMock.mock.calls.map(call => call[0] as MockUtterance)
    expect(utterances.map(u => u.text)).toEqual(expectedChunks)
    expect(utterances[0].voice?.name).toBe('Samantha')
    expect(utterances[0].rate).toBe(1.05)
    expect(utterances[0].pitch).toBe(1.3)

    utterances.at(-1)?.onend?.(new Event('end'))
    expect(speech.speaking.value).toBe(false)
    scope.stop()
  })

  it('stops pending utterances and resets state', () => {
    const { speech, scope } = createSpeech([fakeVoice('Samantha', 'en-US')])
    speech.speak('Hello there')
    expect(speech.speaking.value).toBe(true)

    speech.stop()

    expect(cancelMock).toHaveBeenCalled()
    expect(speech.speaking.value).toBe(false)
    expect(speech.paused.value).toBe(false)
    scope.stop()
  })

  it('toggle speaks then stops the same message, and new speech cancels old speech', () => {
    const { speech, scope } = createSpeech([fakeVoice('Samantha', 'en-US')])
    speech.toggle('Hello there', 'msg-1')
    expect(speakMock).toHaveBeenCalledTimes(1)
    expect(speech.speaking.value).toBe(true)

    speech.toggle('Hello there', 'msg-1')
    expect(cancelMock).toHaveBeenCalled()
    expect(speech.speaking.value).toBe(false)

    const speakCallsBefore = speakMock.mock.calls.length
    speech.speak('First message.')
    speech.speak('Second message.')
    expect(cancelMock.mock.calls.length).toBeGreaterThanOrEqual(2)
    const lastSpoken = speakMock.mock.calls.at(-1)?.[0] as MockUtterance
    expect(lastSpoken.text).toBe('Second message.')
    expect(speakMock.mock.calls.length).toBe(speakCallsBefore + 2)
    scope.stop()
  })

  it('updates reactive voices on voiceschanged and cleans up the listener on dispose', () => {
    const { speech, scope } = createSpeech([])
    const handler = addEventListenerMock.mock.calls.find(
      call => call[0] === 'voiceschanged',
    )?.[1] as (() => void) | undefined
    expect(handler).toBeTypeOf('function')
    expect(speech.voices.value).toEqual([])

    voices = [fakeVoice('Samantha', 'en-US')]
    handler?.()
    expect(speech.voices.value.map(v => v.name)).toEqual(['Samantha'])

    scope.stop()
    expect(removeEventListenerMock).toHaveBeenCalledWith('voiceschanged', handler)
  })

  it('cancels speech when the owning scope is disposed', () => {
    const { speech, scope } = createSpeech([fakeVoice('Samantha', 'en-US')])
    speech.speak('Unfinished reply')
    expect(speech.speaking.value).toBe(true)

    scope.stop()

    expect(cancelMock).toHaveBeenCalled()
    expect(speech.speaking.value).toBe(false)
  })

  it('degrades safely when speechSynthesis is unsupported', () => {
    Reflect.deleteProperty(window, 'speechSynthesis')
    const scope = effectScope()
    const speech = scope.run(() => useSpeech())!
    expect(speech.supported.value).toBe(false)
    expect(() => speech.speak('Hello')).not.toThrow()
    expect(() => speech.stop()).not.toThrow()
    expect(speech.speaking.value).toBe(false)
    scope.stop()
  })
})
