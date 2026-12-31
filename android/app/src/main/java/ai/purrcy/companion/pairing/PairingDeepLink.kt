package ai.purrcy.companion.pairing

import ai.purrcy.companion.auth.PublicAuthState
import java.net.URI
import java.net.URLDecoder
import java.net.URLEncoder

data class ParsedPairingLink(
    val hostUrl: String? = null,
    val code: String? = null,
) {
    val hasAnyValue: Boolean get() = !hostUrl.isNullOrBlank() || !code.isNullOrBlank()
}

sealed interface PairingNavigationPlan {
    data class NavigateImmediately(val pairUrl: String) : PairingNavigationPlan
    data class ConfirmReplacePairing(
        val currentHostUrl: String,
        val pairUrl: String,
        val message: String,
    ) : PairingNavigationPlan
}

/**
 * Parses `purrcy://pair#host=...&code=...` (as well as `https://.../pair#host=...&code=...`
 * or query-parameter variants) and builds the in-WebView `/pair#...` URL.
 */
object PairingDeepLink {

    const val APP_ASSETS_ORIGIN = "https://appassets.androidplatform.net"
    const val APP_LINK_HOST = "app.purrcy.ai"
    const val ENTRY_URL = "$APP_ASSETS_ORIGIN/"

    fun parse(raw: String?): ParsedPairingLink {
        val trimmed = raw?.trim().orEmpty()
        if (trimmed.isEmpty()) return ParsedPairingLink()

        val uri = runCatching { URI(trimmed) }.getOrNull()
        val fragmentParams = parseKeyValues(uri?.rawFragment ?: extractRawFragment(trimmed))
        val queryParams = parseKeyValues(uri?.rawQuery)

        val rawHost = (fragmentParams["host"] ?: queryParams["host"])?.trim()?.ifEmpty { null }
        val host = rawHost?.let {
            when (val validated = HostUrlPolicy.validate(it)) {
                is HostUrlValidation.Valid -> validated.normalizedUrl
                is HostUrlValidation.Invalid -> null
            }
        }
        val code = (fragmentParams["code"] ?: queryParams["code"])?.trim()?.ifEmpty { null }
        return ParsedPairingLink(hostUrl = host, code = code)
    }

    fun isPairingUri(raw: String?): Boolean {
        val trimmed = raw?.trim().orEmpty()
        if (trimmed.isEmpty()) return false
        val uri = runCatching { URI(trimmed) }.getOrNull() ?: return false
        if (uri.scheme.equals("purrcy", ignoreCase = true) &&
            uri.host.equals("pair", ignoreCase = true)
        ) {
            return true
        }
        val path = uri.path.orEmpty()
        return uri.scheme.equals("https", ignoreCase = true) &&
            uri.host.equals(APP_LINK_HOST, ignoreCase = true) &&
            (path == "/pair" || path.startsWith("/pair/"))
    }

    fun buildWebViewPairUrl(
        parsed: ParsedPairingLink,
        replaceConfirmed: Boolean = false,
    ): String {
        val parts = buildList {
            if (!parsed.hostUrl.isNullOrBlank()) {
                add("host=${encodeComponent(parsed.hostUrl)}")
            }
            if (!parsed.code.isNullOrBlank()) {
                add("code=${encodeComponent(parsed.code)}")
            }
            if (replaceConfirmed) {
                add("confirmed=1")
            }
        }
        return if (parts.isEmpty()) {
            "$APP_ASSETS_ORIGIN/pair"
        } else {
            "$APP_ASSETS_ORIGIN/pair#${parts.joinToString("&")}"
        }
    }

    /**
     * Decides whether a pairing deep link can open `/pair` immediately or must first prompt
     * the user to confirm replacing an existing pairing.
     */
    fun planNavigation(rawUri: String, authState: PublicAuthState): PairingNavigationPlan {
        val parsed = parse(rawUri)
        val existingHost = authState.hostUrl?.trim()?.takeIf { it.isNotEmpty() }
        return if (authState.paired && existingHost != null) {
            PairingNavigationPlan.ConfirmReplacePairing(
                currentHostUrl = existingHost,
                pairUrl = buildWebViewPairUrl(parsed, replaceConfirmed = true),
                message = "Already paired to $existingHost — replace existing pairing?",
            )
        } else {
            PairingNavigationPlan.NavigateImmediately(
                pairUrl = buildWebViewPairUrl(parsed, replaceConfirmed = false),
            )
        }
    }

    private fun extractRawFragment(raw: String): String? {
        val idx = raw.indexOf('#')
        return if (idx >= 0 && idx + 1 < raw.length) raw.substring(idx + 1) else null
    }

    private fun parseKeyValues(raw: String?): Map<String, String> {
        if (raw.isNullOrBlank()) return emptyMap()
        val result = linkedMapOf<String, String>()
        for (pair in raw.split('&')) {
            if (pair.isBlank()) continue
            val eqIdx = pair.indexOf('=')
            val key = if (eqIdx >= 0) decodeComponent(pair.substring(0, eqIdx)) else decodeComponent(pair)
            val value = if (eqIdx >= 0) decodeComponent(pair.substring(eqIdx + 1)) else ""
            if (key.isNotEmpty()) {
                result[key] = value
            }
        }
        return result
    }

    private fun decodeComponent(value: String): String =
        runCatching { URLDecoder.decode(value, Charsets.UTF_8.name()) }.getOrDefault(value)

    private fun encodeComponent(value: String): String =
        URLEncoder.encode(value, Charsets.UTF_8.name()).replace("+", "%20")
}
