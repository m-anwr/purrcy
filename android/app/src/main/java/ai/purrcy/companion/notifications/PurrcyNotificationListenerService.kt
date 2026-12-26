package ai.purrcy.companion.notifications

import ai.purrcy.companion.PurrcyApplication
import android.app.Notification
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch

/**
 * Captures notifications from user-allowlisted apps, buffers them in Room, and flushes to the
 * Host Node whenever reachable (ADR-0019).
 */
class PurrcyNotificationListenerService : NotificationListenerService() {

    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    override fun onNotificationPosted(sbn: StatusBarNotification?) {
        if (sbn == null) return
        val app = application as? PurrcyApplication ?: return
        val allowlist = app.companionPreferences.getNotificationAllowlist().toSet()
        if (allowlist.isEmpty()) return

        val notification = sbn.notification ?: return
        val extras = notification.extras
        val flags = notification.flags
        val isOngoing = sbn.isOngoing ||
            (flags and Notification.FLAG_ONGOING_EVENT) != 0 ||
            (flags and Notification.FLAG_FOREGROUND_SERVICE) != 0

        val pkg = sbn.packageName.orEmpty()
        val appLabel = resolveAppLabel(pkg)
        val textLines = extras?.getCharSequenceArray(Notification.EXTRA_TEXT_LINES)
            ?.mapNotNull { it?.toString()?.trim() }
            ?.filter { it.isNotEmpty() }
            .orEmpty()
        val raw = RawCapturedNotification(
            packageName = pkg,
            appLabel = appLabel,
            title = extras?.getCharSequence(Notification.EXTRA_TITLE)?.toString().orEmpty(),
            text = extras?.getCharSequence(Notification.EXTRA_TEXT)?.toString().orEmpty(),
            bigText = extras?.getCharSequence(Notification.EXTRA_BIG_TEXT)?.toString().orEmpty(),
            postedAtMillis = sbn.postTime,
            notificationKey = sbn.key.orEmpty(),
            isOngoing = isOngoing,
            textLines = textLines,
        )

        val filtered = CapturedNotificationFilter.filterAndNormalize(
            raw = raw,
            allowlist = allowlist,
            ownPackageName = packageName,
        ) ?: return

        serviceScope.launch {
            runCatching {
                app.capturedNotificationQueue.enqueue(filtered)
                app.capturedNotificationUploader.flush()
            }
        }
    }

    override fun onListenerConnected() {
        super.onListenerConnected()
        activeInstance = this
    }

    override fun onListenerDisconnected() {
        if (activeInstance === this) {
            activeInstance = null
        }
        super.onListenerDisconnected()
    }

    override fun onDestroy() {
        if (activeInstance === this) {
            activeInstance = null
        }
        serviceScope.cancel()
        super.onDestroy()
    }

    private fun resolveAppLabel(packageName: String): String {
        if (packageName.isBlank()) return ""
        return runCatching {
            val pm = packageManager
            val appInfo = pm.getApplicationInfo(packageName, 0)
            pm.getApplicationLabel(appInfo).toString()
        }.getOrDefault(packageName)
    }

    companion object {
        @Volatile
        private var activeInstance: PurrcyNotificationListenerService? = null

        fun cancelNotificationByKey(key: String): Result<Unit> {
            val service = activeInstance
                ?: return Result.failure(
                    IllegalStateException(
                        "Notification Access is not active on this Android device; cannot dismiss notification.",
                    ),
                )
            return runCatching {
                service.cancelNotification(key)
            }
        }
    }
}
