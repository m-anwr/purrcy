import { computed, ref } from 'vue'
import type {
  MiniAppDeletedEvent,
  MiniAppListResponse,
  MiniAppRecord,
  MiniAppSummary,
  MiniAppUpdatedEvent,
} from '../types/generated/types.gen'

export type MiniAppsAuthorizedFetch = (path: string, init?: RequestInit) => Promise<Response>

export interface UseMiniAppsOptions {
  authorizedFetch: MiniAppsAuthorizedFetch
  enabled?: () => boolean
}

export function useMiniApps(options: UseMiniAppsOptions) {
  const apps = ref<MiniAppSummary[]>([])
  const activeApp = ref<MiniAppRecord | null>(null)
  const loading = ref(false)
  const loadingActive = ref(false)
  const savingState = ref(false)
  const error = ref<string | null>(null)
  const lastLocalSaveAtById = new Map<string, number>()

  const pinnedApps = computed(() => apps.value.filter((item) => item.pinned))
  const unpinnedApps = computed(() => apps.value.filter((item) => !item.pinned))

  function upsertSummary(summary: MiniAppSummary): void {
    const rest = apps.value.filter((item) => item.id !== summary.id)
    const next = [summary, ...rest]
    next.sort((a, b) => {
      if (a.pinned !== b.pinned) return a.pinned ? -1 : 1
      return (Date.parse(b.updated_at) || 0) - (Date.parse(a.updated_at) || 0)
    })
    apps.value = next
  }

  function removeLocal(appId: string): void {
    apps.value = apps.value.filter((item) => item.id !== appId)
    if (activeApp.value?.id === appId) {
      activeApp.value = null
    }
  }

  async function refresh(): Promise<void> {
    if (options.enabled && !options.enabled()) return
    loading.value = true
    error.value = null
    try {
      const resp = await options.authorizedFetch('/api/mini-apps')
      if (!resp.ok) {
        error.value = `Could not load mini-apps (${resp.status}).`
        return
      }
      const data = (await resp.json()) as MiniAppListResponse
      apps.value = data.apps ?? []
    } catch {
      error.value = 'Could not reach Host Node.'
    } finally {
      loading.value = false
    }
  }

  async function openApp(appId: string): Promise<MiniAppRecord | null> {
    loadingActive.value = true
    error.value = null
    try {
      const resp = await options.authorizedFetch(`/api/mini-apps/${encodeURIComponent(appId)}`)
      if (!resp.ok) {
        error.value = `Could not open mini-app (${resp.status}).`
        return null
      }
      const record = (await resp.json()) as MiniAppRecord
      activeApp.value = record
      const { html: _html, state: _state, ...summary } = record
      upsertSummary(summary)
      return record
    } catch {
      error.value = 'Could not reach Host Node.'
      return null
    } finally {
      loadingActive.value = false
    }
  }

  function closeApp(): void {
    activeApp.value = null
  }

  async function togglePin(appId: string, pinned: boolean): Promise<MiniAppRecord | null> {
    error.value = null
    const resp = await options.authorizedFetch(`/api/mini-apps/${encodeURIComponent(appId)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pinned }),
    })
    if (!resp.ok) {
      error.value = `Could not update pin state (${resp.status}).`
      return null
    }
    const record = (await resp.json()) as MiniAppRecord
    const { html: _html, state: _state, ...summary } = record
    upsertSummary(summary)
    if (activeApp.value?.id === record.id) {
      activeApp.value = record
    }
    return record
  }

  async function renameApp(appId: string, title: string): Promise<MiniAppRecord | null> {
    const cleaned = title.trim()
    if (!cleaned) return null
    error.value = null
    const resp = await options.authorizedFetch(`/api/mini-apps/${encodeURIComponent(appId)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title: cleaned }),
    })
    if (!resp.ok) {
      error.value = `Could not rename mini-app (${resp.status}).`
      return null
    }
    const record = (await resp.json()) as MiniAppRecord
    const { html: _html, state: _state, ...summary } = record
    upsertSummary(summary)
    if (activeApp.value?.id === record.id) {
      activeApp.value = record
    }
    return record
  }

  async function saveState(appId: string, state: unknown): Promise<MiniAppRecord | null> {
    savingState.value = true
    error.value = null
    lastLocalSaveAtById.set(appId, Date.now())
    try {
      const resp = await options.authorizedFetch(
        `/api/mini-apps/${encodeURIComponent(appId)}/state`,
        {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ state }),
        },
      )
      if (!resp.ok) {
        error.value = `Could not save mini-app state (${resp.status}).`
        return null
      }
      const record = (await resp.json()) as MiniAppRecord
      if (activeApp.value?.id === record.id) {
        activeApp.value = record
      }
      return record
    } finally {
      savingState.value = false
    }
  }

  async function undoApp(appId: string): Promise<MiniAppRecord | null> {
    error.value = null
    const resp = await options.authorizedFetch(
      `/api/mini-apps/${encodeURIComponent(appId)}/undo`,
      { method: 'POST' },
    )
    if (!resp.ok) {
      error.value = `Could not undo mini-app (${resp.status}).`
      return null
    }
    const record = (await resp.json()) as MiniAppRecord
    const { html: _html, state: _state, ...summary } = record
    upsertSummary(summary)
    if (activeApp.value?.id === record.id) {
      activeApp.value = record
    }
    return record
  }

  async function deleteApp(appId: string): Promise<boolean> {
    error.value = null
    const resp = await options.authorizedFetch(`/api/mini-apps/${encodeURIComponent(appId)}`, {
      method: 'DELETE',
    })
    if (!resp.ok) {
      error.value = `Could not delete mini-app (${resp.status}).`
      return false
    }
    removeLocal(appId)
    return true
  }

  function applyServerEvent(event: MiniAppUpdatedEvent | MiniAppDeletedEvent): void {
    if (event.type === 'mini_app.deleted') {
      removeLocal(event.mini_app_id)
      return
    }
    upsertSummary(event.mini_app)
    if (activeApp.value?.id === event.mini_app.id) {
      const recentLocalSave =
        Date.now() - (lastLocalSaveAtById.get(event.mini_app.id) ?? 0) < 2000
      if (event.code_changed || (event.state_changed && !recentLocalSave)) {
        void openApp(event.mini_app.id)
      } else {
        activeApp.value = {
          ...activeApp.value,
          ...event.mini_app,
        }
      }
    }
  }

  function reset(): void {
    apps.value = []
    activeApp.value = null
    error.value = null
  }

  return {
    apps,
    pinnedApps,
    unpinnedApps,
    activeApp,
    loading,
    loadingActive,
    savingState,
    error,
    refresh,
    openApp,
    closeApp,
    togglePin,
    renameApp,
    saveState,
    undoApp,
    deleteApp,
    applyServerEvent,
    reset,
  }
}
