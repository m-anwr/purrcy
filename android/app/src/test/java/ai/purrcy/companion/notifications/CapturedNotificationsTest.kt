package ai.purrcy.companion.notifications

import ai.purrcy.companion.auth.AuthRepository
import ai.purrcy.companion.auth.SecureStore
import ai.purrcy.companion.wire.CapturedNotificationIngestRequest
import ai.purrcy.companion.wire.PurrcyJson
import kotlinx.coroutines.test.runTest
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.concurrent.atomic.AtomicLong

class CapturedNotificationsTest {

    private class FakeCapturedNotificationDao : CapturedNotificationDao {
        private val nextId = AtomicLong(1L)
        private val rows = mutableListOf<CapturedNotificationEntity>()

        override suspend fun insert(entity: CapturedNotificationEntity): Long {
            val duplicate = rows.any {
                it.notificationKey == entity.notificationKey && it.postedAt == entity.postedAt
            }
            if (duplicate) return -1L
            val id = nextId.getAndIncrement()
            rows.add(entity.copy(id = id))
            return id
        }

        override suspend fun deleteOlderThan(cutoffMillis: Long): Int {
            val before = rows.size
            rows.removeAll { it.capturedAtMillis < cutoffMillis }
            return before - rows.size
        }

        override suspend fun trimToMaxItems(maxItems: Int): Int {
            if (rows.size <= maxItems) return 0
            val keepIds = rows
                .sortedWith(
                    compareByDescending<CapturedNotificationEntity> { it.postedAtMillis }
                        .thenByDescending { it.id },
                )
                .take(maxItems)
                .map { it.id }
                .toSet()
            val before = rows.size
            rows.removeAll { it.id !in keepIds }
            return before - rows.size
        }

        override suspend fun peekBatch(limit: Int): List<CapturedNotificationEntity> {
            return rows
                .sortedWith(
                    compareBy<CapturedNotificationEntity> { it.postedAtMillis }
                        .thenBy { it.id },
                )
                .take(limit)
        }

        override suspend fun deleteByIds(ids: List<Long>): Int {
            val idSet = ids.toSet()
            val before = rows.size
            rows.removeAll { it.id in idSet }
            return before - rows.size
        }

        override suspend fun count(): Int = rows.size
    }

    @Test
    fun filterSkipsNonAllowlistedOngoingAndOwnPackageAndMergesInboxTextLines() {
        val base = RawCapturedNotification(
            packageName = "com.whatsapp",
            appLabel = "WhatsApp",
            title = "Alice",
            text = "Hello",
            bigText = "",
            postedAtMillis = 1_735_200_000_000L,
            notificationKey = "0|com.whatsapp|1|null|1001",
            isOngoing = false,
        )

        // Default-deny: empty allowlist skips everything
        assertNull(
            CapturedNotificationFilter.filterAndNormalize(
                raw = base,
                allowlist = emptySet(),
                ownPackageName = "ai.purrcy.companion",
            ),
        )

        // Non-allowlisted app is skipped
        assertNull(
            CapturedNotificationFilter.filterAndNormalize(
                raw = base,
                allowlist = setOf("com.slack"),
                ownPackageName = "ai.purrcy.companion",
            ),
        )

        // Own package is skipped even if listed in allowlist
        assertNull(
            CapturedNotificationFilter.filterAndNormalize(
                raw = base.copy(packageName = "ai.purrcy.companion"),
                allowlist = setOf("ai.purrcy.companion", "com.whatsapp"),
                ownPackageName = "ai.purrcy.companion",
            ),
        )

        // Ongoing notification is skipped
        assertNull(
            CapturedNotificationFilter.filterAndNormalize(
                raw = base.copy(isOngoing = true),
                allowlist = setOf("com.whatsapp"),
                ownPackageName = "ai.purrcy.companion",
            ),
        )

        // WhatsApp InboxStyle notification with textLines is captured with all lines
        val inboxAccepted = CapturedNotificationFilter.filterAndNormalize(
            raw = base.copy(
                text = "Bob: See you at 5",
                textLines = listOf("Alice: Hey", "Bob: See you at 5"),
            ),
            allowlist = setOf("com.whatsapp"),
            ownPackageName = "ai.purrcy.companion",
        )
        assertNotNull(inboxAccepted)
        assertEquals("Alice: Hey\nBob: See you at 5", inboxAccepted!!.text)

        // Allowlisted non-ongoing notification passes
        val accepted = CapturedNotificationFilter.filterAndNormalize(
            raw = base,
            allowlist = setOf("com.whatsapp"),
            ownPackageName = "ai.purrcy.companion",
        )
        assertNotNull(accepted)
        assertEquals("com.whatsapp", accepted!!.packageName)
        assertEquals("WhatsApp", accepted.appLabel)
        assertEquals("Alice", accepted.title)
        assertEquals("Hello", accepted.text)
    }

