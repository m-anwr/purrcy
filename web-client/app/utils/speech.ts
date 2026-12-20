export type SpeechLanguage = 'ar' | 'en'

export interface SpeechVoiceLike {
  name: string
  lang: string
  voiceURI?: string
  default?: boolean
  localService?: boolean
}

export interface SpeechTuning {
  rate: number
  pitch: number
}

export interface SpeechPreference {
  enabled: boolean
  autoSpeak: boolean
  voiceURI: string | null
  rate: number
  pitch: number
}

export const SPEECH_STORAGE_KEY = 'purrcy.speech.preference'

export const SPEECH_RATE_MIN = 0.5
export const SPEECH_RATE_MAX = 2
export const SPEECH_PITCH_MIN = 0.5
export const SPEECH_PITCH_MAX = 2

export const DEFAULT_SPEECH_PREFERENCE: SpeechPreference = {
  enabled: true,
  autoSpeak: false,
  voiceURI: null,
  rate: 1.05,
  pitch: 1.3,
}

const ARABIC_SCRIPT_RE = /[\u0600-\u06FF]/g
const LATIN_LETTER_RE = /[A-Za-z]/g
const FEMININE_VOICE_RE = /female|samantha|karen|zira|moira|tessa|victoria|serena|aria|jenny|sonia/i
const MASCULINE_VOICE_RE = /\b(?:male|david|alex|daniel|fred|ralph|guy)\b/i
const ARABIC_LANG_RE = /^ar(?:[-_]|$)/i
const ENGLISH_LANG_RE = /^en(?:[-_]|$)/i

const MAX_CHUNK_LENGTH = 200

function countMatches(value: string, pattern: RegExp): number {
  const matches = value.match(pattern)
  return matches ? matches.length : 0
}

function clampNumber(value: unknown, min: number, max: number, fallback: number): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    return fallback
  }
  return Math.min(max, Math.max(min, value))
}

export function clampSpeechRate(value: unknown): number {
  return clampNumber(value, SPEECH_RATE_MIN, SPEECH_RATE_MAX, DEFAULT_SPEECH_PREFERENCE.rate)
}

export function clampSpeechPitch(value: unknown): number {
  return clampNumber(value, SPEECH_PITCH_MIN, SPEECH_PITCH_MAX, DEFAULT_SPEECH_PREFERENCE.pitch)
}

/**
 * Browser-only check. Safe to call during SSR and `nuxt generate` because it
 * never touches browser globals unless `window` already exists.
 */
export function isSpeechSupported(): boolean {
  return (
    typeof window !== 'undefined'
    && typeof window.speechSynthesis !== 'undefined'
    && window.speechSynthesis !== null
  )
}

/**
 * Heuristic over content letters: Arabic script (U+0600–U+06FF) wins when it
 * is at least as common as Latin letters, otherwise English is assumed.
 */
export function detectLanguage(text: string): SpeechLanguage {
  if (!text) {
    return 'en'
  }
  const arabic = countMatches(text, ARABIC_SCRIPT_RE)
  if (arabic === 0) {
    return 'en'
  }
  const latin = countMatches(text, LATIN_LETTER_RE)
  return arabic >= latin ? 'ar' : 'en'
}

function voiceLanguage(voice: SpeechVoiceLike): string {
  return typeof voice.lang === 'string' ? voice.lang.toLowerCase() : ''
}

function voiceName(voice: SpeechVoiceLike): string {
  return typeof voice.name === 'string' ? voice.name : ''
}

function scoreVoice(voice: SpeechVoiceLike, language: SpeechLanguage): number {
  const lang = voiceLanguage(voice)
  const name = voiceName(voice)
  let score = 0

  if (language === 'ar') {
    if (ARABIC_LANG_RE.test(lang)) {
      score += 100
      if (lang === 'ar-eg' || lang.startsWith('ar-eg-') || lang.startsWith('ar_eg')) {
        score += 30
      }
    }
    else if (ENGLISH_LANG_RE.test(lang)) {
      score += 10
    }
    if (FEMININE_VOICE_RE.test(name)) {
      score += 5
    }
    if (MASCULINE_VOICE_RE.test(name)) {
      score -= 5
    }
  }
  else {
    if (ENGLISH_LANG_RE.test(lang)) {
      score += 100
    }
    else if (ARABIC_LANG_RE.test(lang)) {
      score -= 20
    }
    if (FEMININE_VOICE_RE.test(name)) {
      score += 40
    }
    if (MASCULINE_VOICE_RE.test(name)) {
      score -= 50
    }
  }

  if (voice.default) {
    score += 5
  }
  return score
}

