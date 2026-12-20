<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { useSpeech } from '../composables/useSpeech'
import {
  getCatSoundPreference,
  isCatSoundSupported,
  playMeow,
  startPurr,
  stopPurr,
  unlockAudio,
  updateCatSoundPreference,
  type CatSoundPreference,
} from '../utils/catSounds'

const SAMPLE_LINE = 'Hello! I am Purrcy. What would you like to do today?'

const {
  supported,
  speaking,
  activeKey,
  voices,
  preference,
  voice,
  speak,
  stop,
  updatePreference,
} = useSpeech()

const voiceGroups = computed(() => {
  const grouped = new Map<string, SpeechSynthesisVoice[]>()
  for (const item of voices.value) {
    const language = item.lang || 'Unknown'
    const existing = grouped.get(language)
    if (existing) {
      existing.push(item)
    }
    else {
      grouped.set(language, [item])
    }
  }
  return Array.from(grouped.entries())
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([language, items]) => ({
      language,
      voices: [...items].sort((a, b) => a.name.localeCompare(b.name)),
    }))
})

const previewSpeaking = computed(() => speaking.value && activeKey.value === 'speech-preview')

function toggleEnabled(): void {
  if (!supported.value) {
    return
  }
  updatePreference({ enabled: !preference.value.enabled })
}

function toggleAutoSpeak(): void {
  if (!supported.value) {
    return
  }
  updatePreference({ autoSpeak: !preference.value.autoSpeak })
}

function handleVoiceChange(event: Event): void {
  const value = (event.target as HTMLSelectElement).value
  updatePreference({ voiceURI: value || null })
}

function handleRateInput(event: Event): void {
  updatePreference({ rate: Number((event.target as HTMLInputElement).value) })
}

function handlePitchInput(event: Event): void {
  updatePreference({ pitch: Number((event.target as HTMLInputElement).value) })
}

function togglePreview(): void {
  if (!supported.value) {
    return
  }
  if (previewSpeaking.value) {
    stop()
    return
  }
  speak(SAMPLE_LINE, 'speech-preview')
}

const catSoundSupported = isCatSoundSupported()
const catSounds = ref<CatSoundPreference>(getCatSoundPreference())
const testingPurr = ref(false)
let purrTestTimer: ReturnType<typeof setTimeout> | null = null

function clearPurrTestTimer(): void {
  if (purrTestTimer !== null) {
    clearTimeout(purrTestTimer)
    purrTestTimer = null
  }
}

function stopPurrTest(): void {
  clearPurrTestTimer()
  if (testingPurr.value) {
    testingPurr.value = false
    stopPurr()
  }
}

function toggleCatSounds(): void {
  if (!catSoundSupported) {
    return
  }
  const next = updateCatSoundPreference({ enabled: !catSounds.value.enabled })
  catSounds.value = next
  if (!next.enabled) {
    stopPurrTest()
  }
}

function toggleMeow(): void {
  if (!catSoundSupported) {
    return
  }
  catSounds.value = updateCatSoundPreference({ meowEnabled: !catSounds.value.meowEnabled })
}

function testPurr(): void {
  if (!catSoundSupported || !catSounds.value.enabled) {
    return
  }
  unlockAudio()
  stopPurrTest()
  testingPurr.value = true
  startPurr()
  purrTestTimer = setTimeout(() => {
    purrTestTimer = null
    testingPurr.value = false
    stopPurr()
  }, 1200)
}

function testMeow(): void {
  if (!catSoundSupported || !catSounds.value.enabled || !catSounds.value.meowEnabled) {
    return
  }
  unlockAudio()
  playMeow()
}

onBeforeUnmount(() => {
  stopPurrTest()
})
</script>

