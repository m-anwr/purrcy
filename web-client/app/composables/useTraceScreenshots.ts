import { onBeforeUnmount, reactive, ref } from 'vue'
import type { ToolRunTraceItem } from '../types/generated/types.gen'
import type { TraceScreenshotFetchResult } from '../utils/tracesClient'

export interface ScreenshotPreviewState {
  status: 'loading' | 'ready' | 'expired' | 'error'
  objectUrl: string | null
  error: string | null
}

export interface ScreenshotLightboxState {
  url: string
  alt: string
  caption: string
}

export function useTraceScreenshots(
  getFetcher: () => ((toolRunId: string) => Promise<TraceScreenshotFetchResult>) | undefined,
) {
  const states = reactive<Record<string, ScreenshotPreviewState>>({})
  const lightbox = ref<ScreenshotLightboxState | null>(null)
  const activeUrls = new Set<string>()
  let generation = 0

  function revokeAll(): void {
    generation += 1
    lightbox.value = null
    for (const url of activeUrls) {
      URL.revokeObjectURL(url)
    }
    activeUrls.clear()
    for (const key of Object.keys(states)) {
      Reflect.deleteProperty(states, key)
    }
  }

  async function ensureLoaded(run: ToolRunTraceItem): Promise<void> {
    const meta = run.screenshot
    if (!meta) {
      return
    }
    const existing = states[run.tool_run_id]
    if (existing && (existing.status === 'loading' || existing.status === 'ready' || existing.status === 'expired')) {
      return
    }
    if (!meta.available) {
      states[run.tool_run_id] = { status: 'expired', objectUrl: null, error: null }
      return
    }
    const fetcher = getFetcher()
    if (!fetcher) {
      states[run.tool_run_id] = { status: 'expired', objectUrl: null, error: null }
      return
    }

    const requestGen = generation
    states[run.tool_run_id] = { status: 'loading', objectUrl: null, error: null }
    try {
      const result = await fetcher(run.tool_run_id)
      if (requestGen !== generation) {
        return
      }
      if (result.status === 'expired') {
        states[run.tool_run_id] = { status: 'expired', objectUrl: null, error: null }
        return
      }
      const objectUrl = URL.createObjectURL(result.blob)
      activeUrls.add(objectUrl)
      states[run.tool_run_id] = { status: 'ready', objectUrl, error: null }
    } catch (err) {
      if (requestGen !== generation) {
        return
      }
      states[run.tool_run_id] = {
        status: 'error',
        objectUrl: null,
        error: err instanceof Error ? err.message : 'Unable to load screenshot',
      }
    }
  }

  function openLightbox(url: string, alt: string, caption: string): void {
    lightbox.value = { url, alt, caption }
  }

  function closeLightbox(): void {
    lightbox.value = null
  }

  onBeforeUnmount(() => {
    revokeAll()
  })

  return {
    states,
    lightbox,
    ensureLoaded,
    revokeAll,
    openLightbox,
    closeLightbox,
  }
}
