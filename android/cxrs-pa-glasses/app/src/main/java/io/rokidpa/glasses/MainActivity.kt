package io.rokidpa.glasses

import android.app.Activity
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.graphics.Color
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.view.Gravity
import android.view.KeyEvent
import android.view.WindowManager
import android.widget.TextView
import com.rokid.cxr.CXRServiceBridge
import com.rokid.cxr.Caps
import java.util.UUID

class MainActivity : Activity() {
    private val bridge get() = PaGlassCommands.bridge
    private lateinit var status: TextView
    private val session = UUID.randomUUID().toString()
    private var sequence = 0
    private val gestureGate = PhysicalGestureGate()
    private val main = Handler(Looper.getMainLooper())
    private var visible = false
    private var arm: Arm? = null
    private data class Arm(val nonce: String, val gesture: String)
    private val expire = Runnable {
        arm = null
        gestureGate.reset()
        status.text = "按键操作已结束"
    }
    private val gestures = mapOf(
        "com.android.action.ACTION_SPRITE_BUTTON_CLICK" to "legacy.single",
        "com.android.action.ACTION_SPRITE_BUTTON_DOUBLE_CLICK" to "legacy.double",
        "com.android.action.ACTION_SPRITE_BUTTON_LONG_PRESS" to "sprite.long",
        "com.android.action.ACTION_SPRITE_BUTTON_DOWN" to "sprite.down",
        "com.android.action.ACTION_SPRITE_BUTTON_UP" to "sprite.up",
        "com.rokid.glass3.action.button.CLICK" to "glass3.single",
        "com.rokid.glass3.action.button.DOUBLE_CLICK" to "glass3.double",
    )

    private val receiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            val event = gestures[intent.action] ?: return
            send("pa.key.route", "$event:ordered=$isOrderedBroadcast:observer=true")
        }
    }

    private val privilegedReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            val event = gestures[intent.action] ?: return
            val active = arm ?: return
            if (!isOrderedBroadcast) return
            abortBroadcast()
            sequence++
            if (gestureGate.receive(event) != active.gesture) return
            // Keep consuming stray release or alias broadcasts until the phone closes the scene.
            arm = active.copy(gesture = "")
            status.text = "正在处理"
            send("pa.key.action", "${active.nonce}:${active.gesture}")
        }
    }

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON or WindowManager.LayoutParams.FLAG_FULLSCREEN)
        status = TextView(this).apply {
            text = "PA 镜腿验证\n等待按键"
            textSize = 26f
            gravity = Gravity.CENTER
            setTextColor(Color.GREEN)
            setBackgroundColor(Color.BLACK)
        }
        setContentView(status)
        runCatching {
            PaGlassCommands.keys = onKey@{ values ->
                    val fields = runCatching {
                        if (values.size() != 4) return@onKey
                        (0..3).map { values.at(it).string.orEmpty() }
                    }.getOrNull() ?: return@onKey
                    val (type, nonce, gesture, title) = fields
                    if (type != "pa.key.arm" || !nonce.matches(Regex("[a-f0-9-]{36}")) ||
                        gesture !in setOf("single", "double")) return@onKey
                    main.post {
                        if (!visible || arm != null) return@post
                        arm = Arm(nonce, gesture)
                        gestureGate.reset()
                        val instruction = if (gesture == "single") "单击确认" else "双击稍后"
                        status.text = "$instruction\n${title.take(40)}"
                        main.postDelayed(expire, 14_000)
                        send("pa.key.armed", nonce)
                    }
            }
            check(PaGlassCommands.listen())
            bridge.setStatusListener(object : CXRServiceBridge.StatusListener {
                override fun onConnected(name: String?, id: String?, status: Int) {
                    runOnUiThread { send("pa.glasses.ready", "foreground") }
                }
                override fun onDisconnected() {}
                override fun onConnecting(name: String?, id: String?, state: Int) {}
                override fun onARTCStatus(value: Float, ok: Boolean) {}
                override fun onRokidAccountChanged(account: String?) {}
            })
        }.onFailure { Log.w("PaGlasses", "Cannot connect CXR", it) }
    }

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        if ((event.action == KeyEvent.ACTION_DOWN || event.action == KeyEvent.ACTION_UP) &&
            (event.repeatCount == 0 || event.isLongPress)) {
            val phase = if (event.action == KeyEvent.ACTION_UP) "u" else "d"
            val held = (event.eventTime - event.downTime).coerceIn(0, 9999)
            send("pa.key.observed", "$phase:${event.keyCode}:$held")
        }
        return super.dispatchKeyEvent(event)
    }

    private fun send(type: String, event: String) {
        runCatching {
            bridge.sendMessage("rk_custom_key", Caps().apply {
                write(type)
                write(event)
                write(session)
                write(sequence.toString())
            })
        }.onFailure { Log.w("PaGlasses", "Cannot send CXR event", it) }
    }

    override fun onStart() {
        super.onStart()
        visible = true
        val filter = IntentFilter().apply {
            gestures.keys.forEach(::addAction)
            priority = 100
        }
        val restrictedFilter = IntentFilter(filter).apply { priority = 999 }
        runCatching {
            val permission = "android.permission.DEVICE_POWER"
            if (Build.VERSION.SDK_INT >= 33) {
                registerReceiver(privilegedReceiver, restrictedFilter, permission, null, Context.RECEIVER_EXPORTED)
            } else {
                registerReceiver(privilegedReceiver, restrictedFilter, permission, null)
            }
        }.onFailure { Log.w("PaGlasses", "Cannot register privileged listener", it) }
        runCatching {
            if (Build.VERSION.SDK_INT >= 33) {
                registerReceiver(receiver, filter, Context.RECEIVER_EXPORTED)
            } else {
                registerReceiver(receiver, filter)
            }
        }.onFailure { Log.w("PaGlasses", "Cannot register button listener", it) }
    }

    override fun onDestroy() {
        PaGlassCommands.keys = null
        super.onDestroy()
    }

    override fun onStop() {
        visible = false
        arm = null
        main.removeCallbacks(expire)
        runCatching { unregisterReceiver(receiver) }
        runCatching { unregisterReceiver(privilegedReceiver) }
        gestureGate.reset()
        super.onStop()
    }
}
