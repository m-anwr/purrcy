package ai.purrcy.companion.pairing

import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test
import java.io.IOException

class HostUrlPolicyTest {

    private lateinit var server: MockWebServer

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    @Test
    fun `accepts valid https host URLs and normalizes trailing slash`() {
        val r1 = HostUrlPolicy.validate("https://purrcy.example.com/")
        assertTrue(r1 is HostUrlValidation.Valid)
        assertEquals("https://purrcy.example.com", (r1 as HostUrlValidation.Valid).normalizedUrl)

        val r2 = HostUrlPolicy.validate("  HTTPS://mybox.tailnet.ts.net:8443/  ")
        assertTrue(r2 is HostUrlValidation.Valid)
        assertEquals("https://mybox.tailnet.ts.net:8443", (r2 as HostUrlValidation.Valid).normalizedUrl)
    }

    @Test
    fun `accepts cleartext http only for loopback and RFC1918 private LAN addresses`() {
        val allowed = listOf(
            "http://localhost:8787",
            "http://LOCALHOST:8787/",
            "http://127.0.0.1:8787",
            "http://127.255.255.254:8787",
            "http://[::1]:8787",
            "http://10.0.0.1:8787",
            "http://10.255.255.254:8787",
            "http://172.16.0.1:8787",
            "http://172.31.255.254:8787",
            "http://192.168.0.1:8787",
            "http://192.168.1.42:8787",
        )
        for (url in allowed) {
            val result = HostUrlPolicy.validate(url)
            assertTrue("Expected $url to be valid, got $result", result is HostUrlValidation.Valid)
        }
    }

    @Test
    fun `rejects public cleartext http hosts`() {
        val rejected = listOf(
            "http://example.com",
            "http://purrcy.example.com:8787",
            "http://mybox.tailnet.ts.net",
            "http://8.8.8.8:8787",
            "http://172.15.255.255:8787",
            "http://172.32.0.1:8787",
            "http://192.169.0.1:8787",
            "http://100.64.0.1:8787",
        )
        for (url in rejected) {
            val result = HostUrlPolicy.validate(url)
            assertTrue("Expected $url to be rejected, got $result", result is HostUrlValidation.Invalid)
        }
    }

    @Test
    fun `rejects non-http schemes, embedded userinfo, and malformed hosts`() {
        val rejected = listOf(
            "",
            "   ",
            "not-a-url",
            "javascript:alert(1)",
            "file:///etc/passwd",
            "ftp://192.168.1.1:21",
            "ws://localhost:8787",
            "data:text/html,hi",
            "https://user:pass@purrcy.example.com",
            "https://user@purrcy.example.com",
            "http://admin:secret@192.168.1.10:8787",
            "https://",
            "http://",
            "https://host with spaces.example",
            "https://example.com:99999",
            "https://example.com?foo=bar",
            "https://example.com#frag",
        )
        for (url in rejected) {
            val result = HostUrlPolicy.validate(url)
            assertTrue("Expected '$url' to be rejected, got $result", result is HostUrlValidation.Invalid)
        }
    }

    @Test
    fun `webView request guard blocks public cleartext http and allows loopback, RFC1918, and https`() {
        assertTrue(HostUrlPolicy.isWebViewRequestAllowed("https", "appassets.androidplatform.net"))
        assertTrue(HostUrlPolicy.isWebViewRequestAllowed("https", "purrcy.example.com"))
        assertTrue(HostUrlPolicy.isWebViewRequestAllowed("http", "localhost"))
        assertTrue(HostUrlPolicy.isWebViewRequestAllowed("http", "127.0.0.1"))
        assertTrue(HostUrlPolicy.isWebViewRequestAllowed("http", "::1"))
        assertTrue(HostUrlPolicy.isWebViewRequestAllowed("http", "10.0.0.5"))
        assertTrue(HostUrlPolicy.isWebViewRequestAllowed("http", "172.16.4.2"))
        assertTrue(HostUrlPolicy.isWebViewRequestAllowed("http", "192.168.1.25"))
        assertTrue(HostUrlPolicy.isWebViewRequestAllowed("data", null))
        assertTrue(HostUrlPolicy.isWebViewRequestAllowed("blob", "https://appassets.androidplatform.net"))

        assertFalse(HostUrlPolicy.isWebViewRequestAllowed("http", "example.com"))
        assertFalse(HostUrlPolicy.isWebViewRequestAllowed("http", "8.8.8.8"))
        assertFalse(HostUrlPolicy.isWebViewRequestAllowed("http", "172.32.0.1"))
        assertFalse(HostUrlPolicy.isWebViewRequestAllowed("http", null))
        assertFalse(HostUrlPolicy.isWebViewRequestAllowed("HTTP", "public.host.test"))
    }

    @Test
    fun `CleartextPolicyInterceptor allows loopback http and blocks public cleartext http`() {
        server.enqueue(MockResponse().setResponseCode(200).setBody("ok"))
        val client = OkHttpClient.Builder()
            .addInterceptor(CleartextPolicyInterceptor())
            .build()

        // Loopback MockWebServer request succeeds
        val okRequest = Request.Builder().url(server.url("/health")).build()
        client.newCall(okRequest).execute().use { resp ->
            assertEquals(200, resp.code)
        }

        // Public cleartext HTTP request is blocked before network I/O
        val blockedRequest = Request.Builder().url("http://example.com/api/health").build()
        try {
            client.newCall(blockedRequest).execute().close()
            fail("Expected CleartextPolicyInterceptor to block http://example.com")
        } catch (e: IOException) {
            assertTrue(e.message.orEmpty().contains("Cleartext HTTP", ignoreCase = true))
        }
    }
}
