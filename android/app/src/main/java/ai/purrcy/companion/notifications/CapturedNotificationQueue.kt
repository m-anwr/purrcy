package ai.purrcy.companion.notifications

/**
 * Bounded offline buffer (max 200 items / 24h TTL) backed by Room's [CapturedNotificationDao].
 */
class CapturedNotificationQueue(
    private val dao: CapturedNotificationDao,
    private val clock: () -> Long = System::currentTimeMillis,
) {
    suspend fun enqueue(item: FilteredCapturedNotification): Boolean {
        val now = clock()
        val insertedId = dao.insert(
            CapturedNotificationEntity(
                packageName = item.packageName,
                appLabel = item.appLabel,
                title = item.title,
                text = item.text,
                postedAt = item.postedAt,
                postedAtMillis = item.postedAtMillis,
                notificationKey = item.notificationKey,
                capturedAtMillis = now,
                canReply = item.canReply,
            ),
        )
        dao.deleteOlderThan(now - TTL_MILLIS)
        dao.trimToMaxItems(MAX_ITEMS)
        return insertedId != -1L
    }

    suspend fun peekBatch(limit: Int = DEFAULT_BATCH_SIZE): List<CapturedNotificationEntity> {
        val now = clock()
        dao.deleteOlderThan(now - TTL_MILLIS)
        return dao.peekBatch(limit.coerceIn(1, MAX_ITEMS))
    }

    suspend fun acknowledge(ids: List<Long>): Int {
        if (ids.isEmpty()) return 0
        return dao.deleteByIds(ids)
    }

    suspend fun size(): Int = dao.count()

    companion object {
        const val MAX_ITEMS: Int = 200
        const val TTL_MILLIS: Long = 24L * 60L * 60L * 1000L
        const val DEFAULT_BATCH_SIZE: Int = 50
    }
}
