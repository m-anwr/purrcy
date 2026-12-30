package ai.purrcy.companion.tools

import ai.purrcy.companion.wire.DeviceToolCallEvent
import ai.purrcy.companion.wire.DeviceToolResultEvent
import ai.purrcy.companion.wire.PurrcyJson
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

private class FakeDeviceToolPlatform : DeviceToolPlatform {
    var statusSnapshot = DeviceStatusSnapshot(
        batteryPercent = 84,
        charging = true,
        networkConnected = true,
        networkTransport = "wifi",
        networkMetered = false,
        ringerMode = "vibrate",
        dndMode = "off",
        dndPolicyAccessGranted = true,
        bluetoothEnabled = true,
        bluetoothPermissionGranted = true,
        bluetoothConnectedDevices = listOf("CAR MULTIMEDIA"),
    )
    var lastDismissedKey: String? = null
    var lastOpenedUrl: String? = null
    var lastSharedText: Pair<String, String?>? = null
    var lastAlarm: Pair<Triple<Int, Int, String?>, Boolean>? = null
    var lastTimer: Triple<Int, String?, Boolean>? = null
    var lastDndMode: DndMode? = null
    var dndError: String? = null
    var lastReply: Triple<String, String, String>? = null
    var replyError: String? = null
    var lastRingAlarm: Triple<String?, Int, String?>? = null
    var lastRingReminderId: String? = null
    var lastStoppedReminderId: String? = null
    var stopAlarmCalled: Boolean = false
    var calendarEvents: List<CalendarEventItem> = emptyList()
    var lastCalendarCreate: String? = null
    var contacts: List<ContactItem> = emptyList()
    var smsMessages: List<SmsMessageItem> = emptyList()
    var lastSmsSent: Pair<String, String>? = null
    var callLogEntries: List<CallLogItem> = emptyList()
    var lastCalledNumber: String? = null

    override fun getDeviceStatus(): DeviceStatusSnapshot = statusSnapshot

    override fun dismissNotification(notificationKey: String): Result<Unit> {
        lastDismissedKey = notificationKey
        return Result.success(Unit)
    }

    override fun openUrl(url: String): Result<Unit> {
        lastOpenedUrl = url
        return Result.success(Unit)
    }

    override fun shareText(text: String, title: String?): Result<Unit> {
        lastSharedText = text to title
        return Result.success(Unit)
    }

    override fun setAlarm(hour: Int, minute: Int, message: String?, skipUi: Boolean): Result<Unit> {
        lastAlarm = Triple(hour, minute, message) to skipUi
        return Result.success(Unit)
    }

    override fun setTimer(lengthSeconds: Int, message: String?, skipUi: Boolean): Result<Unit> {
        lastTimer = Triple(lengthSeconds, message, skipUi)
        return Result.success(Unit)
    }

    override fun setDnd(mode: DndMode): Result<Unit> {
        dndError?.let { return Result.failure(IllegalStateException(it)) }
        lastDndMode = mode
        return Result.success(Unit)
    }

    override fun replyNotification(
        notificationKey: String,
        expectedPackageName: String,
        replyText: String,
    ): Result<Unit> {
        replyError?.let { return Result.failure(IllegalStateException(it)) }
        lastReply = Triple(notificationKey, expectedPackageName, replyText)
        return Result.success(Unit)
    }

    override fun ringAlarm(
        label: String?,
        durationSeconds: Int,
        sound: String?,
        reminderId: String?,
    ): Result<Unit> {
        lastRingAlarm = Triple(label, durationSeconds, sound)
        lastRingReminderId = reminderId
        return Result.success(Unit)
    }

    override fun stopAlarm(reminderId: String?): Result<Unit> {
        stopAlarmCalled = true
        lastStoppedReminderId = reminderId
        return Result.success(Unit)
    }

    override fun readCalendar(
        startMs: Long,
        endMs: Long,
        freeBusyOnly: Boolean,
        limit: Int,
    ): Result<List<CalendarEventItem>> = Result.success(calendarEvents.take(limit))

