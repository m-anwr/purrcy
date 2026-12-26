package ai.purrcy.companion.service

import kotlin.math.min
import kotlin.math.roundToLong
import kotlin.random.Random

/**
 * Exponential reconnect backoff (default 2s → 60s cap) with symmetric bounded jitter.
 */
class ReconnectBackoff(
    private val initialDelayMs: Long = DEFAULT_INITIAL_DELAY_MS,
    private val maxDelayMs: Long = DEFAULT_MAX_DELAY_MS,
    private val jitterRatio: Double = DEFAULT_JITTER_RATIO,
    private val randomFraction: () -> Double = { Random.nextDouble() },
) {
    private var attempt: Int = 0

    init {
        require(initialDelayMs > 0L) { "initialDelayMs must be positive" }
        require(maxDelayMs >= initialDelayMs) { "maxDelayMs must be >= initialDelayMs" }
        require(jitterRatio in 0.0..1.0) { "jitterRatio must be in [0.0, 1.0]" }
    }

    @Synchronized
    fun nextDelayMs(): Long {
        val shift = min(attempt, MAX_SHIFT)
        val rawBase = if (shift >= 62) maxDelayMs else {
            val factor = 1L shl shift
            if (initialDelayMs > maxDelayMs / factor) maxDelayMs else initialDelayMs * factor
        }
        val base = min(rawBase, maxDelayMs)
        attempt++

        if (jitterRatio == 0.0) {
            return base
        }
        val fraction = randomFraction().coerceIn(0.0, 1.0)
        val multiplier = 1.0 - jitterRatio + (2.0 * jitterRatio * fraction)
        return (base * multiplier).roundToLong().coerceIn(1L, maxDelayMs)
    }

    @Synchronized
    fun reset() {
        attempt = 0
    }

    companion object {
        const val DEFAULT_INITIAL_DELAY_MS = 2_000L
        const val DEFAULT_MAX_DELAY_MS = 60_000L
        const val DEFAULT_JITTER_RATIO = 0.2
        private const val MAX_SHIFT = 30
    }
}
