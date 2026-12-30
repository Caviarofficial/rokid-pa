package com.rokid.cxrlsample.activities.pa

import android.media.AudioAttributes
import android.media.AudioDeviceCallback
import android.media.AudioDeviceInfo
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.media.MediaPlayer
import android.os.Bundle
import android.os.Build
import android.os.Handler
import android.os.ParcelFileDescriptor
import android.speech.tts.TextToSpeech
import android.system.Os
import android.system.OsConstants

/** Owns the queued speech, audio focus, and actual media output for one manual read. */
internal class PaGlassesPlayback(
    private val audio: AudioManager,
    private val handler: Handler,
    private val interrupted: (String) -> Unit,
    private val progress: (Int, Boolean) -> Unit
) {
    private val attributes = AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build()
    private var output: AudioDeviceInfo? = null
    private var player: MediaPlayer? = null
    private var descriptor: ParcelFileDescriptor? = null
    private var focus: AudioFocusRequest? = null
    private var engine: TextToSpeech? = null
    private var parts = emptyList<String>()
    private var index = 0
    private var utterance = ""
    private var sequence = 0L
    private var focusEpoch = 0
    private val routeDeadline = Runnable { interrupted("route_unavailable") }
    private var routePoll: Runnable? = null
    private val routeDevices = object : AudioDeviceCallback() {
        override fun onAudioDevicesRemoved(removed: Array<out AudioDeviceInfo>) {
            if (removed.any { it.id == output?.id }) {
                player?.setVolume(0f, 0f)
                interrupted("route_unavailable")
            }
        }
    }

    fun findOutput(glassName: String): AudioDeviceInfo? {
        val candidates = audio.getDevices(AudioManager.GET_DEVICES_OUTPUTS).filter {
            it.type in setOf(AudioDeviceInfo.TYPE_BLUETOOTH_A2DP, AudioDeviceInfo.TYPE_BLE_HEADSET,
                AudioDeviceInfo.TYPE_BLE_SPEAKER)
        }
        if (glassName.isNotBlank()) {
            val exact = candidates.filter { it.productName.toString().equals(glassName, ignoreCase = true) }
            if (exact.isNotEmpty()) return exact.firstOrNull { it.type == AudioDeviceInfo.TYPE_BLUETOOTH_A2DP } ?: exact.first()
        }
        return candidates.singleOrNull {
            val name = it.productName.toString()
            name.startsWith("Glasses_", ignoreCase = true) || name.startsWith("Rokid", ignoreCase = true)
        }
    }

    fun start(tts: TextToSpeech, selected: AudioDeviceInfo, chunks: List<String>) {
        val epoch = ++focusEpoch
        val request = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT)
            .setAudioAttributes(attributes)
            .setWillPauseWhenDucked(true)
            .setOnAudioFocusChangeListener({ change ->
                if (change < 0 && epoch == focusEpoch && output != null) interrupted("audio_focus")
            }, handler).build()
        if (audio.requestAudioFocus(request) != AudioManager.AUDIOFOCUS_REQUEST_GRANTED) {
            interrupted("audio_focus")
            return
        }
        focus = request
        engine = tts
        output = selected
        parts = chunks
        index = 0
        audio.registerAudioDeviceCallback(routeDevices, handler)
        synthesize()
    }

    private fun synthesize() {
        val tts = engine ?: return
        utterance = "pa-file-${++sequence}"
        val result = runCatching {
            val fd = Os.memfd_create("pa-speech", OsConstants.MFD_CLOEXEC)
            val memory = try { ParcelFileDescriptor.dup(fd) } finally { Os.close(fd) }
            descriptor = memory
            memory.dup().use { tts.synthesizeToFile(parts[index], Bundle(), it, utterance) }
        }.getOrNull()
        if (result != TextToSpeech.SUCCESS) interrupted("speech_error")
    }

    fun onSynthesized(id: String?) {
        if (id != utterance || id.isNullOrEmpty()) return
        utterance = ""
        val selected = output ?: return
        val memory = descriptor ?: return
        val media = MediaPlayer()
        player = media
        try {
            media.setAudioAttributes(attributes)
            media.setDataSource(memory.fileDescriptor)
            memory.close()
            descriptor = null
            if (!media.setPreferredDevice(selected)) {
                interrupted("route_unavailable")
                return
            }
            media.setVolume(0f, 0f)
            var started = false
            var routed = false
            var rewinding = false
            fun onGlasses(): Boolean = if (Build.VERSION.SDK_INT >= 36) {
                val destinations = media.routedDevices
                destinations.size == 1 && destinations[0].id == selected.id
            } else media.routedDevice?.id == selected.id
            fun confirmRoute() {
                if (player !== media || !started) return
                if (onGlasses()) {
                    if (!routed && !rewinding) {
                        rewinding = true
                        media.seekTo(0)
                    }
                } else if (routed || rewinding) {
                    media.setVolume(0f, 0f)
                    interrupted("route_unavailable")
                }
            }
            val poll = object : Runnable {
                override fun run() {
                    if (player !== media) return
                    confirmRoute()
                    if (player === media) handler.postDelayed(this, 150)
                }
            }
            routePoll = poll
            media.addOnRoutingChangedListener({ confirmRoute() }, handler)
            media.setOnSeekCompleteListener {
                if (player !== media || !rewinding) return@setOnSeekCompleteListener
                if (!onGlasses()) {
                    interrupted("route_unavailable")
                    return@setOnSeekCompleteListener
                }
                rewinding = false
                routed = true
                handler.removeCallbacks(routeDeadline)
                media.setVolume(1f, 1f)
                progress(index, false)
            }
            media.setOnPreparedListener {
                if (player === media) {
                    handler.postDelayed(routeDeadline, 2500)
                    media.start()
                    started = true
                    confirmRoute()
                    if (player === media) handler.postDelayed(poll, 150)
                }
            }
            media.setOnCompletionListener {
                if (player === media) {
                    handler.removeCallbacks(poll)
                    if (!routed) {
                        interrupted("route_unavailable")
                    } else {
                        media.release()
                        player = null
                        index++
                        val done = index == parts.size
                        val played = index
                        if (done) stop()
                        progress(played, done)
                        if (!done) synthesize()
                    }
                }
            }
            media.setOnErrorListener { _, _, _ ->
                if (player === media) interrupted("speech_error")
                true
            }
            media.prepareAsync()
        } catch (_: Exception) {
            interrupted("speech_error")
        }
    }

    fun onError(id: String?) {
        if (!id.isNullOrEmpty() && id == utterance) interrupted("speech_error")
    }

    fun stop() {
        focusEpoch++
        utterance = ""
        handler.removeCallbacks(routeDeadline)
        routePoll?.let(handler::removeCallbacks)
        routePoll = null
        player?.release()
        player = null
        engine?.stop()
        engine = null
        runCatching { descriptor?.close() }
        descriptor = null
        if (output != null) audio.unregisterAudioDeviceCallback(routeDevices)
        output = null
        focus?.let { audio.abandonAudioFocusRequest(it) }
        focus = null
        parts = emptyList()
    }
}
