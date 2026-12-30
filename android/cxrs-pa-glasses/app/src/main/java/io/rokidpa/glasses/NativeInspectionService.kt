package io.rokidpa.glasses

import android.Manifest
import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.os.Bundle
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import android.util.Base64
import android.widget.TextView
import com.rokid.cxr.Caps
import io.rokidpa.camera.PaCameraWire
import java.io.ByteArrayOutputStream
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

/** One-time setup uses the platform's normal camera permission UI on the glasses. */
class CameraSetupActivity : Activity() {
    private lateinit var label: TextView
    private val main = Handler(Looper.getMainLooper())
    private val bridge get() = PaGlassCommands.bridge
    private var setupState = "checking"
    private var sequence = 0
    private val report = object : Runnable {
        override fun run() {
            val stage = if (setupState == "starting") NativeInspectionService.connectionState else setupState
            runCatching {
                bridge.sendMessage("rk_custom_key", Caps().apply {
                    write("pa.debug.camera")
                    write(stage)
                    write("camera")
                    write((++sequence).toString())
                })
            }
            if (sequence < 25) main.postDelayed(this, 1000)
        }
    }

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        label = TextView(this).apply { text = "正在检查 PA 眼镜相机授权" }
        setContentView(label)
        if (getString(R.string.pa_native_inspection_key).isBlank()) {
            label.text = "此眼镜包未配置目检联调"
            return
        }
        main.postDelayed(report, 250)
        if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) enableInspection()
        else if (state == null) {
            setupState = "requesting_permission"
            requestPermissions(arrayOf(Manifest.permission.CAMERA), 701)
        }
    }

    override fun onRequestPermissionsResult(code: Int, permissions: Array<String>, grants: IntArray) {
        super.onRequestPermissionsResult(code, permissions, grants)
        if (code != 701) return
        if (grants.firstOrNull() == PackageManager.PERMISSION_GRANTED) enableInspection()
        else {
            setupState = "permission_denied"
            label.text = "眼镜系统尚未授予 PA 相机权限"
        }
    }

    private fun enableInspection() {
        label.text = "相机权限已允许，正在连接手机"
        setupState = "starting"
        if (runCatching { startForegroundService(Intent(this, NativeInspectionService::class.java)) }.isFailure) {
            setupState = "service_start_rejected"
            label.text = "眼镜系统未启动 PA 后台服务"
            return
        }
        main.postDelayed(object : Runnable {
            private var waits = 0
            override fun run() {
                if (NativeInspectionService.online) {
                    finish()
                    return
                }
                if (++waits == 15) label.text = "正在等待手机后台连接"
                main.postDelayed(this, if (waits < 15) 1000 else 3000)
            }
        }, 1000)
    }

    override fun onDestroy() {
        main.removeCallbacksAndMessages(null)
        super.onDestroy()
    }
}

