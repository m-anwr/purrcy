package ai.purrcy.companion.service

import ai.purrcy.companion.PurrcyApplication
import ai.purrcy.companion.alarm.AlarmRingerService
import ai.purrcy.companion.alarm.AlarmSyncCoordinator
import ai.purrcy.companion.alarm.AndroidLocalAlarmScheduler
import ai.purrcy.companion.notifications.NotificationChannels
import ai.purrcy.companion.notifications.PurrcyNotificationChannels
import ai.purrcy.companion.notifications.PurrcyNotificationPoster
import ai.purrcy.companion.overlay.FloatingBubbleController
import android.annotation.SuppressLint
import android.app.Service
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothDevice
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationManagerCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import androidx.core.content.IntentCompat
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
    private var floatingBubbleController: FloatingBubbleController? = null
    private var connection: DeviceServiceConnection? = null
    private var connectivityManager: ConnectivityManager? = null
    private var networkCallback: ConnectivityManager.NetworkCallback? = null
    private var bluetoothReceiver: BroadcastReceiver? = null

    override fun onCreate() {
        super.onCreate()
        activeInstance = this
        PurrcyNotificationChannels.ensureCreated(this)
        notificationPoster = PurrcyNotificationPoster(this)
        val app = application as PurrcyApplication
        floatingBubbleController = FloatingBubbleController(
            serviceContext = this,
            app = app,
            scope = serviceScope,
            onStateChanged = {
                updateServiceNotification(_connectionStatus.value)
            },
        )
        registerBluetoothReceiver(app)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val app = application as PurrcyApplication
        val syncEnabled = app.companionPreferences.backgroundSyncEnabled

        // Always promote to foreground promptly when started via startForegroundService,
        // preserving the current connection status if the service is already running.
        val currentStatus = if (syncEnabled) {
            connection?.status?.value ?: DeviceConnectionStatus.CONNECTING
        } else {
            DeviceConnectionStatus.PAUSED
        }
        promoteToForeground(currentStatus)

        if (!syncEnabled || app.authRepository.loadCredentials() == null) {
            _connectionStatus.value = stoppedStatus(paused = !syncEnabled)
            floatingBubbleController?.sync(serviceRunning = false, mainActivityForeground = isMainActivityForeground)
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
            return START_NOT_STICKY
        }

        ensureConnectionStarted(app)
        if (intent?.action == ACTION_SHOW_FLOATING_BUBBLE) {
            floatingBubbleController?.restoreFromNotification()
        }
        floatingBubbleController?.sync(
            serviceRunning = true,
            mainActivityForeground = isMainActivityForeground,
        )
        return START_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        if (activeInstance === this) {
            activeInstance = null
        }
        floatingBubbleController?.destroy()
        floatingBubbleController = null
        unregisterBluetoothReceiver()
        unregisterNetworkCallback()
        val app = application as? PurrcyApplication
        val paused = app?.companionPreferences?.backgroundSyncEnabled == false
        connection?.stop(paused = paused)
        connection = null
        _connectionStatus.value = stoppedStatus(paused = paused)
        serviceScope.cancel()
        super.onDestroy()
    }

    private fun ensureConnectionStarted(app: PurrcyApplication) {
        if (connection != null) return

        val alarmSyncCoordinator = AlarmSyncCoordinator(
            scheduler = AndroidLocalAlarmScheduler(this),
            loadTrackedIds = { app.companionPreferences.getSyncedAlarmIds() },
            saveTrackedIds = { ids -> app.companionPreferences.setSyncedAlarmIds(ids) },
        )

        val conn = DeviceServiceConnection(
            authRepository = app.authRepository,
            httpClient = app.httpClient,
            onNotification = { payload ->
                notificationPoster.post(payload)
                if (payload.isAlarmReminder) {
                    AlarmRingerService.start(
                        context = this,
                        label = payload.body,
                        reminderId = payload.ref,
                        durationSeconds = AlarmRingerService.DEFAULT_DURATION_SECONDS,
                    )
                }
                serviceScope.launch {
                    floatingBubbleController?.onNotificationReceived(payload.source)
                }
            },
            onDeviceToolCall = { call ->
                app.deviceToolExecutor.execute(call)
            },
            onAlarmSync = { alarms ->
                alarmSyncCoordinator.sync(alarms)
            },
            onAlarmStop = { reminderId ->
                AlarmRingerService.stop(this, reminderId)
            },
            onUnpaired = {
                serviceScope.launch {
                    stopForeground(STOP_FOREGROUND_REMOVE)
                    stopSelf()
                }
            },
        )
        connection = conn

        serviceScope.launch {
            conn.status.collect { status ->
                _connectionStatus.value = status
                updateServiceNotification(status)
                if (status == DeviceConnectionStatus.CONNECTED) {
                    serviceScope.launch {
                        runCatching { app.capturedNotificationUploader.flush() }
                    }
                    serviceScope.launch(Dispatchers.IO) {
                        runCatching { app.contextSignalCoordinator.flushPending() }
                    }
                }
            }
        }

        conn.start(serviceScope)
        registerNetworkCallback(conn)
    }

    private fun shouldShowBubbleRestoreAction(): Boolean {
        val app = application as? PurrcyApplication ?: return false
        val st = floatingBubbleController?.currentState ?: return false
        return app.companionPreferences.floatingBubbleEnabled && st.temporarilyDismissed
    }

    private fun promoteToForeground(status: DeviceConnectionStatus) {
        val notification = notificationPoster.buildServiceNotification(
            status = status,
            showBubbleRestoreAction = shouldShowBubbleRestoreAction(),
        )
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
                notificationPoster.buildServiceNotification(
                    status = status,
                    showBubbleRestoreAction = shouldShowBubbleRestoreAction(),
                ),
            )
        }
    }

    private fun registerNetworkCallback(conn: DeviceServiceConnection) {
        val cm = getSystemService(ConnectivityManager::class.java) ?: return
        connectivityManager = cm
        // Only ignore the immediate initial onAvailable callback if a network was already active
        // when registering; if started offline, the first network recovery should reconnect right away.
        var skipInitialAvailable = cm.activeNetwork != null
        val callback = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) {
                if (skipInitialAvailable) {
                    skipInitialAvailable = false
                    return
                }
                conn.reconnectNow()
            }
        }
        networkCallback = callback
        runCatching { cm.registerDefaultNetworkCallback(callback) }
    }

    private fun registerBluetoothReceiver(app: PurrcyApplication) {
        if (bluetoothReceiver != null) return
        val receiver = object : BroadcastReceiver() {
            @SuppressLint("MissingPermission")
            override fun onReceive(context: Context?, intent: Intent?) {
                val action = intent?.action ?: return
                if (action == BluetoothAdapter.ACTION_STATE_CHANGED) {
                    val state = intent.getIntExtra(
                        BluetoothAdapter.EXTRA_STATE,
                        BluetoothAdapter.ERROR,
                    )
                    if (state == BluetoothAdapter.STATE_OFF || state == BluetoothAdapter.STATE_TURNING_OFF) {
                        app.bluetoothConnectionTracker.clear()
                    }
                    return
                }
                if (action != BluetoothDevice.ACTION_ACL_CONNECTED &&
                    action != BluetoothDevice.ACTION_ACL_DISCONNECTED
                ) {
                    return
                }
                if (!app.hasBluetoothConnectPermission()) return
                val device = IntentCompat.getParcelableExtra(
                    intent,
                    BluetoothDevice.EXTRA_DEVICE,
                    BluetoothDevice::class.java,
                ) ?: return
                val address = runCatching { device.address }.getOrNull()
                val name = runCatching { device.name }.getOrNull()?.trim()?.takeIf { it.isNotEmpty() }
                    ?: address?.trim()?.takeIf { it.isNotEmpty() }
                    ?: return
                val connected = action == BluetoothDevice.ACTION_ACL_CONNECTED
                if (connected) {
                    app.bluetoothConnectionTracker.onConnected(address, name)
                } else {
                    app.bluetoothConnectionTracker.onDisconnected(address)
                }
                serviceScope.launch(Dispatchers.IO) {
                    runCatching {
                        app.contextSignalCoordinator.onBluetoothTransition(
                            deviceName = name,
                            connected = connected,
                        )
                    }
                }
            }
        }
        val filter = IntentFilter().apply {
            addAction(BluetoothDevice.ACTION_ACL_CONNECTED)
            addAction(BluetoothDevice.ACTION_ACL_DISCONNECTED)
            addAction(BluetoothAdapter.ACTION_STATE_CHANGED)
        }
        bluetoothReceiver = receiver
        runCatching {
            ContextCompat.registerReceiver(
                this,
                receiver,
                filter,
                ContextCompat.RECEIVER_EXPORTED,
            )
        }
    }

    private fun unregisterBluetoothReceiver() {
        val receiver = bluetoothReceiver ?: return
        bluetoothReceiver = null
        runCatching { unregisterReceiver(receiver) }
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
        const val ACTION_SYNC_FLOATING_BUBBLE = "ai.purrcy.companion.service.SYNC_FLOATING_BUBBLE"
        const val ACTION_SHOW_FLOATING_BUBBLE = "ai.purrcy.companion.service.SHOW_FLOATING_BUBBLE"

        @Volatile
        private var isMainActivityForeground: Boolean = false

        @Volatile
        private var activeInstance: PurrcyDeviceService? = null

        private val _connectionStatus = MutableStateFlow(DeviceConnectionStatus.DISCONNECTED)
        val connectionStatus: StateFlow<DeviceConnectionStatus> = _connectionStatus.asStateFlow()

        private fun stoppedStatus(paused: Boolean): DeviceConnectionStatus =
            if (paused) DeviceConnectionStatus.PAUSED else DeviceConnectionStatus.DISCONNECTED

        fun setMainActivityForeground(context: Context, inForeground: Boolean) {
            isMainActivityForeground = inForeground
            val running = activeInstance
            if (running != null) {
                running.serviceScope.launch {
                    running.floatingBubbleController?.sync(
                        serviceRunning = true,
                        mainActivityForeground = inForeground,
                    )
                }
            }
        }

        fun syncFloatingBubble(context: Context) {
            val running = activeInstance
            if (running != null) {
                running.serviceScope.launch {
                    running.floatingBubbleController?.sync(
                        serviceRunning = true,
                        mainActivityForeground = isMainActivityForeground,
                    )
                }
                return
            }
            val app = context.applicationContext as? PurrcyApplication ?: return
            if (!app.companionPreferences.floatingBubbleEnabled) return
            val syncEnabled = app.companionPreferences.backgroundSyncEnabled
            val paired = app.authRepository.loadCredentials() != null
            if (!syncEnabled || !paired) return
            val intent = Intent(app, PurrcyDeviceService::class.java).apply {
                action = ACTION_SYNC_FLOATING_BUBBLE
            }
            runCatching { ContextCompat.startForegroundService(app, intent) }
        }

        /**
         * Starts [PurrcyDeviceService] when paired and Background Sync is enabled; otherwise
         * stops the service cleanly and updates [connectionStatus].
         */
        fun syncServiceState(context: Context) {
            val app = context.applicationContext as? PurrcyApplication ?: return
            val syncEnabled = app.companionPreferences.backgroundSyncEnabled
            val paired = app.authRepository.loadCredentials() != null

            if (syncEnabled && paired) {
                if (_connectionStatus.value != DeviceConnectionStatus.CONNECTED) {
                    _connectionStatus.value = DeviceConnectionStatus.CONNECTING
                }
                val intent = Intent(app, PurrcyDeviceService::class.java).apply {
                    action = ACTION_START
                }
                runCatching { ContextCompat.startForegroundService(app, intent) }
            } else {
                _connectionStatus.value = stoppedStatus(paused = !syncEnabled)
                runCatching { app.stopService(Intent(app, PurrcyDeviceService::class.java)) }
            }
        }
    }
}
