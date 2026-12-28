package ai.purrcy.companion.alarm

import ai.purrcy.companion.PurrcyApplication
import ai.purrcy.companion.R
import ai.purrcy.companion.notifications.NotificationChannels
import ai.purrcy.companion.notifications.PurrcyNotificationChannels
import ai.purrcy.companion.settings.CompanionPreferences
import android.app.Notification
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.AudioAttributes
import android.media.MediaPlayer
import android.media.RingtoneManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat

/**
 * Foreground service that plays looping Purrcy alarm audio (`meow.ogg` or system alarm tone)
 * on Android's `USAGE_ALARM` audio stream (bypassing vibrate and DND) and launches the
 * full-screen [AlarmRingActivity] wake UI.
 */
class AlarmRingerService : Service() {

    private var mediaPlayer: MediaPlayer? = null
    private var vibrator: Vibrator? = null
    private var wakeLock: PowerManager.WakeLock? = null
    private val handler = Handler(Looper.getMainLooper())
    private var autoStopRunnable: Runnable? = null

    @Volatile
    private var activeReminderId: String? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> {
                val targetId = intent.getStringExtra(EXTRA_REMINDER_ID)
                if (targetId == null || targetId == activeReminderId) {
                    stopRingingAndFinish()
                }
                return START_NOT_STICKY
            }
            ACTION_START -> {
                val label = intent.getStringExtra(EXTRA_LABEL)?.trim().orEmpty()
                    .ifEmpty { "Purrcy Alarm" }
                val reminderId = intent.getStringExtra(EXTRA_REMINDER_ID)?.trim()
                    ?.takeIf { it.isNotEmpty() }
                val durationSeconds = intent.getIntExtra(
                    EXTRA_DURATION_SECONDS,
                    DEFAULT_DURATION_SECONDS,
                ).coerceIn(MIN_DURATION_SECONDS, MAX_DURATION_SECONDS)
                val soundOverride = intent.getStringExtra(EXTRA_SOUND)?.trim()
                    ?.takeIf { it.isNotEmpty() }

                activeReminderId = reminderId
                PurrcyNotificationChannels.ensureCreated(this)
                promoteToForeground(label, reminderId)
                startAudioAndVibration(soundOverride)
                scheduleAutoStop(durationSeconds)
                launchFullScreenUi(label, reminderId)
                return START_NOT_STICKY
            }
            else -> {
                stopRingingAndFinish()
                return START_NOT_STICKY
            }
        }
    }

    override fun onDestroy() {
        releaseResources()
        super.onDestroy()
    }

    private fun promoteToForeground(label: String, reminderId: String?) {
        val fullScreenIntent = AlarmRingActivity.createIntent(
            context = this,
            label = label,
            reminderId = reminderId,
        )
        val fullScreenPendingIntent = PendingIntent.getActivity(
            this,
            ALARM_NOTIFICATION_ID,
            fullScreenIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        val notification: Notification = NotificationCompat.Builder(
            this,
            NotificationChannels.CHANNEL_REMINDERS,
        )
            .setSmallIcon(R.drawable.ic_stat_purrcy)
            .setContentTitle("Purrcy Alarm")
            .setContentText(label)
            .setPriority(NotificationCompat.PRIORITY_MAX)
            .setCategory(NotificationCompat.CATEGORY_ALARM)
            .setOngoing(true)
            .setSilent(true)
            .setFullScreenIntent(fullScreenPendingIntent, true)
            .setContentIntent(fullScreenPendingIntent)
            .build()

        val serviceType = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK
        } else {
            0
        }
        ServiceCompat.startForeground(this, ALARM_NOTIFICATION_ID, notification, serviceType)
    }

    private fun launchFullScreenUi(label: String, reminderId: String?) {
        runCatching {
            startActivity(
                AlarmRingActivity.createIntent(
                    context = this,
                    label = label,
                    reminderId = reminderId,
                ),
            )
        }
    }

    private fun startAudioAndVibration(soundOverride: String?) {
        releaseResources()

        val pm = getSystemService(PowerManager::class.java)
        wakeLock = pm?.newWakeLock(
            PowerManager.PARTIAL_WAKE_LOCK,
            "purrcy:AlarmRingerWakeLock",
        )?.apply {
            acquire(5 * 60 * 1000L)
        }

        val app = application as? PurrcyApplication
        val mode = soundOverride ?: app?.companionPreferences?.alarmSoundMode
            ?: CompanionPreferences.ALARM_SOUND_MEOW

        val attrs = AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_ALARM)
            .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
            .build()

        mediaPlayer = runCatching {
            MediaPlayer().apply {
                setAudioAttributes(attrs)
                if (mode == CompanionPreferences.ALARM_SOUND_SYSTEM) {
                    val uri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_ALARM)
                        ?: RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION)
                    setDataSource(this@AlarmRingerService, uri)
                } else {
                    assets.openFd("web/sounds/meow.ogg").use { afd ->
                        setDataSource(afd.fileDescriptor, afd.startOffset, afd.length)
                    }
                }
                isLooping = true
                prepare()
                start()
            }
        }.getOrNull()

        vibrator = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            getSystemService(VibratorManager::class.java)?.defaultVibrator
        } else {
            @Suppress("DEPRECATION")
            getSystemService(Vibrator::class.java)
        }
        runCatching {
            val pattern = longArrayOf(0L, 500L, 400L, 500L, 700L)
            vibrator?.vibrate(VibrationEffect.createWaveform(pattern, 0))
        }
    }

    private fun scheduleAutoStop(durationSeconds: Int) {
        autoStopRunnable?.let { handler.removeCallbacks(it) }
        val runnable = Runnable { stopRingingAndFinish() }
        autoStopRunnable = runnable
        handler.postDelayed(runnable, durationSeconds * 1000L)
    }

    private fun stopRingingAndFinish() {
        releaseResources()
        activeReminderId = null
        sendBroadcast(Intent(ACTION_RING_STOPPED).setPackage(packageName))
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    private fun releaseResources() {
        autoStopRunnable?.let { handler.removeCallbacks(it) }
        autoStopRunnable = null
        runCatching {
            mediaPlayer?.stop()
            mediaPlayer?.release()
        }
        mediaPlayer = null
        runCatching { vibrator?.cancel() }
        vibrator = null
        runCatching {
            if (wakeLock?.isHeld == true) {
                wakeLock?.release()
            }
        }
        wakeLock = null
    }

    companion object {
        const val ACTION_START = "ai.purrcy.companion.action.ALARM_START"
        const val ACTION_STOP = "ai.purrcy.companion.action.ALARM_STOP"
        const val ACTION_RING_STOPPED = "ai.purrcy.companion.action.ALARM_RING_STOPPED"
        const val EXTRA_LABEL = "alarm_label"
        const val EXTRA_REMINDER_ID = "alarm_reminder_id"
        const val EXTRA_DURATION_SECONDS = "alarm_duration_seconds"
        const val EXTRA_SOUND = "alarm_sound"
        const val DEFAULT_DURATION_SECONDS = 60
        const val MIN_DURATION_SECONDS = 5
        const val MAX_DURATION_SECONDS = 300
        private const val ALARM_NOTIFICATION_ID = 9001

        fun start(
            context: Context,
            label: String?,
            reminderId: String?,
            durationSeconds: Int = DEFAULT_DURATION_SECONDS,
            soundOverride: String? = null,
        ) {
            val intent = Intent(context, AlarmRingerService::class.java).apply {
                action = ACTION_START
                if (!label.isNullOrBlank()) putExtra(EXTRA_LABEL, label)
                if (!reminderId.isNullOrBlank()) putExtra(EXTRA_REMINDER_ID, reminderId)
                putExtra(EXTRA_DURATION_SECONDS, durationSeconds)
                if (!soundOverride.isNullOrBlank()) putExtra(EXTRA_SOUND, soundOverride)
            }
            ContextCompat.startForegroundService(context, intent)
        }

        fun stop(context: Context, reminderId: String? = null) {
            val intent = Intent(context, AlarmRingerService::class.java).apply {
                action = ACTION_STOP
                if (!reminderId.isNullOrBlank()) putExtra(EXTRA_REMINDER_ID, reminderId)
            }
            runCatching { context.startService(intent) }
        }
    }
}
