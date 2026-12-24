import type {
  BackgroundTaskSnapshot,
  MascotState,
  PendingApprovalSnapshot,
  ServerEvent,
  TimelineMessageItem,
} from '../types/generated/types.gen'
import { MascotFramePicker } from './mascot'

export const COMPLETED_DISMISS_MS = 1200
export const DOZING_IDLE_MS = 5 * 60 * 1000
export const WATCHDOG_SLOW_LABEL = 'Purrcy is taking longer than usual...'
export const WATCHDOG_TIMEOUT_LABEL = 'Connection timed out. Purrcy lost track of the response.'

export interface TimelineErrorState {
  code: string
  message: string
  retryable: boolean
}

export interface TimelineStateSnapshot {
  messages: TimelineMessageItem[]
  latestSeq: number
  activeTurnId: string | null
  streamingText: string
  mascotState: MascotState
  stageText: string
  stageVisible: boolean
  startedAt: string | null
  activeSpriteUrl: string
  lastError: TimelineErrorState | null
  watchdogSlow: boolean
  retryAvailable: boolean
  pendingApprovals: PendingApprovalSnapshot[]
  pendingApproval: PendingApprovalSnapshot | null
  activeBackgroundTasks: BackgroundTaskSnapshot[]
}

function isActiveBackgroundStatus(status: BackgroundTaskSnapshot['status']): boolean {
  return status === 'running' || status === 'awaiting_approval'
}

function formatBackgroundStageText(tasks: BackgroundTaskSnapshot[]): string {
  if (tasks.length === 1) {
    return tasks[0]!.title
  }
  return `${tasks.length} background tasks`
}

function formatPendingApprovalStageText(gate: PendingApprovalSnapshot | undefined): string {
  if (gate?.kind === 'browser_handoff') {
    return gate.handoff_state === 'handed_off'
      ? 'Waiting in workstation browser…'
      : 'Browser handoff needed'
  }
  return 'Needs your approval'
}

function orderPendingApprovals(approvals: PendingApprovalSnapshot[]): PendingApprovalSnapshot[] {
  const turnGates: PendingApprovalSnapshot[] = []
  const bgGates: PendingApprovalSnapshot[] = []
  for (const gate of approvals) {
    if (gate.source === 'background_task') {
      bgGates.push(gate)
    } else {
      turnGates.push(gate)
    }
  }
  return [...turnGates, ...bgGates]
}

export interface TimelineControllerOptions {
  onChange?: (state: TimelineStateSnapshot) => void
  picker?: MascotFramePicker
}

/**
 * Pure seq-keyed Timeline & Floating Status Stage state controller.
 * Manages monotonic seq deduplication, 1.2s Completed dismissal on first token.delta,
 * and 5-minute local Dozing transition with auto-hide.
 */
export function getInspectableAssistantSeqs(
  messages: readonly TimelineMessageItem[],
  activeTurnId: string | null,
): Set<number> {
  const latestSeqByTurn = new Map<string, number>()
  for (const msg of messages) {
    if (msg.role !== 'assistant' || !msg.turn_id) {
      continue
    }
    if (activeTurnId && msg.turn_id === activeTurnId) {
      continue
    }
    const prev = latestSeqByTurn.get(msg.turn_id)
    if (prev === undefined || msg.seq > prev) {
      latestSeqByTurn.set(msg.turn_id, msg.seq)
    }
  }
  return new Set(latestSeqByTurn.values())
}

export function canMoveTurnToBackground(
  messages: readonly TimelineMessageItem[],
  activeTurnId: string | null,
  streamingText: string,
  activeBackgroundTasks: readonly BackgroundTaskSnapshot[] = [],
): boolean {
  if (!activeTurnId || streamingText) {
    return false
  }
  if (activeBackgroundTasks.some((task) => task.origin_turn_id === activeTurnId)) {
    return false
  }
  return !messages.some((msg) => msg.role === 'assistant' && msg.turn_id === activeTurnId)
}

export class TimelineController {
  private readonly messagesBySeq = new Map<number, TimelineMessageItem>()
  private readonly picker: MascotFramePicker
  private readonly onChange?: (state: TimelineStateSnapshot) => void

