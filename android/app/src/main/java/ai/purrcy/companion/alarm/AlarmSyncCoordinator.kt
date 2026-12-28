package ai.purrcy.companion.alarm

import ai.purrcy.companion.wire.AlarmSyncItem
import java.time.Instant

/**
 * Narrow platform boundary for scheduling/cancelling local Android `AlarmManager`
 * exact alarms so Alarm Reminders still ring if the phone loses connectivity overnight.
 */
interface LocalAlarmScheduler {
    fun schedule(item: AlarmSyncItem, triggerAtMs: Long)
    fun cancel(reminderId: String)
}

/**
 * Pure-Kotlin reconciler between Host-synced [AlarmSyncItem] snapshots and
 * local Android exact alarms.
 */
class AlarmSyncCoordinator(
    private val scheduler: LocalAlarmScheduler,
    private val loadTrackedIds: () -> Set<String>,
    private val saveTrackedIds: (Set<String>) -> Unit,
) {
    fun sync(alarms: List<AlarmSyncItem>, nowMs: Long = System.currentTimeMillis()) {
        val previouslyTracked = loadTrackedIds()
        val nextTracked = mutableSetOf<String>()

        for (item in alarms) {
            val triggerAtMs = computeNextTriggerMs(item, nowMs) ?: continue
            scheduler.schedule(item, triggerAtMs)
            nextTracked.add(item.id)
        }

        for (staleId in previouslyTracked - nextTracked) {
            scheduler.cancel(staleId)
        }

        saveTrackedIds(nextTracked)
    }

    companion object {
        fun parseIsoEpochMs(iso: String): Long? = runCatching {
            Instant.parse(iso).toEpochMilli()
        }.getOrNull()

        /**
         * Returns the next local trigger timestamp for [item], or `null` if its
         * escalation window has already elapsed.
         */
        fun computeNextTriggerMs(item: AlarmSyncItem, nowMs: Long): Long? {
            val effectiveMs = parseIsoEpochMs(item.effectiveAt) ?: return null
            if (effectiveMs > nowMs) {
                return effectiveMs
            }
            val maxWindowMs = item.maxEscalationMinutes.coerceIn(5, 240) * 60_000L
            val windowEndMs = effectiveMs + maxWindowMs
            if (nowMs >= windowEndMs) {
                return null
            }
            val stepMs = item.escalateEveryMinutes.coerceIn(1, 60) * 60_000L
            val elapsedMs = nowMs - effectiveMs
            val nextStep = (elapsedMs / stepMs) + 1L
            val candidateMs = effectiveMs + nextStep * stepMs
            return if (candidateMs < windowEndMs) candidateMs else null
        }
    }
}
