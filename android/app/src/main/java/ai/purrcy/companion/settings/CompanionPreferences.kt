package ai.purrcy.companion.settings

import ai.purrcy.companion.overlay.BubbleHorizontalEdge
import ai.purrcy.companion.overlay.BubbleRestingPosition
import android.content.Context
import android.content.SharedPreferences

/**
 * Local Device Settings for the Android Companion app (ADR-0019, ADR-0022):
 * background sync toggle, Floating Bubble toggle + resting position, default-deny captured
 * notification app allowlist, and per-tool switches.
 */
class CompanionPreferences(context: Context) {

    private val prefs: SharedPreferences =
        context.applicationContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    var backgroundSyncEnabled: Boolean
        get() = prefs.getBoolean(KEY_BACKGROUND_SYNC, true)
        set(value) {
            prefs.edit().putBoolean(KEY_BACKGROUND_SYNC, value).apply()
        }

    var floatingBubbleEnabled: Boolean
        get() = prefs.getBoolean(KEY_FLOATING_BUBBLE, false)
        set(value) {
            prefs.edit().putBoolean(KEY_FLOATING_BUBBLE, value).apply()
        }

    var alarmSoundMode: String
        get() = prefs.getString(KEY_ALARM_SOUND_MODE, ALARM_SOUND_MEOW) ?: ALARM_SOUND_MEOW
        set(value) {
            val normalized = if (value == ALARM_SOUND_SYSTEM) ALARM_SOUND_SYSTEM else ALARM_SOUND_MEOW
            prefs.edit().putString(KEY_ALARM_SOUND_MODE, normalized).apply()
        }

    fun getSyncedAlarmIds(): Set<String> =
        prefs.getStringSet(KEY_SYNCED_ALARM_IDS, emptySet()).orEmpty().toSet()

    fun setSyncedAlarmIds(ids: Set<String>) {
        prefs.edit().putStringSet(KEY_SYNCED_ALARM_IDS, ids.toSet()).apply()
    }

    fun getFloatingBubblePosition(): BubbleRestingPosition {
        val edgeName = prefs.getString(KEY_FLOATING_BUBBLE_EDGE, BubbleHorizontalEdge.RIGHT.name)
        val edge = runCatching { BubbleHorizontalEdge.valueOf(edgeName.orEmpty()) }
            .getOrDefault(BubbleHorizontalEdge.RIGHT)
        val yFraction = prefs.getFloat(KEY_FLOATING_BUBBLE_Y_FRACTION, 0.25f).coerceIn(0f, 1f)
        return BubbleRestingPosition(edge = edge, yFraction = yFraction)
    }

    fun setFloatingBubblePosition(position: BubbleRestingPosition) {
        prefs.edit()
            .putString(KEY_FLOATING_BUBBLE_EDGE, position.edge.name)
            .putFloat(KEY_FLOATING_BUBBLE_Y_FRACTION, position.yFraction.coerceIn(0f, 1f))
            .apply()
    }

    fun getNotificationAllowlist(): List<String> {
        return prefs.getStringSet(KEY_NOTIFICATION_ALLOWLIST, emptySet())
            .orEmpty()
            .filter { it.isNotBlank() }
            .sorted()
    }

    fun setNotificationAllowlist(packages: List<String>): List<String> {
        val cleaned = packages.map { it.trim() }.filter { it.isNotEmpty() }.toSet()
        prefs.edit().putStringSet(KEY_NOTIFICATION_ALLOWLIST, cleaned).apply()
        return cleaned.sorted()
    }

    fun getDeviceToolSwitches(): Map<String, Boolean> {
        return DEFAULT_DEVICE_TOOLS.associateWith { tool ->
            val defaultValue = tool !in OPT_IN_DEVICE_TOOLS
            prefs.getBoolean("$KEY_TOOL_PREFIX$tool", defaultValue)
        }
    }

    fun setDeviceToolSwitch(toolName: String, enabled: Boolean): Map<String, Boolean> {
        if (toolName in DEFAULT_DEVICE_TOOLS) {
            prefs.edit().putBoolean("$KEY_TOOL_PREFIX$toolName", enabled).apply()
        }
        return getDeviceToolSwitches()
    }

    companion object {
        private const val PREFS_NAME = "purrcy_companion_settings"
        private const val KEY_BACKGROUND_SYNC = "background_sync_enabled"
        private const val KEY_FLOATING_BUBBLE = "floating_bubble_enabled"
        private const val KEY_FLOATING_BUBBLE_EDGE = "floating_bubble_edge"
        private const val KEY_FLOATING_BUBBLE_Y_FRACTION = "floating_bubble_y_fraction"
        private const val KEY_NOTIFICATION_ALLOWLIST = "notification_allowlist"
        private const val KEY_TOOL_PREFIX = "device_tool_"
        private const val KEY_ALARM_SOUND_MODE = "alarm_sound_mode"
        private const val KEY_SYNCED_ALARM_IDS = "synced_alarm_ids"

        const val ALARM_SOUND_MEOW = "meow"
        const val ALARM_SOUND_SYSTEM = "system"

        val OPT_IN_DEVICE_TOOLS: Set<String> = setOf(
            "android_reply_notification",
            "android_create_calendar_event",
            "android_update_calendar_event",
            "android_send_sms",
            "android_call_phone",
        )

        val DEFAULT_DEVICE_TOOLS: List<String> = listOf(
            "android_device_status",
            "android_dismiss_notification",
            "android_reply_notification",
            "android_open_url",
            "android_share_text",
            "android_set_alarm",
            "android_set_timer",
            "android_set_dnd",
            "android_ring_alarm",
            "android_stop_alarm",
            "android_read_calendar",
            "android_create_calendar_event",
            "android_update_calendar_event",
            "android_read_contacts",
            "android_read_sms",
            "android_send_sms",
            "android_read_call_log",
            "android_call_phone",
            "android_get_location",
        )
    }
}
