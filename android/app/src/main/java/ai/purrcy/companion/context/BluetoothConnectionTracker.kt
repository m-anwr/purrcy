package ai.purrcy.companion.context

import java.util.concurrent.ConcurrentHashMap

/**
 * Thread-safe tracker of currently connected Bluetooth devices observed via
 * ACL broadcasts, merged with any live OS snapshot names (such as AudioManager
 * Bluetooth outputs).
 */
class BluetoothConnectionTracker {
    private val connectedByAddress = ConcurrentHashMap<String, String>()

    fun onConnected(address: String?, name: String?) {
        val key = address?.trim()?.uppercase()?.takeIf { it.isNotEmpty() } ?: return
        val label = name?.trim()?.takeIf { it.isNotEmpty() } ?: key
        connectedByAddress[key] = label
    }

    fun onDisconnected(address: String?) {
        val key = address?.trim()?.uppercase()?.takeIf { it.isNotEmpty() } ?: return
        connectedByAddress.remove(key)
    }

    fun clear() {
        connectedByAddress.clear()
    }

    /**
     * Returns deduplicated, case-insensitively sorted connected Bluetooth device names,
     * merging live ACL-tracked devices with any additional names observed from OS snapshots.
     */
    fun connectedDeviceNames(additionalNames: Collection<String> = emptyList()): List<String> {
        val seenLower = LinkedHashSet<String>()
        val result = mutableListOf<String>()
        for (raw in connectedByAddress.values + additionalNames) {
            val cleaned = raw.trim()
            if (cleaned.isEmpty()) continue
            if (seenLower.add(cleaned.lowercase())) {
                result.add(cleaned)
            }
        }
        return result.sortedBy { it.lowercase() }
    }
}
