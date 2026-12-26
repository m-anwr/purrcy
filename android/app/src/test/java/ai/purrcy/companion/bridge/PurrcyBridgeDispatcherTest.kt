package ai.purrcy.companion.bridge

import ai.purrcy.companion.auth.AuthRepository
import ai.purrcy.companion.auth.SecureStore
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

private class FakeBridgeSecureStore : SecureStore {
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

private class FakeNativeBridgeHost : NativeBridgeHost {
    var backgroundSync = true
    var allowlist = listOf("org.telegram.messenger")
    var switches = mutableMapOf("android_device_status" to true, "android_open_url" to true)
    var qrResult = NativeQrScanResult(
        cancelled = false,
        raw = "purrcy://pair#host=https://purrcy.example.com&code=ABCD-1234",
        hostUrl = "https://purrcy.example.com",
        code = "ABCD-1234",
    )

    override suspend fun scanQrCode(): NativeQrScanResult = qrResult

    override suspend fun getCompanionStatus(): CompanionStatusPayload = CompanionStatusPayload(
        backgroundSyncEnabled = backgroundSync,
        connectionStatus = if (backgroundSync) "disconnected" else "paused",
        notificationPermissionGranted = true,
        notificationListenerEnabled = false,
        batteryOptimizationIgnored = true,
        isMiui = false,
    )

    override suspend fun setBackgroundSync(enabled: Boolean): CompanionStatusPayload {
        backgroundSync = enabled
        return getCompanionStatus()
    }

    override suspend fun openBatterySettings() = Unit
    override suspend fun requestNotificationPermission(): Boolean = true
    override suspend fun openNotificationChannels() = Unit
    override suspend fun openNotificationListenerSettings() = Unit

    override suspend fun getInstalledApps(): List<InstalledAppPayload> = listOf(
        InstalledAppPayload("org.telegram.messenger", "Telegram"),
    )

    override suspend fun getNotificationAllowlist(): List<String> = allowlist

    override suspend fun setNotificationAllowlist(packages: List<String>): List<String> {
        allowlist = packages
        return allowlist
    }

    override suspend fun getDeviceToolSwitches(): Map<String, Boolean> = switches.toMap()

    override suspend fun setDeviceToolSwitch(toolName: String, enabled: Boolean): Map<String, Boolean> {
        switches[toolName] = enabled
        return switches.toMap()
    }
}

class PurrcyBridgeDispatcherTest {

    private lateinit var dispatcher: PurrcyBridgeDispatcher
    private lateinit var host: FakeNativeBridgeHost

    @Before
    fun setUp() {
        val authRepository = AuthRepository(store = FakeBridgeSecureStore())
        host = FakeNativeBridgeHost()
        dispatcher = PurrcyBridgeDispatcher(authRepository = authRepository, host = host)
    }

    @Test
    fun `allowed origins is strictly locked to appassets origin`() {
        assertEquals(
            setOf("https://appassets.androidplatform.net"),
            PurrcyBridgeDispatcher.ALLOWED_ORIGINS,
        )
        assertFalse("*" in PurrcyBridgeDispatcher.ALLOWED_ORIGINS)
    }

    @Test
    fun `opaque origin Mini-App iframe is rejected`() = runTest {
        val request = """{"id":"nb_1","method":"getAuthState"}"""

        // sandbox="allow-scripts" iframes have opaque origin "null" and isMainFrame = false
        assertNull(dispatcher.handleMessage(request, sourceOrigin = "null", isMainFrame = false))
        assertNull(dispatcher.handleMessage(request, sourceOrigin = "null", isMainFrame = true))
        assertNull(
            dispatcher.handleMessage(
                request,
                sourceOrigin = "https://appassets.androidplatform.net",
                isMainFrame = false,
            ),
        )
        assertNull(
            dispatcher.handleMessage(
                request,
                sourceOrigin = "http://appassets.androidplatform.net",
                isMainFrame = true,
            ),
        )
        assertNull(
            dispatcher.handleMessage(
                request,
                sourceOrigin = "https://evil.example",
                isMainFrame = true,
            ),
        )
    }

    @Test
    fun `main frame on allowed origin receives auth state and qr scan result`() = runTest {
        val authResp = dispatcher.handleMessage(
            rawMessage = """{"id":"nb_1","method":"getAuthState"}""",
            sourceOrigin = PurrcyBridgeDispatcher.ALLOWED_ORIGIN,
            isMainFrame = true,
        )
        assertNotNull(authResp)
        val authJson = Json.parseToJsonElement(authResp!!).jsonObject
        assertTrue(authJson["ok"]!!.jsonPrimitive.boolean)
        assertFalse(authJson["result"]!!.jsonObject["paired"]!!.jsonPrimitive.boolean)

        val qrResp = dispatcher.handleMessage(
            rawMessage = """{"id":"nb_2","method":"scanQrCode"}""",
            sourceOrigin = PurrcyBridgeDispatcher.ALLOWED_ORIGIN,
            isMainFrame = true,
        )
        assertNotNull(qrResp)
        val qrJson = Json.parseToJsonElement(qrResp!!).jsonObject
        assertTrue(qrJson["ok"]!!.jsonPrimitive.boolean)
        assertEquals("ABCD-1234", qrJson["result"]!!.jsonObject["code"]!!.jsonPrimitive.content)
    }

    @Test
    fun `companion settings methods update state and unknown method returns 404`() = runTest {
        val allowlistResp = dispatcher.handleMessage(
            rawMessage = """{"id":"nb_3","method":"setNotificationAllowlist","params":{"packages":["com.whatsapp"]}}""",
            sourceOrigin = PurrcyBridgeDispatcher.ALLOWED_ORIGIN,
            isMainFrame = true,
        )
        val allowlistJson = Json.parseToJsonElement(allowlistResp!!).jsonObject
        assertTrue(allowlistJson["ok"]!!.jsonPrimitive.boolean)
        assertEquals(
            listOf("com.whatsapp"),
            allowlistJson["result"]!!.jsonArray.map { it.jsonPrimitive.content },
        )

        val unknownResp = dispatcher.handleMessage(
            rawMessage = """{"id":"nb_4","method":"doesNotExist"}""",
            sourceOrigin = PurrcyBridgeDispatcher.ALLOWED_ORIGIN,
            isMainFrame = true,
        )
        val unknownJson = Json.parseToJsonElement(unknownResp!!).jsonObject
        assertFalse(unknownJson["ok"]!!.jsonPrimitive.boolean)
        assertEquals("404", unknownJson["status"]!!.jsonPrimitive.content)
    }
}
