package ai.purrcy.companion

import ai.purrcy.companion.auth.AuthRepository
import ai.purrcy.companion.auth.KeystoreSecureStore
import ai.purrcy.companion.notifications.PurrcyNotificationChannels
import ai.purrcy.companion.notifications.ReminderActionClient
import ai.purrcy.companion.settings.CompanionPreferences
import android.app.Application
import okhttp3.OkHttpClient
import java.util.concurrent.TimeUnit

/**
 * Application-scoped container sharing a single [AuthRepository] (and its single-flight
 * refresh mutex) across [MainActivity], [ai.purrcy.companion.service.PurrcyDeviceService],
 * and [ai.purrcy.companion.notifications.ReminderActionReceiver].
 */
class PurrcyApplication : Application() {

    lateinit var httpClient: OkHttpClient
        private set

    lateinit var authRepository: AuthRepository
        private set

    lateinit var companionPreferences: CompanionPreferences
        private set

    lateinit var reminderActionClient: ReminderActionClient
        private set

    override fun onCreate() {
        super.onCreate()
        httpClient = OkHttpClient.Builder()
            .pingInterval(25, TimeUnit.SECONDS)
            .build()
        authRepository = AuthRepository(
            store = KeystoreSecureStore(this),
            httpClient = httpClient,
        )
        companionPreferences = CompanionPreferences(this)
        reminderActionClient = ReminderActionClient(
            authRepository = authRepository,
            httpClient = httpClient,
        )
        PurrcyNotificationChannels.ensureCreated(this)
    }
}
