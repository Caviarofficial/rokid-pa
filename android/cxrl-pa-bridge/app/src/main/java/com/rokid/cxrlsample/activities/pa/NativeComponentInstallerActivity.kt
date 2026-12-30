package com.rokid.cxrlsample.activities.pa

import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.os.Bundle
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.widget.TextView
import androidx.activity.ComponentActivity
import androidx.activity.viewModels
import com.rokid.cxrlsample.R
import com.rokid.cxrlsample.activities.customAppType.CustomAppTypeViewModel

/** Declared only in the lab APK and protected by the Android shell's DUMP permission. */
class NativeComponentInstallerActivity : ComponentActivity() {
    private val bridge by viewModels<CustomAppTypeViewModel>()
    private val main = Handler(Looper.getMainLooper())
    private lateinit var label: TextView
    private var bound = false
    private val connected = object : ServiceConnection {
        override fun onServiceDisconnected(name: ComponentName) = Unit

        override fun onServiceConnected(name: ComponentName, binder: IBinder) {
            val service = (binder as? PaBackgroundService.LocalBinder)?.service
            val token = service?.glassesAuthorization()
            if (token.isNullOrBlank()) {
                label.text = "现有 PA 眼镜会话未就绪"
                return
            }
            bridge.init(this@NativeComponentInstallerActivity, token)
            main.post(object : Runnable {
                private var ticks = 0
                private var started = false
                override fun run() {
                    if (!started && bridge.connectSuccess.value) {
                        started = true
                        if (intent.getBooleanExtra("close_scene", false)) {
                            bridge.stopApp()
                            main.postDelayed({ finish() }, 1000)
                            return
                        }
                        if (intent.getBooleanExtra("open_only", false)) {
                            label.text = "正在启动已授权的眼镜相机服务"
                            bridge.openApp("io.rokidpa.glasses.CameraSetupActivity")
                            return
                        }
                        bridge.installApp()
                    }
                    if (started && bridge.installStatus.value == R.string.install_success) {
                        val wireless = intent.getBooleanExtra("wireless_setup", false)
                        label.text = if (wireless) "正在打开眼镜开发者设置" else "眼镜组件已安装，正在打开系统授权"
                        val page = if (wireless) "WirelessSettingsActivity" else "CameraSetupActivity"
                        bridge.openApp("io.rokidpa.glasses.$page")
                    } else if (++ticks >= 110 || bridge.installUncertain.value ||
                        (started && !bridge.installing.value && bridge.installStatus.value != R.string.install_pending)) {
                        label.text = "眼镜组件安装未确认"
                    } else main.postDelayed(this, 500)
                }
            })
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        label = TextView(this).apply { text = "正在安装 PA 眼镜相机组件" }
        setContentView(label)
        bound = bindService(Intent(this, PaBackgroundService::class.java), connected, Context.BIND_AUTO_CREATE)
    }

    override fun onDestroy() {
        main.removeCallbacksAndMessages(null)
        if (bound) unbindService(connected)
        super.onDestroy()
    }
}
