package com.rokid.cxrlsample.activities.pa

import android.content.Context
import android.net.Uri
import com.rokid.cxrlsample.R
import java.net.HttpURLConnection
import java.net.URI

/** The workbench and native clients share the same build-configured origin. */
internal class PaBackend(context: Context) {
    val origin = context.getString(R.string.pa_backend_origin).trim().trimEnd('/')
    private val address = URI(origin)

    init {
        require(address.host != null && address.rawUserInfo == null &&
            (address.rawPath.isEmpty() || address.rawPath == "/rokid-pa") &&
            address.rawQuery == null && address.rawFragment == null)
        require(address.scheme == "https" || origin == "http://127.0.0.1:8787")
    }

    fun allows(uri: Uri): Boolean =
        uri.scheme == address.scheme && uri.host.equals(address.host, ignoreCase = true) &&
            port(uri.scheme, uri.port) == port(address.scheme, address.port) && uri.userInfo == null &&
            (address.rawPath.isEmpty() || uri.encodedPath?.startsWith(address.rawPath + "/") == true)

    private fun port(scheme: String?, value: Int): Int = if (value != -1) value else if (scheme == "https") 443 else 80

    fun connection(path: String, bearer: String, readTimeout: Int = 8000): HttpURLConnection =
        (URI(origin + path).toURL().openConnection() as HttpURLConnection).apply {
            instanceFollowRedirects = false
            setRequestProperty("Authorization", "Bearer $bearer")
            connectTimeout = 8000
            this.readTimeout = readTimeout
        }

    fun reachable(): Boolean = runCatching {
        val conn = (URI("$origin/health").toURL().openConnection() as HttpURLConnection).apply {
            instanceFollowRedirects = false
            connectTimeout = 1500
            readTimeout = 1500
        }
        try { conn.responseCode == 200 } finally { conn.disconnect() }
    }.getOrDefault(false)
}
