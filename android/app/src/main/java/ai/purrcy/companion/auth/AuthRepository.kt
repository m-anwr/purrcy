package ai.purrcy.companion.auth

import ai.purrcy.companion.pairing.HostUrlPolicy
import ai.purrcy.companion.pairing.HostUrlValidation
import ai.purrcy.companion.wire.PairRequest
import android.util.Log
import ai.purrcy.companion.wire.PurrcyJson
import ai.purrcy.companion.wire.RefreshRequest
import ai.purrcy.companion.wire.TokenResponse
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.IOException

@Serializable
data class StoredAuthCredentials(
    val hostUrl: String,
    val deviceId: String,
    val deviceName: String,
    val accessToken: String,
    val refreshToken: String,
    val expiresAt: Long,
)

@Serializable
data class PublicAuthState(
    val paired: Boolean,
    val hostUrl: String? = null,
    val deviceId: String? = null,
    val deviceName: String? = null,
    val accessToken: String? = null,
    val expiresAt: Long? = null,
)

@Serializable
data class PublicTokenResult(
    val hostUrl: String,
    val deviceId: String,
    val deviceName: String,
    val accessToken: String,
    val expiresAt: Long,
)

sealed interface PairOutcome {
    data class Success(val tokens: PublicTokenResult) : PairOutcome
    data class Failure(val status: Int, val error: String?) : PairOutcome
}

/**
 * Sole owner of the Paired Device's rotating refresh token on Android (ADR-0019).
 *
 * All calls to `POST /api/auth/refresh` are serialized through [refreshMutex] and deduplicated:
 * if a concurrent caller arrives while a refresh is already rotating the same refresh token,
 * it receives the newly rotated tokens instead of re-sending the stale refresh token and
 * triggering reuse revocation on the Host Node.
 */
