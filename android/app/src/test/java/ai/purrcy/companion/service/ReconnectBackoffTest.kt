package ai.purrcy.companion.service

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ReconnectBackoffTest {

    @Test
    fun `exponential backoff grows from 2s to 60s cap when jitter is neutral`() {
        val backoff = ReconnectBackoff(
            initialDelayMs = 2_000L,
            maxDelayMs = 60_000L,
            jitterRatio = 0.2,
            randomFraction = { 0.5 },
        )

        assertEquals(2_000L, backoff.nextDelayMs())
        assertEquals(4_000L, backoff.nextDelayMs())
        assertEquals(8_000L, backoff.nextDelayMs())
        assertEquals(16_000L, backoff.nextDelayMs())
        assertEquals(32_000L, backoff.nextDelayMs())
        assertEquals(60_000L, backoff.nextDelayMs())
        assertEquals(60_000L, backoff.nextDelayMs())
    }

    @Test
    fun `jitter stays within configured bounds and never exceeds 60s cap`() {
        val minJitter = ReconnectBackoff(
            initialDelayMs = 2_000L,
            maxDelayMs = 60_000L,
            jitterRatio = 0.25,
            randomFraction = { 0.0 },
        )
        assertEquals(1_500L, minJitter.nextDelayMs())

        val maxJitter = ReconnectBackoff(
            initialDelayMs = 2_000L,
            maxDelayMs = 60_000L,
            jitterRatio = 0.25,
            randomFraction = { 0.999999 },
        )
        assertTrue(maxJitter.nextDelayMs() in 2_499L..2_500L)

        // Advance past cap and verify cap is strictly respected even with max jitter
        repeat(10) { maxJitter.nextDelayMs() }
        assertTrue(maxJitter.nextDelayMs() <= 60_000L)
    }

    @Test
    fun `reset restarts backoff from initial delay`() {
        val backoff = ReconnectBackoff(
            initialDelayMs = 2_000L,
            maxDelayMs = 60_000L,
            jitterRatio = 0.0,
        )

        assertEquals(2_000L, backoff.nextDelayMs())
        assertEquals(4_000L, backoff.nextDelayMs())
        assertEquals(8_000L, backoff.nextDelayMs())

        backoff.reset()
        assertEquals(2_000L, backoff.nextDelayMs())
    }
}
