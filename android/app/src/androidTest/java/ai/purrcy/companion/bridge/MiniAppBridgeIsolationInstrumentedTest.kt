package ai.purrcy.companion.bridge

import ai.purrcy.companion.auth.AuthRepository
import ai.purrcy.companion.auth.SecureStore
import android.os.Handler
import android.os.Looper
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import androidx.webkit.WebViewAssetLoader
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.ByteArrayInputStream
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

/**
 * Verifies on an Android WebView that `purrcyNative` is exposed to the main frame on
 * `https://appassets.androidplatform.net` and is NOT reachable from an opaque-origin
 * `sandbox="allow-scripts"` Mini-App iframe.
 */
@RunWith(AndroidJUnit4::class)
class MiniAppBridgeIsolationInstrumentedTest {

    @Test
    fun opaqueOriginMiniAppIframeCannotAccessPurrcyNative() {
        val context = ApplicationProvider.getApplicationContext<android.content.Context>()
        val latch = CountDownLatch(1)
        val mainFrameType = AtomicReference<String>()
        val iframeType = AtomicReference<String>()

        val html = """
            <!doctype html>
            <html>
            <body>
              <iframe id="miniapp" sandbox="allow-scripts" srcdoc="
                <script>
                  window.parent.postMessage({ from: 'miniapp', bridgeType: typeof window.purrcyNative }, '*');
                </script>
              "></iframe>
              <script>
                window.__mainBridgeType = typeof window.purrcyNative;
                window.addEventListener('message', function(ev) {
                  if (ev.data && ev.data.from === 'miniapp') {
                    window.__iframeBridgeType = ev.data.bridgeType;
                  }
                });
              </script>
            </body>
            </html>
        """.trimIndent()

        InstrumentationRegistry.getInstrumentation().runOnMainSync {
            val webView = WebView(context)
            webView.settings.javaScriptEnabled = true

            val assetLoader = WebViewAssetLoader.Builder()
                .setDomain("appassets.androidplatform.net")
                .addPathHandler("/test/") {
                    WebResourceResponse(
                        "text/html",
                        "UTF-8",
                        ByteArrayInputStream(html.toByteArray(Charsets.UTF_8)),
                    )
                }
                .build()

            val fakeStore = object : SecureStore {
                override fun getString(key: String): String? = null
                override fun putString(key: String, value: String) = Unit
                override fun remove(key: String) = Unit
                override fun clear() = Unit
            }
            val stubHost = object : NativeBridgeHost {
                override suspend fun scanQrCode() = NativeQrScanResult(cancelled = true)
                override suspend fun getCompanionStatus() = CompanionStatusPayload(
                    backgroundSyncEnabled = false,
                    connectionStatus = "paused",
                    notificationPermissionGranted = false,
                    notificationListenerEnabled = false,
                    batteryOptimizationIgnored = false,
                )
                override suspend fun setBackgroundSync(enabled: Boolean) = getCompanionStatus()
                override suspend fun openBatterySettings() = Unit
                override suspend fun requestNotificationPermission() = false
                override suspend fun openNotificationChannels() = Unit
                override suspend fun openNotificationListenerSettings() = Unit
                override suspend fun getInstalledApps() = emptyList<InstalledAppPayload>()
                override suspend fun getNotificationAllowlist() = emptyList<String>()
                override suspend fun setNotificationAllowlist(packages: List<String>) = emptyList<String>()
                override suspend fun getDeviceToolSwitches() = emptyMap<String, Boolean>()
                override suspend fun setDeviceToolSwitch(toolName: String, enabled: Boolean) = emptyMap<String, Boolean>()
            }

            val dispatcher = PurrcyBridgeDispatcher(AuthRepository(fakeStore), stubHost)
            val bridge = PurrcyWebMessageBridge(dispatcher, CoroutineScope(SupervisorJob() + Dispatchers.Main))
            assertTrue(bridge.attachTo(webView))

            webView.webViewClient = object : WebViewClient() {
                override fun shouldInterceptRequest(
                    view: WebView,
                    request: WebResourceRequest,
                ): WebResourceResponse? = assetLoader.shouldInterceptRequest(request.url)

                override fun onPageFinished(view: WebView, url: String) {
                    Handler(Looper.getMainLooper()).postDelayed(
                        {
                            view.evaluateJavascript(
                                "JSON.stringify({main: window.__mainBridgeType, iframe: window.__iframeBridgeType})",
                            ) { result ->
                                mainFrameType.set(result)
                                iframeType.set(result)
                                latch.countDown()
                            }
                        },
                        500L,
                    )
                }
            }

            webView.loadUrl("https://appassets.androidplatform.net/test/index.html")
        }

        assertTrue("Timed out waiting for WebView bridge isolation check", latch.await(10, TimeUnit.SECONDS))
        val raw = mainFrameType.get().orEmpty()
        assertTrue("Main frame should see purrcyNative object: $raw", raw.contains("\\\"main\\\":\\\"object\\\""))
        assertTrue("Opaque-origin iframe must NOT see purrcyNative: $raw", raw.contains("\\\"iframe\\\":\\\"undefined\\\""))
        assertEquals(mainFrameType.get(), iframeType.get())
    }
}
