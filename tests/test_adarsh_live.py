"""Adarsh Live (Step 5): one Gemini Live WebSocket, spoken both ways, only while the voice screen is open.

These are source contracts: the sandbox has no Android SDK, so the Kotlin is compiled and exercised by CI.
The point is that the socket, the audio format, the model list and the key handling cannot drift silently.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KT = ROOT / "android/app/src/main/java/app/adarsh/ensemble"
LIVE = (KT / "AdarshLive.kt").read_text()
BRIDGE = (KT / "AdarshBridge.kt").read_text()
ACTIVITY = (KT / "MainActivity.kt").read_text()
VOICE = (ROOT / "ui/src/js/05-voice.js").read_text()
VIEWS = (ROOT / "ui/src/js/04-views.js").read_text()
CORE = (ROOT / "ui/src/js/01-core.js").read_text()


def test_endpoint_and_audio_format():
    assert "generativelanguage.googleapis.com" in LIVE
    assert "BidiGenerateContent" in LIVE
    # the service name needs its separator: ".../google.ai.generativelanguage." + api + ".GenerativeService..."
    # without the trailing dot every attempt is answered with HTTP 404 (this shipped once and broke Live)
    assert 'google.ai.generativelanguage."' in LIVE
    assert 'METHOD = ".GenerativeService.BidiGenerateContent"' in LIVE
    assert "IN_RATE = 16000" in LIVE and "OUT_RATE = 24000" in LIVE   # documented PCM rates
    # Live uses the communication source so Android can attach platform AEC/NS/AGC.
    assert "MediaRecorder.AudioSource.VOICE_COMMUNICATION" in LIVE
    assert "Base64.NO_WRAP" in LIVE
    assert 'put("mimeType", "audio/pcm;rate=$IN_RATE")' in LIVE


def test_setup_message_shape():
    for part in ('put("model", "models/$model")',
                 'put("responseModalities", JSONArray().put("AUDIO"))',
                 'put("prebuiltVoiceConfig"',
                 'put("systemInstruction"',
                 'put("inputAudioTranscription"',
                 'put("outputAudioTranscription"'):
        assert part in LIVE, part
    # barge-in: the model's queued audio is dropped when the user speaks
    assert 'optBoolean("interrupted")' in LIVE
    # the real reason arrives in the close frame, so it must reach the page (this is what looked like "connect nahi hua")
    assert 'override fun onClosing(webSocket: WebSocket, code: Int, reason: String)' in LIVE
    assert 'put("type", "error").put("message", userMessage)' in LIVE
    assert "Gemini Live ka quota ya billing limit hit hua." in LIVE
    assert "trace.takeLast(3).joinToString(\" | \")" not in LIVE
    # a refused model falls back instead of leaving the screen on "Connecting…"
    assert "FALLBACK" not in LIVE and "next()" in LIVE


def test_every_endpoint_and_auth_variant_is_tried():
    # the Gemini 3.8 Live docs use v1alpha, the WebSocket guide uses v1beta; both auth forms are documented
    assert 'Variant("v1beta", true), Variant("v1alpha", true)' in LIVE
    assert 'Variant("v1beta", false), Variant("v1alpha", false)' in LIVE
    # each attempt is time-boxed and its outcome is kept, so the failure message says which one failed and why
    assert "SETUP_TIMEOUT_MS = 8_000L" in LIVE
    assert 'note("timeout")' in LIVE and 'trace.takeLast(3)' in LIVE
    # Settings > Test Adarsh Live checks key + network with plain HTTPS before blaming the socket
    assert 'fun probe(ctx: Context, emit: (JSONObject) -> Unit)' in LIVE
    assert "https://generativelanguage.googleapis.com/v1beta/models/" in LIVE


def test_replies_are_read_from_binary_frames_too():
    # Gemini Live answers in binary frames; reading only text frames made every reply vanish ("no setup reply")
    assert "override fun onMessage(webSocket: WebSocket, bytes: ByteString)" in LIVE
    assert "take(bytes.utf8())" in LIVE and "override fun onMessage(webSocket: WebSocket, text: String)" in LIVE
    # the setup turn goes out after the handshake, with a 900 ms safety net for the identity-guard race
    assert "sendSetup(webSocket)" in LIVE and "!setupSent && !gotSetup" in LIVE
    # responseModalities only inside generationConfig: top-level setup.responseModalities closes with 1007
    assert 'setup.put("responseModalities"' not in LIVE
    assert 'put("generationConfig", JSONObject()' in LIVE and "shape == 0" in LIVE
    assert '"google_search"' not in LIVE and '"googleSearch"' in LIVE


def test_camera_capture_requests_permission_and_never_returns_false_to_webview():
    main = (Path(__file__).resolve().parent.parent / "android/app/src/main/java/app/adarsh/ensemble/MainActivity.kt").read_text()
    assert "captureCameraPermission.launch(Manifest.permission.CAMERA)" in main
    body = main.split("private fun launchCameraCapture", 1)[1].split("private fun startCameraCaptureIntent", 1)[0]
    assert not re.search(r"^\s*false\s*$|return false", body, re.M)


def test_key_is_never_placed_in_the_url_first():
    # header first, documented ?key= form only as a fallback, and the key is read on the device
    assert 'b.header("x-goog-api-key", key)' in LIVE
    assert '"?key=" + key' in LIVE
    assert 'AdarshApp).keys.all("GEMINI_API_KEY")' in ACTIVITY
    assert 'cfg.put("keys", org.json.JSONArray(geminiKeys))' in ACTIVITY


def test_a_dead_network_fails_fast_instead_of_burning_every_timeout():
    # the host is resolved once, with a 6 s watchdog, before any socket is opened
    assert "DNS_TIMEOUT_MS = 6_000L" in LIVE and "InetAddress.getAllByName(HOST_NAME)" in LIVE
    assert "preflight()" in LIVE and '"Internet/DNS theek nahi — "' in LIVE
    # a network failure ends the sweep immediately; only endpoint/model answers move on to the next attempt
    assert "isNetwork(t)" in LIVE and "SETUP_TIMEOUT_MS = 8_000L" in LIVE
    # only the owner-selected model: with tools, then without tools; never another model
    assert "listOf(Triple(variant, model, 0), Triple(variant, model, 1))" in LIVE
    # Initial setup checks each documented endpoint/auth variant without switching models.
    assert "plans = allVariants(model)" in LIVE
    assert "VARIANTS.flatMap { selectedOnly(it, model) }" in LIVE
    assert "plans = selectedOnly(lastGood ?: VARIANTS[0], target)" in LIVE
    # the page shows which attempt is running
    assert 'put("attempt", step + 1).put("total", plans.size)' in LIVE
    assert "onState(ev.state, ev.model, ev)" in VOICE and "'Connecting… retry'" in VOICE and "ev.total" not in VOICE


def test_auto_routing_roles_match_between_kotlin_and_the_ui():
    kt = dict(re.findall(r'"(\w+)" to "(gemini-[a-z0-9.\-]+)"', LIVE.split("val ROLE_MODEL")[1].split(")")[0]))
    js_block = VOICE.split("const LIVE_ROLES = {")[1].split("};")[0]
    js = dict(re.findall(r"(\w+): \['(gemini-[a-z0-9.\-]+)'", js_block))
    assert kt and kt == js, (kt, js)
    assert kt["main"] == "gemini-3.8-live" and kt["think"] == "gemini-3.8-live-extended-thinking"
    # the conversation moves to another model without losing it: resumption handle, else the recent transcript
    assert "fun switchTo(asked: String)" in LIVE
    assert 'put("sessionResumption"' in LIVE and "sessionResumptionUpdate" in LIVE
    assert "Pichli baat" in LIVE
    # auto is the default choice in Settings, and the classifier runs on the device
    assert "['auto', 'Auto" in VOICE and "function roleFor(text, current)" in VOICE


def test_models_match_between_kotlin_and_the_ui():
    kt = set(re.findall(r'"(gemini-[a-z0-9.\-]+)"', LIVE.split("val MODELS")[1].split(")")[0]))
    js = set(re.findall(r"\['(gemini-[a-z0-9.\-]+)'", VOICE))
    assert kt and kt == js, (sorted(kt), sorted(js))
    assert "gemini-3.8-live" in kt and "gemini-3.8-live-extended-thinking" in kt


def test_bridge_and_activity_expose_the_session():
    for name in ("liveStart", "liveStop", "liveSendText", "liveStatus", "liveProbe", "liveSwitch"):
        assert f"fun {name}(" in BRIDGE and f"fun {name}(" in ACTIVITY, name
    # the session is torn down with the screen: never background listening
    assert "live?.stop()" in ACTIVITY.split("override fun onDestroy")[1][:400]


def test_toggle_is_off_by_default_and_only_on_the_voice_screen():
    assert "adarshLive: false" in CORE
    assert "liveModel: 'auto'" in CORE
    assert "'Adarsh Live'" in VIEWS
    # started from Voice.open (the screen), not from the background service or Standard text chat
    assert "S.settings.adarshLive && Live.native()" in VOICE
    assert "liveStart" not in (KT / "BackgroundVoiceService.kt").read_text()
    assert "adarshLive" not in (ROOT / "standard_agent.py").read_text()


def test_philosophy_and_personality_reach_the_live_prompt():
    block = VOICE.split("function prompt()")[1].split("function start(")[0]
    assert "S.philosophy" in block and "slice(0, 3000)" in block
    assert "Sir" in VOICE and "LEARNING_STYLE" in VOICE and "requested depth and format" in VOICE
    for private_detail in ("the user is Example User", "about 2 months", "fictional home-support detail"):
        assert private_detail not in VOICE

# Build note: this file is also a trigger for the Android APK workflow (tests/**).


def test_special_live_models_get_their_own_documented_payload():
    """Transcribe answers in TEXT and Translate uses translationConfig: the dialogue payload made both fail,
    which is why only the voice models ever connected."""
    # transcribe: TEXT out, no speech config, no instructions
    assert 'put("responseModalities", JSONArray().put("TEXT"))' in LIVE
    assert '"transcribe" -> {' in LIVE and '"translate" -> {' in LIVE
    assert 'put("mode", "SMART")' in LIVE
    # translate: translationConfig instead of systemInstruction
    assert 'put("translationConfig", JSONObject()' in LIVE
    assert 'put("targetLanguageCode", target)' in LIVE and 'put("echoTargetLanguage", false)' in LIVE
    # a translation target travels with the role ("translate:en")
    assert 'val roleName = asked.substringBefore(\':\')' in LIVE
    assert "if (roleName == \"translate\" && want.isNotBlank()) target = want.take(12)" in LIVE
    assert "const ask = r === 'translate' ? 'translate:' + translateTarget(said) : r;" in VOICE
    assert "const translateTarget = (t) =>" in VOICE


def test_dictation_transcript_does_not_reroute_the_session():
    # the transcript of our own voice must not bounce the session between roles
    assert "if (current === 'transcribe') return" in VOICE
    assert "(stop|band|bas|normal|wapas|ruko|kaafi)" in VOICE


def test_the_live_row_is_always_in_the_voice_sheet():
    """A build that cannot reach the native bridge used to hide the whole Adarsh Live row, which looked like
    the switch had been deleted. The row is always rendered; only the Test action needs the bridge."""
    assert "liveNative ? [" not in VIEWS
    assert "swItem('voice', 'Adarsh Live'" in VIEWS
    assert "const liveBlock = [" in VIEWS
    assert "'Sirf Android app mein'" in VIEWS
    # Settings shows which build is running, so a report can name the APK
    assert "AdarshNative.appVersion" in VIEWS and "ADARSH v" in VIEWS
    assert 'fun appVersion(): String' in BRIDGE and "fun appVersion(): String" in ACTIVITY


def test_live_camera_frames_are_opt_in_bounded_and_stay_native():
    manifest = (ROOT / "android/app/src/main/AndroidManifest.xml").read_text()
    gradle = (ROOT / "android/app/build.gradle.kts").read_text()
    assert '"realtimeInput", JSONObject().put("video"' in LIVE
    assert '"mimeType", "image/jpeg"' in LIVE and "Base64.encodeToString(jpeg, Base64.NO_WRAP)" in LIVE
    assert "MAX_VIDEO_FRAME_BYTES = 256 * 1024" in LIVE
    assert "MAX_SOCKET_QUEUE_BYTES = 512 * 1024L" in LIVE and "socket.queueSize()" in LIVE
    assert "MIN_VIDEO_FRAME_INTERVAL_MS = 900L" in LIVE
    assert 'roleOf(model) !in setOf("translate", "transcribe")' in LIVE
    assert 'android.permission.CAMERA' in manifest and 'android.hardware.camera.any" android:required="false"' in manifest
    for artifact in ("camera-camera2", "camera-lifecycle", "camera-view"):
        assert f"androidx.camera:{artifact}:1.3.4" in gradle
    assert "STRATEGY_KEEP_ONLY_LATEST" in ACTIVITY and "image.close()" in ACTIVITY
    assert "encodeLiveCameraFrame(image)?.let { session.sendVideoFrame(it) }" in ACTIVITY
    assert "liveCameraStart" in BRIDGE and "liveCameraStop" in BRIDGE
    assert "liveCameraStart" in ACTIVITY and "liveCameraStop" in ACTIVITY
    assert "liveSendVideo" not in VOICE and "liveSendFrame" not in VOICE, "image bytes must not pass through JavaScript"
    assert "if (liveCameraActive) stopLiveCamera" in ACTIVITY
    assert "stopLiveCamera(notify = false)" in ACTIVITY.split("override fun onDestroy")[1][:240]


def test_live_audio_teardown_unblocks_workers_before_join_and_restores_normal_voice():
    stop_audio = LIVE.split("private fun stopAudio()")[1].split("fun stop()")[0]
    assert stop_audio.index("oldTrack?.release()") < stop_audio.index("worker.join(1_000L)")
    assert stop_audio.index("oldRecorder?.release()") < stop_audio.index("worker.join(1_000L)")
    assert "if (oldWriter?.isAlive != true)" in stop_audio
    assert "if (oldMic?.isAlive != true)" in stop_audio
    assert "@Volatile private var micThread" in LIVE and "@Volatile private var writerThread" in LIVE
    assert "if (micThread?.isAlive == true) return" in LIVE
    assert "if (!closed.get() && gotSetup) main.post" in LIVE, "new Live session restarts mic after prior worker exits"
    handoff = ACTIVITY.split("private fun handoffToBackground()")[1].split("override fun onUserLeaveHint")[0]
    assert handoff.index("live?.stop()") < handoff.index("BackgroundVoiceService.start")
    live_stop = ACTIVITY.split("fun liveStop(): String")[1].split("// ---- speech out")[0]
    assert live_stop.index("stopLiveCamera") < live_stop.index("a.live?.stop()")


def test_extended_thinking_payload_and_tool_behavior_are_model_specific():
    setup = LIVE.split("private fun setupJson(model: String, shape: Int)")[1].split("private fun preflight()")[0]
    assert 'if (role == "think") generation.put("thinkingConfig", JSONObject().put("thinkingLevel", "HIGH"))' in setup
    assert '.put("behavior", "NON_BLOCKING")' in setup
    # The normal model configuration only includes response modality and speech config.
    assert 'if (role == "think")' in setup


def test_gemini_quota_rotates_configured_key_slots_without_model_fallback():
    assert 'cfg.optJSONArray("keys")' in LIVE and "keySlots = if (configuredKeys == null)" in LIVE
    assert "private fun isQuotaFailure(detail: String): Boolean" in LIVE
    assert "private fun retryWithNextKey(): Boolean" in LIVE
    assert "key = keySlots[nextIndex]" in LIVE and "reconnect(model)" in LIVE
    assert "if (!isQuotaFailure(lastWhy)) return false" in LIVE
    assert "if (nextIndex !in keySlots.indices)" in LIVE


def test_live_quota_message_reports_phone_key_count_without_revealing_keys():
    assert "val triedKeys = (keyIndex + 1).coerceAtMost(keySlots.size)" in LIVE
    assert "Is phone par $triedKeys distinct configured Gemini key" in LIVE
    assert '(${nextIndex + 1}/${keySlots.size})' in LIVE
    assert "key limit mila; agla configured key try kar raha hoon" in LIVE


def test_extended_thinking_filler_turn_stays_thinking_until_idle():
    assert 'obj.optString("interactionStatus")' in LIVE and 'sc.optString("interactionStatus")' in LIVE
    assert '"IN_PROGRESS" -> if (!interactionInProgress)' in LIVE
    assert '"IDLE" -> if (interactionInProgress)' in LIVE
    playback = LIVE.split("private fun finishPlaybackTurn()")[1].split("private fun startMic()")[0]
    assert 'if (interactionInProgress) "thinking" else "listening"' in playback


def test_live_error_copy_does_not_show_raw_provider_details():
    assert "const clean = String(m || 'Adarsh Live abhi connect nahi hua.').slice(0, 180);" in VOICE
    assert "caption('', clean + ' Normal voice par ja raha hoon.');" in VOICE
    assert "caption('', 'Adarsh Live: ' + m" not in VOICE
