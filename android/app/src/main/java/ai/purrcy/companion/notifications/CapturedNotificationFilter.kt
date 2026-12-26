package ai.purrcy.companion.notifications

import java.time.Instant

data class RawCapturedNotification(
    val packageName: String,
    val appLabel: String,
    val title: String,
    val text: String,
    val bigText: String,
    val postedAtMillis: Long,
    val notificationKey: String,
    val isOngoing: Boolean,
    val isGroupSummary: Boolean = false,
)

data class FilteredCapturedNotification(
    val packageName: String,
    val appLabel: String,
    val title: String,
    val text: String,
    val postedAt: String,
    val postedAtMillis: Long,
    val notificationKey: String,
)

/**
 * Pure filtering, field merging, and UTF-8 2 KB truncation for Android Captured Notifications.
 */
object CapturedNotificationFilter {
    const val MAX_TEXT_BYTES: Int = 2048
    const val MAX_TITLE_BYTES: Int = 1024

    fun filterAndNormalize(
        raw: RawCapturedNotification,
        allowlist: Set<String>,
        ownPackageName: String,
    ): FilteredCapturedNotification? {
        val pkg = raw.packageName.trim()
        if (pkg.isEmpty() || pkg == ownPackageName) return null
        if (raw.isOngoing || raw.isGroupSummary) return null
        if (pkg !in allowlist) return null

        val key = raw.notificationKey.trim()
        if (key.isEmpty()) return null

        val title = truncateUtf8(raw.title.trim(), MAX_TITLE_BYTES)
        val mergedText = mergeText(raw.text, raw.bigText)
        val truncatedText = truncateUtf8(mergedText, MAX_TEXT_BYTES)
        if (title.isEmpty() && truncatedText.isEmpty()) return null

        val label = raw.appLabel.trim().ifEmpty { pkg }
        val postedAt = Instant.ofEpochMilli(raw.postedAtMillis).toString()

        return FilteredCapturedNotification(
            packageName = pkg,
            appLabel = label,
            title = title,
            text = truncatedText,
            postedAt = postedAt,
            postedAtMillis = raw.postedAtMillis,
            notificationKey = key,
        )
    }

    internal fun mergeText(text: String, bigText: String): String {
        val t = text.trim()
        val bt = bigText.trim()
        return when {
            bt.isEmpty() -> t
            t.isEmpty() -> bt
            bt.contains(t) -> bt
            t.contains(bt) -> t
            else -> "$t\n$bt"
        }
    }

    /**
     * Truncate [input] so its UTF-8 byte length is at most [maxBytes] without splitting
     * multi-byte UTF-8 sequences or UTF-16 surrogate pairs.
     */
    fun truncateUtf8(input: String, maxBytes: Int): String {
        if (maxBytes <= 0 || input.isEmpty()) return ""
        val bytes = input.toByteArray(Charsets.UTF_8)
        if (bytes.size <= maxBytes) return input

        var usedBytes = 0
        val out = StringBuilder()
        var index = 0
        while (index < input.length) {
            val codePoint = input.codePointAt(index)
            val charCount = Character.charCount(codePoint)
            val cpBytes = when {
                codePoint <= 0x7F -> 1
                codePoint <= 0x7FF -> 2
                codePoint <= 0xFFFF -> 3
                else -> 4
            }
            if (usedBytes + cpBytes > maxBytes) break
            out.appendCodePoint(codePoint)
            usedBytes += cpBytes
            index += charCount
        }
        return out.toString()
    }
}
