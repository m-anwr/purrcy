package ai.purrcy.companion.bridge

import ai.purrcy.companion.auth.AuthRepository
import ai.purrcy.companion.auth.PairOutcome
import ai.purrcy.companion.auth.PublicAuthState
import ai.purrcy.companion.auth.PublicTokenResult
import ai.purrcy.companion.pairing.PairingDeepLink
import android.annotation.SuppressLint
import android.content.Context
import android.os.Build
import android.provider.Settings
import android.webkit.WebView
import androidx.webkit.JavaScriptReplyProxy
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.encodeToJsonElement
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put

@Serializable
data class NativeQrScanResult(
    val cancelled: Boolean = false,
    val raw: String? = null,
    val hostUrl: String? = null,
    val code: String? = null,
)

@Serializable
data class CompanionStatusPayload(
    val backgroundSyncEnabled: Boolean,
    val connectionStatus: String,
    val notificationPermissionGranted: Boolean,
    val notificationListenerEnabled: Boolean,
    val batteryOptimizationIgnored: Boolean,
    val floatingBubbleEnabled: Boolean = false,
    val overlayPermissionGranted: Boolean = false,
    val isMiui: Boolean = false,
    val calendarReadGranted: Boolean = false,
    val calendarWriteGranted: Boolean = false,
    val contactsReadGranted: Boolean = false,
    val phoneStateGranted: Boolean = false,
    val callLogReadGranted: Boolean = false,
    val smsReadGranted: Boolean = false,
    val smsSendGranted: Boolean = false,
    val callPhoneGranted: Boolean = false,
    val locationGranted: Boolean = false,
    val backgroundLocationGranted: Boolean = false,
    val activityRecognitionGranted: Boolean = false,
    val bluetoothConnectGranted: Boolean = false,
)

@Serializable
data class InstalledAppPayload(
    val packageName: String,
    val label: String,
)

/**
 * Resolves a human-friendly Android device name for Pairing, preferring the user-configured
 * system device name (`Settings.Global.DEVICE_NAME`) and falling back to manufacturer + model.
 */
object DeviceNameResolver {
    fun resolve(
        settingsDeviceName: String?,
        manufacturer: String?,
        model: String?,
    ): String {
        val custom = settingsDeviceName?.trim()?.takeIf { it.isNotEmpty() }
        if (custom != null) return custom

        val cleanManufacturer = manufacturer?.trim().orEmpty()
        val cleanModel = model?.trim().orEmpty()
        if (cleanModel.isEmpty() && cleanManufacturer.isEmpty()) {
            return "Android Device"
        }
        if (cleanManufacturer.isEmpty()) return cleanModel
        if (cleanModel.isEmpty()) return capitalizeFirst(cleanManufacturer)

        return if (cleanModel.startsWith(cleanManufacturer, ignoreCase = true)) {
            capitalizeFirst(cleanModel)
        } else {
            "${capitalizeFirst(cleanManufacturer)} $cleanModel"
        }
    }

    fun fromContext(context: Context): String {
        val systemName = runCatching {
            Settings.Global.getString(context.contentResolver, Settings.Global.DEVICE_NAME)
        }.getOrNull()
        return resolve(systemName, Build.MANUFACTURER, Build.MODEL)
    }

    private fun capitalizeFirst(value: String): String =
        value.replaceFirstChar { if (it.isLowerCase()) it.titlecase() else it.toString() }
}

/**
 * Host platform callbacks invoked by [PurrcyBridgeDispatcher] for UI/system actions.
 */
interface NativeBridgeHost {
    suspend fun getDeviceName(): String = DeviceNameResolver.resolve(null, Build.MANUFACTURER, Build.MODEL)
    suspend fun scanQrCode(): NativeQrScanResult
    suspend fun getCompanionStatus(): CompanionStatusPayload
    suspend fun setBackgroundSync(enabled: Boolean): CompanionStatusPayload
    suspend fun openBatterySettings()
    suspend fun setFloatingBubbleEnabled(enabled: Boolean): CompanionStatusPayload = getCompanionStatus()
    suspend fun openOverlayPermissionSettings() {}
    suspend fun requestNotificationPermission(): Boolean
    suspend fun requestPermissions(permissions: List<String>): Map<String, Boolean> = emptyMap()
    suspend fun openNotificationChannels()
    suspend fun openNotificationListenerSettings()
    suspend fun getInstalledApps(): List<InstalledAppPayload>
    suspend fun getNotificationAllowlist(): List<String>
    suspend fun setNotificationAllowlist(packages: List<String>): List<String>
    suspend fun getDeviceToolSwitches(): Map<String, Boolean>
    suspend fun setDeviceToolSwitch(toolName: String, enabled: Boolean): Map<String, Boolean>
    suspend fun saveTextFile(filename: String, mimeType: String, content: String): Boolean = false
    fun onAuthStateChanged() {}
}

/**
 * Pure-Kotlin request/response dispatcher for the `purrcyNative` WebView bridge (ADR-0019).
 *
 * Enforces strict origin and main-frame checks as defense-in-depth alongside
 * `WebViewCompat.addWebMessageListener("purrcyNative", ALLOWED_ORIGINS, ...)`.
 */
