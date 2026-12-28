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

const AUTO_VOICE_VALUE = '__auto__'

const voiceSelectItems = computed(() => {
  const groups: Array<Array<{ label: string, value?: string, type?: 'label' }>> = [
    [{ label: 'Auto (best match)', value: AUTO_VOICE_VALUE }],
  ]
  for (const group of voiceGroups.value) {
    groups.push([
      { type: 'label', label: group.language },
      ...group.voices.map((available) => ({
        label: available.name,
        value: available.voiceURI || available.name,
      })),
    ])
  }
  return groups
})

const selectedVoiceValue = computed({
  get: () => preference.value.voiceURI || AUTO_VOICE_VALUE,
  set: (value: string) => {
    updatePreference({ voiceURI: value === AUTO_VOICE_VALUE ? null : value })
  },
})

const rateModel = computed({
  get: () => preference.value.rate,
  set: (value: number) => {
    updatePreference({ rate: value })
  },
})

const pitchModel = computed({
  get: () => preference.value.pitch,
  set: (value: number) => {
    updatePreference({ pitch: value })
  },
})

const previewSpeaking = computed(() => speaking.value && activeKey.value === 'speech-preview')

function setEnabled(enabled: boolean): void {
  if (!supported.value) {
    return
  }
  updatePreference({ enabled })
}

