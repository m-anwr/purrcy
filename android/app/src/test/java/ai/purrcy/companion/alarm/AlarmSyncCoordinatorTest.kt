package ai.purrcy.companion.alarm

import ai.purrcy.companion.wire.AlarmSyncItem
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

private class FakeLocalAlarmScheduler : LocalAlarmScheduler {
    val scheduled = mutableMapOf<String, Long>()
    val cancelled = mutableListOf<String>()

    override fun schedule(item: AlarmSyncItem, triggerAtMs: Long) {
        scheduled[item.id] = triggerAtMs
    }

    override fun cancel(reminderId: String) {
        scheduled.remove(reminderId)
        cancelled.add(reminderId)
    }
}

class AlarmSyncCoordinatorTest {

    @Test
    fun `schedules future alarms and cancels removed ones`() {
        val scheduler = FakeLocalAlarmScheduler()
        val tracked = mutableSetOf("rem_old")
        val coordinator = AlarmSyncCoordinator(
            scheduler = scheduler,
            loadTrackedIds = { tracked.toSet() },
            saveTrackedIds = { ids ->
                tracked.clear()
                tracked.addAll(ids)
            },
        )

        val nowMs = 1_798_429_200_000L // 2026-12-28T03:40:00Z
        val futureItem = AlarmSyncItem(
            id = "rem_wake",
            title = "Wake up",
            notes = "Odai exam",
            effectiveAt = "2026-12-28T03:45:00+00:00",
            escalateEveryMinutes = 5,
            maxEscalationMinutes = 60,
        )

        coordinator.sync(listOf(futureItem), nowMs = nowMs)

        assertTrue("rem_old" in scheduler.cancelled)
        assertEquals(setOf("rem_wake"), tracked)
        assertEquals(1_798_429_500_000L, scheduler.scheduled["rem_wake"])
    }

    @Test
    fun `skips alarms already past their max escalation window`() {
        val scheduler = FakeLocalAlarmScheduler()
        val tracked = mutableSetOf("rem_expired")
        val coordinator = AlarmSyncCoordinator(
            scheduler = scheduler,
            loadTrackedIds = { tracked.toSet() },
            saveTrackedIds = { ids ->
                tracked.clear()
                tracked.addAll(ids)
            },
        )

        val nowMs = 1_798_435_200_000L // 2026-12-28T05:20:00Z
        val expiredItem = AlarmSyncItem(
            id = "rem_expired",
            title = "Old alarm",
            effectiveAt = "2026-12-28T03:45:00+00:00",
            escalateEveryMinutes = 5,
            maxEscalationMinutes = 60,
        )

        coordinator.sync(listOf(expiredItem), nowMs = nowMs)

        assertTrue(scheduler.scheduled.isEmpty())
        assertTrue("rem_expired" in scheduler.cancelled)
        assertTrue(tracked.isEmpty())
    }
}
