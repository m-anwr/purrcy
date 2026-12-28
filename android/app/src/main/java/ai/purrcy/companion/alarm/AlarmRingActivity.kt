package ai.purrcy.companion.alarm

import ai.purrcy.companion.MainActivity
import ai.purrcy.companion.PurrcyApplication
import ai.purrcy.companion.notifications.ReminderActionClient
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.graphics.Color
import android.graphics.Typeface
import android.os.Build
import android.os.Bundle
import android.view.Gravity
import android.view.WindowManager
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch

/**
 * Full-screen wake UI launched over the lock screen when an Alarm Reminder or
 * `android_ring_alarm` Device Tool fires (ADR-0023).
 *
 * Intentionally avoids a one-tap Done button:
 * - "Reply to Purrcy" silences the active ring and opens the Timeline composer for natural check-in.
 * - "Snooze 5 min" silences the ring and snoozes the Reminder for 5 minutes.
 * - "Hold to stop (offline fallback)" requires a deliberate long-press.
 */
class AlarmRingActivity : AppCompatActivity() {

    private var reminderId: String? = null
    private val stopReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            finish()
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O_MR1) {
            setShowWhenLocked(true)
            setTurnScreenOn(true)
        }
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        val label = intent.getStringExtra(AlarmRingerService.EXTRA_LABEL)?.trim().orEmpty()
            .ifEmpty { "Purrcy Alarm" }
        reminderId = intent.getStringExtra(AlarmRingerService.EXTRA_REMINDER_ID)?.trim()
            ?.takeIf { it.isNotEmpty() }

        setContentView(buildContentView(label))

        ContextCompat.registerReceiver(
            this,
            stopReceiver,
            IntentFilter(AlarmRingerService.ACTION_RING_STOPPED),
            ContextCompat.RECEIVER_NOT_EXPORTED,
        )
    }

    override fun onDestroy() {
        runCatching { unregisterReceiver(stopReceiver) }
        super.onDestroy()
    }

    private fun buildContentView(label: String): LinearLayout {
        val dp = resources.displayMetrics.density
        val pad = (28 * dp).toInt()

        return LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setBackgroundColor(Color.parseColor("#111318"))
            setPadding(pad, pad, pad, pad)

            addView(
                TextView(context).apply {
                    text = "PURRCY ALARM"
                    textSize = 14f
                    setTextColor(Color.parseColor("#F59E0B"))
                    typeface = Typeface.DEFAULT_BOLD
                    gravity = Gravity.CENTER
                },
            )

            addView(
                TextView(context).apply {
                    text = label
                    textSize = 26f
                    setTextColor(Color.WHITE)
                    typeface = Typeface.DEFAULT_BOLD
                    gravity = Gravity.CENTER
                    setPadding(0, (16 * dp).toInt(), 0, (36 * dp).toInt())
                },
            )

            addView(
                Button(context).apply {
                    text = "Reply to Purrcy"
                    textSize = 18f
                    setAllCaps(false)
                    setOnClickListener {
                        AlarmRingerService.stop(context, reminderId)
                        val openIntent = Intent(context, MainActivity::class.java).apply {
                            flags = Intent.FLAG_ACTIVITY_NEW_TASK or
                                Intent.FLAG_ACTIVITY_SINGLE_TOP or
                                Intent.FLAG_ACTIVITY_CLEAR_TOP
                            if (reminderId != null) {
                                action = MainActivity.ACTION_OPEN_NOTIFICATION_REF
                                putExtra(MainActivity.EXTRA_DEEP_LINK_REF, reminderId)
                            }
                        }
                        startActivity(openIntent)
                        finish()
                    }
                },
                LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                ).apply {
                    bottomMargin = (14 * dp).toInt()
                },
            )

            if (reminderId != null) {
                addView(
                    Button(context).apply {
                        text = "Snooze 5 min"
                        textSize = 16f
                        setAllCaps(false)
                        setOnClickListener {
                            val id = reminderId
                            AlarmRingerService.stop(context, id)
                            if (id != null) {
                                val app = application as? PurrcyApplication
                                if (app != null) {
                                    CoroutineScope(Dispatchers.IO).launch {
                                        val client = ReminderActionClient(
                                            authRepository = app.authRepository,
                                            httpClient = app.httpClient,
                                        )
                                        runCatching { client.snoozeReminder(id, 5) }
                                    }
                                }
                            }
                            finish()
                        }
                    },
                    LinearLayout.LayoutParams(
                        LinearLayout.LayoutParams.MATCH_PARENT,
                        LinearLayout.LayoutParams.WRAP_CONTENT,
                    ).apply {
                        bottomMargin = (20 * dp).toInt()
                    },
                )
            }

            addView(
                Button(context).apply {
                    text = "Hold to silence"
                    textSize = 14f
                    setAllCaps(false)
                    setOnLongClickListener {
                        AlarmRingerService.stop(context, reminderId)
                        finish()
                        true
                    }
                },
                LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                ),
            )
        }
    }

    companion object {
        fun createIntent(context: Context, label: String, reminderId: String?): Intent {
            return Intent(context, AlarmRingActivity::class.java).apply {
                flags = Intent.FLAG_ACTIVITY_NEW_TASK or
                    Intent.FLAG_ACTIVITY_SINGLE_TOP or
                    Intent.FLAG_ACTIVITY_CLEAR_TOP
                putExtra(AlarmRingerService.EXTRA_LABEL, label)
                if (!reminderId.isNullOrBlank()) {
                    putExtra(AlarmRingerService.EXTRA_REMINDER_ID, reminderId)
                }
            }
        }
    }
}
