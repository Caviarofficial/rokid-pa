package com.rokid.cxrlsample.activities.pa

import android.app.*
import android.content.*
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.os.*
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import com.rokid.cxr.link.CXRLink
import com.rokid.cxr.link.callbacks.*
import com.rokid.cxr.link.utils.*
import com.rokid.cxrlsample.CXRLSampleApplication
import com.rokid.cxrlsample.R
import com.rokid.cxrlsample.activities.main.MainActivity
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.security.KeyStore
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.Semaphore
import java.util.concurrent.TimeUnit
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** Owns the glasses and event transport independently of the Activity/WebView. */
class PaBackgroundService : Service() {
    companion object {
        internal const val PREFS = "pa-background"
        internal const val RESUME_ON_BOOT = "resume-on-boot"
        internal const val RESTORE_AFTER_BOOT = "pa.restore-after-boot"
        internal const val RESTORE_AFTER_UPDATE = "pa.restore-after-update"
        internal const val REFRESH_GLASSES_AUTH = "pa.refresh-glasses-auth"
        private const val PHOTO_AWAITING_TERMINAL = "photo-awaiting-terminal"
    }

    inner class LocalBinder : Binder() { val service get() = this@PaBackgroundService }
    private val binder = LocalBinder()
    private val main = Handler(Looper.getMainLooper())
    private val backend by lazy { PaBackend(this) }
    private val prefs by lazy { getSharedPreferences(PREFS, MODE_PRIVATE) }
    private val networks by lazy { getSystemService(ConnectivityManager::class.java) }
    @Volatile private var transportSignal: Semaphore? = null
    private val networkChanges = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) {
            transportSignal?.let { if (it.availablePermits() == 0) it.release() }
            main.post {
                if (active && auth.isNotBlank() && cxrToken.isNotBlank() && physicalKeys == null &&
                    !serviceReady && SystemClock.elapsedRealtime() - lastConnectAt >= reconnectDelay(recoveryAttempts)) {
                    reconnectGlasses()
                }
            }
        }
    }
    lateinit var link: CXRLink; private set
    var listener: (() -> Unit)? = null
    var interruptListener: (() -> Unit)? = null
    var serviceReady = false; private set
    var bluetoothReady = false; private set
    var glassName = ""; private set
    private var viewOpen = false
    private var physicalKeys: PaPhysicalKeySession? = null
    private var opening = false
    private var generation = 0
    private var session = "unavailable"
    private var cxrToken = ""
    private var auth = ""
    internal fun glassesAuthorization(): String? = cxrToken.takeIf { it.isNotBlank() }

    // Only the trusted workbench in this process can resume the encrypted phone session.
    internal fun workbenchSession(): JSONObject? =
        if (auth.isNotBlank() && device.endsWith("-phone"))
            JSONObject().put("bearer", auth).put("owner", device.removeSuffix("-phone"))
        else null
    private var device = ""
    private var cursor = 0L
    private val welcome = "PA 已连接，等待你的问题"
    private var preview: String? = null
    private var pending: Delivery? = null
    private var checking: Delivery? = null
    private val camera = PaPhotoGate()
    private val photoDelivery = PaPhotoDelivery()
    private var mismatchedPhotoFrames = 0
    private var reviewPhotoFrames = 0
    private var oldSessionPhotoFrames = 0
    private var unsolicitedPhotoFrames = 0
    private var photoLinkInterruptions = 0
    internal val photoState get() = camera.state
    private var photoOwner: Any? = null
    private var photoResult: ((ByteArray?, String?) -> Unit)? = null
    private var photoReview: ((ByteArray) -> Unit)? = null
    private var reviewInProgress = false
    private val reviewPhotoEnd = Runnable {
        val result = photoResult
        prefs.edit().remove(PHOTO_AWAITING_TERMINAL).apply()
        clearPhotoRequest()
        camera.terminal(generation)
        notifyState()
        result?.invoke(null, "请预览并选中本次照片")
    }
    private val recoverPhotoSession = Runnable {
        if (active && camera.state == PaPhotoGate.State.DRAINING) connectGlasses()
    }
    private val photoTimeout = Runnable {
        val result = photoResult
        abandonPhoto()
        result?.invoke(null, "拍照超时，正在恢复眼镜相机会话")
    }
    private var linkEpoch = 0
    private var nextReminderAt = 0L
    private var wearing = false
    private var briefPending = false
    private var wearingEvents = 0
    private var wearingCheckOn: Boolean? = null
    private var deviceWearingStatus: String? = null
    private var wearBriefEnabled = false
    private var lastWearCheckAt = 0L
    private var lastBriefResult = "none"
    private var briefInFlight = false
    private var mobileSyncInFlight = false
    private var mobileSyncAgain = false
    private var localMirrorCount = 0
    private val checks = Executors.newSingleThreadExecutor()
    private val inspectionRequests = Executors.newSingleThreadExecutor()
    private val cameraRelay by lazy {
        getString(R.string.pa_camera_relay_key).takeIf { it.isNotBlank() }
            ?.let { PaNativeCameraRelay(this, it, ::reportCameraRelayReady) }
    }
    private val reminderOutcomes = ArrayDeque<Pair<Long, String>>()
    private var updateInFlight = false
    private var updateStartedAt = 0L
    private var updatingDelivery: Delivery? = null
    private var openingDelivery: Delivery? = null
    private var openingStartedAt = 0L
    private var unansweredOpens = 0
    @Volatile private var transportEpoch = 0
    @Volatile private var socket: HttpURLConnection? = null
    @Volatile private var active = true
    @Volatile private var transportRetries = 0
    private var startedFrom = "bound"
    private var received = 0
    private var updated = 0
    private var streamStatus = "waiting"
    private var wake: PowerManager.WakeLock? = null
    private var lastConnectAt = 0L
    private var recoveryAttempts = 0
    private var companionPermission: Boolean? = null
    private var companionRecoveryNotice = false
    private var disconnectedSince = 0L
    private val companionPackages = listOf("com.rokid.sprite.aiapp", "com.rokid.sprite.global.aiapp")
    private fun companionPackage(): String? = companionPackages.firstOrNull {
        runCatching { packageManager.getApplicationInfo(it, 0) }.isSuccess
    }

    private fun updateCompanionRecovery(now: Long): Boolean {
        val packageName = companionPackage() ?: return false
        val granted = packageManager.checkPermission(android.Manifest.permission.BLUETOOTH_CONNECT, packageName) ==
            PackageManager.PERMISSION_GRANTED
        val restored = companionPermission == false && granted
        companionPermission = granted
        if (bluetoothReady && serviceReady) disconnectedSince = 0L
        else if (disconnectedSince == 0L || restored) disconnectedSince = now
        val requiresOpen = granted && disconnectedSince != 0L && now - disconnectedSince >= 25_000L
        if (requiresOpen != companionRecoveryNotice) {
            companionRecoveryNotice = requiresOpen
            getSystemService(NotificationManager::class.java).notify(8787, connectionNotice())
        }
        if (restored && !bluetoothReady) {
            recoveryAttempts = 0
            connectGlasses()
        }
        return !granted || restored
    }
    private val watchdog = object: Runnable {
        override fun run() {
            if(!active)return
            if(physicalKeys == null && auth.isNotBlank() && cxrToken.isNotBlank()) {
                if(updateInFlight && updatingDelivery==null && SystemClock.elapsedRealtime()-updateStartedAt>5000)updateInFlight=false
                val now = SystemClock.elapsedRealtime()
                if (updateCompanionRecovery(now)) {
                    main.postDelayed(this, 5000)
                    return
                }
                if (serviceReady && bluetoothReady) cameraRelay?.tick(cxrToken)
                if (opening && now - openingStartedAt >= 6_000L) {
                    opening = false
                    openingDelivery = null
                    unansweredOpens++
                    if (::link.isInitialized) runCatching { link.customViewClose() }
                }
                if (serviceReady && !bluetoothReady && ::link.isInitialized &&
                    runCatching { link.isGlassBtConnected() }.getOrDefault(false)) {
                    updateBluetooth(true)
                }
                when {
                    (!serviceReady || !bluetoothReady) &&
                        now - lastConnectAt >= reconnectDelay(recoveryAttempts) -> reconnectGlasses()
                    pending != null && serviceReady && bluetoothReady && !opening && !viewOpen &&
                        unansweredOpens >= 2 && now - lastConnectAt >= 20_000L -> connectGlasses()
                    (pending != null || preview != null) && !opening -> ready()
                }
                if (briefPending) fetchWearingBrief()
                if (wearBriefEnabled && now - lastWearCheckAt >= 30_000) refreshWearStatus()
            }
            main.postDelayed(this,5000)
        }
    }
    private fun reconnectDelay(attempts: Int) = 5_000L shl attempts.coerceIn(0, 4)
    private fun reconnectGlasses() {
        if (companionPermission == false) return
        recoveryAttempts++
        connectGlasses()
    }
    private class Delivery(val event: JSONObject, val id: Long, var content: String, val local: Boolean = false) {
        val reminderId = event.optJSONObject("payload")?.optString("reminder_id").orEmpty()
        val answer = event.optString("type") == "output.answer"
        val done = CountDownLatch(1)
        @Volatile var accepted = false
    }
    override fun onBind(intent: Intent): IBinder = binder
    override fun onCreate() {
        super.onCreate()
        val manager = getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel("pa-link", "PA 眼镜后台连接", NotificationManager.IMPORTANCE_LOW))
        startForeground(8787, connectionNotice(), ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE)
        restore()
        if (prefs.getBoolean(PHOTO_AWAITING_TERMINAL, false)) photoDelivery.lostTerminal()
        PaOfflineAlarm.onLocallyNotified = { title ->
            val epoch = transportEpoch
            main.post { if (epoch == transportEpoch) mirrorLocalReminder(title) }
        }
        networks.registerDefaultNetworkCallback(networkChanges)
        main.postDelayed(watchdog,5000)
    }
    private fun connectionNotice(): Notification {
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val stop = PendingIntent.getService(this, 1, Intent(this, PaBackgroundService::class.java).setAction("stop"),
            PendingIntent.FLAG_IMMUTABLE)
        val builder = Notification.Builder(this, "pa-link").setSmallIcon(android.R.drawable.ic_dialog_info)
            .setContentTitle("PA 眼镜连接服务").setOngoing(true).setContentIntent(open)
            .setContentText(if (companionRecoveryNotice) "眼镜仍未连上，可打开 Rokid AI 恢复" else "保持眼镜提醒连接")
            .addAction(Notification.Action.Builder(null, "停止后台连接", stop).build())
        if (companionRecoveryNotice) {
            val launch = companionPackage()?.let(packageManager::getLaunchIntentForPackage)
            if (launch != null) {
                val pending = PendingIntent.getActivity(this, 2, launch, PendingIntent.FLAG_IMMUTABLE)
                builder.addAction(Notification.Action.Builder(null, "打开 Rokid AI", pending).build())
            }
        }
        return builder.build()
    }
    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == "stop") {
            clearTransport();cxrToken="";prefs.edit().remove("sealed").remove(RESUME_ON_BOOT).apply()
            generation++;if(::link.isInitialized){runCatching {link.customViewClose()};link.disconnect()}
            serviceReady=false;bluetoothReady=false;viewOpen=false
            stopForeground(STOP_FOREGROUND_REMOVE);notifyState();stopSelf();return START_NOT_STICKY
        }
        if (intent?.action in setOf(RESTORE_AFTER_BOOT, RESTORE_AFTER_UPDATE) && (auth.isBlank() || cxrToken.isBlank())) {
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
            return START_NOT_STICKY
        }
        if (startedFrom == "bound") {
            startedFrom = when {
                intent == null -> "process-recreated"
                intent.action == RESTORE_AFTER_BOOT -> "boot"
                intent.action == RESTORE_AFTER_UPDATE -> "package-updated"
                else -> "workbench"
            }
        }
        val token = intent?.getStringExtra("cxr_token")
        val refreshed = intent?.action == REFRESH_GLASSES_AUTH
        if (!token.isNullOrBlank() && (token != cxrToken || refreshed)) {
            cxrToken=token;save();connectGlasses()
            if (refreshed) {
                android.util.Log.i("PaPhotoTrace", "eye camera grant refreshed")
            }
        }
        else if (!::link.isInitialized && cxrToken.isNotBlank()) connectGlasses()
        if (auth.isNotBlank() && streamStatus=="waiting") startTransport()
        return START_STICKY
    }
    private fun key(): SecretKey {
        val ks=KeyStore.getInstance("AndroidKeyStore").apply {load(null)}
        (ks.getKey("pa-background-v1",null) as? SecretKey)?.let {return it}
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES,"AndroidKeyStore").apply {
            init(KeyGenParameterSpec.Builder("pa-background-v1",KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build())
        }.generateKey()
    }
    private fun save() {
        runCatching {
            val raw=JSONObject().put("cxr",cxrToken).put("auth",auth).put("device",device).put("cursor",cursor)
                .put("origin",backend.origin).toString()
            val cipher=Cipher.getInstance("AES/GCM/NoPadding");cipher.init(Cipher.ENCRYPT_MODE,key())
            prefs.edit().putString("sealed",Base64.encodeToString(cipher.iv+cipher.doFinal(raw.toByteArray(Charsets.UTF_8)),Base64.NO_WRAP))
                .putBoolean(RESUME_ON_BOOT, auth.isNotBlank() && cxrToken.isNotBlank()).commit()
        }.onFailure {streamStatus="secure storage unavailable";notifyState()}
    }
    private fun restore() {
        runCatching {
            val raw=Base64.decode(prefs.getString("sealed",null)?:return,Base64.NO_WRAP)
            val cipher=Cipher.getInstance("AES/GCM/NoPadding");cipher.init(Cipher.DECRYPT_MODE,key(),GCMParameterSpec(128,raw.copyOfRange(0,12)))
            val obj=JSONObject(String(cipher.doFinal(raw.copyOfRange(12,raw.size)),Charsets.UTF_8))
            cxrToken=obj.optString("cxr")
            if (obj.optString("origin","http://127.0.0.1:8787")==backend.origin) {
                auth=obj.optString("auth");device=obj.optString("device");cursor=obj.optLong("cursor")
            }
        }.onFailure {prefs.edit().remove("sealed").remove(RESUME_ON_BOOT).apply();streamStatus="authorization required"}
    }
    fun configure(token: String, deviceId: String, initialCursor: Long) {
        if (token.isBlank() || token.length>4096 || token.contains('\n') || token.contains('\r') || deviceId.length>160) return
        if (auth==token && device==deviceId && streamStatus!="waiting" && streamStatus!="authorization required") {
            if (!prefs.getBoolean(RESUME_ON_BOOT, false)) save()
            return
        }
        clearTransport()
        if (auth!=token || device!=deviceId) cursor=initialCursor.coerceAtLeast(0)
        auth=token;device=deviceId;save();startTransport()
    }
    fun clearTransport() {
        cancelPhysicalKeys()
        cameraRelay?.stop()
        abandonPhoto()
        transportEpoch++;socket?.disconnect();socket=null
        transportSignal?.release();transportSignal=null
        PaOfflineAlarm.clear(this)
        briefPending = wearing
        wearBriefEnabled = false
        pending?.done?.countDown();pending=null;updatingDelivery=null
        checking = null
        openingDelivery = null
        nextReminderAt = 0L
        preview = null
        if (::link.isInitialized && viewOpen) {
            runCatching { link.customViewClose() }
            viewOpen = false
            opening = false
            updateInFlight = false
        }
        auth="";device="";streamStatus="waiting";save();notifyState()
    }
    fun restoreLinkCallback() { if (::link.isInitialized) link.setCXRLinkCbk(callbacks(generation)) }
    fun showWorkbenchWelcome() {
        preview = welcome
        ready()
    }
    fun dismissPendingWorkbenchWelcome() {
        if (preview == welcome) preview = null
    }
    private fun notifyState() {listener?.invoke()}
    internal fun startPhysicalKeys(nonce: String, gesture: String, title: String, report: (String) -> Unit): Boolean {
        if (physicalKeys != null || auth.isBlank() || !serviceReady || !bluetoothReady ||
            pending != null || camera.state != PaPhotoGate.State.READY || !::link.isInitialized) return false
        val epoch = transportEpoch
        val keys = PaPhysicalKeySession(this, nonce, gesture, title) { result ->
            if (result == "armed") {
                if (epoch == transportEpoch) report(result)
            } else {
                physicalKeys = null
                if (active) connectGlasses()
                report(if (epoch == transportEpoch) result else "closed")
            }
        }
        physicalKeys = keys
        cameraRelay?.stop()
        generation++
        serviceReady = false
        bluetoothReady = false
        viewOpen = false
        opening = false
        updateInFlight = false
        runCatching { link.customViewClose() }
        runCatching { link.disconnect() }
        notifyState()
        keys.connect(cxrToken)
        return true
    }

    internal fun cancelPhysicalKeys() { physicalKeys?.finish() }

    private fun connectGlasses() {
        if (physicalKeys != null) return
        abandonPhoto()
        if (camera.state == PaPhotoGate.State.DRAINING) photoDelivery.lostTerminal()
        lastConnectAt=SystemClock.elapsedRealtime()
        unansweredOpens = 0
        linkEpoch++
        val gen=++generation
        serviceReady=false;bluetoothReady=false;viewOpen=false;opening=false;updateInFlight=false;updatingDelivery=null;openingDelivery=null
        if (::link.isInitialized) runCatching {link.disconnect()}
        val app=application as CXRLSampleApplication
        app.sharedCxrLink?.let {if(!::link.isInitialized || it!==link)runCatching {it.disconnect()}}
        link=CXRLink(applicationContext);app.sharedCxrLink=link
        main.removeCallbacks(recoverPhotoSession)
        camera.newSession(gen)
        link.setCXRLinkCbk(callbacks(gen))
        link.configCXRSession(CxrDefs.CXRSession(CxrDefs.CXRSessionType.CUSTOMVIEW),object:ICXRSessionCbk {
            override fun onSessionAvailable(reason:CxrDefs.CXRSessionReason) {main.post {if(gen==generation){session="available";ready()}}}
            override fun onSessionStart(reason:CxrDefs.CXRSessionReason) {main.post {if(gen==generation){session="started";notifyState()}}}
            override fun onSessionPause(reason:CxrDefs.CXRSessionReason) {main.post {if(gen==generation){session="paused";viewOpen=false;opening=false;notifyState()}}}
            override fun onSessionUnavailable(reason:CxrDefs.CXRSessionReason) {main.post {if(gen==generation){session="unavailable";viewOpen=false;opening=false;notifyState()}}}
        })
        link.setCXRCustomViewCbk(object:ICustomViewCbk {
            override fun onCustomViewOpened() {main.post {if(gen==generation){
                viewOpen=true;opening=false
                unansweredOpens = 0
                // The open tree already contains the requested text. A redundant update may
                // produce no callback and must never block the next real reminder.
                val opened=openingDelivery;openingDelivery=null
                if(opened!=null && pending===opened)finishDelivery()
                else if(pending!=null)ready()
                notifyState()
            }}}
            override fun onCustomViewUpdated() {main.post {if(gen==generation){
                updated++;updateInFlight=false
                val delivered=updatingDelivery;updatingDelivery=null
                if(delivered!=null && pending===delivered)finishDelivery()
                else if(pending!=null)ready()
                notifyState()
            }}}
            override fun onCustomViewClosed() {main.post {if(gen==generation){viewOpen=false;updateInFlight=false;updatingDelivery=null;notifyState()}}}
            override fun onCustomViewIconsSent() {}
            override fun onCustomViewError(code:Int,info:String?) {main.post {if(gen==generation){viewOpen=false;opening=false;session="view error $code";notifyState()}}}
        })
        link.setCXRImageCbk(object : IImageStreamCbk {
            override fun onImageReceived(data: ByteArray?) {
                main.post { finishPhoto(gen, data) }
            }

            override fun onImageError(code: Int, msg: String?) {
                main.post { finishPhoto(gen, null, "眼镜拍照失败，错误码 $code") }
            }
        })
        link.connect(cxrToken);notifyState()
    }
    private fun callbacks(gen:Int): ICXRLinkCbk = object:ICXRLinkCbk {
        override fun onCXRLConnected(connected:Boolean) {main.post {if(gen==generation){
            if (serviceReady && !connected) linkEpoch++
            serviceReady=connected
            if (!connected) {
                viewOpen=false;opening=false;openingDelivery=null;updateInFlight=false;updatingDelivery=null
                updateBluetooth(false)
            } else if (!bluetoothReady && runCatching { link.isGlassBtConnected() }.getOrDefault(false)) {
                updateBluetooth(true)
            } else ready()
        }}}
        override fun onGlassBtConnected(connected:Boolean) {
            main.post { if (gen == generation) updateBluetooth(connected) }
        }
        override fun onGlassDeviceInfo(deviceInfo:GlassInfo) {
            main.post {
                if (gen != generation) return@post
                glassName = deviceInfo.deviceName.orEmpty()
                deviceWearingStatus = deviceInfo.wearingStatus?.take(32)
                when (deviceWearingStatus?.trim()?.lowercase()) {
                    "true", "wearing", "worn" -> updateWearing(true)
                    "false", "not_wearing", "not_worn", "unworn" -> updateWearing(false)
                }
            }
        }
        override fun onGlassWearingStatus(wearing:Boolean) {
            main.post {
                if (gen != generation) return@post
                wearingEvents++
                updateWearing(wearing)
            }
        }
        override fun onGlassAiAssistStart() {}
        override fun onGlassAiAssistStop() {}
        override fun onGlassAiInterrupt(interruptWake:Boolean) {main.post {if(gen==generation)interruptListener?.invoke()}}
        override fun onGlassLauncherResume() {
            main.post {
                if (gen != generation || opening || updateInFlight) return@post
                // A delayed launcher event can arrive after the new PA view was acknowledged.
                if (viewOpen && runCatching { link.customViewIsOpen() }.getOrDefault(false)) return@post
                viewOpen = false
                ready()
            }
        }
    }
    private fun updateBluetooth(connected: Boolean) {
        val wasConnected = bluetoothReady
        bluetoothReady = connected
        if (connected) {
            recoveryAttempts = 0
            if (!wasConnected) refreshWearStatus()
        } else if (wasConnected) {
            wearing = false
            briefPending = false
            if (camera.state == PaPhotoGate.State.CAPTURING) {
                photoLinkInterruptions++
                android.util.Log.i("PaPhotoTrace", "capture interrupted generation=$generation")
            }
            abandonPhoto()
            linkEpoch++
            lastConnectAt = SystemClock.elapsedRealtime()
            viewOpen = false
            opening = false
            openingDelivery = null
            updateInFlight = false
            updatingDelivery = null
        }
        ready()
    }

    internal fun refreshWearStatus() {
        if (!serviceReady || !bluetoothReady || !::link.isInitialized) return
        lastWearCheckAt = SystemClock.elapsedRealtime()
        wearingCheckOn = runCatching { link.isWearingCheckOn() }.getOrNull()
        if (wearBriefEnabled) runCatching { link.getGlassDeviceInfo() }
    }

    private fun updateWearing(current: Boolean) {
        if (wearing == current) return
        wearing = current
        briefPending = current
        if (current) fetchWearingBrief()
    }

    private fun fetchWearingBrief() {
        if (!wearBriefEnabled || !wearing || !bluetoothReady || briefInFlight || auth.isBlank() || streamStatus != "connected") return
        val epoch = transportEpoch
        val bearer = auth
        briefInFlight = true
        checks.execute {
            val status = runCatching {
                val conn = backend.connection("/v1/mobile/wearing-brief", bearer)
                try {
                    conn.requestMethod = "POST"
                    if (conn.responseCode == 200) conn.inputStream.bufferedReader().use {
                        JSONObject(it.readText()).optString("status")
                    } else "http_error"
                } finally { conn.disconnect() }
            }.getOrDefault("unreachable")
            main.post {
                briefInFlight = false
                if (epoch == transportEpoch) {
                    lastBriefResult = status
                    if (wearing && status in setOf("queued","skipped")) briefPending = false
                }
            }
        }
    }

    private fun syncMobileSnapshot() {
        if (auth.isBlank()) return
        if (mobileSyncInFlight) { mobileSyncAgain = true; return }
        val epoch = transportEpoch
        val bearer = auth
        mobileSyncInFlight = true
        checks.execute {
            val data = runCatching {
                val conn = backend.connection("/v1/mobile/snapshot", bearer)
                try {
                    if (conn.responseCode == 200) conn.inputStream.bufferedReader().use {
                        JSONObject(it.readText())
                    } else null
                } finally { conn.disconnect() }
            }.getOrNull()
            main.post {
                mobileSyncInFlight = false
                if (active && epoch == transportEpoch && data != null) {
                    val previouslyEnabled = wearBriefEnabled
                    wearBriefEnabled = data.optBoolean("wear_briefing_enabled")
                    PaOfflineAlarm.replace(this,data)
                    if (wearBriefEnabled && !previouslyEnabled) {
                        refreshWearStatus()
                        if (wearing) { briefPending = true; fetchWearingBrief() }
                    }
                }
                if (active && mobileSyncAgain) { mobileSyncAgain = false; syncMobileSnapshot() }
            }
        }
    }
    internal fun startPhoto(owner: Any, result: (ByteArray?, String?) -> Unit, review: (ByteArray) -> Unit): Boolean {
        if (!serviceReady || !bluetoothReady || !::link.isInitialized || !camera.begin()) return false
        if (!prefs.edit().putBoolean(PHOTO_AWAITING_TERMINAL, true).commit()) {
            camera.terminal(generation)
            return false
        }
        photoOwner = owner
        photoResult = result
        photoReview = review
        android.util.Log.i("PaPhotoTrace", "capture requested generation=$generation")
        if (!link.takePhoto(1024, 768, 80)) {
            camera.terminal(generation)
            prefs.edit().remove(PHOTO_AWAITING_TERMINAL).apply()
            clearPhotoRequest()
            notifyState()
            return false
        }
        main.postDelayed(photoTimeout, 20_000)
        notifyState()
        return true
    }

    internal fun cancelPhoto(owner: Any) {
        if (photoOwner === owner) abandonPhoto()
    }

    private fun abandonPhoto() {
        if (camera.state != PaPhotoGate.State.CAPTURING) return
        camera.abandon()
        photoDelivery.lostTerminal()
        main.postDelayed(recoverPhotoSession, 15_000)
        clearPhotoRequest()
        notifyState()
    }

    private fun clearPhotoRequest() {
        main.removeCallbacks(photoTimeout)
        main.removeCallbacks(reviewPhotoEnd)
        photoOwner = null
        photoResult = null
        photoReview = null
        reviewInProgress = false
    }

    private fun finishPhoto(gen: Int, data: ByteArray?, error: String? = null) {
        if (!active) return
        if (data != null && data.size in 1..4_000_000) {
            val digest = Base64.encodeToString(java.security.MessageDigest.getInstance("SHA-256").digest(data),
                Base64.NO_WRAP)
            if (gen != generation || camera.state != PaPhotoGate.State.CAPTURING) {
                photoDelivery.lostTerminal()
                if (photoDelivery.receive(digest) == PaPhotoDelivery.Result.DUPLICATE) mismatchedPhotoFrames++
                if (gen != generation) oldSessionPhotoFrames++
                else unsolicitedPhotoFrames++
                android.util.Log.i("PaPhotoTrace", "late frame generation=$gen current=$generation state=${camera.state}")
            } else when (photoDelivery.receive(digest)) {
                PaPhotoDelivery.Result.DUPLICATE -> {
                    mismatchedPhotoFrames++
                    android.util.Log.i("PaPhotoTrace", "duplicate frame blocked generation=$gen")
                    return
                }
                PaPhotoDelivery.Result.REVIEW -> {
                    reviewPhotoFrames++
                    android.util.Log.i("PaPhotoTrace", "unidentified frame routed to review generation=$gen")
                    photoReview?.invoke(data)
                    if (!reviewInProgress) {
                        reviewInProgress = true
                        main.removeCallbacks(photoTimeout)
                        main.postDelayed(reviewPhotoEnd, 4_000)
                    }
                    return
                }
                PaPhotoDelivery.Result.ATTACH -> {
                    prefs.edit().remove(PHOTO_AWAITING_TERMINAL).apply()
                    android.util.Log.i("PaPhotoTrace", "normal frame generation=$gen")
                }
            }
        }
        if (gen != generation || camera.state == PaPhotoGate.State.READY) return
        if (data == null) photoDelivery.lostTerminal()
        main.removeCallbacks(recoverPhotoSession)
        val result = if (camera.terminal(gen)) photoResult else null
        clearPhotoRequest()
        notifyState()
        result?.invoke(data, error)
    }

    private fun mirrorLocalReminder(title: String) {
        if (!active || !bluetoothReady || auth.isBlank() || pending != null) return
        val delivery = Delivery(JSONObject(), 0, title.take(20) + "\n离线提醒", local = true)
        pending = delivery
        ready()
        main.postDelayed({
            if (pending === delivery) {
                pending = null
                opening = false
                updateInFlight = false
                openingDelivery = null
                updatingDelivery = null
                viewOpen = false
                if (::link.isInitialized) runCatching { link.customViewClose() }
            }
        }, 20_000)
    }

    private fun ready() {
        notifyState()
        if (!active || physicalKeys != null || !serviceReady || !bluetoothReady || !::link.isInitialized || opening || updateInFlight) return
        val delivery = pending
        if (delivery == null && preview == null) return
        if (!viewOpen) {
            val existing = runCatching {
                link.customViewIsOpen() && link.customViewGetCurrentData().orEmpty().contains("\"pa_text\"")
            }.getOrDefault(false)
            if (existing) {
                viewOpen = true
                unansweredOpens = 0
            }
        }
        if (delivery == null || (delivery.reminderId.isBlank() && !delivery.answer)) {
            sendToView(delivery)
            return
        }
        if (checking === delivery) return
        val wait = if(delivery.reminderId.isNotBlank()) nextReminderAt - SystemClock.elapsedRealtime() else 0L
        if (wait > 0) {
            main.removeCallbacks(resumeDisplay)
            main.postDelayed(resumeDisplay, wait)
            return
        }
        // Check immediately before rendering, since edits can arrive while Bluetooth is down.
        val bearer = auth
        val epoch = linkEpoch
        checking = delivery
        checks.execute {
            val checked = runCatching {
                if(delivery.answer) viewText(PaReply.read(backend,delivery.event.getString("message_id"),bearer))
                else if(obsoleteReminder(delivery,bearer)) "" else delivery.content
            }.getOrNull()
            main.post {
                if (checking !== delivery) return@post
                checking = null
                if (!active || pending !== delivery || auth != bearer) return@post
                if (epoch != linkEpoch || !serviceReady || !bluetoothReady) {
                    ready()
                    return@post
                }
                when {
                    checked==null -> Unit // Keep the event unacknowledged and retry the check.
                    checked.isBlank() -> finishDelivery("skipped")
                    else -> {delivery.content=checked;sendToView(delivery)}
                }
            }
        }
    }
    private val resumeDisplay = Runnable { ready() }

    private fun sendToView(delivery: Delivery?) {
        if (pending !== delivery || opening || updateInFlight) return
        val content = delivery?.content ?: preview ?: return
        preview = null
        if (viewOpen) {
            if (delivery == null) return
            val update = JSONArray().put(JSONObject().put("action","update").put("id","pa_text")
                .put("props",JSONObject().put("text",content)))
            updateInFlight=true;updatingDelivery=delivery;updateStartedAt=SystemClock.elapsedRealtime()
            if(!link.customViewUpdate(update.toString())){viewOpen=false;updateInFlight=false;updatingDelivery=null}
            return
        }
        opening=true;openingDelivery=delivery
        openingStartedAt = SystemClock.elapsedRealtime()
        val props=JSONObject().put("id","pa_root").put("layout_width","match_parent").put("layout_height","match_parent")
            .put("orientation","vertical").put("gravity","center").put("backgroundColor","#FF000000")
        val text=JSONObject().put("id","pa_text").put("layout_width","match_parent").put("layout_height","wrap_content")
            .put("text",content).put("textColor","#00FF00").put("textSize","22sp").put("gravity","center")
        val tree=JSONObject().put("type","LinearLayout").put("props",props).put("children",JSONArray().put(JSONObject().put("type","TextView").put("props",text)))
        if(!link.customViewOpen(tree.toString())){
            opening=false
            openingDelivery=null
            unansweredOpens++
        }
    }
    private fun finishDelivery(outcome: String = "displayed") {
        val d=pending?:return
        if (d.local) {
            if (outcome == "displayed") localMirrorCount++
            pending = null
            return
        }
        if (d.reminderId.isNotBlank()) {
            // The SDK acknowledges an update before the wearer has time to read it.
            if (outcome == "displayed") nextReminderAt = SystemClock.elapsedRealtime() + 8_000L
            synchronized(reminderOutcomes) {
                if (reminderOutcomes.size == 16) reminderOutcomes.removeFirst()
                reminderOutcomes.addLast(d.id to outcome)
            }
        }
        cursor=d.id;save();d.accepted=true;pending=null;d.done.countDown()
        wake?.let {if(it.isHeld)it.release()};wake=null
    }
    private fun viewText(payload: JSONObject?): String {
        val lines=payload?.optJSONArray("lines")?:return ""
        return (0 until minOf(3,lines.length())).joinToString("\n"){lines.optString(it).take(20)}
    }

    private fun reportCameraRelayReady() {
        val bearer = auth
        val phone = device
        val epoch = transportEpoch
        if (bearer.isBlank() || !phone.endsWith("-phone")) return
        inspectionRequests.execute {
            if (!active || epoch != transportEpoch) return@execute
            runCatching {
                val connection = backend.connection("/v1/mobile/inspection/ready", bearer, readTimeout = 4000)
                try {
                    connection.requestMethod = "POST"
                    connection.setRequestProperty("X-PA-Device", phone)
                    if (connection.responseCode != 200) android.util.Log.w("PaCameraRelay", "backend rejected camera readiness")
                } finally {
                    connection.disconnect()
                }
            }
        }
    }

    private fun inspectWithGlasses(payload: JSONObject?, epoch: Int) {
        val phone = device
        val id = payload?.optString("request_id").orEmpty()
        if (payload?.optString("device_id") != phone || !id.matches(Regex("[a-f0-9]{32}"))) return
        val bearer = auth
        val path = "/v1/mobile/inspection/$id"
        fun exchange(suffix: String, method: String, body: ByteArray? = null, claim: String? = null): String? {
            val conn = backend.connection(path + suffix, bearer, readTimeout = 6000)
            try {
                conn.requestMethod = method
                conn.setRequestProperty("X-PA-Device", phone)
                if (claim != null) conn.setRequestProperty("X-PA-Capture-Claim", claim)
                if (body != null) {
                    conn.setRequestProperty("Content-Type", if (claim != null) "image/jpeg" else "application/json")
                    conn.doOutput = true
                    conn.setFixedLengthStreamingMode(body.size)
                    conn.outputStream.use { it.write(body) }
                }
                return if (conn.responseCode == 200) conn.inputStream.bufferedReader().use { it.readText() } else null
            } finally { conn.disconnect() }
        }

        inspectionRequests.execute {
            if (!active || epoch != transportEpoch) return@execute
            val requestedAt = SystemClock.elapsedRealtime()
            val lease = runCatching {
                JSONObject(exchange("/claim", "POST") ?: "{}").optString("claim")
            }.getOrNull()?.takeIf { it.matches(Regex("[a-f0-9]{32}")) } ?: return@execute
            main.post {
                if (!active || epoch != transportEpoch) return@post
                val captureWake = getSystemService(PowerManager::class.java)
                    .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "rokid-pa:inspection")
                captureWake.acquire(30_000)
                fun finish(data: ByteArray?, reason: String) {
                    inspectionRequests.execute upload@{
                        try {
                            if (!active || epoch != transportEpoch) return@upload
                            val result = runCatching {
                                if (data != null) exchange("/frame", "PUT", data, lease)
                                else exchange("/failure", "POST", JSONObject().put("claim", lease)
                                    .put("reason", reason).toString().toByteArray())
                            }
                            android.util.Log.i("PaPhotoTrace", "voice inspection result id=$id received=${result.getOrNull() != null}")
                        } finally {
                            if (captureWake.isHeld) captureWake.release()
                        }
                    }
                }
                // The custom view can be paused while the glasses connection still accepts camera calls.
                val relay = cameraRelay
                if (SystemClock.elapsedRealtime() - requestedAt >= 8000 || physicalKeys != null) {
                    android.util.Log.i("PaPhotoTrace", "voice inspection blocked id=$id session=$session")
                    finish(null, "unavailable")
                } else if (relay != null) {
                    relay.tick(cxrToken)
                    if (!relay.capture(id, ::finish)) finish(null, "unavailable")
                } else if (photoDelivery.requiresReview) {
                    finish(null, "uncertain_frame")
                } else if (!startPhoto(Any(), { data, _ ->
                    if (photoDelivery.requiresReview) finish(null, "uncertain_frame")
                    else finish(data, "no_frame")
                }, { /* A voice inspection cannot identify an ambiguous frame in a phone preview. */ })) {
                    android.util.Log.i("PaPhotoTrace", "voice inspection rejected id=$id camera=${camera.state} session=$session bluetooth=$bluetoothReady")
                    finish(null, "unavailable")
                } else {
                    android.util.Log.i("PaPhotoTrace", "voice inspection accepted id=$id generation=$generation")
                }
            }
        }
    }

    private fun deliver(event:JSONObject,id:Long):Boolean {
        val content=viewText(event.optJSONObject("payload"))
        val d=Delivery(event,id,content);val epoch=transportEpoch
        main.post {
            if(epoch!=transportEpoch || pending?.local == true){d.done.countDown();return@post}
            received++
            val type = event.optString("type")
            val payload = event.optJSONObject("payload")
            if (type == "mobile.inspection") inspectWithGlasses(payload, epoch)
            val expiredBrief = type == "output.brief" && runCatching {
                java.time.Instant.parse(payload?.optString("expires_at").orEmpty()).isBefore(java.time.Instant.now())
            }.getOrDefault(true)
            val alreadyOnPhone = type == "output.reminder" && payload?.optInt("delivery_attempt",1) == 1 &&
                PaOfflineAlarm.wasNotified(this,d.reminderId,payload.optJSONArray("lines")?.optString(1).orEmpty())
            if(type in setOf("state.changed","preferences.changed","output.reminder")) syncMobileSnapshot()
            if(type !in setOf("output.reminder", "output.brief") || content.isBlank() || expiredBrief || alreadyOnPhone){
                cursor=id;save();d.accepted=true;d.done.countDown()
            } else {
                pending=d
                wake=getSystemService(PowerManager::class.java).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK,"rokid-pa:deliver").apply {acquire(20000)}
                ready()
            }
            notifyState()
        }
        d.done.await(25,TimeUnit.SECONDS)
        if(!d.accepted)main.post {
            if(pending===d){
                if (checking === d) checking = null
                pending=null;opening=false;viewOpen=false;updateInFlight=false;updatingDelivery=null;openingDelivery=null
                // A failed update does not imply the remote tree was closed. Close it
                // explicitly before retrying open, keeping this event uncheckpointed.
                if(::link.isInitialized)runCatching {link.customViewClose()}
            }
            notifyState()
        }
        return d.accepted
    }
    fun presentFromWeb(raw:String) {
        // Native transport owns ordering; WebView can be suspended without losing delivery.
        if(auth.isNotBlank())return
        runCatching {
            val obj=JSONObject(raw);if(obj.optString("type") != "output.reminder")return
            val lines=obj.optJSONObject("payload")?.optJSONArray("lines")?:return
            preview=(0 until minOf(3,lines.length())).joinToString("\n"){lines.optString(it).take(20)};ready()
        }
    }
    private fun obsoleteReminder(delivery: Delivery,bearer:String):Boolean {
        val eventDue = delivery.event.optJSONObject("payload")?.optJSONArray("lines")?.optString(1).orEmpty()
        // After offline recovery, do not re-display reminders already completed,
        // cancelled or snoozed in the existing ledger. Never infer success offline.
        val conn=backend.connection("/v1/state",bearer)
        try {
            if(conn.responseCode!=200)throw java.io.IOException("state unavailable")
            val raw=conn.inputStream.bufferedReader(Charsets.UTF_8).use {it.readText()}
            val reminders=JSONObject(raw).optJSONArray("reminder")?:throw java.io.IOException("state invalid")
            for(i in 0 until reminders.length()){
                val row=reminders.getJSONObject(i)
                if(row.optString("id")==delivery.reminderId){
                    val body=row.getJSONObject("body")
                    return body.getString("status")!="delivered" || eventDue!=body.getString("due_at")
                }
            }
            return true
        } finally {conn.disconnect()}
    }
    private fun startTransport() {
        val epoch=++transportEpoch;val bearer=auth
        val signal = Semaphore(0)
        transportSignal = signal
        streamStatus="connecting";notifyState()
        Thread({
            var failures = 0
            while(active && epoch==transportEpoch){
                if (networks.activeNetwork == null && backend.origin.startsWith("https://")) {
                    main.post {if(epoch==transportEpoch){streamStatus="waiting for network";notifyState()}}
                    signal.tryAcquire(60, TimeUnit.SECONDS)
                    continue
                }
                var conn:HttpURLConnection?=null
                try {
                    conn=backend.connection("/v1/events?after=$cursor&surface=phone_bridge",bearer,readTimeout=15000)
                    socket=conn
                    val response = conn.responseCode
                    if (response == 401 || response == 403) {
                        main.post {if(epoch==transportEpoch){streamStatus="authorization required";notifyState()}}
                        break
                    }
                    if(response!=200)throw java.io.IOException("HTTP $response")
                    failures=0
                    main.post {
                        if(epoch==transportEpoch){
                            streamStatus="connected"
                            syncMobileSnapshot()
                            if (briefPending) fetchWearingBrief()
                            notifyState()
                        }
                    }
                    conn.inputStream.bufferedReader(Charsets.UTF_8).use {reader ->
                        var id:Long?=null;val data=StringBuilder()
                        while(active && epoch==transportEpoch){
                            val line=reader.readLine()?:break
                            if(line.length>1000000)throw java.io.IOException("event too large")
                            when {
                                line.startsWith("id:")->id=line.substring(3).trim().toLongOrNull()
                                line.startsWith("data:")->{if(data.isNotEmpty())data.append('\n');data.append(line.substring(5).trimStart());if(data.length>1000000)throw java.io.IOException("event too large")}
                                line.isEmpty()->{
                                    val eventId=id
                                    if(eventId!=null && data.isNotEmpty() && eventId>cursor){
                                        val event=JSONObject(data.toString())
                                        if(!deliver(event,eventId))throw java.io.IOException("display not acknowledged")
                                    }
                                    id=null;data.setLength(0)
                                }
                            }
                        }
                    }
                } catch(_:Exception) {
                    transportRetries++
                    main.post {if(epoch==transportEpoch){streamStatus="retrying";notifyState()}}
                } finally {conn?.disconnect()}
                if (active && epoch==transportEpoch) {
                    signal.tryAcquire(1500L shl failures.coerceAtMost(5), TimeUnit.MILLISECONDS)
                    failures = (failures + 1).coerceAtMost(5)
                }
            }
        },"pa-native-events").start()
    }
    fun diagnostics():String=JSONObject().put("service",serviceReady).put("bluetooth",bluetoothReady)
        .put("view_open",viewOpen).put("opening",opening).put("generation",generation).put("session",session)
        .put("rokid_permission",companionPermission ?: JSONObject.NULL).put("rokid_open_hint",companionRecoveryNotice)
        .put("native_stream",streamStatus).put("cursor",cursor).put("received",received).put("updated",updated)
        .put("pending",pending!=null).put("photo_state",photoState.name)
        .put("photo_frame_mismatches",mismatchedPhotoFrames)
        .put("photo_review_frames",reviewPhotoFrames).put("photo_review_required",photoDelivery.requiresReview)
        .put("photo_old_session_frames",oldSessionPhotoFrames).put("photo_unsolicited_frames",unsolicitedPhotoFrames)
        .put("photo_link_interruptions",photoLinkInterruptions)
        .put("started_from",startedFrom).put("transport_retries",transportRetries)
        .put("backend_origin",backend.origin)
        .put("wearing_events",wearingEvents).put("wearing",wearing)
        .put("wearing_check_enabled",wearingCheckOn ?: JSONObject.NULL)
        .put("wearing_brief",lastBriefResult).put("device_wearing_state",deviceWearingStatus ?: JSONObject.NULL)
        .put("exact_alarm_allowed",PaOfflineAlarm.exactAvailable(this))
        .put("local_mirror_count",localMirrorCount).put("unanswered_display_opens",unansweredOpens).toString()
    override fun dump(fd:java.io.FileDescriptor, writer:java.io.PrintWriter, args:Array<out String>) {
        // Deliberately excludes authorization, event bodies, photos and private memory.
        val outcomes = JSONArray()
        synchronized(reminderOutcomes) {
            reminderOutcomes.forEach { (eventCursor, outcome) ->
                outcomes.put(JSONObject().put("cursor",eventCursor).put("outcome",outcome))
            }
        }
        writer.println(JSONObject(diagnostics()).put("reminder_outcomes",outcomes))
    }
    override fun onDestroy() {
        PaOfflineAlarm.onLocallyNotified = null
        active=false;cancelPhysicalKeys();transportEpoch++;socket?.disconnect();pending?.done?.countDown();pending=null
        transportSignal?.release()
        networks.unregisterNetworkCallback(networkChanges)
        generation++;listener=null;interruptListener=null;main.removeCallbacksAndMessages(null)
        checks.shutdownNow()
        cameraRelay?.stop()
        inspectionRequests.shutdownNow()
        wake?.let {if(it.isHeld)it.release()}
        if(::link.isInitialized){runCatching {link.customViewClose()};link.disconnect()}
        super.onDestroy()
    }
}
