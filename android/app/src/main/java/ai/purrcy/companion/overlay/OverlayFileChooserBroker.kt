package ai.purrcy.companion.overlay

import ai.purrcy.companion.webview.FileChooserPlan
import android.net.Uri
import java.util.concurrent.atomic.AtomicLong

/**
 * Single-flight handoff broker between the Floating Bubble's Service-hosted WebView
 * and [OverlayFileChooserActivity] so `<input type="file">` and camera capture work
 * without wedging Chromium's file-chooser callback.
 */
class OverlayFileChooserBroker<U> {

    private data class PendingRequest<U>(
        val requestId: Long,
        var plan: FileChooserPlan?,
        val onRestoreOverlay: () -> Unit,
        val onResult: (List<U>?) -> Unit,
    )

    private val seq = AtomicLong(0L)
    private var active: PendingRequest<U>? = null

    val hasPending: Boolean
        get() = synchronized(this) { active != null }

    fun begin(
        plan: FileChooserPlan,
        onHideOverlay: () -> Unit,
        onRestoreOverlay: () -> Unit,
        onResult: (List<U>?) -> Unit,
    ): Long {
        val previous = synchronized(this) {
            val prev = active
            val id = seq.incrementAndGet()
            active = PendingRequest(
                requestId = id,
                plan = plan,
                onRestoreOverlay = onRestoreOverlay,
                onResult = onResult,
            )
            prev to id
        }
        val (prev, id) = previous
        if (prev != null) {
            prev.onResult(null)
            prev.onRestoreOverlay()
        }
        onHideOverlay()
        return id
    }

    fun consumePlan(requestId: Long): FileChooserPlan? = synchronized(this) {
        val current = active ?: return null
        if (current.requestId != requestId) return null
        val plan = current.plan
        current.plan = null
        plan
    }

    fun isPlanConsumed(requestId: Long): Boolean = synchronized(this) {
        val current = active ?: return true
        if (current.requestId != requestId) return true
        current.plan == null
    }

    fun complete(requestId: Long, uris: List<U>?) {
        val finished = synchronized(this) {
            val current = active ?: return
            if (current.requestId != requestId) return
            active = null
            current
        }
        finished.onResult(uris)
        finished.onRestoreOverlay()
    }

    fun cancel(requestId: Long? = null) {
        val finished = synchronized(this) {
            val current = active ?: return
            if (requestId != null && current.requestId != requestId) return
            active = null
            current
        }
        finished.onResult(null)
        finished.onRestoreOverlay()
    }

    companion object {
        val shared: OverlayFileChooserBroker<Uri> = OverlayFileChooserBroker()
    }
}
