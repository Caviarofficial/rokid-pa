package com.rokid.cxrlsample.activities.pa

import android.net.Uri
import org.json.JSONObject
import java.io.IOException

internal object PaReply {
    fun read(backend: PaBackend, messageId: String, bearer: String): JSONObject {
        require(messageId.isNotBlank() && bearer.isNotBlank())
        val connection = backend.connection("/v1/messages/${Uri.encode(messageId)}", bearer)
        try {
            if (connection.responseCode != 200) throw IOException("reply unavailable")
            val event = connection.inputStream.bufferedReader(Charsets.UTF_8).use { JSONObject(it.readText()) }
            if (event.getString("type") != "output.answer" || event.getString("message_id") != messageId) {
                throw IOException("reply invalid")
            }
            return event.getJSONObject("payload")
        } finally {
            connection.disconnect()
        }
    }
}
