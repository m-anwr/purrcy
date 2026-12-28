package ai.purrcy.companion.service

import ai.purrcy.companion.auth.AuthRepository
import ai.purrcy.companion.auth.SecureStore
import ai.purrcy.companion.wire.DeviceToolResultEvent
import ai.purrcy.companion.wire.NotificationDeliverEvent
import ai.purrcy.companion.wire.NotificationPayload
import ai.purrcy.companion.wire.PurrcyJson
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.OkHttpClient
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.CopyOnWriteArrayList

private class FakeSecureStore : SecureStore {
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

class DeviceServiceConnectionTest {

    private lateinit var server: MockWebServer
    private lateinit var store: FakeSecureStore
    private lateinit var authRepo: AuthRepository
    private lateinit var client: OkHttpClient
    private lateinit var scope: CoroutineScope
    private val serverSockets = CopyOnWriteArrayList<WebSocket>()

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        store = FakeSecureStore()
        client = OkHttpClient()
        authRepo = AuthRepository(
            store = store,
            httpClient = client,
            clockMs = { 1_700_000_000_000L },
        )
        scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    }

    @After
    fun tearDown() {
        serverSockets.forEach { runCatching { it.close(1000, "teardown") } }
        serverSockets.clear()
        scope.cancel()
        client.dispatcher.executorService.shutdownNow()
        client.connectionPool.evictAll()
        runCatching { server.shutdown() }
    }

