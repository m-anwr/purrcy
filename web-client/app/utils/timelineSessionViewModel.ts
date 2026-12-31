/**
 * Headless, framework-agnostic view-model derivation for the live Timeline session.
 *
 * Concentrates Floating Status Stage synthesis, Companion Mode / Chat Mode
 * connection badges, composer readiness, and Notification deep-link parsing in
 * one pure in-process module directly testable in Vitest.
 */

import type {
  BackgroundTaskSnapshot,
  MascotState,
  PendingApprovalSnapshot,
} from '../types/generated/types.gen'
import type { WsConnectionStatus } from './realtimeSession'
import { MASCOT_POOLS } from './mascot'

export type ConnectionBadgeColor = 'error' | 'warning' | 'success'

export interface ConnectionStatusView {
  color: ConnectionBadgeColor
  label: string
  isDisconnected: boolean
  disconnectStageText: string
}

export interface ComposerReadinessInput {
  paired: boolean
  blockedByMissingProvider: boolean
  activeTurnId: string | null
  connectionStatus: WsConnectionStatus
  draft: string
  readyAttachmentCount: number
  imagesUploading: boolean
  attachedCount: number
  maxAttachments: number
}

export interface ComposerReadinessView {
  placeholder: string
  canSend: boolean
  canAttach: boolean
}

export interface EffectiveStageInput {
  paired: boolean
  isOffline: boolean
  connectionStatus: WsConnectionStatus
  showMissingProviderStage: boolean
  composerBlockedByMissingProvider: boolean
  stageVisible: boolean
  mascotState: MascotState
  stageText: string
  activeSpriteUrl: string
  retryAvailable: boolean
  pendingApprovals: PendingApprovalSnapshot[]
  activeBackgroundTasks: BackgroundTaskSnapshot[]
}

export interface EffectiveStageView {
  visible: boolean
  mascotState: MascotState
  stageText: string
  spriteUrl: string
  retryAvailable: boolean
  actionLabel: string
  pendingApprovals: PendingApprovalSnapshot[]
  activeBackgroundTasks: BackgroundTaskSnapshot[]
}

export type ParsedNotificationRef =
  | { kind: 'reminder', id: string }
  | { kind: 'background_task', id: string }
  | { kind: 'timeline_seq', seq: number }
  | { kind: 'none' }

export function deriveConnectionStatus(
  paired: boolean,
  isOffline: boolean,
  connectionStatus: WsConnectionStatus,
): ConnectionStatusView {
  const isDisconnected = paired && (
    isOffline
    || connectionStatus === 'disconnected'
    || connectionStatus === 'reconnecting'
  )

  let color: ConnectionBadgeColor = 'error'
  if (!paired) {
    color = 'error'
  }
  else if (isOffline || connectionStatus === 'connecting' || connectionStatus === 'reconnecting') {
    color = 'warning'
  }
  else if (connectionStatus === 'connected') {
    color = 'success'
  }

  let label = 'Disconnected'
  if (!paired) {
    label = 'Not paired'
  }
  else if (isOffline) {
    label = 'Offline'
  }
  else if (connectionStatus === 'connected') {
    label = 'Connected'
  }
  else if (connectionStatus === 'reconnecting') {
    label = 'Reconnecting…'
  }
  else if (connectionStatus === 'connecting') {
    label = 'Connecting…'
  }

  let disconnectStageText = 'Disconnected from Host Node.'
  if (isOffline) {
    disconnectStageText = 'You are offline. Unsent drafts are saved locally.'
  }
  else if (connectionStatus === 'reconnecting') {
    disconnectStageText = 'Host Node unreachable — reconnecting automatically…'
  }

  return { color, label, isDisconnected, disconnectStageText }
}

export function deriveComposerReadiness(input: ComposerReadinessInput): ComposerReadinessView {
  let placeholder = 'Message Purrcy…'
  if (!input.paired) {
    placeholder = 'Pair this device to send a prompt…'
  }
  else if (input.blockedByMissingProvider) {
    placeholder = 'Configure an LLM provider in Settings to start chatting…'
  }
  else if (input.activeTurnId) {
    placeholder = 'Purrcy is working on your Turn…'
  }
  else if (input.connectionStatus !== 'connected') {
    placeholder = 'Draft saved locally while offline…'
  }

  const canSend = input.paired
    && !input.blockedByMissingProvider
    && input.connectionStatus === 'connected'
    && !input.activeTurnId
    && (input.draft.trim().length > 0 || input.readyAttachmentCount > 0)
    && !input.imagesUploading

  const canAttach = input.paired
    && !input.activeTurnId
    && input.attachedCount < input.maxAttachments

  return { placeholder, canSend, canAttach }
}

export function deriveEffectiveStageState(input: EffectiveStageInput): EffectiveStageView {
  const conn = deriveConnectionStatus(input.paired, input.isOffline, input.connectionStatus)
  const showDisconnectOverlay = conn.isDisconnected && !input.retryAvailable

  let visible = input.stageVisible
  if (!input.paired) {
    visible = false
  }
  else if (conn.isDisconnected || input.showMissingProviderStage) {
    visible = true
  }
  else if (input.composerBlockedByMissingProvider) {
    visible = false
  }

  const mascotState: MascotState = showDisconnectOverlay
    ? 'embarrassed'
    : input.showMissingProviderStage
      ? 'alert'
      : input.mascotState

  const stageText = showDisconnectOverlay
    ? conn.disconnectStageText
    : input.showMissingProviderStage
      ? 'Add an LLM provider in Settings to start chatting.'
      : input.stageText

  const spriteUrl = showDisconnectOverlay
    ? (MASCOT_POOLS.embarrassed[0] ?? input.activeSpriteUrl)
    : input.showMissingProviderStage
      ? (MASCOT_POOLS.alert[0] ?? input.activeSpriteUrl)
      : input.activeSpriteUrl

  const suppressInteractive = conn.isDisconnected || input.showMissingProviderStage

  return {
    visible,
    mascotState,
    stageText,
    spriteUrl,
    retryAvailable: input.retryAvailable || conn.isDisconnected,
    actionLabel: !conn.isDisconnected && input.showMissingProviderStage ? 'Configure provider' : '',
    pendingApprovals: suppressInteractive ? [] : input.pendingApprovals,
    activeBackgroundTasks: suppressInteractive ? [] : input.activeBackgroundTasks,
  }
}

export function parseNotificationRef(rawRef: string | null | undefined): ParsedNotificationRef {
  const trimmed = (rawRef ?? '').trim()
  if (!trimmed) {
    return { kind: 'none' }
  }
  if (trimmed.startsWith('rem_')) {
    return { kind: 'reminder', id: trimmed }
  }
  if (trimmed.startsWith('bg_')) {
    return { kind: 'background_task', id: trimmed }
  }
  if (/^\d+$/.test(trimmed)) {
    const seq = Number.parseInt(trimmed, 10)
    if (Number.isFinite(seq) && seq > 0) {
      return { kind: 'timeline_seq', seq }
    }
  }
  return { kind: 'none' }
}
