package com.rokid.cxrlsample.activities.pa

/** CXR-L 1.1.2 reports terminal callbacks without a request ID. */
internal class PaPhotoGate {
    enum class State { READY, CAPTURING, DRAINING }

    var state = State.READY
        private set
    private var session = 0

    fun newSession(generation: Int) {
        session = generation
        state = State.READY
    }

    fun begin(): Boolean {
        if (state != State.READY) return false
        state = State.CAPTURING
        return true
    }

    fun abandon() {
        if (state == State.CAPTURING) state = State.DRAINING
    }

    fun terminal(generation: Int): Boolean {
        if (generation != session) return false
        val deliver = state == State.CAPTURING
        state = State.READY
        return deliver
    }
}
