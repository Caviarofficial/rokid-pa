package com.rokid.cxrlsample.activities.pa

import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.webkit.*
import android.widget.*
import android.view.ViewGroup
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.media.AudioManager
import android.content.Intent
import android.content.ComponentName
import android.content.ServiceConnection
import android.content.Context
import android.os.IBinder
import android.Manifest
import android.content.pm.PackageManager
import android.net.Uri
import android.provider.DocumentsContract
import android.util.Base64
import androidx.activity.ComponentActivity
import androidx.activity.viewModels
import com.rokid.cxrlsample.CXRLSampleApplication
import com.rokid.cxrlsample.activities.audio.AudioUsageViewModel
import com.rokid.cxrlsample.dataBean.CONSTANT
import com.rokid.sprite.aiapp.externalapp.auth.AuthResult
import com.rokid.sprite.aiapp.externalapp.auth.AuthorizationHelper
import com.rokid.sprite.aiapp.externalapp.auth.GlassPermission
import org.json.JSONArray
import org.json.JSONObject
import java.util.Locale

/** Hardware adapter only. Schedules, memory, actions and tool calls stay in the existing PA. */
class PaActivity : ComponentActivity(), TextToSpeech.OnInitListener {
    private companion object {
        const val CAMERA_AUTH_REQUEST = 704
    }
    private val backend by lazy { PaBackend(this) }
    private val workbenchUrl by lazy { "${backend.origin}/?hardware=1&presentation=1" }
    private var canRestoreWorkbench = false
    private val retryWorkbench = Runnable {
        if (!isDestroyed) web.loadUrl(workbenchUrl)
    }
    private var workbenchLoaded = false
    private lateinit var web: WebView
    private lateinit var status: TextView
    private lateinit var record: Button
    private var tts: TextToSpeech? = null
    private var ttsReady = false
    private var serviceReady = false
    private var bluetoothReady = false
    private var viewOpen = false
    private var opening = false
    private var audioReady = false
    @Volatile private var cameraVerified = false
    private lateinit var photo: Button
    private val cameraOwner = Any()
    private var foreground = false
    private var latestReplyId = ""
    private var latestReplyChars = 0
    private var replyBearer = ""
    private val replyChecks = java.util.concurrent.Executors.newSingleThreadExecutor()
    private var speechGeneration = 0
    private var speechStopReason = ""
    private val outputManager by lazy { getSystemService(AudioManager::class.java) }
    private val calls by lazy { PaCallMonitor(this) { interruptSpeech("call") } }
    private val playback by lazy {
        PaGlassesPlayback(outputManager, handler, ::interruptSpeech) { count, done ->
            completedChunks = count
            speechState = if (done) "completed" else "speaking"
            status.text = if (done) "眼镜已读到回复末尾" else "正在通过眼镜朗读"
        }
    }
    private val modeListener = AudioManager.OnModeChangedListener { mode ->
        if (mode != AudioManager.MODE_NORMAL) interruptSpeech("call_audio_mode")
    }
    private var speechState = "idle"
    private var speechChunks = 0
    private var completedChunks = 0
    private val handler = Handler(Looper.getMainLooper())
    private val audio by viewModels<AudioUsageViewModel>()
    private var pendingExport: ByteArray? = null
    private var chooser: ValueCallback<Array<Uri>>? = null
    private val stopRecording = Runnable { finishRecording() }
    private var background: PaBackgroundService? = null
    private var bound = false
    private var audioGeneration = -1
    private var pendingTransport: Triple<String,String,Long>? = null
    private val binding = object: ServiceConnection {
        override fun onServiceConnected(name: ComponentName, binder: IBinder) {
            background=(binder as PaBackgroundService.LocalBinder).service
            background?.listener={syncBackground()}
            background?.interruptListener={stopSpeaking()}
            syncBackground()
            restoreWorkbench()
            pendingTransport?.let {background?.configure(it.first,it.second,it.third);pendingTransport=null}
            if (foreground) background?.showWorkbenchWelcome()
        }
        override fun onServiceDisconnected(name: ComponentName) {
            background=null;serviceReady=false;bluetoothReady=false;audioReady=false
            status.text="后台连接中断，请返回首页重新进入 PA"
        }
    }
    private fun restoreWorkbench() {
        if (!canRestoreWorkbench || web.url != workbenchUrl) return
        val session = background?.workbenchSession() ?: return
        web.evaluateJavascript("window.paRestoreDemo?.($session)", null)
    }

