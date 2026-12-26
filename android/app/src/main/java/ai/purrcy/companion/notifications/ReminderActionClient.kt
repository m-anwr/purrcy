package ai.purrcy.companion.notifications

import ai.purrcy.companion.auth.AuthRepository
import ai.purrcy.companion.auth.AuthenticatedJsonClient
import ai.purrcy.companion.wire.PurrcyJson
import ai.purrcy.companion.wire.ReminderCompleteRequest
import ai.purrcy.companion.wire.ReminderSnoozeRequest
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import okhttp3.OkHttpClient
import java.net.URLEncoder

/**
 * Executes inline Reminder Done and Snooze actions directly against the Host Node REST API
 * using Kotlin's single-flight [AuthRepository].
 */
class ReminderActionClient(
    authRepository: AuthRepository,
    httpClient: OkHttpClient,
    ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
) {
    private val json = PurrcyJson.codec
    private val jsonClient = AuthenticatedJsonClient(
        authRepository = authRepository,
        httpClient = httpClient,
        ioDispatcher = ioDispatcher,
    )

    suspend fun completeReminder(reminderId: String): Boolean {
        val encodedId = encodePathSegment(reminderId)
        val body = json.encodeToString(
            ReminderCompleteRequest.serializer(),
            ReminderCompleteRequest(status = "done"),
        )
        return jsonClient.postJsonWithAuthRetry("/api/reminders/$encodedId/complete", body)
    }

    suspend fun snoozeReminder(
        reminderId: String,
        minutes: Int = NotificationChannels.DEFAULT_REMINDER_SNOOZE_MINUTES,
    ): Boolean {
        val encodedId = encodePathSegment(reminderId)
        val body = json.encodeToString(
            ReminderSnoozeRequest.serializer(),
            ReminderSnoozeRequest(minutes = minutes),
        )
        return jsonClient.postJsonWithAuthRetry("/api/reminders/$encodedId/snooze", body)
    }

    private fun encodePathSegment(segment: String): String {
        return URLEncoder.encode(segment, Charsets.UTF_8.name()).replace("+", "%20")
    }
}
