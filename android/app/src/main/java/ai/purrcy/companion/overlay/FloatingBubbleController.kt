package ai.purrcy.companion.overlay

import ai.purrcy.companion.MainActivity
import ai.purrcy.companion.PurrcyApplication
import ai.purrcy.companion.R
import ai.purrcy.companion.bridge.CompanionStatusPayload
import ai.purrcy.companion.bridge.DeviceNameResolver
import ai.purrcy.companion.bridge.InstalledAppPayload
import ai.purrcy.companion.bridge.NativeBridgeHost
import ai.purrcy.companion.bridge.NativeQrScanResult
import ai.purrcy.companion.bridge.PurrcyBridgeDispatcher
import ai.purrcy.companion.bridge.PurrcyWebMessageBridge
import ai.purrcy.companion.pairing.HostUrlPolicy
import ai.purrcy.companion.pairing.PairingDeepLink
import ai.purrcy.companion.service.PurrcyDeviceService
import ai.purrcy.companion.webview.WebAssetPathHandler
import ai.purrcy.companion.webview.WebViewFileChooser
import android.annotation.SuppressLint
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.graphics.Outline
import android.graphics.PixelFormat
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Build
import android.provider.Settings
import android.util.Log
import android.util.TypedValue
import android.view.ContextThemeWrapper
import android.view.Gravity
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.View
import android.view.ViewConfiguration
import android.view.ViewGroup
import android.view.ViewOutlineProvider
import android.view.WindowInsets
import android.view.WindowManager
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
import android.widget.ImageButton
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import androidx.webkit.WebViewAssetLoader
import androidx.webkit.WebViewCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import java.io.ByteArrayInputStream
import kotlin.math.abs
import kotlin.math.roundToInt

/**
 * Manages the Android Floating Bubble `SYSTEM_ALERT_WINDOW` overlay views (collapsed icon,
 * drag-to-dismiss target, and expanded `?overlay=1` WebView card) inside `PurrcyDeviceService`
 * (ADR-0022).
 */
