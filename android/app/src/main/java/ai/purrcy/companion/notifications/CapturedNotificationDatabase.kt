package ai.purrcy.companion.notifications

import android.content.Context
import androidx.room.ColumnInfo
import androidx.room.Dao
import androidx.room.Database
import androidx.room.Entity
import androidx.room.Index
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.PrimaryKey
import androidx.room.Query
import androidx.room.Room
import androidx.room.RoomDatabase

@Entity(
    tableName = "captured_notification_queue",
    indices = [
        Index(value = ["notification_key", "posted_at"], unique = true),
        Index(value = ["posted_at_millis"]),
    ],
)
data class CapturedNotificationEntity(
    @PrimaryKey(autoGenerate = true) val id: Long = 0,
    @ColumnInfo(name = "package_name") val packageName: String,
    @ColumnInfo(name = "app_label") val appLabel: String,
    val title: String,
    val text: String,
    @ColumnInfo(name = "posted_at") val postedAt: String,
    @ColumnInfo(name = "posted_at_millis") val postedAtMillis: Long,
    @ColumnInfo(name = "notification_key") val notificationKey: String,
    @ColumnInfo(name = "captured_at_millis") val capturedAtMillis: Long,
)

@Dao
interface CapturedNotificationDao {
    @Insert(onConflict = OnConflictStrategy.IGNORE)
    suspend fun insert(entity: CapturedNotificationEntity): Long

    @Query("DELETE FROM captured_notification_queue WHERE captured_at_millis < :cutoffMillis")
    suspend fun deleteOlderThan(cutoffMillis: Long): Int

    @Query(
        """
        DELETE FROM captured_notification_queue
        WHERE id NOT IN (
            SELECT id FROM captured_notification_queue
            ORDER BY posted_at_millis DESC, id DESC
            LIMIT :maxItems
        )
        """,
    )
    suspend fun trimToMaxItems(maxItems: Int): Int

    @Query(
        """
        SELECT * FROM captured_notification_queue
        ORDER BY posted_at_millis ASC, id ASC
        LIMIT :limit
        """,
    )
    suspend fun peekBatch(limit: Int): List<CapturedNotificationEntity>

    @Query("DELETE FROM captured_notification_queue WHERE id IN (:ids)")
    suspend fun deleteByIds(ids: List<Long>): Int

    @Query("SELECT COUNT(*) FROM captured_notification_queue")
    suspend fun count(): Int
}

@Database(
    entities = [CapturedNotificationEntity::class],
    version = 1,
    exportSchema = false,
)
abstract class CapturedNotificationDatabase : RoomDatabase() {
    abstract fun capturedNotificationDao(): CapturedNotificationDao

    companion object {
        private const val DB_NAME = "purrcy_captured_notifications.db"

        fun create(context: Context): CapturedNotificationDatabase {
            return Room.databaseBuilder(
                context.applicationContext,
                CapturedNotificationDatabase::class.java,
                DB_NAME,
            ).fallbackToDestructiveMigration(dropAllTables = true).build()
        }
    }
}
