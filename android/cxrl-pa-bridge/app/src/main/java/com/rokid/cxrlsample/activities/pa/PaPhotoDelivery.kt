package com.rokid.cxrlsample.activities.pa

/** After a missing terminal callback, a frame needs user review before it can be attached. */
internal class PaPhotoDelivery {
    enum class Result { ATTACH, REVIEW, DUPLICATE }
    private val seen = ArrayDeque<String>()
    private var uncertain = false
    val requiresReview get() = uncertain

    fun lostTerminal() { uncertain = true }

    fun receive(digest: String): Result {
        if (digest in seen) return Result.DUPLICATE
        if (seen.size == 8) seen.removeFirst()
        seen.addLast(digest)
        return if (uncertain) Result.REVIEW else Result.ATTACH
    }
}