    @Test
    fun filterMergesBigTextAndTruncatesUtf8To2KbWithoutSplittingCodepoints() {
        val longEmoji = "😀".repeat(700) // 2800 UTF-8 bytes (> 2048)
        val raw = RawCapturedNotification(
            packageName = "com.whatsapp",
            appLabel = "WhatsApp",
            title = "Bob",
            text = "Short preview",
            bigText = longEmoji,
            postedAtMillis = 1_735_200_000_000L,
            notificationKey = "k-1",
            isOngoing = false,
        )

        val accepted = CapturedNotificationFilter.filterAndNormalize(
            raw = raw,
            allowlist = setOf("com.whatsapp"),
            ownPackageName = "ai.purrcy.companion",
        )
        assertNotNull(accepted)
        val bytes = accepted!!.text.toByteArray(Charsets.UTF_8)
        assertTrue("Expected <= 2048 bytes, got ${bytes.size}", bytes.size <= 2048)
        assertTrue(accepted.text.startsWith("Short preview\n😀"))
        // Round-tripping UTF-8 must not introduce replacement characters
        assertEquals(accepted.text, String(bytes, Charsets.UTF_8))
    }

    @Test
    fun queueEnforces200ItemCap24hTtlAndAcknowledgeOnlyDelete() = runTest {
        var nowMillis = 1_735_200_000_000L
        val dao = FakeCapturedNotificationDao()
        val queue = CapturedNotificationQueue(dao = dao, clock = { nowMillis })

        // Enqueue 215 items; cap must keep the newest 200 (indices 15..214)
        for (i in 0 until 215) {
            queue.enqueue(
                FilteredCapturedNotification(
                    packageName = "com.whatsapp",
                    appLabel = "WhatsApp",
                    title = "Msg $i",
                    text = "Body $i",
                    postedAt = "2026-12-26T10:00:%02dZ".format(i % 60),
                    postedAtMillis = nowMillis + i * 1000L,
                    notificationKey = "k-$i",
                ),
            )
        }
        assertEquals(200, queue.size())

        val firstBatch = queue.peekBatch(limit = 5)
        assertEquals(5, firstBatch.size)
        assertEquals("Msg 15", firstBatch.first().title)

        // Acknowledge only the first 5
        queue.acknowledge(firstBatch.map { it.id })
        assertEquals(195, queue.size())

        // Advance clock past 24h TTL -> all remaining items expire on peek
        nowMillis += CapturedNotificationQueue.TTL_MILLIS + 1000L
        assertEquals(emptyList<CapturedNotificationEntity>(), queue.peekBatch(limit = 50))
        assertEquals(0, queue.size())
    }

    private class InMemoryCaptureStore : SecureStore {
        private val map = linkedMapOf<String, String>()
        override fun getString(key: String): String? = map[key]
        override fun putString(key: String, value: String) {
            map[key] = value
        }

        override fun remove(key: String) {
            map.remove(key)
        }

        override fun clear() {
            map.clear()
        }
    }

