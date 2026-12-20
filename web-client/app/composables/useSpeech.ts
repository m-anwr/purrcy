import { computed, getCurrentScope, onScopeDispose, ref } from 'vue'
import {
  DEFAULT_SPEECH_PREFERENCE,
  buildSpeechChunks,
  detectLanguage,
  isSpeechSupported,
  loadSpeechPreference,
  normalizeSpeechPreference,
  pickVoice,
  pickVoiceTuning,
  saveSpeechPreference,
  type SpeechPreference,
} from '~/utils/speech'

const VOICES_CHANGED_EVENT = 'voiceschanged'

const voices = ref<SpeechSynthesisVoice[]>([])
const speaking = ref(false)
const paused = ref(false)
const activeKey = ref<string | null>(null)
const preferenceState = ref<SpeechPreference | null>(null)

let activeOwner: symbol | null = null
let generation = 0

let listenerTarget: SpeechSynthesis | null = null
let listenerMode: 'event' | 'property' | null = null
let listenerRefs = 0
let previousOnVoicesChanged: ((this: SpeechSynthesis, ev: Event) => unknown) | null = null

function getSynth(): SpeechSynthesis | null {
  if (!isSpeechSupported()) {
    return null
  }
  return window.speechSynthesis
}

function readVoices(synth: SpeechSynthesis): SpeechSynthesisVoice[] {
  try {
    if (typeof synth.getVoices !== 'function') {
      return []
    }
    const list = synth.getVoices()
    return Array.isArray(list) ? Array.from(list) : []
  }
  catch {
    return []
  }
}

function refreshVoices(): void {
  const synth = getSynth()
  if (!synth) {
    voices.value = []
    return
  }
  voices.value = readVoices(synth)
}

function handleVoicesChanged(): void {
  refreshVoices()
}

function detachListener(): void {
  const synth = listenerTarget
  if (!synth) {
    return
  }
  if (listenerMode === 'event') {
    try {
      if (typeof synth.removeEventListener === 'function') {
        synth.removeEventListener(VOICES_CHANGED_EVENT, handleVoicesChanged)
      }
    }
    catch {
      // Ignore listener teardown failures.
    }
  }
  else if (listenerMode === 'property') {
    try {
      synth.onvoiceschanged = previousOnVoicesChanged
    }
    catch {
      // Ignore listener teardown failures.
    }
  }
  listenerTarget = null
  listenerMode = null
  previousOnVoicesChanged = null
}

function attachListener(synth: SpeechSynthesis): void {
  if (listenerTarget === synth) {
    return
  }
  detachListener()
  listenerTarget = synth
  try {
    if (typeof synth.addEventListener === 'function') {
      synth.addEventListener(VOICES_CHANGED_EVENT, handleVoicesChanged)
      listenerMode = 'event'
    }
    else {
      previousOnVoicesChanged = synth.onvoiceschanged ?? null
      synth.onvoiceschanged = handleVoicesChanged
      listenerMode = 'property'
    }
  }
  catch {
    listenerTarget = null
    listenerMode = null
  }
}

function acquireVoiceListener(): () => void {
  const synth = getSynth()
  if (!synth) {
    return () => {}
  }
  refreshVoices()
  attachListener(synth)
  listenerRefs += 1
  let released = false
  return () => {
    if (released) {
      return
    }
    released = true
    listenerRefs = Math.max(0, listenerRefs - 1)
    if (listenerRefs === 0) {
      detachListener()
    }
  }
}

function currentPreference(): SpeechPreference {
  if (!preferenceState.value) {
    preferenceState.value = typeof window !== 'undefined'
      ? loadSpeechPreference()
      : { ...DEFAULT_SPEECH_PREFERENCE }
  }
  return preferenceState.value
}

function setStoppedState(): void {
  speaking.value = false
  paused.value = false
  activeKey.value = null
  activeOwner = null
}

function findPreferredVoice(
  list: readonly SpeechSynthesisVoice[],
  voiceURI: string | null,
): SpeechSynthesisVoice | null {
  if (!voiceURI) {
    return null
  }
  return list.find(voice => voice.voiceURI === voiceURI || voice.name === voiceURI) ?? null
}

