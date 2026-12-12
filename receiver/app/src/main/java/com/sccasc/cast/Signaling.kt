package com.sccasc.cast

import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.util.concurrent.TimeUnit

class Signaling(private val url: String, private val listener: Listener) {
    interface Listener {
        fun onStart(info: StartInfo)
        fun onStats(text: String)
        fun onProgress(pos: Double, dur: Double)
        fun onFlush(pos: Double)
        fun onError(message: String)
        fun onClosed()
    }

    private val client = OkHttpClient.Builder()
        .connectTimeout(3, TimeUnit.SECONDS)
        .build()
    private var socket: WebSocket? = null

    fun connect(hello: String) {
        val request = Request.Builder().url(url).build()
        socket = client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                android.util.Log.d("LANCast", "WebSocket 已连接")
                webSocket.send(hello)
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                val json = try {
                    JSONObject(text)
                } catch (e: Exception) {
                    return
                }
                when (json.optString("t")) {
                    "start" -> Protocol.parseStart(text)?.let { listener.onStart(it) }
                    "stats" -> listener.onStats(text)
                    "progress" -> Protocol.parseProgress(text)?.let { (pos, dur) ->
                        listener.onProgress(pos, dur)
                    }
                    "flush" -> Protocol.parseFlush(text)?.let { listener.onFlush(it) }
                    "error" -> listener.onError(json.optString("message", "协商失败"))
                }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                android.util.Log.e("LANCast", "WebSocket 失败: ${t.javaClass.simpleName}: ${t.message}")
                listener.onError(t.message ?: "连接失败")
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                listener.onClosed()
            }
        })
    }

    fun send(text: String) {
        socket?.send(text)
    }

    fun close() {
        socket?.close(1000, "bye")
        socket = null
    }
}
