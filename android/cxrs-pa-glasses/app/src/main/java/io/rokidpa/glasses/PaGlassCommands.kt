package io.rokidpa.glasses

import com.rokid.cxr.CXRServiceBridge
import com.rokid.cxr.Caps
import io.rokidpa.camera.PaCameraWire

/** The vendor channel permits one subscription per topic in this process. */
internal object PaGlassCommands {
    val bridge by lazy { CXRServiceBridge() }
    @Volatile var camera: ((Caps) -> Unit)? = null
    @Volatile var keys: ((Caps) -> Unit)? = null
    private var listening = false

    @Synchronized fun listen(): Boolean {
        if (listening) return true
        listening = bridge.subscribe(PaCameraWire.PHONE_TO_GLASSES, object : CXRServiceBridge.MsgCallback {
            override fun onReceive(name: String?, args: Caps?, bytes: ByteArray?) {
                val value = args ?: return
                val type = runCatching { value.at(0).string }.getOrNull() ?: return
                if (type.startsWith("pa.camera.")) camera?.invoke(value)
                else if (type == "pa.key.arm") keys?.invoke(value)
            }
        }) == 0
        return listening
    }
}
