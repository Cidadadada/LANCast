package com.sccasc.cast

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetSocketAddress

class Discovery(private val onFound: (Beacon) -> Unit) {
    private var job: Job? = null
    @Volatile private var socket: DatagramSocket? = null
    @Volatile private var running = false

    fun start() {
        if (running) return
        running = true
        job = CoroutineScope(Dispatchers.IO).launch {
            val socket = DatagramSocket(null)
            this@Discovery.socket = socket
            socket.reuseAddress = true
            socket.bind(InetSocketAddress(Protocol.DISCOVERY_PORT))
            val buffer = ByteArray(2048)
            try {
                while (running) {
                    val packet = DatagramPacket(buffer, buffer.size)
                    socket.receive(packet)
                    val text = String(packet.data, 0, packet.length, Charsets.UTF_8)
                    val host = packet.address?.hostAddress ?: continue
                    Protocol.parseBeacon(text, host)?.let { onFound(it) }
                }
            } catch (e: Exception) {
                // Socket closed during shutdown.
            } finally {
                socket.close()
            }
        }
    }

    fun stop() {
        running = false
        socket?.close()
        socket = null
        job?.cancel()
        job = null
    }
}