export function useSpeech() {
  const owner = Symbol('speech-owner')
  const supported = ref(isSpeechSupported())
  currentPreference()
  const initialPreference = currentPreference()

  const releaseVoiceListener = acquireVoiceListener()

  const preference = computed<SpeechPreference>(
    () => preferenceState.value ?? initialPreference,
  )
  const rate = computed(() => preference.value.rate)
  const pitch = computed(() => preference.value.pitch)
  const selectedVoice = computed<SpeechSynthesisVoice | null>(() => {
    const explicit = findPreferredVoice(voices.value, preference.value.voiceURI)
    if (explicit) {
      return explicit
    }
    return pickVoice(voices.value, 'Hello')
  })

  function stop(): void {
    generation += 1
    const synth = getSynth()
    if (synth) {
      try {
        synth.cancel()
      }
      catch {
        // Cancelling can throw in unusual browser states; state still resets.
      }
    }
    setStoppedState()
  }

  function speak(text: string, key?: string): void {
    if (!isSpeechSupported()) {
      supported.value = false
      return
    }
    supported.value = true
    const synth = getSynth()
    if (!synth) {
      return
    }
    const pref = currentPreference()
    if (!pref.enabled) {
      return
    }
    const chunks = buildSpeechChunks(text)
    if (chunks.length === 0) {
      return
    }
    if (typeof SpeechSynthesisUtterance !== 'function') {
      return
    }

    const myGeneration = ++generation
    try {
      synth.cancel()
    }
    catch {
      // Starting fresh is best effort.
    }
    setStoppedState()

    if (voices.value.length === 0) {
      const list = readVoices(synth)
      if (list.length > 0) {
        voices.value = list
      }
    }

    const list = voices.value
    const voice = findPreferredVoice(list, pref.voiceURI) ?? pickVoice(list, text)
    const tuning = pickVoiceTuning()
    const utteranceRate = pref.rate || tuning.rate
    const utterancePitch = pref.pitch || tuning.pitch

    speaking.value = true
    paused.value = false
    activeKey.value = key ?? text
    activeOwner = owner

    const utterances: SpeechSynthesisUtterance[] = []
    for (let index = 0; index < chunks.length; index += 1) {
      const chunk = chunks[index]
      if (!chunk) {
        continue
      }
      const utterance = new SpeechSynthesisUtterance(chunk)
      if (voice) {
        utterance.voice = voice
        utterance.lang = voice.lang || (detectLanguage(text) === 'ar' ? 'ar' : 'en')
      }
      else {
        utterance.lang = detectLanguage(text) === 'ar' ? 'ar' : 'en'
      }
      utterance.rate = utteranceRate
      utterance.pitch = utterancePitch
      const isLast = index === chunks.length - 1
      const finish = () => {
        if (generation !== myGeneration) {
          return
        }
        if (isLast) {
          setStoppedState()
        }
      }
      utterance.onend = finish
      utterance.onerror = finish
      utterances.push(utterance)
    }

    for (const utterance of utterances) {
      if (generation !== myGeneration) {
        return
      }
      try {
        synth.speak(utterance)
      }
      catch {
        if (generation === myGeneration) {
          setStoppedState()
        }
        return
      }
    }
  }

  function toggle(text: string, key?: string): void {
    const nextKey = key ?? text
    if (speaking.value && activeKey.value === nextKey) {
      stop()
      return
    }
    speak(text, nextKey)
  }

  function pause(): void {
    const synth = getSynth()
    if (!synth || !speaking.value) {
      return
    }
    try {
      synth.pause()
      paused.value = true
    }
    catch {
      // Ignore pause errors.
    }
  }

  function resume(): void {
    const synth = getSynth()
    if (!synth || !speaking.value) {
      return
    }
    try {
      synth.resume()
      paused.value = false
    }
    catch {
      // Ignore resume errors.
    }
  }

  function updatePreference(patch: Partial<SpeechPreference>): SpeechPreference {
    const merged: Record<string, unknown> = { ...currentPreference() }
    for (const [key, value] of Object.entries(patch)) {
      if (value !== undefined) {
        merged[key] = value
      }
    }
    const next = normalizeSpeechPreference(merged)
    preferenceState.value = next
    if (typeof window !== 'undefined') {
      saveSpeechPreference(next)
    }
    return next
  }

  function refresh(): void {
    refreshVoices()
  }

  if (getCurrentScope()) {
    onScopeDispose(() => {
      releaseVoiceListener()
      if (activeOwner === owner) {
        stop()
      }
    })
  }

  return {
    supported,
    speaking,
    paused,
    voices,
    activeKey,
    preference,
    rate,
    pitch,
    voice: selectedVoice,
    selectedVoice,
    speak,
    stop,
    toggle,
    pause,
    resume,
    updatePreference,
    refresh,
  }
}