    override fun createCalendarEvent(
        title: String,
        startMs: Long,
        endMs: Long,
        description: String?,
        location: String?,
        allDay: Boolean,
        calendarId: Long?,
    ): Result<CalendarEventMutationResult> {
        lastCalendarCreate = title
        return Result.success(CalendarEventMutationResult(eventId = 42L, calendarId = calendarId ?: 1L))
    }

    override fun readContacts(query: String, limit: Int): Result<List<ContactItem>> =
        Result.success(contacts.take(limit))

    override fun readSms(sender: String?, query: String?, limit: Int): Result<List<SmsMessageItem>> =
        Result.success(smsMessages.take(limit))

    override fun sendSms(phoneNumber: String, message: String): Result<Unit> {
        lastSmsSent = phoneNumber to message
        return Result.success(Unit)
    }

    override fun readCallLog(missedOnly: Boolean, limit: Int): Result<List<CallLogItem>> =
        Result.success(callLogEntries.take(limit))

    override fun callPhone(phoneNumber: String): Result<Unit> {
        lastCalledNumber = phoneNumber
        return Result.success(Unit)
    }
}

class DeviceToolExecutorTest {

    @Test
    fun `rejects locally disabled tool immediately via kill-switch`() {
        val platform = FakeDeviceToolPlatform()
        val switches = mutableMapOf("android_set_alarm" to false)
        val executor = DeviceToolExecutor(
            platform = platform,
            isToolEnabled = { tool -> switches[tool] ?: true },
        )

        val res = executor.execute(
            DeviceToolCallEvent(
                callId = "call_1",
                toolName = "android_set_alarm",
                arguments = buildJsonObject {
                    put("hour", 7)
                    put("minute", 30)
                },
            ),
        )

        assertFalse(res.ok)
        assertEquals("call_1", res.callId)
        assertNull(platform.lastAlarm)
        assertTrue(res.error.orEmpty().contains("disabled", ignoreCase = true))
    }

    @Test
    fun `rejects unknown tool name`() {
        val executor = DeviceToolExecutor(
            platform = FakeDeviceToolPlatform(),
            isToolEnabled = { true },
        )

        val res = executor.execute(
            DeviceToolCallEvent(
                callId = "call_unknown",
                toolName = "android_nonexistent_tool",
            ),
        )

        assertFalse(res.ok)
        assertTrue(res.error.orEmpty().contains("Unknown", ignoreCase = true))
    }

    @Test
    fun `android_device_status returns structured status payload`() {
        val platform = FakeDeviceToolPlatform()
        val executor = DeviceToolExecutor(platform = platform, isToolEnabled = { true })

        val res = executor.execute(
            DeviceToolCallEvent(
                callId = "call_status",
                toolName = "android_device_status",
            ),
        )

        assertTrue(res.ok)
        val payload = requireNotNull(res.result)
        assertEquals(84, payload["battery_percent"]?.jsonPrimitive?.int)
        assertEquals(true, payload["charging"]?.jsonPrimitive?.boolean)
        assertEquals("wifi", payload["network_transport"]?.jsonPrimitive?.content)
        assertEquals("vibrate", payload["ringer_mode"]?.jsonPrimitive?.content)
        assertEquals("off", payload["dnd_mode"]?.jsonPrimitive?.content)
        assertEquals(true, payload["bluetooth_enabled"]?.jsonPrimitive?.boolean)
        assertEquals(true, payload["bluetooth_permission_granted"]?.jsonPrimitive?.boolean)
        assertEquals(
            listOf("CAR MULTIMEDIA"),
            payload["bluetooth_connected_devices"]?.jsonArray?.map { it.jsonPrimitive.content },
        )
    }

    @Test
    fun `android_open_url validates http and https schemes only`() {
        val platform = FakeDeviceToolPlatform()
        val executor = DeviceToolExecutor(platform = platform, isToolEnabled = { true })

        for (badUrl in listOf("javascript:alert(1)", "file:///etc/passwd", "intent://foo", "tel:5551234", "")) {
            val bad = executor.execute(
                DeviceToolCallEvent(
                    callId = "call_bad",
                    toolName = "android_open_url",
                    arguments = buildJsonObject { put("url", badUrl) },
                ),
            )
            assertFalse("Expected $badUrl to be rejected", bad.ok)
            assertNull(platform.lastOpenedUrl)
        }

        val ok = executor.execute(
            DeviceToolCallEvent(
                callId = "call_ok",
                toolName = "android_open_url",
                arguments = buildJsonObject { put("url", "https://example.com/docs") },
            ),
        )
        assertTrue(ok.ok)
        assertEquals("https://example.com/docs", platform.lastOpenedUrl)
    }

