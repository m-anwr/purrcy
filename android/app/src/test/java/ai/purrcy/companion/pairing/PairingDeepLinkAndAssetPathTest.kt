package ai.purrcy.companion.pairing

import ai.purrcy.companion.auth.PublicAuthState
import ai.purrcy.companion.qr.QrCodeDecoder
import ai.purrcy.companion.webview.WebAssetPathHandler
import com.google.zxing.BarcodeFormat
import com.google.zxing.qrcode.QRCodeWriter
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class PairingDeepLinkAndAssetPathTest {

    @Test
    fun `parses purrcy pair deep link fragment and builds webview pair url`() {
        val raw = "purrcy://pair#host=https%3A%2F%2Fpurrcy.example.com&code=PAIR-1234"
        assertTrue(PairingDeepLink.isPairingUri(raw))

        val parsed = PairingDeepLink.parse(raw)
        assertEquals("https://purrcy.example.com", parsed.hostUrl)
        assertEquals("PAIR-1234", parsed.code)

        val url = PairingDeepLink.buildWebViewPairUrl(parsed)
        assertEquals(
            "https://appassets.androidplatform.net/pair#host=https%3A%2F%2Fpurrcy.example.com&code=PAIR-1234",
            url,
        )
    }

    @Test
    fun `accepts app purrcy ai https App Link pairing URIs`() {
        val raw = "https://app.purrcy.ai/pair#host=https%3A%2F%2Fmybox.tailnet.ts.net&code=APP-5678"
        assertTrue(PairingDeepLink.isPairingUri(raw))

        val parsed = PairingDeepLink.parse(raw)
        assertEquals("https://mybox.tailnet.ts.net", parsed.hostUrl)
        assertEquals("APP-5678", parsed.code)
    }

    @Test
    fun `rejects non-pairing URIs`() {
        assertFalse(PairingDeepLink.isPairingUri("https://example.com/pair#code=123"))
        assertFalse(PairingDeepLink.isPairingUri("purrcy://other"))
        assertFalse(PairingDeepLink.isPairingUri(null))
    }

    @Test
    fun `drops invalid or public cleartext hostUrl during deep-link parsing while preserving private LAN http`() {
        val lanLink = PairingDeepLink.parse("purrcy://pair#host=http%3A%2F%2F192.168.1.50%3A8787&code=LAN-1234")
        assertEquals("http://192.168.1.50:8787", lanLink.hostUrl)
        assertEquals("LAN-1234", lanLink.code)

        val publicHttp = PairingDeepLink.parse("purrcy://pair#host=http%3A%2F%2Fevil.example.com&code=BAD-1")
        assertNull(publicHttp.hostUrl)
        assertEquals("BAD-1", publicHttp.code)

        val userinfo = PairingDeepLink.parse("purrcy://pair#host=https%3A%2F%2Fuser%3Apass%40host.example&code=BAD-2")
        assertNull(userinfo.hostUrl)

        val jsScheme = PairingDeepLink.parse("purrcy://pair#host=javascript%3Aalert(1)&code=BAD-3")
        assertNull(jsScheme.hostUrl)
    }

    @Test
    fun `normalizes web asset paths and blocks traversal`() {
        assertEquals("index.html", WebAssetPathHandler.normalizePath(""))
        assertEquals("index.html", WebAssetPathHandler.normalizePath("/assets/web/"))
        assertEquals("_nuxt/entry.js", WebAssetPathHandler.normalizePath("/assets/web/_nuxt/entry.js"))
        assertEquals("_nuxt/entry.js", WebAssetPathHandler.normalizePath("/_nuxt/entry.js"))
        assertEquals("pair", WebAssetPathHandler.normalizePath("/pair?foo=bar#baz"))
        assertNull(WebAssetPathHandler.normalizePath("../secret.txt"))
        assertNull(WebAssetPathHandler.normalizePath("/assets/web/../../etc/passwd"))

        assertTrue(WebAssetPathHandler.isSpaRoute("pair"))
        assertTrue(WebAssetPathHandler.isSpaRoute("index.html"))
        assertFalse(WebAssetPathHandler.isSpaRoute("_nuxt/chunk.js"))
        assertEquals("application/javascript", WebAssetPathHandler.guessMimeType("entry.mjs"))
        assertEquals("image/webp", WebAssetPathHandler.guessMimeType("mascot/greeting.webp"))
        assertEquals("application/manifest+json", WebAssetPathHandler.guessMimeType("manifest.webmanifest"))
    }

    @Test
    fun `QrCodeDecoder decodes generated pairing QR code from YUV luminance`() {
        val payload = "purrcy://pair#host=https://purrcy.example.com&code=SCAN-9876"
        val size = 256
        val matrix = QRCodeWriter().encode(payload, BarcodeFormat.QR_CODE, size, size)
        val yPlane = ByteArray(size * size) { idx ->
            val x = idx % size
            val y = idx / size
            if (matrix.get(x, y)) 0x00.toByte() else 0xFF.toByte()
        }

        val decoded = QrCodeDecoder().decodeYuv(yPlane = yPlane, width = size, height = size)
        assertEquals(payload, decoded)
    }

    @Test
    fun `planNavigation navigates immediately when unpaired and requests confirmation naming current host when paired`() {
        val raw = "purrcy://pair#host=https%3A%2F%2Fnew-host.example&code=NEW-1234"
        val unpaired = PublicAuthState(paired = false)
        val immediate = PairingDeepLink.planNavigation(raw, unpaired)
        assertTrue(immediate is PairingNavigationPlan.NavigateImmediately)
        assertEquals(
            "https://appassets.androidplatform.net/pair#host=https%3A%2F%2Fnew-host.example&code=NEW-1234",
            (immediate as PairingNavigationPlan.NavigateImmediately).pairUrl,
        )

        val paired = PublicAuthState(
            paired = true,
            hostUrl = "https://old-host.example",
            deviceId = "dev_1",
            deviceName = "Pixel 9",
        )
        val confirm = PairingDeepLink.planNavigation(raw, paired)
        assertTrue(confirm is PairingNavigationPlan.ConfirmReplacePairing)
        val replace = confirm as PairingNavigationPlan.ConfirmReplacePairing
        assertEquals("https://old-host.example", replace.currentHostUrl)
        assertTrue(replace.message.contains("https://old-host.example"))
        assertEquals(
            "https://appassets.androidplatform.net/pair#host=https%3A%2F%2Fnew-host.example&code=NEW-1234&confirmed=1",
            replace.pairUrl,
        )

        // Untrusted external deep links cannot inject confirmed=1 into unconfirmed navigation
        val forged = "purrcy://pair#host=https%3A%2F%2Fnew-host.example&code=NEW-1234&confirmed=1"
        val forgedImmediate = PairingDeepLink.planNavigation(forged, unpaired) as PairingNavigationPlan.NavigateImmediately
        assertFalse(forgedImmediate.pairUrl.contains("confirmed="))
    }
}