class PurrcyBridgeDispatcher(
    private val authRepository: AuthRepository,
    private val host: NativeBridgeHost,
) {
    private val json = Json {
        ignoreUnknownKeys = true
        encodeDefaults = true
        explicitNulls = true
    }

    fun isOriginAllowed(sourceOrigin: String, isMainFrame: Boolean): Boolean {
        return isMainFrame && sourceOrigin == ALLOWED_ORIGIN
    }

    /**
     * Handles a single JSON request frame from JS and returns the JSON response frame,
     * or `null` if the origin/frame is unauthorized or the frame is malformed.
     */
    suspend fun handleMessage(
        rawMessage: String,
        sourceOrigin: String,
        isMainFrame: Boolean,
    ): String? {
        if (!isOriginAllowed(sourceOrigin, isMainFrame)) {
            return null
        }

        val root = runCatching { json.parseToJsonElement(rawMessage).jsonObject }.getOrNull()
            ?: return null
        val id = root["id"]?.jsonPrimitive?.content ?: return null
        val method = root["method"]?.jsonPrimitive?.content
            ?: return encodeError(id, "Missing bridge method")
        val params = root["params"] as? JsonObject

        return try {
            val result: JsonElement = when (method) {
                "getAuthState" -> json.encodeToJsonElement(
                    PublicAuthState.serializer(),
                    authRepository.getAuthState(),
                )
                "getAccessToken" -> {
                    val token = authRepository.getValidAccessToken() ?: authRepository.getAccessToken()
                    if (token != null) JsonPrimitive(token) else JsonNull
                }
                "refreshTokens" -> {
                    val refreshed = authRepository.refreshTokens()
                    if (refreshed != null) {
                        json.encodeToJsonElement(PublicTokenResult.serializer(), refreshed)
                    } else {
                        JsonNull
                    }
                }
                "pair" -> handlePair(params)
                "disconnect" -> {
                    authRepository.disconnect()
                    host.onAuthStateChanged()
                    JsonNull
                }
                "getDeviceName" -> JsonPrimitive(host.getDeviceName())
                "scanQrCode" -> json.encodeToJsonElement(
                    NativeQrScanResult.serializer(),
                    host.scanQrCode(),
                )
                "getCompanionStatus" -> json.encodeToJsonElement(
                    CompanionStatusPayload.serializer(),
                    host.getCompanionStatus(),
                )
                "setBackgroundSync" -> {
                    val enabled = params?.get("enabled")?.jsonPrimitive?.booleanOrNull
                        ?: throw IllegalArgumentException("Missing 'enabled' boolean parameter")
                    json.encodeToJsonElement(
                        CompanionStatusPayload.serializer(),
                        host.setBackgroundSync(enabled),
                    )
                }
                "openBatterySettings" -> {
                    host.openBatterySettings()
                    JsonNull
                }
                "setFloatingBubbleEnabled" -> {
                    val enabled = params?.get("enabled")?.jsonPrimitive?.booleanOrNull
                        ?: throw IllegalArgumentException("Missing 'enabled' boolean parameter")
                    json.encodeToJsonElement(
                        CompanionStatusPayload.serializer(),
                        host.setFloatingBubbleEnabled(enabled),
                    )
                }
                "openOverlayPermissionSettings" -> {
                    host.openOverlayPermissionSettings()
                    JsonNull
                }
                "requestNotificationPermission" -> buildJsonObject {
                    put("granted", host.requestNotificationPermission())
                }
                "requestPermissions" -> {
                    val permissions = params?.get("permissions")?.jsonArray
                        ?.mapNotNull { it.jsonPrimitive.content.takeIf(String::isNotBlank) }
                        ?: emptyList()
                    json.encodeToJsonElement(host.requestPermissions(permissions))
                }
                "openNotificationChannels" -> {
                    host.openNotificationChannels()
                    JsonNull
                }
                "openNotificationListenerSettings" -> {
                    host.openNotificationListenerSettings()
                    JsonNull
                }
                "getInstalledApps" -> json.encodeToJsonElement(host.getInstalledApps())
                "getNotificationAllowlist" -> json.encodeToJsonElement(host.getNotificationAllowlist())
                "setNotificationAllowlist" -> {
                    val packages = params?.get("packages")?.jsonArray
                        ?.mapNotNull { it.jsonPrimitive.content.takeIf(String::isNotBlank) }
                        ?: emptyList()
                    json.encodeToJsonElement(host.setNotificationAllowlist(packages))
                }
                "getDeviceToolSwitches" -> json.encodeToJsonElement(host.getDeviceToolSwitches())
                "setDeviceToolSwitch" -> {
                    val toolName = params?.get("toolName")?.jsonPrimitive?.content
                        ?: throw IllegalArgumentException("Missing 'toolName' parameter")
                    val enabled = params["enabled"]?.jsonPrimitive?.booleanOrNull
                        ?: throw IllegalArgumentException("Missing 'enabled' boolean parameter")
                    json.encodeToJsonElement(host.setDeviceToolSwitch(toolName, enabled))
                }
                "saveTextFile" -> {
                    val filename = params?.get("filename")?.jsonPrimitive?.content?.trim()
                        ?.takeIf(String::isNotEmpty)
                        ?: throw IllegalArgumentException("Missing 'filename' parameter")
                    val mimeType = params["mimeType"]?.jsonPrimitive?.content?.trim()
                        ?.takeIf(String::isNotEmpty)
                        ?: "text/html"
                    val content = params["content"]?.jsonPrimitive?.content
                        ?: throw IllegalArgumentException("Missing 'content' parameter")
                    buildJsonObject {
                        put("saved", host.saveTextFile(filename, mimeType, content))
                    }
                }
                else -> return encodeError(id, "Unknown bridge method: $method", status = 404)
            }
            encodeSuccess(id, result)
        } catch (e: IllegalArgumentException) {
            encodeError(id, e.message ?: "Invalid bridge parameters", status = 400)
        } catch (e: Exception) {
            encodeError(id, e.message ?: "Android bridge call failed", status = 500)
        }
    }

    private suspend fun handlePair(params: JsonObject?): JsonElement {
        val hostUrl = params?.get("hostUrl")?.jsonPrimitive?.content.orEmpty()
        val code = params?.get("code")?.jsonPrimitive?.content.orEmpty()
        val deviceName = params?.get("deviceName")?.jsonPrimitive?.content.orEmpty()
        return when (val outcome = authRepository.pair(hostUrl, code, deviceName)) {
            is PairOutcome.Success -> {
                host.onAuthStateChanged()
                buildJsonObject {
                    put("ok", true)
                    put("tokens", json.encodeToJsonElement(PublicTokenResult.serializer(), outcome.tokens))
                }
            }
            is PairOutcome.Failure -> buildJsonObject {
                put("ok", false)
                put("status", outcome.status)
                if (outcome.error != null) {
                    put("error", outcome.error)
                }
            }
        }
    }

    fun encodeNavigateToRefEvent(ref: String): String {
        val obj = buildJsonObject {
            put("event", "navigateToRef")
            put("ref", ref)
        }
        return json.encodeToString(JsonObject.serializer(), obj)
    }

    private fun encodeSuccess(id: String, result: JsonElement): String {
        val obj = buildJsonObject {
            put("id", id)
            put("ok", true)
            put("result", result)
        }
        return json.encodeToString(JsonObject.serializer(), obj)
    }

    private fun encodeError(id: String, message: String, status: Int? = null): String {
        val obj = buildJsonObject {
            put("id", id)
            put("ok", false)
            put("error", message)
            if (status != null) {
                put("status", status)
            }
        }
        return json.encodeToString(JsonObject.serializer(), obj)
    }

    companion object {
        const val JS_OBJECT_NAME = "purrcyNative"
        const val ALLOWED_ORIGIN = PairingDeepLink.APP_ASSETS_ORIGIN
        val ALLOWED_ORIGINS: Set<String> = setOf(ALLOWED_ORIGIN)
    }
}

