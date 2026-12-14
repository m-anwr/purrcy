import type {
  MascotState,
  ServerEvent,
  TimelineMessageItem,
} from '../types/generated/types.gen'
import { MascotFramePicker } from './mascot'

export const COMPLETED_DISMISS_MS = 1200
export const DOZING_IDLE_MS = 5 * 60 * 1000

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
    }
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

  applyServerEvent(event: ServerEvent): void {
    switch (event.type) {
      case 'session.snapshot': {
        // Do not advance latestSeq here; latestSeq only advances from actually received
        // messages (mergeHistory / timeline.message) so failed history fetches can retry.
        if (event.turn_id) {
          this.clearCompletedTimer()
          this.clearDozingTimer()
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
          this.clearActiveTurnState()
          this.scheduleDozingTimer()
        }
        this.emit()
        return
      }

      case 'status.update': {
        this.clearCompletedTimer()
        this.clearDozingTimer()
        this.lastError = null
        this.activeTurnId = event.turn_id
        this.mascotState = event.mascot_state
        this.stageText = event.stage_text
        this.startedAt = event.started_at
        this.stageVisible = true
        this.activeSpriteUrl = this.picker.pick(event.mascot_state)
        this.emit()
        return
      }

      case 'token.delta': {
        this.clearDozingTimer()
        this.activeTurnId = event.turn_id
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
          role: event.role,
          content: event.content,
          client_msg_id: event.client_msg_id ?? null,
          created_at: event.created_at,
        })
        if (event.seq > this.latestSeq) {
          this.latestSeq = event.seq
        }
        if (event.role === 'assistant') {
          this.clearActiveTurnState()
          this.scheduleDozingTimer()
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
          this.stageVisible = false
        } else {
          this.mascotState = 'embarrassed'
          this.stageText = event.message
          this.stageVisible = true
          this.activeSpriteUrl = this.picker.pick('embarrassed')
        }
        this.scheduleDozingTimer()
        this.emit()
        return
      }

      case 'pong':
      case 'approval.request':
      case 'approval.resolved':
        return
    }
  }

  reset(): void {
    this.clearCompletedTimer()
    this.clearDozingTimer()
    this.messagesBySeq.clear()
    this.latestSeq = 0
    this.clearActiveTurnState()
    this.mascotState = 'greeting'
    this.stageText = 'Ready when you are.'
    this.stageVisible = true
    this.lastError = null
    this.activeSpriteUrl = this.picker.pick('greeting')
    this.emit()
  }

  private clearActiveTurnState(): void {
    this.activeTurnId = null
    this.streamingText = ''
    this.startedAt = null
    this.completedTriggeredForTurn = null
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
      this.stageVisible = false
      this.emit()
    }, COMPLETED_DISMISS_MS)
  }

  private scheduleDozingTimer(): void {
    if (this.activeTurnId !== null) {
      return
    }
    this.clearDozingTimer()
    this.dozingTimer = setTimeout(() => {
      this.dozingTimer = null
      if (this.activeTurnId !== null) {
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
