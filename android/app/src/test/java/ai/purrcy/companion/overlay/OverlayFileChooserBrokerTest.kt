package ai.purrcy.companion.overlay

import ai.purrcy.companion.webview.FileChooserPlan
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class OverlayFileChooserBrokerTest {

    @Test
    fun `begin hides overlay, exposes plan, and complete delivers uris and restores overlay once`() {
        val broker = OverlayFileChooserBroker<String>()
        var hideCount = 0
        var restoreCount = 0
        val results = mutableListOf<List<String>?>()

        val plan = FileChooserPlan.DocumentPicker(
            primaryMimeType = "image/*",
            extraMimeTypes = emptyList(),
            allowMultiple = true,
        )
        val reqId = broker.begin(
            plan = plan,
            onHideOverlay = { hideCount++ },
            onRestoreOverlay = { restoreCount++ },
            onResult = { results.add(it) },
        )

        assertEquals(1, hideCount)
        assertEquals(0, restoreCount)
        assertTrue(broker.hasPending)
        assertFalse(broker.isPlanConsumed(reqId))
        assertEquals(plan, broker.consumePlan(reqId))
        assertTrue(broker.isPlanConsumed(reqId))
        // Second consume returns null so duplicate starts don't double-launch
        assertNull(broker.consumePlan(reqId))

        broker.complete(reqId, listOf("content://img/1", "content://img/2"))
        // Duplicate complete is ignored
        broker.complete(reqId, listOf("content://img/3"))

        assertFalse(broker.hasPending)
        assertEquals(1, restoreCount)
        assertEquals(listOf(listOf("content://img/1", "content://img/2")), results)
    }

    @Test
    fun `cancel delivers null and restores overlay so WebView file input never wedges`() {
        val broker = OverlayFileChooserBroker<String>()
        var restoreCount = 0
        val results = mutableListOf<List<String>?>()

        val reqId = broker.begin(
            plan = FileChooserPlan.CameraCapture,
            onHideOverlay = {},
            onRestoreOverlay = { restoreCount++ },
            onResult = { results.add(it) },
        )

        broker.cancel(reqId)
        assertFalse(broker.hasPending)
        assertEquals(1, restoreCount)
        assertEquals(listOf<List<String>?>(null), results)
    }

    @Test
    fun `starting a new request cancels the previous one and stale completions are ignored`() {
        val broker = OverlayFileChooserBroker<String>()
        val firstResults = mutableListOf<List<String>?>()
        val secondResults = mutableListOf<List<String>?>()
        var firstRestores = 0
        var secondRestores = 0

        val req1 = broker.begin(
            plan = FileChooserPlan.CameraCapture,
            onHideOverlay = {},
            onRestoreOverlay = { firstRestores++ },
            onResult = { firstResults.add(it) },
        )

        val req2 = broker.begin(
            plan = FileChooserPlan.CameraCapture,
            onHideOverlay = {},
            onRestoreOverlay = { secondRestores++ },
            onResult = { secondResults.add(it) },
        )

        assertEquals(listOf<List<String>?>(null), firstResults)
        assertEquals(1, firstRestores)

        // Stale completion for req1 must not touch req2
        broker.complete(req1, listOf("content://stale"))
        assertTrue(broker.hasPending)
        assertTrue(secondResults.isEmpty())

        broker.complete(req2, listOf("content://fresh"))
        assertFalse(broker.hasPending)
        assertEquals(1, secondRestores)
        assertEquals(listOf(listOf("content://fresh")), secondResults)
    }
}