    private fun syncBackground() {
        val bg=background?:return
        serviceReady=bg.serviceReady;bluetoothReady=bg.bluetoothReady
        if(!serviceReady || !bluetoothReady){
            finishRecording(false)
            interruptSpeech("route_unavailable")
        }
        val diag=JSONObject(bg.diagnostics())
        val gen=diag.optInt("generation")
        if (audioGeneration!=gen) {finishRecording(false);audioReady=false;audioGeneration=gen}
        if (serviceReady && bluetoothReady && !audioReady) {
            audio.init(this, bg.glassesAuthorization(), CONSTANT.ENTRY_TYPE_CUSTOM_VIEW)
            audioReady=true;bg.restoreLinkCallback()
        }
        record.isEnabled=serviceReady && bluetoothReady && audioReady
        photo.text = when (bg.photoState) {
            PaPhotoGate.State.READY -> "眼镜拍照"
            PaPhotoGate.State.CAPTURING -> "等待眼镜拍照结果"
            PaPhotoGate.State.DRAINING -> "等待上次拍照结束"
        }
        photo.isEnabled = serviceReady && bluetoothReady && bg.photoState == PaPhotoGate.State.READY
        if (speechStopReason != "route_unavailable") {
            status.text = when {
                !serviceReady || !bluetoothReady -> "正在连接眼镜"
                else -> "眼镜已连接"
            }
        }
    }
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val layout=LinearLayout(this).apply { orientation=LinearLayout.VERTICAL; setPadding(12, 0, 12, 0)
            setOnApplyWindowInsetsListener { view, insets ->
                val bars = insets.getInsets(android.view.WindowInsets.Type.systemBars())
                view.setPadding(bars.left + 12, bars.top + 8, bars.right + 12, bars.bottom)
                insets
            } }
        status=TextView(this).apply { text = "正在连接眼镜" }; layout.addView(status)
        val row=LinearLayout(this)
        record=Button(this).apply { text="眼镜录音"; isEnabled=false; setOnClickListener {
            if (audio.audioStarted.value) finishRecording() else if (serviceReady && bluetoothReady && audioReady) {
                stopSpeaking()
                audio.startAudio()
                if (audio.audioStarted.value) { text="停止并转写"; status.text="正在采集眼镜麦克风"; handler.postDelayed(stopRecording,15000) }
                else status.text="录音未开始，请返回首页确认眼镜麦克风授权"
            }
        } };row.addView(record,LinearLayout.LayoutParams(0,ViewGroup.LayoutParams.WRAP_CONTENT,1f))
        row.addView(Button(this).apply { text="朗读当前回复"; setOnClickListener {readReply()} },LinearLayout.LayoutParams(0,ViewGroup.LayoutParams.WRAP_CONTENT,1f));layout.addView(row)
        photo = Button(this).apply {
            text = "眼镜拍照"
            isEnabled = false
            setOnClickListener {
                val service = this@PaActivity.background ?: return@setOnClickListener
                if (service.photoState != PaPhotoGate.State.READY || !this@PaActivity.foreground) return@setOnClickListener
                if (!AuthorizationHelper.hasGlassPermission(GlassPermission.CAMERA)) {
                    requestGlassesCamera()
                    return@setOnClickListener
                }
                if (service.startPhoto(cameraOwner, ::attachPhoto, ::reviewPhoto)) {
                    web.evaluateJavascript("window.paStartGlassesPhoto?.()", null)
                    status.text = "等待眼镜拍照结果"
                }
                else status.text = "拍照请求未成功，请检查眼镜连接及相机授权"
            }
        }
        layout.addView(photo)
        web=WebView(this);layout.addView(web,LinearLayout.LayoutParams(-1,0,1f));setContentView(layout)
        web.settings.javaScriptEnabled=true;web.settings.domStorageEnabled=true
        web.settings.allowFileAccess=false;web.settings.allowContentAccess=false
        web.addJavascriptInterface(Bridge(),"PAHardware")
        web.webViewClient=object: WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val uri = request.url
                if (!request.isForMainFrame) return true
                if (backend.allows(uri)) return false
                if (request.hasGesture() && uri.scheme in setOf("https", "http") &&
                    !uri.host.isNullOrBlank() && uri.userInfo == null) {
                    runCatching { startActivity(Intent(Intent.ACTION_VIEW, uri).addCategory(Intent.CATEGORY_BROWSABLE)) }
                }
                return true
            }

            override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse? =
                if (backend.allows(request.url)) null else WebResourceResponse(
                    "text/plain", "UTF-8", 403, "Forbidden", emptyMap(), null
                )

            override fun onPageStarted(view: WebView, url: String, favicon: android.graphics.Bitmap?) {
                canRestoreWorkbench = false
            }

            override fun onPageFinished(view: WebView, url: String) {
                canRestoreWorkbench = url == workbenchUrl
                restoreWorkbench()
            }

            override fun onPageCommitVisible(view: WebView, url: String) {
                if (backend.allows(Uri.parse(url))) {
                    workbenchLoaded = true
                    handler.removeCallbacks(retryWorkbench)
                }
            }

            override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
                if (request.isForMainFrame && !workbenchLoaded && error.errorCode != ERROR_FAILED_SSL_HANDSHAKE) {
                    handler.removeCallbacks(retryWorkbench)
                    handler.postDelayed(retryWorkbench, 3000)
                }
            }
        }
        web.webChromeClient=object:WebChromeClient() {
            override fun onShowFileChooser(view:WebView,callback:ValueCallback<Array<Uri>>,params:FileChooserParams):Boolean {
                chooser?.onReceiveValue(null);chooser=callback
                return try { startActivityForResult(params.createIntent(),700);true } catch(e:Exception) { chooser=null;callback.onReceiveValue(null);false }
            }
        }
        tts=TextToSpeech(this,this)
        if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)!=PackageManager.PERMISSION_GRANTED)
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS),702)
        connectGlasses()
        retryWorkbench.run()
    }
    private fun connectGlasses() {
        val token=intent.getStringExtra(CONSTANT.EXTRA_TOKEN)
        val request=Intent(this,PaBackgroundService::class.java).putExtra("cxr_token",token)
        try {
            startForegroundService(request)
            bound=bindService(Intent(this,PaBackgroundService::class.java),binding,Context.BIND_AUTO_CREATE)
        } catch(_:Exception){status.text="无法开启后台连接，请检查附近设备权限并重新进入 PA"}
    }
    private fun requestGlassesCamera() {
        status.text = "正在向 Rokid AI 请求眼镜相机授权"
        val result = AuthorizationHelper.requestAuthorization(this,
            permissions = arrayOf(GlassPermission.MICROPHONE, GlassPermission.CAMERA, GlassPermission.DEVICE_MANAGE),
            requestCode = CAMERA_AUTH_REQUEST)
        if (result != null) finishCameraAuthorization(result.first, result.second)
    }

    private fun finishCameraAuthorization(resultCode: Int, data: Intent?) {
        val result = AuthorizationHelper.parseAuthorizationResult(resultCode, data)
        if (result !is AuthResult.AuthSuccess || !AuthorizationHelper.hasGlassPermission(GlassPermission.CAMERA)) {
            status.text = "请在 Rokid AI 中允许眼镜相机，再试一次"
            return
        }
        val request = Intent(this, PaBackgroundService::class.java).putExtra("cxr_token", result.token)
        status.text = if (runCatching { startForegroundService(request) }.isSuccess)
            "眼镜相机已授权，请再点一次拍照" else "眼镜相机已授权，请重新打开随身助手"
    }

    private fun attachPhoto(data: ByteArray?, error: String?) {
        if (isDestroyed || !foreground) return
        if (error != null) {
            status.text = error
            return
        }
        if (data == null || data.size > 4_000_000 ||
            android.graphics.BitmapFactory.decodeByteArray(data, 0, data.size) == null) {
            status.text = "未收到有效图像"
            return
        }
        cameraVerified = true
        val encoded=Base64.encodeToString(data, Base64.NO_WRAP)
        val mime = photoMime(data)
        web.evaluateJavascript("window.paAcceptGlassesPhoto && window.paAcceptGlassesPhoto(${JSONObject.quote(encoded)},${JSONObject.quote(mime)})", null)
        status.text = "眼镜照片已附加，请输入问题后提交；照片未自动发送"
    }
    private fun photoMime(data: ByteArray) =
        if (data.size > 2 && data[0].toInt().and(255) == 255 && data[1].toInt().and(255) == 216)
            "image/jpeg" else "image/png"

    private fun reviewPhoto(data: ByteArray) {
        if (isDestroyed || !foreground || data.isEmpty() || data.size > 4_000_000) return
        val encoded = Base64.encodeToString(data, Base64.NO_WRAP)
        web.evaluateJavascript("window.paReviewGlassesPhoto?.(${JSONObject.quote(encoded)},${JSONObject.quote(photoMime(data))})", null)
    }
    inner class Bridge {
        @JavascriptInterface fun openExactAlarmSettings() {
            runOnUiThread {
                runCatching {
                    startActivity(Intent(android.provider.Settings.ACTION_REQUEST_SCHEDULE_EXACT_ALARM,
                        android.net.Uri.fromParts("package", packageName, null)))
                }
            }
        }

        @JavascriptInterface fun exportMemories(raw:String) {
            if (raw.toByteArray(Charsets.UTF_8).size>2000000) {runOnUiThread {status.text="导出内容过大，请在电脑工作台导出"};return}
            runOnUiThread {
                if (pendingExport!=null) {status.text="已有导出操作等待选择位置";return@runOnUiThread}
                pendingExport=raw.toByteArray(Charsets.UTF_8)
                val request=Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
                    addCategory(Intent.CATEGORY_OPENABLE);type="application/json"
                    putExtra(Intent.EXTRA_TITLE,"personal-memories.json")
                }
                try {startActivityForResult(request,701)} catch(_:Exception) {pendingExport=null;status.text="无法打开系统保存窗口"}
            }
        }

        @JavascriptInterface fun diagnostics():String = JSONObject(background?.diagnostics()?:"{}")
            .put("reply_chars",latestReplyChars).put("tts_ready",ttsReady).put("speech_state",speechState)
            .put("speech_chunks",speechChunks).put("completed_chunks",completedChunks)
            .put("speech_stop_reason",speechStopReason).put("call_state",calls.latestState)
            .put("call_monitor_ready",calls.ready).put("glasses_media_available", playback.findOutput(background?.glassName.orEmpty()) != null).toString()
        @JavascriptInterface fun configureTransport(token:String,device:String,cursor:Long) {
            runOnUiThread {
                if(replyBearer.isNotBlank() && replyBearer!=token) {
                    clearReply()
                    web.evaluateJavascript("window.paStartGlassesPhoto?.()", null)
                }
                replyBearer=token
                if(background==null)pendingTransport=Triple(token,device,cursor)
                else background?.configure(token,device,cursor)
            }
        }
        @JavascriptInterface fun clearReplies() {runOnUiThread {clearReply()}}
        @JavascriptInterface fun disconnectTransport() {runOnUiThread {
            clearReply();replyBearer="";pendingTransport=null;background?.clearTransport()
            web.evaluateJavascript("window.paStartGlassesPhoto?.()", null)
        }}
        @JavascriptInterface fun armPhysicalKey(nonce: String, gesture: String, title: String) {
            if (!nonce.matches(Regex("[a-f0-9-]{36}")) || gesture !in setOf("single", "double")) return
            runOnUiThread {
                val report: (String) -> Unit = { result ->
                    if (!isDestroyed && workbenchLoaded) {
                        val event = JSONObject().put("nonce", nonce).put("result", result)
                        web.evaluateJavascript("window.dispatchEvent(new CustomEvent('pa-physical-key',{detail:$event}))", null)
                    }
                }
                if (!foreground || !workbenchLoaded || audio.audioStarted.value ||
                    speechState in setOf("checking", "waiting_route", "queued", "speaking") ||
                    background?.startPhysicalKeys(nonce, gesture, title.take(40), report) != true) {
                    report("unavailable")
                }
            }
        }
        @JavascriptInterface fun cancelPhysicalKey() {
            runOnUiThread { background?.cancelPhysicalKeys() }
        }
        @JavascriptInterface fun hasCamera():Boolean = cameraVerified
        @JavascriptInterface fun present(raw:String) {
            if(raw.length>1000000){runOnUiThread {clearReply();status.text="回复过长，请在手机查看"};return}
            runCatching {
                val event=JSONObject(raw);val p=event.optJSONObject("payload")
                runOnUiThread {
                    if(event.optString("type")=="output.answer" && p!=null) {
                        if(p.optString("status")=="cleared")clearReply()
                        else {
                            latestReplyId=event.optString("message_id")
                            latestReplyChars=speechText(p).length
                        }
                    }
                    background?.presentFromWeb(raw)
                }
            }
        }
    }
    private fun stopSpeaking() {
        speechGeneration++
        playback.stop()
        speechState = "stopped"
    }
    private fun interruptSpeech(reason: String) {
        if (speechState !in listOf("checking", "waiting_route", "queued", "speaking")) return
        stopSpeaking()
        speechStopReason = reason
        status.text = when (reason) {
            "call", "call_audio_mode" -> "来电或通话已停止朗读，挂断后可手动重读"
            "route_unavailable" -> "眼镜媒体音频不可用，连接恢复后可点朗读重试"
            "audio_focus" -> "其他音频正在使用，朗读已停止"
            else -> "语音播放失败，请重试"
        }
    }
    private fun clearReply() {
        latestReplyId="";latestReplyChars=0
        stopSpeaking()
        speechChunks=0;completedChunks=0
    }
    private fun speechText(payload: JSONObject): String {
        val lines=payload.optJSONArray("lines")?:JSONArray()
        return PaSpeechText.reply(payload.optString("detail"),(0 until lines.length()).map {lines.optString(it)})
    }
    private fun readReply() {
        if(!ttsReady || !serviceReady || !bluetoothReady){status.text="朗读不可用：请检查眼镜连接及手机中文语音引擎";return}
        val messageId=latestReplyId
        val bearer=replyBearer
        if(messageId.isBlank() || latestReplyChars==0){status.text="还没有可朗读的回复，请先交给助手";return}
        if(bearer.isBlank()){status.text="请先连接 PA 再朗读";return}
        if (speechState in setOf("checking", "waiting_route")) return
        if (checkSelfPermission(Manifest.permission.READ_PHONE_STATE) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.READ_PHONE_STATE), 703)
            return
        }
        if (!calls.start() || calls.isBusy() || outputManager.mode != AudioManager.MODE_NORMAL) {
            status.text = "通话中或无法确认来电状态，请稍后重试"
            return
        }
        stopSpeaking()
        speechStopReason = ""
        val session=speechGeneration
        speechState="checking"
        replyChecks.execute {
            val payload=runCatching {PaReply.read(backend,messageId,bearer)}.getOrNull()
            runOnUiThread {
                if(isDestroyed || session!=speechGeneration)return@runOnUiThread
                if(messageId!=latestReplyId || bearer!=replyBearer){stopSpeaking();return@runOnUiThread}
                when {
                    payload==null -> {stopSpeaking();status.text="暂时无法核对回复，请重试"}
                    payload.optString("status")=="cleared" -> {clearReply();status.text="这段历史对话已清除"}
                    else -> speak(speechText(payload))
                }
            }
        }
    }
    private fun speak(text: String, deadline: Long = android.os.SystemClock.elapsedRealtime() + 6_000L) {
        val engine = tts ?: return
        if (calls.isBusy() || outputManager.mode != AudioManager.MODE_NORMAL) {
            interruptSpeech("call")
            return
        }
        val selected = playback.findOutput(background?.glassName.orEmpty())
        if (selected == null) {
            if (!foreground || !bluetoothReady || android.os.SystemClock.elapsedRealtime() >= deadline) {
                interruptSpeech("route_unavailable")
                return
            }
            speechState = "waiting_route"
            status.text = "正在等待眼镜媒体音频"
            val session = speechGeneration
            handler.postDelayed({ if (session == speechGeneration && foreground) speak(text, deadline) }, 350)
            return
        }
        val parts = PaSpeechText.chunks(text, minOf(1000, TextToSpeech.getMaxSpeechInputLength()))
        if (parts.isEmpty()) { stopSpeaking(); status.text = "还没有可朗读的回复，请先交给助手"; return }
        speechChunks = parts.size
        completedChunks = 0
        speechState = "queued"
        status.text = "正在准备眼镜朗读"
        playback.start(engine, selected, parts)
    }
    private fun finishRecording(send:Boolean=true) {
        handler.removeCallbacks(stopRecording)
        if (!audioReady || !audio.audioStarted.value) return
        audio.stopAudio();record.text="眼镜录音"
        val file=audio.lastRecordingFile()
        if (send && file!=null && file.length()<2000000) {
            val encoded=Base64.encodeToString(file.readBytes(),Base64.NO_WRAP)
            web.evaluateJavascript("window.paAcceptGlassesAudio && window.paAcceptGlassesAudio(${JSONObject.quote(encoded)})",null)
            status.text="录音已交给 PA 转写；请核对文字后提交"
        } else status.text="录音已停止，未提交音频"
    }
    override fun onInit(code:Int) {
        if (code==TextToSpeech.SUCCESS) {
            val result=tts?.setLanguage(Locale.SIMPLIFIED_CHINESE)
            ttsReady=result!=null && result>=TextToSpeech.LANG_AVAILABLE
            tts?.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
                override fun onStart(id: String?) {}
                override fun onDone(id: String?) = runOnUiThread { if (!isDestroyed) playback.onSynthesized(id) }
                @Deprecated("") override fun onError(id: String?) = reportError(id)
                override fun onError(id: String?, errorCode: Int) = reportError(id)
                private fun reportError(id: String?) = runOnUiThread { if (!isDestroyed) playback.onError(id) }
            })
        }
    }
    @Deprecated("") override fun onActivityResult(requestCode:Int,resultCode:Int,data:Intent?) {
        super.onActivityResult(requestCode,resultCode,data)
        if (requestCode == CAMERA_AUTH_REQUEST) {
            finishCameraAuthorization(resultCode, data)
            return
        }
        if (requestCode==701) {
            val bytes=pendingExport;pendingExport=null
            val uri=data?.data
            if (resultCode==RESULT_OK && uri!=null && bytes!=null) {
                try {
                    val stream=contentResolver.openOutputStream(uri) ?: throw java.io.IOException("missing stream")
                    stream.use {it.write(bytes)}
                    status.text="记忆已导出到你选择的位置"
                    Toast.makeText(this,"记忆已导出到你选择的位置",Toast.LENGTH_LONG).show()
                } catch (_: Exception) {
                    val removed = runCatching {
                        DocumentsContract.isDocumentUri(this, uri) && DocumentsContract.deleteDocument(contentResolver, uri)
                    }.getOrDefault(false)
                    status.text = if (removed) "导出写入失败，请重新选择保存位置"
                        else "导出写入失败，请检查保存位置是否有未完成的文件"
                }
            } else status.text="已取消导出，未写入文件"
        }
        if (requestCode==700) {chooser?.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(resultCode,data));chooser=null}
    }
    override fun onStart() {
        super.onStart()
        foreground = true
        outputManager.addOnModeChangedListener(mainExecutor, modeListener)
    }
    override fun onResume() {
        super.onResume()
        PaOfflineAlarm.reschedule(this)
        background?.refreshWearStatus()
        background?.let {syncBackground()}
        if (::web.isInitialized) {
            web.onResume()
            web.evaluateJavascript("window.dispatchEvent(new Event('pa-native-resume'))",null)
        }
    }
    override fun onStop() {
        foreground = false
        background?.dismissPendingWorkbenchWelcome()
        if (::web.isInitialized) web.evaluateJavascript("window.paClearGlassesPhotoReview?.()", null)
        background?.cancelPhysicalKeys()
        background?.cancelPhoto(cameraOwner)
        finishRecording(false)
        stopSpeaking()
        calls.stop()
        outputManager.removeOnModeChangedListener(modeListener)
        super.onStop()
    }
    @Deprecated("")
    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == 703) {
            status.text = if (grantResults.firstOrNull() == PackageManager.PERMISSION_GRANTED)
                "来电检测已启用，请再次点击朗读" else "请允许检测来电状态后再使用朗读"
        }
    }
    override fun onDestroy() {
        background?.listener=null
        background?.interruptListener=null
        if(bound){unbindService(binding);bound=false}
        pendingExport=null;handler.removeCallbacksAndMessages(null);chooser?.onReceiveValue(null)

        if (::web.isInitialized) {web.removeJavascriptInterface("PAHardware");web.destroy()}
        replyChecks.shutdownNow();tts?.shutdown();super.onDestroy()
    }
}
