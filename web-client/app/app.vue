<script setup lang="ts">
import { syncColorSchemeMeta } from '~/utils/themeMode'

const { preference } = useThemeMode()

watch(
  preference,
  (next) => {
    syncColorSchemeMeta(next)
  },
  { immediate: true },
)
</script>

<template>
  <UApp>
    <NuxtPage />
  </UApp>
</template>
