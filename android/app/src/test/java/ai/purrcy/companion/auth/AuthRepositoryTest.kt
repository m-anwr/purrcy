package ai.purrcy.companion.auth

import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.TimeUnit

private class InMemorySecureStore : SecureStore {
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

class AuthRepositoryTest {

    private lateinit var server: MockWebServer
    private lateinit var store: InMemorySecureStore
    private lateinit var repository: AuthRepository

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        store = InMemorySecureStore()
        repository = AuthRepository(
            store = store,
            clockMs = { 1_700_000_000_000L },
        )
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    @Test
    fun `pair sends platform android and persists credentials`() = runTest {
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody(
                    """
                    {
                      "device_id": "dev_1",
                      "device_name": "Pixel 9",
                      "access_token": "at_1",
                      "refresh_token": "rt_1",
                      "token_type": "Bearer",
                      "expires_in": 900
                    }
                    """.trimIndent(),
                ),
        )

        val baseUrl = server.url("").toString()
        val outcome = repository.pair(baseUrl, "ABCD-1234", "Pixel 9")

        assertTrue(outcome is PairOutcome.Success)
        val success = outcome as PairOutcome.Success
        assertEquals("dev_1", success.tokens.deviceId)
        assertEquals("at_1", success.tokens.accessToken)
        assertEquals(1_700_000_900_000L, success.tokens.expiresAt)

        val recorded = server.takeRequest()
        assertEquals("/api/auth/pair", recorded.path)
        val reqJson = Json.parseToJsonElement(recorded.body.readUtf8()).jsonObject
        assertEquals("ABCD-1234", reqJson["code"]?.jsonPrimitive?.content)
        assertEquals("Pixel 9", reqJson["device_name"]?.jsonPrimitive?.content)
        assertEquals("android", reqJson["platform"]?.jsonPrimitive?.content)

        val state = repository.getAuthState()
        assertTrue(state.paired)
        assertEquals("at_1", repository.getAccessToken())
    }

    @Test
    fun `pair failure returns HTTP status and detail without persisting`() = runTest {
        server.enqueue(
            MockResponse()
                .setResponseCode(410)
                .setBody("""{"detail":"Pairing code expired"}"""),
        )

        val outcome = repository.pair(server.url("").toString(), "EXPIRED", "Pixel 9")

        assertTrue(outcome is PairOutcome.Failure)
        val failure = outcome as PairOutcome.Failure
        assertEquals(410, failure.status)
        assertEquals("Pairing code expired", failure.error)
        assertFalse(repository.getAuthState().paired)
    }

    @Test
    fun `concurrent refreshTokens calls coalesce into a single HTTP request`() = runTest {
        // Seed paired state
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody(
                    """
                    {
                      "device_id": "dev_1",
                      "device_name": "Pixel 9",
                      "access_token": "at_1",
                      "refresh_token": "rt_1",
                      "token_type": "Bearer",
                      "expires_in": 900
                    }
                    """.trimIndent(),
                ),
        )
        repository.pair(server.url("").toString(), "CODE-1", "Pixel 9")
        server.takeRequest() // consume pair request

