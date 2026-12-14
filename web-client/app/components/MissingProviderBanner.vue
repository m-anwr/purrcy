<script setup lang="ts">
const emit = defineEmits<{
  openSettings: []
}>()
</script>

<template>
  <div
    role="status"
    data-testid="missing-provider-banner"
    class="mx-auto flex w-full max-w-3xl flex-col items-start justify-between gap-3 rounded-xl border border-amber-500/40 bg-amber-950/30 px-4 py-3 text-amber-100 sm:flex-row sm:items-center"
  >
    <div class="space-y-0.5">
      <p class="text-sm font-semibold text-amber-200">
        Add an LLM provider API key to start chatting
      </p>
      <p class="text-xs text-amber-200/80">
        Your Host Node has no configured LLM provider yet. Open Settings → Models &amp; Providers to add a key or enable local Ollama.
      </p>
    </div>
    <button
      type="button"
      data-testid="open-models-settings-btn"
      class="shrink-0 rounded-lg bg-amber-500 px-3 py-1.5 text-xs font-semibold text-slate-950 hover:bg-amber-400"
      @click="emit('openSettings')"
    >
      Open Settings
    </button>
  </div>
</template>
