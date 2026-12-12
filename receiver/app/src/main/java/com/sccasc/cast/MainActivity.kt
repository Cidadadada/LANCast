package com.sccasc.cast

import android.Manifest
import android.animation.ObjectAnimator
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.graphics.drawable.Drawable
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.Surface
import android.view.SurfaceHolder
import android.view.SurfaceView
import android.view.View
import android.view.animation.DecelerateInterpolator
import android.view.animation.LinearInterpolator
import android.view.animation.OvershootInterpolator
import android.widget.FrameLayout
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputMethodManager
import android.widget.Button
import android.widget.CheckBox
import android.widget.CompoundButton
import android.widget.EditText
import android.widget.GridLayout
import android.widget.SeekBar
import android.widget.TextView
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import org.json.JSONObject
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.util.UUID

class MainActivity : Activity() {
    private lateinit var surfaceView: SurfaceView
    private lateinit var panel: View
    private lateinit var statusText: TextView
    private lateinit var deviceList: GridLayout
    private lateinit var overlayFps: TextView
    private lateinit var overlayDiag: TextView
    private lateinit var hostInput: EditText
    private lateinit var rescanTop: View
    private lateinit var rescanEmpty: View
    private lateinit var toggleFps: CheckBox
    private lateinit var toggleDiag: CheckBox
    private lateinit var playbackControls: View
    private lateinit var seekBar: SeekBar
    private lateinit var timeText: TextView
    private lateinit var subtitleView: TextView
    private lateinit var subtitleToggle: CheckBox

    private val devices = LinkedHashMap<String, Beacon>()
    private val prefs by lazy { getSharedPreferences("lancast", Context.MODE_PRIVATE) }
    private var discovery: Discovery? = null
    private var signaling: Signaling? = null
    private var videoDecoder: VideoDecoder? = null
    private var audioPlayer: AudioPlayer? = null
    private var receiveJobs: List<Job> = emptyList()
    private var diagJob: Job? = null
    private var pendingVideo: VideoInfo? = null
    private var pendingAudio: AudioInfo? = null
    private var videoSocket: DatagramSocket? = null
    private var audioSocket: DatagramSocket? = null
    private var surfaceCallback: SurfaceHolder.Callback? = null
    @Volatile private var surfaceReady = false
    @Volatile private var playGeneration = 0
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var wakeLock: PowerManager.WakeLock? = null
    @Volatile private var networkLost = 0
    @Volatile private var lastKeyframeRequestMs = 0L

    // Push-mode playback state. The server is the only clock: the seek bar and
    // subtitles follow `progress.pos`, never a local timer.
    private var cues: List<SubtitleCue> = emptyList()
    private var mediaDuration = 0.0
    private var isSeekable = false
    private var subtitleEnabled = true
    private var userSeeking = false
    private var currentPosition = 0.0
    private var controlsHideJob: Job? = null
    @Volatile private var flushRequested = false
    @Volatile private var audioFlushRequested = false
    private var keySeekJob: Job? = null
    // Rapid quality/mode changes can deliver several `start` frames in a row.
    // Applying each one tears down the SurfaceView/decoders again and can
    // crash the app, so keep only the newest one and apply it after a pause.
    private var pendingStart: StartInfo? = null
    private var startApplyJob: Job? = null
    // Focus rings are kept per view so D-pad users can see where they are.
    private val focusRings = java.util.WeakHashMap<View, Drawable>()

