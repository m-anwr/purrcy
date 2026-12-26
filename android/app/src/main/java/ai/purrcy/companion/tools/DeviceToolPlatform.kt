package ai.purrcy.companion.tools

import ai.purrcy.companion.notifications.PurrcyNotificationListenerService
import android.app.NotificationManager
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.media.AudioManager
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.Uri
import android.os.BatteryManager
import android.provider.AlarmClock

enum class DndMode(val wireValue: String) {
    OFF("off"),
    PRIORITY("priority"),
    ALARMS("alarms"),
    NONE("none");

    companion object {
        fun fromWire(value: String): DndMode? =
            entries.firstOrNull { it.wireValue.equals(value.trim(), ignoreCase = true) }
    }
}

data class DeviceStatusSnapshot(
    val batteryPercent: Int?,
    val charging: Boolean,
    val networkConnected: Boolean,
    val networkTransport: String,
    val networkMetered: Boolean,
    val ringerMode: String,
    val dndMode: String,
    val dndPolicyAccessGranted: Boolean,
)

/**
 * Narrow platform boundary separating pure-Kotlin Device Tool validation/dispatch
 * from Android system services and intents.
 */
interface DeviceToolPlatform {
    fun getDeviceStatus(): DeviceStatusSnapshot
    fun dismissNotification(notificationKey: String): Result<Unit>
    fun openUrl(url: String): Result<Unit>
    fun shareText(text: String, title: String?): Result<Unit>
    fun setAlarm(hour: Int, minute: Int, message: String?, skipUi: Boolean): Result<Unit>
    fun setTimer(lengthSeconds: Int, message: String?, skipUi: Boolean): Result<Unit>
    fun setDnd(mode: DndMode): Result<Unit>
}

class AndroidDeviceToolPlatform(context: Context) : DeviceToolPlatform {
    private val appContext = context.applicationContext

    override fun getDeviceStatus(): DeviceStatusSnapshot {
        val batteryManager = appContext.getSystemService(BatteryManager::class.java)
        val stickyBattery = appContext.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        val capacityProp = batteryManager?.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)
            ?.takeIf { it in 0..100 }
        val stickyPercent = stickyBattery?.let { intent ->
            val level = intent.getIntExtra(BatteryManager.EXTRA_LEVEL, -1)
            val scale = intent.getIntExtra(BatteryManager.EXTRA_SCALE, -1)
            if (level >= 0 && scale > 0) ((level * 100) / scale).coerceIn(0, 100) else null
        }
        val batteryPercent = capacityProp ?: stickyPercent
        val batteryStatus = stickyBattery?.getIntExtra(BatteryManager.EXTRA_STATUS, -1) ?: -1
        val charging = batteryManager?.isCharging == true ||
            batteryStatus == BatteryManager.BATTERY_STATUS_CHARGING ||
            batteryStatus == BatteryManager.BATTERY_STATUS_FULL

