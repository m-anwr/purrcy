package ai.purrcy.companion.context

import ai.purrcy.companion.auth.AuthenticatedJsonClient
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.time.Instant

/**
 * Authenticated HTTP transport delivering discrete Context Signals to
 * `POST /api/device/events/context-signal` on the Host Node (ADR-0024).
 */
class HttpContextSignalTransport(
    private val client: AuthenticatedJsonClient,
) : ContextSignalTransport {

    override fun sendSignal(event: ContextSignalEvent): Boolean {
        val body = formatPayload(event)
        return runBlocking {
            client.postJsonWithAuthRetry(CONTEXT_SIGNAL_PATH, body)
        }
    }

    companion object {
        const val CONTEXT_SIGNAL_PATH = "/api/device/events/context-signal"

        fun formatPayload(event: ContextSignalEvent): String = buildJsonObject {
            put("signal_type", event.signalType)
            put("target", event.target)
            put("occurred_at", Instant.ofEpochMilli(event.occurredAtMs).toString())
        }.toString()
    }
}

/**
 * Placeholder [GeofenceRegistrar] used until native Android geofence registration
 * is wired; Bluetooth and call-state signals do not require geofences.
 */
object NoOpGeofenceRegistrar : GeofenceRegistrar {
    override fun registerGeofences(places: List<SavedPlace>) = Unit
    override fun clearGeofences() = Unit
}