/** Captures and replies over the paired CXR channel without a network or foreground page. */
class NativeInspectionService : Service() {
    private val main = Handler(Looper.getMainLooper())
    private val bridge get() = PaGlassCommands.bridge
    private val worker = Executors.newSingleThreadExecutor()
    private val acknowledgements = ArrayBlockingQueue<Int>(4)
    private val seen = linkedMapOf<String, Long>()
    private var subscribed = false
    @Volatile private var requestId: String? = null
    private lateinit var wire: PaCameraWire

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, id: Int): Int {
        val key = getString(R.string.pa_native_inspection_key)
        if (key.isBlank() || checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            stopSelf()
            return START_NOT_STICKY
        }
        val notifications = getSystemService(NotificationManager::class.java)
        notifications.createNotificationChannel(NotificationChannel("pa-inspection", "PA 目检", NotificationManager.IMPORTANCE_LOW))
        val stop = PendingIntent.getService(this, 1, Intent(this, NativeInspectionService::class.java)
            .setAction("stop"), PendingIntent.FLAG_IMMUTABLE)
        try {
            startForeground(701, Notification.Builder(this, "pa-inspection")
                .setSmallIcon(android.R.drawable.ic_menu_camera).setContentTitle("PA 后台目检")
                .addAction(Notification.Action.Builder(null, "停止", stop).build()).build(),
                ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA)
        } catch (_: SecurityException) {
            connectionState = "camera_service_permission_denied"
            stopSelf()
            return START_NOT_STICKY
        }
        if (intent?.action == "stop") {
            stopSelf()
            return START_NOT_STICKY
        }
        if (!subscribed) {
            wire = PaCameraWire(key)
            PaGlassCommands.camera = receive@{ args ->
                val packet = wire.decode(args) ?: return@receive
                if (packet.type == "pa.camera.ack") {
                    if (packet.id == requestId) packet.content.toIntOrNull()?.let(acknowledgements::offer)
                } else main.post { receive(packet) }
            }
            subscribed = runCatching { PaGlassCommands.listen() }.getOrDefault(false)
            connectionState = if (subscribed) "awaiting_phone" else "subscribe_failed"
        }
        return START_NOT_STICKY
    }

    private fun receive(packet: PaCameraWire.Packet) {
        if (!subscribed || checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) return
        when (packet.type) {
            "pa.camera.ping" -> {
                if (send("pa.camera.pong", packet.id)) {
                    online = true
                    connectionState = "phone_connected"
                }
            }
            "pa.camera.capture" -> {
                val deadline = packet.content.toLongOrNull() ?: return
                val now = System.currentTimeMillis() / 1000
                if (deadline !in now..(now + 35)) return
                seen.values.removeAll { it < now }
                if (requestId != null || seen.containsKey(packet.id) || seen.size >= 32) return
                seen[packet.id] = deadline
                requestId = packet.id
                acknowledgements.clear()
                worker.execute { capture(packet.id, deadline) }
            }
        }
    }

    private fun capture(id: String, deadline: Long) {
        val wake = getSystemService(PowerManager::class.java).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "rokid-pa:eye-inspection")
        wake.acquire(25_000)
        try {
            val still = runCatching { GlassInspectionCamera(this).takeOne() }
                .getOrElse { GlassInspectionCamera.Result(null, "camera_exception") }
            val photo = still.photo?.let { runCatching { fitForTransport(it) }.getOrNull() }
            if (photo == null) {
                send("pa.camera.failed", id, if (still.photo == null) still.stage else "jpeg_transport_size")
                return
            }
            val count = (photo.size + PaCameraWire.CHUNK - 1) / PaCameraWire.CHUNK
            for (index in 0 until count) {
                if (System.currentTimeMillis() / 1000 > deadline) return
                val offset = index * PaCameraWire.CHUNK
                val chunk = Base64.encodeToString(photo, offset, minOf(PaCameraWire.CHUNK, photo.size - offset), Base64.NO_WRAP)
                if (!sendChunk(id, index, "$index:$count:$chunk")) {
                    send("pa.camera.failed", id, "jpeg_transfer_incomplete")
                    return
                }
            }
        } catch (_: InterruptedException) {
            Thread.currentThread().interrupt()
        } finally {
            requestId = null
            if (wake.isHeld) wake.release()
        }
    }

    private fun sendChunk(id: String, index: Int, content: String): Boolean {
        repeat(3) {
            if (!send("pa.camera.chunk", id, content)) return@repeat
            val until = SystemClock.elapsedRealtime() + 650
            while (true) {
                val remaining = until - SystemClock.elapsedRealtime()
                if (remaining <= 0) break
                val ack = acknowledgements.poll(remaining, TimeUnit.MILLISECONDS) ?: break
                if (ack == index) return true
            }
        }
        return false
    }

    private fun fitForTransport(jpeg: ByteArray): ByteArray? {
        if (jpeg.size <= PaCameraWire.MAX_FRAME) return jpeg
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size, bounds)
        var sample = 1
        while (maxOf(bounds.outWidth, bounds.outHeight) / sample >= 2048) sample *= 2
        val original = BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size,
            BitmapFactory.Options().apply { inSampleSize = sample }) ?: return null
        val factor = minOf(1f, 1024f / maxOf(original.width, original.height))
        val image = Bitmap.createScaledBitmap(original, (original.width * factor).toInt(),
            (original.height * factor).toInt(), true)
        return try {
            for (quality in listOf(78, 65, 52)) {
                val out = ByteArrayOutputStream()
                if (image.compress(Bitmap.CompressFormat.JPEG, quality, out) && out.size() <= PaCameraWire.MAX_FRAME)
                    return out.toByteArray()
            }
            null
        } finally {
            if (image !== original) image.recycle()
            original.recycle()
        }
    }

    private fun send(type: String, id: String, content: String = "") = runCatching {
        bridge.sendMessage(PaCameraWire.GLASSES_TO_PHONE, wire.encode(type, id, content)) == 0
    }.getOrDefault(false)

    override fun onDestroy() {
        subscribed = false
        PaGlassCommands.camera = null
        online = false
        connectionState = "service_not_started"
        main.removeCallbacksAndMessages(null)
        worker.shutdownNow()
        super.onDestroy()
    }

    companion object {
        @Volatile internal var online = false
            private set
        @Volatile internal var connectionState = "service_not_started"
            private set
    }
}
