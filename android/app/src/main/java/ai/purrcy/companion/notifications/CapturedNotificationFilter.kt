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
    val textLines: List<String> = emptyList(),
    val messagingLines: List<String> = emptyList(),
    val canReply: Boolean = false,
)

data class FilteredCapturedNotification(
    val packageName: String,
    val appLabel: String,
    val title: String,
    val text: String,
    val postedAt: String,
    val postedAtMillis: Long,
    val notificationKey: String,
    val canReply: Boolean = false,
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
        if (raw.isOngoing) return null
        if (pkg !in allowlist) return null

        val key = raw.notificationKey.trim()
        if (key.isEmpty()) return null

        val title = truncateUtf8(raw.title.trim(), MAX_TITLE_BYTES)
        val mergedText = mergeText(raw.text, raw.bigText, raw.textLines, raw.messagingLines)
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
            canReply = raw.canReply,
        )
    }

    internal fun mergeText(
        text: String,
        bigText: String,
        textLines: List<String> = emptyList(),
        messagingLines: List<String> = emptyList(),
    ): String {
        val messages = messagingLines.map { it.trim() }.filter { it.isNotEmpty() }
        if (messages.isNotEmpty()) {
            return selectRecentLinesWithinBytes(messages, MAX_TEXT_BYTES)
        }
        val t = text.trim()
        val bt = bigText.trim()
        val lines = textLines.map { it.trim() }.filter { it.isNotEmpty() }.joinToString("\n")
        val expanded = bt.ifEmpty { lines }
        return when {
            expanded.isEmpty() -> t
            t.isEmpty() -> expanded
            expanded.contains(t) -> expanded
            t.contains(expanded) -> t
            else -> "$t\n$expanded"
        }
    }

    private fun selectRecentLinesWithinBytes(lines: List<String>, maxBytes: Int): String {
        val kept = ArrayList<String>()
        var usedBytes = 0
        for (i in lines.lastIndex downTo 0) {
            val line = lines[i]
            val lineBytes = line.toByteArray(Charsets.UTF_8).size
            val separatorBytes = if (kept.isEmpty()) 0 else 1
            if (usedBytes + separatorBytes + lineBytes <= maxBytes) {
                kept.add(line)
                usedBytes += separatorBytes + lineBytes
            } else if (kept.isEmpty()) {
                return truncateUtf8(line, maxBytes)
            } else {
                break
            }
        }
        kept.reverse()
        return kept.joinToString("\n")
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
