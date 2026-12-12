package com.sccasc.cast

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import android.media.MediaCodec
import android.media.MediaFormat
import android.util.Base64
import android.view.Surface
import java.nio.ByteBuffer

class VideoDecoder(surface: Surface, info: VideoInfo) {
    private val codec: MediaCodec
    private val bufferInfo = MediaCodec.BufferInfo()
    @Volatile private var fed = 0
    @Volatile private var decoded = 0
    @Volatile private var dropped = 0

    init {
        val format = MediaFormat.createVideoFormat(
            MediaFormat.MIMETYPE_VIDEO_AVC, info.width, info.height,
        )
        val sps = Base64.decode(info.sps, Base64.DEFAULT)
        val pps = Base64.decode(info.pps, Base64.DEFAULT)
        // csd 必须是裸 SPS/PPS（无起始码），与带内 Annex-B 数据分开处理
        if (sps.isNotEmpty()) format.setByteBuffer("csd-0", ByteBuffer.wrap(sps))
        if (pps.isNotEmpty()) format.setByteBuffer("csd-1", ByteBuffer.wrap(pps))
        format.setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 4 * 1024 * 1024)
        codec = MediaCodec.createDecoderByType(MediaFormat.MIMETYPE_VIDEO_AVC)
        codec.configure(format, surface, null, 0)
        codec.start()
        android.util.Log.d("LANCast", "解码器已启动 ${info.width}x${info.height} sps=${sps.size} pps=${pps.size} name=${codec.name}")
    }

    /**
     * Feeds one complete Access Unit as a single input buffer.
     * One video frame may consist of many NALs (SPS/PPS/SEI/slices) sharing one
     * timestamp. MediaCodec needs the whole AU in one Annex-B buffer; feeding
     * individual slices with the same PTS makes it unable to rebuild the frame.
     */
    fun feed(au: ByteArray, timestampUs: Long, keyframe: Boolean) {
        // Short bounded wait (5ms) instead of 0: a 4K IDR takes the decoder a
        // moment to free an input buffer, and an instant 0ms poll used to drop
        // perfectly good frames whenever it was briefly busy. Still far below
        // one frame interval, so the UDP receive thread never stalls badly.
        val index = codec.dequeueInputBuffer(5_000L)
        if (index >= 0) {
            val buffer = codec.getInputBuffer(index) ?: return
            buffer.clear()
            if (buffer.capacity() < au.size) {
                dropped++
                return
            }
            buffer.put(au)
            val flags = if (keyframe) MediaCodec.BUFFER_FLAG_KEY_FRAME else 0
            codec.queueInputBuffer(index, 0, au.size, timestampUs, flags)
            fed++
            if (fed <= 3 || fed % 120 == 0) {
                android.util.Log.d("LANCast", "提交 AU#$fed size=${au.size} pts=$timestampUs key=$keyframe")
            }
        } else {
            dropped++
        }
        drain()
    }

    /** Drop all queued frames after a seek; the next AU is a fresh start. */
    fun flush() {
        try { codec.flush() } catch (_: Exception) {}
    }

    fun stats(): String = "提交${fed}/解码${decoded}/丢弃${dropped}"

    private fun drain() {
        while (true) {
            val index = codec.dequeueOutputBuffer(bufferInfo, 0)
            when {
                index == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED -> {
                    android.util.Log.d("LANCast", "输出格式变化: ${codec.outputFormat}")
                }
                index == MediaCodec.INFO_TRY_AGAIN_LATER -> return
                index < 0 -> return
                else -> {
                    decoded++
                    if (decoded <= 3 || decoded % 60 == 0) {
                        android.util.Log.d("LANCast", "解码输出帧#$decoded size=${bufferInfo.size} pts=${bufferInfo.presentationTimeUs}")
                    }
                    codec.releaseOutputBuffer(index, true)
                }
            }
        }
    }

    fun stop() {
        // A queued hot switch may call stop() while a receive coroutine is
        // still feeding this codec. MediaCodec throws IllegalStateException
        // in that race; letting it escape used to kill the whole app.
        try { codec.stop() } catch (_: Exception) {}
        try { codec.release() } catch (_: Exception) {}
    }
}

class AudioPlayer(info: AudioInfo) {
    private val codec: MediaCodec
    private val track: AudioTrack
    private val bufferInfo = MediaCodec.BufferInfo()

    init {
        val format = MediaFormat.createAudioFormat(
            MediaFormat.MIMETYPE_AUDIO_AAC, info.rate, info.channels,
        )
        val asc = Base64.decode(info.asc, Base64.DEFAULT)
        if (asc.isNotEmpty()) format.setByteBuffer("csd-0", ByteBuffer.wrap(asc))
        codec = MediaCodec.createDecoderByType(MediaFormat.MIMETYPE_AUDIO_AAC)
        codec.configure(format, null, null, 0)
        codec.start()

        val channelMask = if (info.channels >= 2) {
            AudioFormat.CHANNEL_OUT_STEREO
        } else {
            AudioFormat.CHANNEL_OUT_MONO
        }
        val minimum = AudioTrack.getMinBufferSize(
            info.rate, channelMask, AudioFormat.ENCODING_PCM_16BIT,
        )
        track = AudioTrack.Builder()
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_MOVIE)
                    .build(),
            )
            .setAudioFormat(
                AudioFormat.Builder()
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .setSampleRate(info.rate)
                    .setChannelMask(channelMask)
                    .build(),
            )
            .setBufferSizeInBytes(maxOf(minimum * 4, 8192))
            .setTransferMode(AudioTrack.MODE_STREAM)
            .build()
        track.play()
    }

    fun feed(packet: ByteArray, timestampUs: Long) {
        val index = codec.dequeueInputBuffer(10_000L)
        if (index >= 0) {
            val buffer = codec.getInputBuffer(index) ?: return
            buffer.clear()
            buffer.put(packet)
            codec.queueInputBuffer(index, 0, packet.size, timestampUs, 0)
        }
        drain()
    }

    private fun drain() {
        while (true) {
            val index = codec.dequeueOutputBuffer(bufferInfo, 0)
            if (index < 0) return
            val output = codec.getOutputBuffer(index) ?: return
            output.position(bufferInfo.offset)
            output.limit(bufferInfo.offset + bufferInfo.size)
            val pcm = ByteArray(bufferInfo.size)
            output.get(pcm)
            if (pcm.isNotEmpty()) track.write(pcm, 0, pcm.size)
            codec.releaseOutputBuffer(index, false)
        }
    }

    /** Drop audio buffered before a seek so A/V restart together. */
    fun flush() {
        try { codec.flush() } catch (_: Exception) {}
        // After a seek the decoder may emit nothing for a moment; a full
        // stop/flush/play cycle restarts AudioTrack cleanly. A bare flush()
        // left the projector silent until the next reconnect.
        try { track.stop() } catch (_: Exception) {}
        try { track.flush() } catch (_: Exception) {}
        try { track.play() } catch (_: Exception) {}
    }

    fun stop() {
        // Same teardown race as the video decoder: a rapid mode/quality
        // change can stop the Track while a UDP thread is writing to it.
        try { track.stop() } catch (_: Exception) {}
        try { track.release() } catch (_: Exception) {}
        try { codec.stop() } catch (_: Exception) {}
        try { codec.release() } catch (_: Exception) {}
    }
}