    // 按压反馈：DOWN 缩放（图标可单独旋转），UP/CANCEL 弹性回弹。
    // 返回 false 让 View 继续处理触摸，原有 OnClickListener 不受影响。
    private fun attachPressAnim(view: View, scale: Float, rotateIcon: View? = null) {
        view.stateListAnimator = null
        view.setOnTouchListener { v, event ->
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    v.animate().cancel()
                    v.animate().scaleX(scale).scaleY(scale)
                        .setDuration(90)
                        .setInterpolator(DecelerateInterpolator())
                        .start()
                    rotateIcon?.let { icon ->
                        icon.animate().cancel()
                        icon.rotation = 0f
                        icon.animate().rotation(360f)
                            .setDuration(450)
                            .setInterpolator(LinearInterpolator())
                            .start()
                    }
                    false
                }
                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    v.animate().cancel()
                    v.animate().scaleX(1f).scaleY(1f)
                        .setDuration(140)
                        .setInterpolator(OvershootInterpolator(1.3f))
                        .start()
                    false
                }
                else -> false
            }
        }
    }

    // 遥控器/TV 焦点反馈：D-pad 聚焦时放大 + 亮青色描边，两者同时动画。
    // 只放大 6% 在投影仪上几乎看不出来，所以增加 foreground 描边 alpha 动画；
    // pressed 时描边让位给按压动画，避免两种反馈打架。
    private fun attachFocusScale(
        view: View,
        scale: Float = 1.10f,
        oval: Boolean = false,
    ) {
        view.isFocusable = true
        view.isFocusableInTouchMode = true
        val ring = ContextCompat.getDrawable(
            view.context,
            if (oval) R.drawable.focus_ring_oval else R.drawable.focus_ring,
        )?.mutate()
        if (ring != null) {
            ring.alpha = 0
            view.foreground = ring
            focusRings[view] = ring
        }
        view.setOnFocusChangeListener { v, hasFocus ->
            val target = if (hasFocus && !v.isPressed) scale else 1f
            v.animate().cancel()
            v.animate().scaleX(target).scaleY(target)
                .setDuration(140)
                .setInterpolator(DecelerateInterpolator())
                .start()
            focusRings[v]?.let { drawable ->
                ObjectAnimator.ofInt(drawable, "alpha", if (hasFocus) 255 else 0).apply {
                    duration = 140
                    start()
                }
            }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        surfaceView = findViewById(R.id.surface)
        panel = findViewById(R.id.panel)
        statusText = findViewById(R.id.status)
        deviceList = findViewById(R.id.devices)
        overlayFps = findViewById(R.id.overlay_fps)
        overlayDiag = findViewById(R.id.overlay_diag)
        rescanTop = findViewById(R.id.rescan_top)
        rescanEmpty = findViewById(R.id.rescan_empty)
        toggleFps = findViewById(R.id.toggle_fps)
        toggleDiag = findViewById(R.id.toggle_diag)
        playbackControls = findViewById(R.id.playback_controls)
        seekBar = findViewById(R.id.seek_bar)
        timeText = findViewById(R.id.time_text)
        subtitleView = findViewById(R.id.subtitle_view)
        subtitleToggle = findViewById(R.id.subtitle_toggle)
        subtitleToggle.isChecked = true
        subtitleToggle.setOnCheckedChangeListener { _: CompoundButton, checked: Boolean ->
            subtitleEnabled = checked
            if (!checked) subtitleView.visibility = View.GONE else renderSubtitle(currentPosition)
        }

        hostInput = findViewById(R.id.manual_host)
        hostInput.setText(prefs.getString("last_host", ""))
        hostInput.isFocusable = true
        hostInput.isFocusableInTouchMode = true
        hostInput.setOnFocusChangeListener { _, hasFocus ->
            if (hasFocus) showKeyboard()
        }
        hostInput.setOnClickListener {
            hostInput.requestFocus()
            showKeyboard()
        }
        val manualConnect = findViewById<Button>(R.id.manual_connect)
        manualConnect.setOnClickListener { connectManual() }
        attachPressAnim(manualConnect, 0.95f)
        attachFocusScale(manualConnect)
        hostInput.setOnEditorActionListener { _, actionId, _ ->
            if (actionId == EditorInfo.IME_ACTION_GO) {
                connectManual()
                true
            } else {
                false
            }
        }
        val rescanAction = View.OnClickListener {
            // Release any stale UDP sockets / decoders before reconnecting;
            // otherwise the new receiver cannot bind the same port.
            resetPlaybackState()
            signaling?.close()
            signaling = null
            startScan()
        }
        rescanTop.setOnClickListener(rescanAction)
        rescanEmpty.setOnClickListener(rescanAction)
        attachPressAnim(rescanTop, 0.88f, rescanTop)
        attachPressAnim(rescanEmpty, 0.9f, findViewById<View>(R.id.rescan_empty_icon))
        attachFocusScale(rescanTop, oval = true)
        attachFocusScale(rescanEmpty, oval = true)

        // 勾选后才显示对应信息，默认不勾选（XML checked=false）
        toggleFps.setOnCheckedChangeListener { _: CompoundButton, checked: Boolean ->
            overlayFps.visibility = if (checked) View.VISIBLE else View.GONE
        }
        toggleDiag.setOnCheckedChangeListener { _: CompoundButton, checked: Boolean ->
            overlayDiag.visibility = if (checked) View.VISIBLE else View.GONE
        }
        attachFocusScale(toggleFps, 1.08f)
        attachFocusScale(toggleDiag, 1.08f)
        attachFocusScale(subtitleToggle, 1.08f)

        // Playback controls: tap the picture or press any D-pad key to show.
        // SurfaceView must never steal focus from the buttons.
        surfaceView.isFocusable = false
        surfaceView.isFocusableInTouchMode = false
        surfaceView.setOnClickListener { showControls() }
        val btnBack = findViewById<View>(R.id.btn_back)
        val btnBack10 = findViewById<View>(R.id.btn_back10)
        val btnForward10 = findViewById<View>(R.id.btn_forward10)
        btnBack.setOnClickListener { disconnect() }
        btnBack10.setOnClickListener { seekRelative(-10.0) }
        btnForward10.setOnClickListener { seekRelative(10.0) }
        attachFocusScale(btnBack)
        attachFocusScale(btnBack10)
        attachFocusScale(btnForward10)
        attachFocusScale(seekBar, 1.02f)
        // Explicit D-pad order: remote up/down/left/right must reach +10s.
        subtitleToggle.nextFocusDownId = R.id.seek_bar
        btnBack.nextFocusDownId = R.id.seek_bar
        seekBar.nextFocusUpId = R.id.subtitle_toggle
        seekBar.nextFocusDownId = R.id.btn_back10
        btnBack10.nextFocusUpId = R.id.seek_bar
        btnBack10.nextFocusRightId = R.id.btn_forward10
        btnForward10.nextFocusUpId = R.id.seek_bar
        btnForward10.nextFocusLeftId = R.id.btn_back10

        // Projector remotes change SeekBar progress with LEFT/RIGHT without
        // ever firing onStopTrackingTouch(), so the old code only repainted
        // the bar and never sent a seek. Intercept the keys ourselves: step
        // locally, then commit after a short pause (or immediately on OK).
        seekBar.setOnKeyListener { _, keyCode, event ->
            if (!isSeekable || event.action != KeyEvent.ACTION_DOWN) {
                return@setOnKeyListener false
            }
            when (keyCode) {
                KeyEvent.KEYCODE_DPAD_LEFT, KeyEvent.KEYCODE_MINUS -> {
                    nudgeSeek(-5.0)
                    true
                }
                KeyEvent.KEYCODE_DPAD_RIGHT, KeyEvent.KEYCODE_PLUS -> {
                    nudgeSeek(5.0)
                    true
                }
                KeyEvent.KEYCODE_DPAD_CENTER, KeyEvent.KEYCODE_ENTER -> {
                    commitSeek(mediaDuration * seekBar.progress / 1000.0)
                    true
                }
                else -> false
            }
        }
        seekBar.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onProgressChanged(bar: SeekBar?, progress: Int, fromUser: Boolean) {
                if (fromUser && mediaDuration > 0) {
                    val pos = mediaDuration * progress / 1000.0
                    timeText.text = "${fmtTime(pos)} / ${fmtTime(mediaDuration)}"
                }
            }

            override fun onStartTrackingTouch(bar: SeekBar?) {
                keySeekJob?.cancel()
                userSeeking = true
                showControls(sticky = true)
            }

            override fun onStopTrackingTouch(bar: SeekBar?) {
                userSeeking = false
                commitSeek(mediaDuration * (bar?.progress ?: 0) / 1000.0)
            }
        })

        requestNotificationPermission()
        try {
            startForegroundService()
        } catch (e: Exception) {
            statusText.text = "后台服务启动失败：${e.message}"
        }
        try {
            acquireWakeLock()
        } catch (e: Exception) {
            // Some ROMs restrict wake locks; playback still works.
        }
        startScan()
        requestFirstFocus()
    }

    private fun requestNotificationPermission() {
        if (Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(
                this, Manifest.permission.POST_NOTIFICATIONS,
            ) != PackageManager.PERMISSION_GRANTED
        ) {
            ActivityCompat.requestPermissions(
                this, arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1001,
            )
        }
    }

    private fun startForegroundService() {
        val intent = Intent(this, CastService::class.java)
        if (Build.VERSION.SDK_INT >= 26) {
            startForegroundService(intent)
        } else {
            startService(intent)
        }
    }

    private fun acquireWakeLock() {
        val manager = getSystemService(Context.POWER_SERVICE) as PowerManager
        wakeLock = manager.newWakeLock(
            PowerManager.SCREEN_BRIGHT_WAKE_LOCK, "lancast:playback",
        )
        wakeLock?.acquire()
    }

    private fun startScan() {
        discovery?.stop()
        discovery = null
        devices.clear()
        renderDevices()
        statusText.setText(R.string.scanning)
        discovery = Discovery { beacon ->
            runOnUiThread {
                val added = !devices.containsKey(beacon.id)
                val wasEmpty = devices.isEmpty()
                devices[beacon.id] = beacon
                if (added) renderDevices()
                statusText.text = "发现 ${devices.size} 个设备 · 点击连接"
                // 从"无设备"到第一个设备出现：把焦点交给第一张卡片，
                // 让遥控器用户无需先找到中央的刷新按钮。
                if (wasEmpty && panel.visibility == View.VISIBLE) requestFirstFocus()
            }
        }
        discovery?.start()
    }

    private fun showKeyboard() {
        hostInput.post {
            val imm = getSystemService(Context.INPUT_METHOD_SERVICE) as InputMethodManager
            imm.showSoftInput(hostInput, InputMethodManager.SHOW_FORCED)
        }
    }

    private fun hideKeyboard() {
        val imm = getSystemService(Context.INPUT_METHOD_SERVICE) as InputMethodManager
        imm.hideSoftInputFromWindow(hostInput.windowToken, 0)
    }

    private fun connectManual() {
        val input = hostInput.text.toString().trim()
        hideKeyboard()
        val parsed = parseHost(input)
        if (parsed == null) {
            statusText.text = getString(R.string.manual_invalid)
            return
        }
        val (host, port) = parsed
        prefs.edit().putString("last_host", input).apply()
        connect(
            Beacon(id = "manual:$host:$port", name = getString(R.string.manual_device), sig = port, host = host),
        )
    }

    private fun parseHost(input: String): Pair<String, Int>? {
        if (input.isEmpty() || input.length > 253) return null
        var host = input
        var port = Protocol.SIGNALING_PORT
        if (host.contains(":")) {
            val idx = host.lastIndexOf(':')
            val parsedPort = host.substring(idx + 1).toIntOrNull() ?: return null
            if (parsedPort !in 1..65535) return null
            port = parsedPort
            host = host.substring(0, idx)
        }
        if (host.isEmpty()) return null
        val ipv4 = Regex("^(\\d{1,3}\\.){3}\\d{1,3}$")
        if (ipv4.matches(host)) {
            if (host.split('.').any { (it.toIntOrNull() ?: return null) > 255 }) return null
        } else if (!Regex("^[A-Za-z0-9.-]+$").matches(host)) {
            return null
        }
        return host to port
    }

    private fun failAndRescan(message: String) {
        android.util.Log.e("LANCast", "连接失败: $message")
        resetPlaybackState()
        signaling?.close()
        signaling = null
        showPanel()
        startScan()
        // startScan 会把状态重置为"正在扫描"，错误提示必须在之后再写
        statusText.text = message
    }

    private fun renderDevices() {
        deviceList.removeAllViews()
        // 无设备：刷新按钮显示在设备区中央，方便直接点；有设备：移到右上角
        rescanEmpty.visibility = if (devices.isEmpty()) View.VISIBLE else View.GONE
        rescanTop.visibility = if (devices.isEmpty()) View.GONE else View.VISIBLE
        if (devices.isEmpty()) {
            // 中央已有刷新按钮，这里不再重复提示文字，避免重叠
            return
        }
        for (beacon in devices.values) {
            val button = Button(this)
            button.text = getString(R.string.device_card, beacon.name, beacon.host)
            button.setOnClickListener { connect(beacon) }
            button.background = ContextCompat.getDrawable(this, R.drawable.bg_device)
            attachPressAnim(button, 0.96f)
            attachFocusScale(button)
            button.setTextColor(0xFFE6E9EF.toInt())
            button.textSize = 15f
            button.isAllCaps = false
            button.gravity = android.view.Gravity.START or android.view.Gravity.CENTER_VERTICAL
            button.setPadding(24, 20, 24, 20)
            val lp = GridLayout.LayoutParams()
            lp.width = 0
            lp.columnSpec = GridLayout.spec(GridLayout.UNDEFINED, 1f)
            lp.setMargins(8, 8, 8, 8)
            button.layoutParams = lp
            deviceList.addView(button)
        }
    }

    private fun connect(beacon: Beacon) {
        android.util.Log.d("LANCast", "连接目标: ws://${beacon.host}:${beacon.sig}/ws")
        startApplyJob?.cancel()
        startApplyJob = null
        pendingStart = null
        resetPlaybackState()
        discovery?.stop()
        statusText.text = "连接中…"
        val metrics = resources.displayMetrics
        val hello = Protocol.hello(
            UUID.randomUUID().toString(), "LANCast 投影",
            metrics.widthPixels, metrics.heightPixels, 60,
        )
        signaling?.close()
        signaling = Signaling(
            "ws://${beacon.host}:${beacon.sig}/ws",
            object : Signaling.Listener {
                override fun onStart(info: StartInfo) {
                    runOnUiThread {
                        // A burst of starts (rapid quality/mode clicks) must
                        // not stack several teardown/rebuild cycles. Keep the
                        // last negotiation and apply it after the burst.
                        pendingStart = info
                        startApplyJob?.cancel()
                        startApplyJob = scope.launch {
                            delay(220L)
                            val latest = pendingStart ?: return@launch
                            pendingStart = null
                            beginPlayback(latest)
                        }
                    }
                }

                override fun onStats(text: String) {
                    runOnUiThread {
                        val json = try {
                            JSONObject(text)
                        } catch (e: Exception) {
                            return@runOnUiThread
                        }
                        if (!toggleFps.isChecked) return@runOnUiThread
                        val fps = json.optInt("fps")
                        val latency = json.optInt("latency_ms")
                        val bitrate = json.optInt("bitrate_kbps")
                        overlayFps.text = "$fps fps · $latency ms · $bitrate kbps"
                    }
                }

                override fun onProgress(pos: Double, dur: Double) {
                    runOnUiThread { applyProgress(pos, dur) }
                }

                override fun onFlush(pos: Double) {
                    runOnUiThread { applyFlush(pos) }
                }

                override fun onError(message: String) {
                    runOnUiThread { failAndRescan(message) }
                }

                override fun onClosed() {
                    runOnUiThread { disconnect() }
                }
            },
        )
        signaling?.connect(hello)
    }

    /**
     * Tear down any previous stream completely before starting a new one.
     * Order matters: cancel the receive jobs first, then close the sockets,
     * because DatagramSocket.receive() is blocking and only unblocks (with an
     * exception) when the socket is closed. If we bind the new socket to the
     * same port while the old one is still open, bind() fails with "Address
     * already in use" and the new receiver dies silently -> black screen.
     */
    private fun resetPlaybackState() {
        // Invalidate any in-flight surface callbacks from the previous stream
        // so a late surfaceChanged cannot initialise a second decoder/socket
        // set on top of the new one.
        playGeneration++
        surfaceReady = false
        flushRequested = false
        audioFlushRequested = false
        userSeeking = false
        keySeekJob?.cancel()
        keySeekJob = null
        diagJob?.cancel()
        diagJob = null
        receiveJobs.forEach { it.cancel() }
        receiveJobs = emptyList()
        videoSocket?.close()
        videoSocket = null
        audioSocket?.close()
        audioSocket = null
        videoDecoder?.stop()
        videoDecoder = null
        audioPlayer?.stop()
        audioPlayer = null
        surfaceCallback?.let { surfaceView.holder.removeCallback(it) }
        surfaceCallback = null
        networkLost = 0
    }

    private fun beginPlayback(info: StartInfo) {
        val video = info.video
        val audio = info.audio
        // Hot switch (mirror -> push, or push -> push) must fully release the
        // old UDP ports and decoders first; otherwise the new receiver cannot
        // bind and playback stays black until the app is restarted.
        cues = info.cues
        mediaDuration = info.duration
        isSeekable = info.seekable && mediaDuration > 0
        currentPosition = 0.0
        subtitleEnabled = true
        subtitleToggle.isChecked = true
        resetPlaybackState()
        val controlsGeneration = playGeneration
        pendingVideo = video
        pendingAudio = audio
        panel.visibility = View.GONE
        surfaceView.visibility = View.VISIBLE
        overlayFps.visibility = if (toggleFps.isChecked) View.VISIBLE else View.GONE
        overlayDiag.visibility = if (toggleDiag.isChecked) View.VISIBLE else View.GONE
        overlayFps.text = "正在初始化解码器…"

        subtitleView.text = ""
        subtitleView.visibility = View.GONE
        controlsHideJob?.cancel()
        if (isSeekable) {
            playbackControls.visibility = View.VISIBLE
            seekBar.progress = 0
            timeText.text = "00:00 / ${fmtTime(mediaDuration)}"
            subtitleToggle.visibility = if (cues.isNotEmpty()) View.VISIBLE else View.GONE
            playbackControls.post {
                if (controlsGeneration != playGeneration) return@post
                if (playbackControls.visibility == View.VISIBLE &&
                    playbackControls.findFocus() == null) seekBar.requestFocus()
            }
            scheduleHideControls()
        } else {
            playbackControls.visibility = View.GONE
            subtitleToggle.visibility = View.GONE
        }

        surfaceCallback?.let { surfaceView.holder.removeCallback(it) }
        val myGeneration = playGeneration
        val callback = object : SurfaceHolder.Callback {
            override fun surfaceCreated(holder: SurfaceHolder) {
                // 不在 created 就初始化：此时尺寸可能为 0，需等 changed 拿到真实尺寸
            }

            override fun surfaceChanged(
                holder: SurfaceHolder, format: Int, width: Int, height: Int,
            ) {
                android.util.Log.d("LANCast", "Surface 就绪: ${width}x${height} gen=$myGeneration/$playGeneration")
                // Ignore callbacks belonging to a previous stream. During a
                // hot switch (mirror->push or push->mirror) the old surface's
                // changed/destroyed callbacks can still be delivered; acting
                // on them would start a second receive loop and split the
                // UDP packets in two -> black/frozen video.
                if (myGeneration != playGeneration) return
                if (width <= 0 || height <= 0) return
                runOnUiThread {
                    if (myGeneration != playGeneration) return@runOnUiThread
                    fitSurfaceToVideo(width, height)
                    onSurfaceReady(holder.surface)
                }
            }

            override fun surfaceDestroyed(holder: SurfaceHolder) {
                runOnUiThread {
                    if (myGeneration != playGeneration) return@runOnUiThread
                    // A resize (fitSurfaceToVideo) destroys and recreates the
                    // surface. Stop the whole receive pipeline here, not just
                    // the decoder, otherwise the old receiveVideo loop keeps
                    // binding 42102 and competes with the new one.
                    surfaceReady = false
                    receiveJobs.forEach { it.cancel() }
                    receiveJobs = emptyList()
                    videoSocket?.close(); videoSocket = null
                    audioSocket?.close(); audioSocket = null
                    videoDecoder?.stop()
                    videoDecoder = null
                }
            }
        }
        surfaceCallback = callback
        surfaceView.holder.addCallback(callback)

        // addCallback() does NOT replay surfaceCreated/surfaceChanged for a
        // surface that already exists. During a hot switch (push -> mirror or
        // push -> push) the SurfaceView stays visible and often keeps the exact
        // same size, so no callback fires: onSurfaceReady() never runs, the
        // receiver never sends "ready", the sender never calls begin() ->
        // frozen picture and every stat stuck at zero. Ticking the two overlay
        // boxes used to "fix" it only because their text change forced a layout
        // pass that happened to resize the surface. Initialise proactively when
        // the surface is already live; the callbacks still cover the resize /
        // first-connect cases, and the generation + surfaceReady guards keep
        // this idempotent.
        if (surfaceView.width > 0 && surfaceView.height > 0) {
            fitSurfaceToVideo(surfaceView.width, surfaceView.height)
        }
        surfaceView.post {
            if (myGeneration != playGeneration) return@post
            if (surfaceReady && videoDecoder != null) return@post
            val liveSurface = surfaceView.holder.surface
            if (liveSurface == null || !liveSurface.isValid) return@post
            if (surfaceView.width <= 0 || surfaceView.height <= 0) return@post
            fitSurfaceToVideo(surfaceView.width, surfaceView.height)
            onSurfaceReady(liveSurface)
        }
    }

    /**
     * Keep the video's aspect ratio instead of stretching it across the whole
     * screen. A 16:9 desktop forced onto an 18:9 phone looks blurred and
     * distorted; letterboxing keeps text sharp and geometry correct.
     */
    private fun fitSurfaceToVideo(screenW: Int, screenH: Int) {
        val video = pendingVideo ?: return
        if (video.width <= 0 || video.height <= 0) return
        val videoRatio = video.width.toFloat() / video.height
        val screenRatio = screenW.toFloat() / screenH
        val w: Int
        val h: Int
        if (videoRatio > screenRatio) {
            w = screenW
            h = (screenW / videoRatio).toInt()
        } else {
            h = screenH
            w = (screenH * videoRatio).toInt()
        }
        val params = surfaceView.layoutParams as FrameLayout.LayoutParams
        // Avoid a redundant layout pass: re-assigning identical params can
        // trigger a destroy/create cycle on some ROMs, which would tear down a
        // stream we just initialised. Hot switches often keep the same size.
        if (params.width == w && params.height == h &&
            params.gravity == android.view.Gravity.CENTER) return
        params.width = w
        params.height = h
        params.gravity = android.view.Gravity.CENTER
        surfaceView.layoutParams = params
        android.util.Log.d("LANCast", "Surface 比例适配: ${w}x${h} (视频 ${video.width}x${video.height})")
    }

    private fun onSurfaceReady(surface: Surface) {
        val video = pendingVideo ?: return
        val audio = pendingAudio ?: return
        // Only one initialisation per surface generation. surfaceChanged may
        // fire more than once (format change, resize); without this guard we
        // would create two decoders and two receive loops, splitting the UDP
        // stream and freezing the picture while audio still plays.
        if (surfaceReady && videoDecoder != null) return
        surfaceReady = true
        try {
            videoDecoder = VideoDecoder(surface, video)
            if (audioPlayer == null) audioPlayer = AudioPlayer(audio)
            overlayDiag.text = "连接成功 · 等待数据"
            diagJob?.cancel()
            diagJob = scope.launch {
                while (currentCoroutineContext().isActive) {
                    delay(1000L)
                    if (!toggleDiag.isChecked) continue
                    val stats = videoDecoder?.stats() ?: "无解码器"
                    overlayDiag.text = "投屏中 · $stats · 网络丢包$networkLost"
                }
            }
            // Ports were released by resetPlaybackState() in beginPlayback.
            receiveJobs = listOf(
                scope.launch(Dispatchers.IO) { receiveVideo(video.port) },
                scope.launch(Dispatchers.IO) { receiveAudio(audio.port) },
            )
            signaling?.send(Protocol.simple("ready"))
        } catch (e: Exception) {
            statusText.text = "解码器初始化失败：${e.message}"
            disconnect()
        }
    }

    private fun fmtTime(seconds: Double): String {
        val total = maxOf(0, seconds.toInt())
        return "%02d:%02d".format(total / 60, total % 60)
    }

    private fun toggleControls() {
        if (!isSeekable) return
        if (playbackControls.visibility == View.VISIBLE) {
            playbackControls.visibility = View.GONE
            controlsHideJob?.cancel()
        } else {
            showControls()
        }
    }

    private fun showControls(sticky: Boolean = false) {
        if (!isSeekable) return
        val wasHidden = playbackControls.visibility != View.VISIBLE
        playbackControls.visibility = View.VISIBLE
        // When the bar first appears, hand a focus to the remote immediately;
        // otherwise a D-pad user cannot tell that controls are available.
        if (wasHidden) {
            playbackControls.post {
                if (playbackControls.visibility == View.VISIBLE &&
                    playbackControls.findFocus() == null) {
                    seekBar.requestFocus()
                }
            }
        }
        if (sticky) {
            controlsHideJob?.cancel()
        } else {
            scheduleHideControls()
        }
    }

    private fun scheduleHideControls(delayMs: Long = 4_000L) {
        controlsHideJob?.cancel()
        controlsHideJob = scope.launch {
            delay(delayMs)
            // Focus used to keep the bar on screen forever: the seek bar asked
            // for focus as soon as it appeared, so the hide timer rescheduled
            // itself indefinitely. Only an active seek should hold the bar.
            if (!userSeeking && isSeekable &&
                playbackControls.visibility == View.VISIBLE) {
                playbackControls.clearFocus()
                playbackControls.visibility = View.GONE
            }
        }
    }

    // Projector remotes have no touch: any D-pad press during push playback
    // brings up the control bar and therefore a visible focus target.
    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        if (surfaceView.visibility == View.VISIBLE && isSeekable &&
            event.action == KeyEvent.ACTION_DOWN) {
            when (event.keyCode) {
                KeyEvent.KEYCODE_DPAD_UP, KeyEvent.KEYCODE_DPAD_DOWN,
                KeyEvent.KEYCODE_DPAD_LEFT, KeyEvent.KEYCODE_DPAD_RIGHT,
                KeyEvent.KEYCODE_DPAD_CENTER, KeyEvent.KEYCODE_ENTER -> showControls()
            }
        }
        return super.dispatchKeyEvent(event)
    }

    /** Single seek entry point for touch, D-pad and the +/-10s buttons. */
    private fun commitSeek(pos: Double) {
        if (!isSeekable) return
        keySeekJob?.cancel()
        keySeekJob = null
        val target = pos.coerceIn(0.0, mediaDuration)
        currentPosition = target
        if (mediaDuration > 0) {
            seekBar.progress = (target / mediaDuration * 1000.0).toInt().coerceIn(0, 1000)
            timeText.text = "${fmtTime(target)} / ${fmtTime(mediaDuration)}"
        }
        renderSubtitle(target)
        userSeeking = false
        signaling?.send(Protocol.seek(target))
        showControls(sticky = true)
        scheduleHideControls()
    }

    /** D-pad LEFT/RIGHT changes the bar locally, then commits after a pause. */
    private fun nudgeSeek(delta: Double) {
        if (!isSeekable || mediaDuration <= 0) return
        val base = mediaDuration * seekBar.progress / 1000.0
        val target = (base + delta).coerceIn(0.0, mediaDuration)
        userSeeking = true
        seekBar.progress = (target / mediaDuration * 1000.0).toInt().coerceIn(0, 1000)
        timeText.text = "${fmtTime(target)} / ${fmtTime(mediaDuration)}"
        showControls(sticky = true)
        keySeekJob?.cancel()
        keySeekJob = scope.launch {
            delay(350L)
            commitSeek(mediaDuration * seekBar.progress / 1000.0)
        }
    }

    private fun seekRelative(delta: Double) {
        if (!isSeekable) return
        commitSeek(currentPosition + delta)
    }

    private fun applyProgress(pos: Double, dur: Double) {
        if (!isSeekable) return
        if (dur > 0) mediaDuration = dur
        currentPosition = pos
        if (!userSeeking && mediaDuration > 0) {
            seekBar.progress = (pos / mediaDuration * 1000.0).toInt().coerceIn(0, 1000)
            timeText.text = "${fmtTime(pos)} / ${fmtTime(mediaDuration)}"
        }
        renderSubtitle(pos)
    }

    private fun applyFlush(pos: Double) {
        // The sender moved the demux position. Drop the half-assembled AU so
        // an old P-frame is never glued to the first frame from the new spot.
        // Audio must consume its own flag on the audio receive thread; calling
        // AudioPlayer.flush() from the video thread races with feed()/write().
        flushRequested = true
        audioFlushRequested = true
        currentPosition = pos
        if (mediaDuration > 0 && !userSeeking) {
            seekBar.progress = (pos / mediaDuration * 1000.0).toInt().coerceIn(0, 1000)
            timeText.text = "${fmtTime(pos)} / ${fmtTime(mediaDuration)}"
        }
        renderSubtitle(pos)
    }

    /** Show the cue whose [start, end) contains *pos* (binary search). */
    private fun renderSubtitle(pos: Double) {
        if (!subtitleEnabled || cues.isEmpty() || !isSeekable) {
            subtitleView.visibility = View.GONE
            return
        }
        var low = 0
        var high = cues.size - 1
        var found: SubtitleCue? = null
        while (low <= high) {
            val mid = (low + high) ushr 1
            val cue = cues[mid]
            if (cue.start <= pos) {
                found = cue
                low = mid + 1
            } else {
                high = mid - 1
            }
        }
        val active = if (found != null && pos < found.end) found else null
        if (active == null) {
            subtitleView.visibility = View.GONE
        } else {
            subtitleView.text = active.text
            subtitleView.visibility = View.VISIBLE
        }
    }

    private suspend fun receiveVideo(port: Int) {
        val socket = DatagramSocket(null)
        socket.reuseAddress = true
        socket.bind(java.net.InetSocketAddress(port))
        // Large kernel buffer so bursty UDP traffic is not dropped before we read it.
        try { socket.receiveBufferSize = 4 * 1024 * 1024 } catch (_: Exception) {}
        videoSocket = socket
        val buffer = ByteArray(65535)
        var reassembler = H264Reassembler()
        var received = 0

        // One AU = one frame: several NALs sharing a single RTP timestamp.
        // Feed the decoder exactly one complete Annex-B buffer per frame.
        val au = java.io.ByteArrayOutputStream(64 * 1024)
        var auTimestamp = -1L
        var auKeyframe = false
        // A fresh SPS/PPS set is also a valid random-access point: several
        // hardware encoders emit SPS/PPS + a plain slice instead of NAL-5 IDR
        // even when an I-frame is requested. Treat it as clean after a seek.
        var auHasSps = false
        var lastSeq = -1
        var waitingForKeyframe = false
        networkLost = 0

        fun submitAu() {
            if (au.size() == 0 || auTimestamp < 0) {
                au.reset()
                auKeyframe = false
                auHasSps = false
                return
            }
            val data = au.toByteArray()
            au.reset()
            val freshStart = auKeyframe || auHasSps
            auKeyframe = false
            auHasSps = false
            if (waitingForKeyframe && !freshStart) {
                // Incomplete P-frame after loss: decoding yields artifacts and
                // poisons the reference chain. Skip until a clean start.
                return
            }
            waitingForKeyframe = false
            val timestampUs = auTimestamp * 1_000_000L / 90000L
            videoDecoder?.feed(data, timestampUs, freshStart)
        }

        try {
            while (currentCoroutineContext().isActive) {
                if (flushRequested) {
                    flushRequested = false
                    // Drop frames queued before the seek, otherwise the old
                    // reference chain can keep rendering a frozen picture.
                    videoDecoder?.flush()
                    au.reset()
                    auTimestamp = -1L
                    auKeyframe = false
                    auHasSps = false
                    lastSeq = -1
                    waitingForKeyframe = true
                    reassembler = H264Reassembler()
                    networkLost = 0
                }
                val packet = DatagramPacket(buffer, buffer.size)
                socket.receive(packet)
                val rtp = Rtp.parse(
                    packet.data.copyOfRange(packet.offset, packet.offset + packet.length),
                ) ?: continue
                if (rtp.pt != 96) continue
                received++
                if (received == 1 || received % 1000 == 0) {
                    android.util.Log.d("LANCast", "视频 RTP 已收 $received 包")
                }

                // Detect packet loss via RTP sequence gap.
                if (lastSeq >= 0) {
                    val expected = (lastSeq + 1) and 0xFFFF
                    if (rtp.seq != expected) {
                        networkLost++
                        waitingForKeyframe = true
                        // Ask the sender for an immediate IDR so recovery takes
                        // one frame instead of waiting up to a full GOP. Rate
                        // limited to avoid a request storm during burst loss.
                        val now = System.currentTimeMillis()
                        if (now - lastKeyframeRequestMs > 400L) {
                            lastKeyframeRequestMs = now
                            signaling?.send(Protocol.keyframe())
                        }
                    }
                }
                lastSeq = rtp.seq

                val nal = reassembler.add(rtp.payload) ?: continue
                if (nal.isEmpty()) continue
                val nalType = nal[0].toInt() and 0x1F

                if (auTimestamp >= 0 && rtp.timestamp != auTimestamp) {
                    submitAu()
                }
                auTimestamp = rtp.timestamp
                if (nalType == 5) auKeyframe = true
                if (nalType == 7) auHasSps = true

                au.write(byteArrayOf(0, 0, 0, 1))
                au.write(nal)

                // Sender sets the RTP marker on the final packet of a frame;
                // submit immediately rather than waiting for the next frame.
                if (rtp.marker) submitAu()
            }
        } catch (e: Exception) {
            // Socket closed on disconnect.
        } finally {
            submitAu()
            socket.close()
            if (videoSocket === socket) videoSocket = null
        }
    }

    private suspend fun receiveAudio(port: Int) {
        val socket = DatagramSocket(null)
        socket.reuseAddress = true
        socket.bind(java.net.InetSocketAddress(port))
        try { socket.receiveBufferSize = 1024 * 1024 } catch (_: Exception) {}
        audioSocket = socket
        val buffer = ByteArray(2048)
        var lastTimestamp = -1L
        try {
            while (currentCoroutineContext().isActive) {
                val packet = DatagramPacket(buffer, buffer.size)
                socket.receive(packet)
                val rtp = Rtp.parse(
                    packet.data.copyOfRange(packet.offset, packet.offset + packet.length),
                ) ?: continue
                if (rtp.pt != 97 || rtp.payload.isEmpty()) continue
                // RTP 时钟 48kHz：ticks * 1_000_000 / 48000 = 微秒
                val timestampUs = rtp.timestamp * 1_000_000L / 48000L

                // Flush exactly where PCM is consumed. The video receive loop
                // used to call AudioPlayer.flush() directly, which could run
                // concurrently with feed()/AudioTrack.write() and leave the
                // decoder/Track silent after a seek.
                var needFlush = audioFlushRequested
                if (needFlush) audioFlushRequested = false
                if (lastTimestamp >= 0L) {
                    val mask = 0xFFFFFFFFL
                    val delta = ((rtp.timestamp and mask) - (lastTimestamp and mask)) and mask
                    // Seek resets the sender's audio PTS to zero; a backwards
                    // RTP jump is an extra safety net if the WS flush is lost.
                    if (delta > 0x80000000L) needFlush = true
                }
                lastTimestamp = rtp.timestamp
                if (needFlush) audioPlayer?.flush()

                audioPlayer?.feed(rtp.payload, timestampUs)
            }
        } catch (e: Exception) {
            // Socket closed on disconnect.
        } finally {
            socket.close()
            if (audioSocket === socket) audioSocket = null
        }
    }

    private fun disconnect() {
        resetPlaybackState()
        signaling?.send(Protocol.simple("stop"))
        signaling?.close()
        signaling = null
        pendingVideo = null
        pendingAudio = null
        showPanel()
        startScan()
    }

    private fun showPanel() {
        startApplyJob?.cancel()
        startApplyJob = null
        pendingStart = null
        surfaceView.visibility = View.GONE
        overlayFps.visibility = View.GONE
        overlayDiag.visibility = View.GONE
        playbackControls.visibility = View.GONE
        subtitleView.visibility = View.GONE
        controlsHideJob?.cancel()
        isSeekable = false
        cues = emptyList()
        currentPosition = 0.0
        mediaDuration = 0.0
        panel.visibility = View.VISIBLE
        // 回到连接页：按当前设备状态复位刷新按钮位置
        rescanEmpty.visibility = if (devices.isEmpty()) View.VISIBLE else View.GONE
        rescanTop.visibility = if (devices.isEmpty()) View.GONE else View.VISIBLE
        requestFirstFocus()
    }

    // 投影仪遥控器没有触摸，进入连接页后必须主动给一个焦点，D-pad 才能导航。
    private fun requestFirstFocus() {
        panel.post {
            if (panel.visibility != View.VISIBLE) return@post
            val target: View? = if (!devices.isEmpty()) {
                deviceList.getChildAt(0) as? View
            } else if (rescanEmpty.visibility == View.VISIBLE) {
                rescanEmpty
            } else {
                rescanTop
            }
            target?.requestFocus()
        }
    }

    override fun onDestroy() {
        diagJob?.cancel()
        controlsHideJob?.cancel()
        receiveJobs.forEach { it.cancel() }
        videoSocket?.close()
        audioSocket?.close()
        surfaceCallback?.let { surfaceView.holder.removeCallback(it) }
        signaling?.close()
        videoDecoder?.stop()
        audioPlayer?.stop()
        discovery?.stop()
        scope.cancel()
        wakeLock?.release()
        super.onDestroy()
    }
}
