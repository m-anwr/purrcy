package ai.purrcy.companion.overlay

import kotlin.math.hypot
import kotlin.math.roundToInt

enum class BubbleBadge {
    NONE,
    UNREAD,
    APPROVAL,
}

enum class BubbleHorizontalEdge {
    LEFT,
    RIGHT,
}

data class BubbleRestingPosition(
    val edge: BubbleHorizontalEdge = BubbleHorizontalEdge.RIGHT,
    val yFraction: Float = 0.25f,
)

data class FloatingBubbleUiState(
    val visible: Boolean = false,
    val expanded: Boolean = false,
    val badge: BubbleBadge = BubbleBadge.NONE,
    val temporarilyDismissed: Boolean = false,
)

/**
 * Pure state machine governing Floating Bubble visibility, expansion, temporary dismiss,
 * MainActivity foreground auto-hide, and unread / Approval Gate badge escalation.
 */
class FloatingBubbleStateMachine {
    private var enabled: Boolean = false
    private var permissionGranted: Boolean = false
    private var serviceRunning: Boolean = false
    private var paired: Boolean = false
    private var mainActivityForeground: Boolean = false
    private var expanded: Boolean = false
    private var badge: BubbleBadge = BubbleBadge.NONE
    private var temporarilyDismissed: Boolean = false

    val state: FloatingBubbleUiState
        get() = FloatingBubbleUiState(
            visible = isEligible && !mainActivityForeground && !temporarilyDismissed,
            expanded = expanded && isEligible && !mainActivityForeground && !temporarilyDismissed,
            badge = badge,
            temporarilyDismissed = temporarilyDismissed,
        )

    private val isEligible: Boolean
        get() = enabled && permissionGranted && serviceRunning && paired

    fun updatePrerequisites(
        enabled: Boolean = this.enabled,
        permissionGranted: Boolean = this.permissionGranted,
        serviceRunning: Boolean = this.serviceRunning,
        paired: Boolean = this.paired,
    ): FloatingBubbleUiState {
        val wasEnabled = this.enabled
        this.enabled = enabled
        this.permissionGranted = permissionGranted
        this.serviceRunning = serviceRunning
        this.paired = paired

        if (!wasEnabled && enabled) {
            temporarilyDismissed = false
        }
        if (!isEligible) {
            expanded = false
        }
        return state
    }

    fun setMainActivityForeground(inForeground: Boolean): FloatingBubbleUiState {
        mainActivityForeground = inForeground
        if (inForeground) {
            expanded = false
            badge = BubbleBadge.NONE
            temporarilyDismissed = false
        }
        return state
    }

    fun setExpanded(nextExpanded: Boolean): FloatingBubbleUiState {
        if (!state.visible) {
            expanded = false
            return state
        }
        expanded = nextExpanded
        if (nextExpanded) {
            badge = BubbleBadge.NONE
        }
        return state
    }

    fun dismissTemporarily(): FloatingBubbleUiState {
        expanded = false
        temporarilyDismissed = true
        return state
    }

    fun restoreFromNotification(): FloatingBubbleUiState {
        temporarilyDismissed = false
        return state
    }

    fun onNotificationReceived(category: String): FloatingBubbleUiState {
        if (mainActivityForeground || state.expanded) {
            return state
        }
        if (category.equals("approval", ignoreCase = true)) {
            badge = BubbleBadge.APPROVAL
        } else if (badge == BubbleBadge.NONE) {
            badge = BubbleBadge.UNREAD
        }
        return state
    }

    fun clearBadge(): FloatingBubbleUiState {
        badge = BubbleBadge.NONE
        return state
    }
}

object BubblePositionMath {

    fun snapToEdge(
        centerX: Int,
        screenWidth: Int,
        bubbleSizePx: Int,
        insetLeft: Int,
        insetRight: Int,
        marginPx: Int,
    ): Pair<BubbleHorizontalEdge, Int> {
        val leftX = insetLeft + marginPx
        val rightX = (screenWidth - insetRight - marginPx - bubbleSizePx).coerceAtLeast(leftX)
        val midpoint = (insetLeft + (screenWidth - insetRight)) / 2
        return if (centerX < midpoint) {
            BubbleHorizontalEdge.LEFT to leftX
        } else {
            BubbleHorizontalEdge.RIGHT to rightX
        }
    }

    fun clampY(
        y: Int,
        screenHeight: Int,
        bubbleSizePx: Int,
        insetTop: Int,
        insetBottom: Int,
        marginPx: Int,
    ): Int {
        val minY = insetTop + marginPx
        val maxY = (screenHeight - insetBottom - marginPx - bubbleSizePx).coerceAtLeast(minY)
        return y.coerceIn(minY, maxY)
    }

    fun toYFraction(
        y: Int,
        screenHeight: Int,
        bubbleSizePx: Int,
        insetTop: Int,
        insetBottom: Int,
        marginPx: Int,
    ): Float {
        val minY = insetTop + marginPx
        val maxY = (screenHeight - insetBottom - marginPx - bubbleSizePx).coerceAtLeast(minY)
        val span = maxY - minY
        if (span <= 0) return 0f
        return ((y.coerceIn(minY, maxY) - minY).toFloat() / span.toFloat()).coerceIn(0f, 1f)
    }

    fun fromYFraction(
        yFraction: Float,
        screenHeight: Int,
        bubbleSizePx: Int,
        insetTop: Int,
        insetBottom: Int,
        marginPx: Int,
    ): Int {
        val minY = insetTop + marginPx
        val maxY = (screenHeight - insetBottom - marginPx - bubbleSizePx).coerceAtLeast(minY)
        val clampedFrac = yFraction.coerceIn(0f, 1f)
        return minY + ((maxY - minY) * clampedFrac).roundToInt()
    }

    fun isInDismissZone(
        bubbleCenterX: Int,
        bubbleCenterY: Int,
        dismissCenterX: Int,
        dismissCenterY: Int,
        radiusPx: Int,
    ): Boolean {
        val dist = hypot(
            (bubbleCenterX - dismissCenterX).toDouble(),
            (bubbleCenterY - dismissCenterY).toDouble(),
        )
        return dist <= radiusPx.toDouble()
    }
}
