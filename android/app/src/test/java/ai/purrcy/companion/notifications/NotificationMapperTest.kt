package ai.purrcy.companion.notifications

import ai.purrcy.companion.wire.NotificationPayload
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class NotificationMapperTest {

    private fun payload(
        source: String,
        title: String = "Title",
        body: String = "Body",
        tag: String = "tag:1",
        ref: String? = "ref_1",
        urgency: String = "normal",
        alertMode: String = "notification",
    ) = NotificationPayload(
        source = source,
        title = title,
        body = body,
        hostId = "host_1",
        tag = tag,
        dedupeKey = "$tag:dedupe",
        createdAt = "2026-12-26T10:00:00Z",
        ref = ref,
        urgency = urgency,
        alertMode = alertMode,
    )

    @Test
    fun `approval notification maps to approvals channel with high urgency and no inline actions`() {
        val spec = NotificationMapper.map(
            payload(source = "approval", tag = "approval:apr_7", ref = "apr_7", urgency = "urgent"),
        )

        assertEquals(NotificationChannels.CHANNEL_APPROVALS, spec.channelId)
        assertTrue(spec.highPriority)
        assertEquals("apr_7", spec.deepLinkRef)
        assertTrue("Approval Gates must remain tap-to-open only", spec.actions.isEmpty())
    }

    @Test
    fun `reminder notification with ref maps to reminders channel with Done and Snooze actions`() {
        val spec = NotificationMapper.map(
            payload(source = "reminder", tag = "reminder:rem_42", ref = "rem_42", urgency = "urgent"),
        )

        assertEquals(NotificationChannels.CHANNEL_REMINDERS, spec.channelId)
        assertTrue(spec.highPriority)
        assertEquals("rem_42", spec.deepLinkRef)
        assertEquals(
            listOf(
                NotificationActionSpec.ReminderDone(reminderId = "rem_42"),
                NotificationActionSpec.ReminderSnooze(reminderId = "rem_42", minutes = 15),
            ),
            spec.actions,
        )
    }

    @Test
    fun `reminder notification without ref omits inline actions`() {
        val spec = NotificationMapper.map(
            payload(source = "reminder", tag = "reminder:anon", ref = null, urgency = "normal"),
        )

        assertEquals(NotificationChannels.CHANNEL_REMINDERS, spec.channelId)
        assertTrue(spec.actions.isEmpty())
    }

    @Test
    fun `turn routine task_failure and test notifications map to updates channel without inline actions`() {
        for (src in listOf("turn", "task_failure", "routine", "test")) {
            val normal = NotificationMapper.map(payload(source = src, urgency = "normal"))
            assertEquals(NotificationChannels.CHANNEL_UPDATES, normal.channelId)
            assertEquals(false, normal.highPriority)
            assertTrue(normal.actions.isEmpty())

            val urgent = NotificationMapper.map(payload(source = src, urgency = "urgent"))
            assertEquals(NotificationChannels.CHANNEL_UPDATES, urgent.channelId)
            assertEquals(true, urgent.highPriority)
            assertTrue(urgent.actions.isEmpty())
        }
    }

    @Test
    fun `notificationId is deterministic per tag and never collides with foreground service ID`() {
        val a1 = NotificationMapper.map(payload(source = "turn", tag = "turn:10"))
        val a2 = NotificationMapper.map(payload(source = "turn", tag = "turn:10"))
        val b = NotificationMapper.map(payload(source = "turn", tag = "turn:11"))

        assertEquals(a1.notificationId, a2.notificationId)
        assertNotEquals(a1.notificationId, b.notificationId)
        assertNotEquals(NotificationChannels.FOREGROUND_SERVICE_NOTIFICATION_ID, a1.notificationId)
        assertNotEquals(NotificationChannels.FOREGROUND_SERVICE_NOTIFICATION_ID, b.notificationId)
    }

    @Test
    fun `alarm reminder notification omits one-tap Done action and offers 5m Snooze only`() {
        val spec = NotificationMapper.map(
            payload(
                source = "reminder",
                tag = "reminder:rem_alarm_1",
                ref = "rem_alarm_1",
                urgency = "urgent",
                alertMode = "alarm",
            ),
        )

        assertEquals(NotificationChannels.CHANNEL_REMINDERS, spec.channelId)
        assertTrue(spec.highPriority)
        assertTrue(spec.isAlarm)
        assertEquals(
            listOf(NotificationActionSpec.ReminderSnooze(reminderId = "rem_alarm_1", minutes = 5)),
            spec.actions,
        )
    }
}
