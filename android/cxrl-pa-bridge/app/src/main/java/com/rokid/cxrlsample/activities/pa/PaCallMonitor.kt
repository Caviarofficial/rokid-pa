package com.rokid.cxrlsample.activities.pa

import android.annotation.SuppressLint
import android.content.Context
import android.telephony.SubscriptionManager
import android.telephony.TelephonyCallback
import android.telephony.TelephonyManager

/** Watches call states for each active SIM without collecting caller information. */
internal class PaCallMonitor(private val context: Context, private val interrupt: () -> Unit) {
    private val managers = mutableListOf<Pair<TelephonyManager, Listener>>()
    val ready get() = managers.isNotEmpty()
    var latestState = TelephonyManager.CALL_STATE_IDLE
        private set

    private inner class Listener : TelephonyCallback(), TelephonyCallback.CallStateListener {
        var state = TelephonyManager.CALL_STATE_IDLE
        override fun onCallStateChanged(state: Int) {
            if (managers.none { it.second === this }) return
            this.state = state
            latestState = managers.maxOf { it.second.state }
            if (state != TelephonyManager.CALL_STATE_IDLE) interrupt()
        }
    }

    @SuppressLint("MissingPermission")
    fun start(): Boolean {
        if (ready) return true
        val base = context.getSystemService(TelephonyManager::class.java) ?: return false
        return runCatching {
            val subscriptions = context.getSystemService(SubscriptionManager::class.java)
                ?.activeSubscriptionInfoList.orEmpty()
            val sources = subscriptions.map { base.createForSubscriptionId(it.subscriptionId) }
                .ifEmpty { listOf(base) }
            for (source in sources) {
                val listener = Listener()
                listener.state = source.callStateForSubscription
                managers.add(source to listener)
                source.registerTelephonyCallback(context.mainExecutor, listener)
            }
            latestState = managers.maxOf { it.second.state }
            true
        }.getOrElse { stop(); false }
    }

    @SuppressLint("MissingPermission")
    fun isBusy(): Boolean = runCatching {
        !ready || latestState != TelephonyManager.CALL_STATE_IDLE ||
            managers.any { it.first.callStateForSubscription != TelephonyManager.CALL_STATE_IDLE }
    }.getOrDefault(true)

    fun stop() {
        managers.forEach { (source, listener) -> runCatching { source.unregisterTelephonyCallback(listener) } }
        managers.clear()
        latestState = TelephonyManager.CALL_STATE_IDLE
    }
}
