package ai.purrcy.companion.settings

import android.content.Context
import android.content.SharedPreferences

/**
 * Local Device Settings for the Android Companion app (ADR-0019):
 * background sync toggle, default-deny captured notification app allowlist, and per-tool switches.
 */
class CompanionPreferences(context: Context) {

    private val prefs: SharedPreferences =
        context.applicationContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    var backgroundSyncEnabled: Boolean
        get() = prefs.getBoolean(KEY_BACKGROUND_SYNC, true)
        set(value) {
            prefs.edit().putBoolean(KEY_BACKGROUND_SYNC, value).apply()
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
        private const val KEY_NOTIFICATION_ALLOWLIST = "notification_allowlist"
        private const val KEY_TOOL_PREFIX = "device_tool_"

        val OPT_IN_DEVICE_TOOLS: Set<String> = setOf(
            "android_reply_notification",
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
        )
    }
}
