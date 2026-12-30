package io.rokidpa.glasses

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class PhysicalGestureGateTest {
    @Test
    fun doublePressConsumesBothAliasesOnce() {
        val gate = PhysicalGestureGate()
        gate.receive("sprite.down", 10)
        gate.receive("sprite.up", 45)
        gate.receive("sprite.down", 140)
        gate.receive("sprite.up", 190)

        assertNull(gate.receive("legacy.single", 210))
        assertEquals("double", gate.receive("legacy.double", 380))
        assertNull(gate.receive("glass3.double", 381))
        assertNull(gate.receive("legacy.double", 395))
    }

    @Test
    fun newPairCanProduceAnotherDouble() {
        val gate = PhysicalGestureGate()
        for (start in listOf(10L, 300L)) {
            gate.receive("sprite.down", start)
            gate.receive("sprite.down", start + 80)
            assertEquals("double", gate.receive("legacy.double", start + 150))
        }
    }

    @Test
    fun singleAndLongDoNotAlsoEmitOnRelease() {
        val gate = PhysicalGestureGate()
        gate.receive("sprite.down", 10)
        assertEquals("single", gate.receive("glass3.single", 80))
        assertNull(gate.receive("legacy.single", 85))
        gate.receive("sprite.down", 100)
        assertEquals("long", gate.receive("sprite.long", 2100))
        gate.receive("sprite.up", 2300)
        assertNull(gate.receive("legacy.single", 2310))
    }

    @Test
    fun expiredOrClosedSceneDiscardsPressSequence() {
        val gate = PhysicalGestureGate()
        gate.receive("sprite.down", 10)
        assertNull(gate.receive("legacy.single", 900))
        gate.receive("sprite.down", 1000)
        gate.reset()
        assertNull(gate.receive("legacy.single", 1050))
    }
}