    @Test
    fun `android_set_alarm and android_set_timer validate bounds and execute`() {
        val platform = FakeDeviceToolPlatform()
        val executor = DeviceToolExecutor(platform = platform, isToolEnabled = { true })

        val badAlarm = executor.execute(
            DeviceToolCallEvent(
                callId = "c1",
                toolName = "android_set_alarm",
                arguments = buildJsonObject {
                    put("hour", 25)
                    put("minute", 0)
                },
            ),
        )
        assertFalse(badAlarm.ok)
        assertNull(platform.lastAlarm)

        val goodAlarm = executor.execute(
            DeviceToolCallEvent(
                callId = "c2",
                toolName = "android_set_alarm",
                arguments = buildJsonObject {
                    put("hour", 6)
                    put("minute", 45)
                    put("message", "Standup")
                },
            ),
        )
        assertTrue(goodAlarm.ok)
        assertEquals(Triple(6, 45, "Standup") to true, platform.lastAlarm)

        val badTimer = executor.execute(
            DeviceToolCallEvent(
                callId = "c3",
                toolName = "android_set_timer",
                arguments = buildJsonObject { put("length_seconds", 0) },
            ),
        )
        assertFalse(badTimer.ok)

        val goodTimer = executor.execute(
            DeviceToolCallEvent(
                callId = "c4",
                toolName = "android_set_timer",
                arguments = buildJsonObject {
                    put("length_seconds", 180)
                    put("message", "Tea")
                },
            ),
        )
        assertTrue(goodTimer.ok)
        assertEquals(Triple(180, "Tea", true), platform.lastTimer)
    }

    @Test
    fun `android_dismiss_notification android_share_text and android_set_dnd validate and run`() {
        val platform = FakeDeviceToolPlatform()
        val executor = DeviceToolExecutor(platform = platform, isToolEnabled = { true })

        val dismissMissing = executor.execute(
            DeviceToolCallEvent(
                callId = "c_dis_missing",
                toolName = "android_dismiss_notification",
            ),
        )
        assertFalse(dismissMissing.ok)

        val dismissOk = executor.execute(
            DeviceToolCallEvent(
                callId = "c_dis",
                toolName = "android_dismiss_notification",
                arguments = buildJsonObject { put("notification_key", "0|com.whatsapp|1|null|10001") },
            ),
        )
        assertTrue(dismissOk.ok)
        assertEquals("0|com.whatsapp|1|null|10001", platform.lastDismissedKey)

        val shareMissing = executor.execute(
            DeviceToolCallEvent(
                callId = "c_share_missing",
                toolName = "android_share_text",
            ),
        )
        assertFalse(shareMissing.ok)

        val shareOk = executor.execute(
            DeviceToolCallEvent(
                callId = "c_share",
                toolName = "android_share_text",
                arguments = buildJsonObject {
                    put("text", "Hello world")
                    put("title", "Greeting")
                },
            ),
        )
        assertTrue(shareOk.ok)
        assertEquals("Hello world" to "Greeting", platform.lastSharedText)

        val badDnd = executor.execute(
            DeviceToolCallEvent(
                callId = "c_dnd_bad",
                toolName = "android_set_dnd",
                arguments = buildJsonObject { put("mode", "invalid") },
            ),
        )
        assertFalse(badDnd.ok)

        val goodDnd = executor.execute(
            DeviceToolCallEvent(
                callId = "c_dnd_ok",
                toolName = "android_set_dnd",
                arguments = buildJsonObject { put("mode", "priority") },
            ),
        )
        assertTrue(goodDnd.ok)
        assertEquals(DndMode.PRIORITY, platform.lastDndMode)

        // Verify wire serialization matches expected structure
        val encoded = PurrcyJson.codec.encodeToString(DeviceToolResultEvent.serializer(), goodDnd)
        val parsed = Json.parseToJsonElement(encoded).jsonObject
        assertEquals("device_tool.result", parsed["type"]?.jsonPrimitive?.content)
        assertEquals("c_dnd_ok", parsed["call_id"]?.jsonPrimitive?.content)
        assertNotNull(parsed["result"])
    }

