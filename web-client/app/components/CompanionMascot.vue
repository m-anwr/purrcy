<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import type { MascotState } from '../types/generated/types.gen'
import {
  AURA_URL,
  DESK_URL,
  POSE_URLS,
  mascotOverlay,
  poseForMascot,
} from '../utils/companionMascot'

const props = withDefaults(
  defineProps<{
    mascotState: MascotState | 'idle'
  }>(),
  {},
)

interface Heart {
  id: number
  left: number
  top: number
  pink: boolean
}

const petted = ref(false)
const lingerTimer = ref<ReturnType<typeof setTimeout> | null>(null)
const heartInterval = ref<ReturnType<typeof setInterval> | null>(null)
const hearts = ref<Heart[]>([])
let nextHeartId = 1

const pose = computed(() => poseForMascot(props.mascotState, petted.value))
const poseUrl = computed(() => POSE_URLS[pose.value])
const overlay = computed(() => mascotOverlay(props.mascotState, petted.value))

function spawnHeart(): void {
  const heart: Heart = {
    id: nextHeartId++,
    left: 22 + Math.random() * 56,
    top: 12 + Math.random() * 26,
    pink: Math.random() > 0.5,
  }
  hearts.value.push(heart)
  setTimeout(() => {
    hearts.value = hearts.value.filter(h => h.id !== heart.id)
  }, 1300)
}

function startPetting(): void {
  if (lingerTimer.value) {
    clearTimeout(lingerTimer.value)
    lingerTimer.value = null
  }
  if (petted.value) {
    return
  }
  petted.value = true
  if (typeof navigator !== 'undefined' && typeof navigator.vibrate === 'function') {
    try {
      navigator.vibrate([18, 30, 18])
    }
    catch {
      // haptics unavailable or blocked
    }
  }
  spawnHeart()
  heartInterval.value = setInterval(spawnHeart, 380)
}

function endPetting(): void {
  if (!petted.value) {
    return
  }
  if (heartInterval.value) {
    clearInterval(heartInterval.value)
    heartInterval.value = null
  }
  if (lingerTimer.value) {
    clearTimeout(lingerTimer.value)
  }
  lingerTimer.value = setTimeout(() => {
    petted.value = false
    lingerTimer.value = null
  }, 1000)
}

function onPointerUp(): void {
  endPetting()
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === ' ' || event.key === 'Enter') {
    event.preventDefault()
    startPetting()
  }
}

function onKeyup(event: KeyboardEvent): void {
  if (event.key === ' ' || event.key === 'Enter') {
    event.preventDefault()
    endPetting()
  }
}

onMounted(() => {
  window.addEventListener('pointerup', onPointerUp)
  window.addEventListener('pointercancel', onPointerUp)
})

onBeforeUnmount(() => {
  window.removeEventListener('pointerup', onPointerUp)
  window.removeEventListener('pointercancel', onPointerUp)
  if (heartInterval.value) {
    clearInterval(heartInterval.value)
  }
  if (lingerTimer.value) {
    clearTimeout(lingerTimer.value)
  }
})
</script>

<template>
  <div class="flex select-none flex-col items-center">
    <p
      class="mb-1 text-center text-[11px] font-medium text-muted transition-opacity"
      :class="{ 'opacity-0': petted }"
      data-testid="mascot-hint"
    >
      Press &amp; hold the cat to pet
    </p>

    <div
      role="button"
      tabindex="0"
      data-testid="companion-mascot"
      :data-pose="pose"
      :data-petted="petted ? 'true' : 'false'"
      aria-label="Press and hold to pet Purrcy"
      class="relative aspect-square w-[min(68vw,260px)] shrink-0 cursor-pointer touch-none outline-none focus-visible:ring-2 focus-visible:ring-primary/60 rounded-full"
      style="touch-action: none"
      @pointerdown.prevent="startPetting"
      @keydown="onKeydown"
      @keyup="onKeyup"
      @blur="endPetting"
    >
      <img
        :src="AURA_URL"
        alt=""
        aria-hidden="true"
        class="companion-aura pointer-events-none absolute inset-0 size-full"
      >
      <div
        class="companion-breathe pointer-events-none absolute inset-0"
        :class="{ 'is-petting': petted, 'is-slow': mascotState === 'dozing' && !petted }"
      >
        <img
          :src="poseUrl"
          :alt="`Purrcy ${mascotState}`"
          class="absolute inset-0 size-full"
          draggable="false"
          data-testid="companion-pose"
        >
      </div>
      <img
        :src="DESK_URL"
        alt=""
        aria-hidden="true"
        class="pointer-events-none absolute inset-0 size-full"
        draggable="false"
      >

      <div
        v-if="overlay === 'zzz'"
        aria-hidden="true"
        class="pointer-events-none absolute right-[8%] top-[8%] font-semibold text-muted"
      >
        <span class="companion-zzz inline-block text-lg">z</span>
        <span class="companion-zzz inline-block text-xl" style="animation-delay: 0.4s">z</span>
        <span class="companion-zzz inline-block text-2xl" style="animation-delay: 0.8s">Z</span>
      </div>
      <div
        v-if="overlay === 'sweat'"
        aria-hidden="true"
        class="pointer-events-none absolute right-[10%] top-[10%] text-2xl"
      >
        💧
      </div>

      <div class="pointer-events-none absolute inset-0 overflow-visible">
        <span
          v-for="heart in hearts"
          :key="heart.id"
          class="companion-heart absolute text-lg"
          :class="heart.pink ? 'text-rose-300' : 'text-emerald-500'"
          :style="{ left: `${heart.left}%`, top: `${heart.top}%` }"
        >♥</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.companion-aura {
  transform-origin: center;
  animation: companion-aura-morph 7s ease-in-out infinite;
}

@keyframes companion-aura-morph {
  0%, 100% { transform: scale(1) rotate(0deg); }
  50% { transform: scale(1.03, 0.97) rotate(2deg); }
}

.companion-breathe {
  transform-origin: center 82%;
  animation: companion-breathe 3.2s ease-in-out infinite;
}

.companion-breathe.is-slow {
  animation-duration: 5.5s;
}

@keyframes companion-breathe {
  0%, 100% { transform: translateY(0) scaleY(1); }
  50% { transform: translateY(-3px) scaleY(1.012); }
}

.companion-breathe.is-petting {
  animation: companion-purr-rock 0.9s ease-in-out infinite;
}

@keyframes companion-purr-rock {
  0%, 100% { transform: scale(1.03, 0.95) translateY(3px) rotate(-2deg); }
  50% { transform: scale(1.03, 0.95) translateY(4px) rotate(2deg); }
}

.companion-heart {
  animation: companion-float-heart 1.25s ease-out forwards;
}

@keyframes companion-float-heart {
  0% { transform: translateY(8px) scale(0.6); opacity: 0; }
  25% { opacity: 1; }
  100% { transform: translateY(-48px) scale(1.15); opacity: 0; }
}

.companion-zzz {
  animation: companion-zzz 2.2s ease-in-out infinite;
}

@keyframes companion-zzz {
  0%, 100% { opacity: 0.35; transform: translateY(0); }
  50% { opacity: 0.9; transform: translateY(-4px); }
}

@media (prefers-reduced-motion: reduce) {
  .companion-aura,
  .companion-breathe,
  .companion-breathe.is-petting,
  .companion-heart,
  .companion-zzz {
    animation: none;
  }
}
</style>
