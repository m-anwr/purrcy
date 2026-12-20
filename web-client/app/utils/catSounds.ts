/**
 * Cat sound effects for Companion Mode.
 *
 * Recordings and licenses:
 * - meow.ogg: "Cute Kitten Meow" by Breviceps (Freesound #448084), CC0 1.0
 *   Universal / public domain. The author notes it is a human vocal
 *   performance, not a real cat recording.
 * - purr.ogg: "Whiskers the cat purring while being petted" by Adam Cuerden,
 *   public domain.
 *
 * Both files were trimmed, gained, faded and encoded to small mono 44.1 kHz
 * Vorbis assets under public/sounds/ with ffmpeg. No synthesized fallback is
 * used, and nothing is fetched from a remote host at runtime.
 */

export interface CatSoundPreference {
  enabled: boolean
  meowEnabled: boolean
}

export const CAT_SOUND_STORAGE_KEY = 'purrcy.catSounds.preference'

export const DEFAULT_CAT_SOUND_PREFERENCE: CatSoundPreference = {
  enabled: true,
  meowEnabled: true,
}

export const PURR_URL = '/sounds/purr.ogg'
export const MEOW_URL = '/sounds/meow.ogg'

export const PURR_VOLUME = 0.6
export const MEOW_VOLUME = 0.5
export const PURR_FADE_IN_MS = 150
export const PURR_FADE_OUT_MS = 500
export const PURR_MEOW_COOLDOWN_MS = 4_000
export const MEOW_MIN_INTERVAL_MS = 90_000
export const MEOW_MAX_INTERVAL_MS = 240_000
export const MEOW_RETRY_MIN_DELAY_MS = 5_000
export const MEOW_RETRY_MAX_DELAY_MS = 15_000
export const POST_PETTING_MEOW_MIN_DELAY_MS = 1_500
export const POST_PETTING_MEOW_MAX_DELAY_MS = 4_000
export const POST_PETTING_MEOW_PROBABILITY = 0.6

const PURR_FADE_STEP_MS = 15
/** Longer than meow.ogg, so two meows can never overlap back-to-back. */
const MEOW_BACK_TO_BACK_GUARD_MS = 2_000

type PurrState = 'idle' | 'playing' | 'stopping'

let preferenceState: CatSoundPreference | null = null

let purrAudio: HTMLAudioElement | null = null
let purrState: PurrState = 'idle'
let purrVolume = 0
let purrFadeTimer: ReturnType<typeof setInterval> | null = null
let purrStoppedAt: number | null = null

let meowTemplate: HTMLAudioElement | null = null
let meowTimer: ReturnType<typeof setTimeout> | null = null
let schedulerWanted = false
let lastMeowAt: number | null = null
const activeMeows = new Set<HTMLAudioElement>()
let postPettingMeowTimer: ReturnType<typeof setTimeout> | null = null
let pendingPostPettingDelayMs: number | null = null

let unlocked = false

export function normalizeCatSoundPreference(value: unknown): CatSoundPreference {
  const record = value && typeof value === 'object' ? value as Record<string, unknown> : {}
  return {
    enabled: typeof record.enabled === 'boolean'
      ? record.enabled
      : DEFAULT_CAT_SOUND_PREFERENCE.enabled,
    meowEnabled: typeof record.meowEnabled === 'boolean'
      ? record.meowEnabled
      : DEFAULT_CAT_SOUND_PREFERENCE.meowEnabled,
  }
}

export function loadCatSoundPreference(storage?: Storage | null): CatSoundPreference {
  const target = storage ?? (typeof localStorage !== 'undefined' ? localStorage : null)
  if (!target) {
    return { ...DEFAULT_CAT_SOUND_PREFERENCE }
  }
  try {
    const raw = target.getItem(CAT_SOUND_STORAGE_KEY)
    if (!raw) {
      return { ...DEFAULT_CAT_SOUND_PREFERENCE }
    }
    return normalizeCatSoundPreference(JSON.parse(raw))
  }
  catch {
    return { ...DEFAULT_CAT_SOUND_PREFERENCE }
  }
}

