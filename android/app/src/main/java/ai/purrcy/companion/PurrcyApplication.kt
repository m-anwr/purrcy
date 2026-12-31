package ai.purrcy.companion

import ai.purrcy.companion.auth.AuthRepository
import ai.purrcy.companion.auth.AuthenticatedJsonClient
import ai.purrcy.companion.auth.KeystoreSecureStore
import ai.purrcy.companion.context.BluetoothConnectionTracker
import ai.purrcy.companion.context.ContextSignalCoordinator
import ai.purrcy.companion.context.HttpContextSignalTransport
import ai.purrcy.companion.context.NoOpGeofenceRegistrar
import ai.purrcy.companion.notifications.CapturedNotificationDatabase
import ai.purrcy.companion.notifications.CapturedNotificationQueue
import ai.purrcy.companion.notifications.CapturedNotificationUploader
import ai.purrcy.companion.notifications.PurrcyNotificationChannels
import ai.purrcy.companion.notifications.ReminderActionClient
import ai.purrcy.companion.pairing.CleartextPolicyInterceptor
import ai.purrcy.companion.settings.CompanionPreferences
import ai.purrcy.companion.tools.AndroidDeviceToolPlatform
import ai.purrcy.companion.tools.DeviceToolExecutor
import android.Manifest
import android.app.Application
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.content.ContextCompat
import okhttp3.OkHttpClient
import java.util.concurrent.TimeUnit

/**
 * Application-scoped container sharing a single [AuthRepository] (and its single-flight
 * refresh mutex) across [MainActivity], [ai.purrcy.companion.service.PurrcyDeviceService],
 * [ai.purrcy.companion.notifications.PurrcyNotificationListenerService],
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

    lateinit var capturedNotificationDatabase: CapturedNotificationDatabase
        private set

    lateinit var capturedNotificationQueue: CapturedNotificationQueue
        private set

    lateinit var capturedNotificationUploader: CapturedNotificationUploader
        private set

    lateinit var deviceToolExecutor: DeviceToolExecutor
        private set

    lateinit var bluetoothConnectionTracker: BluetoothConnectionTracker
        private set

    lateinit var contextSignalCoordinator: ContextSignalCoordinator
        private set

    fun hasBluetoothConnectPermission(): Boolean {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            ContextCompat.checkSelfPermission(
                this,
                Manifest.permission.BLUETOOTH_CONNECT,
            ) == PackageManager.PERMISSION_GRANTED
        } else {
            true
        }
    }

    override fun onCreate() {
        super.onCreate()
        httpClient = OkHttpClient.Builder()
            .addInterceptor(CleartextPolicyInterceptor())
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
        capturedNotificationDatabase = CapturedNotificationDatabase.create(this)
        capturedNotificationQueue = CapturedNotificationQueue(
            dao = capturedNotificationDatabase.capturedNotificationDao(),
        )
        capturedNotificationUploader = CapturedNotificationUploader(
            queue = capturedNotificationQueue,
            authRepository = authRepository,
            httpClient = httpClient,
        )
        bluetoothConnectionTracker = BluetoothConnectionTracker()
        contextSignalCoordinator = ContextSignalCoordinator(
            geofenceRegistrar = NoOpGeofenceRegistrar,
            transport = HttpContextSignalTransport(
                client = AuthenticatedJsonClient(
                    authRepository = authRepository,
                    httpClient = httpClient,
                ),
            ),
            isSignalCategoryEnabled = { category ->
                when (category) {
                    "bluetooth" -> hasBluetoothConnectPermission()
                    else -> false
                }
            },
        )
        deviceToolExecutor = DeviceToolExecutor(
            platform = AndroidDeviceToolPlatform(
                context = this,
                getNotificationAllowlist = { companionPreferences.getNotificationAllowlist().toSet() },
                bluetoothTracker = bluetoothConnectionTracker,
            ),
            isToolEnabled = { toolName ->
                companionPreferences.getDeviceToolSwitches()[toolName] ?: false
            },
        )
        PurrcyNotificationChannels.ensureCreated(this)
    }
}
