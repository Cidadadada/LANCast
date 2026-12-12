package com.sccasc.cast

import java.io.ByteArrayOutputStream

data class RtpPacket(
    val marker: Boolean,
    val pt: Int,
    val seq: Int,
    val timestamp: Long,
    val ssrc: Int,
    val payload: ByteArray,
)

object Rtp {
    fun parse(data: ByteArray): RtpPacket? {
        if (data.size < 12) return null
        val first = data[0].toInt() and 0xFF
        if ((first shr 6) != 2) return null
        val headerLength = 12 + (first and 0x0F) * 4
        if (data.size <= headerLength) return null
        val second = data[1].toInt() and 0xFF
        var timestamp = 0L
        for (i in 4..7) {
            timestamp = (timestamp shl 8) or ((data[i].toInt() and 0xFF).toLong())
        }
        var ssrc = 0
        for (i in 8..11) {
            ssrc = (ssrc shl 8) or (data[i].toInt() and 0xFF)
        }
        return RtpPacket(
            marker = (second and 0x80) != 0,
            pt = second and 0x7F,
            seq = ((data[2].toInt() and 0xFF) shl 8) or (data[3].toInt() and 0xFF),
            timestamp = timestamp,
            ssrc = ssrc,
            payload = data.copyOfRange(headerLength, data.size),
        )
    }
}

/** Rebuilds NAL units from RFC 6184 single-NAL and FU-A payloads. */
class H264Reassembler {
    private var pending: ByteArrayOutputStream? = null

    fun add(payload: ByteArray): ByteArray? {
        if (payload.isEmpty()) return null
        val nalType = payload[0].toInt() and 0x1F
        if (nalType != 28) {
            pending = null
            return payload
        }
        if (payload.size < 3) return null
        val indicator = payload[0].toInt() and 0xE0
        val fuHeader = payload[1].toInt()
        val originalType = fuHeader and 0x1F
        if ((fuHeader and 0x80) != 0) {
            pending = ByteArrayOutputStream().also {
                it.write(indicator or originalType)
            }
        }
        val stream = pending ?: return null
        stream.write(payload, 2, payload.size - 2)
        if ((fuHeader and 0x40) != 0) {
            val nal = stream.toByteArray()
            pending = null
            return nal
        }
        return null
    }
}