/**
 * Picks the best installed voice for `text`. Arabic prefers an `ar` voice
 * (with `ar-EG` first); English prefers soft feminine-sounding voices and
 * penalises male-sounding ones. Falls back to any available voice, or null.
 */
export function pickVoice<T extends SpeechVoiceLike>(
  voices: readonly T[] | null | undefined,
  text: string,
): T | null {
  try {
    if (!Array.isArray(voices) || voices.length === 0) {
      return null
    }
    const language = detectLanguage(text)
    let best: T | null = null
    let bestScore = Number.NEGATIVE_INFINITY
    for (const candidate of voices) {
      if (!candidate || typeof candidate !== 'object') {
        continue
      }
      const score = scoreVoice(candidate, language)
      if (score > bestScore) {
        best = candidate
        bestScore = score
      }
    }
    return best
  }
  catch {
    return null
  }
}

/**
 * Cat-companion tone: a touch higher and slightly quicker, with no attempt to
 * synthesize purrs or meows (browser speech cannot render those convincingly).
 */
export function pickVoiceTuning(): SpeechTuning {
  return { rate: 1.05, pitch: 1.3 }
}

function splitLongText(value: string): string[] {
  const chunks: string[] = []
  let current = ''

  const pushWord = (word: string) => {
    if (word.length > MAX_CHUNK_LENGTH) {
      if (current) {
        chunks.push(current)
        current = ''
      }
      for (let i = 0; i < word.length; i += MAX_CHUNK_LENGTH) {
        chunks.push(word.slice(i, i + MAX_CHUNK_LENGTH))
      }
      return
    }
    if (!current) {
      current = word
      return
    }
    if (current.length + 1 + word.length <= MAX_CHUNK_LENGTH) {
      current = `${current} ${word}`
      return
    }
    chunks.push(current)
    current = word
  }

  for (const word of value.split(/\s+/)) {
    if (word) {
      pushWord(word)
    }
  }
  if (current) {
    chunks.push(current)
  }
  return chunks
}

function stripInlineCodeProtectingContent(line: string): string {
  const codeSpans: string[] = []
  let masked = line.replace(/`+([^`]*)`+/g, (_match, code: string) => {
    const token = `\uE000CODE${codeSpans.length}\uE000`
    codeSpans.push(code)
    return token
  })

  // Markdown images are noise; drop them entirely.
  masked = masked.replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')
  masked = masked.replace(/!\[[^\]]*\]\[[^\]]*\]/g, ' ')
  // Links: keep the human-readable label, never the URL.
  masked = masked.replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
  masked = masked.replace(/\[([^\]]+)\]\[[^\]]*\]/g, '$1')
  // Autolinks and raw tags are not useful spoken content.
  masked = masked.replace(/<(?:https?:\/\/|mailto:)[^>]*>/gi, ' ')
  masked = masked.replace(/<\/?[A-Za-z][^>]*>/g, ' ')
  // Emphasis and strikethrough markers.
  masked = masked.replace(/(\*\*\*|\*\*|\*)(?=\S)(.+?)(?<=\S)\1/g, '$2')
  masked = masked.replace(/(___|__|_)(?=\S)(.+?)(?<=\S)\1/g, '$2')
  masked = masked.replace(/~~(?=\S)(.+?)(?<=\S)~~/g, '$1')
  // Stray markdown punctuation.
  masked = masked.replace(/\*/g, '')
  masked = masked.replace(/(^|[\s([{])_+|_+(?=$|[\s)\]},.!?;:])/g, '$1')
  masked = masked.replace(/\\([\\`*_{}[\]()#+\-.!>])/g, '$1')
  // Emoji and trailing joiner/variation-selector noise.
  masked = masked.replace(/\p{Extended_Pictographic}(?:\uFE0F|\u200D\p{Extended_Pictographic})*/gu, ' ')
  masked = masked.replace(/[\uFE0F\u200D]/g, '')

  masked = masked.replace(/\uE000CODE(\d+)\uE000/g, (_match, index: string) => {
    return codeSpans[Number(index)] ?? ''
  })

  return masked.replace(/\s+/g, ' ').trim()
}

function cleanMarkdownLine(line: string): string {
  let value = line
  // Blockquotes and headings.
  value = value.replace(/^(\s{0,3}>\s?)+/, '')
  value = value.replace(/^\s{0,3}#{1,6}\s*/, '')
  // List bullets and task checkboxes.
  value = value.replace(/^\s{0,3}(?:[-*+]|\d+[.)])\s+/, '')
  value = value.replace(/^\[[ xX]\]\s+/, '')
  return stripInlineCodeProtectingContent(value)
}

