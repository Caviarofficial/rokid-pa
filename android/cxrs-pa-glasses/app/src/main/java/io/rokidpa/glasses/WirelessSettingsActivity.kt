package io.rokidpa.glasses

import android.app.Activity
import android.content.Intent
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.widget.TextView
import com.rokid.cxr.CXRServiceBridge
import com.rokid.cxr.Caps
import java.net.Inet4Address

/** Reads this device's connection state and opens the stock developer settings. */
class WirelessSettingsActivity : Activity() {
    private val handler = Handler(Looper.getMainLooper())
    private val link by lazy { CXRServiceBridge() }
    private lateinit var message: TextView
    private var attempts = 0
    private val report = object : Runnable {
        override fun run() {
            val cm = getSystemService(ConnectivityManager::class.java)
            val address = cm.allNetworks.firstNotNullOfOrNull { network ->
                val wifi = cm.getNetworkCapabilities(network)?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true
                if (wifi) cm.getLinkProperties(network)?.linkAddresses?.map { it.address }
                    ?.firstOrNull { it is Inet4Address }?.hostAddress else null
            } ?: "none"
            val developer = readSetting("development_settings_enabled")
            val wireless = readSetting("adb_wifi_enabled")
            runCatching {
                link.sendMessage("rk_custom_key", Caps().apply {
                    write("pa.debug.wireless")
                    write("wifi=$address dev=$developer adb=$wireless")
                    write("settings")
                    write(attempts.toString())
                })
            }
            if (++attempts < 8) handler.postDelayed(this, 1200)
        }
    }

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        message = TextView(this).apply { text = "正在打开眼镜开发者设置" }
        setContentView(message)
        handler.post(report)
        handler.postDelayed({
            val opened = runCatching { startActivity(Intent(Settings.ACTION_APPLICATION_DEVELOPMENT_SETTINGS)) }.isSuccess
            if (!opened) runCatching { startActivity(Intent(Settings.ACTION_SETTINGS)) }
                .onFailure { message.text = "眼镜系统未提供开发者设置入口" }
        }, 2900)
    }

    private fun readSetting(name: String): Int = runCatching {
        Settings.Global.getInt(contentResolver, name, -1)
    }.getOrDefault(-1)

    override fun onDestroy() {
        handler.removeCallbacksAndMessages(null)
        super.onDestroy()
    }
}
