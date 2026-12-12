package com.sccasc.cast

import org.json.JSONObject

data class Beacon(
    val id: String,
    val name: String,
    val sig: Int,
    val host: String,
)

data class VideoInfo(
    val width: Int,
    val height: Int,
    val fps: Int,
    val port: Int,
    val sps: String,
    val pps: String,
)

data class AudioInfo(
    val rate: Int,
    val channels: Int,
    val port: Int,
    val frameSize: Int,
    val asc: String,
)

data class SubtitleCue(
    val start: Double,
    val end: Double,
    val text: String,
)

/** Everything the server sends with a new stream, including push-mode extras. */
data class StartInfo(
    val video: VideoInfo,
    val audio: AudioInfo,
    val duration: Double,
    val seekable: Boolean,
    val cues: List<SubtitleCue>,
)

object Protocol {
    const val VERSION = 1
    const val DISCOVERY_PORT = 42100
    const val SIGNALING_PORT = 42101

    fun parseBeacon(text: String, host: String): Beacon? = try {
        val json = JSONObject(text)
        if (json.optString("t") != "beacon" || json.optInt("v") != VERSION) {
            null
        } else {
            Beacon(
                id = json.optString("id"),
                name = json.optString("name", "未知设备"),
                sig = json.optInt("sig", 42101),
                host = host,
            )
        }
    } catch (e: Exception) {
        null
    }

    fun hello(id: String, name: String, width: Int, height: Int, fps: Int): String =
        JSONObject()
            .put("t", "hello")
            .put("v", VERSION)
            .put("id", id)
            .put("name", name)
            .put("display", JSONObject()
                .put("w", width).put("h", height).put("fps", fps))
            .put("codecs", listOf("h264"))
            .put("audio", listOf("aac"))
            .toString()

    fun parseStart(text: String): StartInfo? {
        val json = try { JSONObject(text) } catch (e: Exception) { return null }
        if (json.optString("t") != "start") return null
        return try {
            val video = json.getJSONObject("video")
            val audio = json.getJSONObject("audio")
            val cues = ArrayList<SubtitleCue>()
            val arr = json.optJSONArray("cues")
            if (arr != null) {
                for (i in 0 until arr.length()) {
                    val cue = arr.optJSONObject(i) ?: continue
                    cues.add(
                        SubtitleCue(
                            start = cue.optDouble("s", 0.0),
                            end = cue.optDouble("e", 0.0),
                            text = cue.optString("text", ""),
                        )
                    )
                }
            }
            StartInfo(
                video = VideoInfo(
                    width = video.optInt("w", 1920),
                    height = video.optInt("h", 1080),
                    fps = video.optInt("fps", 60),
                    port = video.optInt("port"),
                    sps = video.optString("sps"),
                    pps = video.optString("pps"),
                ),
                audio = AudioInfo(
                    rate = audio.optInt("rate", 48000),
                    channels = audio.optInt("channels", 2),
                    port = audio.optInt("port"),
                    frameSize = audio.optInt("frame_size", 1024),
                    asc = audio.optString("asc"),
                ),
                duration = json.optDouble("duration", 0.0),
                seekable = json.optBoolean("seekable", false),
                cues = cues,
            )
        } catch (e: Exception) {
            null
        }
    }

    /** Receiver -> sender: jump to *posSeconds* without renegotiating. */
    fun seek(posSeconds: Double): String = JSONObject()
        .put("t", "seek")
        .put("pos", posSeconds)
        .toString()

    fun parseProgress(text: String): Pair<Double, Double>? {
        val json = try { JSONObject(text) } catch (e: Exception) { return null }
        if (json.optString("t") != "progress") return null
        return Pair(json.optDouble("pos", 0.0), json.optDouble("dur", 0.0))
    }

    fun parseFlush(text: String): Double? {
        val json = try { JSONObject(text) } catch (e: Exception) { return null }
        if (json.optString("t") != "flush") return null
        return json.optDouble("pos", 0.0)
    }

    fun simple(type: String): String = JSONObject().put("t", type).toString()

    fun keyframe(): String = simple("keyframe")
}
