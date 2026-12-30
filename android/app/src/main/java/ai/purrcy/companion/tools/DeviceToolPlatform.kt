package ai.purrcy.companion.tools

import ai.purrcy.companion.alarm.AlarmRingerService
import ai.purrcy.companion.context.BluetoothConnectionTracker
import ai.purrcy.companion.notifications.PurrcyNotificationListenerService
import android.Manifest
import android.app.NotificationManager
import android.bluetooth.BluetoothManager
import android.content.ContentUris
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.location.Location
import android.location.LocationManager
import android.media.AudioDeviceInfo
import android.media.AudioManager
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.Uri
import android.os.BatteryManager
import android.os.Build
import android.provider.AlarmClock
import android.provider.CallLog
import android.provider.CalendarContract
import android.provider.ContactsContract
import android.provider.Telephony
import android.telephony.SmsManager
import androidx.core.content.ContextCompat
import java.util.TimeZone

enum class DndMode(val wireValue: String, val interruptionFilter: Int) {
    OFF("off", NotificationManager.INTERRUPTION_FILTER_ALL),
    PRIORITY("priority", NotificationManager.INTERRUPTION_FILTER_PRIORITY),
    ALARMS("alarms", NotificationManager.INTERRUPTION_FILTER_ALARMS),
    NONE("none", NotificationManager.INTERRUPTION_FILTER_NONE);

    companion object {
        fun fromWire(value: String): DndMode? =
            entries.firstOrNull { it.wireValue.equals(value.trim(), ignoreCase = true) }

        fun fromInterruptionFilter(filter: Int?): String =
            entries.firstOrNull { it.interruptionFilter == filter }?.wireValue ?: "unknown"
    }
}

data class DeviceStatusSnapshot(
    val batteryPercent: Int?,
    val charging: Boolean,
    val networkConnected: Boolean,
    val networkTransport: String,
    val networkMetered: Boolean,
    val ringerMode: String,
    val dndMode: String,
    val dndPolicyAccessGranted: Boolean,
    val bluetoothEnabled: Boolean? = null,
    val bluetoothPermissionGranted: Boolean = false,
    val bluetoothConnectedDevices: List<String> = emptyList(),
)

data class CalendarEventItem(
    val eventId: Long,
    val calendarId: Long,
    val startMs: Long,
    val endMs: Long,
    val allDay: Boolean,
    val isExternal: Boolean,
    val title: String? = null,
    val description: String? = null,
    val location: String? = null,
    val organizer: String? = null,
)

data class CalendarEventMutationResult(
    val eventId: Long,
    val calendarId: Long? = null,
)

data class ContactItem(
    val contactId: Long,
    val displayName: String,
    val phones: List<String> = emptyList(),
    val emails: List<String> = emptyList(),
    val starred: Boolean = false,
)

data class SmsMessageItem(
    val messageId: Long,
    val address: String,
    val body: String,
    val dateMs: Long,
    val direction: String,
)

data class CallLogItem(
    val callId: Long,
    val number: String,
    val cachedName: String?,
    val callType: String,
    val dateMs: Long,
    val durationSeconds: Long,
)

data class LocationFix(
    val latitude: Double,
    val longitude: Double,
    val accuracyMeters: Float,
    val timestampMs: Long,
)

/**
 * Narrow platform boundary separating pure-Kotlin Device Tool validation/dispatch
 * from Android system services and intents.
 */
