package com.rokid.cxrlsample.activities.pa

import android.Manifest
import android.app.AlarmManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import com.rokid.cxrlsample.activities.main.MainActivity
import org.json.JSONArray
import org.json.JSONObject
import java.security.KeyStore
import java.time.Instant
import java.time.OffsetDateTime
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** A local notification fallback for confirmed, ordinary reminders. */
internal object PaOfflineAlarm {
    private const val TAG = "pa-offline"
    @Volatile var onLocallyNotified: ((String) -> Unit)? = null
    private fun prefs(ctx: Context) = ctx.getSharedPreferences(TAG, Context.MODE_PRIVATE)

    private fun key(): SecretKey {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (ks.getKey(TAG, null) as? SecretKey)?.let { return it }
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").apply {
            init(KeyGenParameterSpec.Builder(TAG, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build())
        }.generateKey()
    }

    private fun load(ctx: Context): JSONObject = runCatching {
        val raw = Base64.decode(prefs(ctx).getString("sealed", null) ?: return JSONObject(), Base64.NO_WRAP)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, raw.copyOfRange(0, 12)))
        JSONObject(cipher.doFinal(raw.copyOfRange(12, raw.size)).toString(Charsets.UTF_8))
    }.getOrDefault(JSONObject())

    private fun store(ctx: Context, data: JSONObject): Boolean = runCatching {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key())
        val raw = cipher.iv + cipher.doFinal(data.toString().toByteArray(Charsets.UTF_8))
        prefs(ctx).edit().putString("sealed", Base64.encodeToString(raw, Base64.NO_WRAP)).commit()
    }.getOrDefault(false)

    private fun pending(ctx: Context) = PendingIntent.getBroadcast(
        ctx, 0, Intent(ctx, PaOfflineAlarmReceiver::class.java).setAction("pa.OFFLINE_DUE"),
        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
    )

    private data class Entry(val id: String, val due: String, val title: String) {
        val instant: Instant get() = OffsetDateTime.parse(due).toInstant()
        val key get() = "$id:$due"
    }

    private fun entries(data: JSONObject): List<Entry> {
        val arr = data.optJSONArray("reminders") ?: return emptyList()
        return (0 until minOf(128, arr.length())).mapNotNull { index ->
            runCatching {
                val row = arr.getJSONObject(index)
                Entry(row.getString("id"), row.getString("due_at"), row.getString("title"))
                    .also { it.instant }
            }.getOrNull()
        }
    }

    fun exactAvailable(ctx: Context): Boolean = ctx.getSystemService(AlarmManager::class.java).canScheduleExactAlarms()

    private fun arm(ctx: Context, data: JSONObject) {
        val alarms = ctx.getSystemService(AlarmManager::class.java)
        val trigger = pending(ctx)
        alarms.cancel(trigger)
        val next = entries(data).minOfOrNull { it.instant.toEpochMilli() } ?: return
        if (!alarms.canScheduleExactAlarms()) return
        runCatching { alarms.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, next, trigger) }
    }

    @Synchronized fun replace(ctx: Context, snapshot: JSONObject) {
        val current = load(ctx)
        val reminders = if (snapshot.optBoolean("offline_enabled")) snapshot.optJSONArray("reminders") else null
        current.put("reminders", reminders ?: JSONArray())
        if (store(ctx, current)) arm(ctx, current)
    }

    @Synchronized fun reschedule(ctx: Context) = arm(ctx, load(ctx))

    @Synchronized fun clear(ctx: Context) {
        ctx.getSystemService(AlarmManager::class.java).cancel(pending(ctx))
        prefs(ctx).edit().remove("sealed").commit()
        val manager = ctx.getSystemService(NotificationManager::class.java)
        manager.activeNotifications.filter { it.notification.channelId == TAG }
            .forEach { manager.cancel(it.tag, it.id) }
    }

    @Synchronized fun wasNotified(ctx: Context, id: String, due: String): Boolean =
        load(ctx).optJSONObject("notified")?.has("$id:$due") == true

    @Synchronized fun deliver(ctx: Context, backendReachable: Boolean) {
        val current = load(ctx)
        val now = Instant.now()
        val saved = current.optJSONObject("notified") ?: JSONObject()
        val manager = ctx.getSystemService(NotificationManager::class.java)
        val postAllowed = Build.VERSION.SDK_INT < 33 ||
            ctx.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED
        val allowed = postAllowed && manager.areNotificationsEnabled()
        manager.createNotificationChannel(NotificationChannel(TAG, "PA 离线提醒", NotificationManager.IMPORTANCE_HIGH))
        saved.keys().asSequence().filter { saved.optLong(it) < now.minusSeconds(86400).toEpochMilli() }
            .toList().forEach { saved.remove(it) }
        val future = JSONArray()
        for (entry in entries(current)) {
            if (entry.instant > now) {
                future.put(JSONObject().put("id",entry.id).put("due_at",entry.due).put("title",entry.title))
            } else if (!backendReachable && allowed && !saved.has(entry.key) &&
                manager.getNotificationChannel(TAG).importance != NotificationManager.IMPORTANCE_NONE &&
                entry.instant >= now.minusSeconds(120)) {
                val open = PendingIntent.getActivity(ctx,0,Intent(ctx,MainActivity::class.java),PendingIntent.FLAG_IMMUTABLE)
                val public = Notification.Builder(ctx,TAG).setSmallIcon(android.R.drawable.ic_dialog_info)
                    .setContentTitle("PA 提醒").build()
                val notice = Notification.Builder(ctx,TAG).setSmallIcon(android.R.drawable.ic_dialog_info)
                    .setContentTitle(entry.title).setContentText("离线提醒 · 到点")
                    .setVisibility(Notification.VISIBILITY_PRIVATE).setPublicVersion(public)
                    .setContentIntent(open).setAutoCancel(true).build()
                manager.notify(entry.key,0,notice)
                saved.put(entry.key,now.toEpochMilli())
                onLocallyNotified?.invoke(entry.title)
            }
        }
        current.put("reminders",future).put("notified",saved)
        if (store(ctx,current)) arm(ctx,current)
    }
}

class PaOfflineAlarmReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action == AlarmManager.ACTION_SCHEDULE_EXACT_ALARM_PERMISSION_STATE_CHANGED) {
            PaOfflineAlarm.reschedule(context)
            return
        }
        if (intent.action != "pa.OFFLINE_DUE") return
        val result = goAsync()
        Thread({
            try {
                val online = runCatching { PaBackend(context).reachable() }.getOrDefault(false)
                PaOfflineAlarm.deliver(context,online)
            } catch (error: RuntimeException) {
                android.util.Log.w("PaOfflineAlarm", "Offline delivery failed", error)
            } finally { result.finish() }
        },"pa-offline-alarm").start()
    }
}
