import { describe, expect, it } from 'vitest'
import { effectScope, nextTick, ref } from 'vue'
import { useApprovalAndBackgroundTray } from '../app/composables/useTurnActions'
import {
  deriveComposerReadiness,
  deriveConnectionStatus,
  deriveEffectiveStageState,
  parseNotificationRef,
} from '../app/utils/timelineSessionViewModel'
import type { BackgroundTaskSnapshot } from '../app/types/generated/types.gen'
import type { PendingApproval } from '../app/utils/timeline'

describe('timelineSessionViewModel', () => {
  it('derives connection badge colors, labels, and disconnect copy', () => {
    expect(deriveConnectionStatus(false, false, 'disconnected')).toMatchObject({
      color: 'error',
      label: 'Not paired',
      isDisconnected: false,
    })
    expect(deriveConnectionStatus(true, true, 'disconnected')).toMatchObject({
      color: 'warning',
      label: 'Offline',
      isDisconnected: true,
    })
    expect(deriveConnectionStatus(true, false, 'reconnecting')).toMatchObject({
      color: 'warning',
      label: 'Reconnecting…',
      isDisconnected: true,
    })
    expect(deriveConnectionStatus(true, false, 'connected')).toMatchObject({
      color: 'success',
      label: 'Connected',
      isDisconnected: false,
    })
  })

  it('derives effective stage precedence: disconnected > missing provider > live state', () => {
    const approval: PendingApproval = {
      approvalId: 'appr_1',
      turnId: 'turn_1',
      backgroundTaskId: null,
      backgroundTaskTitle: null,
      source: 'turn',
      kind: 'tool',
      toolName: 'file_write',
      actionSummary: 'Write file',
      detail: 'path: a.txt',
      args: {},
      expiresAt: null,
      grantScopeLabel: null,
      standingGrantLabel: null,
      taskGrantLabel: null,
      riskBadge: null,
      handoffReason: null,
      handoffUrl: null,
      handoffOpened: false,
    }
    const base = {
      paired: true,
      isOffline: false,
      connectionStatus: 'connected' as const,
      showMissingProviderStage: false,
      composerBlockedByMissingProvider: false,
      stageVisible: true,
      mascotState: 'thinking' as const,
      stageText: 'Thinking…',
      activeSpriteUrl: '/mascots/thinking.png',
      retryAvailable: false,
      pendingApprovals: [approval],
      activeBackgroundTasks: [] as BackgroundTaskSnapshot[],
    }

    const normal = deriveEffectiveStageState(base)
    expect(normal.visible).toBe(true)
    expect(normal.pendingApprovals).toHaveLength(1)
    expect(normal.actionLabel).toBe('')

    const missingProvider = deriveEffectiveStageState({
      ...base,
      showMissingProviderStage: true,
    })
    expect(missingProvider.mascotState).toBe('alert')
    expect(missingProvider.actionLabel).toBe('Configure provider')
    expect(missingProvider.pendingApprovals).toEqual([])

    const disconnected = deriveEffectiveStageState({
      ...base,
      connectionStatus: 'reconnecting',
      showMissingProviderStage: true,
    })
    expect(disconnected.mascotState).toBe('embarrassed')
    expect(disconnected.retryAvailable).toBe(true)
    expect(disconnected.actionLabel).toBe('')
    expect(disconnected.pendingApprovals).toEqual([])
  })

  it('derives composer readiness and parses Notification deep-link refs', () => {
    const ready = deriveComposerReadiness({
      paired: true,
      blockedByMissingProvider: false,
      activeTurnId: null,
      connectionStatus: 'connected',
      draft: 'Hello',
      readyAttachmentCount: 0,
      imagesUploading: false,
      attachedCount: 0,
      maxAttachments: 10,
    })
    expect(ready.canSend).toBe(true)
    expect(ready.canAttach).toBe(true)
    expect(ready.placeholder).toBe('Message Purrcy…')

    const busy = deriveComposerReadiness({
      paired: true,
      blockedByMissingProvider: false,
      activeTurnId: 'turn_1',
      connectionStatus: 'connected',
      draft: 'Hello',
      readyAttachmentCount: 0,
      imagesUploading: false,
      attachedCount: 0,
      maxAttachments: 10,
    })
    expect(busy.canSend).toBe(false)
    expect(busy.canAttach).toBe(false)

    expect(parseNotificationRef('rem_123')).toEqual({ kind: 'reminder', id: 'rem_123' })
    expect(parseNotificationRef('bg_abc')).toEqual({ kind: 'background_task', id: 'bg_abc' })
    expect(parseNotificationRef('42')).toEqual({ kind: 'timeline_seq', seq: 42 })
    expect(parseNotificationRef('')).toEqual({ kind: 'none' })
  })

  it('auto-closes Background Task tray when active count drops to zero', async () => {
    const scope = effectScope()
    const tasks = ref<BackgroundTaskSnapshot[]>([
      {
        task_id: 'bg_1',
        kind: 'shell',
        title: 'Run tests',
        status: 'running',
        origin_turn_id: null,
        progress_preview: null,
        started_at: '2026-12-31T00:00:00Z',
        completed_at: null,
        exit_code: null,
      },
    ])

    await scope.run(async () => {
      const tray = useApprovalAndBackgroundTray(() => [], () => tasks.value)
      expect(tray.showBackgroundTray.value).toBe(false)
      tray.toggleBackgroundTray()
      expect(tray.showBackgroundTray.value).toBe(true)

      tasks.value = []
      await nextTick()
      expect(tray.backgroundDrawerOpen.value).toBe(false)
      expect(tray.showBackgroundTray.value).toBe(false)
    })
    scope.stop()
  })
})
