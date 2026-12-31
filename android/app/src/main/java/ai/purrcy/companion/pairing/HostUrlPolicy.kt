package ai.purrcy.companion.pairing

import android.util.Log
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.Interceptor
import okhttp3.Response
import java.io.ByteArrayInputStream
import java.io.IOException
import java.net.URI

sealed interface HostUrlValidation {
    data class Valid(val normalizedUrl: String) : HostUrlValidation
    data class Invalid(val reason: String) : HostUrlValidation
}

/**
 * Enforces strict Host Node URL validation and loopback/RFC1918-only cleartext HTTP policy
 * across deep-link parsing, [ai.purrcy.companion.auth.AuthRepository], OkHttp, and WebView.
 *
 * Android's XML `network_security_config.xml` cannot express arbitrary RFC1918 CIDR ranges,
 * so `cleartextTrafficPermitted="true"` stays enabled at the XML layer while Kotlin enforces
 * this policy across every network seam.
 */
object HostUrlPolicy {

    fun validate(raw: String?): HostUrlValidation {
        val trimmed = raw?.trim().orEmpty()
        if (trimmed.isEmpty()) {
            return HostUrlValidation.Invalid("Host Node URL is required.")
        }

        val uri = runCatching { URI(trimmed) }.getOrNull()
            ?: return HostUrlValidation.Invalid("Host Node URL is malformed.")

        val scheme = uri.scheme?.lowercase()
        if (scheme != "https" && scheme != "http") {
            return HostUrlValidation.Invalid("Host Node URL must use https:// (or http:// on a local LAN/loopback address).")
        }

        if (uri.rawUserInfo != null) {
            return HostUrlValidation.Invalid("Host Node URL must not contain embedded credentials.")
        }

        if (uri.rawQuery != null || uri.rawFragment != null) {
            return HostUrlValidation.Invalid("Host Node URL must not include query parameters or fragments.")
        }

        val httpUrl = trimmed.toHttpUrlOrNull()
            ?: return HostUrlValidation.Invalid("Host Node URL has a malformed host or port.")

        if (httpUrl.username.isNotEmpty() || httpUrl.password.isNotEmpty()) {
            return HostUrlValidation.Invalid("Host Node URL must not contain embedded credentials.")
        }

        val host = httpUrl.host
        if (host.isBlank()) {
            return HostUrlValidation.Invalid("Host Node URL is missing a valid host.")
        }

        if (scheme == "http" && !isCleartextAllowed(host)) {
            return HostUrlValidation.Invalid(
                "Cleartext http:// is only allowed for loopback or private LAN (RFC1918) addresses. Use https:// for remote hosts.",
            )
        }

        val normalized = httpUrl.newBuilder()
            .query(null)
            .fragment(null)
            .build()
            .toString()
            .trimEnd('/')

        return HostUrlValidation.Valid(normalized)
    }

    /**
     * Returns `true` iff [host] is loopback (`localhost`, `127.0.0.0/8`, `::1`) or an RFC1918
     * private IPv4 address (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`).
     */
    fun isCleartextAllowed(host: String?): Boolean {
        val clean = host?.trim()?.lowercase()?.removePrefix("[")?.removeSuffix("]") ?: return false
        if (clean.isEmpty()) return false

        if (clean == "localhost" || clean == "::1" || clean == "0:0:0:0:0:0:0:1") {
            return true
        }

        val octets = parseIpv4Octets(clean) ?: return false
        val a = octets[0]
        val b = octets[1]
        return when {
            a == 127 -> true // 127.0.0.0/8 loopback
            a == 10 -> true // 10.0.0.0/8 RFC1918
            a == 172 && b in 16..31 -> true // 172.16.0.0/12 RFC1918
            a == 192 && b == 168 -> true // 192.168.0.0/16 RFC1918
            else -> false
        }
    }

    /**
     * WebView subresource/navigation guard: blocks cleartext `http://` requests to any host
     * outside loopback and RFC1918 private LAN ranges.
     */
    fun isWebViewRequestAllowed(scheme: String?, host: String?): Boolean {
        val normalizedScheme = scheme?.lowercase() ?: return true
        if (normalizedScheme != "http") {
            return true
        }
        return isCleartextAllowed(host)
    }

    /**
     * Returns a `403 Forbidden` [WebResourceResponse] if [request] violates the cleartext HTTP
     * policy, or `null` if the request is allowed to proceed.
     */
    fun interceptIfBlocked(request: WebResourceRequest, tag: String): WebResourceResponse? {
        val url = request.url
        if (isWebViewRequestAllowed(url.scheme, url.host)) {
            return null
        }
        Log.w(tag, "Blocked public cleartext WebView request: $url")
        return WebResourceResponse(
            "text/plain",
            "utf-8",
            403,
            "Forbidden",
            emptyMap(),
            ByteArrayInputStream(ByteArray(0)),
        )
    }

    private fun parseIpv4Octets(host: String): IntArray? {
        val parts = host.split('.')
        if (parts.size != 4) return null
        val octets = IntArray(4)
        for (i in 0..3) {
            val part = parts[i]
            if (part.isEmpty() || part.length > 3 || !part.all { it in '0'..'9' }) {
                return null
            }
            val value = part.toIntOrNull() ?: return null
            if (value !in 0..255) return null
            octets[i] = value
        }
        return octets
    }
}

/**
 * OkHttp [Interceptor] that blocks cleartext HTTP traffic to any non-loopback, non-RFC1918 host.
 */
class CleartextPolicyInterceptor : Interceptor {
    override fun intercept(chain: Interceptor.Chain): Response {
        val request = chain.request()
        val url = request.url
        if (url.scheme.equals("http", ignoreCase = true) && !HostUrlPolicy.isCleartextAllowed(url.host)) {
            throw IOException(
                "Cleartext HTTP is only permitted for loopback and RFC1918 private LAN addresses (blocked host: ${url.host}).",
            )
        }
        return chain.proceed(request)
    }
}
