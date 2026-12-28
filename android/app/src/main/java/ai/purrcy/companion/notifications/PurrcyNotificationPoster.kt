package ai.purrcy.companion.notifications

import ai.purrcy.companion.MainActivity
import ai.purrcy.companion.R
import ai.purrcy.companion.service.DeviceConnectionStatus
import ai.purrcy.companion.service.PurrcyDeviceService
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

    fun buildServiceNotification(
        status: DeviceConnectionStatus,
        showBubbleRestoreAction: Boolean = false,
    ): Notification {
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

        val builder = NotificationCompat.Builder(context, NotificationChannels.CHANNEL_SERVICE)
            .setSmallIcon(R.drawable.ic_stat_purrcy)
            .setContentTitle(context.getString(R.string.app_name))
            .setContentText(contentText)
            .setOngoing(true)
            .setSilent(true)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setCategory(NotificationCompat.CATEGORY_SERVICE)
            .setContentIntent(contentPendingIntent)

        if (showBubbleRestoreAction) {
            val showBubbleIntent = Intent(context, PurrcyDeviceService::class.java).apply {
                action = PurrcyDeviceService.ACTION_SHOW_FLOATING_BUBBLE
            }
            val showBubblePendingIntent = PendingIntent.getForegroundService(
                context,
                1,
                showBubbleIntent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )
            builder.addAction(
                0,
                context.getString(R.string.notif_action_show_bubble),
                showBubblePendingIntent,
            )
        }

        return builder.build()
    }

    @SuppressLint("MissingPermission")
    fun post(payload: NotificationPayload) {
        if (!hasNotificationPermission(context)) return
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
            .setSmallIcon(R.drawable.ic_stat_purrcy)
            .setContentTitle(mapped.title)
            .setContentText(mapped.body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(mapped.body))
            .setAutoCancel(!mapped.isAlarm)
            .setOngoing(mapped.isAlarm)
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
            val (actionIntent, label) = when (actionSpec) {
                is NotificationActionSpec.ReminderDone -> ReminderActionReceiver.createDoneIntent(
                    context = context,
                    reminderId = actionSpec.reminderId,
                    notificationTag = mapped.tag,
                    notificationId = mapped.notificationId,
                ) to context.getString(R.string.notif_action_done)
                is NotificationActionSpec.ReminderSnooze -> ReminderActionReceiver.createSnoozeIntent(
                    context = context,
                    reminderId = actionSpec.reminderId,
                    minutes = actionSpec.minutes,
                    notificationTag = mapped.tag,
                    notificationId = mapped.notificationId,
                ) to context.getString(R.string.notif_action_snooze)
            }
            val pending = PendingIntent.getBroadcast(
                context,
                requestCode,
                actionIntent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )
            builder.addAction(0, label, pending)
        }

        NotificationManagerCompat.from(context).notify(
            mapped.tag,
            mapped.notificationId,
            builder.build(),
        )
    }

    companion object {
        fun hasNotificationPermission(context: Context): Boolean {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                return ContextCompat.checkSelfPermission(
                    context,
                    Manifest.permission.POST_NOTIFICATIONS,
                ) == PackageManager.PERMISSION_GRANTED
            }
            return NotificationManagerCompat.from(context).areNotificationsEnabled()
        }
    }
}