        // Enqueue a single refresh response with a small delay to ensure overlap
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBodyDelay(100, TimeUnit.MILLISECONDS)
                .setBody(
                    """
                    {
                      "device_id": "dev_1",
                      "device_name": "Pixel 9",
                      "access_token": "at_2",
                      "refresh_token": "rt_2",
                      "token_type": "Bearer",
                      "expires_in": 900
                    }
                    """.trimIndent(),
                ),
        )

        val results = (1..8).map {
            async { repository.refreshTokens() }
        }.awaitAll()

        assertEquals(1, server.requestCount - 1)
        results.forEach { res ->
            assertNotNull(res)
            assertEquals("at_2", res?.accessToken)
        }
        assertEquals("rt_2", repository.loadCredentials()?.refreshToken)
    }

    @Test
    fun `refreshTokens clears credentials on HTTP 401`() = runTest {
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody(
                    """
                    {
                      "device_id": "dev_1",
                      "device_name": "Pixel 9",
                      "access_token": "at_1",
                      "refresh_token": "rt_1",
                      "token_type": "Bearer",
                      "expires_in": 900
                    }
                    """.trimIndent(),
                ),
        )
        repository.pair(server.url("").toString(), "CODE-1", "Pixel 9")

        server.enqueue(MockResponse().setResponseCode(401).setBody("""{"detail":"Revoked"}"""))
        val refreshed = repository.refreshTokens()

        assertNull(refreshed)
        assertFalse(repository.getAuthState().paired)
        assertNull(repository.getAccessToken())
    }

    @Test
    fun `disconnect clears stored credentials`() = runTest {
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody(
                    """
                    {
                      "device_id": "dev_1",
                      "device_name": "Pixel 9",
                      "access_token": "at_1",
                      "refresh_token": "rt_1",
                      "token_type": "Bearer",
                      "expires_in": 900
                    }
                    """.trimIndent(),
                ),
        )
        repository.pair(server.url("").toString(), "CODE-1", "Pixel 9")
        assertTrue(repository.getAuthState().paired)

        repository.disconnect()
        assertFalse(repository.getAuthState().paired)
        assertNull(repository.loadCredentials())
    }

    @Test
    fun `getValidAccessToken returns cached token when not near expiry`() = runTest {
        var nowMs = 1_700_000_000_000L
        val repo = AuthRepository(store = store, clockMs = { nowMs })
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody(
                    """
                    {
                      "device_id": "dev_1",
                      "device_name": "Pixel 9",
                      "access_token": "at_fresh",
                      "refresh_token": "rt_1",
                      "token_type": "Bearer",
                      "expires_in": 900
                    }
                    """.trimIndent(),
                ),
        )
        repo.pair(server.url("").toString(), "CODE-1", "Pixel 9")
        server.takeRequest()

        nowMs += 60_000L // 14 minutes remaining
        val token = repo.getValidAccessToken()
        assertEquals("at_fresh", token)
        assertEquals(1, server.requestCount)
    }

    @Test
    fun `getValidAccessToken refreshes automatically when expired or within leeway`() = runTest {
        var nowMs = 1_700_000_000_000L
        val repo = AuthRepository(store = store, clockMs = { nowMs })
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody(
                    """
                    {
                      "device_id": "dev_1",
                      "device_name": "Pixel 9",
                      "access_token": "at_1",
                      "refresh_token": "rt_1",
                      "token_type": "Bearer",
                      "expires_in": 900
                    }
                    """.trimIndent(),
                ),
        )
        repo.pair(server.url("").toString(), "CODE-1", "Pixel 9")
        server.takeRequest()

        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody(
                    """
                    {
                      "device_id": "dev_1",
                      "device_name": "Pixel 9",
                      "access_token": "at_2",
                      "refresh_token": "rt_2",
                      "token_type": "Bearer",
                      "expires_in": 900
                    }
                    """.trimIndent(),
                ),
        )

        nowMs += 880_000L // only 20s left (within 30s leeway)
        val token = repo.getValidAccessToken()
        assertEquals("at_2", token)
        assertEquals("/api/auth/refresh", server.takeRequest().path)
    }

    @Test
    fun `getValidAccessToken forces refresh when forceRefresh is true`() = runTest {
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody(
                    """
                    {
                      "device_id": "dev_1",
                      "device_name": "Pixel 9",
                      "access_token": "at_1",
                      "refresh_token": "rt_1",
                      "token_type": "Bearer",
                      "expires_in": 900
                    }
                    """.trimIndent(),
                ),
        )
        repository.pair(server.url("").toString(), "CODE-1", "Pixel 9")
        server.takeRequest()

        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody(
                    """
                    {
                      "device_id": "dev_1",
                      "device_name": "Pixel 9",
                      "access_token": "at_forced",
                      "refresh_token": "rt_2",
                      "token_type": "Bearer",
                      "expires_in": 900
                    }
                    """.trimIndent(),
                ),
        )

        val token = repository.getValidAccessToken(forceRefresh = true)
        assertEquals("at_forced", token)
        assertEquals("/api/auth/refresh", server.takeRequest().path)
    }

    @Test
    fun `getValidAccessToken returns null when unpaired`() = runTest {
        assertNull(repository.getValidAccessToken())
    }

    @Test
    fun `pair rejects public cleartext http, non-http schemes, embedded userinfo, and malformed hosts`() = runTest {
        val invalidHosts = listOf(
            "http://example.com",
            "http://8.8.8.8:8787",
            "ftp://192.168.1.10:8787",
            "javascript:alert(1)",
            "https://user:pass@purrcy.example.com",
            "https://",
            "not-a-url",
        )
        for (badHost in invalidHosts) {
            val outcome = repository.pair(badHost, "ABCD-1234", "Pixel 9")
            assertTrue("Expected failure for $badHost, got $outcome", outcome is PairOutcome.Failure)
            val failure = outcome as PairOutcome.Failure
            assertEquals("Expected HTTP 400 for $badHost", 400, failure.status)
        }
        assertEquals(0, server.requestCount)
        assertFalse(repository.getAuthState().paired)
    }
}
