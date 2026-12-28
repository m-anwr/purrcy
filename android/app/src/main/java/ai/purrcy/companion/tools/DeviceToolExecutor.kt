package ai.purrcy.companion.tools

import ai.purrcy.companion.alarm.AlarmRingerService
import ai.purrcy.companion.settings.CompanionPreferences
import ai.purrcy.companion.wire.DeviceToolCallEvent
import ai.purrcy.companion.wire.DeviceToolResultEvent
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonObjectBuilder
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.put
import java.net.URI

/**
 * Executes v1 allowlisted Android Device Tools on-device, enforcing local per-tool
 * kill-switches and strict argument validation before invoking [DeviceToolPlatform].
 */
class DeviceToolExecutor(
    private val platform: DeviceToolPlatform,
    private val isToolEnabled: (String) -> Boolean,
) {
    fun execute(call: DeviceToolCallEvent): DeviceToolResultEvent {
        val toolName = call.toolName.trim()
        if (toolName !in CompanionPreferences.DEFAULT_DEVICE_TOOLS) {
            return errorResult(call.callId, "Unknown or unsupported Device Tool: '$toolName'.")
        }
        if (!isToolEnabled(toolName)) {
            return errorResult(
                call.callId,
                "Device Tool '$toolName' is locally disabled on this Android device.",
            )
        }

        return try {
            when (toolName) {
                "android_device_status" -> handleDeviceStatus(call.callId)
                "android_dismiss_notification" -> handleDismissNotification(call.callId, call.arguments)
                "android_reply_notification" -> handleReplyNotification(call.callId, call.arguments)
                "android_open_url" -> handleOpenUrl(call.callId, call.arguments)
                "android_share_text" -> handleShareText(call.callId, call.arguments)
                "android_set_alarm" -> handleSetAlarm(call.callId, call.arguments)
                "android_set_timer" -> handleSetTimer(call.callId, call.arguments)
                "android_set_dnd" -> handleSetDnd(call.callId, call.arguments)
                "android_ring_alarm" -> handleRingAlarm(call.callId, call.arguments)
                "android_stop_alarm" -> handleStopAlarm(call.callId, call.arguments)
                else -> errorResult(call.callId, "Unknown or unsupported Device Tool: '$toolName'.")
            }
        } catch (e: Exception) {
            errorResult(call.callId, e.message ?: "Device Tool '$toolName' failed.")
        }
    }

    private fun handleDeviceStatus(callId: String): DeviceToolResultEvent {
        val status = platform.getDeviceStatus()
        val payload = buildJsonObject {
            if (status.batteryPercent != null) {
                put("battery_percent", status.batteryPercent)
            }
            put("charging", status.charging)
            put("network_connected", status.networkConnected)
            put("network_transport", status.networkTransport)
            put("network_metered", status.networkMetered)
            put("ringer_mode", status.ringerMode)
            put("dnd_mode", status.dndMode)
            put("dnd_policy_access_granted", status.dndPolicyAccessGranted)
        }
        return DeviceToolResultEvent(callId = callId, ok = true, result = payload)
    }

    private fun handleDismissNotification(callId: String, args: JsonObject): DeviceToolResultEvent {
        val key = args.stringArg("notification_key")?.trim().orEmpty()
        if (key.isEmpty()) {
            return errorResult(callId, "Missing required 'notification_key' argument.")
        }
        return platform.dismissNotification(key).toToolResult(callId, "Failed to dismiss notification.") {
            put("dismissed", true)
            put("notification_key", key)
        }
    }

    private fun handleReplyNotification(callId: String, args: JsonObject): DeviceToolResultEvent {
        val key = args.stringArg("notification_key")?.trim().orEmpty()
        if (key.isEmpty()) {
            return errorResult(callId, "Missing required 'notification_key' argument.")
        }
        val expectedPkg = args.stringArg("expected_package_name")?.trim().orEmpty()
        if (expectedPkg.isEmpty()) {
            return errorResult(callId, "Missing required 'expected_package_name' argument.")
        }
        val replyText = args.stringArg("reply_text")?.trim().orEmpty()
        if (replyText.isEmpty()) {
            return errorResult(callId, "Missing required 'reply_text' argument.")
        }
        if (replyText.length > MAX_REPLY_TEXT_CHARS) {
            return errorResult(
                callId,
                "Invalid 'reply_text': must be at most $MAX_REPLY_TEXT_CHARS characters.",
            )
        }
        return platform.replyNotification(key, expectedPkg, replyText)
            .toToolResult(callId, "Failed to reply to notification.") {
                put("sent", true)
                put("notification_key", key)
                put("package_name", expectedPkg)
            }
    }

    private fun handleOpenUrl(callId: String, args: JsonObject): DeviceToolResultEvent {
        val rawUrl = args.stringArg("url")?.trim().orEmpty()
        if (rawUrl.isEmpty()) {
            return errorResult(callId, "Missing required 'url' argument.")
        }
        val parsed = runCatching { URI(rawUrl) }.getOrNull()
        val scheme = parsed?.scheme?.lowercase()
        val host = parsed?.host
        if (scheme !in setOf("http", "https") || host.isNullOrBlank()) {
            return errorResult(
                callId,
                "Invalid URL: only http:// and https:// URLs with a valid host are allowed.",
            )
        }
        return platform.openUrl(rawUrl).toToolResult(callId, "Failed to open URL on Android.") {
            put("opened", true)
            put("url", rawUrl)
        }
    }

    private fun handleShareText(callId: String, args: JsonObject): DeviceToolResultEvent {
        val text = args.stringArg("text")?.trim().orEmpty()
        if (text.isEmpty()) {
            return errorResult(callId, "Missing required 'text' argument.")
        }
        val title = args.stringArg("title")?.trim()?.takeIf { it.isNotEmpty() }
        return platform.shareText(text, title).toToolResult(callId, "Failed to open share sheet.") {
            put("shared", true)
        }
    }

    private fun handleSetAlarm(callId: String, args: JsonObject): DeviceToolResultEvent {
        val hour = args.intArg("hour")
            ?: return errorResult(callId, "Missing or invalid 'hour' integer (0-23).")
        val minute = args.intArg("minute")
            ?: return errorResult(callId, "Missing or invalid 'minute' integer (0-59).")
        if (hour !in 0..23) {
            return errorResult(callId, "Invalid 'hour': must be between 0 and 23.")
        }
        if (minute !in 0..59) {
            return errorResult(callId, "Invalid 'minute': must be between 0 and 59.")
        }
        val message = args.stringArg("message")?.trim()?.takeIf { it.isNotEmpty() }
        val skipUi = args.boolArg("skip_ui") ?: true
        return platform.setAlarm(hour, minute, message, skipUi).toToolResult(callId, "Failed to set alarm.") {
            put("scheduled", true)
            put("hour", hour)
            put("minute", minute)
            if (message != null) put("message", message)
        }
    }

    private fun handleSetTimer(callId: String, args: JsonObject): DeviceToolResultEvent {
        val lengthSeconds = args.intArg("length_seconds")
            ?: return errorResult(callId, "Missing or invalid 'length_seconds' integer (1-86400).")
        if (lengthSeconds !in 1..86400) {
            return errorResult(callId, "Invalid 'length_seconds': must be between 1 and 86400.")
        }
        val message = args.stringArg("message")?.trim()?.takeIf { it.isNotEmpty() }
        val skipUi = args.boolArg("skip_ui") ?: true
        return platform.setTimer(lengthSeconds, message, skipUi).toToolResult(callId, "Failed to start timer.") {
            put("started", true)
            put("length_seconds", lengthSeconds)
            if (message != null) put("message", message)
        }
    }

    private fun handleSetDnd(callId: String, args: JsonObject): DeviceToolResultEvent {
        val rawMode = args.stringArg("mode")?.trim().orEmpty()
        val mode = DndMode.fromWire(rawMode)
            ?: return errorResult(
                callId,
                "Invalid 'mode': must be one of off, priority, alarms, none.",
            )
        return platform.setDnd(mode).toToolResult(callId, "Failed to set Do Not Disturb mode.") {
            put("mode", mode.wireValue)
        }
    }

    private fun handleRingAlarm(callId: String, args: JsonObject): DeviceToolResultEvent {
        val label = args.stringArg("label")?.trim()?.takeIf { it.isNotEmpty() }
        val duration = args.intArg("duration_seconds") ?: AlarmRingerService.DEFAULT_DURATION_SECONDS
        if (duration !in AlarmRingerService.MIN_DURATION_SECONDS..AlarmRingerService.MAX_DURATION_SECONDS) {
            return errorResult(
                callId,
                "Invalid 'duration_seconds': must be between ${AlarmRingerService.MIN_DURATION_SECONDS} and ${AlarmRingerService.MAX_DURATION_SECONDS}.",
            )
        }
        val rawSound = args.stringArg("sound")?.trim()?.lowercase()
        val sound = when (rawSound) {
            null, "", "default" -> null
            CompanionPreferences.ALARM_SOUND_MEOW, CompanionPreferences.ALARM_SOUND_SYSTEM -> rawSound
            else -> return errorResult(
                callId,
                "Invalid 'sound': must be one of default, meow, system.",
            )
        }
        val reminderId = args.stringArg("reminder_id")?.trim()?.takeIf { it.isNotEmpty() }
        return platform.ringAlarm(
            label = label,
            durationSeconds = duration,
            sound = sound,
            reminderId = reminderId,
        ).toToolResult(callId, "Failed to ring alarm.") {
            put("ringing", true)
            put("duration_seconds", duration)
            if (label != null) put("label", label)
            if (sound != null) put("sound", sound)
            if (reminderId != null) put("reminder_id", reminderId)
        }
    }

    private fun handleStopAlarm(callId: String, args: JsonObject): DeviceToolResultEvent {
        val reminderId = args.stringArg("reminder_id")?.trim()?.takeIf { it.isNotEmpty() }
        return platform.stopAlarm(reminderId).toToolResult(callId, "Failed to stop alarm.") {
            put("stopped", true)
            if (reminderId != null) put("reminder_id", reminderId)
        }
    }

    private fun Result<Unit>.toToolResult(
        callId: String,
        fallbackError: String,
        buildPayload: JsonObjectBuilder.() -> Unit,
    ): DeviceToolResultEvent = fold(
        onSuccess = {
            DeviceToolResultEvent(
                callId = callId,
                ok = true,
                result = buildJsonObject(buildPayload),
            )
        },
        onFailure = { err ->
            errorResult(callId, err.message ?: fallbackError)
        },
    )

    private fun errorResult(callId: String, message: String): DeviceToolResultEvent =
        DeviceToolResultEvent(callId = callId, ok = false, error = message)

    private fun JsonObject.stringArg(key: String): String? {
        val prim = this[key] as? JsonPrimitive ?: return null
        return if (prim.isString) prim.content else null
    }

    private fun JsonObject.intArg(key: String): Int? {
        val prim = this[key] as? JsonPrimitive ?: return null
        if (prim.isString) return null
        return prim.intOrNull
    }

    private fun JsonObject.boolArg(key: String): Boolean? {
        val prim = this[key] as? JsonPrimitive ?: return null
        if (prim.isString) return null
        return prim.booleanOrNull
    }

    companion object {
        const val MAX_REPLY_TEXT_CHARS: Int = 2000
    }
}
