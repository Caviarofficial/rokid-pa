package com.rokid.cxrlsample.activities.pa

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Base64
import android.util.Log
import com.rokid.cxr.Caps
import com.rokid.cxr.link.CXRLink
import com.rokid.cxr.link.callbacks.ICXRLinkCbk
import com.rokid.cxr.link.callbacks.ICustomCmdCbk
import com.rokid.cxr.link.utils.CxrDefs
import com.rokid.cxr.link.utils.GlassInfo
import io.rokidpa.camera.PaCameraWire
import java.io.ByteArrayOutputStream
import java.util.UUID

/** Keeps the camera command channel separate from reminders and never opens an eye scene. */
internal class PaNativeCameraRelay(
    context: Context,
    secret: String,
    private val reportReady: () -> Unit,
) {
    private val main = Handler(Looper.getMainLooper())
    private val app = context.applicationContext
    private val wire = PaCameraWire(secret)
    private var link: CXRLink? = null
    private var token = ""
    private var challenge: String? = null
    private var readyAt = 0L
    private var lastConnect = 0L
    private var lastPulse = Long.MIN_VALUE
    private var current: Capture? = null
    private var completed: Pair<String, Int>? = null
    private var completeAt = 0L
    private val timeout = Runnable { finish(null, "no_frame") }

    private class Capture(val id: String, val finish: (ByteArray?, String) -> Unit) {
        val frame = ByteArrayOutputStream()
        var next = 0
        var count = 0
        var sent = false
    }

    fun tick(authorizedToken: String) {
        val now = SystemClock.elapsedRealtime()
        if (link != null && token != authorizedToken) stop()
        if (link == null) {
            if (lastConnect == 0L || now - lastConnect >= 8000) open(authorizedToken, now)
            return
        }
        if (now - readyAt >= 25_000 && now - lastConnect >= 25_000) {
            stop()
            open(authorizedToken, now)
            return
        }
        if (lastPulse == Long.MIN_VALUE || now - lastPulse >= 5000) ping()
    }

    fun capture(id: String, result: (ByteArray?, String) -> Unit): Boolean {
        if (link == null || current != null) return false
        val capture = Capture(id, result)
        current = capture
        main.postDelayed(timeout, 23_000)
        if (readyAt > 0L && SystemClock.elapsedRealtime() - readyAt < 15_000) dispatch(capture)
        else ping()
        return true
    }

    private fun dispatch(capture: Capture) {
        if (capture.sent) return
        capture.sent = true
        // Never resend the capture command: chunk acknowledgements, rather than shutter requests, are retryable.
        if (!send("pa.camera.capture", capture.id, (System.currentTimeMillis() / 1000 + 23).toString()))
            finish(null, "unavailable")
    }

    private fun open(authorizedToken: String, now: Long) {
        lastConnect = now
        token = authorizedToken
        val client = CXRLink(app)
        link = client
        runCatching {
            client.configCXRSession(CxrDefs.CXRSession(CxrDefs.CXRSessionType.CUSTOMAPP, "io.rokidpa.glasses"))
            client.setCXRLinkCbk(object : ICXRLinkCbk {
                override fun onCXRLConnected(connected: Boolean) = changed(client, connected)
                override fun onGlassBtConnected(connected: Boolean) = changed(client, connected)
                override fun onGlassDeviceInfo(info: GlassInfo) {}
                override fun onGlassWearingStatus(wearing: Boolean) {}
                override fun onGlassAiAssistStart() {}
                override fun onGlassAiAssistStop() {}
                override fun onGlassAiInterrupt(interruptWake: Boolean) {}
                override fun onGlassLauncherResume() {}
            })
            client.setCXRCustomCmdCbk(object : ICustomCmdCbk {
                override fun onCustomCmdResult(key: String?, payload: ByteArray?) {
                    if (key != PaCameraWire.GLASSES_TO_PHONE || payload == null || payload.size > 4096) return
                    val caps = runCatching { Caps.fromBytes(payload) }.getOrNull() ?: return
                    val kind = runCatching { caps.at(0).string }.getOrNull()
                    if (kind == "pa.debug.camera") {
                        val stage = runCatching { caps.at(1).string }.getOrNull()
                        if (stage in setOf("awaiting_phone", "subscribe_failed", "phone_connected",
                                "requesting_permission", "permission_denied", "service_not_started",
                                "camera_service_permission_denied", "service_start_rejected"))
                            Log.i("PaCameraRelay", "glasses camera setup: $stage")
                        return
                    }
                    val packet = wire.decode(caps) ?: return
                    main.post { if (link === client) receive(packet) }
                }
            })
            check(client.connect(authorizedToken))
        }.onFailure { stop() }
    }

    private fun changed(client: CXRLink, connected: Boolean) {
        main.post {
            if (link !== client) return@post
            if (connected) ping()
            else {
                readyAt = 0
                challenge = null
                finish(null, "unavailable")
            }
        }
    }

    private fun ping() {
        if (current?.sent == true) return
        val id = UUID.randomUUID().toString().replace("-", "")
        lastPulse = SystemClock.elapsedRealtime()
        challenge = id
        send("pa.camera.ping", id)
    }

    private fun receive(packet: PaCameraWire.Packet) {
        if (packet.type == "pa.camera.pong" && packet.id == challenge) {
            challenge = null
            val previous = readyAt
            readyAt = SystemClock.elapsedRealtime()
            if (previous == 0L) Log.i("PaCameraRelay", "glasses camera service reachable")
            current?.let(::dispatch)
            reportReady()
            return
        }
        val active = current
        if (active == null || active.id != packet.id) {
            val last = completed
            if (packet.type == "pa.camera.chunk" && last?.first == packet.id &&
                SystemClock.elapsedRealtime() - completeAt < 3000 && packet.content.substringBefore(':') == last.second.toString())
                send("pa.camera.ack", packet.id, last.second.toString())
            return
        }
        if (packet.type == "pa.camera.failed") {
            val stage = packet.content.takeIf { it.matches(Regex("[a-z0-9_]{1,48}")) } ?: "unspecified"
            Log.w("PaCameraRelay", "glasses camera failed stage=$stage")
            finish(null, "no_frame")
            return
        }
        if (packet.type != "pa.camera.chunk") return
        val fields = packet.content.split(':', limit = 3)
        if (fields.size != 3) return
        val index = fields[0].toIntOrNull() ?: return
        val count = fields[1].toIntOrNull() ?: return
        if (count !in 1..110 || index !in 0 until count || (active.count != 0 && active.count != count)) return
        if (index < active.next) {
            send("pa.camera.ack", packet.id, index.toString())
            return
        }
        if (index != active.next) return
        val bytes = runCatching { Base64.decode(fields[2], Base64.NO_WRAP) }.getOrNull() ?: return
        if (bytes.size !in 1..PaCameraWire.CHUNK || (index < count - 1 && bytes.size != PaCameraWire.CHUNK) ||
            active.frame.size() + bytes.size > PaCameraWire.MAX_FRAME) return
        active.count = count
        active.frame.write(bytes)
        active.next++
        send("pa.camera.ack", packet.id, index.toString())
        if (active.next == count) {
            completed = active.id to index
            completeAt = SystemClock.elapsedRealtime()
            Log.i("PaCameraRelay", "received one glasses JPEG in $count chunks")
            finish(active.frame.toByteArray(), "no_frame")
        }
    }

    private fun send(type: String, id: String, content: String = ""): Boolean {
        val client = link ?: return false
        return runCatching { client.sendCustomCmd(PaCameraWire.PHONE_TO_GLASSES, wire.encode(type, id, content)) }.isSuccess
    }

    private fun finish(bytes: ByteArray?, reason: String) {
        val capture = current ?: return
        current = null
        main.removeCallbacks(timeout)
        capture.finish(bytes, reason)
    }

    fun stop() {
        val client = link
        link = null
        challenge = null
        readyAt = 0
        lastPulse = Long.MIN_VALUE
        completed = null
        finish(null, "unavailable")
        if (client != null) runCatching { client.disconnect() }
    }
}
