package ai.purrcy.companion.tools

import ai.purrcy.companion.alarm.AlarmRingerService
import ai.purrcy.companion.settings.CompanionPreferences
import ai.purrcy.companion.wire.DeviceToolCallEvent
import ai.purrcy.companion.wire.DeviceToolResultEvent
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonObjectBuilder
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.longOrNull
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
                "android_read_calendar" -> handleReadCalendar(call.callId, call.arguments)
                "android_create_calendar_event" -> handleCreateCalendarEvent(call.callId, call.arguments)
                "android_update_calendar_event" -> handleUpdateCalendarEvent(call.callId, call.arguments)
                "android_read_contacts" -> handleReadContacts(call.callId, call.arguments)
                "android_read_sms" -> handleReadSms(call.callId, call.arguments)
                "android_send_sms" -> handleSendSms(call.callId, call.arguments)
                "android_read_call_log" -> handleReadCallLog(call.callId, call.arguments)
                "android_call_phone" -> handleCallPhone(call.callId, call.arguments)
                "android_get_location" -> handleGetLocation(call.callId)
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
            if (status.bluetoothEnabled != null) {
                put("bluetooth_enabled", status.bluetoothEnabled)
            }
            put("bluetooth_permission_granted", status.bluetoothPermissionGranted)
            put(
                "bluetooth_connected_devices",
                buildJsonArray {
                    status.bluetoothConnectedDevices.forEach { add(JsonPrimitive(it)) }
                },
            )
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

    private fun handleReadCalendar(callId: String, args: JsonObject): DeviceToolResultEvent {
        val startMs = args.longArg("start_ms")
            ?: return errorResult(callId, "Missing or invalid 'start_ms' integer.")
        val endMs = args.longArg("end_ms")
            ?: return errorResult(callId, "Missing or invalid 'end_ms' integer.")
        if (endMs <= startMs) {
            return errorResult(callId, "Invalid time range: 'end_ms' must be greater than 'start_ms'.")
        }
        val freeBusyOnly = args.boolArg("free_busy_only") ?: false
        val limit = (args.intArg("limit") ?: 50).coerceIn(1, 100)
        return platform.readCalendar(startMs, endMs, freeBusyOnly, limit).fold(
            onSuccess = { events ->
                val payload = buildJsonObject {
                    put("free_busy_only", freeBusyOnly)
                    put("count", events.size)
                    put(
                        "events",
                        buildJsonArray {
                            for (ev in events) {
                                add(
                                    buildJsonObject {
                                        put("event_id", ev.eventId)
                                        put("calendar_id", ev.calendarId)
                                        put("start_ms", ev.startMs)
                                        put("end_ms", ev.endMs)
                                        put("all_day", ev.allDay)
                                        put("is_external", ev.isExternal)
                                        if (!freeBusyOnly) {
                                            if (ev.title != null) put("title", ev.title)
                                            if (ev.description != null) put("description", ev.description)
                                            if (ev.location != null) put("location", ev.location)
                                            if (ev.organizer != null) put("organizer", ev.organizer)
                                        }
                                    },
                                )
                            }
                        },
                    )
                }
                DeviceToolResultEvent(callId = callId, ok = true, result = payload)
            },
            onFailure = { err -> errorResult(callId, err.message ?: "Failed to read calendar.") },
        )
    }

    private fun handleCreateCalendarEvent(callId: String, args: JsonObject): DeviceToolResultEvent {
        val title = args.stringArg("title")?.trim().orEmpty()
        if (title.isEmpty()) {
            return errorResult(callId, "Missing required 'title' argument.")
        }
        val startMs = args.longArg("start_ms")
            ?: return errorResult(callId, "Missing or invalid 'start_ms' integer.")
        val endMs = args.longArg("end_ms")
            ?: return errorResult(callId, "Missing or invalid 'end_ms' integer.")
        if (endMs <= startMs) {
            return errorResult(callId, "Invalid time range: 'end_ms' must be greater than 'start_ms'.")
        }
        val description = args.stringArg("description")?.trim()?.takeIf { it.isNotEmpty() }
        val location = args.stringArg("location")?.trim()?.takeIf { it.isNotEmpty() }
        val allDay = args.boolArg("all_day") ?: false
        val calendarId = args.longArg("calendar_id")
        return platform.createCalendarEvent(
            title = title,
            startMs = startMs,
            endMs = endMs,
            description = description,
            location = location,
            allDay = allDay,
            calendarId = calendarId,
        ).fold(
            onSuccess = { res ->
                DeviceToolResultEvent(
                    callId = callId,
                    ok = true,
                    result = buildJsonObject {
                        put("created", true)
                        put("event_id", res.eventId)
                        if (res.calendarId != null) put("calendar_id", res.calendarId)
                    },
                )
            },
            onFailure = { err ->
                errorResult(callId, err.message ?: "Failed to create calendar event.")
            },
        )
    }

    private fun handleUpdateCalendarEvent(callId: String, args: JsonObject): DeviceToolResultEvent {
        val eventId = args.longArg("event_id")
            ?: return errorResult(callId, "Missing or invalid 'event_id' integer.")
        val title = args.stringArg("title")?.trim()?.takeIf { it.isNotEmpty() }
        val startMs = args.longArg("start_ms")
        val endMs = args.longArg("end_ms")
        if (startMs != null && endMs != null && endMs <= startMs) {
            return errorResult(callId, "Invalid time range: 'end_ms' must be greater than 'start_ms'.")
        }
        val description = args.stringArg("description")?.trim()
        val location = args.stringArg("location")?.trim()
        val allDay = args.boolArg("all_day")
        return platform.updateCalendarEvent(
            eventId = eventId,
            title = title,
            startMs = startMs,
            endMs = endMs,
            description = description,
            location = location,
            allDay = allDay,
        ).fold(
            onSuccess = { res ->
                DeviceToolResultEvent(
                    callId = callId,
                    ok = true,
                    result = buildJsonObject {
                        put("updated", true)
                        put("event_id", res.eventId)
                    },
                )
            },
            onFailure = { err ->
                errorResult(callId, err.message ?: "Failed to update calendar event.")
            },
        )
    }

    private fun handleReadContacts(callId: String, args: JsonObject): DeviceToolResultEvent {
        val query = args.stringArg("query")?.trim().orEmpty()
        if (query.isEmpty()) {
            return errorResult(callId, "Missing required 'query' argument.")
        }
        val limit = (args.intArg("limit") ?: 15).coerceIn(1, 50)
        return platform.readContacts(query, limit).fold(
            onSuccess = { contacts ->
                val payload = buildJsonObject {
                    put("count", contacts.size)
                    put(
                        "contacts",
                        buildJsonArray {
                            for (c in contacts) {
                                add(
                                    buildJsonObject {
                                        put("contact_id", c.contactId)
                                        put("display_name", c.displayName)
                                        put("starred", c.starred)
                                        put(
                                            "phones",
                                            buildJsonArray { c.phones.forEach { add(JsonPrimitive(it)) } },
                                        )
                                        put(
                                            "emails",
                                            buildJsonArray { c.emails.forEach { add(JsonPrimitive(it)) } },
                                        )
                                    },
                                )
                            }
                        },
                    )
                }
                DeviceToolResultEvent(callId = callId, ok = true, result = payload)
            },
            onFailure = { err -> errorResult(callId, err.message ?: "Failed to read contacts.") },
        )
    }

    private fun handleReadSms(callId: String, args: JsonObject): DeviceToolResultEvent {
        val sender = args.stringArg("sender")?.trim()?.takeIf { it.isNotEmpty() }
        val query = args.stringArg("query")?.trim()?.takeIf { it.isNotEmpty() }
        val limit = (args.intArg("limit") ?: 15).coerceIn(1, 50)
        return platform.readSms(sender, query, limit).fold(
            onSuccess = { items ->
                val payload = buildJsonObject {
                    put("count", items.size)
                    put(
                        "messages",
                        buildJsonArray {
                            for (msg in items) {
                                add(
                                    buildJsonObject {
                                        put("message_id", msg.messageId)
                                        put("address", msg.address)
                                        put("body", msg.body)
                                        put("date_ms", msg.dateMs)
                                        put("direction", msg.direction)
                                    },
                                )
                            }
                        },
                    )
                }
                DeviceToolResultEvent(callId = callId, ok = true, result = payload)
            },
            onFailure = { err -> errorResult(callId, err.message ?: "Failed to read SMS.") },
        )
    }

    private fun handleSendSms(callId: String, args: JsonObject): DeviceToolResultEvent {
        val phoneNumber = args.stringArg("phone_number")?.trim().orEmpty()
        if (phoneNumber.isEmpty()) {
            return errorResult(callId, "Missing required 'phone_number' argument.")
        }
        val message = args.stringArg("message")?.trim().orEmpty()
        if (message.isEmpty()) {
            return errorResult(callId, "Missing required 'message' argument.")
        }
        if (message.length > MAX_REPLY_TEXT_CHARS) {
            return errorResult(
                callId,
                "Invalid 'message': must be at most $MAX_REPLY_TEXT_CHARS characters.",
            )
        }
        return platform.sendSms(phoneNumber, message).toToolResult(callId, "Failed to send SMS.") {
            put("sent", true)
            put("phone_number", phoneNumber)
        }
    }

    private fun handleReadCallLog(callId: String, args: JsonObject): DeviceToolResultEvent {
        val missedOnly = args.boolArg("missed_only") ?: false
        val limit = (args.intArg("limit") ?: 20).coerceIn(1, 50)
        return platform.readCallLog(missedOnly, limit).fold(
            onSuccess = { calls ->
                val payload = buildJsonObject {
                    put("count", calls.size)
                    put(
                        "calls",
                        buildJsonArray {
                            for (c in calls) {
                                add(
                                    buildJsonObject {
                                        put("call_id", c.callId)
                                        put("number", c.number)
                                        if (c.cachedName != null) put("cached_name", c.cachedName)
                                        put("call_type", c.callType)
                                        put("date_ms", c.dateMs)
                                        put("duration_seconds", c.durationSeconds)
                                    },
                                )
                            }
                        },
                    )
                }
                DeviceToolResultEvent(callId = callId, ok = true, result = payload)
            },
            onFailure = { err -> errorResult(callId, err.message ?: "Failed to read call log.") },
        )
    }

    private fun handleCallPhone(callId: String, args: JsonObject): DeviceToolResultEvent {
        val phoneNumber = args.stringArg("phone_number")?.trim().orEmpty()
        if (phoneNumber.isEmpty()) {
            return errorResult(callId, "Missing required 'phone_number' argument.")
        }
        return platform.callPhone(phoneNumber).toToolResult(callId, "Failed to place phone call.") {
            put("calling", true)
            put("phone_number", phoneNumber)
        }
    }

    private fun handleGetLocation(callId: String): DeviceToolResultEvent {
        return platform.getLocation().fold(
            onSuccess = { fix ->
                DeviceToolResultEvent(
                    callId = callId,
                    ok = true,
                    result = buildJsonObject {
                        put("latitude", fix.latitude)
                        put("longitude", fix.longitude)
                        put("accuracy_meters", fix.accuracyMeters)
                        put("timestamp_ms", fix.timestampMs)
                    },
                )
            },
            onFailure = { err -> errorResult(callId, err.message ?: "Failed to get location.") },
        )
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

    private fun JsonObject.longArg(key: String): Long? {
        val prim = this[key] as? JsonPrimitive ?: return null
        if (prim.isString) return null
        return prim.longOrNull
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
