package ai.purrcy.companion.notifications

import ai.purrcy.companion.PurrcyApplication
import android.app.Notification
import android.app.RemoteInput
import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import androidx.core.app.NotificationCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch

/**
 * Short-lived in-memory cache suppressing self-reply echo loops when messaging apps repost
 * a notification containing the user's own reply shortly after RemoteInput submission.
 */
internal class SelfReplyEchoCache(
    private val clock: () -> Long = System::currentTimeMillis,
    private val ttlMillis: Long = DEFAULT_TTL_MILLIS,
) {
    private data class SentReply(val text: String, val sentAtMillis: Long)

    private val lock = Any()
    private val recentByKey = LinkedHashMap<String, MutableList<SentReply>>()

    fun record(notificationKey: String, replyText: String) {
        val key = notificationKey.trim()
        val normalized = replyText.trim()
        if (key.isEmpty() || normalized.isEmpty()) return
        val now = clock()
        synchronized(lock) {
            pruneLocked(now)
            val list = recentByKey.getOrPut(key) { mutableListOf() }
            list.add(SentReply(normalized, now))
        }
    }

    fun remove(notificationKey: String, replyText: String) {
        val key = notificationKey.trim()
        val normalized = replyText.trim()
        if (key.isEmpty() || normalized.isEmpty()) return
        synchronized(lock) {
            val list = recentByKey[key] ?: return
            val idx = list.indexOfLast { it.text == normalized }
            if (idx >= 0) {
                list.removeAt(idx)
            }
            if (list.isEmpty()) {
                recentByKey.remove(key)
            }
        }
    }

    fun isEcho(
        notificationKey: String,
        latestMessageText: String?,
        remoteInputHistory: List<String>,
        isLatestFromSelf: Boolean,
        hasMessagingStyle: Boolean = false,
    ): Boolean {
        val key = notificationKey.trim()
        if (key.isEmpty()) return false
        val now = clock()
        synchronized(lock) {
            pruneLocked(now)
            val sent = recentByKey[key] ?: return false
            if (sent.isEmpty()) return false
            if (isLatestFromSelf) return true
            val latestTrimmed = latestMessageText?.trim().orEmpty()
            if (latestTrimmed.isNotEmpty() && sent.any { it.text == latestTrimmed }) {
                return true
            }
            if (hasMessagingStyle) {
                // MessagingStyle has a newer non-self message that does not match our reply;
                // ignore stale EXTRA_REMOTE_INPUT_HISTORY entries from our earlier reply.
                return false
            }
            val historyTrimmed = remoteInputHistory.map { it.trim() }.filter { it.isNotEmpty() }
            return sent.any { entry -> historyTrimmed.any { it == entry.text } }
        }
    }

    private fun pruneLocked(now: Long) {
        val iter = recentByKey.entries.iterator()
        while (iter.hasNext()) {
            val entry = iter.next()
            entry.value.removeAll { now - it.sentAtMillis > ttlMillis }
            if (entry.value.isEmpty()) {
                iter.remove()
            }
        }
    }

    companion object {
        const val DEFAULT_TTL_MILLIS: Long = 30_000L
    }
}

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
        val messagingStyle = runCatching {
            NotificationCompat.MessagingStyle.extractMessagingStyleFromNotification(notification)
        }.getOrNull()
        val notificationKey = sbn.key.orEmpty()
        val remoteInputHistory = extras?.getCharSequenceArray(Notification.EXTRA_REMOTE_INPUT_HISTORY)
            ?.mapNotNull { it?.toString()?.trim() }
            ?.filter { it.isNotEmpty() }
            .orEmpty()
        val latestMessage = messagingStyle?.messages?.lastOrNull()
        val latestMessageText = latestMessage?.text?.toString()?.trim()
            ?: extras?.getCharSequence(Notification.EXTRA_TEXT)?.toString()?.trim()
        val userPersonName = messagingStyle?.user?.name?.toString()?.trim().orEmpty()
        val latestSenderName = latestMessage?.person?.name?.toString()?.trim().orEmpty()
        val isLatestFromSelf = latestMessage != null && (
            latestMessage.person == null ||
                (userPersonName.isNotEmpty() && latestSenderName == userPersonName)
            )
        if (
            selfReplyEchoCache.isEcho(
                notificationKey = notificationKey,
                latestMessageText = latestMessageText,
                remoteInputHistory = remoteInputHistory,
                isLatestFromSelf = isLatestFromSelf,
                hasMessagingStyle = latestMessage != null,
            )
        ) {
            return
        }

        val messagingLines = extractMessagingLines(messagingStyle)
        val rawTitle = extras?.getCharSequence(Notification.EXTRA_TITLE)?.toString().orEmpty()
            .ifBlank { messagingStyle?.conversationTitle?.toString().orEmpty() }
        val canReply = findFreeFormReplyAction(notification) != null

        val raw = RawCapturedNotification(
            packageName = pkg,
            appLabel = appLabel,
            title = rawTitle,
            text = extras?.getCharSequence(Notification.EXTRA_TEXT)?.toString().orEmpty(),
            bigText = extras?.getCharSequence(Notification.EXTRA_BIG_TEXT)?.toString().orEmpty(),
            postedAtMillis = sbn.postTime,
            notificationKey = notificationKey,
            isOngoing = isOngoing,
            textLines = textLines,
            messagingLines = messagingLines,
            canReply = canReply,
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
        private val selfReplyEchoCache = SelfReplyEchoCache()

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

        fun replyToNotification(
            context: Context,
            notificationKey: String,
            expectedPackageName: String,
            replyText: String,
        ): Result<Unit> {
            val service = activeInstance
                ?: return Result.failure(
                    IllegalStateException(
                        "listener_not_connected: Notification Access is not active on this Android device.",
                    ),
                )
            val activeList = runCatching { service.activeNotifications }.getOrNull()
                ?: return Result.failure(
                    IllegalStateException(
                        "listener_not_connected: Unable to query active notifications.",
                    ),
                )
            val sbn = activeList.firstOrNull { it.key == notificationKey }
                ?: return Result.failure(
                    IllegalStateException(
                        "notification_not_active: Notification is no longer active on this Android device.",
                    ),
                )
            if (sbn.packageName != expectedPackageName) {
                return Result.failure(
                    IllegalStateException(
                        "package_mismatch: Active notification package '${sbn.packageName}' does not match expected '$expectedPackageName'.",
                    ),
                )
            }
            val notification = sbn.notification
                ?: return Result.failure(
                    IllegalStateException("not_replyable: Notification payload is unavailable."),
                )
            val replyPair = findFreeFormReplyAction(notification)
                ?: return Result.failure(
                    IllegalStateException(
                        "not_replyable: Active notification has no free-form RemoteInput reply action.",
                    ),
                )
            val (action, remoteInput) = replyPair
            selfReplyEchoCache.record(notificationKey, replyText)
            return runCatching {
                val fillInIntent = Intent()
                val resultsBundle = Bundle().apply {
                    putCharSequence(remoteInput.resultKey, replyText)
                }
                RemoteInput.addResultsToIntent(action.remoteInputs, fillInIntent, resultsBundle)
                action.actionIntent.send(context, 0, fillInIntent)
            }.onFailure {
                selfReplyEchoCache.remove(notificationKey, replyText)
            }
        }

        internal fun extractMessagingLines(
            style: NotificationCompat.MessagingStyle?,
        ): List<String> {
            if (style == null) return emptyList()
            val messages = style.messages.orEmpty()
            if (messages.isEmpty()) return emptyList()
            return messages.mapNotNull { msg ->
                val body = msg.text?.toString()?.trim().orEmpty()
                if (body.isEmpty()) return@mapNotNull null
                val sender = msg.person?.name?.toString()?.trim().orEmpty()
                if (sender.isNotEmpty()) "$sender: $body" else body
            }
        }

        internal fun findFreeFormReplyAction(
            notification: Notification,
        ): Pair<Notification.Action, android.app.RemoteInput>? {
            if ((notification.flags and Notification.FLAG_GROUP_SUMMARY) != 0) {
                return null
            }
            val actions = notification.actions ?: return null
            for (action in actions) {
                if (action.actionIntent == null) continue
                val remoteInput = action.remoteInputs
                    ?.firstOrNull { it != null && it.allowFreeFormInput }
                if (remoteInput != null) {
                    return action to remoteInput
                }
            }
            return null
        }
    }
}