/**
 * Registers [PurrcyBridgeDispatcher] on a [WebView] via `WebViewCompat.addWebMessageListener`,
 * restricted strictly to [PurrcyBridgeDispatcher.ALLOWED_ORIGINS].
 */
class PurrcyWebMessageBridge(
    private val dispatcher: PurrcyBridgeDispatcher,
    private val scope: CoroutineScope,
) {
    @Volatile
    private var activeReplyProxy: JavaScriptReplyProxy? = null

    @Volatile
    private var pendingNavigateRef: String? = null

    @SuppressLint("RequiresFeature")
    fun attachTo(webView: WebView): Boolean {
        if (!WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) {
            return false
        }
        WebViewCompat.addWebMessageListener(
            webView,
            PurrcyBridgeDispatcher.JS_OBJECT_NAME,
            PurrcyBridgeDispatcher.ALLOWED_ORIGINS,
        ) { _, message, sourceOrigin, isMainFrame, replyProxy ->
            val originString = sourceOrigin.toString()
            if (!dispatcher.isOriginAllowed(originString, isMainFrame)) {
                return@addWebMessageListener
            }
            activeReplyProxy = replyProxy
            val queuedRef = pendingNavigateRef
            if (queuedRef != null) {
                pendingNavigateRef = null
                replyProxy.postMessage(dispatcher.encodeNavigateToRefEvent(queuedRef))
            }
            val raw = message.data ?: return@addWebMessageListener
            scope.launch {
                val response = dispatcher.handleMessage(raw, originString, isMainFrame)
                if (response != null) {
                    replyProxy.postMessage(response)
                }
            }
        }
        return true
    }

    fun emitNavigateToRef(ref: String): Boolean {
        val clean = ref.trim()
        if (clean.isEmpty()) return false
        val proxy = activeReplyProxy
        if (proxy == null) {
            pendingNavigateRef = clean
            return false
        }
        proxy.postMessage(dispatcher.encodeNavigateToRefEvent(clean))
        return true
    }
}