    private suspend fun pairDevice(accessToken: String = "at_initial", refreshToken: String = "rt_initial") {
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody(
                    """
                    {
                      "device_id": "dev_android_1",
                      "device_name": "Phone",
                      "access_token": "$accessToken",
                      "refresh_token": "$refreshToken",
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
    fun `connects to ws agent, sends device_service auth hello, and dispatches notification deliver`() = runBlocking {
        pairDevice(accessToken = "at_hello_1")

        val receivedHello = CompletableDeferred<String>()
        val receivedNotification = CompletableDeferred<NotificationPayload>()

        val deliverJson = PurrcyJson.codec.encodeToString(
            NotificationDeliverEvent.serializer(),
            NotificationDeliverEvent(
                notification = NotificationPayload(
                    source = "approval",
                    title = "Approval needed",
                    body = "Allow sending email?",
                    hostId = "host_1",
                    tag = "approval:apr_9",
                    dedupeKey = "approval:apr_9",
                    createdAt = "2026-12-26T10:00:00Z",
                    ref = "apr_9",
                    urgency = "urgent",
                ),
            ),
        )

        server.enqueue(
            MockResponse().withWebSocketUpgrade(
                object : WebSocketListener() {
                    override fun onOpen(webSocket: WebSocket, response: Response) {
                        serverSockets.add(webSocket)
                    }

                    override fun onMessage(webSocket: WebSocket, text: String) {
                        receivedHello.complete(text)
                        webSocket.send(deliverJson)
                    }

                    override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                        webSocket.close(code, reason)
                    }
                },
            ),
        )

        val connection = DeviceServiceConnection(
            authRepository = authRepo,
            httpClient = client,
            onNotification = { receivedNotification.complete(it) },
            backoff = ReconnectBackoff(initialDelayMs = 50L, maxDelayMs = 200L, jitterRatio = 0.0),
            pingIntervalMs = 60_000L,
        )

        connection.start(scope)

        val helloRaw = withTimeout(5_000L) { receivedHello.await() }
        val helloObj = Json.parseToJsonElement(helloRaw).jsonObject
        assertEquals("auth.hello", helloObj["type"]?.jsonPrimitive?.content)
        assertEquals("at_hello_1", helloObj["token"]?.jsonPrimitive?.content)
        assertEquals("device_service", helloObj["client_role"]?.jsonPrimitive?.content)
        val caps = helloObj["capabilities"]!!.jsonArray.map { it.jsonPrimitive.content }
        assertEquals(listOf("native_notifications", "device_tools", "alarm_sync"), caps)

        val delivered = withTimeout(5_000L) { receivedNotification.await() }
        assertEquals("approval", delivered.source)
        assertEquals("apr_9", delivered.ref)
        assertEquals("Approval needed", delivered.title)

        val connectedStatus = withTimeout(5_000L) {
            connection.status.first { it == DeviceConnectionStatus.CONNECTED }
        }
        assertEquals(DeviceConnectionStatus.CONNECTED, connectedStatus)

        connection.stop(paused = true)
        assertEquals(DeviceConnectionStatus.PAUSED, connection.status.value)
    }

    @Test
    fun `refreshes access token and reconnects when server closes with 4401`() = runBlocking {
        pairDevice(accessToken = "at_stale", refreshToken = "rt_1")

        val seenTokens = CopyOnWriteArrayList<String>()
        val secondHello = CompletableDeferred<String>()

        // 1st WS attempt: reject with 4401 after auth.hello
        server.enqueue(
            MockResponse().withWebSocketUpgrade(
                object : WebSocketListener() {
                    override fun onMessage(webSocket: WebSocket, text: String) {
                        val token = Json.parseToJsonElement(text).jsonObject["token"]?.jsonPrimitive?.content.orEmpty()
                        seenTokens.add(token)
                        webSocket.close(4401, "Unauthorized")
                    }
                },
            ),
        )
        // Refresh HTTP call triggered by 4401
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody(
                    """
                    {
                      "device_id": "dev_android_1",
                      "device_name": "Phone",
                      "access_token": "at_rotated",
                      "refresh_token": "rt_2",
                      "token_type": "Bearer",
                      "expires_in": 900
                    }
                    """.trimIndent(),
                ),
        )
        // 2nd WS attempt: accept rotated token
        server.enqueue(
            MockResponse().withWebSocketUpgrade(
                object : WebSocketListener() {
                    override fun onOpen(webSocket: WebSocket, response: Response) {
                        serverSockets.add(webSocket)
                    }

                    override fun onMessage(webSocket: WebSocket, text: String) {
                        val token = Json.parseToJsonElement(text).jsonObject["token"]?.jsonPrimitive?.content.orEmpty()
                        seenTokens.add(token)
                        secondHello.complete(token)
                    }

                    override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                        webSocket.close(code, reason)
                    }
                },
            ),
        )

        val connection = DeviceServiceConnection(
            authRepository = authRepo,
            httpClient = client,
            onNotification = {},
            backoff = ReconnectBackoff(initialDelayMs = 50L, maxDelayMs = 200L, jitterRatio = 0.0),
            pingIntervalMs = 60_000L,
        )

        connection.start(scope)

        val rotatedToken = withTimeout(5_000L) { secondHello.await() }
        assertEquals("at_rotated", rotatedToken)
        assertEquals(listOf("at_stale", "at_rotated"), seenTokens.toList())

        connection.stop(paused = true)
    }

    @Test
    fun `reconnectNow interrupts long backoff wait immediately`() = runBlocking {
        pairDevice(accessToken = "at_1")

        val reconnected = CompletableDeferred<Boolean>()
        // 1st attempt fails with 503
        server.enqueue(MockResponse().setResponseCode(503))
        // 2nd attempt succeeds
        server.enqueue(
            MockResponse().withWebSocketUpgrade(
                object : WebSocketListener() {
                    override fun onOpen(webSocket: WebSocket, response: Response) {
                        serverSockets.add(webSocket)
                    }

                    override fun onMessage(webSocket: WebSocket, text: String) {
                        reconnected.complete(true)
                    }

                    override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                        webSocket.close(code, reason)
                    }
                },
            ),
        )

        val connection = DeviceServiceConnection(
            authRepository = authRepo,
            httpClient = client,
            onNotification = {},
            // Long backoff (30s) so test would time out if reconnectNow() didn't interrupt it
            backoff = ReconnectBackoff(initialDelayMs = 30_000L, maxDelayMs = 60_000L, jitterRatio = 0.0),
            pingIntervalMs = 60_000L,
        )

        connection.start(scope)
        // Wait until the first failed attempt enters DISCONNECTED (sleeping in backoff)
        withTimeout(5_000L) {
            connection.status.first { it == DeviceConnectionStatus.DISCONNECTED }
        }
        connection.reconnectNow()

        assertTrue(withTimeout(5_000L) { reconnected.await() })
        connection.stop(paused = true)
    }

    @Test
    fun `invokes onUnpaired and stops loop when refresh returns 401 and clears credentials`() = runBlocking {
        pairDevice(accessToken = "at_revoked", refreshToken = "rt_revoked")

        val unpairedCalled = CompletableDeferred<Boolean>()

        // WS rejects with 4401
        server.enqueue(
            MockResponse().withWebSocketUpgrade(
                object : WebSocketListener() {
                    override fun onMessage(webSocket: WebSocket, text: String) {
                        webSocket.close(4401, "Revoked")
                    }
                },
            ),
        )
        // Refresh returns 401 -> AuthRepository clears stored credentials
        server.enqueue(MockResponse().setResponseCode(401).setBody("""{"detail":"Revoked"}"""))

        val connection = DeviceServiceConnection(
            authRepository = authRepo,
            httpClient = client,
            onNotification = {},
            onUnpaired = { unpairedCalled.complete(true) },
            backoff = ReconnectBackoff(initialDelayMs = 50L, maxDelayMs = 200L, jitterRatio = 0.0),
            pingIntervalMs = 60_000L,
        )

        connection.start(scope)

        assertTrue(withTimeout(5_000L) { unpairedCalled.await() })
        assertEquals(DeviceConnectionStatus.DISCONNECTED, connection.status.value)
        connection.stop(paused = false)
    }

    @Test
    fun `dispatches device_tool call and replies with device_tool result`() = runBlocking {
        pairDevice(accessToken = "at_tools")
        val toolResultFrame = CompletableDeferred<String>()

        server.enqueue(
            MockResponse().withWebSocketUpgrade(
                object : WebSocketListener() {
                    override fun onOpen(webSocket: WebSocket, response: Response) {
                        serverSockets.add(webSocket)
                    }

                    override fun onMessage(webSocket: WebSocket, text: String) {
                        val type = Json.parseToJsonElement(text).jsonObject["type"]?.jsonPrimitive?.content
                        if (type == "auth.hello") {
                            webSocket.send(
                                """{"type":"device_tool.call","call_id":"dt_42","tool_name":"android_device_status","arguments":{}}""",
                            )
                        } else if (type == "device_tool.result") {
                            toolResultFrame.complete(text)
                        }
                    }

                    override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                        webSocket.close(code, reason)
                    }
                },
            ),
        )

        val connection = DeviceServiceConnection(
            authRepository = authRepo,
            httpClient = client,
            onNotification = {},
            onDeviceToolCall = { call ->
                DeviceToolResultEvent(
                    callId = call.callId,
                    ok = true,
                    result = Json.parseToJsonElement("""{"battery_percent":88}""").jsonObject,
                )
            },
            pingIntervalMs = 60_000L,
        )

        connection.start(scope)

        val rawReply = withTimeout(5_000L) { toolResultFrame.await() }
        val replyObj = Json.parseToJsonElement(rawReply).jsonObject
        assertEquals("device_tool.result", replyObj["type"]?.jsonPrimitive?.content)
        assertEquals("dt_42", replyObj["call_id"]?.jsonPrimitive?.content)
        assertEquals("true", replyObj["ok"]?.jsonPrimitive?.content)
        assertEquals("88", replyObj["result"]?.jsonObject?.get("battery_percent")?.jsonPrimitive?.content)

        connection.stop(paused = true)
    }
}
