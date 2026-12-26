package ai.purrcy.companion.wire

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class WireModelsContractTest {

    private val codec = PurrcyJson.codec

    private fun loadSharedJson(filename: String): JsonObject {
        val dir = System.getProperty("purrcy.sharedDir")
            ?: File("../shared").canonicalPath
        val file = File(dir, filename)
        assertTrue("Expected shared contract file at ${file.absolutePath}", file.isFile)
        return Json.parseToJsonElement(file.readText()).jsonObject
    }

    @Test
    fun `PairRequest matches OpenAPI schema and defaults platform to android`() {
        val openapi = loadSharedJson("openapi.json")
        val schema = openapi["components"]!!.jsonObject["schemas"]!!.jsonObject["PairRequest"]!!.jsonObject
        val required = schema["required"]!!.jsonArray.map { it.jsonPrimitive.content }.toSet()
        val platformEnum = schema["properties"]!!.jsonObject["platform"]!!.jsonObject["enum"]!!
            .jsonArray.map { it.jsonPrimitive.content }.toSet()

        val encoded = codec.encodeToString(
            PairRequest.serializer(),
            PairRequest(code = "ABCD-1234", deviceName = "Pixel 9"),
        )
        val jsonObj = Json.parseToJsonElement(encoded).jsonObject

        assertTrue("All required PairRequest keys must be present", jsonObj.keys.containsAll(required))
        assertEquals("android", jsonObj["platform"]?.jsonPrimitive?.content)
        assertTrue("platform must be in OpenAPI enum", jsonObj["platform"]!!.jsonPrimitive.content in platformEnum)
    }

    @Test
    fun `RefreshRequest matches OpenAPI schema`() {
        val openapi = loadSharedJson("openapi.json")
        val schema = openapi["components"]!!.jsonObject["schemas"]!!.jsonObject["RefreshRequest"]!!.jsonObject
        val required = schema["required"]!!.jsonArray.map { it.jsonPrimitive.content }.toSet()

        val encoded = codec.encodeToString(
            RefreshRequest.serializer(),
            RefreshRequest(refreshToken = "rt_secret_123"),
        )
        val jsonObj = Json.parseToJsonElement(encoded).jsonObject

        assertTrue(jsonObj.keys.containsAll(required))
        assertEquals("rt_secret_123", jsonObj["refresh_token"]?.jsonPrimitive?.content)
    }

    @Test
    fun `TokenResponse round-trips golden payload matching OpenAPI schema`() {
        val openapi = loadSharedJson("openapi.json")
        val schema = openapi["components"]!!.jsonObject["schemas"]!!.jsonObject["TokenResponse"]!!.jsonObject
        val required = schema["required"]!!.jsonArray.map { it.jsonPrimitive.content }.toSet()

        val golden = """
            {
              "device_id": "dev_android_01",
              "device_name": "Pixel 9",
              "access_token": "eyJhbGciOiJIUzI1NiJ9.access",
              "refresh_token": "rt_rotating_01",
              "token_type": "Bearer",
              "expires_in": 900
            }
        """.trimIndent()

        val parsed = codec.decodeFromString(TokenResponse.serializer(), golden)
        assertEquals("dev_android_01", parsed.deviceId)
        assertEquals("Pixel 9", parsed.deviceName)
        assertEquals("eyJhbGciOiJIUzI1NiJ9.access", parsed.accessToken)
        assertEquals("rt_rotating_01", parsed.refreshToken)
        assertEquals("Bearer", parsed.tokenType)
        assertEquals(900L, parsed.expiresIn)

        val reencoded = Json.parseToJsonElement(
            codec.encodeToString(TokenResponse.serializer(), parsed),
        ).jsonObject
        assertTrue(reencoded.keys.containsAll(required))
    }

    @Test
    fun `PairedDeviceInfo round-trips golden payload with android platform`() {
        val openapi = loadSharedJson("openapi.json")
        val schema = openapi["components"]!!.jsonObject["schemas"]!!.jsonObject["PairedDeviceInfo"]!!.jsonObject
        val required = schema["required"]!!.jsonArray.map { it.jsonPrimitive.content }.toSet()

        val golden = """
            {
              "device_id": "dev_android_01",
              "device_name": "Pixel 9",
              "platform": "android",
              "created_at": "2026-12-26T08:00:00Z",
              "last_seen_at": "2026-12-26T08:30:00Z",
              "revoked_at": null
            }
        """.trimIndent()

        val parsed = codec.decodeFromString(PairedDeviceInfo.serializer(), golden)
        assertEquals("android", parsed.platform)
        assertEquals(null, parsed.revokedAt)

        val reencoded = Json.parseToJsonElement(
            codec.encodeToString(PairedDeviceInfo.serializer(), parsed),
        ).jsonObject
        assertTrue(reencoded.keys.containsAll(required))
    }

    @Test
    fun `AuthHelloEvent PingEvent PongEvent match ws-events schema`() {
        val wsSchema = loadSharedJson("ws-events.schema.json")
        val defs = wsSchema["\$defs"]!!.jsonObject

        val authHelloSchema = defs["AuthHelloEvent"]!!.jsonObject
        val authHelloRequired = authHelloSchema["required"]!!.jsonArray.map { it.jsonPrimitive.content }.toSet()
        val roleEnum = authHelloSchema["properties"]!!.jsonObject["client_role"]!!.jsonObject["enum"]!!
            .jsonArray.map { it.jsonPrimitive.content }.toSet()

        val hello = AuthHelloEvent(
            token = "access_token_xyz",
            clientRole = "device_service",
            capabilities = listOf("native_notifications", "device_tools"),
        )
        val helloObj = Json.parseToJsonElement(
            codec.encodeToString(AuthHelloEvent.serializer(), hello),
        ).jsonObject
        assertTrue(helloObj.keys.containsAll(authHelloRequired))
        assertEquals("auth.hello", helloObj["type"]?.jsonPrimitive?.content)
        assertTrue(helloObj["client_role"]!!.jsonPrimitive.content in roleEnum)

        val pingRequired = defs["PingEvent"]!!.jsonObject["required"]!!.jsonArray
            .map { it.jsonPrimitive.content }.toSet()
        val pingObj = Json.parseToJsonElement(
            codec.encodeToString(PingEvent.serializer(), PingEvent(ts = 1735200000000L)),
        ).jsonObject
        assertTrue(pingObj.keys.containsAll(pingRequired))
        assertEquals("ping", pingObj["type"]?.jsonPrimitive?.content)

        val pongRequired = defs["PongEvent"]!!.jsonObject["required"]!!.jsonArray
            .map { it.jsonPrimitive.content }.toSet()
        val pongObj = Json.parseToJsonElement(
            codec.encodeToString(PongEvent.serializer(), PongEvent(ts = 1735200000000L)),
        ).jsonObject
        assertTrue(pongObj.keys.containsAll(pongRequired))
        assertEquals("pong", pongObj["type"]?.jsonPrimitive?.content)
    }

    @Test
    fun `NotificationDeliverEvent round-trips golden payload matching ws-events schema`() {
        val wsSchema = loadSharedJson("ws-events.schema.json")
        val defs = wsSchema["\$defs"]!!.jsonObject
        val deliverSchema = defs["NotificationDeliverEvent"]!!.jsonObject
        val deliverRequired = deliverSchema["required"]!!.jsonArray
            .map { it.jsonPrimitive.content }.toSet()
        val notifSchema = defs["Notification"]!!.jsonObject
        val notifRequired = notifSchema["required"]!!.jsonArray
            .map { it.jsonPrimitive.content }.toSet()
        val sourceEnum = notifSchema["properties"]!!.jsonObject["source"]!!.jsonObject["enum"]!!
            .jsonArray.map { it.jsonPrimitive.content }.toSet()
        val urgencyEnum = notifSchema["properties"]!!.jsonObject["urgency"]!!.jsonObject["enum"]!!
            .jsonArray.map { it.jsonPrimitive.content }.toSet()

        val golden = """
            {
              "type": "notification.deliver",
              "notification": {
                "source": "reminder",
                "title": "Reminder",
                "body": "Take out the laundry",
                "host_id": "host_01",
                "tag": "reminder:rem_42",
                "dedupe_key": "reminder:rem_42:2026-12-26T10:00:00Z",
                "created_at": "2026-12-26T10:00:00Z",
                "ref": "rem_42",
                "urgency": "urgent",
                "ttl_seconds": 86400
              }
            }
        """.trimIndent()

        val parsed = codec.decodeFromString(NotificationDeliverEvent.serializer(), golden)
        assertEquals("notification.deliver", parsed.type)
        assertEquals("reminder", parsed.notification.source)
        assertEquals("Reminder", parsed.notification.title)
        assertEquals("Take out the laundry", parsed.notification.body)
        assertEquals("host_01", parsed.notification.hostId)
        assertEquals("reminder:rem_42", parsed.notification.tag)
        assertEquals("reminder:rem_42:2026-12-26T10:00:00Z", parsed.notification.dedupeKey)
        assertEquals("2026-12-26T10:00:00Z", parsed.notification.createdAt)
        assertEquals("rem_42", parsed.notification.ref)
        assertEquals("urgent", parsed.notification.urgency)
        assertEquals(86400, parsed.notification.ttlSeconds)
        assertTrue(parsed.notification.source in sourceEnum)
        assertTrue(parsed.notification.urgency in urgencyEnum)

        val reencoded = Json.parseToJsonElement(
            codec.encodeToString(NotificationDeliverEvent.serializer(), parsed),
        ).jsonObject
        assertTrue(reencoded.keys.containsAll(deliverRequired))
        val notifObj = reencoded["notification"]!!.jsonObject
        assertTrue(notifObj.keys.containsAll(notifRequired))
    }

    @Test
    fun `ReminderCompleteRequest and ReminderSnoozeRequest match OpenAPI schema`() {
        val openapi = loadSharedJson("openapi.json")
        val schemas = openapi["components"]!!.jsonObject["schemas"]!!.jsonObject

        val completeStatusEnum = schemas["ReminderCompleteRequest"]!!.jsonObject["properties"]!!
            .jsonObject["status"]!!.jsonObject["enum"]!!
            .jsonArray.map { it.jsonPrimitive.content }.toSet()
        val completeObj = Json.parseToJsonElement(
            codec.encodeToString(ReminderCompleteRequest.serializer(), ReminderCompleteRequest()),
        ).jsonObject
        assertEquals("done", completeObj["status"]?.jsonPrimitive?.content)
        assertTrue(completeObj["status"]!!.jsonPrimitive.content in completeStatusEnum)

        val snoozeProps = schemas["ReminderSnoozeRequest"]!!.jsonObject["properties"]!!.jsonObject.keys
        val snoozeObj = Json.parseToJsonElement(
            codec.encodeToString(ReminderSnoozeRequest.serializer(), ReminderSnoozeRequest(minutes = 15)),
        ).jsonObject
        assertTrue("minutes" in snoozeProps)
        assertEquals("15", snoozeObj["minutes"]?.jsonPrimitive?.content)
    }

    @Test
    fun `CapturedNotificationIngestRequest and Response match OpenAPI schema`() {
        val openapi = loadSharedJson("openapi.json")
        val schemas = openapi["components"]!!.jsonObject["schemas"]!!.jsonObject

        val itemSchema = schemas["CapturedNotificationIngestItem"]!!.jsonObject
        val itemRequired = itemSchema["required"]!!.jsonArray.map { it.jsonPrimitive.content }.toSet()
        val reqProps = schemas["CapturedNotificationIngestRequest"]!!.jsonObject["properties"]!!.jsonObject.keys
        val respRequired = schemas["CapturedNotificationIngestResponse"]!!.jsonObject["required"]!!
            .jsonArray.map { it.jsonPrimitive.content }.toSet()

        val req = CapturedNotificationIngestRequest(
            notifications = listOf(
                CapturedNotificationIngestItem(
                    packageName = "com.whatsapp",
                    appLabel = "WhatsApp",
                    title = "Alice",
                    text = "See you at 5",
                    postedAt = "2026-12-26T10:00:00Z",
                    notificationKey = "0|com.whatsapp|1|null|10001",
                ),
            ),
        )
        val reqObj = Json.parseToJsonElement(
            codec.encodeToString(CapturedNotificationIngestRequest.serializer(), req),
        ).jsonObject
        assertTrue("notifications" in reqProps)
        val firstItem = reqObj["notifications"]!!.jsonArray[0].jsonObject
        assertTrue(firstItem.keys.containsAll(itemRequired))

        val goldenResp = """{"accepted": 1, "deduplicated": 0, "pruned": 0}"""
        val parsedResp = codec.decodeFromString(CapturedNotificationIngestResponse.serializer(), goldenResp)
        assertEquals(1, parsedResp.accepted)
        val reencodedResp = Json.parseToJsonElement(
            codec.encodeToString(CapturedNotificationIngestResponse.serializer(), parsedResp),
        ).jsonObject
        assertTrue(reencodedResp.keys.containsAll(respRequired))
    }

    @Test
    fun `DeviceToolCallEvent and DeviceToolResultEvent match ws-events schema`() {
        val wsSchema = loadSharedJson("ws-events.schema.json")
        val defs = wsSchema["\$defs"]!!.jsonObject

        val callRequired = defs["DeviceToolCallEvent"]!!.jsonObject["required"]!!.jsonArray
            .map { it.jsonPrimitive.content }.toSet()
        val resultRequired = defs["DeviceToolResultEvent"]!!.jsonObject["required"]!!.jsonArray
            .map { it.jsonPrimitive.content }.toSet()

        val goldenCall = """
            {
              "type": "device_tool.call",
              "call_id": "dt_abc123",
              "tool_name": "android_set_alarm",
              "arguments": {"hour": 7, "minute": 30}
            }
        """.trimIndent()
        val parsedCall = codec.decodeFromString(DeviceToolCallEvent.serializer(), goldenCall)
        assertEquals("dt_abc123", parsedCall.callId)
        assertEquals("android_set_alarm", parsedCall.toolName)
        val reencodedCall = Json.parseToJsonElement(
            codec.encodeToString(DeviceToolCallEvent.serializer(), parsedCall),
        ).jsonObject
        assertTrue(reencodedCall.keys.containsAll(callRequired))

        val res = DeviceToolResultEvent(
            callId = "dt_abc123",
            ok = true,
            result = Json.parseToJsonElement("""{"scheduled": true}""").jsonObject,
        )
        val encodedRes = Json.parseToJsonElement(
            codec.encodeToString(DeviceToolResultEvent.serializer(), res),
        ).jsonObject
        assertTrue(encodedRes.keys.containsAll(resultRequired))
        assertEquals("device_tool.result", encodedRes["type"]?.jsonPrimitive?.content)
    }
}
