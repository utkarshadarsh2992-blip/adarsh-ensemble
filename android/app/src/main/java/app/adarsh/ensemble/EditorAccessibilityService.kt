package app.adarsh.ensemble

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.AccessibilityServiceInfo
import android.accessibilityservice.GestureDescription
import android.graphics.Bitmap
import android.graphics.Path
import android.graphics.Rect
import android.hardware.HardwareBuffer
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.view.WindowManager
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import android.widget.Button
import android.graphics.Color
import android.util.Base64
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.util.Locale
import java.util.concurrent.Executor
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.max
import kotlin.math.min

/**
 * Native accessibility transport for the two explicitly supported editors.
 *
 * It is system-bound (not manually started), has no network/filesystem screenshot path, and keeps
 * all nodes, leases, and image bytes in memory only. Every operation is checked again immediately
 * before the Android action is dispatched.
 */
class EditorAccessibilityService : AccessibilityService() {
    private val main = Handler(Looper.getMainLooper())
    private val callbackExecutor = Executor { command -> main.post(command) }
    private var selectedEditor: String? = null
    private var selectedPackage: String? = null
    private var screenshotsAllowed = false
    private var stopOverlay: Button? = null
    private var overlayManager: WindowManager? = null
    private var snapshot: Snapshot? = null
    private var snapshotNumber = 0L
    private var sessionActive = false
    private var lockReceiverRegistered = false
    private val lockReceiver = object : android.content.BroadcastReceiver() {
        override fun onReceive(context: android.content.Context?, intent: android.content.Intent?) {
            if (intent?.action == android.content.Intent.ACTION_SCREEN_OFF) PhoneControl.stop("screen_locked")
        }
    }

    private data class Snapshot(
        val id: String,
        val createdAt: Long,
        val width: Int,
        val height: Int,
        val nodes: MutableMap<String, NodeRef>,
        val rootBounds: Rect
    )

    private data class NodeRef(
        val node: AccessibilityNodeInfo,
        val text: String,
        val description: String,
        val viewId: String,
        val className: String,
        val bounds: Rect,
        val clickable: Boolean,
        val editable: Boolean,
        val scrollable: Boolean,
        val riskyContext: Boolean
    )

    override fun onServiceConnected() {
        super.onServiceConnected()
        instance = this
        serviceInfo = serviceInfo.apply {
            eventTypes = AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED or
                AccessibilityEvent.TYPE_WINDOW_CONTENT_CHANGED or
                AccessibilityEvent.TYPE_VIEW_SCROLLED or
                AccessibilityEvent.TYPE_WINDOWS_CHANGED or AccessibilityEvent.TYPE_VIEW_TEXT_CHANGED
            feedbackType = AccessibilityServiceInfo.FEEDBACK_GENERIC
            notificationTimeout = 100L
            flags = AccessibilityServiceInfo.FLAG_RETRIEVE_INTERACTIVE_WINDOWS or
                AccessibilityServiceInfo.FLAG_REPORT_VIEW_IDS
            packageNames = arrayOf(CAPCUT_PACKAGE, ALIGHT_MOTION_PACKAGE)
            if (Build.VERSION.SDK_INT >= 30) flags = flags or AccessibilityServiceInfo.FLAG_INCLUDE_NOT_IMPORTANT_VIEWS
        }
        if (!lockReceiverRegistered) {
            val filter = android.content.IntentFilter(android.content.Intent.ACTION_SCREEN_OFF)
            if (Build.VERSION.SDK_INT >= 33) registerReceiver(lockReceiver, filter, RECEIVER_NOT_EXPORTED)
            else registerReceiver(lockReceiver, filter)
            lockReceiverRegistered = true
        }
        PhoneControl.onServiceConnected(this)
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        if (event == null) return
        when (event.eventType) {
            AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED,
            AccessibilityEvent.TYPE_WINDOW_CONTENT_CHANGED,
            AccessibilityEvent.TYPE_VIEW_SCROLLED,
            AccessibilityEvent.TYPE_VIEW_TEXT_CHANGED,
            AccessibilityEvent.TYPE_WINDOWS_CHANGED -> invalidateSnapshot()
        }
    }

