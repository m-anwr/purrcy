package ai.purrcy.companion

import ai.purrcy.companion.auth.AuthRepository
import ai.purrcy.companion.bridge.CompanionStatusPayload
import ai.purrcy.companion.bridge.DeviceNameResolver
import ai.purrcy.companion.bridge.InstalledAppPayload
import ai.purrcy.companion.bridge.NativeBridgeHost
import ai.purrcy.companion.bridge.NativeQrScanResult
import ai.purrcy.companion.bridge.PurrcyBridgeDispatcher
import ai.purrcy.companion.bridge.PurrcyWebMessageBridge
import ai.purrcy.companion.notifications.PurrcyNotificationPoster
import ai.purrcy.companion.pairing.HostUrlPolicy
import ai.purrcy.companion.pairing.PairingDeepLink
import ai.purrcy.companion.pairing.PairingNavigationPlan
import ai.purrcy.companion.qr.QrScannerActivity
import ai.purrcy.companion.service.PurrcyDeviceService
import ai.purrcy.companion.settings.CompanionPreferences
import ai.purrcy.companion.webview.FileChooserCoordinator
import ai.purrcy.companion.webview.FileChooserPlan
import ai.purrcy.companion.webview.WebAssetPathHandler
import ai.purrcy.companion.webview.WebViewFileChooser
import android.Manifest
import android.annotation.SuppressLint
import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.util.Log
import android.view.ViewGroup
import android.webkit.ConsoleMessage
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import androidx.activity.OnBackPressedCallback
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.browser.customtabs.CustomTabsIntent
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import androidx.lifecycle.lifecycleScope
import androidx.webkit.WebViewAssetLoader
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.ByteArrayInputStream
import java.io.File

class MainActivity : AppCompatActivity(), NativeBridgeHost {

    private lateinit var webView: WebView
    private lateinit var authRepository: AuthRepository
    private lateinit var companionPrefs: CompanionPreferences
    private lateinit var webMessageBridge: PurrcyWebMessageBridge

    private var pendingQrDeferred: CompletableDeferred<NativeQrScanResult>? = null
    private var pendingNotificationPermissionDeferred: CompletableDeferred<Boolean>? = null
    private var pendingMultiplePermissionsDeferred: CompletableDeferred<Map<String, Boolean>>? = null
    private var pendingSaveFileDeferred: CompletableDeferred<Boolean>? = null
    private var pendingSaveFileContent: String? = null
    private val fileChooserCoordinator = FileChooserCoordinator<Uri>()
    private var pendingCameraFile: File? = null