class FloatingBubbleController(
    private val serviceContext: Context,
    private val app: PurrcyApplication,
    private val scope: CoroutineScope,
    private val onStateChanged: (FloatingBubbleUiState) -> Unit,
) {
    private val themedContext = ContextThemeWrapper(serviceContext, R.style.Theme_Purrcy)
    private val windowManager = serviceContext.getSystemService(WindowManager::class.java)
    private val stateMachine = FloatingBubbleStateMachine()

    private var bubbleView: FrameLayout? = null
    private var badgeView: View? = null

    private var dismissView: FrameLayout? = null
    private var dismissCircle: TextView? = null

    private var expandedRoot: FrameLayout? = null
    private var expandedParams: WindowManager.LayoutParams? = null
    private var overlayWebView: WebView? = null
    private var overlayScope: CoroutineScope? = null
    private var hiddenForFilePicker: Boolean = false
    private var lastReportedDismissed: Boolean = false

    val currentState: FloatingBubbleUiState
        get() = stateMachine.state

    fun sync(serviceRunning: Boolean, mainActivityForeground: Boolean) {
        val enabled = app.companionPreferences.floatingBubbleEnabled
        val permissionGranted = Settings.canDrawOverlays(serviceContext)
        val paired = app.authRepository.loadCredentials() != null
        stateMachine.updatePrerequisites(
            enabled = enabled,
            permissionGranted = permissionGranted,
            serviceRunning = serviceRunning,
            paired = paired,
        )
        stateMachine.setMainActivityForeground(mainActivityForeground)
        render()
    }

    fun setMainActivityForeground(inForeground: Boolean) {
        stateMachine.setMainActivityForeground(inForeground)
        render()
    }

    fun restoreFromNotification() {
        stateMachine.restoreFromNotification()
        render()
    }

    fun onNotificationReceived(category: String) {
        stateMachine.onNotificationReceived(category)
        render()
    }

    fun destroy() {
        OverlayFileChooserBroker.shared.cancel()
        removeExpandedOverlay()
        removeDismissTarget()
        removeBubbleView()
    }

    private fun render() {
        val st = stateMachine.state
        if (!st.visible) {
            removeExpandedOverlay()
            removeDismissTarget()
            removeBubbleView()
        } else if (st.expanded) {
            removeDismissTarget()
            removeBubbleView()
            ensureExpandedOverlay()
        } else {
            removeExpandedOverlay()
            ensureBubbleView()
            updateBadge(st.badge)
        }
        if (st.temporarilyDismissed != lastReportedDismissed) {
            lastReportedDismissed = st.temporarilyDismissed
            onStateChanged(st)
        }
    }

    // --- Collapsed Bubble ---

    @SuppressLint("ClickableViewAccessibility")
    private fun ensureBubbleView() {
        if (bubbleView != null) return
        val wm = windowManager ?: return

        val sizePx = dp(BUBBLE_SIZE_DP)
        val container = FrameLayout(themedContext).apply {
            contentDescription = serviceContext.getString(R.string.floating_bubble_cd)
        }

        val iconView = ImageView(themedContext).apply {
            setImageResource(R.drawable.ic_floating_bubble)
            scaleType = ImageView.ScaleType.CENTER_CROP
            elevation = dp(6).toFloat()
            clipToOutline = true
            outlineProvider = object : ViewOutlineProvider() {
                override fun getOutline(view: View, outline: Outline) {
                    outline.setOval(0, 0, view.width, view.height)
                }
            }
            background = GradientDrawable().apply {
                shape = GradientDrawable.OVAL
                setColor(Color.parseColor("#D8F3E4"))
                setStroke(dp(2), Color.WHITE)
            }
        }
        container.addView(
            iconView,
            FrameLayout.LayoutParams(sizePx, sizePx),
        )

        val badgeSize = dp(14)
        val badge = View(themedContext).apply {
            visibility = View.GONE
            elevation = dp(8).toFloat()
            background = GradientDrawable().apply {
                shape = GradientDrawable.OVAL
                setColor(Color.parseColor("#10B981"))
                setStroke(dp(2), Color.WHITE)
            }
        }
        container.addView(
            badge,
            FrameLayout.LayoutParams(badgeSize, badgeSize, Gravity.TOP or Gravity.END).apply {
                topMargin = dp(2)
                marginEnd = dp(2)
            },
        )

        val metrics = screenMetrics()
        val savedPos = app.companionPreferences.getFloatingBubblePosition()
        val marginPx = dp(EDGE_MARGIN_DP)
        val initialX = if (savedPos.edge == BubbleHorizontalEdge.LEFT) {
            metrics.insetLeft + marginPx
        } else {
            (metrics.width - metrics.insetRight - marginPx - sizePx).coerceAtLeast(metrics.insetLeft + marginPx)
        }
        val initialY = BubblePositionMath.fromYFraction(
            yFraction = savedPos.yFraction,
            screenHeight = metrics.height,
            bubbleSizePx = sizePx,
            insetTop = metrics.insetTop,
            insetBottom = metrics.insetBottom,
            marginPx = marginPx,
        )

        val params = WindowManager.LayoutParams(
            sizePx,
            sizePx,
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
            PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            x = initialX
            y = initialY
        }

        val touchSlop = ViewConfiguration.get(themedContext).scaledTouchSlop
        var downRawX = 0f
        var downRawY = 0f
        var startX = 0
        var startY = 0
        var dragging = false

        container.setOnTouchListener { _, event ->
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    downRawX = event.rawX
                    downRawY = event.rawY
                    startX = params.x
                    startY = params.y
                    dragging = false
                    true
                }
                MotionEvent.ACTION_MOVE -> {
                    val dx = (event.rawX - downRawX).roundToInt()
                    val dy = (event.rawY - downRawY).roundToInt()
                    if (!dragging && (abs(dx) > touchSlop || abs(dy) > touchSlop)) {
                        dragging = true
                        ensureDismissTarget()
                    }
                    if (dragging) {
                        val m = screenMetrics()
                        params.x = (startX + dx).coerceIn(0, (m.width - sizePx).coerceAtLeast(0))
                        params.y = BubblePositionMath.clampY(
                            y = startY + dy,
                            screenHeight = m.height,
                            bubbleSizePx = sizePx,
                            insetTop = m.insetTop,
                            insetBottom = m.insetBottom,
                            marginPx = 0,
                        )
                        runCatching { wm.updateViewLayout(container, params) }
                        val inDismiss = isBubbleInDismissZone(params.x, params.y, sizePx, m)
                        updateDismissTargetHighlight(inDismiss)
                    }
                    true
                }
                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    val wasDragging = dragging
                    dragging = false
                    removeDismissTarget()
                    if (!wasDragging && event.actionMasked == MotionEvent.ACTION_UP) {
                        stateMachine.setExpanded(true)
                        render()
                    } else if (wasDragging) {
                        val m = screenMetrics()
                        if (event.actionMasked == MotionEvent.ACTION_UP &&
                            isBubbleInDismissZone(params.x, params.y, sizePx, m)
                        ) {
                            stateMachine.dismissTemporarily()
                            render()
                        } else {
                            val (edge, snappedX) = BubblePositionMath.snapToEdge(
                                centerX = params.x + sizePx / 2,
                                screenWidth = m.width,
                                bubbleSizePx = sizePx,
                                insetLeft = m.insetLeft,
                                insetRight = m.insetRight,
                                marginPx = marginPx,
                            )
                            val clampedY = BubblePositionMath.clampY(
                                y = params.y,
                                screenHeight = m.height,
                                bubbleSizePx = sizePx,
                                insetTop = m.insetTop,
                                insetBottom = m.insetBottom,
                                marginPx = marginPx,
                            )
                            params.x = snappedX
                            params.y = clampedY
                            runCatching { wm.updateViewLayout(container, params) }
                            val yFrac = BubblePositionMath.toYFraction(
                                y = clampedY,
                                screenHeight = m.height,
                                bubbleSizePx = sizePx,
                                insetTop = m.insetTop,
                                insetBottom = m.insetBottom,
                                marginPx = marginPx,
                            )
                            app.companionPreferences.setFloatingBubblePosition(
                                BubbleRestingPosition(edge = edge, yFraction = yFrac),
                            )
                        }
                    }
                    true
                }
                else -> false
            }
        }

        val added = runCatching {
            wm.addView(container, params)
            true
        }.onFailure { err ->
            Log.e(TAG, "Failed to add Floating Bubble view", err)
        }.getOrDefault(false)

        if (added) {
            bubbleView = container
            badgeView = badge
        }
    }

    private fun updateBadge(badge: BubbleBadge) {
        val view = badgeView ?: return
        when (badge) {
            BubbleBadge.NONE -> view.visibility = View.GONE
            BubbleBadge.UNREAD -> {
                (view.background as? GradientDrawable)?.setColor(Color.parseColor("#10B981"))
                view.visibility = View.VISIBLE
            }
            BubbleBadge.APPROVAL -> {
                (view.background as? GradientDrawable)?.setColor(Color.parseColor("#F59E0B"))
                view.visibility = View.VISIBLE
            }
        }
    }

    private fun removeBubbleView() {
        val view = bubbleView ?: return
        bubbleView = null
        badgeView = null
        runCatching { windowManager?.removeViewImmediate(view) }
    }

    // --- Drag-to-Dismiss Target ---

    private fun ensureDismissTarget() {
        if (dismissView != null) return
        val wm = windowManager ?: return
        val targetSize = dp(DISMISS_TARGET_SIZE_DP)
        val m = screenMetrics()

        val circle = TextView(themedContext).apply {
            text = "×"
            setTextColor(Color.WHITE)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 26f)
            gravity = Gravity.CENTER
            background = GradientDrawable().apply {
                shape = GradientDrawable.OVAL
                setColor(Color.parseColor("#CC1E293B"))
                setStroke(dp(2), Color.parseColor("#80FFFFFF"))
            }
        }
        val container = FrameLayout(themedContext).apply {
            addView(circle, FrameLayout.LayoutParams(targetSize, targetSize, Gravity.CENTER))
        }

        val params = WindowManager.LayoutParams(
            targetSize + dp(24),
            targetSize + dp(24),
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE or
                WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
            PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = Gravity.BOTTOM or Gravity.CENTER_HORIZONTAL
            y = m.insetBottom + dp(DISMISS_BOTTOM_MARGIN_DP)
        }

        val added = runCatching {
            wm.addView(container, params)
            true
        }.getOrDefault(false)
        if (added) {
            dismissView = container
            dismissCircle = circle
        }
    }

    private fun updateDismissTargetHighlight(active: Boolean) {
        val circle = dismissCircle ?: return
        val bg = circle.background as? GradientDrawable
        bg?.setColor(
            if (active) Color.parseColor("#E6EF4444") else Color.parseColor("#CC1E293B"),
        )
        val scale = if (active) 1.15f else 1.0f
        circle.scaleX = scale
        circle.scaleY = scale
    }

    private fun removeDismissTarget() {
        val view = dismissView ?: return
        dismissView = null
        dismissCircle = null
        runCatching { windowManager?.removeViewImmediate(view) }
    }

    private fun isBubbleInDismissZone(x: Int, y: Int, bubbleSizePx: Int, m: ScreenMetrics): Boolean {
        val dismissCenterX = m.width / 2
        val containerHeight = dp(DISMISS_TARGET_SIZE_DP) + dp(24)
        val dismissCenterY = m.height - m.insetBottom - dp(DISMISS_BOTTOM_MARGIN_DP) - containerHeight / 2
        return BubblePositionMath.isInDismissZone(
            bubbleCenterX = x + bubbleSizePx / 2,
            bubbleCenterY = y + bubbleSizePx / 2,
            dismissCenterX = dismissCenterX,
            dismissCenterY = dismissCenterY,
            radiusPx = dp(DISMISS_RADIUS_DP),
        )
    }

    // --- Expanded Overlay Panel ---

    @SuppressLint("SetJavaScriptEnabled")
    private fun ensureExpandedOverlay() {
        if (expandedRoot != null) return
        val wm = windowManager ?: return
        val m = screenMetrics()

        val root = OverlayBackInterceptFrameLayout(themedContext) {
            collapse()
        }.apply {
            setBackgroundColor(Color.parseColor("#80000000"))
            setOnClickListener { collapse() }
            isFocusable = true
            isFocusableInTouchMode = true
        }

        val card = LinearLayout(themedContext).apply {
            orientation = LinearLayout.VERTICAL
            elevation = dp(12).toFloat()
            clipToOutline = true
            val radiusPx = dp(20).toFloat()
            outlineProvider = object : ViewOutlineProvider() {
                override fun getOutline(view: View, outline: Outline) {
                    outline.setRoundRect(0, 0, view.width, view.height, radiusPx)
                }
            }
            background = GradientDrawable().apply {
                cornerRadius = radiusPx
                setColor(Color.parseColor("#0F172A"))
            }
            // Swallow clicks so tapping inside the card doesn't trigger backdrop collapse
            setOnClickListener { /* no-op */ }
        }

        // Compact native header
        val header = LinearLayout(themedContext).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(14), dp(10), dp(8), dp(10))
            setBackgroundColor(Color.parseColor("#0F172A"))
        }

        val headerIcon = ImageView(themedContext).apply {
            setImageResource(R.drawable.ic_floating_bubble)
            scaleType = ImageView.ScaleType.CENTER_CROP
            clipToOutline = true
            outlineProvider = object : ViewOutlineProvider() {
                override fun getOutline(view: View, outline: Outline) {
                    outline.setOval(0, 0, view.width, view.height)
                }
            }
        }
        header.addView(
            headerIcon,
            LinearLayout.LayoutParams(dp(28), dp(28)).apply { marginEnd = dp(10) },
        )

        val title = TextView(themedContext).apply {
            text = serviceContext.getString(R.string.app_name)
            setTextColor(Color.WHITE)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 15f)
        }
        header.addView(
            title,
            LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f),
        )

        val openFullBtn = TextView(themedContext).apply {
            text = serviceContext.getString(R.string.floating_bubble_open_full_app)
            setTextColor(Color.parseColor("#34D399"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
            setPadding(dp(10), dp(6), dp(10), dp(6))
            setOnClickListener { openFullApp() }
        }
        header.addView(openFullBtn)

        val closeBtn = ImageButton(themedContext).apply {
            setImageResource(android.R.drawable.ic_menu_close_clear_cancel)
            setColorFilter(Color.parseColor("#CBD5E1"))
            background = null
            contentDescription = serviceContext.getString(R.string.floating_bubble_collapse_cd)
            setPadding(dp(8), dp(8), dp(8), dp(8))
            setOnClickListener { collapse() }
        }
        header.addView(closeBtn, LinearLayout.LayoutParams(dp(36), dp(36)))

        card.addView(
            header,
            LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT),
        )

        val webView = WebView(themedContext).apply {
            setBackgroundColor(Color.TRANSPARENT)
        }
        configureOverlayWebView(webView)
        card.addView(
            webView,
            LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f),
        )

        val idleBottomMargin = (
            m.insetBottom + ((m.height - m.insetTop - m.insetBottom) * 0.14f).roundToInt()
            ).coerceAtLeast(m.insetBottom + dp(12))
        val cardParams = FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.MATCH_PARENT,
            Gravity.TOP or Gravity.CENTER_HORIZONTAL,
        ).apply {
            leftMargin = dp(10)
            rightMargin = dp(10)
            topMargin = m.insetTop + dp(12)
            bottomMargin = idleBottomMargin
        }
        root.addView(card, cardParams)

        ViewCompat.setOnApplyWindowInsetsListener(root) { _, insets ->
            val ime = insets.getInsets(WindowInsetsCompat.Type.ime())
            val sys = insets.getInsets(WindowInsetsCompat.Type.systemBars())
            val lp = card.layoutParams as? FrameLayout.LayoutParams
            if (lp != null) {
                lp.topMargin = sys.top.coerceAtLeast(m.insetTop) + dp(12)
                lp.bottomMargin = if (ime.bottom > 0) {
                    ime.bottom + dp(8)
                } else {
                    idleBottomMargin.coerceAtLeast(sys.bottom + dp(12))
                }
                card.layoutParams = lp
            }
            insets
        }

        val params = WindowManager.LayoutParams(
            WindowManager.LayoutParams.MATCH_PARENT,
            WindowManager.LayoutParams.MATCH_PARENT,
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN or
                WindowManager.LayoutParams.FLAG_DIM_BEHIND,
            PixelFormat.TRANSLUCENT,
        ).apply {
            dimAmount = 0.35f
            @Suppress("DEPRECATION")
            softInputMode = WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE
        }

        val added = runCatching {
            wm.addView(root, params)
            true
        }.onFailure { err ->
            Log.e(TAG, "Failed to add expanded Floating Bubble panel", err)
            destroyWebView(webView)
        }.getOrDefault(false)

        if (added) {
            expandedRoot = root
            expandedParams = params
            overlayWebView = webView
            hiddenForFilePicker = false
            webView.loadUrl(OVERLAY_START_URL)
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun configureOverlayWebView(target: WebView) {
        val assetLoader = WebViewAssetLoader.Builder()
            .setDomain(APP_ASSETS_DOMAIN)
            .addPathHandler("/", WebAssetPathHandler(serviceContext.assets))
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

        val childScope = CoroutineScope(SupervisorJob(scope.coroutineContext[Job]) + Dispatchers.Main.immediate)
        overlayScope?.cancel()
        overlayScope = childScope

        val dispatcher = PurrcyBridgeDispatcher(
            authRepository = app.authRepository,
            host = OverlayNativeBridgeHost(app),
        )
        PurrcyWebMessageBridge(
            dispatcher = dispatcher,
            scope = childScope,
        ).attachTo(target)

        target.webChromeClient = object : WebChromeClient() {
            override fun onConsoleMessage(consoleMessage: ConsoleMessage): Boolean {
                Log.d(
                    TAG,
                    "OverlayJS [${consoleMessage.messageLevel()}] ${consoleMessage.message()}",
                )
                return super.onConsoleMessage(consoleMessage)
            }

            override fun onShowFileChooser(
                webView: WebView?,
                filePathCallback: ValueCallback<Array<Uri>>?,
                fileChooserParams: FileChooserParams?,
            ): Boolean {
                if (filePathCallback == null) return false
                val spec = WebViewFileChooser.specFromParams(fileChooserParams)
                val plan = WebViewFileChooser.plan(spec)
                val requestId = OverlayFileChooserBroker.shared.begin(
                    plan = plan,
                    onHideOverlay = { setExpandedHiddenForFilePicker(true) },
                    onRestoreOverlay = { setExpandedHiddenForFilePicker(false) },
                    onResult = { uris ->
                        filePathCallback.onReceiveValue(uris?.toTypedArray())
                    },
                )
                val started = runCatching {
                    serviceContext.startActivity(
                        OverlayFileChooserActivity.createIntent(serviceContext, requestId),
                    )
                    true
                }.onFailure { err ->
                    Log.w(TAG, "Unable to launch OverlayFileChooserActivity from overlay", err)
                }.getOrDefault(false)

                if (!started) {
                    OverlayFileChooserBroker.shared.cancel(requestId)
                    Toast.makeText(
                        themedContext,
                        R.string.floating_bubble_picker_blocked_hint,
                        Toast.LENGTH_SHORT,
                    ).show()
                } else {
                    childScope.launch {
                        delay(FILE_CHOOSER_LAUNCH_TIMEOUT_MS)
                        if (!OverlayFileChooserBroker.shared.isPlanConsumed(requestId)) {
                            OverlayFileChooserBroker.shared.cancel(requestId)
                            Toast.makeText(
                                themedContext,
                                R.string.floating_bubble_picker_blocked_hint,
                                Toast.LENGTH_SHORT,
                            ).show()
                        }
                    }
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
                    Log.w(TAG, "Blocked public cleartext overlay WebView request: ${request.url}")
                    return WebResourceResponse(
                        "text/plain",
                        "utf-8",
                        403,
                        "Forbidden",
                        emptyMap(),
                        ByteArrayInputStream(ByteArray(0)),
                    )
                }
                return assetLoader.shouldInterceptRequest(request.url)
            }

            override fun onReceivedError(
                view: WebView,
                request: WebResourceRequest,
                error: WebResourceError,
            ) {
                Log.e(TAG, "Overlay WebView error ${error.errorCode} on ${request.url}")
                super.onReceivedError(view, request, error)
            }

            override fun shouldOverrideUrlLoading(
                view: WebView,
                request: WebResourceRequest,
            ): Boolean {
                val uri = request.url ?: return false
                if (uri.scheme == "https" && uri.host == APP_ASSETS_DOMAIN) {
                    return false
                }
                if (uri.scheme == "http" || uri.scheme == "https") {
                    collapse()
                    runCatching {
                        serviceContext.startActivity(
                            Intent(Intent.ACTION_VIEW, uri).apply {
                                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                            },
                        )
                    }.onFailure { err ->
                        if (err is ActivityNotFoundException) {
                            Log.w(TAG, "No browser available for $uri")
                        }
                    }
                    return true
                }
                return false
            }
        }
    }

    private fun setExpandedHiddenForFilePicker(hidden: Boolean) {
        val root = expandedRoot ?: return
        val params = expandedParams ?: return
        val wm = windowManager ?: return
        if (hiddenForFilePicker == hidden) return
        hiddenForFilePicker = hidden

        root.post {
            root.visibility = if (hidden) View.GONE else View.VISIBLE
            params.flags = if (hidden) {
                WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                    WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE or
                    WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN
            } else {
                WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN or
                    WindowManager.LayoutParams.FLAG_DIM_BEHIND
            }
            runCatching { wm.updateViewLayout(root, params) }
        }
    }

    private fun collapse() {
        stateMachine.setExpanded(false)
        render()
    }

    private fun openFullApp() {
        collapse()
        val intent = Intent(serviceContext, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or
                Intent.FLAG_ACTIVITY_SINGLE_TOP or
                Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        runCatching { serviceContext.startActivity(intent) }
    }

    private fun removeExpandedOverlay() {
        val root = expandedRoot
        expandedRoot = null
        expandedParams = null
        hiddenForFilePicker = false
        overlayScope?.cancel()
        overlayScope = null
        OverlayFileChooserBroker.shared.cancel()
        val webView = overlayWebView
        overlayWebView = null
        if (webView != null) {
            destroyWebView(webView)
        }
        if (root != null) {
            runCatching { windowManager?.removeViewImmediate(root) }
        }
    }

    private fun destroyWebView(webView: WebView) {
        runCatching {
            WebViewCompat.removeWebMessageListener(webView, PurrcyBridgeDispatcher.JS_OBJECT_NAME)
        }
        runCatching {
            (webView.parent as? ViewGroup)?.removeView(webView)
            webView.stopLoading()
            webView.onPause()
            webView.destroy()
        }
    }

    // --- Metrics & Helpers ---

    private data class ScreenMetrics(
        val width: Int,
        val height: Int,
        val insetLeft: Int,
        val insetTop: Int,
        val insetRight: Int,
        val insetBottom: Int,
    )

    private fun screenMetrics(): ScreenMetrics {
        val wm = windowManager
        if (wm != null && Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            val metrics = wm.currentWindowMetrics
            val bounds = metrics.bounds
            val insets = metrics.windowInsets.getInsetsIgnoringVisibility(
                WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout(),
            )
            return ScreenMetrics(
                width = bounds.width(),
                height = bounds.height(),
                insetLeft = insets.left,
                insetTop = insets.top,
                insetRight = insets.right,
                insetBottom = insets.bottom,
            )
        }
        val dm = serviceContext.resources.displayMetrics
        return ScreenMetrics(
            width = dm.widthPixels,
            height = dm.heightPixels,
            insetLeft = 0,
            insetTop = dp(24),
            insetRight = 0,
            insetBottom = dp(48),
        )
    }

    private fun dp(value: Int): Int =
        TypedValue.applyDimension(
            TypedValue.COMPLEX_UNIT_DIP,
            value.toFloat(),
            serviceContext.resources.displayMetrics,
        ).roundToInt()

    private class OverlayBackInterceptFrameLayout(
        context: Context,
        private val onBackPressed: () -> Unit,
    ) : FrameLayout(context) {
        override fun dispatchKeyEvent(event: KeyEvent): Boolean {
            if (event.keyCode == KeyEvent.KEYCODE_BACK &&
                event.action == KeyEvent.ACTION_UP &&
                !event.isCanceled
            ) {
                onBackPressed()
                return true
            }
            return super.dispatchKeyEvent(event)
        }
    }

    private class OverlayNativeBridgeHost(
        private val app: PurrcyApplication,
    ) : NativeBridgeHost {
        override suspend fun getDeviceName(): String = DeviceNameResolver.fromContext(app)
        override suspend fun scanQrCode(): NativeQrScanResult = NativeQrScanResult(cancelled = true)
        override suspend fun getCompanionStatus(): CompanionStatusPayload = CompanionStatusPayload(
            backgroundSyncEnabled = app.companionPreferences.backgroundSyncEnabled,
            connectionStatus = "connected",
            notificationPermissionGranted = true,
            notificationListenerEnabled = false,
            batteryOptimizationIgnored = true,
            floatingBubbleEnabled = app.companionPreferences.floatingBubbleEnabled,
            overlayPermissionGranted = Settings.canDrawOverlays(app),
            isMiui = false,
        )

        override suspend fun setBackgroundSync(enabled: Boolean): CompanionStatusPayload = getCompanionStatus()
        override suspend fun openBatterySettings() = Unit
        override suspend fun requestNotificationPermission(): Boolean = false
        override suspend fun openNotificationChannels() = Unit
        override suspend fun openNotificationListenerSettings() = Unit
        override suspend fun getInstalledApps(): List<InstalledAppPayload> = emptyList()
        override suspend fun getNotificationAllowlist(): List<String> = app.companionPreferences.getNotificationAllowlist()
        override suspend fun setNotificationAllowlist(packages: List<String>): List<String> =
            app.companionPreferences.setNotificationAllowlist(packages)
        override suspend fun getDeviceToolSwitches(): Map<String, Boolean> =
            app.companionPreferences.getDeviceToolSwitches()
        override suspend fun setDeviceToolSwitch(toolName: String, enabled: Boolean): Map<String, Boolean> =
            app.companionPreferences.setDeviceToolSwitch(toolName, enabled)

        override fun onAuthStateChanged() {
            PurrcyDeviceService.syncServiceState(app)
        }
    }

    companion object {
        private const val TAG = "FloatingBubble"
        private const val APP_ASSETS_DOMAIN = "appassets.androidplatform.net"
        private const val OVERLAY_START_URL = "${PairingDeepLink.APP_ASSETS_ORIGIN}/?overlay=1"
        private const val BUBBLE_SIZE_DP = 56
        private const val EDGE_MARGIN_DP = 12
        private const val DISMISS_TARGET_SIZE_DP = 56
        private const val DISMISS_BOTTOM_MARGIN_DP = 32
        private const val DISMISS_RADIUS_DP = 64
        private const val FILE_CHOOSER_LAUNCH_TIMEOUT_MS = 2_000L
    }
}