  private latestSeq = 0
  private activeTurnId: string | null = null
  private streamingText = ''
  private mascotState: MascotState = 'greeting'
  private stageText = 'Ready when you are.'
  private stageVisible = true
  private startedAt: string | null = null
  private activeSpriteUrl: string
  private lastError: TimelineErrorState | null = null
  private watchdogSlow = false
  private preWatchdogStageText: string | null = null
  private preAlertMascotState: MascotState | null = null
  private preAlertStageText: string | null = null
  private retryAvailable = false
  private pendingApprovals: PendingApprovalSnapshot[] = []
  private activeBackgroundTasks: BackgroundTaskSnapshot[] = []

  private completedTriggeredForTurn: string | null = null
  private completedTimer: ReturnType<typeof setTimeout> | null = null
  private dozingTimer: ReturnType<typeof setTimeout> | null = null

  constructor(options: TimelineControllerOptions = {}) {
    this.onChange = options.onChange
    this.picker = options.picker ?? new MascotFramePicker()
    this.activeSpriteUrl = this.picker.pick('greeting')
  }

  getState(): TimelineStateSnapshot {
    const messages = Array.from(this.messagesBySeq.values()).sort((a, b) => a.seq - b.seq)
    return {
      messages,
      latestSeq: this.latestSeq,
      activeTurnId: this.activeTurnId,
      streamingText: this.streamingText,
      mascotState: this.mascotState,
      stageText: this.stageText,
      stageVisible: this.stageVisible,
      startedAt: this.startedAt,
      activeSpriteUrl: this.activeSpriteUrl,
      lastError: this.lastError,
      watchdogSlow: this.watchdogSlow,
      retryAvailable: this.retryAvailable,
      pendingApprovals: [...this.pendingApprovals],
      pendingApproval: this.pendingApprovals[0] ?? null,
      activeBackgroundTasks: [...this.activeBackgroundTasks],
    }
  }

  hasMessageWithClientMsgId(clientMsgId: string): boolean {
    for (const item of this.messagesBySeq.values()) {
      if (item.client_msg_id === clientMsgId) {
        return true
      }
    }
    return false
  }

  markWatchdogSlow(): void {
    if (this.watchdogSlow) {
      return
    }
    this.preWatchdogStageText = this.stageText
    this.watchdogSlow = true
    this.stageText = WATCHDOG_SLOW_LABEL
    this.stageVisible = true
    this.emit()
  }

  clearWatchdogSlow(): void {
    if (!this.watchdogSlow) {
      return
    }
    this.watchdogSlow = false
    if (this.preWatchdogStageText !== null) {
      this.stageText = this.preWatchdogStageText
      this.preWatchdogStageText = null
    }
    this.emit()
  }

  markWatchdogTimedOut(): void {
    this.clearCompletedTimer()
    this.clearDozingTimer()
    this.clearActiveTurnState()
    this.watchdogSlow = false
    this.preWatchdogStageText = null
    this.retryAvailable = true
    this.mascotState = 'embarrassed'
    this.stageText = WATCHDOG_TIMEOUT_LABEL
    this.stageVisible = true
    this.activeSpriteUrl = this.picker.pick('embarrassed')
    this.emit()
  }

  clearRetryState(hideStage = false): void {
    if (!this.retryAvailable && !hideStage) {
      return
    }
    this.retryAvailable = false
    if (hideStage && this.activeTurnId === null) {
      this.stageVisible = false
      this.scheduleDozingTimer()
    }
    this.emit()
  }

  mergeHistory(items: TimelineMessageItem[]): void {
    for (const item of items) {
      this.messagesBySeq.set(item.seq, item)
      if (item.seq > this.latestSeq) {
        this.latestSeq = item.seq
      }
    }
    this.emit()
  }

  removeAttachment(attachmentId: string): void {
    let changed = false
    for (const [seq, item] of this.messagesBySeq.entries()) {
      const attachments = item.attachments
      if (!attachments?.length) {
        continue
      }
      const next = attachments.filter((att) => att.attachment_id !== attachmentId)
      if (next.length !== attachments.length) {
        this.messagesBySeq.set(seq, { ...item, attachments: next })
        changed = true
      }
    }
    if (changed) {
      this.emit()
    }
  }