    @Test
    fun `android_reply_notification validates args respects kill-switch and executes`() {
        val platform = FakeDeviceToolPlatform()
        val executor = DeviceToolExecutor(platform = platform, isToolEnabled = { true })

        val missingArgs = executor.execute(
            DeviceToolCallEvent(
                callId = "c_reply_missing",
                toolName = "android_reply_notification",
                arguments = buildJsonObject { put("notification_key", "k-1") },
            ),
        )
        assertFalse(missingArgs.ok)
        assertNull(platform.lastReply)

        val tooLong = executor.execute(
            DeviceToolCallEvent(
                callId = "c_reply_long",
                toolName = "android_reply_notification",
                arguments = buildJsonObject {
                    put("notification_key", "k-1")
                    put("expected_package_name", "com.whatsapp")
                    put("reply_text", "a".repeat(2001))
                },
            ),
        )
        assertFalse(tooLong.ok)
        assertNull(platform.lastReply)

        val ok = executor.execute(
            DeviceToolCallEvent(
                callId = "c_reply_ok",
                toolName = "android_reply_notification",
                arguments = buildJsonObject {
                    put("notification_key", "0|com.whatsapp|1|null|1001")
                    put("expected_package_name", "com.whatsapp")
                    put("reply_text", "On my way!")
                },
            ),
        )
        assertTrue(ok.ok)
        assertEquals(
            Triple("0|com.whatsapp|1|null|1001", "com.whatsapp", "On my way!"),
            platform.lastReply,
        )
    }

    @Test
    fun `ringAlarm validates duration and sound and dispatches stopAlarm`() {
        val platform = FakeDeviceToolPlatform()
        val executor = DeviceToolExecutor(platform = platform, isToolEnabled = { true })

        val badDuration = executor.execute(
            DeviceToolCallEvent(
                callId = "c_ring_bad_dur",
                toolName = "android_ring_alarm",
                arguments = buildJsonObject { put("duration_seconds", 2) },
            ),
        )
        assertFalse(badDuration.ok)
        assertNull(platform.lastRingAlarm)

        val badSound = executor.execute(
            DeviceToolCallEvent(
                callId = "c_ring_bad_snd",
                toolName = "android_ring_alarm",
                arguments = buildJsonObject { put("sound", "airhorn") },
            ),
        )
        assertFalse(badSound.ok)
        assertNull(platform.lastRingAlarm)

        val okRing = executor.execute(
            DeviceToolCallEvent(
                callId = "c_ring_ok",
                toolName = "android_ring_alarm",
                arguments = buildJsonObject {
                    put("label", "Wake up")
                    put("duration_seconds", 45)
                    put("sound", "meow")
                    put("reminder_id", "rem_123")
                },
            ),
        )
        assertTrue(okRing.ok)
        assertEquals(Triple("Wake up", 45, "meow"), platform.lastRingAlarm)
        assertEquals("rem_123", platform.lastRingReminderId)

        val okStop = executor.execute(
            DeviceToolCallEvent(
                callId = "c_stop_ok",
                toolName = "android_stop_alarm",
                arguments = buildJsonObject { put("reminder_id", "rem_123") },
            ),
        )
        assertTrue(okStop.ok)
        assertTrue(platform.stopAlarmCalled)
        assertEquals("rem_123", platform.lastStoppedReminderId)
    }

