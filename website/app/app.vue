<script setup lang="ts">
const { data: navigation } = await useAsyncData('docs-navigation', () =>
  queryCollectionNavigation('docs'),
)

provide('navigation', navigation)
</script>

<template>
  <UApp>
    <div class="min-h-screen flex flex-col">
      <SiteHeader />

      <div class="flex-1">
        <NuxtLayout>
          <NuxtPage />
        </NuxtLayout>
      </div>

      <SiteFooter />
    </div>
  </UApp>
</template>