  applyServerEvent(event: ServerEvent): void {
    switch (event.type) {
      case 'session.snapshot': {
        // Do not advance latestSeq here; latestSeq only advances from actually received
        // messages (mergeHistory / timeline.message) so failed history fetches can retry.
        this.pendingApprovals = orderPendingApprovals(event.pending_approvals ?? [])
        this.activeBackgroundTasks = (event.active_background_tasks ?? []).filter((task) =>
          isActiveBackgroundStatus(task.status),
        )
        if (event.turn_id) {
          this.clearCompletedTimer()
          this.clearDozingTimer()
          this.clearWatchdogFlags(true)
          this.activeTurnId = event.turn_id
          this.streamingText = event.buffered_text ?? ''
          this.mascotState = event.mascot_state ?? 'thinking'
          this.stageText = event.stage_text ?? 'Working...'
          this.stageVisible = true
          this.activeSpriteUrl = this.picker.pick(this.mascotState)
          if (this.streamingText.length > 0) {
            this.triggerCompletedDismiss(event.turn_id)
          }
        } else {
          this.clearWatchdogFlags(false)
          this.clearActiveTurnState()
          this.applyIdleStageState()
        }
        this.emit()
        return
      }

      case 'status.update': {
        this.clearCompletedTimer()
        this.completedTriggeredForTurn = null
        this.clearDozingTimer()
        this.lastError = null
        this.clearWatchdogFlags(true)
        this.activeTurnId = event.turn_id
        this.mascotState = event.mascot_state
        this.stageText = event.stage_text
        this.startedAt = event.started_at
        this.stageVisible = true
        this.preAlertMascotState = null
        this.preAlertStageText = null
        if (event.mascot_state !== 'alert') {
          this.clearTurnApprovals(event.turn_id)
        }
        this.activeSpriteUrl = this.picker.pick(event.mascot_state)
        this.emit()
        return
      }

      case 'token.delta': {
        this.clearDozingTimer()
        this.clearWatchdogFlags(true)
        this.activeTurnId = event.turn_id
        this.clearTurnApprovals(event.turn_id)
        this.streamingText += event.delta
        if (this.completedTriggeredForTurn !== event.turn_id) {
          this.triggerCompletedDismiss(event.turn_id)
        }
        this.emit()
        return
      }

      case 'timeline.message': {
        this.messagesBySeq.set(event.seq, {
          seq: event.seq,
          message_id: event.message_id,
          turn_id: event.turn_id ?? null,
          role: event.role,
          content: event.content,
          caption: event.caption ?? null,
          client_msg_id: event.client_msg_id ?? null,
          created_at: event.created_at,
          attachments: event.attachments ?? [],
          reminder_cards: event.reminder_cards ?? [],
          mini_app_cards: event.mini_app_cards ?? [],
        })
        if (event.seq > this.latestSeq) {
          this.latestSeq = event.seq
        }
        if (event.role === 'assistant') {
          if (event.is_final === false) {
            this.streamingText = ''
          } else {
            this.clearWatchdogFlags(true)
            this.clearActiveTurnState()
            if (this.pendingApprovals.length > 0) {
              this.clearCompletedTimer()
              this.clearDozingTimer()
              this.mascotState = 'alert'
              this.stageText = formatPendingApprovalStageText(this.pendingApprovals[0])
              this.stageVisible = true
              this.activeSpriteUrl = this.picker.pick('alert')
            } else if (this.completedTimer === null) {
              this.applyIdleStageState()
            }
          }
        }
        this.emit()
        return
      }

      case 'turn.error': {
        this.lastError = {
          code: event.code,
          message: event.message,
          retryable: event.retryable,
        }
        if (event.code === 'turn_in_progress') {
          // Keep the running Turn's live stage and Completed countdown intact
          this.emit()
          return
        }
        this.clearCompletedTimer()
        this.clearActiveTurnState()
        if (event.code === 'turn_cancelled') {
          this.applyIdleStageState(true)
        } else {
          this.mascotState = 'embarrassed'
          this.stageText = event.message
          this.stageVisible = true
          this.activeSpriteUrl = this.picker.pick('embarrassed')
          this.scheduleDozingTimer()
        }
        this.emit()
        return
      }

      case 'approval.request': {
        this.clearCompletedTimer()
        this.completedTriggeredForTurn = null
        this.clearDozingTimer()
        this.clearWatchdogFlags(false)
        if (
          this.activeTurnId !== null
          && this.mascotState !== 'alert'
          && this.preAlertMascotState === null
        ) {
          this.preAlertMascotState = this.mascotState
          this.preAlertStageText = this.stageText
        }
        if (event.source !== 'background_task' && event.turn_id) {
          this.activeTurnId = event.turn_id
        }
        this.mascotState = 'alert'
        this.stageVisible = true
        const nextGate: PendingApprovalSnapshot = {
          approval_id: event.approval_id,
          kind: event.kind ?? 'approval',
          source: event.source ?? 'turn',
          turn_id: event.turn_id ?? null,
          background_task_id: event.background_task_id ?? null,
          background_task_title: event.background_task_title ?? null,
          tool_name: event.tool_name,
          action_summary: event.action_summary,
          detail: event.detail,
          expires_at: event.expires_at ?? null,
          handoff_state: event.handoff_state ?? null,
          handoff_error: event.handoff_error ?? null,
          grant_scope_label: event.grant_scope_label ?? null,
          standing_grant_label: event.standing_grant_label ?? null,
          task_grant_label: event.task_grant_label ?? null,
          risk_badge: event.risk_badge ?? null,
        }
        const existingIdx = this.pendingApprovals.findIndex(
          (item) => item.approval_id === event.approval_id,
        )
        const updated = [...this.pendingApprovals]
        if (existingIdx >= 0) {
          updated[existingIdx] = nextGate
        } else {
          updated.push(nextGate)
        }
        this.pendingApprovals = orderPendingApprovals(updated)
        this.stageText = formatPendingApprovalStageText(this.pendingApprovals[0])
        this.activeSpriteUrl = this.picker.pick('alert')
        this.emit()
        return
      }

      case 'approval.resolved': {
        const beforeLen = this.pendingApprovals.length
        this.pendingApprovals = this.pendingApprovals.filter(
          (item) => item.approval_id !== event.approval_id,
        )
        if (this.pendingApprovals.length !== beforeLen) {
          if (this.pendingApprovals.length === 0) {
            if (this.activeTurnId === null) {
              this.preAlertMascotState = null
              this.preAlertStageText = null
              this.applyIdleStageState(true)
            } else if (this.mascotState === 'alert') {
              this.mascotState = this.preAlertMascotState ?? 'thinking'
              this.stageText = this.preAlertStageText ?? 'Working...'
              this.activeSpriteUrl = this.picker.pick(this.mascotState)
              this.preAlertMascotState = null
              this.preAlertStageText = null
            }
          }
          this.emit()
        }
        return
      }

      case 'background.updated': {
        const nextTask = event.task
        const existingIdx = this.activeBackgroundTasks.findIndex(
          (item) => item.task_id === nextTask.task_id,
        )
        if (isActiveBackgroundStatus(nextTask.status)) {
          const updated = [...this.activeBackgroundTasks]
          if (existingIdx >= 0) {
            updated[existingIdx] = nextTask
          } else {
            updated.push(nextTask)
          }
          this.activeBackgroundTasks = updated
        } else if (existingIdx >= 0) {
          this.activeBackgroundTasks = this.activeBackgroundTasks.filter(
            (item) => item.task_id !== nextTask.task_id,
          )
        }

        if (this.activeTurnId === null && this.completedTimer === null) {
          this.applyIdleStageState(true)
        }
        this.emit()
        return
      }

      case 'pong':
        return
    }
  }

