package ai.purrcy.companion.notifications

import ai.purrcy.companion.auth.AuthRepository
import ai.purrcy.companion.auth.SecureStore
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

private class InMemoryReminderStore : SecureStore {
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

class ReminderActionClientTest {

    private lateinit var server: MockWebServer
    private lateinit var store: InMemoryReminderStore
    private lateinit var httpClient: OkHttpClient
    private lateinit var authRepo: AuthRepository
    private lateinit var actionClient: ReminderActionClient

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        store = InMemoryReminderStore()
        httpClient = OkHttpClient()
        authRepo = AuthRepository(
            store = store,
            httpClient = httpClient,
            clockMs = { 1_700_000_000_000L },
        )
        actionClient = ReminderActionClient(
            authRepository = authRepo,
            httpClient = httpClient,
        )
    }

    @After
    fun tearDown() {
        httpClient.dispatcher.executorService.shutdownNow()
        httpClient.connectionPool.evictAll()
        server.shutdown()
    }

    private suspend fun pair(accessToken: String = "at_1") {
        server.enqueue(
            MockResponse().setResponseCode(200).setBody(
                """
                {
                  "device_id": "dev_1",
                  "device_name": "Phone",
                  "access_token": "$accessToken",
                  "refresh_token": "rt_1",
                  "token_type": "Bearer",
                  "expires_in": 900
                }
                """.trimIndent(),
            ),
        )
        authRepo.pair(server.url("").toString(), "PAIR-1", "Phone")
        server.takeRequest()
    }

    @Test
    fun `completeReminder posts done status with Bearer token`() = runTest {
        pair("at_done")
        server.enqueue(MockResponse().setResponseCode(200).setBody("""{"id":"rem_42"}"""))

        val ok = actionClient.completeReminder("rem_42")
        assertTrue(ok)

        val req = server.takeRequest()
        assertEquals("POST", req.method)
        assertEquals("/api/reminders/rem_42/complete", req.path)
        assertEquals("Bearer at_done", req.getHeader("Authorization"))
        val body = Json.parseToJsonElement(req.body.readUtf8()).jsonObject
        assertEquals("done", body["status"]?.jsonPrimitive?.content)
    }

    @Test
    fun `snoozeReminder posts minutes with Bearer token`() = runTest {
        pair("at_snooze")
        server.enqueue(MockResponse().setResponseCode(200).setBody("""{"id":"rem_42"}"""))

        val ok = actionClient.snoozeReminder("rem_42", minutes = 15)
        assertTrue(ok)

        val req = server.takeRequest()
        assertEquals("POST", req.method)
        assertEquals("/api/reminders/rem_42/snooze", req.path)
        assertEquals("Bearer at_snooze", req.getHeader("Authorization"))
        val body = Json.parseToJsonElement(req.body.readUtf8()).jsonObject
        assertEquals("15", body["minutes"]?.jsonPrimitive?.content)
    }

    @Test
    fun `retries once after forced token refresh on HTTP 401`() = runTest {
        pair("at_old")
        server.enqueue(MockResponse().setResponseCode(401).setBody("""{"detail":"Expired"}"""))
        server.enqueue(
            MockResponse().setResponseCode(200).setBody(
                """
                {
                  "device_id": "dev_1",
                  "device_name": "Phone",
                  "access_token": "at_new",
                  "refresh_token": "rt_2",
                  "token_type": "Bearer",
                  "expires_in": 900
                }
                """.trimIndent(),
            ),
        )
        server.enqueue(MockResponse().setResponseCode(200).setBody("""{"id":"rem_42"}"""))

        val ok = actionClient.completeReminder("rem_42")
        assertTrue(ok)

        val first = server.takeRequest()
        assertEquals("Bearer at_old", first.getHeader("Authorization"))
        val refresh = server.takeRequest()
        assertEquals("/api/auth/refresh", refresh.path)
        val retry = server.takeRequest()
        assertEquals("/api/reminders/rem_42/complete", retry.path)
        assertEquals("Bearer at_new", retry.getHeader("Authorization"))
    }

    @Test
    fun `returns false when unpaired`() = runTest {
        assertFalse(actionClient.completeReminder("rem_42"))
        assertFalse(actionClient.snoozeReminder("rem_42", minutes = 15))
    }
}
