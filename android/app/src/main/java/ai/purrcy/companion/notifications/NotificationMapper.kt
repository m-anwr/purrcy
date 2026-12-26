package ai.purrcy.companion.notifications

import ai.purrcy.companion.wire.NotificationPayload

object NotificationChannels {
    const val CHANNEL_APPROVALS = "approvals"
    const val CHANNEL_REMINDERS = "reminders"
    const val CHANNEL_UPDATES = "updates"
    const val CHANNEL_SERVICE = "service"

    const val FOREGROUND_SERVICE_NOTIFICATION_ID = 1
    const val DEFAULT_REMINDER_SNOOZE_MINUTES = 15
}

sealed interface NotificationActionSpec {
    data class ReminderDone(val reminderId: String) : NotificationActionSpec
    data class ReminderSnooze(
        val reminderId: String,
        val minutes: Int = NotificationChannels.DEFAULT_REMINDER_SNOOZE_MINUTES,
    ) : NotificationActionSpec
}

data class MappedNotification(
    val channelId: String,
    val notificationId: Int,
    val tag: String,
    val title: String,
    val body: String,
    val highPriority: Boolean,
    val deepLinkRef: String?,
    val actions: List<NotificationActionSpec>,
)

/**
 * Pure-Kotlin mapping from Host Node `notification.deliver` payloads to Android
 * notification channels, stable IDs, deep-link refs, and inline actions.
 *
 * Approval Gates are strictly tap-to-open; only Reminder notifications carry inline
 * Done and Snooze actions.
 */
object NotificationMapper {

    fun map(payload: NotificationPayload): MappedNotification {
        val channelId = when (payload.source) {
            "approval" -> NotificationChannels.CHANNEL_APPROVALS
            "reminder" -> NotificationChannels.CHANNEL_REMINDERS
            else -> NotificationChannels.CHANNEL_UPDATES
        }

        val highPriority = payload.urgency == "urgent" || payload.source == "approval"
        val cleanRef = payload.ref?.trim()?.takeIf { it.isNotEmpty() }

        val actions: List<NotificationActionSpec> = if (payload.source == "reminder" && cleanRef != null) {
            listOf(
                NotificationActionSpec.ReminderDone(reminderId = cleanRef),
                NotificationActionSpec.ReminderSnooze(
                    reminderId = cleanRef,
                    minutes = NotificationChannels.DEFAULT_REMINDER_SNOOZE_MINUTES,
                ),
            )
        } else {
            emptyList()
        }

        return MappedNotification(
            channelId = channelId,
            notificationId = stableNotificationId(payload.tag),
            tag = payload.tag,
            title = payload.title,
            body = payload.body,
            highPriority = highPriority,
            deepLinkRef = cleanRef,
            actions = actions,
        )
    }

    fun stableNotificationId(tag: String): Int {
        // Reserve 1 for FOREGROUND_SERVICE_NOTIFICATION_ID; map tags into [1000, Int.MAX_VALUE].
        val positiveHash = tag.hashCode() and 0x7FFF_FFFF
        return 1_000 + (positiveHash % (Int.MAX_VALUE - 1_000))
    }
}