  reset(): void {
    this.clearCompletedTimer()
    this.clearDozingTimer()
    this.messagesBySeq.clear()
    this.latestSeq = 0
    this.pendingApprovals = []
    this.activeBackgroundTasks = []
    this.clearActiveTurnState()
    this.mascotState = 'greeting'
    this.stageText = 'Ready when you are.'
    this.stageVisible = true
    this.lastError = null
    this.clearWatchdogFlags(true)
    this.activeSpriteUrl = this.picker.pick('greeting')
    this.emit()
  }

  reconcileBackgroundTasks(tasks: readonly BackgroundTaskSnapshot[]): void {
    const next = tasks.filter((task) => isActiveBackgroundStatus(task.status))
    const previousById = new Map(this.activeBackgroundTasks.map((task) => [task.task_id, task]))
    const changed = next.length !== this.activeBackgroundTasks.length
      || next.some((task) => {
        const previous = previousById.get(task.task_id)
        return !previous
          || previous.status !== task.status
          || previous.progress_preview !== task.progress_preview
          || previous.result_summary !== task.result_summary
          || previous.title !== task.title
      })
    if (!changed) {
      return
    }
    this.activeBackgroundTasks = next
    if (this.activeTurnId === null && this.completedTimer === null) {
      this.applyIdleStageState(true)
    }
    this.emit()
  }