    override fun onInterrupt() {
        PhoneControl.stop("interrupted")
    }

    override fun onUnbind(intent: android.content.Intent?): Boolean {
        PhoneControl.onServiceDisconnected(this)
        clearSessionLocal()
        if (instance === this) instance = null
        return super.onUnbind(intent)
    }

    override fun onDestroy() {
        PhoneControl.onServiceDisconnected(this)
        clearSessionLocal()
        if (lockReceiverRegistered) { unregisterReceiver(lockReceiver); lockReceiverRegistered = false }
        if (instance === this) instance = null
        super.onDestroy()
    }

    /** Called by PhoneControl only after consent and all session validation. */
    internal fun beginSession(editor: String, packageName: String, screenshots: Boolean): Boolean {
        if (Looper.myLooper() != Looper.getMainLooper()) {
            main.post { beginSession(editor, packageName, screenshots) }
            return true
        }
        if (packageName != CAPCUT_PACKAGE && packageName != ALIGHT_MOTION_PACKAGE) return false
        selectedEditor = editor
        selectedPackage = packageName
        screenshotsAllowed = screenshots
        sessionActive = true
        invalidateSnapshot()
        if (!showStopOverlay()) {
            sessionActive = false
            screenshotsAllowed = false
            selectedEditor = null
            selectedPackage = null
            return false
        }
        return true
    }

    internal fun endSession(reason: String) {
        if (Looper.myLooper() != Looper.getMainLooper()) {
            main.post { endSession(reason) }
            return
        }
        // A delayed end from an old lease cannot hide the Stop overlay of a newer session.
        if (PhoneControl.sessionForService() != null) return
        sessionActive = false
        screenshotsAllowed = false
        selectedEditor = null
        selectedPackage = null
        invalidateSnapshot()
        hideStopOverlay()
    }

    /** Called on the main thread by PhoneControl's bounded worker/latch. */
    internal fun executeOnMain(
        request: JSONObject,
        lease: String,
        context: android.content.Context,
        done: (String) -> Unit
    ) {
        if (Looper.myLooper() != Looper.getMainLooper()) {
            main.post { executeOnMain(request, lease, context, done) }
            return
        }
        if (!sessionActive || PhoneControl.sessionForService() == null || !PhoneControl.isLeaseActive(lease)) {
            done(error("Accessibility session is inactive", "inactive")); return
        }
        val op = request.optString("op", "").trim()
        if (isKeyguardLocked()) {
            PhoneControl.stop("screen_locked")
            done(manual("Screen is locked; unlock the device and retry")); return
        }
        if (op !in OPERATIONS) {
            done(error("Unsupported operation", "unsupported_operation")); return
        }
        if (op == "status") {
            done(PhoneControl.status(context)); return
        }
        if (op == "open_app") {
            openEditor(context, lease, done); return
        }
        if (op == "wait") {
            done(error("wait is handled by PhoneControl", "invalid_operation")); return
        }
        if (isKeyguardLocked()) {
            done(manual("Screen is locked; unlock the device and retry")); return
        }
        if (!isEditorForeground()) {
            done(error("Selected editor is not in the foreground", "editor_not_foreground")); return
        }
        val root = rootInActiveWindow
        if (root == null) {
            done(error("Editor accessibility tree is unavailable", "tree_unavailable")); return
        }
        if (isSensitive(root)) {
            done(manual("Sensitive accessibility screen; no data was read")); return
        }
        if (op != "observe" && isRiskyActiveScreen(root)) {
            done(manual("Manual confirmation is required on this dialog")); return
        }
        when (op) {
            "observe" -> done(observe(root))
            "screenshot" -> screenshot(root, lease, done)
            "tap", "long_press" -> nodeAction(request, op, done)
            "set_text" -> setText(request, done)
            "scroll" -> scroll(request, done)
            "gesture" -> gesture(request, root, done)
            "back" -> {
                if (!PhoneControl.isLeaseActive(lease)) { done(error("Request lease is invalid or expired", "invalid_lease")); return }
                if (performGlobalAction(GLOBAL_ACTION_BACK)) {
                    invalidateSnapshot()
                    done(JSONObject().put("ok", true).put("op", "back").toString())
                } else done(error("Back action was cancelled", "cancelled"))
            }
        }
    }