    @Test
    fun uploaderFlushesBatchesAndClearsOnlyAcknowledgedRows() = runTest {
        val server = MockWebServer()
        server.start()
        val httpClient = OkHttpClient()
        try {
            val store = InMemoryCaptureStore()
            val authRepo = AuthRepository(
                store = store,
                httpClient = httpClient,
                clockMs = { 1_700_000_000_000L },
            )
            server.enqueue(
                MockResponse().setResponseCode(200).setBody(
                    """
                    {
                      "device_id": "dev-1",
                      "device_name": "Pixel 9",
                      "access_token": "tok-valid",
                      "refresh_token": "ref-1",
                      "token_type": "Bearer",
                      "expires_in": 900
                    }
                    """.trimIndent(),
                ),
            )
            authRepo.pair(server.url("").toString(), "PAIR-1", "Pixel 9")
            server.takeRequest()
            val dao = FakeCapturedNotificationDao()
            val queue = CapturedNotificationQueue(dao = dao)

            for (i in 0 until 3) {
                queue.enqueue(
                    FilteredCapturedNotification(
                        packageName = "com.whatsapp",
                        appLabel = "WhatsApp",
                        title = "T$i",
                        text = "Body $i",
                        postedAt = "2026-12-26T10:00:0${i}Z",
                        postedAtMillis = 1_735_200_000_000L + i * 1000L,
                        notificationKey = "k-$i",
                    ),
                )
            }

            // First batch (size 2) succeeds; second batch (size 1) fails with 503
            server.enqueue(
                MockResponse()
                    .setResponseCode(200)
                    .setBody("""{"accepted":2,"deduplicated":0,"pruned":0}"""),
            )
            server.enqueue(MockResponse().setResponseCode(503))

            val uploader = CapturedNotificationUploader(
                queue = queue,
                authRepository = authRepo,
                httpClient = httpClient,
                batchSize = 2,
            )

            val acked = uploader.flush()
            assertEquals(2, acked)
            // Unacknowledged row remains in Room queue
            assertEquals(1, queue.size())
            assertEquals("T2", queue.peekBatch(10).single().title)

            // Verify request payload shape
            val firstReq = server.takeRequest()
            assertEquals("/api/device/notifications/ingest", firstReq.path)
            assertEquals("Bearer tok-valid", firstReq.getHeader("Authorization"))
            val decoded = PurrcyJson.codec.decodeFromString(
                CapturedNotificationIngestRequest.serializer(),
                firstReq.body.readUtf8(),
            )
            assertEquals(2, decoded.notifications.size)
            assertEquals("T0", decoded.notifications[0].title)
        } finally {
            httpClient.dispatcher.executorService.shutdownNow()
            httpClient.connectionPool.evictAll()
            server.shutdown()
        }
    }

    @Test
    fun filterPrefersMessagingStyleLinesOverSummaryTextAndPropagatesCanReply() {
        val raw = RawCapturedNotification(
            packageName = "com.whatsapp",
            appLabel = "WhatsApp",
            title = "Family Group",
            text = "3 new messages",
            bigText = "",
            postedAtMillis = 1_735_200_000_000L,
            notificationKey = "0|com.whatsapp|42|null|1001",
            isOngoing = false,
            messagingLines = listOf("Mom: Dinner at 7?", "Dad: Sounds good"),
            canReply = true,
        )

        val accepted = CapturedNotificationFilter.filterAndNormalize(
            raw = raw,
            allowlist = setOf("com.whatsapp"),
            ownPackageName = "ai.purrcy.companion",
        )
        assertNotNull(accepted)
        assertEquals("Mom: Dinner at 7?\nDad: Sounds good", accepted!!.text)
        assertTrue(accepted.canReply)
    }

