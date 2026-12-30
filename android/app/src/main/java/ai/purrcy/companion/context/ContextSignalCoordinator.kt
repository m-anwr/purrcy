package ai.purrcy.companion.context

/**
 * Pure-Kotlin Saved Place synced from the Host Node (ADR-0024).
 */
data class SavedPlace(
    val id: String,
    val name: String,
    val latitude: Double,
    val longitude: Double,
    val radiusMeters: Int,
)

/**
 * Discrete, trusted Context Signal emitted to the Host Node.
 * Never carries raw GPS coordinates.
 */
data class ContextSignalEvent(
    val signalType: String,
    val target: String,
    val occurredAtMs: Long,
)

/**
 * Narrow OS boundary for registering and clearing native geofences.
 */
interface GeofenceRegistrar {
    fun registerGeofences(places: List<SavedPlace>)
    fun clearGeofences()
}

/**
 * Narrow transport boundary for delivering Context Signals to the Host Node.
 */
interface ContextSignalTransport {
    fun sendSignal(event: ContextSignalEvent): Boolean
}

/**
 * Coordinates Saved Places geofence sync, local per-signal kill-switches,
 * bounce deduplication, and offline staleness cutoff on Android (ADR-0024).
 */
class ContextSignalCoordinator(
    private val geofenceRegistrar: GeofenceRegistrar,
    private val transport: ContextSignalTransport,
    private val isSignalCategoryEnabled: (String) -> Boolean,
    private val clockMs: () -> Long = { System.currentTimeMillis() },
    private val bounceWindowMs: Long = 30_000L,
    private val staleAfterMs: Long = 15 * 60_000L,
) {
    private val lastEmittedByKey = mutableMapOf<String, Long>()
    private val pendingQueue = ArrayDeque<ContextSignalEvent>()

    @Synchronized
    fun syncSavedPlaces(places: List<SavedPlace>) {
        if (!isSignalCategoryEnabled("location") || places.isEmpty()) {
            geofenceRegistrar.clearGeofences()
            return
        }
        geofenceRegistrar.registerGeofences(places)
    }

    @Synchronized
    fun onGeofenceTransition(placeName: String, entered: Boolean, occurredAtMs: Long = clockMs()): Boolean {
        if (!isSignalCategoryEnabled("location")) return false
        val signalType = if (entered) "entered_place" else "left_place"
        return emit(ContextSignalEvent(signalType, placeName.trim(), occurredAtMs))
    }

    @Synchronized
    fun onBluetoothTransition(deviceName: String, connected: Boolean, occurredAtMs: Long = clockMs()): Boolean {
        if (!isSignalCategoryEnabled("bluetooth")) return false
        val signalType = if (connected) "bluetooth_connected" else "bluetooth_disconnected"
        return emit(ContextSignalEvent(signalType, deviceName.trim(), occurredAtMs))
    }

    @Synchronized
    fun onActivityChanged(activity: String, occurredAtMs: Long = clockMs()): Boolean {
        if (!isSignalCategoryEnabled("activity")) return false
        return emit(ContextSignalEvent("activity_changed", activity.trim(), occurredAtMs))
    }

    @Synchronized
    fun onCallStateChanged(active: Boolean, occurredAtMs: Long = clockMs()): Boolean {
        if (!isSignalCategoryEnabled("call_state")) return false
        val signalType = if (active) "call_started" else "call_ended"
        return emit(ContextSignalEvent(signalType, "", occurredAtMs))
    }

    @Synchronized
    fun flushPending(): Int {
        val now = clockMs()
        var sent = 0
        val remaining = ArrayDeque<ContextSignalEvent>()
        while (pendingQueue.isNotEmpty()) {
            val item = pendingQueue.removeFirst()
            if (now - item.occurredAtMs > staleAfterMs) {
                continue
            }
            if (transport.sendSignal(item)) {
                sent++
            } else {
                remaining.addLast(item)
            }
        }
        pendingQueue.addAll(remaining)
        return sent
    }

    @Synchronized
    fun pendingCount(): Int = pendingQueue.size

    private fun emit(event: ContextSignalEvent): Boolean {
        val now = clockMs()
        if (now - event.occurredAtMs > staleAfterMs) {
            return false
        }
        val key = "${event.signalType}:${event.target.lowercase()}"
        val lastAt = lastEmittedByKey[key]
        if (lastAt != null && (event.occurredAtMs - lastAt) < bounceWindowMs) {
            return false
        }
        lastEmittedByKey[key] = event.occurredAtMs
        if (transport.sendSignal(event)) {
            return true
        }
        pendingQueue.addLast(event)
        return false
    }
}
