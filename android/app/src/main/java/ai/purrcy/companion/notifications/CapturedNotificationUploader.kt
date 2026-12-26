package ai.purrcy.companion.notifications

import ai.purrcy.companion.auth.AuthRepository
import ai.purrcy.companion.wire.CapturedNotificationIngestItem
import ai.purrcy.companion.wire.CapturedNotificationIngestRequest
import ai.purrcy.companion.wire.PurrcyJson
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody

/**
 * Flushes buffered [CapturedNotificationQueue] rows in batches to
 * `POST /api/device/notifications/ingest`, deleting only server-acknowledged rows.
 */
class CapturedNotificationUploader(
    private val queue: CapturedNotificationQueue,
    private val authRepository: AuthRepository,
    private val httpClient: OkHttpClient,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val batchSize: Int = CapturedNotificationQueue.DEFAULT_BATCH_SIZE,
) {
    private val json = PurrcyJson.codec
    private val flushMutex = Mutex()

    /**
     * Drain all queued notifications in batches until the queue is empty or an upload fails.
     * Returns the total number of acknowledged (deleted) rows.
     */
    suspend fun flush(): Int = flushMutex.withLock {
        var totalAcked = 0
        while (true) {
            val batch = queue.peekBatch(batchSize)
            if (batch.isEmpty()) break

            val payload = CapturedNotificationIngestRequest(
                notifications = batch.map { row ->
                    CapturedNotificationIngestItem(
                        packageName = row.packageName,
                        appLabel = row.appLabel,
                        title = row.title,
                        text = row.text,
                        postedAt = row.postedAt,
                        notificationKey = row.notificationKey,
                    )
                },
            )
            val body = json.encodeToString(
                CapturedNotificationIngestRequest.serializer(),
                payload,
            )
            if (!postWithAuthRetry(body)) {
                break
            }
            queue.acknowledge(batch.map { it.id })
            totalAcked += batch.size
        }
        totalAcked
    }

    private suspend fun postWithAuthRetry(jsonBody: String): Boolean {
        val creds = authRepository.loadCredentials() ?: return false
        val firstToken = authRepository.getValidAccessToken(forceRefresh = false) ?: return false

        val firstStatus = executePost(creds.hostUrl, firstToken, jsonBody)
        if (firstStatus in 200..299) {
            return true
        }
        if (firstStatus != 401) {
            return false
        }

        val refreshedToken = authRepository.getValidAccessToken(forceRefresh = true) ?: return false
        val latestHost = authRepository.loadCredentials()?.hostUrl ?: creds.hostUrl
        val retryStatus = executePost(latestHost, refreshedToken, jsonBody)
        return retryStatus in 200..299
    }

    private suspend fun executePost(
        hostUrl: String,
        accessToken: String,
        jsonBody: String,
    ): Int = withContext(ioDispatcher) {
        val request = Request.Builder()
            .url("${AuthRepository.normalizeHostUrl(hostUrl)}$INGEST_PATH")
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

    companion object {
        const val INGEST_PATH: String = "/api/device/notifications/ingest"
        private val JSON_MEDIA_TYPE = "application/json; charset=utf-8".toMediaType()
    }
}