    private val saveFileLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult(),
    ) { result ->
        val deferred = pendingSaveFileDeferred
        val content = pendingSaveFileContent
        pendingSaveFileDeferred = null
        pendingSaveFileContent = null
        if (deferred == null) return@registerForActivityResult

        val uri = if (result.resultCode == RESULT_OK) result.data?.data else null
        if (uri == null || content == null) {
            deferred.complete(false)
            return@registerForActivityResult
        }

        lifecycleScope.launch {
            val saved = withContext(Dispatchers.IO) {
                runCatching {
                    contentResolver.openOutputStream(uri)?.use { stream ->
                        stream.write(content.toByteArray(Charsets.UTF_8))
                        stream.flush()
                        true
                    } ?: false
                }.onFailure { err ->
                    Log.e(TAG, "Failed to write exported file to $uri", err)
                }.getOrDefault(false)
            }
            deferred.complete(saved)
        }
    }

    private val filePickerLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult(),
    ) { result ->
        fileChooserCoordinator.completePickerResult(
            resultOk = result.resultCode == RESULT_OK,
            singleUri = result.data?.data,
            clipUris = WebViewFileChooser.extractClipUris(result.data),
        )
    }

    private val cameraCaptureLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult(),
    ) { result ->
        val file = pendingCameraFile
        pendingCameraFile = null
        val ok = result.resultCode == RESULT_OK && file != null && file.exists() && file.length() > 0L
        if (!ok) {
            runCatching { file?.delete() }
        }
        fileChooserCoordinator.completeCameraResult(
            resultOk = result.resultCode == RESULT_OK,
            fileHasContent = ok,
        )
    }

    private val cameraPermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        if (!fileChooserCoordinator.hasPending) return@registerForActivityResult
        if (granted) {
            launchCameraCapture()
        } else {
            fileChooserCoordinator.cancel()
        }
    }

    private val qrScannerLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult(),
    ) { result ->
        val deferred = pendingQrDeferred
        pendingQrDeferred = null
        if (deferred == null) return@registerForActivityResult

        if (result.resultCode == RESULT_OK) {
            val raw = result.data?.getStringExtra(QrScannerActivity.EXTRA_QR_RAW)
            val parsed = PairingDeepLink.parse(raw)
            deferred.complete(
                NativeQrScanResult(
                    cancelled = false,
                    raw = raw,
                    hostUrl = parsed.hostUrl,
                    code = parsed.code,
                ),
            )
        } else {
            deferred.complete(NativeQrScanResult(cancelled = true))
        }
    }

    private val notificationPermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        val deferred = pendingNotificationPermissionDeferred
        pendingNotificationPermissionDeferred = null
        deferred?.complete(granted)
    }

    private val multiplePermissionsLauncher = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions(),
    ) { grants ->
        val deferred = pendingMultiplePermissionsDeferred
        pendingMultiplePermissionsDeferred = null
        deferred?.complete(grants)
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)

        val app = application as PurrcyApplication
        authRepository = app.authRepository
        companionPrefs = app.companionPreferences
        PurrcyDeviceService.syncServiceState(this)

        val rootContainer = FrameLayout(this).apply {
            layoutParams = ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT,
            )
            setBackgroundColor(Color.TRANSPARENT)
        }

        webView = WebView(this).apply {
            layoutParams = FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT,
            )
        }
        rootContainer.addView(webView)
        setContentView(rootContainer)

        ViewCompat.setOnApplyWindowInsetsListener(rootContainer) { view, windowInsets ->
            val insets = windowInsets.getInsets(
                WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.ime(),
            )
            view.setPadding(insets.left, insets.top, insets.right, insets.bottom)
            WindowInsetsCompat.CONSUMED
        }

        configureWebView(webView)

        onBackPressedDispatcher.addCallback(
            this,
            object : OnBackPressedCallback(true) {
                override fun handleOnBackPressed() {
                    if (webView.canGoBack()) {
                        webView.goBack()
                    } else {
                        isEnabled = false
                        onBackPressedDispatcher.onBackPressed()
                    }
                }
            },
        )

        val pairingRawUri = extractPairingIntentUri(intent)
        if (pairingRawUri != null) {
            when (val plan = PairingDeepLink.planNavigation(pairingRawUri, authRepository.getAuthState())) {
                is PairingNavigationPlan.NavigateImmediately -> webView.loadUrl(plan.pairUrl)
                is PairingNavigationPlan.ConfirmReplacePairing -> {
                    webView.loadUrl(PairingDeepLink.ENTRY_URL)
                    showReplacePairingDialog(plan)
                }
            }
        } else {
            webView.loadUrl(resolveStartUrl(intent))
        }
    }

    override fun onStart() {
        super.onStart()
        PurrcyDeviceService.setMainActivityForeground(this, true)
    }

    override fun onStop() {
        PurrcyDeviceService.setMainActivityForeground(this, false)
        super.onStop()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        val pairingRawUri = extractPairingIntentUri(intent)
        if (pairingRawUri != null) {
            handlePairingDeepLink(pairingRawUri)
        }
        dispatchNotificationRefIfPresent(intent)
    }

    override fun onDestroy() {
        pendingQrDeferred?.complete(NativeQrScanResult(cancelled = true))
        pendingQrDeferred = null
        pendingNotificationPermissionDeferred?.complete(false)
        pendingNotificationPermissionDeferred = null
        pendingMultiplePermissionsDeferred?.complete(emptyMap())
        pendingMultiplePermissionsDeferred = null
        pendingSaveFileDeferred?.complete(false)
        pendingSaveFileDeferred = null
        pendingSaveFileContent = null
        fileChooserCoordinator.cancel()
        runCatching { pendingCameraFile?.delete() }
        pendingCameraFile = null
        webView.destroy()
        super.onDestroy()
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun configureWebView(target: WebView) {
        if ((applicationInfo.flags and android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE) != 0) {
            WebView.setWebContentsDebuggingEnabled(true)
        }

        val assetLoader = WebViewAssetLoader.Builder()
            .setDomain(APP_ASSETS_DOMAIN)
            .addPathHandler("/", WebAssetPathHandler(assets))
            .build()

        with(target.settings) {
            javaScriptEnabled = true
            domStorageEnabled = true
            allowFileAccess = false
            allowContentAccess = false
            mediaPlaybackRequiresUserGesture = false
            mixedContentMode = WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE
            setSupportMultipleWindows(false)
        }

        val dispatcher = PurrcyBridgeDispatcher(
            authRepository = authRepository,
            host = this,
        )
        webMessageBridge = PurrcyWebMessageBridge(
            dispatcher = dispatcher,
            scope = lifecycleScope,
        )
        webMessageBridge.attachTo(target)

        target.webChromeClient = object : WebChromeClient() {
            override fun onConsoleMessage(consoleMessage: ConsoleMessage): Boolean {
                Log.d(
                    TAG,
                    "JS [${consoleMessage.messageLevel()}] ${consoleMessage.sourceId()}:${consoleMessage.lineNumber()} ${consoleMessage.message()}",
                )
                return super.onConsoleMessage(consoleMessage)
            }

            override fun onShowFileChooser(
                webView: WebView?,
                filePathCallback: ValueCallback<Array<Uri>>?,
                fileChooserParams: FileChooserParams?,
            ): Boolean {
                if (filePathCallback == null) return false

                fileChooserCoordinator.begin { uris ->
                    filePathCallback.onReceiveValue(uris?.toTypedArray())
                }

                val spec = WebViewFileChooser.specFromParams(fileChooserParams)
                when (val plan = WebViewFileChooser.plan(spec)) {
                    FileChooserPlan.CameraCapture -> startCameraCaptureFlow()
                    is FileChooserPlan.DocumentPicker -> launchDocumentPicker(plan)
                }
                return true
            }
        }
        target.webViewClient = object : WebViewClient() {
            override fun shouldInterceptRequest(
                view: WebView,
                request: WebResourceRequest,
            ): WebResourceResponse? {
                if (!HostUrlPolicy.isWebViewRequestAllowed(request.url.scheme, request.url.host)) {
                    Log.w(TAG, "Blocked public cleartext WebView request: ${request.url}")
                    return WebResourceResponse(
                        "text/plain",
                        "utf-8",
                        403,
                        "Forbidden",
                        emptyMap(),
                        ByteArrayInputStream(ByteArray(0)),
                    )
                }
                val resp = assetLoader.shouldInterceptRequest(request.url)
                if (request.url.host == APP_ASSETS_DOMAIN && resp == null) {
                    Log.w(TAG, "Asset MISS: ${request.url}")
                }
                return resp
            }

            override fun onReceivedError(
                view: WebView,
                request: WebResourceRequest,
                error: WebResourceError,
            ) {
                Log.e(TAG, "WebView error ${error.errorCode} (${error.description}) on ${request.url}")
                super.onReceivedError(view, request, error)
            }

            override fun onReceivedHttpError(
                view: WebView,
                request: WebResourceRequest,
                errorResponse: WebResourceResponse,
            ) {
                Log.e(TAG, "WebView HTTP ${errorResponse.statusCode} on ${request.url}")
                super.onReceivedHttpError(view, request, errorResponse)
            }

            override fun shouldOverrideUrlLoading(
                view: WebView,
                request: WebResourceRequest,
            ): Boolean {
                val uri = request.url ?: return false
                val uriString = uri.toString()

                if (PairingDeepLink.isPairingUri(uriString)) {
                    handlePairingDeepLink(uriString)
                    return true
                }

                if (uri.scheme == "https" && uri.host == APP_ASSETS_DOMAIN) {
                    return false
                }

                if (uri.scheme == "http" || uri.scheme == "https") {
                    openExternalUrl(uri)
                    return true
                }

                return runCatching {
                    startActivity(Intent(Intent.ACTION_VIEW, uri))
                    true
                }.getOrDefault(false)
            }
        }
    }

    private fun resolveStartUrl(intent: Intent?): String {
        val ref = consumeNotificationRef(intent) ?: return PairingDeepLink.ENTRY_URL
        return Uri.parse(PairingDeepLink.ENTRY_URL)
            .buildUpon()
            .appendQueryParameter("ref", ref)
            .build()
            .toString()
    }

    private fun extractPairingIntentUri(intent: Intent?): String? {
        if (intent?.action != Intent.ACTION_VIEW) return null
        val dataString = intent.dataString ?: return null
        return dataString.takeIf { PairingDeepLink.isPairingUri(it) }
    }

    private fun handlePairingDeepLink(rawUri: String) {
        when (val plan = PairingDeepLink.planNavigation(rawUri, authRepository.getAuthState())) {
            is PairingNavigationPlan.NavigateImmediately -> webView.loadUrl(plan.pairUrl)
            is PairingNavigationPlan.ConfirmReplacePairing -> showReplacePairingDialog(plan)
        }
    }

    private fun showReplacePairingDialog(plan: PairingNavigationPlan.ConfirmReplacePairing) {
        AlertDialog.Builder(this)
            .setTitle("Replace existing pairing?")
            .setMessage(plan.message)
            .setPositiveButton("Replace pairing") { _, _ ->
                webView.loadUrl(plan.pairUrl)
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun consumeNotificationRef(intent: Intent?): String? {
        val ref = intent?.getStringExtra(EXTRA_DEEP_LINK_REF)?.trim()?.takeIf { it.isNotEmpty() }
        if (ref != null) {
            intent.removeExtra(EXTRA_DEEP_LINK_REF)
        }
        return ref
    }

    private fun dispatchNotificationRefIfPresent(intent: Intent?) {
        val ref = consumeNotificationRef(intent)
        if (ref != null) {
            webMessageBridge.emitNavigateToRef(ref)
        }
    }

    private fun openExternalUrl(uri: Uri) {
        try {
            CustomTabsIntent.Builder()
                .setShowTitle(true)
                .build()
                .launchUrl(this, uri)
        } catch (_: ActivityNotFoundException) {
            runCatching { startActivity(Intent(Intent.ACTION_VIEW, uri)) }
        }
    }

    private fun startCameraCaptureFlow() {
        val granted = ContextCompat.checkSelfPermission(
            this,
            Manifest.permission.CAMERA,
        ) == PackageManager.PERMISSION_GRANTED
        if (granted) {
            launchCameraCapture()
        } else {
            cameraPermissionLauncher.launch(Manifest.permission.CAMERA)
        }
    }

    private fun launchCameraCapture() {
        val captureFile = runCatching {
            WebViewFileChooser.createCameraCaptureFile(cacheDir)
        }.onFailure { err ->
            Log.e(TAG, "Failed to allocate temp file for camera capture", err)
        }.getOrNull()

        if (captureFile == null) {
            launchDocumentPicker(
                FileChooserPlan.DocumentPicker(
                    primaryMimeType = "image/*",
                    extraMimeTypes = emptyList(),
                    allowMultiple = false,
                ),
            )
            return
        }

        val outputUri = runCatching {
            FileProvider.getUriForFile(this, "$packageName.fileprovider", captureFile)
        }.onFailure { err ->
            Log.e(TAG, "Failed to build FileProvider URI for camera capture", err)
            runCatching { captureFile.delete() }
        }.getOrNull()

        if (outputUri == null) {
            launchDocumentPicker(
                FileChooserPlan.DocumentPicker(
                    primaryMimeType = "image/*",
                    extraMimeTypes = emptyList(),
                    allowMultiple = false,
                ),
            )
            return
        }

        pendingCameraFile = captureFile
        fileChooserCoordinator.setPendingCameraOutput(outputUri)
        try {
            cameraCaptureLauncher.launch(WebViewFileChooser.buildCameraCaptureIntent(outputUri))
        } catch (err: ActivityNotFoundException) {
            Log.w(TAG, "No camera app available; falling back to image picker", err)
            pendingCameraFile = null
            runCatching { captureFile.delete() }
            fileChooserCoordinator.setPendingCameraOutput(null)
            launchDocumentPicker(
                FileChooserPlan.DocumentPicker(
                    primaryMimeType = "image/*",
                    extraMimeTypes = emptyList(),
                    allowMultiple = false,
                ),
            )
        }
    }

    private fun launchDocumentPicker(plan: FileChooserPlan.DocumentPicker) {
        try {
            filePickerLauncher.launch(WebViewFileChooser.buildDocumentPickerIntent(plan))
        } catch (err: ActivityNotFoundException) {
            Log.e(TAG, "No file picker activity available", err)
            fileChooserCoordinator.cancel()
        }
    }

    // --- NativeBridgeHost implementation ---

    override suspend fun getDeviceName(): String = DeviceNameResolver.fromContext(this)

    override suspend fun scanQrCode(): NativeQrScanResult = withContext(Dispatchers.Main) {
        pendingQrDeferred?.complete(NativeQrScanResult(cancelled = true))
        val deferred = CompletableDeferred<NativeQrScanResult>()
        pendingQrDeferred = deferred
        qrScannerLauncher.launch(Intent(this@MainActivity, QrScannerActivity::class.java))
        deferred.await()
    }

    override suspend fun getCompanionStatus(): CompanionStatusPayload {
        val syncEnabled = companionPrefs.backgroundSyncEnabled
        val notifGranted = PurrcyNotificationPoster.hasNotificationPermission(this)
        val listenerEnabled = NotificationManagerCompat
            .getEnabledListenerPackages(this)
            .contains(packageName)
        val powerManager = getSystemService(PowerManager::class.java)
        val batteryIgnored = powerManager?.isIgnoringBatteryOptimizations(packageName) == true
        val liveStatus = if (syncEnabled) {
            PurrcyDeviceService.connectionStatus.value.wireValue
        } else {
            "paused"
        }

        return CompanionStatusPayload(
            backgroundSyncEnabled = syncEnabled,
            connectionStatus = liveStatus,
            notificationPermissionGranted = notifGranted,
            notificationListenerEnabled = listenerEnabled,
            batteryOptimizationIgnored = batteryIgnored,
            floatingBubbleEnabled = companionPrefs.floatingBubbleEnabled,
            overlayPermissionGranted = Settings.canDrawOverlays(this),
            isMiui = false,
            calendarReadGranted = isPermissionGranted(Manifest.permission.READ_CALENDAR),
            calendarWriteGranted = isPermissionGranted(Manifest.permission.WRITE_CALENDAR),
            contactsReadGranted = isPermissionGranted(Manifest.permission.READ_CONTACTS),
            phoneStateGranted = isPermissionGranted(Manifest.permission.READ_PHONE_STATE),
            callLogReadGranted = isPermissionGranted(Manifest.permission.READ_CALL_LOG),
            smsReadGranted = isPermissionGranted(Manifest.permission.READ_SMS),
            smsSendGranted = isPermissionGranted(Manifest.permission.SEND_SMS),
            callPhoneGranted = isPermissionGranted(Manifest.permission.CALL_PHONE),
            locationGranted = isPermissionGranted(Manifest.permission.ACCESS_FINE_LOCATION),
            backgroundLocationGranted = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                isPermissionGranted(Manifest.permission.ACCESS_BACKGROUND_LOCATION)
            } else {
                isPermissionGranted(Manifest.permission.ACCESS_FINE_LOCATION)
            },
            activityRecognitionGranted = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                isPermissionGranted(Manifest.permission.ACTIVITY_RECOGNITION)
            } else {
                true
            },
            bluetoothConnectGranted = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                isPermissionGranted(Manifest.permission.BLUETOOTH_CONNECT)
            } else {
                true
            },
        )
    }

    private fun isPermissionGranted(permission: String): Boolean =
        ContextCompat.checkSelfPermission(this, permission) == PackageManager.PERMISSION_GRANTED

    override suspend fun setBackgroundSync(enabled: Boolean): CompanionStatusPayload {
        companionPrefs.backgroundSyncEnabled = enabled
        PurrcyDeviceService.syncServiceState(this)
        return getCompanionStatus()
    }

    override suspend fun setFloatingBubbleEnabled(enabled: Boolean): CompanionStatusPayload {
        companionPrefs.floatingBubbleEnabled = enabled
        if (enabled && !Settings.canDrawOverlays(this)) {
            openOverlayPermissionSettings()
        }
        PurrcyDeviceService.syncFloatingBubble(this)
        return getCompanionStatus()
    }

    override suspend fun openOverlayPermissionSettings() = withContext(Dispatchers.Main) {
        val intent = Intent(
            Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
            Uri.fromParts("package", packageName, null),
        )
        runCatching { startActivity(intent) }.onFailure {
            runCatching {
                startActivity(
                    Intent(
                        Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                        Uri.fromParts("package", packageName, null),
                    ),
                )
            }
        }
        Unit
    }

    override fun onAuthStateChanged() {
        PurrcyDeviceService.syncServiceState(this)
    }

    override suspend fun openBatterySettings() = withContext(Dispatchers.Main) {
        val powerManager = getSystemService(PowerManager::class.java)
        val alreadyIgnoring = powerManager?.isIgnoringBatteryOptimizations(packageName) == true
        val primaryIntent = if (!alreadyIgnoring) {
            Intent(
                Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                Uri.fromParts("package", packageName, null),
            )
        } else {
            Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)
        }
        runCatching { startActivity(primaryIntent) }.onFailure {
            runCatching {
                startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
            }.onFailure {
                runCatching {
                    startActivity(
                        Intent(
                            Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                            Uri.fromParts("package", packageName, null),
                        ),
                    )
                }
            }
        }
        Unit
    }

    override suspend fun requestNotificationPermission(): Boolean = withContext(Dispatchers.Main) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) {
            return@withContext NotificationManagerCompat.from(this@MainActivity).areNotificationsEnabled()
        }
        val alreadyGranted = ContextCompat.checkSelfPermission(
            this@MainActivity,
            Manifest.permission.POST_NOTIFICATIONS,
        ) == PackageManager.PERMISSION_GRANTED
        if (alreadyGranted) {
            return@withContext true
        }
        pendingNotificationPermissionDeferred?.complete(false)
        val deferred = CompletableDeferred<Boolean>()
        pendingNotificationPermissionDeferred = deferred
        notificationPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
        deferred.await()
    }

    override suspend fun requestPermissions(
        permissions: List<String>,
    ): Map<String, Boolean> = withContext(Dispatchers.Main) {
        val cleaned = permissions.map { it.trim() }.filter { it.isNotEmpty() }.distinct()
        if (cleaned.isEmpty()) return@withContext emptyMap()
        val missing = cleaned.filterNot { isPermissionGranted(it) }
        if (missing.isEmpty()) {
            return@withContext cleaned.associateWith { true }
        }
        pendingMultiplePermissionsDeferred?.complete(emptyMap())
        val deferred = CompletableDeferred<Map<String, Boolean>>()
        pendingMultiplePermissionsDeferred = deferred
        val requestedAt = android.os.SystemClock.elapsedRealtime()
        multiplePermissionsLauncher.launch(missing.toTypedArray())
        val prompted = deferred.await()
        val elapsedMs = android.os.SystemClock.elapsedRealtime() - requestedAt
        val resolved = cleaned.associateWith { perm -> prompted[perm] ?: isPermissionGranted(perm) }
        val stillMissing = missing.filterNot { resolved[it] == true }
        val autoDeniedByOs = stillMissing.isNotEmpty() &&
            elapsedMs < 400L &&
            stillMissing.none { shouldShowRequestPermissionRationale(it) }
        if (autoDeniedByOs) {
            runCatching {
                startActivity(
                    Intent(
                        Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                        Uri.fromParts("package", packageName, null),
                    ),
                )
            }
        }
        resolved
    }

    override suspend fun openNotificationChannels() = withContext(Dispatchers.Main) {
        val intent = Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).apply {
            putExtra(Settings.EXTRA_APP_PACKAGE, packageName)
        }
        runCatching { startActivity(intent) }
        Unit
    }

    override suspend fun openNotificationListenerSettings() = withContext(Dispatchers.Main) {
        val intent = Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS)
        runCatching { startActivity(intent) }
        Unit
    }

    override suspend fun getInstalledApps(): List<InstalledAppPayload> = withContext(Dispatchers.IO) {
        val pm = packageManager
        val launcherIntent = Intent(Intent.ACTION_MAIN).apply {
            addCategory(Intent.CATEGORY_LAUNCHER)
        }
        pm.queryIntentActivities(launcherIntent, 0)
            .mapNotNull { resolveInfo ->
                val pkg = resolveInfo.activityInfo?.packageName ?: return@mapNotNull null
                if (pkg == packageName) return@mapNotNull null
                val label = resolveInfo.loadLabel(pm)?.toString()?.trim().orEmpty().ifEmpty { pkg }
                InstalledAppPayload(packageName = pkg, label = label)
            }
            .distinctBy { it.packageName }
            .sortedBy { it.label.lowercase() }
    }

    override suspend fun getNotificationAllowlist(): List<String> =
        companionPrefs.getNotificationAllowlist()

    override suspend fun setNotificationAllowlist(packages: List<String>): List<String> =
        companionPrefs.setNotificationAllowlist(packages)

    override suspend fun getDeviceToolSwitches(): Map<String, Boolean> =
        companionPrefs.getDeviceToolSwitches()

    override suspend fun setDeviceToolSwitch(toolName: String, enabled: Boolean): Map<String, Boolean> =
        companionPrefs.setDeviceToolSwitch(toolName, enabled)

    override suspend fun saveTextFile(
        filename: String,
        mimeType: String,
        content: String,
    ): Boolean = withContext(Dispatchers.Main) {
        pendingSaveFileDeferred?.complete(false)
        val deferred = CompletableDeferred<Boolean>()
        pendingSaveFileDeferred = deferred
        pendingSaveFileContent = content
        val intent = Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = mimeType
            putExtra(Intent.EXTRA_TITLE, filename)
        }
        try {
            saveFileLauncher.launch(intent)
        } catch (err: ActivityNotFoundException) {
            Log.e(TAG, "No document saver activity available", err)
            pendingSaveFileDeferred = null
            pendingSaveFileContent = null
            deferred.complete(false)
        }
        deferred.await()
    }

    companion object {
        private const val TAG = "PurrcyWebView"
        private const val APP_ASSETS_DOMAIN = "appassets.androidplatform.net"
        const val ACTION_OPEN_NOTIFICATION_REF = "ai.purrcy.companion.action.OPEN_NOTIFICATION_REF"
        const val EXTRA_DEEP_LINK_REF = "extra_deep_link_ref"
    }
}
