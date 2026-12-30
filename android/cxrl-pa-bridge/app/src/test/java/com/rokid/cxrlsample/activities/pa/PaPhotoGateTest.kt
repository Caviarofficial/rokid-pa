package com.rokid.cxrlsample.activities.pa

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PaPhotoGateTest {
    @Test fun retryWaitsForLateTerminalAndOnlyDeliversTheNextPhoto() {
        val gate = PaPhotoGate()
        assertTrue(gate.begin())
        assertFalse(gate.begin())
        gate.abandon()
        assertEquals(PaPhotoGate.State.DRAINING, gate.state)
        assertFalse(gate.begin())
        assertFalse(gate.terminal(0))
        assertTrue(gate.begin())
        assertTrue(gate.terminal(0))
        assertFalse(gate.terminal(0))
    }

    @Test fun missingTerminalRecoversAndOldSessionCannotCompleteNewPhoto() {
        val gate = PaPhotoGate()
        gate.newSession(1)
        assertTrue(gate.begin())
        gate.abandon()
        gate.newSession(2)
        assertTrue(gate.begin())
        assertFalse(gate.terminal(1))
        assertEquals(PaPhotoGate.State.CAPTURING, gate.state)
        assertTrue(gate.terminal(2))
    }
}
