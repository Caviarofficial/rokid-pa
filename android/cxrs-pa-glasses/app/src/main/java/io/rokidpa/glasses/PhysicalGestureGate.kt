package io.rokidpa.glasses

/** A firmware gesture is accepted once for the corresponding physical press sequence. */
internal class PhysicalGestureGate {
    private var presses = 0
    private var lastPressAt: Long? = null

    fun receive(event: String, now: Long = android.os.SystemClock.elapsedRealtime()): String? {
        val maxAge = if (event == "sprite.long" || event == "sprite.up") 3500 else 850
        if (lastPressAt?.let { now - it > maxAge } != false) reset()
        if (event == "sprite.down") {
            presses = (presses + 1).coerceAtMost(2)
            lastPressAt = now
            return null
        }
        val gesture = when (event) {
            "glass3.single", "legacy.single" -> "single"
            "glass3.double", "legacy.double" -> "double"
            "sprite.long" -> "long"
            else -> return null
        }
        if (presses != (if (gesture == "double") 2 else 1)) return null
        reset()
        return gesture
    }

    fun reset() {
        presses = 0
        lastPressAt = null
    }
}
