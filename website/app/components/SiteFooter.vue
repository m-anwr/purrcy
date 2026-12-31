<script setup lang="ts">
const year = 2026
</script>

<template>
  <footer class="border-t border-default/70 bg-default/40 mt-20">
    <UContainer class="py-12">
      <div class="grid gap-8 md:grid-cols-12 items-start">
        <div class="md:col-span-5 space-y-3">
          <NuxtLink to="/" class="inline-flex items-center gap-2.5 font-semibold text-highlighted">
            <img
              src="/mascot/greeting.webp"
              alt="Purrcy mascot waving"
              width="36"
              height="36"
              class="rounded-full bg-elevated p-0.5 ring-1 ring-default"
            >
            <span class="text-lg">Purrcy</span>
          </NuxtLink>
          <p class="text-sm text-muted max-w-sm leading-relaxed">
            A proactive, private AI companion running on your own Linux <strong>Host Node</strong>
            and pairing with your browser and phone.
          </p>
          <p class="text-xs text-dimmed">
            Open source under Apache-2.0 · © {{ year }} Mohamed Anwer · Purrcy name &amp; mascot artwork reserved.
          </p>
        </div>

        <div class="md:col-span-3 space-y-2.5 text-sm">
          <p class="font-semibold text-highlighted">Quick Starts</p>
          <ul class="space-y-2 text-muted">
            <li>
              <NuxtLink to="/docs/quick-start/linux" class="hover:text-primary transition-colors">
                Linux Host Node + Web App
              </NuxtLink>
            </li>
            <li>
              <NuxtLink to="/docs/quick-start/android" class="hover:text-primary transition-colors">
                Android Paired Device (Preview)
              </NuxtLink>
            </li>
            <li>
              <NuxtLink to="/docs" class="hover:text-primary transition-colors">
                All Documentation
              </NuxtLink>
            </li>
          </ul>
        </div>

        <div class="md:col-span-4 space-y-2.5 text-sm">
          <p class="font-semibold text-highlighted">Project</p>
          <ul class="space-y-2 text-muted">
            <li>
              <a
                href="https://app.purrcy.ai"
                target="_blank"
                rel="noopener noreferrer"
                class="hover:text-primary transition-colors"
              >
                Hosted Web/PWA Client (app.purrcy.ai)
              </a>
            </li>
            <li>
              <a
                href="https://github.com/m-anwr/purrcy"
                target="_blank"
                rel="noopener noreferrer"
                class="hover:text-primary transition-colors"
              >
                GitHub Repository
              </a>
            </li>
            <li>
              <a
                href="https://github.com/m-anwr/purrcy/blob/master/SECURITY.md"
                target="_blank"
                rel="noopener noreferrer"
                class="hover:text-primary transition-colors"
              >
                Security Policy &amp; Threat Model
              </a>
            </li>
            <li>
              <a
                href="https://github.com/m-anwr/purrcy/releases"
                target="_blank"
                rel="noopener noreferrer"
                class="hover:text-primary transition-colors"
              >
                Releases &amp; Android Preview APKs
              </a>
            </li>
          </ul>
        </div>
      </div>
    </UContainer>
  </footer>
</template>
