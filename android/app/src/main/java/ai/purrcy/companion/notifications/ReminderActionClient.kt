package ai.purrcy.companion.notifications

import ai.purrcy.companion.auth.AuthRepository
import ai.purrcy.companion.wire.PurrcyJson
import ai.purrcy.companion.wire.ReminderCompleteRequest
import ai.purrcy.companion.wire.ReminderSnoozeRequest
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.net.URLEncoder

/**
 * Executes inline Reminder Done and Snooze actions directly against the Host Node REST API
 * using Kotlin's single-flight [AuthRepository].
 */
class ReminderActionClient(
    private val authRepository: AuthRepository,
    private val httpClient: OkHttpClient,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
) {
    private val json = PurrcyJson.codec

    suspend fun completeReminder(reminderId: String): Boolean {
        val encodedId = encodePathSegment(reminderId)
        val body = json.encodeToString(
            ReminderCompleteRequest.serializer(),
            ReminderCompleteRequest(status = "done"),
        )
        return postWithAuthRetry("/api/reminders/$encodedId/complete", body)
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
        return postWithAuthRetry("/api/reminders/$encodedId/snooze", body)
    }

    private suspend fun postWithAuthRetry(path: String, jsonBody: String): Boolean {
        val creds = authRepository.loadCredentials() ?: return false
        val firstToken = authRepository.getValidAccessToken(forceRefresh = false) ?: return false

        val firstStatus = executePost(creds.hostUrl, path, firstToken, jsonBody)
        if (firstStatus in 200..299) {
            return true
        }
        if (firstStatus != 401) {
            return false
        }

        val refreshedToken = authRepository.getValidAccessToken(forceRefresh = true) ?: return false
        val latestHost = authRepository.loadCredentials()?.hostUrl ?: creds.hostUrl
        val retryStatus = executePost(latestHost, path, refreshedToken, jsonBody)
        return retryStatus in 200..299
    }

    private suspend fun executePost(
        hostUrl: String,
        path: String,
        accessToken: String,
        jsonBody: String,
    ): Int = withContext(ioDispatcher) {
        val request = Request.Builder()
            .url("${AuthRepository.normalizeHostUrl(hostUrl)}$path")
            .header("Accept", "application/json")
            .header("Authorization", "Bearer $accessToken")
            .post(jsonBody.toRequestBody(JSON_MEDIA_TYPE))
            .build()
        try {
            httpClient.newCall(request).execute().use { response -> response.code }
        } catch (_: Exception) {
            0
        }
    }

    private fun encodePathSegment(segment: String): String {
        return URLEncoder.encode(segment, Charsets.UTF_8.name()).replace("+", "%20")
    }

    companion object {
        private val JSON_MEDIA_TYPE = "application/json; charset=utf-8".toMediaType()
    }
}
