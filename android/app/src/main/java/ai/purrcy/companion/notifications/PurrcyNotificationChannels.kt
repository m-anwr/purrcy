package ai.purrcy.companion.notifications

import ai.purrcy.companion.R
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context

object PurrcyNotificationChannels {

    fun ensureCreated(context: Context) {
        val manager = context.getSystemService(NotificationManager::class.java) ?: return

        val approvals = NotificationChannel(
            NotificationChannels.CHANNEL_APPROVALS,
            context.getString(R.string.notif_channel_approvals_name),
            NotificationManager.IMPORTANCE_HIGH,
        ).apply {
            description = context.getString(R.string.notif_channel_approvals_desc)
        }

        val reminders = NotificationChannel(
            NotificationChannels.CHANNEL_REMINDERS,
            context.getString(R.string.notif_channel_reminders_name),
            NotificationManager.IMPORTANCE_HIGH,
        ).apply {
            description = context.getString(R.string.notif_channel_reminders_desc)
        }

        val updates = NotificationChannel(
            NotificationChannels.CHANNEL_UPDATES,
            context.getString(R.string.notif_channel_updates_name),
            NotificationManager.IMPORTANCE_DEFAULT,
        ).apply {
            description = context.getString(R.string.notif_channel_updates_desc)
        }

        val service = NotificationChannel(
            NotificationChannels.CHANNEL_SERVICE,
            context.getString(R.string.notif_channel_service_name),
            NotificationManager.IMPORTANCE_LOW,
        ).apply {
            description = context.getString(R.string.notif_channel_service_desc)
            setShowBadge(false)
        }

        manager.createNotificationChannels(listOf(approvals, reminders, updates, service))
    }
}
