package ai.purrcy.companion.service

import ai.purrcy.companion.auth.AuthRepository
import ai.purrcy.companion.wire.AlarmSyncItem
import ai.purrcy.companion.wire.AuthHelloEvent
import ai.purrcy.companion.wire.DeviceToolCallEvent
import ai.purrcy.companion.wire.DeviceToolResultEvent
import ai.purrcy.companion.wire.NotificationDeliverEvent
import ai.purrcy.companion.wire.NotificationPayload
import ai.purrcy.companion.wire.PingEvent
import ai.purrcy.companion.wire.PurrcyJson
import ai.purrcy.companion.wire.ReminderAlarmStopEvent
import ai.purrcy.companion.wire.ReminderAlarmSyncEvent
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener

enum class DeviceConnectionStatus(val wireValue: String) {
    CONNECTED("connected"),
    CONNECTING("connecting"),
    DISCONNECTED("disconnected"),
    PAUSED("paused"),
}

private data class SocketCloseOutcome(
    val code: Int,
)

/**
 * Resilient `/ws/agent` (`client_role = "device_service"`) WebSocket session loop.
 *
 * Handles `auth.hello` handshakes, `4401` token refresh + reconnect, `notification.deliver`
 * frame dispatch, periodic `ping` keepalives, exponential backoff, and immediate reconnect
 * signals (e.g. from `ConnectivityManager.NetworkCallback`).
 */