interface DeviceToolPlatform {
    fun getDeviceStatus(): DeviceStatusSnapshot
    fun dismissNotification(notificationKey: String): Result<Unit>
    fun openUrl(url: String): Result<Unit>
    fun shareText(text: String, title: String?): Result<Unit>
    fun setAlarm(hour: Int, minute: Int, message: String?, skipUi: Boolean): Result<Unit>
    fun setTimer(lengthSeconds: Int, message: String?, skipUi: Boolean): Result<Unit>
    fun setDnd(mode: DndMode): Result<Unit>
    fun replyNotification(
        notificationKey: String,
        expectedPackageName: String,
        replyText: String,
    ): Result<Unit>
    fun ringAlarm(
        label: String?,
        durationSeconds: Int,
        sound: String?,
        reminderId: String?,
    ): Result<Unit>
    fun stopAlarm(reminderId: String?): Result<Unit>
    fun readCalendar(
        startMs: Long,
        endMs: Long,
        freeBusyOnly: Boolean,
        limit: Int,
    ): Result<List<CalendarEventItem>> =
        Result.failure(UnsupportedOperationException("Calendar read not supported."))
    fun createCalendarEvent(
        title: String,
        startMs: Long,
        endMs: Long,
        description: String?,
        location: String?,
        allDay: Boolean,
        calendarId: Long?,
    ): Result<CalendarEventMutationResult> =
        Result.failure(UnsupportedOperationException("Calendar write not supported."))
    fun updateCalendarEvent(
        eventId: Long,
        title: String?,
        startMs: Long?,
        endMs: Long?,
        description: String?,
        location: String?,
        allDay: Boolean?,
    ): Result<CalendarEventMutationResult> =
        Result.failure(UnsupportedOperationException("Calendar update not supported."))
    fun readContacts(query: String, limit: Int): Result<List<ContactItem>> =
        Result.failure(UnsupportedOperationException("Contacts read not supported."))
    fun readSms(sender: String?, query: String?, limit: Int): Result<List<SmsMessageItem>> =
        Result.failure(UnsupportedOperationException("SMS read not supported."))
    fun sendSms(phoneNumber: String, message: String): Result<Unit> =
        Result.failure(UnsupportedOperationException("SMS send not supported."))
    fun readCallLog(missedOnly: Boolean, limit: Int): Result<List<CallLogItem>> =
        Result.failure(UnsupportedOperationException("Call log read not supported."))
    fun callPhone(phoneNumber: String): Result<Unit> =
        Result.failure(UnsupportedOperationException("Phone call not supported."))
    fun getLocation(): Result<LocationFix> =
        Result.failure(UnsupportedOperationException("Location fix not supported."))
}

