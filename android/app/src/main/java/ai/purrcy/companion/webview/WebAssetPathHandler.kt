package ai.purrcy.companion.webview

import android.content.res.AssetManager
import android.webkit.WebResourceResponse
import androidx.webkit.WebViewAssetLoader
import java.io.IOException
import java.net.URLConnection

/**
 * Serves static `nuxt generate` files from `android/app/src/main/assets/web/` under
 * `https://appassets.androidplatform.net`.
 *
 * Supports both `/assets/web/<path>` (the canonical entry URL) and root-relative paths
 * (`/_nuxt/...`, `/mascot/...`, `/pair`) emitted by Nuxt, with SPA fallback to `index.html`
 * for extensionless client-side routes.
 */
class WebAssetPathHandler(
    private val assets: AssetManager,
    private val assetRoot: String = "web",
) : WebViewAssetLoader.PathHandler {

    override fun handle(path: String): WebResourceResponse? {
        val normalized = normalizePath(path) ?: return null

        // Direct file hit (e.g. `_nuxt/entry.js`, `mascot/greeting.webp`, `pair/index.html`)
        openAssetOrNull("$assetRoot/$normalized")?.let { stream ->
            return WebResourceResponse(guessMimeType(normalized), "UTF-8", stream)
        }

        // Directory index hit (e.g. `pair` -> `pair/index.html`)
        if (normalized.isNotEmpty() && !normalized.endsWith("/")) {
            val dirIndex = "$normalized/index.html"
            openAssetOrNull("$assetRoot/$dirIndex")?.let { stream ->
                return WebResourceResponse("text/html", "UTF-8", stream)
            }
        }

        // SPA fallback for extensionless client-side routes (never mask missing static assets)
        if (isSpaRoute(normalized)) {
            val fallback = openAssetOrNull("$assetRoot/200.html")
                ?: openAssetOrNull("$assetRoot/index.html")
            if (fallback != null) {
                return WebResourceResponse("text/html", "UTF-8", fallback)
            }
        }

        return null
    }

    private fun openAssetOrNull(assetPath: String) = try {
        assets.open(assetPath)
    } catch (_: IOException) {
        null
    }

    companion object {
        private val MIME_BY_EXTENSION = mapOf(
            "html" to "text/html",
            "htm" to "text/html",
            "js" to "application/javascript",
            "mjs" to "application/javascript",
            "css" to "text/css",
            "json" to "application/json",
            "webmanifest" to "application/manifest+json",
            "svg" to "image/svg+xml",
            "png" to "image/png",
            "jpg" to "image/jpeg",
            "jpeg" to "image/jpeg",
            "webp" to "image/webp",
            "gif" to "image/gif",
            "ico" to "image/x-icon",
            "woff" to "font/woff",
            "woff2" to "font/woff2",
            "ttf" to "font/ttf",
            "txt" to "text/plain",
            "map" to "application/json",
        )

        /**
         * Normalizes an incoming request path relative to `assets/web/`.
         * Returns `null` if the path attempts directory traversal.
         */
        fun normalizePath(rawPath: String): String? {
            val stripped = rawPath
                .substringBefore('?')
                .substringBefore('#')
                .trimStart('/')
                .let { p ->
                    when {
                        p == "assets/web" || p == "assets/web/" -> ""
                        p.startsWith("assets/web/") -> p.removePrefix("assets/web/")
                        else -> p
                    }
                }

            val segments = stripped.split('/').filter { it.isNotEmpty() }
            if (segments.any { it == ".." || it == "." || it.contains('\\') }) {
                return null
            }
            return if (segments.isEmpty()) "index.html" else segments.joinToString("/")
        }

        fun isSpaRoute(normalizedPath: String): Boolean {
            if (normalizedPath == "index.html") return true
            val lastSegment = normalizedPath.substringAfterLast('/')
            return !lastSegment.contains('.')
        }

        fun guessMimeType(path: String): String {
            val ext = path.substringAfterLast('.', "").lowercase()
            return MIME_BY_EXTENSION[ext]
                ?: URLConnection.guessContentTypeFromName(path)
                ?: "application/octet-stream"
        }
    }
}
