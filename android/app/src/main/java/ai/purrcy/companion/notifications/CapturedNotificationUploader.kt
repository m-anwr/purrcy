package ai.purrcy.companion.notifications

import ai.purrcy.companion.auth.AuthRepository
import ai.purrcy.companion.auth.AuthenticatedJsonClient
import ai.purrcy.companion.wire.CapturedNotificationIngestItem
import ai.purrcy.companion.wire.CapturedNotificationIngestRequest
import ai.purrcy.companion.wire.PurrcyJson
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import okhttp3.OkHttpClient

/**
 * Flushes buffered [CapturedNotificationQueue] rows in batches to
 * `POST /api/device/notifications/ingest`, deleting only server-acknowledged rows.
 */
class CapturedNotificationUploader(
    private val queue: CapturedNotificationQueue,
    authRepository: AuthRepository,
    httpClient: OkHttpClient,
    ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val batchSize: Int = CapturedNotificationQueue.DEFAULT_BATCH_SIZE,
) {
    private val json = PurrcyJson.codec
    private val jsonClient = AuthenticatedJsonClient(
        authRepository = authRepository,
        httpClient = httpClient,
        ioDispatcher = ioDispatcher,
    )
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
                        canReply = row.canReply,
                    )
                },
            )
            val body = json.encodeToString(
                CapturedNotificationIngestRequest.serializer(),
                payload,
            )
            if (!jsonClient.postJsonWithAuthRetry(INGEST_PATH, body)) {
                break
            }
            queue.acknowledge(batch.map { it.id })
            totalAcked += batch.size
        }
        totalAcked
    }

    companion object {
        const val INGEST_PATH: String = "/api/device/notifications/ingest"
    }
}
