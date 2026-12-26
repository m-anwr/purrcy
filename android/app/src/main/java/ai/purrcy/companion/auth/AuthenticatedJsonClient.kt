package ai.purrcy.companion.auth

import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody

/**
 * Shared authenticated JSON POST helper with single-flight 401 token refresh retry.
 */
class AuthenticatedJsonClient(
    private val authRepository: AuthRepository,
    private val httpClient: OkHttpClient,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
) {
    suspend fun postJsonWithAuthRetry(path: String, jsonBody: String): Boolean {
        val creds = authRepository.loadCredentials() ?: return false
        val firstToken = authRepository.getValidAccessToken(forceRefresh = false) ?: return false

        val firstStatus = executePost(creds.hostUrl, path, firstToken, jsonBody)
        if (firstStatus in 200..299) {
            return true
        }
        if (firstStatus != 401) {
            return false
        }

        val refreshedToken = authRepository.getValidAccessToken(forceRefresh = true) ?: return false
        val latestHost = authRepository.loadCredentials()?.hostUrl ?: creds.hostUrl
        val retryStatus = executePost(latestHost, path, refreshedToken, jsonBody)
        return retryStatus in 200..299
    }

    private suspend fun executePost(
        hostUrl: String,
        path: String,
        accessToken: String,
        jsonBody: String,
    ): Int = withContext(ioDispatcher) {
        val request = Request.Builder()
            .url("${AuthRepository.normalizeHostUrl(hostUrl)}$path")
            .header("Accept", "application/json")
            .header("Authorization", "Bearer $accessToken")
            .post(jsonBody.toRequestBody(JSON_MEDIA_TYPE))
            .build()
        try {
            httpClient.newCall(request).execute().use { response -> response.code }
        } catch (_: Exception) {
            0
        }
    }

    companion object {
        private val JSON_MEDIA_TYPE = "application/json; charset=utf-8".toMediaType()
    }
}