class DeviceServiceConnection(
    private val authRepository: AuthRepository,
    private val httpClient: OkHttpClient,
    private val onNotification: (NotificationPayload) -> Unit,
    private val onDeviceToolCall: (suspend (DeviceToolCallEvent) -> DeviceToolResultEvent)? = null,
    private val onAlarmSync: ((List<AlarmSyncItem>) -> Unit)? = null,
    private val onAlarmStop: ((String?) -> Unit)? = null,
    private val onUnpaired: () -> Unit = {},
    private val backoff: ReconnectBackoff = ReconnectBackoff(),
    private val pingIntervalMs: Long = DEFAULT_PING_INTERVAL_MS,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
) {
    private val json = PurrcyJson.codec
    private val _status = MutableStateFlow(DeviceConnectionStatus.DISCONNECTED)
    val status: StateFlow<DeviceConnectionStatus> = _status.asStateFlow()

    private val reconnectSignals = Channel<Unit>(Channel.CONFLATED)

    @Volatile
    private var stopped: Boolean = false

    @Volatile
    private var loopJob: Job? = null

    @Volatile
    private var activeSocket: WebSocket? = null

    @Volatile
    private var activeCloseDeferred: CompletableDeferred<SocketCloseOutcome>? = null

    fun start(scope: CoroutineScope) {
        if (loopJob?.isActive == true) return
        stopped = false
        backoff.reset()
        loopJob = scope.launch(ioDispatcher) {
            runLoop()
        }
    }

    /**
     * Interrupts any pending backoff wait or immediately tears down a stale socket to reconnect.
     */
    fun reconnectNow() {
        backoff.reset()
        reconnectSignals.trySend(Unit)
        activeCloseDeferred?.complete(SocketCloseOutcome(code = WS_CLOSE_NETWORK_CHANGE))
        activeSocket?.cancel()
    }

    fun stop(paused: Boolean = true) {
        stopped = true
        val job = loopJob
        loopJob = null
        job?.cancel()
        activeCloseDeferred?.complete(SocketCloseOutcome(code = WS_CLOSE_NORMAL))
        activeCloseDeferred = null
        val socket = activeSocket
        activeSocket = null
        socket?.close(WS_CLOSE_NORMAL, "Stopped")
        _status.value = if (paused) DeviceConnectionStatus.PAUSED else DeviceConnectionStatus.DISCONNECTED
    }

    private suspend fun runLoop() {
        var forceRefreshNext = false
        var consecutiveAuthFailures = 0

        while (coroutineContextIsActive() && !stopped) {
            // Drain any stale reconnect signals before attempting to connect.
            while (reconnectSignals.tryReceive().isSuccess) {
                // no-op
            }

            val creds = authRepository.loadCredentials()
            if (creds == null) {
                _status.value = DeviceConnectionStatus.DISCONNECTED
                onUnpaired()
                return
            }

            _status.value = DeviceConnectionStatus.CONNECTING

            val token = authRepository.getValidAccessToken(forceRefresh = forceRefreshNext)
            if (token == null) {
                // Credentials revoked/unpaired or transient refresh failure.
                if (authRepository.loadCredentials() == null) {
                    _status.value = DeviceConnectionStatus.DISCONNECTED
                    onUnpaired()
                    return
                }
                _status.value = DeviceConnectionStatus.DISCONNECTED
                awaitBackoffOrSignal(backoff.nextDelayMs())
                continue
            }

            val wsUrl = buildWebSocketUrl(creds.hostUrl)
            val outcome = openAndAwaitClose(wsUrl, token)
            activeSocket = null
            activeCloseDeferred = null

            if (!coroutineContextIsActive() || stopped) break

            if (outcome.code == WS_CLOSE_UNAUTHORIZED) {
                forceRefreshNext = true
                consecutiveAuthFailures++
                if (consecutiveAuthFailures == 1) {
                    // Immediate single retry with a freshly rotated access token.
                    continue
                }
                _status.value = DeviceConnectionStatus.DISCONNECTED
                awaitBackoffOrSignal(backoff.nextDelayMs())
            } else {
                forceRefreshNext = false
                consecutiveAuthFailures = 0
                if (outcome.code == WS_CLOSE_NETWORK_CHANGE) {
                    backoff.reset()
                    continue
                }
                _status.value = DeviceConnectionStatus.DISCONNECTED
                awaitBackoffOrSignal(backoff.nextDelayMs())
            }
        }
    }

    private suspend fun openAndAwaitClose(wsUrl: String, accessToken: String): SocketCloseOutcome = coroutineScope {
        val closed = CompletableDeferred<SocketCloseOutcome>()
        activeCloseDeferred = closed
        val toolCallsJob = SupervisorJob(coroutineContext[Job])
        val toolCallsScope = CoroutineScope(toolCallsJob + ioDispatcher)

        val request = Request.Builder().url(wsUrl).build()
        val listener = object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                if (stopped) {
                    webSocket.close(WS_CLOSE_NORMAL, "Stopped")
                    return
                }
                val hello = AuthHelloEvent(
                    token = accessToken,
                    clientRole = CLIENT_ROLE_DEVICE_SERVICE,
                    capabilities = CAPABILITIES,
                )
                val sent = webSocket.send(json.encodeToString(AuthHelloEvent.serializer(), hello))
                if (sent && !stopped) {
                    _status.value = DeviceConnectionStatus.CONNECTED
                }
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                if (!stopped) {
                    backoff.reset()
                    handleIncomingFrame(webSocket, text, toolCallsScope)
                }
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(code, reason)
                closed.complete(SocketCloseOutcome(code = code))
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                closed.complete(SocketCloseOutcome(code = code))
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                closed.complete(SocketCloseOutcome(code = WS_CLOSE_FAILURE))
            }
        }

        val socket = httpClient.newWebSocket(request, listener)
        activeSocket = socket

        val pingJob = if (pingIntervalMs > 0L) {
            launch {
                while (isActive && !closed.isCompleted) {
                    delay(pingIntervalMs)
                    if (!stopped && _status.value == DeviceConnectionStatus.CONNECTED) {
                        val ping = PingEvent(ts = System.currentTimeMillis())
                        socket.send(json.encodeToString(PingEvent.serializer(), ping))
                    }
                }
            }
        } else {
            null
        }

        try {
            closed.await()
        } finally {
            pingJob?.cancel()
            toolCallsJob.cancel()
            socket.cancel()
        }
    }

    private fun handleIncomingFrame(
        webSocket: WebSocket,
        raw: String,
        connectionScope: CoroutineScope,
    ) {
        val root = runCatching { json.parseToJsonElement(raw).jsonObject }.getOrNull() ?: return
        val type = root["type"]?.jsonPrimitive?.content ?: return
        when (type) {
            "notification.deliver" -> {
                val event = runCatching {
                    json.decodeFromString(NotificationDeliverEvent.serializer(), raw)
                }.getOrNull() ?: return
                runCatching { onNotification(event.notification) }
            }
            "device_tool.call" -> {
                val event = runCatching {
                    json.decodeFromString(DeviceToolCallEvent.serializer(), raw)
                }.getOrNull() ?: return
                val handler = onDeviceToolCall
                connectionScope.launch(ioDispatcher) {
                    val response = if (handler != null) {
                        runCatching { handler(event) }.getOrElse { err ->
                            DeviceToolResultEvent(
                                callId = event.callId,
                                ok = false,
                                error = err.message ?: "Device tool execution failed.",
                            )
                        }
                    } else {
                        DeviceToolResultEvent(
                            callId = event.callId,
                            ok = false,
                            error = "Device tools are not configured on this Android client.",
                        )
                    }
                    if (!stopped) {
                        webSocket.send(
                            json.encodeToString(DeviceToolResultEvent.serializer(), response),
                        )
                    }
                }
            }
            "reminder.alarm_sync" -> {
                val event = runCatching {
                    json.decodeFromString(ReminderAlarmSyncEvent.serializer(), raw)
                }.getOrNull() ?: return
                runCatching { onAlarmSync?.invoke(event.alarms) }
            }
            "reminder.alarm_stop" -> {
                val event = runCatching {
                    json.decodeFromString(ReminderAlarmStopEvent.serializer(), raw)
                }.getOrNull() ?: return
                runCatching { onAlarmStop?.invoke(event.reminderId) }
            }
            "pong" -> Unit
            else -> Unit
        }
    }

    private suspend fun awaitBackoffOrSignal(delayMs: Long) {
        withTimeoutOrNull(delayMs) {
            reconnectSignals.receive()
        }
    }

    private suspend fun coroutineContextIsActive(): Boolean = kotlin.coroutines.coroutineContext.isActive

    companion object {
        const val CLIENT_ROLE_DEVICE_SERVICE = "device_service"
        val CAPABILITIES: List<String> = listOf("native_notifications", "device_tools", "alarm_sync")
        const val WS_CLOSE_NORMAL = 1000
        const val WS_CLOSE_UNAUTHORIZED = 4401
        private const val WS_CLOSE_NETWORK_CHANGE = 4000
        private const val WS_CLOSE_FAILURE = -1
        const val DEFAULT_PING_INTERVAL_MS = 30_000L

        fun buildWebSocketUrl(hostUrl: String): String {
            val normalized = AuthRepository.normalizeHostUrl(hostUrl)
            val wsBase = when {
                normalized.startsWith("https://", ignoreCase = true) ->
                    "wss://" + normalized.removePrefix("https://")
                normalized.startsWith("http://", ignoreCase = true) ->
                    "ws://" + normalized.removePrefix("http://")
                normalized.startsWith("wss://", ignoreCase = true) ||
                    normalized.startsWith("ws://", ignoreCase = true) -> normalized
                else -> "wss://$normalized"
            }
            return "$wsBase/ws/agent"
        }
    }
}