function markdownToSpokenText(text: string): string {
  const lines = text.replace(/\r\n?/g, '\n').split('\n')
  const out: string[] = []
  let inFence = false
  let fenceChar: string | null = null

  for (const rawLine of lines) {
    const fence = rawLine.match(/^\s{0,3}(`{3,}|~{3,})/)
    if (fence) {
      const marker = fence[1]?.charAt(0)
      if (!marker) {
        continue
      }
      if (!inFence) {
        inFence = true
        fenceChar = marker
      }
      else if (marker === fenceChar) {
        inFence = false
        fenceChar = null
      }
      continue
    }
    if (inFence) {
      continue
    }
    // Indented code blocks are skipped entirely.
    if (/^(?: {4}|\t)/.test(rawLine)) {
      continue
    }
    // Link reference definitions are not spoken.
    if (/^\s{0,3}\[[^\]]+\]:\s*\S+/.test(rawLine)) {
      continue
    }
    if (/^\s{0,3}(?:([-*_]\s*){3,})$/.test(rawLine)) {
      continue
    }
    if (!rawLine.trim()) {
      out.push('')
      continue
    }
    const cleaned = cleanMarkdownLine(rawLine)
    if (cleaned) {
      out.push(cleaned)
    }
  }

  return out.join(' ').replace(/\s+/g, ' ').trim()
}

/**
 * Turns assistant markdown into speakable text chunks under ~200 characters so
 * Chrome does not truncate long utterances. Returns [] for empty input.
 */
export function buildSpeechChunks(text: string): string[] {
  if (typeof text !== 'string' || !text.trim()) {
    return []
  }
  const spoken = markdownToSpokenText(text)
  if (!spoken) {
    return []
  }

  const sentences = spoken
    .split(/(?<=[.!?؟۔])\s+/)
    .map(part => part.trim())
    .filter(Boolean)

  const chunks: string[] = []
  let current = ''

  const addPart = (part: string) => {
    if (!current) {
      current = part
      return
    }
    if (current.length + 1 + part.length <= MAX_CHUNK_LENGTH) {
      current = `${current} ${part}`
      return
    }
    chunks.push(current)
    current = part
  }

  for (const sentence of sentences) {
    if (sentence.length > MAX_CHUNK_LENGTH) {
      if (current) {
        chunks.push(current)
        current = ''
      }
      const pieces = splitLongText(sentence)
      for (let i = 0; i < pieces.length - 1; i += 1) {
        const piece = pieces[i]
        if (piece) {
          chunks.push(piece)
        }
      }
      current = pieces.at(-1) ?? ''
      continue
    }
    addPart(sentence)
  }
  if (current) {
    chunks.push(current)
  }
  return chunks
}

export function normalizeSpeechPreference(value: unknown): SpeechPreference {
  const record = value && typeof value === 'object' ? value as Record<string, unknown> : {}
  const rawVoice = record.voiceURI
  return {
    enabled: typeof record.enabled === 'boolean'
      ? record.enabled
      : DEFAULT_SPEECH_PREFERENCE.enabled,
    autoSpeak: typeof record.autoSpeak === 'boolean'
      ? record.autoSpeak
      : DEFAULT_SPEECH_PREFERENCE.autoSpeak,
    voiceURI: typeof rawVoice === 'string' && rawVoice.trim()
      ? rawVoice.trim()
      : null,
    rate: clampSpeechRate(record.rate),
    pitch: clampSpeechPitch(record.pitch),
  }
}

export function loadSpeechPreference(storage?: Storage | null): SpeechPreference {
  const target = storage ?? (typeof localStorage !== 'undefined' ? localStorage : null)
  if (!target) {
    return { ...DEFAULT_SPEECH_PREFERENCE }
  }
  try {
    const raw = target.getItem(SPEECH_STORAGE_KEY)
    if (!raw) {
      return { ...DEFAULT_SPEECH_PREFERENCE }
    }
    return normalizeSpeechPreference(JSON.parse(raw))
  }
  catch {
    return { ...DEFAULT_SPEECH_PREFERENCE }
  }
}

export function saveSpeechPreference(
  preference: SpeechPreference,
  storage?: Storage | null,
): void {
  const target = storage ?? (typeof localStorage !== 'undefined' ? localStorage : null)
  if (!target) {
    return
  }
  try {
    target.setItem(SPEECH_STORAGE_KEY, JSON.stringify(normalizeSpeechPreference(preference)))
  }
  catch {
    // Storage can be unavailable or full; speech settings simply stay in memory.
  }
}
