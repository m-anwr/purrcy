package ai.purrcy.companion.context

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ContextSignalCoordinatorTest {
    private class FakeGeofenceRegistrar : GeofenceRegistrar {
        var registered: List<SavedPlace> = emptyList()
        var clearedCount: Int = 0

        override fun registerGeofences(places: List<SavedPlace>) {
            registered = places
        }

        override fun clearGeofences() {
            registered = emptyList()
            clearedCount++
        }
    }

    private class FakeTransport : ContextSignalTransport {
        var online: Boolean = true
        val sent = mutableListOf<ContextSignalEvent>()

        override fun sendSignal(event: ContextSignalEvent): Boolean {
            if (!online) return false
            sent.add(event)
            return true
        }
    }

    @Test
    fun `syncSavedPlaces registers geofences only when location signal is enabled`() {
        val registrar = FakeGeofenceRegistrar()
        val transport = FakeTransport()
        var locationEnabled = true
        val coord = ContextSignalCoordinator(
            geofenceRegistrar = registrar,
            transport = transport,
            isSignalCategoryEnabled = { cat -> cat != "location" || locationEnabled },
        )
        val home = SavedPlace("place_1", "Home", 30.0444, 31.2357, 150)

        coord.syncSavedPlaces(listOf(home))
        assertEquals(listOf(home), registrar.registered)

        locationEnabled = false
        coord.syncSavedPlaces(listOf(home))
        assertTrue(registrar.registered.isEmpty())
        assertEquals(1, registrar.clearedCount)
    }

    @Test
    fun `deduplicates rapid bounces and drops stale offline signals without emitting raw GPS`() {
        val registrar = FakeGeofenceRegistrar()
        val transport = FakeTransport()
        var now = 1_000_000L
        val coord = ContextSignalCoordinator(
            geofenceRegistrar = registrar,
            transport = transport,
            isSignalCategoryEnabled = { true },
            clockMs = { now },
            bounceWindowMs = 30_000L,
            staleAfterMs = 60_000L,
        )

        // First arrival emits discrete place name (no coordinates)
        assertTrue(coord.onGeofenceTransition("Home", entered = true, occurredAtMs = now))
        assertEquals(1, transport.sent.size)
        assertEquals("entered_place", transport.sent[0].signalType)
        assertEquals("Home", transport.sent[0].target)

        // Rapid bounce within 30s is deduplicated
        now += 10_000L
        assertFalse(coord.onGeofenceTransition("Home", entered = true, occurredAtMs = now))
        assertEquals(1, transport.sent.size)

        // Offline Bluetooth event is queued, then dropped when stale on reconnect
        now += 40_000L
        transport.online = false
        assertFalse(coord.onBluetoothTransition("Car Audio", connected = true, occurredAtMs = now))
        assertEquals(1, coord.pendingCount())

        // Advance past staleAfterMs (60s) -> flush drops stale signal
        now += 120_000L
        transport.online = true
        assertEquals(0, coord.flushPending())
        assertEquals(0, coord.pendingCount())
        assertEquals(1, transport.sent.size)
    }

    @Test
    fun `BluetoothConnectionTracker tracks ACL events, deduplicates audio snapshot names, and clears`() {
        val tracker = BluetoothConnectionTracker()
        tracker.onConnected("AA:BB:CC:DD:EE:FF", "CAR MULTIMEDIA")
        tracker.onConnected("11:22:33:44:55:66", "Pixel Buds")

        assertEquals(
            listOf("CAR MULTIMEDIA", "Pixel Buds", "Watch"),
            tracker.connectedDeviceNames(additionalNames = listOf("car multimedia", "Watch")),
        )

        tracker.onDisconnected("aa:bb:cc:dd:ee:ff")
        assertEquals(listOf("Pixel Buds"), tracker.connectedDeviceNames())

        tracker.clear()
        assertTrue(tracker.connectedDeviceNames().isEmpty())
    }

    @Test
    fun `HttpContextSignalTransport formats payload matching Host Node ContextSignalIngestRequest`() {
        val raw = HttpContextSignalTransport.formatPayload(
            ContextSignalEvent(
                signalType = "bluetooth_connected",
                target = "SUZUKI MARUTI",
                occurredAtMs = 1_700_000_000_000L,
            ),
        )
        val obj = Json.parseToJsonElement(raw).jsonObject
        assertEquals("bluetooth_connected", obj["signal_type"]?.jsonPrimitive?.content)
        assertEquals("SUZUKI MARUTI", obj["target"]?.jsonPrimitive?.content)
        assertEquals("2023-11-14T22:13:20Z", obj["occurred_at"]?.jsonPrimitive?.content)
    }
}