<template>
  <div class="space-y-5">
    <p class="text-xs text-muted">
      Saved on this device only. Uses your browser's built-in voices—nothing is sent to a server.
    </p>

    <div
      v-if="!supported"
      role="status"
      data-testid="speech-unsupported"
      class="rounded-lg border border-default bg-elevated px-3 py-2 text-xs text-muted"
    >
      Speech is not available in this browser. Purrcy will keep replying in text.
    </div>

    <div class="space-y-3">
      <label class="flex items-center justify-between gap-3 text-sm">
        <span class="font-medium">Enable voice</span>
        <button
          type="button"
          role="switch"
          :aria-checked="preference.enabled"
          aria-label="Enable voice replies"
          :disabled="!supported"
          data-testid="speech-enabled-toggle"
          class="relative inline-flex h-6 w-11 shrink-0 items-center rounded-full border border-default transition-colors disabled:opacity-50"
          :class="preference.enabled ? 'bg-primary' : 'bg-elevated'"
          @click="toggleEnabled"
        >
          <span
            class="inline-block size-4 rounded-full bg-default shadow-xs transition-transform"
            :class="preference.enabled ? 'translate-x-5' : 'translate-x-1'"
          />
        </button>
      </label>

      <label class="flex items-center justify-between gap-3 text-sm">
        <span>
          <span class="block font-medium">Speak replies automatically</span>
          <span class="block text-xs text-muted">Speaks the final assistant reply once a Turn finishes.</span>
        </span>
        <button
          type="button"
          role="switch"
          :aria-checked="preference.autoSpeak"
          aria-label="Speak replies automatically"
          :disabled="!supported || !preference.enabled"
          data-testid="speech-autospeak-toggle"
          class="relative inline-flex h-6 w-11 shrink-0 items-center rounded-full border border-default transition-colors disabled:opacity-50"
          :class="preference.autoSpeak ? 'bg-primary' : 'bg-elevated'"
          @click="toggleAutoSpeak"
        >
          <span
            class="inline-block size-4 rounded-full bg-default shadow-xs transition-transform"
            :class="preference.autoSpeak ? 'translate-x-5' : 'translate-x-1'"
          />
        </button>
      </label>
    </div>

    <div class="space-y-2 border-t border-default pt-4">
      <label
        for="speech-voice-select"
        class="block text-xs font-semibold uppercase tracking-wide text-muted"
      >
        Voice
      </label>
      <select
        id="speech-voice-select"
        :value="preference.voiceURI ?? ''"
        :disabled="!supported || !preference.enabled"
        data-testid="speech-voice-select"
        class="w-full rounded-lg border border-default bg-default px-3 py-2 text-sm text-highlighted disabled:opacity-50"
        @change="handleVoiceChange"
      >
        <option value="">
          Auto (best match)
        </option>
        <optgroup
          v-for="group in voiceGroups"
          :key="group.language"
          :label="group.language"
        >
          <option
            v-for="available in group.voices"
            :key="available.voiceURI || available.name"
            :value="available.voiceURI || available.name"
          >
            {{ available.name }}
          </option>
        </optgroup>
      </select>
      <p class="text-[11px] text-muted">
        Currently using {{ voice?.name ?? 'your browser default' }}.
      </p>
    </div>

    <div class="space-y-4">
      <label class="block space-y-1.5">
        <span class="flex items-center justify-between text-xs font-semibold uppercase tracking-wide text-muted">
          <span>Rate</span>
          <span data-testid="speech-rate-value">{{ preference.rate.toFixed(2) }}</span>
        </span>
        <input
          type="range"
          min="0.5"
          max="1.5"
          step="0.05"
          :value="preference.rate"
          :disabled="!supported || !preference.enabled"
          data-testid="speech-rate-slider"
          class="w-full accent-primary disabled:opacity-50"
          @input="handleRateInput"
        >
      </label>

      <label class="block space-y-1.5">
        <span class="flex items-center justify-between text-xs font-semibold uppercase tracking-wide text-muted">
          <span>Pitch</span>
          <span data-testid="speech-pitch-value">{{ preference.pitch.toFixed(2) }}</span>
        </span>
        <input
          type="range"
          min="0.75"
          max="1.6"
          step="0.05"
          :value="preference.pitch"
          :disabled="!supported || !preference.enabled"
          data-testid="speech-pitch-slider"
          class="w-full accent-primary disabled:opacity-50"
          @input="handlePitchInput"
        >
      </label>
    </div>

    <button
      type="button"
      :disabled="!supported || !preference.enabled"
      data-testid="speech-preview-btn"
      class="inline-flex items-center gap-1.5 rounded-lg bg-primary px-3 py-1.5 text-sm font-medium text-inverted transition-opacity disabled:opacity-50"
      :aria-label="previewSpeaking ? 'Stop voice preview' : 'Say something with this voice'"
      :aria-pressed="previewSpeaking"
      @click="togglePreview"
    >
      <UIcon
        :name="previewSpeaking ? 'i-lucide-square' : 'i-lucide-volume-2'"
        class="size-4"
        aria-hidden="true"
      />
      {{ previewSpeaking ? 'Stop' : 'Say something' }}
    </button>

    <div class="space-y-4 border-t border-default pt-4">
      <div>
        <h3 class="text-xs font-semibold uppercase tracking-wide text-muted">
          Cat sounds
        </h3>
        <p class="mt-1 text-[11px] text-muted">
          Purrs while you pet the cat in Companion Mode, plus an occasional meow.
        </p>
      </div>

      <div
        v-if="!catSoundSupported"
        role="status"
        data-testid="cat-sounds-unsupported"
        class="rounded-lg border border-default bg-elevated px-3 py-2 text-xs text-muted"
      >
        Cat sounds are not available in this browser.
      </div>

      <div class="space-y-3">
        <label class="flex items-center justify-between gap-3 text-sm">
          <span>
            <span class="block font-medium">Enable cat sounds</span>
            <span class="block text-xs text-muted">Purrs on petting and occasional meows.</span>
          </span>
          <button
            type="button"
            role="switch"
            :aria-checked="catSounds.enabled"
            aria-label="Enable cat sounds"
            :disabled="!catSoundSupported"
            data-testid="cat-sounds-enabled-toggle"
            class="relative inline-flex h-6 w-11 shrink-0 items-center rounded-full border border-default transition-colors disabled:opacity-50"
            :class="catSounds.enabled ? 'bg-primary' : 'bg-elevated'"
            @click="toggleCatSounds"
          >
            <span
              class="inline-block size-4 rounded-full bg-default shadow-xs transition-transform"
              :class="catSounds.enabled ? 'translate-x-5' : 'translate-x-1'"
            />
          </button>
        </label>

        <label class="flex items-center justify-between gap-3 text-sm">
          <span>
            <span class="block font-medium">Occasional meow</span>
            <span class="block text-xs text-muted">A random meow every 1.5–4 minutes in Companion Mode, and sometimes after petting.</span>
          </span>
          <button
            type="button"
            role="switch"
            :aria-checked="catSounds.meowEnabled"
            aria-label="Enable occasional meow"
            :disabled="!catSoundSupported || !catSounds.enabled"
            data-testid="cat-meow-enabled-toggle"
            class="relative inline-flex h-6 w-11 shrink-0 items-center rounded-full border border-default transition-colors disabled:opacity-50"
            :class="catSounds.meowEnabled ? 'bg-primary' : 'bg-elevated'"
            @click="toggleMeow"
          >
            <span
              class="inline-block size-4 rounded-full bg-default shadow-xs transition-transform"
              :class="catSounds.meowEnabled ? 'translate-x-5' : 'translate-x-1'"
            />
          </button>
        </label>
      </div>

      <div class="flex flex-wrap gap-2">
        <button
          type="button"
          :disabled="!catSoundSupported || !catSounds.enabled"
          data-testid="cat-purr-test-btn"
          class="inline-flex items-center gap-1.5 rounded-lg bg-primary px-3 py-1.5 text-sm font-medium text-inverted transition-opacity disabled:opacity-50"
          @click="testPurr"
        >
          <UIcon
            name="i-lucide-volume-2"
            class="size-4"
            aria-hidden="true"
          />
          Test purr
        </button>
        <button
          type="button"
          :disabled="!catSoundSupported || !catSounds.enabled || !catSounds.meowEnabled"
          data-testid="cat-meow-test-btn"
          class="inline-flex items-center gap-1.5 rounded-lg border border-default bg-elevated px-3 py-1.5 text-sm font-medium text-highlighted transition-opacity disabled:opacity-50"
          @click="testMeow"
        >
          <UIcon
            name="i-lucide-volume-2"
            class="size-4"
            aria-hidden="true"
          />
          Test meow
        </button>
      </div>
    </div>
  </div>
</template>