export function saveCatSoundPreference(
  preference: CatSoundPreference,
  storage?: Storage | null,
): void {
  const target = storage ?? (typeof localStorage !== 'undefined' ? localStorage : null)
  if (!target) {
    return
  }
  try {
    target.setItem(CAT_SOUND_STORAGE_KEY, JSON.stringify(normalizeCatSoundPreference(preference)))
  }
  catch {
    // Storage can be unavailable or full; settings simply stay in memory.
  }
}

function currentPreference(): CatSoundPreference {
  if (!preferenceState) {
    preferenceState = loadCatSoundPreference()
  }
  return preferenceState
}

export function getCatSoundPreference(): CatSoundPreference {
  return { ...currentPreference() }
}

export function updateCatSoundPreference(patch: Partial<CatSoundPreference>): CatSoundPreference {
  const next = normalizeCatSoundPreference({ ...currentPreference(), ...patch })
  preferenceState = next
  saveCatSoundPreference(next)
  if (!next.enabled) {
    haltPurr()
    stopActiveMeows()
    clearPostPettingMeow()
  }
  else if (!next.meowEnabled) {
    stopActiveMeows()
    clearPostPettingMeow()
  }
  syncScheduler()
  return { ...next }
}

/**
 * Capability guard. Uses HTMLAudioElement playback only, so `Audio` is the
 * required API; safe to call during SSR and `nuxt generate`.
 */
export function isCatSoundSupported(): boolean {
  return typeof window !== 'undefined' && typeof Audio !== 'undefined'
}

function clampVolume(value: number): number {
  return Math.min(1, Math.max(0, value))
}

function setPurrVolume(value: number): void {
  purrVolume = clampVolume(value)
  if (!purrAudio) {
    return
  }
  try {
    purrAudio.volume = purrVolume
  }
  catch {
    // Ignore volume assignment failures in unusual media states.
  }
}

function clearPurrFade(): void {
  if (purrFadeTimer !== null) {
    clearInterval(purrFadeTimer)
    purrFadeTimer = null
  }
}

function playElement(audio: HTMLAudioElement, onFail?: () => void): void {
  try {
    const result = audio.play() as unknown
    if (result && typeof (result as Promise<unknown>).then === 'function') {
      const promise = result as Promise<unknown>
      promise.catch(() => {
        onFail?.()
      })
    }
  }
  catch {
    onFail?.()
  }
}

function ensurePurrAudio(): HTMLAudioElement {
  if (!purrAudio) {
    purrAudio = new Audio(PURR_URL)
    purrAudio.loop = true
    purrAudio.preload = 'auto'
    purrAudio.volume = 0
  }
  return purrAudio
}

function ensureMeowTemplate(): HTMLAudioElement {
  if (!meowTemplate) {
    meowTemplate = new Audio(MEOW_URL)
    meowTemplate.preload = 'auto'
    meowTemplate.loop = false
  }
  return meowTemplate
}

function fadePurrTo(target: number, durationMs: number, onDone?: () => void): void {
  clearPurrFade()
  const startVolume = purrVolume
  const steps = Math.max(1, Math.round(durationMs / PURR_FADE_STEP_MS))
  let step = 0
  purrFadeTimer = setInterval(() => {
    step += 1
    const progress = Math.min(1, step / steps)
    setPurrVolume(startVolume + (target - startVolume) * progress)
    if (progress >= 1) {
      clearPurrFade()
      setPurrVolume(target)
      onDone?.()
    }
  }, PURR_FADE_STEP_MS)
}

function haltPurr(): void {
  clearPurrFade()
  clearPostPettingMeow()
  if (purrAudio) {
    try {
      purrAudio.pause()
      purrAudio.currentTime = 0
      purrAudio.volume = 0
    }
    catch {
      // Ignore teardown failures.
    }
  }
  purrVolume = 0
  if (purrState !== 'idle') {
    purrState = 'idle'
    purrStoppedAt = Date.now()
  }
}

