<script setup lang="ts">
definePageMeta({
  layout: 'docs',
})

const { data: page } = await useAsyncData('docs-index', () =>
  queryCollection('docs').path('/docs').first(),
)

useSeoMeta({
  title: page.value?.title || 'Documentation',
  description:
    page.value?.description ||
    'Quick Starts and documentation for running your Purrcy Host Node and pairing your devices.',
})
</script>

<template>
  <UPage>
    <UPageHeader
      :title="page?.title || 'Purrcy Documentation'"
      :description="
        page?.description ||
        'Everything you need to install your Host Node, pair your browser or Android phone, and make Purrcy yours.'
      "
    >
      <template #headline>
        <div class="flex items-center gap-2 text-primary font-semibold text-sm">
          <img
            src="/mascot/greeting.webp"
            alt="Purrcy waving"
            width="28"
            height="28"
            class="size-7 object-contain"
          >
          <span>Documentation</span>
        </div>
      </template>
    </UPageHeader>

    <UPageBody>
      <div class="grid gap-4 sm:grid-cols-2 not-prose mb-8">
        <NuxtLink
          to="/docs/quick-start/host-node"
          class="group rounded-2xl border border-default bg-default/90 p-5 transition-colors hover:border-primary"
        >
          <div class="flex items-start gap-4">
            <img
              src="/mascot/executing.webp"
              alt="Purrcy running on your Host Node"
              width="56"
              height="56"
              class="size-14 rounded-xl bg-elevated p-1 object-contain shrink-0"
            >
            <div class="space-y-1">
              <div class="flex items-center gap-2">
                <span class="font-semibold text-highlighted group-hover:text-primary transition-colors">
                  Host Node + Web App
                </span>
                <UBadge color="primary" variant="subtle" size="xs">Start here</UBadge>
              </div>
              <p class="text-sm text-muted leading-relaxed">
                4-step localhost setup on Linux, Apple Silicon macOS, or Windows (WSL2) with
                <code>uv tool install purrcy</code> and <code>app.purrcy.ai</code>.
              </p>
            </div>
          </div>
        </NuxtLink>

        <NuxtLink
          to="/docs/quick-start/android"
          class="group rounded-2xl border border-default bg-default/90 p-5 transition-colors hover:border-primary"
        >
          <div class="flex items-start gap-4">
            <img
              src="/mascot/alert-bell.webp"
              alt="Purrcy Android Paired Device"
              width="56"
              height="56"
              class="size-14 rounded-xl bg-elevated p-1 object-contain shrink-0"
            >
            <div class="space-y-1">
              <div class="flex items-center gap-2">
                <span class="font-semibold text-highlighted group-hover:text-primary transition-colors">
                  Android Paired Device
                </span>
                <UBadge color="warning" variant="subtle" size="xs">Preview</UBadge>
              </div>
              <p class="text-sm text-muted leading-relaxed">
                Signed GitHub Release APK, QR pairing over Tailscale Serve or LAN, permission guide,
                and Android 13+ Restricted Settings walkthrough.
              </p>
            </div>
          </div>
        </NuxtLink>
      </div>

      <ContentRenderer v-if="page" :value="page" />
    </UPageBody>

    <template v-if="page?.body?.toc?.links?.length" #right>
      <UContentToc :links="page.body.toc.links" />
    </template>
  </UPage>
</template>