class AndroidDeviceToolPlatform(
    context: Context,
    private val getNotificationAllowlist: () -> Set<String> = { emptySet() },
    private val bluetoothTracker: BluetoothConnectionTracker? = null,
) : DeviceToolPlatform {
    private val appContext = context.applicationContext

    override fun getDeviceStatus(): DeviceStatusSnapshot {
        val batteryManager = appContext.getSystemService(BatteryManager::class.java)
        val stickyBattery = appContext.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        val capacityProp = batteryManager?.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)
            ?.takeIf { it in 0..100 }
        val stickyPercent = stickyBattery?.let { intent ->
            val level = intent.getIntExtra(BatteryManager.EXTRA_LEVEL, -1)
            val scale = intent.getIntExtra(BatteryManager.EXTRA_SCALE, -1)
            if (level >= 0 && scale > 0) ((level * 100) / scale).coerceIn(0, 100) else null
        }
        val batteryPercent = capacityProp ?: stickyPercent
        val batteryStatus = stickyBattery?.getIntExtra(BatteryManager.EXTRA_STATUS, -1) ?: -1
        val charging = batteryManager?.isCharging == true ||
            batteryStatus == BatteryManager.BATTERY_STATUS_CHARGING ||
            batteryStatus == BatteryManager.BATTERY_STATUS_FULL

        val cm = appContext.getSystemService(ConnectivityManager::class.java)
        val activeNetwork = cm?.activeNetwork
        val caps = activeNetwork?.let { cm.getNetworkCapabilities(it) }
        val networkConnected = caps != null &&
            caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
        val networkTransport = when {
            caps == null -> "none"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) -> "wifi"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) -> "cellular"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) -> "ethernet"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN) -> "vpn"
            else -> "other"
        }
        val networkMetered = cm?.isActiveNetworkMetered ?: false

        val audioManager = appContext.getSystemService(AudioManager::class.java)
        val ringerMode = when (audioManager?.ringerMode) {
            AudioManager.RINGER_MODE_NORMAL -> "normal"
            AudioManager.RINGER_MODE_VIBRATE -> "vibrate"
            AudioManager.RINGER_MODE_SILENT -> "silent"
            else -> "unknown"
        }

        val nm = appContext.getSystemService(NotificationManager::class.java)
        val dndMode = DndMode.fromInterruptionFilter(nm?.currentInterruptionFilter)
        val dndPolicyAccessGranted = nm?.isNotificationPolicyAccessGranted ?: false

        val bluetoothPermissionGranted = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            ContextCompat.checkSelfPermission(
                appContext,
                Manifest.permission.BLUETOOTH_CONNECT,
            ) == PackageManager.PERMISSION_GRANTED
        } else {
            true
        }
        val bluetoothManager = appContext.getSystemService(BluetoothManager::class.java)
        val bluetoothEnabled = runCatching { bluetoothManager?.adapter?.isEnabled }.getOrNull()
        val bluetoothConnectedDevices = if (bluetoothPermissionGranted && bluetoothEnabled == true) {
            val audioBluetoothNames = readConnectedBluetoothAudioNames(audioManager)
            bluetoothTracker?.connectedDeviceNames(audioBluetoothNames)
                ?: audioBluetoothNames.distinctBy { it.lowercase() }.sortedBy { it.lowercase() }
        } else {
            emptyList()
        }

        return DeviceStatusSnapshot(
            batteryPercent = batteryPercent,
            charging = charging,
            networkConnected = networkConnected,
            networkTransport = networkTransport,
            networkMetered = networkMetered,
            ringerMode = ringerMode,
            dndMode = dndMode,
            dndPolicyAccessGranted = dndPolicyAccessGranted,
            bluetoothEnabled = bluetoothEnabled,
            bluetoothPermissionGranted = bluetoothPermissionGranted,
            bluetoothConnectedDevices = bluetoothConnectedDevices,
        )
    }

    private fun readConnectedBluetoothAudioNames(audioManager: AudioManager?): List<String> {
        val outputs = runCatching {
            audioManager?.getDevices(AudioManager.GET_DEVICES_OUTPUTS)
        }.getOrNull() ?: return emptyList()
        return outputs.mapNotNull { info ->
            val isBluetooth = info.type == AudioDeviceInfo.TYPE_BLUETOOTH_A2DP ||
                info.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO ||
                info.type == AudioDeviceInfo.TYPE_HEARING_AID ||
                (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S && (
                    info.type == AudioDeviceInfo.TYPE_BLE_HEADSET ||
                        info.type == AudioDeviceInfo.TYPE_BLE_SPEAKER
                    ))
            if (!isBluetooth) return@mapNotNull null
            info.productName?.toString()?.trim()?.takeIf { it.isNotEmpty() }
        }
    }

    override fun dismissNotification(notificationKey: String): Result<Unit> =
        PurrcyNotificationListenerService.cancelNotificationByKey(notificationKey)

    override fun openUrl(url: String): Result<Unit> = runCatching {
        val intent = Intent(Intent.ACTION_VIEW, Uri.parse(url)).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        appContext.startActivity(intent)
    }

    override fun shareText(text: String, title: String?): Result<Unit> = runCatching {
        val sendIntent = Intent(Intent.ACTION_SEND).apply {
            type = "text/plain"
            putExtra(Intent.EXTRA_TEXT, text)
            if (!title.isNullOrBlank()) {
                putExtra(Intent.EXTRA_SUBJECT, title)
            }
        }
        val chooser = Intent.createChooser(sendIntent, title?.takeIf { it.isNotBlank() }).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        appContext.startActivity(chooser)
    }

    override fun setAlarm(
        hour: Int,
        minute: Int,
        message: String?,
        skipUi: Boolean,
    ): Result<Unit> = runCatching {
        val intent = Intent(AlarmClock.ACTION_SET_ALARM).apply {
            putExtra(AlarmClock.EXTRA_HOUR, hour)
            putExtra(AlarmClock.EXTRA_MINUTES, minute)
            putExtra(AlarmClock.EXTRA_SKIP_UI, skipUi)
            if (!message.isNullOrBlank()) {
                putExtra(AlarmClock.EXTRA_MESSAGE, message)
            }
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        appContext.startActivity(intent)
    }

    override fun setTimer(
        lengthSeconds: Int,
        message: String?,
        skipUi: Boolean,
    ): Result<Unit> = runCatching {
        val intent = Intent(AlarmClock.ACTION_SET_TIMER).apply {
            putExtra(AlarmClock.EXTRA_LENGTH, lengthSeconds)
            putExtra(AlarmClock.EXTRA_SKIP_UI, skipUi)
            if (!message.isNullOrBlank()) {
                putExtra(AlarmClock.EXTRA_MESSAGE, message)
            }
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        appContext.startActivity(intent)
    }

    override fun setDnd(mode: DndMode): Result<Unit> {
        val nm = appContext.getSystemService(NotificationManager::class.java)
            ?: return Result.failure(IllegalStateException("NotificationManager unavailable."))
        if (!nm.isNotificationPolicyAccessGranted) {
            return Result.failure(
                IllegalStateException(
                    "Do Not Disturb access is not granted for Purrcy on this Android device.",
                ),
            )
        }
        return runCatching { nm.setInterruptionFilter(mode.interruptionFilter) }
    }

    override fun replyNotification(
        notificationKey: String,
        expectedPackageName: String,
        replyText: String,
    ): Result<Unit> {
        val allowlist = getNotificationAllowlist()
        if (expectedPackageName !in allowlist) {
            return Result.failure(
                IllegalStateException(
                    "package_not_allowlisted: Package '$expectedPackageName' is not in the Android notification allowlist.",
                ),
            )
        }
        return PurrcyNotificationListenerService.replyToNotification(
            context = appContext,
            notificationKey = notificationKey,
            expectedPackageName = expectedPackageName,
            replyText = replyText,
        )
    }

    override fun ringAlarm(
        label: String?,
        durationSeconds: Int,
        sound: String?,
        reminderId: String?,
    ): Result<Unit> = runCatching {
        AlarmRingerService.start(
            context = appContext,
            label = label,
            reminderId = reminderId,
            durationSeconds = durationSeconds,
            soundOverride = sound,
        )
    }

    override fun stopAlarm(reminderId: String?): Result<Unit> = runCatching {
        AlarmRingerService.stop(context = appContext, reminderId = reminderId)
    }

    override fun readCalendar(
        startMs: Long,
        endMs: Long,
        freeBusyOnly: Boolean,
        limit: Int,
    ): Result<List<CalendarEventItem>> {
        if (ContextCompat.checkSelfPermission(appContext, Manifest.permission.READ_CALENDAR)
            != PackageManager.PERMISSION_GRANTED
        ) {
            return Result.failure(
                SecurityException("permission_denied: READ_CALENDAR is not granted on this Android device."),
            )
        }
        return runCatching {
            val resolver = appContext.contentResolver
            val builder = CalendarContract.Instances.CONTENT_URI.buildUpon()
            ContentUris.appendId(builder, startMs)
            ContentUris.appendId(builder, endMs)
            val projection = arrayOf(
                CalendarContract.Instances.EVENT_ID,
                CalendarContract.Instances.CALENDAR_ID,
                CalendarContract.Instances.BEGIN,
                CalendarContract.Instances.END,
                CalendarContract.Instances.ALL_DAY,
                CalendarContract.Instances.TITLE,
                CalendarContract.Instances.DESCRIPTION,
                CalendarContract.Instances.EVENT_LOCATION,
                CalendarContract.Instances.ORGANIZER,
                CalendarContract.Instances.OWNER_ACCOUNT,
            )
            val results = mutableListOf<CalendarEventItem>()
            resolver.query(
                builder.build(),
                projection,
                null,
                null,
                "${CalendarContract.Instances.BEGIN} ASC",
            )?.use { cursor ->
                while (cursor.moveToNext() && results.size < limit) {
                    val eventId = cursor.getLong(0)
                    val calendarId = cursor.getLong(1)
                    val begin = cursor.getLong(2)
                    val end = cursor.getLong(3)
                    val allDay = cursor.getInt(4) != 0
                    val title = cursor.getString(5)
                    val description = cursor.getString(6)
                    val location = cursor.getString(7)
                    val organizer = cursor.getString(8)?.trim().orEmpty()
                    val ownerAccount = cursor.getString(9)?.trim().orEmpty()
                    val isExternal = organizer.isNotEmpty() &&
                        ownerAccount.isNotEmpty() &&
                        !organizer.equals(ownerAccount, ignoreCase = true)
                    results.add(
                        if (freeBusyOnly) {
                            CalendarEventItem(
                                eventId = eventId,
                                calendarId = calendarId,
                                startMs = begin,
                                endMs = end,
                                allDay = allDay,
                                isExternal = isExternal,
                            )
                        } else {
                            CalendarEventItem(
                                eventId = eventId,
                                calendarId = calendarId,
                                startMs = begin,
                                endMs = end,
                                allDay = allDay,
                                isExternal = isExternal,
                                title = title,
                                description = description,
                                location = location,
                                organizer = organizer.takeIf { it.isNotEmpty() },
                            )
                        },
                    )
                }
            }
            results
        }
    }

    override fun createCalendarEvent(
        title: String,
        startMs: Long,
        endMs: Long,
        description: String?,
        location: String?,
        allDay: Boolean,
        calendarId: Long?,
    ): Result<CalendarEventMutationResult> {
        if (ContextCompat.checkSelfPermission(appContext, Manifest.permission.WRITE_CALENDAR)
            != PackageManager.PERMISSION_GRANTED
        ) {
            return Result.failure(
                SecurityException("permission_denied: WRITE_CALENDAR is not granted on this Android device."),
            )
        }
        return runCatching {
            val resolver = appContext.contentResolver
            val resolvedCalendarId = calendarId ?: findPrimaryCalendarId()
                ?: throw IllegalStateException("No writable calendar found on this Android device.")
            val values = ContentValues().apply {
                put(CalendarContract.Events.CALENDAR_ID, resolvedCalendarId)
                put(CalendarContract.Events.TITLE, title)
                put(CalendarContract.Events.DTSTART, startMs)
                put(CalendarContract.Events.DTEND, endMs)
                put(CalendarContract.Events.EVENT_TIMEZONE, TimeZone.getDefault().id)
                put(CalendarContract.Events.ALL_DAY, if (allDay) 1 else 0)
                if (description != null) put(CalendarContract.Events.DESCRIPTION, description)
                if (location != null) put(CalendarContract.Events.EVENT_LOCATION, location)
            }
            val uri = resolver.insert(CalendarContract.Events.CONTENT_URI, values)
                ?: throw IllegalStateException("Failed to insert calendar event.")
            val newId = ContentUris.parseId(uri)
            CalendarEventMutationResult(eventId = newId, calendarId = resolvedCalendarId)
        }
    }

    override fun updateCalendarEvent(
        eventId: Long,
        title: String?,
        startMs: Long?,
        endMs: Long?,
        description: String?,
        location: String?,
        allDay: Boolean?,
    ): Result<CalendarEventMutationResult> {
        if (ContextCompat.checkSelfPermission(appContext, Manifest.permission.WRITE_CALENDAR)
            != PackageManager.PERMISSION_GRANTED
        ) {
            return Result.failure(
                SecurityException("permission_denied: WRITE_CALENDAR is not granted on this Android device."),
            )
        }
        return runCatching {
            val values = ContentValues().apply {
                if (title != null) put(CalendarContract.Events.TITLE, title)
                if (startMs != null) put(CalendarContract.Events.DTSTART, startMs)
                if (endMs != null) put(CalendarContract.Events.DTEND, endMs)
                if (description != null) put(CalendarContract.Events.DESCRIPTION, description)
                if (location != null) put(CalendarContract.Events.EVENT_LOCATION, location)
                if (allDay != null) put(CalendarContract.Events.ALL_DAY, if (allDay) 1 else 0)
            }
            val uri = ContentUris.withAppendedId(CalendarContract.Events.CONTENT_URI, eventId)
            val updated = appContext.contentResolver.update(uri, values, null, null)
            if (updated <= 0) {
                throw IllegalStateException("Calendar event $eventId not found or not updated.")
            }
            CalendarEventMutationResult(eventId = eventId)
        }
    }

    private fun findPrimaryCalendarId(): Long? {
        val projection = arrayOf(
            CalendarContract.Calendars._ID,
            CalendarContract.Calendars.IS_PRIMARY,
        )
        val selection = "${CalendarContract.Calendars.CALENDAR_ACCESS_LEVEL} >= ?"
        val selectionArgs = arrayOf(CalendarContract.Calendars.CAL_ACCESS_CONTRIBUTOR.toString())
        var fallbackId: Long? = null
        appContext.contentResolver.query(
            CalendarContract.Calendars.CONTENT_URI,
            projection,
            selection,
            selectionArgs,
            null,
        )?.use { cursor ->
            while (cursor.moveToNext()) {
                val id = cursor.getLong(0)
                val isPrimary = cursor.getInt(1) != 0
                if (isPrimary) return id
                if (fallbackId == null) fallbackId = id
            }
        }
        return fallbackId
    }

    override fun readContacts(query: String, limit: Int): Result<List<ContactItem>> {
        if (ContextCompat.checkSelfPermission(appContext, Manifest.permission.READ_CONTACTS)
            != PackageManager.PERMISSION_GRANTED
        ) {
            return Result.failure(
                SecurityException("permission_denied: READ_CONTACTS is not granted on this Android device."),
            )
        }
        return runCatching {
            val resolver = appContext.contentResolver
            val needle = query.trim().lowercase()
            val results = mutableListOf<ContactItem>()
            val projection = arrayOf(
                ContactsContract.Contacts._ID,
                ContactsContract.Contacts.DISPLAY_NAME_PRIMARY,
                ContactsContract.Contacts.STARRED,
            )
            resolver.query(
                ContactsContract.Contacts.CONTENT_URI,
                projection,
                null,
                null,
                "${ContactsContract.Contacts.STARRED} DESC, ${ContactsContract.Contacts.DISPLAY_NAME_PRIMARY} ASC",
            )?.use { cursor ->
                while (cursor.moveToNext() && results.size < limit) {
                    val contactId = cursor.getLong(0)
                    val displayName = cursor.getString(1)?.trim().orEmpty()
                    val starred = cursor.getInt(2) != 0
                    val phones = queryContactPhones(contactId)
                    val emails = queryContactEmails(contactId)
                    val matches = displayName.lowercase().contains(needle) ||
                        phones.any { it.lowercase().contains(needle) } ||
                        emails.any { it.lowercase().contains(needle) }
                    if (matches) {
                        results.add(
                            ContactItem(
                                contactId = contactId,
                                displayName = displayName,
                                phones = phones,
                                emails = emails,
                                starred = starred,
                            ),
                        )
                    }
                }
            }
            results
        }
    }

    private fun queryContactPhones(contactId: Long): List<String> {
        val phones = mutableListOf<String>()
        appContext.contentResolver.query(
            ContactsContract.CommonDataKinds.Phone.CONTENT_URI,
            arrayOf(ContactsContract.CommonDataKinds.Phone.NUMBER),
            "${ContactsContract.CommonDataKinds.Phone.CONTACT_ID} = ?",
            arrayOf(contactId.toString()),
            null,
        )?.use { c ->
            while (c.moveToNext()) {
                val num = c.getString(0)?.trim()
                if (!num.isNullOrEmpty() && num !in phones) phones.add(num)
            }
        }
        return phones
    }

    private fun queryContactEmails(contactId: Long): List<String> {
        val emails = mutableListOf<String>()
        appContext.contentResolver.query(
            ContactsContract.CommonDataKinds.Email.CONTENT_URI,
            arrayOf(ContactsContract.CommonDataKinds.Email.ADDRESS),
            "${ContactsContract.CommonDataKinds.Email.CONTACT_ID} = ?",
            arrayOf(contactId.toString()),
            null,
        )?.use { c ->
            while (c.moveToNext()) {
                val addr = c.getString(0)?.trim()
                if (!addr.isNullOrEmpty() && addr !in emails) emails.add(addr)
            }
        }
        return emails
    }

    override fun readSms(
        sender: String?,
        query: String?,
        limit: Int,
    ): Result<List<SmsMessageItem>> {
        if (ContextCompat.checkSelfPermission(appContext, Manifest.permission.READ_SMS)
            != PackageManager.PERMISSION_GRANTED
        ) {
            return Result.failure(
                SecurityException("permission_denied: READ_SMS is not granted on this Android device."),
            )
        }
        return runCatching {
            val senderNeedle = sender?.trim()?.lowercase()?.takeIf { it.isNotEmpty() }
            val queryNeedle = query?.trim()?.lowercase()?.takeIf { it.isNotEmpty() }
            val projection = arrayOf(
                Telephony.Sms._ID,
                Telephony.Sms.ADDRESS,
                Telephony.Sms.BODY,
                Telephony.Sms.DATE,
                Telephony.Sms.TYPE,
            )
            val results = mutableListOf<SmsMessageItem>()
            appContext.contentResolver.query(
                Telephony.Sms.CONTENT_URI,
                projection,
                null,
                null,
                "${Telephony.Sms.DATE} DESC",
            )?.use { cursor ->
                while (cursor.moveToNext() && results.size < limit) {
                    val id = cursor.getLong(0)
                    val addr = cursor.getString(1)?.trim().orEmpty()
                    val body = cursor.getString(2).orEmpty()
                    val dateMs = cursor.getLong(3)
                    val type = cursor.getInt(4)
                    if (senderNeedle != null && !addr.lowercase().contains(senderNeedle)) continue
                    if (queryNeedle != null && !body.lowercase().contains(queryNeedle)) continue
                    val direction = when (type) {
                        Telephony.Sms.MESSAGE_TYPE_INBOX -> "incoming"
                        Telephony.Sms.MESSAGE_TYPE_SENT -> "outgoing"
                        else -> "other"
                    }
                    results.add(
                        SmsMessageItem(
                            messageId = id,
                            address = addr,
                            body = body,
                            dateMs = dateMs,
                            direction = direction,
                        ),
                    )
                }
            }
            results
        }
    }

    override fun sendSms(phoneNumber: String, message: String): Result<Unit> {
        if (ContextCompat.checkSelfPermission(appContext, Manifest.permission.SEND_SMS)
            != PackageManager.PERMISSION_GRANTED
        ) {
            return Result.failure(
                SecurityException("permission_denied: SEND_SMS is not granted on this Android device."),
            )
        }
        return runCatching {
            val smsManager = appContext.getSystemService(SmsManager::class.java)
                ?: throw IllegalStateException("SmsManager unavailable on this Android device.")
            val parts = smsManager.divideMessage(message)
            if (parts.size > 1) {
                smsManager.sendMultipartTextMessage(phoneNumber, null, parts, null, null)
            } else {
                smsManager.sendTextMessage(phoneNumber, null, message, null, null)
            }
        }
    }

    override fun readCallLog(missedOnly: Boolean, limit: Int): Result<List<CallLogItem>> {
        if (ContextCompat.checkSelfPermission(appContext, Manifest.permission.READ_CALL_LOG)
            != PackageManager.PERMISSION_GRANTED
        ) {
            return Result.failure(
                SecurityException("permission_denied: READ_CALL_LOG is not granted on this Android device."),
            )
        }
        return runCatching {
            val projection = arrayOf(
                CallLog.Calls._ID,
                CallLog.Calls.NUMBER,
                CallLog.Calls.CACHED_NAME,
                CallLog.Calls.TYPE,
                CallLog.Calls.DATE,
                CallLog.Calls.DURATION,
            )
            val selection = if (missedOnly) "${CallLog.Calls.TYPE} = ?" else null
            val selectionArgs = if (missedOnly) arrayOf(CallLog.Calls.MISSED_TYPE.toString()) else null
            val results = mutableListOf<CallLogItem>()
            appContext.contentResolver.query(
                CallLog.Calls.CONTENT_URI,
                projection,
                selection,
                selectionArgs,
                "${CallLog.Calls.DATE} DESC",
            )?.use { cursor ->
                while (cursor.moveToNext() && results.size < limit) {
                    val id = cursor.getLong(0)
                    val number = cursor.getString(1)?.trim().orEmpty()
                    val cachedName = cursor.getString(2)?.trim()?.takeIf { it.isNotEmpty() }
                    val type = cursor.getInt(3)
                    val dateMs = cursor.getLong(4)
                    val duration = cursor.getLong(5)
                    val typeLabel = when (type) {
                        CallLog.Calls.INCOMING_TYPE -> "incoming"
                        CallLog.Calls.OUTGOING_TYPE -> "outgoing"
                        CallLog.Calls.MISSED_TYPE -> "missed"
                        CallLog.Calls.REJECTED_TYPE -> "rejected"
                        else -> "other"
                    }
                    results.add(
                        CallLogItem(
                            callId = id,
                            number = number,
                            cachedName = cachedName,
                            callType = typeLabel,
                            dateMs = dateMs,
                            durationSeconds = duration,
                        ),
                    )
                }
            }
            results
        }
    }

    override fun callPhone(phoneNumber: String): Result<Unit> {
        if (ContextCompat.checkSelfPermission(appContext, Manifest.permission.CALL_PHONE)
            != PackageManager.PERMISSION_GRANTED
        ) {
            return Result.failure(
                SecurityException("permission_denied: CALL_PHONE is not granted on this Android device."),
            )
        }
        return runCatching {
            val intent = Intent(Intent.ACTION_CALL, Uri.parse("tel:${Uri.encode(phoneNumber)}")).apply {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            appContext.startActivity(intent)
        }
    }

    override fun getLocation(): Result<LocationFix> {
        if (ContextCompat.checkSelfPermission(appContext, Manifest.permission.ACCESS_FINE_LOCATION)
            != PackageManager.PERMISSION_GRANTED
        ) {
            return Result.failure(
                SecurityException("permission_denied: ACCESS_FINE_LOCATION is not granted on this Android device."),
            )
        }
        return runCatching {
            val lm = appContext.getSystemService(LocationManager::class.java)
                ?: throw IllegalStateException("LocationManager unavailable.")
            val providers = listOf(
                LocationManager.GPS_PROVIDER,
                LocationManager.NETWORK_PROVIDER,
                LocationManager.PASSIVE_PROVIDER,
            )
            var best: Location? = null
            for (provider in providers) {
                val candidate = runCatching { lm.getLastKnownLocation(provider) }.getOrNull() ?: continue
                if (best == null || candidate.time > best.time) {
                    best = candidate
                }
            }
            val fix = best ?: throw IllegalStateException("No recent location fix available on device.")
            LocationFix(
                latitude = fix.latitude,
                longitude = fix.longitude,
                accuracyMeters = fix.accuracy,
                timestampMs = fix.time,
            )
        }
    }
}