        val cm = appContext.getSystemService(ConnectivityManager::class.java)
        val activeNetwork = cm?.activeNetwork
        val caps = activeNetwork?.let { cm.getNetworkCapabilities(it) }
        val networkConnected = caps != null &&
            caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
        val networkTransport = when {
            caps == null -> "none"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) -> "wifi"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) -> "cellular"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) -> "ethernet"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN) -> "vpn"
            else -> "other"
        }
        val networkMetered = cm?.isActiveNetworkMetered ?: false

        val audioManager = appContext.getSystemService(AudioManager::class.java)
        val ringerMode = when (audioManager?.ringerMode) {
            AudioManager.RINGER_MODE_NORMAL -> "normal"
            AudioManager.RINGER_MODE_VIBRATE -> "vibrate"
            AudioManager.RINGER_MODE_SILENT -> "silent"
            else -> "unknown"
        }

        val nm = appContext.getSystemService(NotificationManager::class.java)
        val dndMode = when (nm?.currentInterruptionFilter) {
            NotificationManager.INTERRUPTION_FILTER_ALL -> DndMode.OFF.wireValue
            NotificationManager.INTERRUPTION_FILTER_PRIORITY -> DndMode.PRIORITY.wireValue
            NotificationManager.INTERRUPTION_FILTER_ALARMS -> DndMode.ALARMS.wireValue
            NotificationManager.INTERRUPTION_FILTER_NONE -> DndMode.NONE.wireValue
            else -> "unknown"
        }
        val dndPolicyAccessGranted = nm?.isNotificationPolicyAccessGranted ?: false

        return DeviceStatusSnapshot(
            batteryPercent = batteryPercent,
            charging = charging,
            networkConnected = networkConnected,
            networkTransport = networkTransport,
            networkMetered = networkMetered,
            ringerMode = ringerMode,
            dndMode = dndMode,
            dndPolicyAccessGranted = dndPolicyAccessGranted,
        )
    }

    override fun dismissNotification(notificationKey: String): Result<Unit> {
        val cancelled = PurrcyNotificationListenerService.cancelNotificationByKey(notificationKey)
        return if (cancelled) {
            Result.success(Unit)
        } else {
            Result.failure(
                IllegalStateException(
                    "Notification Access is not active on this Android device; cannot dismiss notification.",
                ),
            )
        }
    }

    override fun openUrl(url: String): Result<Unit> = runCatching {
        val intent = Intent(Intent.ACTION_VIEW, Uri.parse(url)).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        appContext.startActivity(intent)
    }

    override fun shareText(text: String, title: String?): Result<Unit> = runCatching {
        val sendIntent = Intent(Intent.ACTION_SEND).apply {
            type = "text/plain"
            putExtra(Intent.EXTRA_TEXT, text)
            if (!title.isNullOrBlank()) {
                putExtra(Intent.EXTRA_SUBJECT, title)
            }
        }
        val chooser = Intent.createChooser(sendIntent, title?.takeIf { it.isNotBlank() }).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        appContext.startActivity(chooser)
    }

    override fun setAlarm(
        hour: Int,
        minute: Int,
        message: String?,
        skipUi: Boolean,
    ): Result<Unit> = runCatching {
        val intent = Intent(AlarmClock.ACTION_SET_ALARM).apply {
            putExtra(AlarmClock.EXTRA_HOUR, hour)
            putExtra(AlarmClock.EXTRA_MINUTES, minute)
            putExtra(AlarmClock.EXTRA_SKIP_UI, skipUi)
            if (!message.isNullOrBlank()) {
                putExtra(AlarmClock.EXTRA_MESSAGE, message)
            }
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        appContext.startActivity(intent)
    }

    override fun setTimer(
        lengthSeconds: Int,
        message: String?,
        skipUi: Boolean,
    ): Result<Unit> = runCatching {
        val intent = Intent(AlarmClock.ACTION_SET_TIMER).apply {
            putExtra(AlarmClock.EXTRA_LENGTH, lengthSeconds)
            putExtra(AlarmClock.EXTRA_SKIP_UI, skipUi)
            if (!message.isNullOrBlank()) {
                putExtra(AlarmClock.EXTRA_MESSAGE, message)
            }
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        appContext.startActivity(intent)
    }

    override fun setDnd(mode: DndMode): Result<Unit> {
        val nm = appContext.getSystemService(NotificationManager::class.java)
            ?: return Result.failure(IllegalStateException("NotificationManager unavailable."))
        if (!nm.isNotificationPolicyAccessGranted) {
            return Result.failure(
                IllegalStateException(
                    "Do Not Disturb access is not granted for Purrcy on this Android device.",
                ),
            )
        }
        val filter = when (mode) {
            DndMode.OFF -> NotificationManager.INTERRUPTION_FILTER_ALL
            DndMode.PRIORITY -> NotificationManager.INTERRUPTION_FILTER_PRIORITY
            DndMode.ALARMS -> NotificationManager.INTERRUPTION_FILTER_ALARMS
            DndMode.NONE -> NotificationManager.INTERRUPTION_FILTER_NONE
        }
        return runCatching { nm.setInterruptionFilter(filter) }
    }
}
