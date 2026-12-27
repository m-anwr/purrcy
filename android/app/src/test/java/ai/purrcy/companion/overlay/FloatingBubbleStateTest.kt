package ai.purrcy.companion.overlay

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class FloatingBubbleStateTest {

    @Test
    fun `bubble stays hidden until enabled, permitted, paired, and service running`() {
        val sm = FloatingBubbleStateMachine()
        assertFalse(sm.state.visible)

        sm.updatePrerequisites(enabled = true, permissionGranted = false, serviceRunning = true, paired = true)
        assertFalse(sm.state.visible)

        sm.updatePrerequisites(enabled = true, permissionGranted = true, serviceRunning = false, paired = true)
        assertFalse(sm.state.visible)

        sm.updatePrerequisites(enabled = true, permissionGranted = true, serviceRunning = true, paired = false)
        assertFalse(sm.state.visible)

        sm.updatePrerequisites(enabled = true, permissionGranted = true, serviceRunning = true, paired = true)
        assertTrue(sm.state.visible)
        assertFalse(sm.state.expanded)
    }

    @Test
    fun `entering MainActivity hides and collapses bubble and clears badge and temporary dismiss`() {
        val sm = FloatingBubbleStateMachine()
        sm.updatePrerequisites(enabled = true, permissionGranted = true, serviceRunning = true, paired = true)
        sm.onNotificationReceived(category = "approval")
        assertEquals(BubbleBadge.APPROVAL, sm.state.badge)

        sm.setExpanded(true)
        assertTrue(sm.state.expanded)
        assertEquals(BubbleBadge.NONE, sm.state.badge)

        sm.dismissTemporarily()
        assertFalse(sm.state.visible)
        assertTrue(sm.state.temporarilyDismissed)

        // Opening MainActivity resets temporary dismiss and keeps bubble hidden while in app
        sm.setMainActivityForeground(true)
        assertFalse(sm.state.visible)
        assertFalse(sm.state.temporarilyDismissed)
        assertFalse(sm.state.expanded)

        // Leaving MainActivity restores the bubble
        sm.setMainActivityForeground(false)
        assertTrue(sm.state.visible)
    }

    @Test
    fun `temporary dismiss can be restored from service notification without changing enabled flag`() {
        val sm = FloatingBubbleStateMachine()
        sm.updatePrerequisites(enabled = true, permissionGranted = true, serviceRunning = true, paired = true)
        assertTrue(sm.state.visible)

        sm.dismissTemporarily()
        assertFalse(sm.state.visible)
        assertTrue(sm.state.temporarilyDismissed)

        sm.restoreFromNotification()
        assertTrue(sm.state.visible)
        assertFalse(sm.state.temporarilyDismissed)
    }

    @Test
    fun `badge escalates from unread to approval and does not downgrade`() {
        val sm = FloatingBubbleStateMachine()
        sm.updatePrerequisites(enabled = true, permissionGranted = true, serviceRunning = true, paired = true)

        sm.onNotificationReceived(category = "turn_complete")
        assertEquals(BubbleBadge.UNREAD, sm.state.badge)

        sm.onNotificationReceived(category = "approval")
        assertEquals(BubbleBadge.APPROVAL, sm.state.badge)

        sm.onNotificationReceived(category = "reminder")
        assertEquals(BubbleBadge.APPROVAL, sm.state.badge)

        // Expanding clears the badge and suppresses new badges while open
        sm.setExpanded(true)
        assertEquals(BubbleBadge.NONE, sm.state.badge)

        sm.onNotificationReceived(category = "approval")
        assertEquals(BubbleBadge.NONE, sm.state.badge)
    }

    @Test
    fun `snapToEdge picks nearest horizontal edge within safe insets`() {
        val (leftEdge, leftX) = BubblePositionMath.snapToEdge(
            centerX = 200,
            screenWidth = 1080,
            bubbleSizePx = 160,
            insetLeft = 10,
            insetRight = 10,
            marginPx = 24,
        )
        assertEquals(BubbleHorizontalEdge.LEFT, leftEdge)
        assertEquals(34, leftX)

        val (rightEdge, rightX) = BubblePositionMath.snapToEdge(
            centerX = 700,
            screenWidth = 1080,
            bubbleSizePx = 160,
            insetLeft = 10,
            insetRight = 10,
            marginPx = 24,
        )
        assertEquals(BubbleHorizontalEdge.RIGHT, rightEdge)
        assertEquals(1080 - 10 - 24 - 160, rightX)
    }

    @Test
    fun `yFraction round-trips and clamps inside vertical safe insets`() {
        val clampedLow = BubblePositionMath.clampY(
            y = -50,
            screenHeight = 2400,
            bubbleSizePx = 160,
            insetTop = 100,
            insetBottom = 120,
            marginPx = 20,
        )
        assertEquals(120, clampedLow)

        val clampedHigh = BubblePositionMath.clampY(
            y = 5000,
            screenHeight = 2400,
            bubbleSizePx = 160,
            insetTop = 100,
            insetBottom = 120,
            marginPx = 20,
        )
        assertEquals(2400 - 120 - 20 - 160, clampedHigh)

        val frac = BubblePositionMath.toYFraction(
            y = 1100,
            screenHeight = 2400,
            bubbleSizePx = 160,
            insetTop = 100,
            insetBottom = 120,
            marginPx = 20,
        )
        val restored = BubblePositionMath.fromYFraction(
            yFraction = frac,
            screenHeight = 2400,
            bubbleSizePx = 160,
            insetTop = 100,
            insetBottom = 120,
            marginPx = 20,
        )
        assertEquals(1100, restored)
    }

    @Test
    fun `isInDismissZone detects overlap within radius`() {
        assertTrue(
            BubblePositionMath.isInDismissZone(
                bubbleCenterX = 540,
                bubbleCenterY = 2150,
                dismissCenterX = 540,
                dismissCenterY = 2180,
                radiusPx = 120,
            ),
        )
        assertFalse(
            BubblePositionMath.isInDismissZone(
                bubbleCenterX = 540,
                bubbleCenterY = 1900,
                dismissCenterX = 540,
                dismissCenterY = 2180,
                radiusPx = 120,
            ),
        )
    }
}