    private fun openEditor(context: android.content.Context, lease: String, done: (String) -> Unit) {
        val packageName = selectedPackage ?: run { done(error("No editor selected", "inactive")); return }
        val intent = packageManager.getLaunchIntentForPackage(packageName)
        if (intent == null) { done(error("Selected editor is not installed", "app_not_installed")); return }
        if (!PhoneControl.isLeaseActive(lease)) { done(error("Request lease is invalid or expired", "invalid_lease")); return }
        try {
            intent.addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK)
            context.startActivity(intent)
            invalidateSnapshot()
            done(JSONObject().put("ok", true).put("op", "open_app").put("package", packageName).toString())
        } catch (_: Throwable) {
            done(error("Could not open selected editor", "open_failed"))
        }
    }

    private fun observe(root: AccessibilityNodeInfo): String {
        val display = resources.displayMetrics
        val bounds = Rect()
        root.getBoundsInScreen(bounds)
        val id = "s" + (++snapshotNumber)
        val map = LinkedHashMap<String, NodeRef>()
        val sensitive = collect(root, "n0", 0, map, false)
        if (sensitive) {
            map.values.forEach { try { it.node.recycle() } catch (_: Throwable) {} }
            return manual("Sensitive accessibility node; no data was read")
        }
        val fresh = Snapshot(id, android.os.SystemClock.elapsedRealtime(), display.widthPixels, display.heightPixels, map, bounds)
        snapshot?.nodes?.values?.forEach { it.node.recycle() }
        snapshot = fresh
        val nodes = JSONArray()
        map.forEach { (nodeId, ref) ->
            nodes.put(JSONObject().put("node_id", nodeId).put("text", ref.text)
                .put("description", ref.description).put("view_id", ref.viewId)
                .put("class", ref.className).put("bounds", rectJson(ref.bounds))
                .put("clickable", ref.clickable).put("editable", ref.editable).put("scrollable", ref.scrollable))
        }
        return JSONObject().put("ok", true).put("op", "observe").put("package", selectedPackage)
            .put("snapshot_id", id).put("width", display.widthPixels).put("height", display.heightPixels)
            .put("bounds_unit", "px").put("nodes", nodes).toString()
    }

    private fun collect(node: AccessibilityNodeInfo, id: String, depth: Int, out: LinkedHashMap<String, NodeRef>, riskyAncestor: Boolean): Boolean {
        if (depth > MAX_DEPTH || out.size >= MAX_NODES) return false
        if (isSensitive(node)) return true
        val bounds = Rect().also { node.getBoundsInScreen(it) }
        val rawText = node.text?.toString().orEmpty()
        val rawDescription = node.contentDescription?.toString().orEmpty()
        val text = redactLiteral(rawText)
        val description = redactLiteral(rawDescription)
        val riskyContext = riskyAncestor || (isDialogLike(node) && (isRiskyText(rawText) || isRiskyText(rawDescription)))
        val childRef = NodeRef(
            AccessibilityNodeInfo.obtain(node), text, description,
            node.viewIdResourceName.orEmpty(), node.className?.toString().orEmpty(), bounds,
            node.isClickable, node.isEditable, node.isScrollable, riskyContext
        )
        out[id] = childRef
        for (i in 0 until min(node.childCount, MAX_CHILDREN)) {
            val child = node.getChild(i) ?: continue
            try {
                if (collect(child, "$id.$i", depth + 1, out, riskyContext)) return true
            } finally { child.recycle() }
            if (out.size >= MAX_NODES) break
        }
        return false
    }

    private fun nodeAction(request: JSONObject, op: String, done: (String) -> Unit) {
        val ref = node(request, done) ?: return
        if (ref.riskyContext || isRiskyText(ref.text) || isRiskyText(ref.description)) { done(manual("Manual confirmation is required for this action")); return }
        val lease = request.optString("_lease", "")
        if (lease.isBlank() || !PhoneControl.isLeaseActive(lease)) { done(error("Request lease is invalid or expired", "invalid_lease")); return }
        val ok = if (op == "tap") ref.node.performAction(AccessibilityNodeInfo.ACTION_CLICK)
        else ref.node.performAction(AccessibilityNodeInfo.ACTION_LONG_CLICK)
        if (!ok) { done(error("Editor cancelled the action", "cancelled")); return }
        invalidateSnapshot()
        done(JSONObject().put("ok", true).put("op", op).toString())
    }

    private fun setText(request: JSONObject, done: (String) -> Unit) {
        val ref = node(request, done) ?: return
        if (!ref.editable) { done(error("Target is not editable", "not_editable")); return }
        if (ref.riskyContext || isRiskyText(ref.text) || isRiskyText(ref.description)) { done(manual("Manual confirmation is required for this field")); return }
        val lease = request.optString("_lease", "")
        if (lease.isBlank() || !PhoneControl.isLeaseActive(lease)) { done(error("Request lease is invalid or expired", "invalid_lease")); return }
        val text = request.optString("text", "")
        if (text.length > MAX_TEXT || text.any { it.code < 9 || (it.code in 14..31) || it.code == 127 }) {
            done(error("Text is invalid or too long", "invalid_text")); return
        }
        val args = Bundle().apply { putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text) }
        if (!ref.node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)) {
            done(error("Editor cancelled text entry", "cancelled")); return
        }
        invalidateSnapshot()
        done(JSONObject().put("ok", true).put("op", "set_text").toString())
    }

    private fun scroll(request: JSONObject, done: (String) -> Unit) {
        val ref = node(request, done) ?: return
        if (!ref.scrollable) { done(error("Target is not scrollable", "not_scrollable")); return }
        val lease = request.optString("_lease", "")
        if (lease.isBlank() || !PhoneControl.isLeaseActive(lease)) { done(error("Request lease is invalid or expired", "invalid_lease")); return }
        val direction = request.optString("direction", "")
        val action = when (direction) {
            "forward" -> AccessibilityNodeInfo.ACTION_SCROLL_FORWARD
            "backward" -> AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD
            else -> { done(error("Direction must be forward or backward", "invalid_direction")); return }
        }
        if (!ref.node.performAction(action)) { done(error("Editor cancelled scrolling", "cancelled")); return }
        invalidateSnapshot()
        done(JSONObject().put("ok", true).put("op", "scroll").toString())
    }

    private fun gesture(request: JSONObject, root: AccessibilityNodeInfo, done: (String) -> Unit) {
        if (snapshot == null || snapshot?.id != request.optString("snapshot_id") || !freshSnapshot()) {
            done(error("Gesture requires a fresh observation snapshot", "fresh_snapshot_required")); return
        }
        val x = request.optDouble("x", Double.NaN)
        val y = request.optDouble("y", Double.NaN)
        val endX = request.optDouble("end_x", x)
        val endY = request.optDouble("end_y", y)
        val duration = request.optLong("duration_ms", 0L)
        if (!validNormalized(x) || !validNormalized(y) || !validNormalized(endX) || !validNormalized(endY) || duration !in 1L..4_500L) {
            done(error("Gesture coordinates must be normalized and duration must be 1..4500 ms", "invalid_gesture")); return
        }
        val metrics = resources.displayMetrics
        val bounds = Rect().also { root.getBoundsInScreen(it) }
        val startPx = android.graphics.Point((x * metrics.widthPixels).toInt(), (y * metrics.heightPixels).toInt())
        val endPx = android.graphics.Point((endX * metrics.widthPixels).toInt(), (endY * metrics.heightPixels).toInt())
        if (!bounds.contains(startPx.x, startPx.y) || !bounds.contains(endPx.x, endPx.y)) {
            done(manual("Gesture must stay inside the editor window")); return
        }
        if (isRiskyGesturePath(root, startPx, endPx)) {
            done(manual("Manual confirmation is required for this gesture target")); return
        }
        val lease = request.optString("_lease", "")
        if (lease.isBlank() || !PhoneControl.isLeaseActive(lease)) { done(error("Request lease is invalid or expired", "invalid_lease")); return }
        val path = Path().apply {
            moveTo((x * metrics.widthPixels).toFloat(), (y * metrics.heightPixels).toFloat())
            lineTo((endX * metrics.widthPixels).toFloat(), (endY * metrics.heightPixels).toFloat())
        }
        val stroke = GestureDescription.StrokeDescription(path, 0L, duration)
        val finished = AtomicBoolean(false)
        val callback = object : GestureResultCallback() {
            override fun onCompleted(gestureDescription: GestureDescription?) {
                if (!sessionActive || !PhoneControl.isLeaseActive(lease)) { done(error("Gesture session stopped", "cancelled")); return }
                if (finished.compareAndSet(false, true)) { invalidateSnapshot(); done(JSONObject().put("ok", true).put("op", "gesture").put("result", "completed").toString()) }
            }
            override fun onCancelled(gestureDescription: GestureDescription?) {
                if (!sessionActive || !PhoneControl.isLeaseActive(lease)) { done(error("Gesture session stopped", "cancelled")); return }
                if (finished.compareAndSet(false, true)) done(JSONObject().put("ok", false).put("op", "gesture").put("result", "cancelled").put("code", "cancelled").toString())
            }
        }
        if (!dispatchGesture(GestureDescription.Builder().addStroke(stroke).build(), callback, null)) {
            done(JSONObject().put("ok", false).put("op", "gesture").put("result", "cancelled").put("code", "cancelled").toString())
        }
    }

    private fun screenshot(root: AccessibilityNodeInfo, lease: String, done: (String) -> Unit) {
        if (!screenshotsAllowed) { done(error("Screenshots were not included in consent", "screenshots_not_consented")); return }
        if (Build.VERSION.SDK_INT < 34) {
            done(error("Screenshot refused because editor-only capture cannot be guaranteed on this Android version", "screenshot_unsupported")); return
        }
        val windowId = root.windowId
        val captureId = snapshot?.id
        if (captureId == null || !freshSnapshot()) { done(error("Screenshot requires a fresh observation", "fresh_snapshot_required")); return }
        if (!screenSafeForCapture(root) || isRiskyActiveScreen(root)) { done(manual("Screenshot refused on a sensitive or risky screen")); return }
        val completed = AtomicBoolean(false)
        takeScreenshotOfWindow(windowId, callbackExecutor, object : TakeScreenshotCallback {
            override fun onSuccess(screenshot: ScreenshotResult) {
                val hardware = screenshot.hardwareBuffer
                if (!completed.compareAndSet(false, true)) { hardware.close(); return }
                var source: Bitmap? = null
                var copy: Bitmap? = null
                try {
                    val currentRoot = rootInActiveWindow
                    if (!PhoneControl.isLeaseActive(lease) || !isEditorForeground() || snapshot?.id != captureId ||
                        currentRoot == null || currentRoot.windowId != windowId || !screenSafeForCapture(currentRoot)) {
                        done(error("Screenshot session or screen changed", "cancelled")); return
                    }
                    source = Bitmap.wrapHardwareBuffer(hardware, screenshot.colorSpace)
                        ?: throw IllegalStateException("unavailable")
                    copy = source.copy(Bitmap.Config.ARGB_8888, false) ?: throw IllegalStateException("unavailable")
                    val out = encodeBounded(copy)
                    if (out == null) done(error("Screenshot exceeded the in-memory size limit", "screenshot_too_large"))
                    else done(JSONObject().put("ok", true).put("image", JSONObject().put("data_url", out.first).put("width", out.second).put("height", out.third))
                        .put("snapshot_id", captureId).put("window_bounds", rectJson(snapshot!!.rootBounds)).toString())
                } catch (_: Throwable) {
                    done(error("Screenshot failed safely", "screenshot_failed"))
                } finally {
                    copy?.recycle()
                    source?.recycle()
                    hardware.close()
                }
            }
            override fun onFailure(errorCode: Int) {
                if (completed.compareAndSet(false, true)) done(error("Screenshot failed safely", "screenshot_failed"))
            }
        })
    }

    private fun encodeBounded(bitmap: Bitmap): Triple<String, Int, Int>? {
        val scale = min(1f, 1280f / max(bitmap.width, bitmap.height).toFloat())
        val scaled = if (scale < 1f) Bitmap.createScaledBitmap(bitmap, max(1, (bitmap.width * scale).toInt()), max(1, (bitmap.height * scale).toInt()), true) else bitmap
        var quality = 82
        var bytes: ByteArray
        do {
            val stream = ByteArrayOutputStream()
            if (!scaled.compress(Bitmap.CompressFormat.JPEG, quality, stream)) return null
            bytes = stream.toByteArray()
            quality -= 8
        } while (bytes.size > MAX_IMAGE_BYTES && quality >= 35)
        val outputWidth = scaled.width
        val outputHeight = scaled.height
        if (scaled !== bitmap) scaled.recycle()
        if (bytes.size > MAX_IMAGE_BYTES) return null
        return Triple("data:image/jpeg;base64," + Base64.encodeToString(bytes, Base64.NO_WRAP), outputWidth, outputHeight)
    }

    private fun node(request: JSONObject, done: (String) -> Unit): NodeRef? {
        val current = snapshot
        val requestedSnapshot = request.optString("snapshot_id", "")
        if (current == null || current.id != requestedSnapshot || !freshSnapshot()) {
            done(error("A fresh observation snapshot is required", "fresh_snapshot_required")); return null
        }
        val id = request.optString("node_id", "")
        val ref = current.nodes[id]
        if (ref == null) { done(error("Node is not present in the latest snapshot", "unknown_node")); return null }
        if (!ref.node.refresh() || !ref.node.isVisibleToUser || !ref.node.isEnabled) {
            done(error("Editor node changed or is unavailable", "fresh_snapshot_required")); return null
        }
        val bounds = Rect().also { ref.node.getBoundsInScreen(it) }
        if (bounds != ref.bounds || ref.node.viewIdResourceName.orEmpty() != ref.viewId ||
            redactLiteral(ref.node.text?.toString().orEmpty()) != ref.text ||
            redactLiteral(ref.node.contentDescription?.toString().orEmpty()) != ref.description) {
            done(error("Editor node changed", "fresh_snapshot_required")); return null
        }
        if (isSensitive(ref.node)) { done(manual("Sensitive node refused")); return null }
        return ref
    }

    private fun freshSnapshot(): Boolean = snapshot?.let {
        android.os.SystemClock.elapsedRealtime() - it.createdAt <= SNAPSHOT_MAX_AGE_MS && isEditorForeground()
    } == true

    private fun isEditorForeground(): Boolean {
        val expected = selectedPackage ?: return false
        val rootPackage = rootInActiveWindow?.packageName?.toString()
        return rootPackage == expected && !isKeyguardLocked()
    }

    private fun isKeyguardLocked(): Boolean = getSystemService(android.app.KeyguardManager::class.java)?.isKeyguardLocked == true

    private fun isSensitive(node: AccessibilityNodeInfo): Boolean {
        if (Build.VERSION.SDK_INT >= 34 && node.isAccessibilityDataSensitive) return true
        if (node.isPassword) return true
        val label = (node.text?.toString().orEmpty() + " " + node.contentDescription?.toString().orEmpty() + " " + node.hintText?.toString().orEmpty()).lowercase(Locale.US)
        return SENSITIVE_WORDS.any { Regex("\\b${Regex.escape(it)}\\b").containsMatchIn(label) }
    }

    /** Refuse screenshots if the visible tree cannot be completely checked within a fixed budget. */
    private fun screenSafeForCapture(root: AccessibilityNodeInfo): Boolean {
        var count = 0
        fun visit(node: AccessibilityNodeInfo, depth: Int): Boolean {
            if (++count > 1600 || depth > 32) return false
            if (isSensitive(node) || isRiskySecretLiteral(node.text?.toString().orEmpty()) ||
                isRiskySecretLiteral(node.contentDescription?.toString().orEmpty())) return false
            if (node.childCount > 160) return false
            for (i in 0 until node.childCount) {
                val child = node.getChild(i) ?: continue
                try { if (!visit(child, depth + 1)) return false } finally { child.recycle() }
            }
            return true
        }
        return visit(root, 0)
    }

    private fun isRiskyActiveScreen(root: AccessibilityNodeInfo): Boolean {
        val seen = HashSet<AccessibilityNodeInfo>()
        fun visit(node: AccessibilityNodeInfo, depth: Int, dialogAncestor: Boolean): Boolean {
            if (depth > 8 || !seen.add(node)) return false
            val text = node.text?.toString().orEmpty()
            val description = node.contentDescription?.toString().orEmpty()
            val inDialog = dialogAncestor || isDialogLike(node)
            if (inDialog && (isRiskyText(text) || isRiskyText(description))) return true
            for (i in 0 until min(node.childCount, 32)) {
                val child = node.getChild(i) ?: continue
                try { if (visit(child, depth + 1, inDialog)) return true } finally { child.recycle() }
            }
            return false
        }
        return visit(root, 0, false)
    }

    private fun isRiskyGesturePath(root: AccessibilityNodeInfo, start: android.graphics.Point, end: android.graphics.Point): Boolean {
        val pathBounds = Rect(min(start.x, end.x) - 2, min(start.y, end.y) - 2,
            max(start.x, end.x) + 3, max(start.y, end.y) + 3)
        val seen = HashSet<AccessibilityNodeInfo>()
        fun visit(node: AccessibilityNodeInfo, depth: Int): Boolean {
            if (depth > MAX_DEPTH || !seen.add(node)) return false
            val bounds = Rect().also { node.getBoundsInScreen(it) }
            val text = node.text?.toString().orEmpty()
            val description = node.contentDescription?.toString().orEmpty()
            if (Rect.intersects(bounds, pathBounds) && (isRiskyText(text) || isRiskyText(description))) return true
            for (i in 0 until min(node.childCount, MAX_CHILDREN)) {
                val child = node.getChild(i) ?: continue
                try { if (visit(child, depth + 1)) return true } finally { child.recycle() }
            }
            return false
        }
        return visit(root, 0)
    }

    private fun isDialogLike(node: AccessibilityNodeInfo): Boolean {
        val name = node.className?.toString()?.lowercase(Locale.US).orEmpty()
        return name.contains("dialog") || name.contains("alert") || name.contains("bottomsheet") || name.contains("popup")
    }

    private fun isRiskyText(value: String): Boolean {
        val lower = value.lowercase(Locale.US)
        return RISKY_WORDS.any { Regex("\\b${Regex.escape(it)}\\b").containsMatchIn(lower) }
    }

    private fun redactLiteral(value: String): String {
        if (value.isBlank()) return ""
        if (isRiskySecretLiteral(value)) return "[redacted]"
        return value.take(300)
    }

    private fun isRiskySecretLiteral(value: String): Boolean =
        Regex("(?i)(bearer\\s+[a-z0-9._~+/=-]+|(?:sk-|gsk_|nvapi-|AIza)[a-z0-9._~+/=-]+|(?:api[_ -]?key|token|secret|password|pin|otp)\\s*[:=]\\s*\\S+|[A-F0-9]{32,})").containsMatchIn(value)

    private fun rectJson(rect: Rect): JSONObject = JSONObject().put("left", rect.left).put("top", rect.top)
        .put("right", rect.right).put("bottom", rect.bottom)

    private fun validNormalized(value: Double): Boolean = value.isFinite() && value >= 0.0 && value <= 1.0

    private fun invalidateSnapshot() {
        snapshot?.nodes?.values?.forEach { try { it.node.recycle() } catch (_: Throwable) {} }
        snapshot = null
    }

    private fun showStopOverlay(): Boolean {
        if (stopOverlay != null) return true
        val button = Button(this).apply {
            text = "Stop"
            setTextColor(Color.WHITE)
            setBackgroundColor(Color.rgb(160, 24, 24))
            setOnClickListener { PhoneControl.stop("overlay") }
        }
        val params = WindowManager.LayoutParams(
            WindowManager.LayoutParams.WRAP_CONTENT, WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE,
            android.graphics.PixelFormat.TRANSLUCENT
        ).apply { gravity = Gravity.TOP or Gravity.END; x = 12; y = 48 }
        try {
            overlayManager = getSystemService(WINDOW_SERVICE) as WindowManager
            overlayManager?.addView(button, params)
            stopOverlay = button
            return true
        } catch (_: Throwable) { stopOverlay = null; overlayManager = null; return false }
    }

    private fun hideStopOverlay() {
        val view = stopOverlay ?: return
        try { overlayManager?.removeView(view) } catch (_: Throwable) {}
        stopOverlay = null
        overlayManager = null
    }

    private fun clearSessionLocal() {
        sessionActive = false
        invalidateSnapshot()
        hideStopOverlay()
        selectedEditor = null
        selectedPackage = null
        screenshotsAllowed = false
    }

    private fun error(message: String, code: String): String = JSONObject().put("ok", false).put("error", message).put("code", code).toString()
    private fun manual(message: String): String = JSONObject().put("ok", false).put("error", "manual_required").put("code", "manual_required").put("message", message).toString()

    companion object {
        const val CAPCUT_PACKAGE = "com.lemon.lvoverseas"
        const val ALIGHT_MOTION_PACKAGE = "com.alightcreative.motion"
        private const val MAX_NODES = 160
        private const val MAX_DEPTH = 20
        private const val MAX_CHILDREN = 32
        private const val MAX_TEXT = 8_192
        private const val MAX_IMAGE_BYTES = 2 * 1024 * 1024
        private const val SNAPSHOT_MAX_AGE_MS = 10_000L
        private val OPERATIONS = setOf("status", "open_app", "observe", "screenshot", "tap", "long_press", "set_text", "scroll", "gesture", "back")
        private val SENSITIVE_WORDS = setOf("password", "passcode", "pin", "otp", "verification code", "api key", "token", "secret", "cvv", "card number", "account number", "credential")
        // Export/save remain allowed; publish/send/share/delete/reset/account/payment are manual-only.
        private val RISKY_WORDS = setOf("purchase", "subscription", "subscribe", "buy", "start trial", "payment", "checkout",
            "publish", "post", "upload", "send", "share", "delete", "reset", "account", "pay now", "sign in", "log in", "login")
        @Volatile private var instance: EditorAccessibilityService? = null
    }
}