/** Starts the looping purr with a ~150 ms fade-in. Idempotent while playing. */
export function startPurr(): void {
  if (!isCatSoundSupported()) {
    return
  }
  if (!currentPreference().enabled) {
    return
  }
  clearPostPettingMeow()
  if (purrState === 'playing') {
    return
  }
  if (purrState === 'stopping') {
    clearPurrFade()
    purrState = 'playing'
    if (purrAudio && purrAudio.paused) {
      playElement(purrAudio)
    }
    fadePurrTo(PURR_VOLUME, PURR_FADE_IN_MS)
    return
  }

  const audio = ensurePurrAudio()
  purrState = 'playing'
  try {
    audio.currentTime = 0
  }
  catch {
    // Some browsers reject currentTime before metadata is loaded.
  }
  audio.loop = true
  setPurrVolume(0)
  playElement(audio, () => {
    if (purrState === 'playing') {
      clearPurrFade()
      purrVolume = 0
      if (purrAudio) {
        try {
          purrAudio.volume = 0
        }
        catch {
          // Ignore volume assignment failures.
        }
      }
      purrState = 'idle'
    }
  })
  fadePurrTo(PURR_VOLUME, PURR_FADE_IN_MS)
}

/** Stops the purr with a ~500 ms fade-out. Idempotent when already stopped. */
export function stopPurr(): void {
  if (purrState !== 'playing') {
    return
  }
  purrState = 'stopping'
  const audio = purrAudio
  fadePurrTo(0, PURR_FADE_OUT_MS, () => {
    if (audio) {
      try {
        audio.pause()
        audio.currentTime = 0
      }
      catch {
        // Ignore teardown failures.
      }
    }
    purrVolume = 0
    purrState = 'idle'
    purrStoppedAt = Date.now()
    schedulePendingPostPettingMeow()
  })
}

function stopActiveMeows(): void {
  for (const element of activeMeows) {
    try {
      element.pause()
    }
    catch {
      // Ignore teardown failures.
    }
    element.onended = null
    element.onerror = null
  }
  activeMeows.clear()
}

/** Plays meow.ogg once, cloning the template so overlapping meows can layer. */
export function playMeow(): void {
  if (!isCatSoundSupported()) {
    return
  }
  const pref = currentPreference()
  if (!pref.enabled || !pref.meowEnabled) {
    return
  }

  const template = ensureMeowTemplate()
  let element: HTMLAudioElement
  try {
    element = template.cloneNode(true) as HTMLAudioElement
  }
  catch {
    element = new Audio(MEOW_URL)
  }
  if (!element || element === template) {
    element = new Audio(MEOW_URL)
  }

  element.loop = false
  element.muted = false
  try {
    element.currentTime = 0
    element.volume = MEOW_VOLUME
  }
  catch {
    // Ignore media property assignment failures.
  }

  const release = () => {
    activeMeows.delete(element)
    element.onended = null
    element.onerror = null
  }
  element.onended = release
  element.onerror = release
  activeMeows.add(element)
  lastMeowAt = Date.now()
  playElement(element, release)
}

function randomDelay(minMs: number, maxMs: number): number {
  const span = Math.max(0, maxMs - minMs)
  return Math.round(minMs + Math.random() * span)
}

function nextMeowDelay(): number {
  return randomDelay(MEOW_MIN_INTERVAL_MS, MEOW_MAX_INTERVAL_MS)
}

function nextMeowRetryDelay(): number {
  return randomDelay(MEOW_RETRY_MIN_DELAY_MS, MEOW_RETRY_MAX_DELAY_MS)
}

function clearPostPettingMeow(): void {
  if (postPettingMeowTimer !== null) {
    clearTimeout(postPettingMeowTimer)
    postPettingMeowTimer = null
  }
  pendingPostPettingDelayMs = null
}

function schedulePendingPostPettingMeow(): void {
  const delay = pendingPostPettingDelayMs
  pendingPostPettingDelayMs = null
  if (delay === null || postPettingMeowTimer !== null) {
    return
  }
  postPettingMeowTimer = setTimeout(onPostPettingMeowTimer, delay)
}

function onPostPettingMeowTimer(): void {
  postPettingMeowTimer = null
  if (!isCatSoundSupported()) {
    return
  }
  const pref = currentPreference()
  if (!pref.enabled || !pref.meowEnabled) {
    return
  }
  if (purrState !== 'idle') {
    return
  }
  if (lastMeowAt !== null && Date.now() - lastMeowAt < MEOW_BACK_TO_BACK_GUARD_MS) {
    return
  }
  playMeow()
}

/**
 * Schedules an optional meow shortly after petting ends. The probability roll
 * and delay happen now; the timer is anchored to when the purr actually stops
 * so the meow never talks over the fade-out.
 */