class AuthRepository(
    private val store: SecureStore,
    private val httpClient: OkHttpClient = OkHttpClient(),
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val clockMs: () -> Long = { System.currentTimeMillis() },
) {
    private val refreshMutex = Mutex()
    private val json = PurrcyJson.codec

    fun loadCredentials(): StoredAuthCredentials? {
        val raw = store.getString(KEY_CREDENTIALS) ?: return null
        return runCatching { json.decodeFromString(StoredAuthCredentials.serializer(), raw) }.getOrNull()
    }

    fun getAuthState(): PublicAuthState {
        val creds = loadCredentials() ?: return PublicAuthState(paired = false)
        return PublicAuthState(
            paired = true,
            hostUrl = creds.hostUrl,
            deviceId = creds.deviceId,
            deviceName = creds.deviceName,
            accessToken = creds.accessToken,
            expiresAt = creds.expiresAt,
        )
    }

    fun getAccessToken(): String? = loadCredentials()?.accessToken

    /**
     * Returns a non-expired access token, transparently invoking single-flight [refreshTokens]
     * when the cached token is expired, within [EXPIRY_LEEWAY_MS] of expiry, or [forceRefresh] is true.
     */
    suspend fun getValidAccessToken(forceRefresh: Boolean = false): String? {
        val creds = loadCredentials() ?: return null
        if (!forceRefresh && creds.expiresAt - clockMs() > EXPIRY_LEEWAY_MS) {
            return creds.accessToken
        }
        return refreshTokens()?.accessToken
    }

    suspend fun pair(hostUrl: String, code: String, deviceName: String): PairOutcome {
        val trimmedCode = code.trim()
        val trimmedName = deviceName.trim()
        if (hostUrl.isBlank() || trimmedCode.isEmpty() || trimmedName.isEmpty()) {
            return PairOutcome.Failure(
                status = 400,
                error = "Host Node URL, Pairing Code, and device name are required.",
            )
        }
        val normalizedHost = when (val validation = HostUrlPolicy.validate(hostUrl)) {
            is HostUrlValidation.Valid -> validation.normalizedUrl
            is HostUrlValidation.Invalid -> return PairOutcome.Failure(
                status = 400,
                error = validation.reason,
            )
        }

        val payload = json.encodeToString(
            PairRequest.serializer(),
            PairRequest(code = trimmedCode, deviceName = trimmedName, platform = "android"),
        )
        val request = Request.Builder()
            .url("$normalizedHost/api/auth/pair")
            .header("Accept", "application/json")
            .post(payload.toRequestBody(JSON_MEDIA_TYPE))
            .build()

        return withContext(ioDispatcher) {
            try {
                httpClient.newCall(request).execute().use { response ->
                    val body = response.body?.string().orEmpty()
                    if (!response.isSuccessful) {
                        return@withContext PairOutcome.Failure(
                            status = response.code,
                            error = extractErrorDetail(body),
                        )
                    }
                    val tokenResponse = json.decodeFromString(TokenResponse.serializer(), body)
                    val stored = persistTokenResponse(normalizedHost, tokenResponse)
                    PairOutcome.Success(stored.toPublicTokenResult())
                }
            } catch (e: IOException) {
                PairOutcome.Failure(status = 0, error = e.message ?: "Unable to reach Host Node")
            } catch (e: Exception) {
                PairOutcome.Failure(status = 0, error = e.message ?: "Pairing failed")
            }
        }
    }

    /**
     * Single-flight token refresh. Concurrent callers share one `/api/auth/refresh` round-trip
     * per refresh token generation. Returns `null` when unpaired or when the Host Node returns
     * HTTP 401 (which clears stored credentials).
     */
    suspend fun refreshTokens(): PublicTokenResult? {
        val snapshotBeforeLock = loadCredentials() ?: return null
        val observedRefreshToken = snapshotBeforeLock.refreshToken

        return refreshMutex.withLock {
            val latest = loadCredentials() ?: return@withLock null
            if (latest.refreshToken != observedRefreshToken) {
                // Another coroutine already rotated the refresh token while we waited for the lock.
                return@withLock latest.toPublicTokenResult()
            }

            val payload = json.encodeToString(
                RefreshRequest.serializer(),
                RefreshRequest(refreshToken = latest.refreshToken),
            )
            val request = Request.Builder()
                .url("${latest.hostUrl}/api/auth/refresh")
                .header("Accept", "application/json")
                .post(payload.toRequestBody(JSON_MEDIA_TYPE))
                .build()

            withContext(ioDispatcher + NonCancellable) {
                try {
                    httpClient.newCall(request).execute().use { response ->
                        val body = response.body?.string().orEmpty()
                        if (!response.isSuccessful) {
                            runCatching {
                                Log.w(TAG, "Token refresh failed with HTTP ${response.code}: ${extractErrorDetail(body) ?: body.take(120)}")
                            }
                            if (response.code == 401) {
                                store.remove(KEY_CREDENTIALS)
                            }
                            return@withContext null
                        }
                        val tokenResponse = json.decodeFromString(TokenResponse.serializer(), body)
                        val updated = persistTokenResponse(latest.hostUrl, tokenResponse)
                        updated.toPublicTokenResult()
                    }
                } catch (e: Exception) {
                    runCatching {
                        Log.w(TAG, "Token refresh exception (${e::class.java.simpleName}): ${e.message}")
                    }
                    null
                }
            }
        }
    }

    suspend fun disconnect() {
        refreshMutex.withLock {
            store.remove(KEY_CREDENTIALS)
        }
    }

    private fun persistTokenResponse(hostUrl: String, response: TokenResponse): StoredAuthCredentials {
        val stored = StoredAuthCredentials(
            hostUrl = normalizeHostUrl(hostUrl),
            deviceId = response.deviceId,
            deviceName = response.deviceName,
            accessToken = response.accessToken,
            refreshToken = response.refreshToken,
            expiresAt = clockMs() + response.expiresIn * 1000L,
        )
        store.putString(KEY_CREDENTIALS, json.encodeToString(StoredAuthCredentials.serializer(), stored))
        return stored
    }

    private fun StoredAuthCredentials.toPublicTokenResult(): PublicTokenResult = PublicTokenResult(
        hostUrl = hostUrl,
        deviceId = deviceId,
        deviceName = deviceName,
        accessToken = accessToken,
        expiresAt = expiresAt,
    )

    private fun extractErrorDetail(body: String): String? {
        if (body.isBlank()) return null
        return runCatching {
            val obj = json.parseToJsonElement(body)
            obj.toString().takeIf { it.isNotBlank() }?.let {
                val map = obj as? kotlinx.serialization.json.JsonObject ?: return@runCatching null
                val detail = map["detail"] as? kotlinx.serialization.json.JsonPrimitive
                detail?.content?.takeIf { s -> s.isNotBlank() }
            }
        }.getOrNull()
    }

    companion object {
        private const val TAG = "PurrcyAuth"
        private const val KEY_CREDENTIALS = "paired_credentials_v1"
        private const val EXPIRY_LEEWAY_MS = 30_000L
        private val JSON_MEDIA_TYPE = "application/json; charset=utf-8".toMediaType()

        fun normalizeHostUrl(hostUrl: String): String = hostUrl.trim().trimEnd('/')
    }
}
