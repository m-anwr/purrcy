package ai.purrcy.companion.wire

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject

/**
 * Shared JSON configuration for Host Node wire contracts (`/shared/openapi.json` and
 * `/shared/ws-events.schema.json`).
 */
object PurrcyJson {
    val codec: Json = Json {
        ignoreUnknownKeys = true
        encodeDefaults = true
        explicitNulls = false
    }
}

@Serializable
data class PairRequest(
    val code: String,
    @SerialName("device_name") val deviceName: String,
    val platform: String = "android",
)

@Serializable
data class RefreshRequest(
    @SerialName("refresh_token") val refreshToken: String,
)

@Serializable
data class TokenResponse(
    @SerialName("device_id") val deviceId: String,
    @SerialName("device_name") val deviceName: String,
    @SerialName("access_token") val accessToken: String,
    @SerialName("refresh_token") val refreshToken: String,
    @SerialName("token_type") val tokenType: String = "Bearer",
    @SerialName("expires_in") val expiresIn: Long,
)

@Serializable
data class PairedDeviceInfo(
    @SerialName("device_id") val deviceId: String,
    @SerialName("device_name") val deviceName: String,
    val platform: String = "web",
    @SerialName("created_at") val createdAt: String,
    @SerialName("last_seen_at") val lastSeenAt: String,
    @SerialName("revoked_at") val revokedAt: String? = null,
)

@Serializable
data class AuthHelloEvent(
    val type: String = "auth.hello",
    val token: String,
    @SerialName("client_role") val clientRole: String = "device_service",
    val capabilities: List<String> = emptyList(),
)

@Serializable
data class PingEvent(
    val type: String = "ping",
    val ts: Long,
)

@Serializable
data class PongEvent(
    val type: String = "pong",
    val ts: Long,
)

@Serializable
data class NotificationPayload(
    val source: String,
    val title: String,
    val body: String,
    @SerialName("host_id") val hostId: String,
    val tag: String,
    @SerialName("dedupe_key") val dedupeKey: String,
    @SerialName("created_at") val createdAt: String,
    val ref: String? = null,
    val urgency: String = "normal",
    @SerialName("alert_mode") val alertMode: String = "notification",
    @SerialName("ttl_seconds") val ttlSeconds: Int = 86400,
) {
    val isAlarmReminder: Boolean
        get() = source == "reminder" && alertMode == "alarm"
}

@Serializable
data class NotificationDeliverEvent(
    val type: String = "notification.deliver",
    val notification: NotificationPayload,
)

@Serializable
data class AlarmSyncItem(
    val id: String,
    val title: String,
    val notes: String = "",
    @SerialName("effective_at") val effectiveAt: String,
    @SerialName("escalate_every_minutes") val escalateEveryMinutes: Int = 5,
    @SerialName("max_escalation_minutes") val maxEscalationMinutes: Int = 60,
)

@Serializable
data class ReminderAlarmSyncEvent(
    val type: String = "reminder.alarm_sync",
    val alarms: List<AlarmSyncItem> = emptyList(),
)

@Serializable
data class ReminderAlarmStopEvent(
    val type: String = "reminder.alarm_stop",
    @SerialName("reminder_id") val reminderId: String? = null,
)

@Serializable
data class ReminderCompleteRequest(
    val status: String = "done",
)

@Serializable
data class ReminderSnoozeRequest(
    val minutes: Int? = null,
    val until: String? = null,
)

@Serializable
data class CapturedNotificationIngestItem(
    @SerialName("package_name") val packageName: String,
    @SerialName("app_label") val appLabel: String = "",
    val title: String = "",
    val text: String = "",
    @SerialName("posted_at") val postedAt: String,
    @SerialName("notification_key") val notificationKey: String,
    @SerialName("can_reply") val canReply: Boolean = false,
)

@Serializable
data class CapturedNotificationIngestRequest(
    val notifications: List<CapturedNotificationIngestItem> = emptyList(),
)

@Serializable
data class CapturedNotificationIngestResponse(
    val accepted: Int,
    val deduplicated: Int,
    val pruned: Int,
)

@Serializable
data class DeviceToolCallEvent(
    val type: String = "device_tool.call",
    @SerialName("call_id") val callId: String,
    @SerialName("tool_name") val toolName: String,
    val arguments: JsonObject = JsonObject(emptyMap()),
)

@Serializable
data class DeviceToolResultEvent(
    val type: String = "device_tool.result",
    @SerialName("call_id") val callId: String,
    val ok: Boolean,
    val result: JsonObject? = null,
    val error: String? = null,
)