function setAutoSpeak(autoSpeak: boolean): void {
  if (!supported.value) {
    return
  }
  updatePreference({ autoSpeak })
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

function setCatSoundsEnabled(enabled: boolean): void {
  if (!catSoundSupported) {
    return
  }
  const next = updateCatSoundPreference({ enabled })
  catSounds.value = next
  if (!next.enabled) {
    stopPurrTest()
  }
}

function setMeowEnabled(meowEnabled: boolean): void {
  if (!catSoundSupported) {
    return
  }
  catSounds.value = updateCatSoundPreference({ meowEnabled })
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
    <!-- Voice Replies -->
    <UCard
      variant="subtle"
      :ui="{ body: 'space-y-5' }"
    >
      <template #header>
        <div class="space-y-0.5">
          <h3 class="text-sm font-semibold text-highlighted">
            Voice Replies
          </h3>
          <p class="text-xs text-muted">
            Speak Purrcy's replies aloud using your browser's speech synthesis.
          </p>
        </div>
      </template>

      <UAlert
        v-if="!supported"
        color="neutral"
        variant="subtle"
        role="status"
        data-testid="speech-unsupported"
        description="Speech is not available in this browser. Purrcy will keep replying in text."
      />

      <div class="space-y-4">
        <div class="flex items-center justify-between gap-4">
          <div class="space-y-0.5">
            <p class="text-sm font-medium text-highlighted">
              Enable voice
            </p>
            <p class="text-xs text-muted">
              Allow speaking replies on demand or automatically.
            </p>
          </div>
          <USwitch
            :model-value="preference.enabled"
            :disabled="!supported"
            aria-label="Enable voice replies"
            data-testid="speech-enabled-toggle"
            @update:model-value="setEnabled"
          />
        </div>

        <div class="flex items-center justify-between gap-4">
          <div class="space-y-0.5">
            <p class="text-sm font-medium text-highlighted">
              Speak replies automatically
            </p>
            <p class="text-xs text-muted">
              Speaks the final assistant reply once a Turn finishes.
            </p>
          </div>
          <USwitch
            :model-value="preference.autoSpeak"
            :disabled="!supported || !preference.enabled"
            aria-label="Speak replies automatically"
            data-testid="speech-autospeak-toggle"
            @update:model-value="setAutoSpeak"
          />
        </div>
      </div>

      <USeparator />

      <div class="space-y-4">
        <UFormField
          label="Voice"
          :help="`Currently using ${voice?.name ?? 'your browser default'}.`"
        >
          <USelect
            v-model="selectedVoiceValue"
            :items="voiceSelectItems"
            :disabled="!supported || !preference.enabled"
            data-testid="speech-voice-select"
            class="w-full"
          />
        </UFormField>

        <div class="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <UFormField label="Rate">
            <template #hint>
              <span
                class="font-mono text-xs tabular-nums"
                data-testid="speech-rate-value"
              >
                {{ preference.rate.toFixed(2) }}
              </span>
            </template>
            <USlider
              v-model="rateModel"
              :min="0.5"
              :max="1.5"
              :step="0.05"
              :disabled="!supported || !preference.enabled"
              data-testid="speech-rate-slider"
              class="mt-2"
            />
          </UFormField>

          <UFormField label="Pitch">
            <template #hint>
              <span
                class="font-mono text-xs tabular-nums"
                data-testid="speech-pitch-value"
              >
                {{ preference.pitch.toFixed(2) }}
              </span>
            </template>
            <USlider
              v-model="pitchModel"
              :min="0.75"
              :max="1.6"
              :step="0.05"
              :disabled="!supported || !preference.enabled"
              data-testid="speech-pitch-slider"
              class="mt-2"
            />
          </UFormField>
        </div>
      </div>

      <template #footer>
        <div class="flex justify-end">
          <UButton
            size="sm"
            color="primary"
            variant="soft"
            :icon="previewSpeaking ? 'i-lucide-square' : 'i-lucide-volume-2'"
            :disabled="!supported || !preference.enabled"
            data-testid="speech-preview-btn"
            :aria-label="previewSpeaking ? 'Stop voice preview' : 'Say something with this voice'"
            :aria-pressed="previewSpeaking"
            @click="togglePreview"
          >
            {{ previewSpeaking ? 'Stop' : 'Say something' }}
          </UButton>
        </div>
      </template>
    </UCard>

    <!-- Cat Sounds -->
    <UCard
      variant="subtle"
      :ui="{ body: 'space-y-4' }"
    >
      <template #header>
        <div class="space-y-0.5">
          <h3 class="text-sm font-semibold text-highlighted">
            Cat Sounds
          </h3>
          <p class="text-xs text-muted">
            Purrs while you pet the cat in Companion Mode, plus an occasional meow.
          </p>
        </div>
      </template>

      <UAlert
        v-if="!catSoundSupported"
        color="neutral"
        variant="subtle"
        role="status"
        data-testid="cat-sounds-unsupported"
        description="Cat sounds are not available in this browser."
      />

      <div class="space-y-4">
        <div class="flex items-center justify-between gap-4">
          <div class="space-y-0.5">
            <p class="text-sm font-medium text-highlighted">
              Enable cat sounds
            </p>
            <p class="text-xs text-muted">
              Purrs on petting and occasional meows.
            </p>
          </div>
          <USwitch
            :model-value="catSounds.enabled"
            :disabled="!catSoundSupported"
            aria-label="Enable cat sounds"
            data-testid="cat-sounds-enabled-toggle"
            @update:model-value="setCatSoundsEnabled"
          />
        </div>

        <div class="flex items-center justify-between gap-4">
          <div class="space-y-0.5">
            <p class="text-sm font-medium text-highlighted">
              Occasional meow
            </p>
            <p class="text-xs text-muted">
              A random meow every 1.5–4 minutes in Companion Mode, and sometimes after petting.
            </p>
          </div>
          <USwitch
            :model-value="catSounds.meowEnabled"
            :disabled="!catSoundSupported || !catSounds.enabled"
            aria-label="Enable occasional meow"
            data-testid="cat-meow-enabled-toggle"
            @update:model-value="setMeowEnabled"
          />
        </div>
      </div>

      <template #footer>
        <div class="flex flex-wrap justify-end gap-2">
          <UButton
            size="sm"
            color="primary"
            variant="soft"
            icon="i-lucide-volume-2"
            :disabled="!catSoundSupported || !catSounds.enabled"
            data-testid="cat-purr-test-btn"
            @click="testPurr"
          >
            Test purr
          </UButton>
          <UButton
            size="sm"
            color="neutral"
            variant="outline"
            icon="i-lucide-volume-2"
            :disabled="!catSoundSupported || !catSounds.enabled || !catSounds.meowEnabled"
            data-testid="cat-meow-test-btn"
            @click="testMeow"
          >
            Test meow
          </UButton>
        </div>
      </template>
    </UCard>
  </div>
</template>
