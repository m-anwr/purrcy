package ai.purrcy.companion.tools

import ai.purrcy.companion.alarm.AlarmRingerService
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

enum class DndMode(val wireValue: String, val interruptionFilter: Int) {
    OFF("off", NotificationManager.INTERRUPTION_FILTER_ALL),
    PRIORITY("priority", NotificationManager.INTERRUPTION_FILTER_PRIORITY),
    ALARMS("alarms", NotificationManager.INTERRUPTION_FILTER_ALARMS),
    NONE("none", NotificationManager.INTERRUPTION_FILTER_NONE);

    companion object {
        fun fromWire(value: String): DndMode? =
            entries.firstOrNull { it.wireValue.equals(value.trim(), ignoreCase = true) }

        fun fromInterruptionFilter(filter: Int?): String =
            entries.firstOrNull { it.interruptionFilter == filter }?.wireValue ?: "unknown"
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
    fun replyNotification(
        notificationKey: String,
        expectedPackageName: String,
        replyText: String,
    ): Result<Unit>
    fun ringAlarm(
        label: String?,
        durationSeconds: Int,
        sound: String?,
        reminderId: String?,
    ): Result<Unit>
    fun stopAlarm(reminderId: String?): Result<Unit>
}

class AndroidDeviceToolPlatform(
    context: Context,
    private val getNotificationAllowlist: () -> Set<String> = { emptySet() },
) : DeviceToolPlatform {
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
        val dndMode = DndMode.fromInterruptionFilter(nm?.currentInterruptionFilter)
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

    override fun dismissNotification(notificationKey: String): Result<Unit> =
        PurrcyNotificationListenerService.cancelNotificationByKey(notificationKey)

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
        return runCatching { nm.setInterruptionFilter(mode.interruptionFilter) }
    }

    override fun replyNotification(
        notificationKey: String,
        expectedPackageName: String,
        replyText: String,
    ): Result<Unit> {
        val allowlist = getNotificationAllowlist()
        if (expectedPackageName !in allowlist) {
            return Result.failure(
                IllegalStateException(
                    "package_not_allowlisted: Package '$expectedPackageName' is not in the Android notification allowlist.",
                ),
            )
        }
        return PurrcyNotificationListenerService.replyToNotification(
            context = appContext,
            notificationKey = notificationKey,
            expectedPackageName = expectedPackageName,
            replyText = replyText,
        )
    }

    override fun ringAlarm(
        label: String?,
        durationSeconds: Int,
        sound: String?,
        reminderId: String?,
    ): Result<Unit> = runCatching {
        AlarmRingerService.start(
            context = appContext,
            label = label,
            reminderId = reminderId,
            durationSeconds = durationSeconds,
            soundOverride = sound,
        )
    }

    override fun stopAlarm(reminderId: String?): Result<Unit> = runCatching {
        AlarmRingerService.stop(context = appContext, reminderId = reminderId)
    }
}
