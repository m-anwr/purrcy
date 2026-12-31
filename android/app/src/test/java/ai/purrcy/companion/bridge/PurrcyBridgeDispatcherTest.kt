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
    var deviceName = "Anwer's Pixel 9"
    var backgroundSync = true
    var floatingBubble = false
    var overlayPermission = false
    var openedOverlaySettings = false
    var allowlist = listOf("org.telegram.messenger")
    var switches = mutableMapOf("android_device_status" to true, "android_open_url" to true)
    var qrResult = NativeQrScanResult(
        cancelled = false,
        raw = "purrcy://pair#host=https://purrcy.example.com&code=ABCD-1234",
        hostUrl = "https://purrcy.example.com",
        code = "ABCD-1234",
    )

    override suspend fun scanQrCode(): NativeQrScanResult = qrResult
    override suspend fun getDeviceName(): String = deviceName

    override suspend fun getCompanionStatus(): CompanionStatusPayload = CompanionStatusPayload(
        backgroundSyncEnabled = backgroundSync,
        connectionStatus = if (backgroundSync) "disconnected" else "paused",
        notificationPermissionGranted = true,
        notificationListenerEnabled = false,
        batteryOptimizationIgnored = true,
        floatingBubbleEnabled = floatingBubble,
        overlayPermissionGranted = overlayPermission,
        isMiui = false,
    )

    override suspend fun setBackgroundSync(enabled: Boolean): CompanionStatusPayload {
        backgroundSync = enabled
        return getCompanionStatus()
    }

    override suspend fun setFloatingBubbleEnabled(enabled: Boolean): CompanionStatusPayload {
        floatingBubble = enabled
        return getCompanionStatus()
    }

    override suspend fun openOverlayPermissionSettings() {
        openedOverlaySettings = true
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

    var lastSavedFile: Triple<String, String, String>? = null
    override suspend fun saveTextFile(filename: String, mimeType: String, content: String): Boolean {
        lastSavedFile = Triple(filename, mimeType, content)
        return true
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

    @Test
    fun `saveTextFile delegates to host and validates required params`() = runTest {
        val okResp = dispatcher.handleMessage(
            rawMessage = """{"id":"nb_5","method":"saveTextFile","params":{"filename":"german-quiz.html","mimeType":"text/html","content":"<html>hi</html>"}}""",
            sourceOrigin = PurrcyBridgeDispatcher.ALLOWED_ORIGIN,
            isMainFrame = true,
        )
        val okJson = Json.parseToJsonElement(okResp!!).jsonObject
        assertTrue(okJson["ok"]!!.jsonPrimitive.boolean)
        assertTrue(okJson["result"]!!.jsonObject["saved"]!!.jsonPrimitive.boolean)
        assertEquals(
            Triple("german-quiz.html", "text/html", "<html>hi</html>"),
            host.lastSavedFile,
        )

        val badResp = dispatcher.handleMessage(
            rawMessage = """{"id":"nb_6","method":"saveTextFile","params":{"filename":"only-name.html"}}""",
            sourceOrigin = PurrcyBridgeDispatcher.ALLOWED_ORIGIN,
            isMainFrame = true,
        )
        val badJson = Json.parseToJsonElement(badResp!!).jsonObject
        assertFalse(badJson["ok"]!!.jsonPrimitive.boolean)
        assertEquals("400", badJson["status"]!!.jsonPrimitive.content)
    }

    @Test
    fun `floating bubble bridge methods report status, toggle preference, and open overlay settings`() = runTest {
        val initialResp = dispatcher.handleMessage(
            rawMessage = """{"id":"nb_7","method":"getCompanionStatus"}""",
            sourceOrigin = PurrcyBridgeDispatcher.ALLOWED_ORIGIN,
            isMainFrame = true,
        )
        val initialResult = Json.parseToJsonElement(initialResp!!).jsonObject["result"]!!.jsonObject
        assertFalse(initialResult["floatingBubbleEnabled"]!!.jsonPrimitive.boolean)
        assertFalse(initialResult["overlayPermissionGranted"]!!.jsonPrimitive.boolean)

        val enableResp = dispatcher.handleMessage(
            rawMessage = """{"id":"nb_8","method":"setFloatingBubbleEnabled","params":{"enabled":true}}""",
            sourceOrigin = PurrcyBridgeDispatcher.ALLOWED_ORIGIN,
            isMainFrame = true,
        )
        val enableJson = Json.parseToJsonElement(enableResp!!).jsonObject
        assertTrue(enableJson["ok"]!!.jsonPrimitive.boolean)
        assertTrue(enableJson["result"]!!.jsonObject["floatingBubbleEnabled"]!!.jsonPrimitive.boolean)

        val permResp = dispatcher.handleMessage(
            rawMessage = """{"id":"nb_9","method":"openOverlayPermissionSettings"}""",
            sourceOrigin = PurrcyBridgeDispatcher.ALLOWED_ORIGIN,
            isMainFrame = true,
        )
        assertTrue(Json.parseToJsonElement(permResp!!).jsonObject["ok"]!!.jsonPrimitive.boolean)
        assertTrue(host.openedOverlaySettings)
    }

    @Test
    fun `getDeviceName RPC returns native device name from host`() = runTest {
        val resp = dispatcher.handleMessage(
            rawMessage = """{"id":"nb_10","method":"getDeviceName"}""",
            sourceOrigin = PurrcyBridgeDispatcher.ALLOWED_ORIGIN,
            isMainFrame = true,
        )
        assertNotNull(resp)
        val parsed = Json.parseToJsonElement(resp!!).jsonObject
        assertTrue(parsed["ok"]!!.jsonPrimitive.boolean)
        assertEquals("Anwer's Pixel 9", parsed["result"]!!.jsonPrimitive.content)
    }

    @Test
    fun `DeviceNameResolver prefers system device name and falls back cleanly to manufacturer plus model`() {
        assertEquals(
            "Anwer's Pixel 9",
            DeviceNameResolver.resolve("  Anwer's Pixel 9  ", "Google", "Pixel 9"),
        )
        assertEquals(
            "Google Pixel 9",
            DeviceNameResolver.resolve(null, "Google", "Pixel 9"),
        )
        assertEquals(
            "Google Pixel 9",
            DeviceNameResolver.resolve("   ", "Google", "Google Pixel 9"),
        )
        assertEquals(
            "Samsung SM-S928B",
            DeviceNameResolver.resolve(null, "samsung", "SM-S928B"),
        )
        assertEquals(
            "Pixel 9",
            DeviceNameResolver.resolve(null, null, "Pixel 9"),
        )
        assertEquals(
            "Android Device",
            DeviceNameResolver.resolve(null, "  ", ""),
        )
    }
}
