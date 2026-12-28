package ai.purrcy.companion.alarm

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/**
 * Triggered by Android's `AlarmManager` exact alarm for synced Alarm Reminders
 * so the phone still rings locally even if disconnected from the Host Node overnight.
 */
class AlarmTriggerReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val label = intent.getStringExtra(AlarmRingerService.EXTRA_LABEL) ?: "Purrcy Alarm"
        val reminderId = intent.getStringExtra(AlarmRingerService.EXTRA_REMINDER_ID)
        AlarmRingerService.start(
            context = context,
            label = label,
            reminderId = reminderId,
            durationSeconds = AlarmRingerService.DEFAULT_DURATION_SECONDS,
        )
    }
}
