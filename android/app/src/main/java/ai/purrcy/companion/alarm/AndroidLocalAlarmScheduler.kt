package ai.purrcy.companion.alarm

import ai.purrcy.companion.wire.AlarmSyncItem
import android.app.AlarmManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.Build

/**
 * Android `AlarmManager` adapter implementing [LocalAlarmScheduler].
 */
class AndroidLocalAlarmScheduler(context: Context) : LocalAlarmScheduler {
    private val appContext = context.applicationContext

    override fun schedule(item: AlarmSyncItem, triggerAtMs: Long) {
        val alarmManager = appContext.getSystemService(AlarmManager::class.java) ?: return
        val pending = buildPendingIntent(item.id, item.title)

        val canExact = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            alarmManager.canScheduleExactAlarms()
        } else {
            true
        }
        runCatching {
            if (canExact) {
                alarmManager.setExactAndAllowWhileIdle(
                    AlarmManager.RTC_WAKEUP,
                    triggerAtMs,
                    pending,
                )
            } else {
                alarmManager.setAndAllowWhileIdle(
                    AlarmManager.RTC_WAKEUP,
                    triggerAtMs,
                    pending,
                )
            }
        }
    }

    override fun cancel(reminderId: String) {
        val alarmManager = appContext.getSystemService(AlarmManager::class.java) ?: return
        val pending = buildPendingIntent(reminderId, label = null)
        runCatching { alarmManager.cancel(pending) }
    }

    private fun buildPendingIntent(reminderId: String, label: String?): PendingIntent {
        val intent = Intent(appContext, AlarmTriggerReceiver::class.java).apply {
            action = "ai.purrcy.companion.action.ALARM_TRIGGER.$reminderId"
            putExtra(AlarmRingerService.EXTRA_REMINDER_ID, reminderId)
            if (!label.isNullOrBlank()) {
                putExtra(AlarmRingerService.EXTRA_LABEL, label)
            }
        }
        val requestCode = 50_000 + ((reminderId.hashCode() and 0x7FFF_FFFF) % 50_000)
        return PendingIntent.getBroadcast(
            appContext,
            requestCode,
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
    }
}