    @Test
    fun `readCalendar strips text when free_busy_only is true and createCalendarEvent validates range`() {
        val platform = FakeDeviceToolPlatform().apply {
            calendarEvents = listOf(
                CalendarEventItem(
                    eventId = 10L,
                    calendarId = 1L,
                    startMs = 1000L,
                    endMs = 2000L,
                    allDay = false,
                    isExternal = true,
                    title = "Secret External Invite",
                    description = "Injected text",
                ),
            )
        }
        val executor = DeviceToolExecutor(platform = platform, isToolEnabled = { true })

        val fb = executor.execute(
            DeviceToolCallEvent(
                callId = "c_cal_fb",
                toolName = "android_read_calendar",
                arguments = buildJsonObject {
                    put("start_ms", 0L)
                    put("end_ms", 5000L)
                    put("free_busy_only", true)
                },
            ),
        )
        assertTrue(fb.ok)
        val fbJson = fb.result.toString()
        assertFalse(fbJson.contains("Secret External Invite"))
        assertTrue(fbJson.contains("\"is_external\":true"))

        val badRange = executor.execute(
            DeviceToolCallEvent(
                callId = "c_cal_bad",
                toolName = "android_create_calendar_event",
                arguments = buildJsonObject {
                    put("title", "Standup")
                    put("start_ms", 5000L)
                    put("end_ms", 1000L)
                },
            ),
        )
        assertFalse(badRange.ok)
        assertNull(platform.lastCalendarCreate)

        val okCreate = executor.execute(
            DeviceToolCallEvent(
                callId = "c_cal_ok",
                toolName = "android_create_calendar_event",
                arguments = buildJsonObject {
                    put("title", "Standup")
                    put("start_ms", 1000L)
                    put("end_ms", 2000L)
                },
            ),
        )
        assertTrue(okCreate.ok)
        assertEquals("Standup", platform.lastCalendarCreate)
    }

    @Test
    fun `readContacts validates query and returns matching contacts`() {
        val platform = FakeDeviceToolPlatform().apply {
            contacts = listOf(
                ContactItem(
                    contactId = 9L,
                    displayName = "Alice",
                    phones = listOf("+15550001111"),
                    emails = listOf("alice@example.com"),
                    starred = true,
                ),
            )
        }
        val executor = DeviceToolExecutor(platform = platform, isToolEnabled = { true })

        val missing = executor.execute(
            DeviceToolCallEvent(
                callId = "c_contacts_empty",
                toolName = "android_read_contacts",
                arguments = buildJsonObject { put("query", "  ") },
            ),
        )
        assertFalse(missing.ok)

        val ok = executor.execute(
            DeviceToolCallEvent(
                callId = "c_contacts_ok",
                toolName = "android_read_contacts",
                arguments = buildJsonObject { put("query", "Alice") },
            ),
        )
        assertTrue(ok.ok)
        assertTrue(ok.result.toString().contains("alice@example.com"))
    }

    @Test
    fun `sms and call tools validate inputs and dispatch cleanly`() {
        val platform = FakeDeviceToolPlatform().apply {
            smsMessages = listOf(
                SmsMessageItem(1L, "+15551112222", "Code 1234", 1000L, "incoming"),
            )
            callLogEntries = listOf(
                CallLogItem(2L, "+15551112222", "Mom", "missed", 2000L, 0L),
            )
        }
        val executor = DeviceToolExecutor(platform = platform, isToolEnabled = { true })

        val readSms = executor.execute(
            DeviceToolCallEvent(
                callId = "c_sms_r",
                toolName = "android_read_sms",
                arguments = buildJsonObject { put("limit", 5) },
            ),
        )
        assertTrue(readSms.ok)
        assertTrue(readSms.result.toString().contains("Code 1234"))

        val sendSms = executor.execute(
            DeviceToolCallEvent(
                callId = "c_sms_s",
                toolName = "android_send_sms",
                arguments = buildJsonObject {
                    put("phone_number", "+15551112222")
                    put("message", "On my way")
                },
            ),
        )
        assertTrue(sendSms.ok)
        assertEquals("+15551112222" to "On my way", platform.lastSmsSent)

        val readCalls = executor.execute(
            DeviceToolCallEvent(
                callId = "c_call_r",
                toolName = "android_read_call_log",
                arguments = buildJsonObject { put("missed_only", true) },
            ),
        )
        assertTrue(readCalls.ok)
        assertTrue(readCalls.result.toString().contains("Mom"))

        val callPhone = executor.execute(
            DeviceToolCallEvent(
                callId = "c_call_p",
                toolName = "android_call_phone",
                arguments = buildJsonObject { put("phone_number", "+15551112222") },
            ),
        )
        assertTrue(callPhone.ok)
        assertEquals("+15551112222", platform.lastCalledNumber)
    }
}
