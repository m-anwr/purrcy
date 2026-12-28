package ai.purrcy.companion.notifications

import ai.purrcy.companion.PurrcyApplication
import ai.purrcy.companion.alarm.AlarmRingerService
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import androidx.core.app.NotificationManagerCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

/**
 * Handles inline Reminder Done and Snooze notification action buttons directly against the
 * Host Node REST API, then dismisses the notification.
 */
class ReminderActionReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        val action = intent.action ?: return
        val reminderId = intent.getStringExtra(EXTRA_REMINDER_ID)?.takeIf { it.isNotBlank() } ?: return
        val notificationTag = intent.getStringExtra(EXTRA_NOTIFICATION_TAG)
        val notificationId = intent.getIntExtra(EXTRA_NOTIFICATION_ID, -1)
        val snoozeMinutes = intent.getIntExtra(
            EXTRA_SNOOZE_MINUTES,
            NotificationChannels.DEFAULT_REMINDER_SNOOZE_MINUTES,
        )

        // Stop any locally ringing alarm immediately (even if network/WS is slow or offline).
        AlarmRingerService.stop(context.applicationContext, reminderId)

        val app = context.applicationContext as? PurrcyApplication ?: return
        val pendingResult = goAsync()
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        scope.launch {
            try {
                val succeeded = withTimeoutOrNull(ACTION_TIMEOUT_MS) {
                    when (action) {
                        ACTION_REMINDER_DONE -> app.reminderActionClient.completeReminder(reminderId)
                        ACTION_REMINDER_SNOOZE -> app.reminderActionClient.snoozeReminder(reminderId, snoozeMinutes)
                        else -> false
                    }
                } == true
                if (succeeded && notificationId > 0) {
                    val nm = NotificationManagerCompat.from(context.applicationContext)
                    if (notificationTag != null) {
                        nm.cancel(notificationTag, notificationId)
                    } else {
                        nm.cancel(notificationId)
                    }
                }
            } finally {
                pendingResult.finish()
                scope.cancel()
            }
        }
    }

    companion object {
        const val ACTION_REMINDER_DONE = "ai.purrcy.companion.action.REMINDER_DONE"
        const val ACTION_REMINDER_SNOOZE = "ai.purrcy.companion.action.REMINDER_SNOOZE"

        private const val ACTION_TIMEOUT_MS = 8_000L
        private const val EXTRA_REMINDER_ID = "extra_reminder_id"
        private const val EXTRA_SNOOZE_MINUTES = "extra_snooze_minutes"
        private const val EXTRA_NOTIFICATION_TAG = "extra_notification_tag"
        private const val EXTRA_NOTIFICATION_ID = "extra_notification_id"

        fun createDoneIntent(
            context: Context,
            reminderId: String,
            notificationTag: String,
            notificationId: Int,
        ): Intent = Intent(context, ReminderActionReceiver::class.java).apply {
            action = ACTION_REMINDER_DONE
            putExtra(EXTRA_REMINDER_ID, reminderId)
            putExtra(EXTRA_NOTIFICATION_TAG, notificationTag)
            putExtra(EXTRA_NOTIFICATION_ID, notificationId)
        }

        fun createSnoozeIntent(
            context: Context,
            reminderId: String,
            minutes: Int,
            notificationTag: String,
            notificationId: Int,
        ): Intent = Intent(context, ReminderActionReceiver::class.java).apply {
            action = ACTION_REMINDER_SNOOZE
            putExtra(EXTRA_REMINDER_ID, reminderId)
            putExtra(EXTRA_SNOOZE_MINUTES, minutes)
            putExtra(EXTRA_NOTIFICATION_TAG, notificationTag)
            putExtra(EXTRA_NOTIFICATION_ID, notificationId)
        }
    }
}
