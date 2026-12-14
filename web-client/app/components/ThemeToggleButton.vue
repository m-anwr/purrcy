<script setup lang="ts">
const { isDark, toggleTheme } = useThemeMode()

const actionLabel = computed(() =>
  isDark.value ? 'Switch to light theme' : 'Switch to dark theme',
)
</script>

<template>
  <UButton
    type="button"
    color="neutral"
    variant="soft"
    size="sm"
    square
    data-testid="theme-toggle-btn"
    :icon="isDark ? 'i-lucide-sun' : 'i-lucide-moon'"
    :aria-label="actionLabel"
    :title="actionLabel"
    @click="toggleTheme"
  />
</template>
