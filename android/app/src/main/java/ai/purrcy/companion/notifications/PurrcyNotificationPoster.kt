package ai.purrcy.companion.notifications

import ai.purrcy.companion.MainActivity
import ai.purrcy.companion.R
import ai.purrcy.companion.service.DeviceConnectionStatus
import ai.purrcy.companion.wire.NotificationPayload
import android.Manifest
import android.annotation.SuppressLint
import android.app.Notification
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat

class PurrcyNotificationPoster(private val context: Context) {

    fun buildServiceNotification(status: DeviceConnectionStatus): Notification {
        val contentText = when (status) {
            DeviceConnectionStatus.CONNECTED ->
                context.getString(R.string.service_status_connected)
            DeviceConnectionStatus.CONNECTING ->
                context.getString(R.string.service_status_connecting)
            DeviceConnectionStatus.DISCONNECTED ->
                context.getString(R.string.service_status_reconnecting)
            DeviceConnectionStatus.PAUSED ->
                context.getString(R.string.service_status_paused)
        }

        val openAppIntent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        val contentPendingIntent = PendingIntent.getActivity(
            context,
            0,
            openAppIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        return NotificationCompat.Builder(context, NotificationChannels.CHANNEL_SERVICE)
            .setSmallIcon(R.drawable.ic_launcher_foreground)
            .setContentTitle(context.getString(R.string.app_name))
            .setContentText(contentText)
            .setOngoing(true)
            .setSilent(true)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setCategory(NotificationCompat.CATEGORY_SERVICE)
            .setContentIntent(contentPendingIntent)
            .build()
    }

    @SuppressLint("MissingPermission")
    fun post(payload: NotificationPayload) {
        if (!canPostNotifications()) return
        PurrcyNotificationChannels.ensureCreated(context)

        val mapped = NotificationMapper.map(payload)
        val openIntent = Intent(context, MainActivity::class.java).apply {
            action = MainActivity.ACTION_OPEN_NOTIFICATION_REF
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            if (mapped.deepLinkRef != null) {
                putExtra(MainActivity.EXTRA_DEEP_LINK_REF, mapped.deepLinkRef)
            }
        }
        val tapPendingIntent = PendingIntent.getActivity(
            context,
            mapped.notificationId,
            openIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        val builder = NotificationCompat.Builder(context, mapped.channelId)
            .setSmallIcon(R.drawable.ic_launcher_foreground)
            .setContentTitle(mapped.title)
            .setContentText(mapped.body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(mapped.body))
            .setAutoCancel(true)
            .setPriority(
                if (mapped.highPriority) {
                    NotificationCompat.PRIORITY_HIGH
                } else {
                    NotificationCompat.PRIORITY_DEFAULT
                },
            )
            .setContentIntent(tapPendingIntent)

        mapped.actions.forEachIndexed { index, actionSpec ->
            val requestCode = mapped.notificationId * 31 + index + 1
            when (actionSpec) {
                is NotificationActionSpec.ReminderDone -> {
                    val actionIntent = ReminderActionReceiver.createDoneIntent(
                        context = context,
                        reminderId = actionSpec.reminderId,
                        notificationTag = mapped.tag,
                        notificationId = mapped.notificationId,
                    )
                    val pending = PendingIntent.getBroadcast(
                        context,
                        requestCode,
                        actionIntent,
                        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
                    )
                    builder.addAction(
                        0,
                        context.getString(R.string.notif_action_done),
                        pending,
                    )
                }
                is NotificationActionSpec.ReminderSnooze -> {
                    val actionIntent = ReminderActionReceiver.createSnoozeIntent(
                        context = context,
                        reminderId = actionSpec.reminderId,
                        minutes = actionSpec.minutes,
                        notificationTag = mapped.tag,
                        notificationId = mapped.notificationId,
                    )
                    val pending = PendingIntent.getBroadcast(
                        context,
                        requestCode,
                        actionIntent,
                        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
                    )
                    builder.addAction(
                        0,
                        context.getString(R.string.notif_action_snooze),
                        pending,
                    )
                }
            }
        }

        NotificationManagerCompat.from(context).notify(
            mapped.tag,
            mapped.notificationId,
            builder.build(),
        )
    }

    private fun canPostNotifications(): Boolean {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            return ContextCompat.checkSelfPermission(
                context,
                Manifest.permission.POST_NOTIFICATIONS,
            ) == PackageManager.PERMISSION_GRANTED
        }
        return NotificationManagerCompat.from(context).areNotificationsEnabled()
    }
}
