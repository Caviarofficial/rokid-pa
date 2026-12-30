package com.rokid.cxrlsample.activities.pa

import android.content.Context
import android.os.Handler
import android.os.Looper
import com.rokid.cxr.Caps
import com.rokid.cxr.link.CXRLink
import com.rokid.cxr.link.callbacks.ICXRLinkCbk
import com.rokid.cxr.link.callbacks.ICustomCmdCbk
import com.rokid.cxr.link.callbacks.IGlassAppCbk
import com.rokid.cxr.link.utils.CxrDefs
import com.rokid.cxr.link.utils.GlassInfo

/** Temporarily opens the on-glasses action card over the SDK's CUSTOMAPP channel. */
internal class PaPhysicalKeySession(
    context: Context,
    private val nonce: String,
    private val gesture: String,
    private val title: String,
    private val report: (String) -> Unit,
) {
    private val main = Handler(Looper.getMainLooper())
    private val link = CXRLink(context.applicationContext)
    private var readyToArm = false
    private var launching = false
    private var armed = false
    private var finished = false
    private val armAttempts = object : Runnable {
        override fun run() {
            if (armed || finished) return
            runCatching {
                link.sendCustomCmd("rk_custom_client", Caps().apply {
                    write("pa.key.arm")
                    write(nonce)
                    write(gesture)
                    write(title)
                })
            }
            main.postDelayed(this, 500)
        }
    }
    private val appCallbacks = object : IGlassAppCbk {
        override fun onOpenAppResult(success: Boolean) = onMain {
            if (!success) finish("unavailable")
        }
        override fun onGlassAppResume(active: Boolean) = onMain {
            if (!active && armed) finish("closed")
        }
        override fun onInstallAppResult(success: Boolean) {}
        override fun onUnInstallAppResult(success: Boolean) {}
        override fun onStopAppResult(success: Boolean) {}
        override fun onQueryAppResult(installed: Boolean) {}
    }

    fun connect(token: String) {
        try {
            link.configCXRSession(CxrDefs.CXRSession(CxrDefs.CXRSessionType.CUSTOMAPP, "io.rokidpa.glasses"))
            link.setCXRLinkCbk(object : ICXRLinkCbk {
                override fun onCXRLConnected(connected: Boolean) = onMain {
                    if (!connected && launching) finish("unavailable")
                    else if (connected && link.isGlassBtConnected()) launch()
                }
                override fun onGlassBtConnected(connected: Boolean) = onMain {
                    if (connected) launch() else if (armed) finish("closed")
                }
                override fun onGlassDeviceInfo(info: GlassInfo) {}
                override fun onGlassWearingStatus(wearing: Boolean) {}
                override fun onGlassAiAssistStart() = onMain { finish("closed") }
                override fun onGlassAiAssistStop() {}
                override fun onGlassAiInterrupt(interruptWake: Boolean) {}
                override fun onGlassLauncherResume() = onMain { if (armed) finish("closed") }
            })
            link.setCXRCustomCmdCbk(object : ICustomCmdCbk {
                override fun onCustomCmdResult(key: String?, payload: ByteArray?) {
                    if (key != "rk_custom_key" || payload == null || payload.size > 1024) return
                    val fields = runCatching {
                        val caps = Caps.fromBytes(payload) ?: return
                        if (caps.size() != 4) return
                        caps.at(0).string to caps.at(1).string
                    }.getOrNull() ?: return
                    onMain {
                        val (type, value) = fields
                        when {
                            type == "pa.glasses.ready" && launching && !readyToArm -> {
                                readyToArm = true
                                armAttempts.run()
                            }
                            type == "pa.key.armed" && value == nonce && readyToArm && !armed -> {
                                armed = true
                                main.removeCallbacks(armAttempts)
                                report("armed")
                            }
                            type == "pa.key.action" && value == "$nonce:$gesture" && armed -> finish(gesture)
                        }
                    }
                }
            })
            main.postDelayed({ finish("timeout") }, 17_000)
            if (!link.connect(token)) finish("unavailable")
        } catch (_: Exception) {
            finish("unavailable")
        }
    }

    private fun launch() {
        if (!launching) {
            launching = true
            runCatching { link.appStart("io.rokidpa.glasses.MainActivity", appCallbacks) }
                .onFailure { finish("unavailable") }
        }
    }

    private fun onMain(block: () -> Unit) {
        main.post { if (!finished) block() }
    }

    fun finish(result: String = "closed") {
        if (finished) return
        finished = true
        main.removeCallbacksAndMessages(null)
        if (launching) runCatching { link.appStop(appCallbacks) }
        main.postDelayed({
            runCatching { link.disconnect() }
            report(result)
        }, if (launching) 450 else 0)
    }
}
