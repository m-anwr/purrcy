package ai.purrcy.companion.service

import ai.purrcy.companion.PurrcyApplication
import ai.purrcy.companion.notifications.NotificationChannels
import ai.purrcy.companion.notifications.PurrcyNotificationChannels
import ai.purrcy.companion.notifications.PurrcyNotificationPoster
import android.annotation.SuppressLint
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationManagerCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

/**
 * `remoteMessaging` Foreground Service maintaining the persistent `/ws/agent`
 * (`client_role = "device_service"`) socket for native outbound notifications.
 */
class PurrcyDeviceService : Service() {

    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private lateinit var notificationPoster: PurrcyNotificationPoster
    private var connection: DeviceServiceConnection? = null
    private var connectivityManager: ConnectivityManager? = null
    private var networkCallback: ConnectivityManager.NetworkCallback? = null

    override fun onCreate() {
        super.onCreate()
        PurrcyNotificationChannels.ensureCreated(this)
        notificationPoster = PurrcyNotificationPoster(this)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val app = application as PurrcyApplication
        val action = intent?.action

        // Always promote to foreground promptly when started via startForegroundService.
        val initialStatus = if (app.companionPreferences.backgroundSyncEnabled) {
            DeviceConnectionStatus.CONNECTING
        } else {
            DeviceConnectionStatus.PAUSED
        }
        promoteToForeground(initialStatus)

        if (action == ACTION_STOP ||
            !app.companionPreferences.backgroundSyncEnabled ||
            app.authRepository.loadCredentials() == null
        ) {
            val paused = !app.companionPreferences.backgroundSyncEnabled
            _connectionStatus.value = if (paused) {
                DeviceConnectionStatus.PAUSED
            } else {
                DeviceConnectionStatus.DISCONNECTED
            }
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
            return START_NOT_STICKY
        }

        ensureConnectionStarted(app)
        if (action == ACTION_RECONNECT) {
            connection?.reconnectNow()
        }

        return START_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        unregisterNetworkCallback()
        val app = application as? PurrcyApplication
        val paused = app?.companionPreferences?.backgroundSyncEnabled == false
        connection?.stop(paused = paused)
        connection = null
        _connectionStatus.value = if (paused) {
            DeviceConnectionStatus.PAUSED
        } else {
            DeviceConnectionStatus.DISCONNECTED
        }
        serviceScope.cancel()
        super.onDestroy()
    }

    private fun ensureConnectionStarted(app: PurrcyApplication) {
        if (connection != null) return

        val conn = DeviceServiceConnection(
            authRepository = app.authRepository,
            httpClient = app.httpClient,
            onNotification = { payload ->
                notificationPoster.post(payload)
            },
        )
        connection = conn

        serviceScope.launch {
            conn.status.collect { status ->
                _connectionStatus.value = status
                updateServiceNotification(status)
            }
        }

        conn.start(serviceScope)
        registerNetworkCallback(conn)
    }

    private fun promoteToForeground(status: DeviceConnectionStatus) {
        val notification = notificationPoster.buildServiceNotification(status)
        val serviceType = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            ServiceInfo.FOREGROUND_SERVICE_TYPE_REMOTE_MESSAGING
        } else {
            0
        }
        ServiceCompat.startForeground(
            this,
            NotificationChannels.FOREGROUND_SERVICE_NOTIFICATION_ID,
            notification,
            serviceType,
        )
    }

    @SuppressLint("MissingPermission")
    private fun updateServiceNotification(status: DeviceConnectionStatus) {
        runCatching {
            NotificationManagerCompat.from(this).notify(
                NotificationChannels.FOREGROUND_SERVICE_NOTIFICATION_ID,
                notificationPoster.buildServiceNotification(status),
            )
        }
    }

    private fun registerNetworkCallback(conn: DeviceServiceConnection) {
        val cm = getSystemService(ConnectivityManager::class.java) ?: return
        connectivityManager = cm
        var sawInitialNetwork = false
        val callback = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) {
                if (!sawInitialNetwork) {
                    sawInitialNetwork = true
                    return
                }
                conn.reconnectNow()
            }
        }
        networkCallback = callback
        runCatching { cm.registerDefaultNetworkCallback(callback) }
    }

    private fun unregisterNetworkCallback() {
        val cm = connectivityManager
        val cb = networkCallback
        connectivityManager = null
        networkCallback = null
        if (cm != null && cb != null) {
            runCatching { cm.unregisterNetworkCallback(cb) }
        }
    }

    companion object {
        const val ACTION_START = "ai.purrcy.companion.service.START"
        const val ACTION_STOP = "ai.purrcy.companion.service.STOP"
        const val ACTION_RECONNECT = "ai.purrcy.companion.service.RECONNECT"

        private val _connectionStatus = MutableStateFlow(DeviceConnectionStatus.DISCONNECTED)
        val connectionStatus: StateFlow<DeviceConnectionStatus> = _connectionStatus.asStateFlow()

        /**
         * Starts [PurrcyDeviceService] when paired and Background Sync is enabled; otherwise
         * stops the service cleanly and updates [connectionStatus].
         */
        fun syncServiceState(context: Context) {
            val app = context.applicationContext as? PurrcyApplication ?: return
            val syncEnabled = app.companionPreferences.backgroundSyncEnabled
            val paired = app.authRepository.loadCredentials() != null

            if (syncEnabled && paired) {
                val intent = Intent(app, PurrcyDeviceService::class.java).apply {
                    action = ACTION_START
                }
                runCatching { ContextCompat.startForegroundService(app, intent) }
            } else {
                _connectionStatus.value = if (!syncEnabled) {
                    DeviceConnectionStatus.PAUSED
                } else {
                    DeviceConnectionStatus.DISCONNECTED
                }
                runCatching { app.stopService(Intent(app, PurrcyDeviceService::class.java)) }
            }
        }
    }
}