    @Test
    fun uploaderIncludesCanReplyInIngestPayload() = runTest {
        val server = MockWebServer()
        server.start()
        val httpClient = OkHttpClient()
        try {
            val store = InMemoryCaptureStore()
            val authRepo = AuthRepository(
                store = store,
                httpClient = httpClient,
                clockMs = { 1_700_000_000_000L },
            )
            server.enqueue(
                MockResponse().setResponseCode(200).setBody(
                    """
                    {
                      "device_id": "dev-1",
                      "device_name": "Pixel 9",
                      "access_token": "tok-valid",
                      "refresh_token": "ref-1",
                      "token_type": "Bearer",
                      "expires_in": 900
                    }
                    """.trimIndent(),
                ),
            )
            authRepo.pair(server.url("").toString(), "PAIR-1", "Pixel 9")
            server.takeRequest()
            val dao = FakeCapturedNotificationDao()
            val queue = CapturedNotificationQueue(dao = dao)
            queue.enqueue(
                FilteredCapturedNotification(
                    packageName = "com.whatsapp",
                    appLabel = "WhatsApp",
                    title = "Alice",
                    text = "Alice: Are you free?",
                    postedAt = "2026-12-26T10:00:00Z",
                    postedAtMillis = 1_735_200_000_000L,
                    notificationKey = "k-reply",
                    canReply = true,
                ),
            )
            server.enqueue(
                MockResponse()
                    .setResponseCode(200)
                    .setBody("""{"accepted":1,"deduplicated":0,"pruned":0}"""),
            )
            val uploader = CapturedNotificationUploader(
                queue = queue,
                authRepository = authRepo,
                httpClient = httpClient,
            )
            assertEquals(1, uploader.flush())
            val req = server.takeRequest()
            val decoded = PurrcyJson.codec.decodeFromString(
                CapturedNotificationIngestRequest.serializer(),
                req.body.readUtf8(),
            )
            assertEquals(1, decoded.notifications.size)
            assertTrue(decoded.notifications[0].canReply)
        } finally {
            httpClient.dispatcher.executorService.shutdownNow()
            httpClient.connectionPool.evictAll()
            server.shutdown()
        }
    }

    @Test
    fun selfReplyEchoCacheSuppressesRecentReplyAndExpiresAfterTtl() {
        var now = 1_735_200_000_000L
        val cache = SelfReplyEchoCache(clock = { now }, ttlMillis = 30_000L)
        cache.record("0|com.whatsapp|1|null|1001", "On my way!")

        assertTrue(
            cache.isEcho(
                notificationKey = "0|com.whatsapp|1|null|1001",
                latestMessageText = "On my way!",
                remoteInputHistory = emptyList(),
                isLatestFromSelf = false,
            ),
        )
        assertTrue(
            cache.isEcho(
                notificationKey = "0|com.whatsapp|1|null|1001",
                latestMessageText = "Different preview",
                remoteInputHistory = listOf("On my way!"),
                isLatestFromSelf = false,
            ),
        )
        assertTrue(
            cache.isEcho(
                notificationKey = "0|com.whatsapp|1|null|1001",
                latestMessageText = "You: On my way!",
                remoteInputHistory = emptyList(),
                isLatestFromSelf = true,
            ),
        )
        // Different key or different incoming message is NOT suppressed
        assertTrue(
            !cache.isEcho(
                notificationKey = "0|com.whatsapp|2|null|1001",
                latestMessageText = "On my way!",
                remoteInputHistory = emptyList(),
                isLatestFromSelf = false,
            ),
        )
        assertTrue(
            !cache.isEcho(
                notificationKey = "0|com.whatsapp|1|null|1001",
                latestMessageText = "Great, see you soon!",
                remoteInputHistory = listOf("On my way!"),
                isLatestFromSelf = false,
                hasMessagingStyle = true,
            ),
        )

        // Past 30s TTL -> no longer suppressed
        now += 31_000L
        assertTrue(
            !cache.isEcho(
                notificationKey = "0|com.whatsapp|1|null|1001",
                latestMessageText = "On my way!",
                remoteInputHistory = listOf("On my way!"),
                isLatestFromSelf = true,
            ),
        )
    }
}