export function schedulePostPettingMeow(): void {
  clearPostPettingMeow()
  if (!isCatSoundSupported()) {
    return
  }
  const pref = currentPreference()
  if (!pref.enabled || !pref.meowEnabled) {
    return
  }
  if (Math.random() >= POST_PETTING_MEOW_PROBABILITY) {
    return
  }
  const delay = randomDelay(POST_PETTING_MEOW_MIN_DELAY_MS, POST_PETTING_MEOW_MAX_DELAY_MS)
  if (purrState === 'stopping') {
    pendingPostPettingDelayMs = delay
    return
  }
  if (purrState === 'idle') {
    postPettingMeowTimer = setTimeout(onPostPettingMeowTimer, delay)
  }
}

export function cancelPostPettingMeow(): void {
  clearPostPettingMeow()
}

function clearSchedulerTimer(): void {
  if (meowTimer !== null) {
    clearTimeout(meowTimer)
    meowTimer = null
  }
}

function schedulerAllowed(): boolean {
  if (!schedulerWanted || !isCatSoundSupported()) {
    return false
  }
  const pref = currentPreference()
  return pref.enabled && pref.meowEnabled
}

function canFireScheduledMeow(): boolean {
  if (purrState !== 'idle') {
    return false
  }
  const now = Date.now()
  if (purrStoppedAt !== null && now - purrStoppedAt < PURR_MEOW_COOLDOWN_MS) {
    return false
  }
  if (lastMeowAt !== null && now - lastMeowAt < MEOW_BACK_TO_BACK_GUARD_MS) {
    return false
  }
  return true
}

function armMeowScheduler(delayMs = nextMeowDelay()): void {
  if (!schedulerAllowed() || meowTimer !== null) {
    return
  }
  meowTimer = setTimeout(onMeowTimer, delayMs)
}

function onMeowTimer(): void {
  meowTimer = null
  if (!schedulerAllowed()) {
    return
  }
  if (canFireScheduledMeow()) {
    playMeow()
    armMeowScheduler()
  }
  else {
    armMeowScheduler(nextMeowRetryDelay())
  }
}

function syncScheduler(): void {
  if (!schedulerAllowed()) {
    clearSchedulerTimer()
    return
  }
  armMeowScheduler()
}

/** Starts scheduling occasional meows every 1.5–4 minutes. Idempotent. */
export function startMeowScheduler(): void {
  schedulerWanted = true
  armMeowScheduler()
}

export function stopMeowScheduler(): void {
  schedulerWanted = false
  clearSchedulerTimer()
  clearPostPettingMeow()
}

/**
 * Best-effort autoplay unlock for mobile browsers. Call from the first user
 * gesture; safe to call repeatedly. Primes the meow template muted so a later
 * scheduled meow is not blocked by the autoplay policy.
 */
export function unlockAudio(): void {
  if (unlocked || !isCatSoundSupported() || !currentPreference().enabled) {
    return
  }
  unlocked = true
  try {
    const audio = ensureMeowTemplate()
    audio.muted = true
    audio.volume = 0
    const finish = () => {
      try {
        audio.pause()
        audio.currentTime = 0
      }
      catch {
        // Ignore teardown failures.
      }
      audio.muted = false
      try {
        audio.volume = MEOW_VOLUME
      }
      catch {
        // Ignore volume assignment failures.
      }
    }
    const result = audio.play() as unknown
    if (result && typeof (result as Promise<unknown>).then === 'function') {
      const promise = result as Promise<unknown>
      promise.then(finish).catch(() => {
        audio.muted = false
        unlocked = false
      })
    }
    else {
      finish()
    }
  }
  catch {
    unlocked = false
  }
}

/**
 * Stops every timer/audio element and forgets cached state. Used by tests and
 * as a full teardown hook; normal app flows use stopPurr/stopMeowScheduler.
 */
export function resetCatSounds(): void {
  stopMeowScheduler()
  clearPostPettingMeow()
  clearPurrFade()
  if (purrAudio) {
    try {
      purrAudio.pause()
      purrAudio.currentTime = 0
      purrAudio.volume = 0
    }
    catch {
      // Ignore teardown failures.
    }
  }
  stopActiveMeows()
  purrAudio = null
  meowTemplate = null
  unlocked = false
  purrState = 'idle'
  purrVolume = 0
  purrStoppedAt = null
  lastMeowAt = null
  preferenceState = null
}
