package io.rokidpa.camera

import android.util.Base64
import com.rokid.cxr.Caps
import java.security.MessageDigest
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/** Authenticated, bounded messages on the paired Rokid custom-command channel. */
internal class PaCameraWire(secret: String) {
    data class Packet(val type: String, val id: String, val content: String)

    private val key = SecretKeySpec(secret.toByteArray(Charsets.UTF_8), "HmacSHA256")

    fun encode(type: String, id: String, content: String = ""): Caps = Caps().apply {
        write(type)
        write(id)
        write(content)
        write(Base64.encodeToString(sign(type, id, content), Base64.NO_WRAP))
    }

    fun decode(caps: Caps): Packet? = runCatching {
        if (caps.size() != 4) return null
        val type = caps.at(0).string ?: return null
        val id = caps.at(1).string ?: return null
        val content = caps.at(2).string ?: return null
        val auth = caps.at(3).string ?: return null
        if (type !in commands || !id.matches(identifier) || content.length > 3100 || auth.length != 44) return null
        val expected = sign(type, id, content)
        if (!MessageDigest.isEqual(expected, Base64.decode(auth, Base64.NO_WRAP))) return null
        Packet(type, id, content)
    }.getOrNull()

    private fun sign(type: String, id: String, content: String): ByteArray =
        Mac.getInstance("HmacSHA256").apply { init(key) }
            .doFinal("pa-camera-v1\n$type\n$id\n$content".toByteArray(Charsets.UTF_8))

    companion object {
        val identifier = Regex("[a-f0-9]{32}")
        const val PHONE_TO_GLASSES = "rk_custom_client"
        const val GLASSES_TO_PHONE = "rk_custom_key"
        const val MAX_FRAME = 196_608
        const val CHUNK = 1800
        private val commands = setOf("pa.camera.ping", "pa.camera.pong", "pa.camera.capture",
            "pa.camera.chunk", "pa.camera.ack", "pa.camera.failed")
    }
}