  private clearWatchdogFlags(clearRetry: boolean): void {
    this.watchdogSlow = false
    this.preWatchdogStageText = null
    if (clearRetry) {
      this.retryAvailable = false
    }
  }

  private clearTurnApprovals(turnId?: string | null): void {
    this.pendingApprovals = this.pendingApprovals.filter((item) => {
      if (item.source === 'background_task') {
        return true
      }
      if (turnId && item.turn_id && item.turn_id !== turnId) {
        return true
      }
      return false
    })
  }

  private clearActiveTurnState(): void {
    this.activeTurnId = null
    this.streamingText = ''
    this.startedAt = null
    this.completedTriggeredForTurn = null
    this.preAlertMascotState = null
    this.preAlertStageText = null
    this.clearTurnApprovals()
  }

  dispose(): void {
    this.clearCompletedTimer()
    this.clearDozingTimer()
  }

  private triggerCompletedDismiss(turnId: string): void {
    this.completedTriggeredForTurn = turnId
    this.mascotState = 'completed'
    this.stageText = 'All done!'
    this.stageVisible = true
    this.activeSpriteUrl = this.picker.pick('completed')
    this.clearCompletedTimer()
    this.completedTimer = setTimeout(() => {
      this.completedTimer = null
      this.applyIdleStageState(true)
      this.emit()
    }, COMPLETED_DISMISS_MS)
  }

  private applyIdleStageState(hideWhenEmpty = false): void {
    if (this.pendingApprovals.length > 0) {
      this.clearCompletedTimer()
      this.clearDozingTimer()
      this.mascotState = 'alert'
      this.stageText = formatPendingApprovalStageText(this.pendingApprovals[0])
      this.stageVisible = true
      this.activeSpriteUrl = this.picker.pick('alert')
      return
    }
    if (this.activeBackgroundTasks.length > 0) {
      this.clearCompletedTimer()
      this.clearDozingTimer()
      this.mascotState = 'executing'
      this.stageText = formatBackgroundStageText(this.activeBackgroundTasks)
      this.stageVisible = true
      this.activeSpriteUrl = this.picker.pick('executing')
      return
    }
    if (hideWhenEmpty && !this.retryAvailable) {
      this.stageVisible = false
    }
    if (!this.retryAvailable) {
      this.scheduleDozingTimer()
    }
  }

  private scheduleDozingTimer(): void {
    if (
      this.activeTurnId !== null
      || this.pendingApprovals.length > 0
      || this.activeBackgroundTasks.length > 0
    ) {
      return
    }
    this.clearDozingTimer()
    this.dozingTimer = setTimeout(() => {
      this.dozingTimer = null
      if (
        this.activeTurnId !== null
        || this.pendingApprovals.length > 0
        || this.activeBackgroundTasks.length > 0
      ) {
        return
      }
      this.mascotState = 'dozing'
      this.stageText = 'Dozing...'
      this.stageVisible = false
      this.activeSpriteUrl = this.picker.pick('dozing')
      this.emit()
    }, DOZING_IDLE_MS)
  }

  private clearCompletedTimer(): void {
    if (this.completedTimer !== null) {
      clearTimeout(this.completedTimer)
      this.completedTimer = null
    }
  }

  private clearDozingTimer(): void {
    if (this.dozingTimer !== null) {
      clearTimeout(this.dozingTimer)
      this.dozingTimer = null
    }
  }

  private emit(): void {
    this.onChange?.(this.getState())
  }
}
