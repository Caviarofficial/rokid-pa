package com.rokid.cxrlsample.activities.pa

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.UserManager
import android.util.Log

/** Restores a previously connected PA after the user's first unlock. */
class PaBootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val action = when (intent.action) {
            Intent.ACTION_BOOT_COMPLETED -> PaBackgroundService.RESTORE_AFTER_BOOT
            Intent.ACTION_MY_PACKAGE_REPLACED -> PaBackgroundService.RESTORE_AFTER_UPDATE
            else -> return
        }
        if (!context.getSystemService(UserManager::class.java).isUserUnlocked) return
        PaOfflineAlarm.reschedule(context)
        val settings = context.getSharedPreferences(PaBackgroundService.PREFS, Context.MODE_PRIVATE)
        if (!settings.getBoolean(PaBackgroundService.RESUME_ON_BOOT, false)) return
        try {
            context.startForegroundService(
                Intent(context, PaBackgroundService::class.java).setAction(action)
            )
        } catch (error: RuntimeException) {
            Log.w("PaBootReceiver", "Background recovery was not allowed: ${error.javaClass.simpleName}")
        }
    }
}
