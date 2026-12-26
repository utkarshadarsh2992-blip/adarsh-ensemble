package app.adarsh.ensemble

import android.app.Activity
import android.app.AlertDialog
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import org.json.JSONObject
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/**
 * In-memory consent/session gate for the editor accessibility transport.
 *
 * This class deliberately has no persistence and no network path. The service is system-bound; a
 * WebView/JS caller cannot invoke startSession because it is internal and MainActivity is expected
 * to enter through confirmSession().
 */
object PhoneControl {
    private const val CAPCUT = "capcut"
    private const val ALIGHT_MOTION = "alight_motion"
    private const val CAPCUT_PACKAGE = "com.lemon.lvoverseas"
    private const val ALIGHT_MOTION_PACKAGE = "com.alightcreative.motion"
    private const val SESSION_LIMIT_MS = 10 * 60 * 1000L
    private const val EXECUTE_LIMIT_MS = 5_000L

    private val main = Handler(Looper.getMainLooper())
    private val lock = Any()

    @Volatile private var session: Session? = null
    @Volatile private var service: EditorAccessibilityService? = null
    @Volatile private var currentContext: Context? = null
    private var expiryToken = 0L
    private var confirmationGeneration = 0L

    private data class Session(
        val context: Context,
        val editor: String,
        val packageName: String,
        val model: String,
        val provider: String,
        val screenshots: Boolean,
        val startedAt: Long,
        val expiresAt: Long,
        val token: String,
        var requestId: String? = null,
        var lease: String? = null
    )

    /** Current status is safe to call from any thread and never includes a screen or request body. */
    fun status(context: Context): String {
        expireIfNeeded()
        val s = session
        val connected = service != null
        return response(
            ok = s != null && connected,
            active = s != null,
            connected = connected,
            editor = s?.editor.orEmpty(),
            model = s?.model.orEmpty(),
            provider = s?.provider.orEmpty(),
            screenshots = s?.screenshots ?: false,
            error = if (s == null) "" else if (!connected) "accessibility service is not connected" else "",
            code = if (s == null) "inactive" else if (!connected) "not_connected" else ""
        )
    }

    fun openSettings(context: Context): String {
        return try {
            context.startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            response(false, false, service != null, "", "", "", false, "", "settings_opened")
        } catch (_: Throwable) {
            response(false, false, service != null, "", "", "", false, "Could not open Accessibility settings", "settings_failed")
        }
    }

    /**
     * Starts only after confirmSession() has displayed the native consent dialog. Kept internal so
     * it is not callable through the JavaScript bridge.
     */
    internal fun startSession(context: Context, json: String): String {
        val parsed = try { JSONObject(json) } catch (_: Throwable) { null }
        if (parsed == null) return failure("Invalid session JSON", "invalid_json")
        val selected = selected(parsed) ?: return failure("Select a supported editor, model, and provider", "invalid_session")
        if (!parsed.optBoolean("share_screen", false)) return failure("Screen sharing consent is required", "consent_required")
        val screenshots = parsed.optBoolean("screenshots", false)
        val enabled = isAccessibilityEnabled(context)
        val bound = service
        if (!enabled) return failure("Enable Adarsh's accessibility service first", "accessibility_disabled", selected)
        if (bound == null) return failure("Accessibility service is not connected", "accessibility_not_connected", selected)

        stopInternal("replace")
        val now = android.os.SystemClock.elapsedRealtime()
        val next = Session(
            context = context.applicationContext,
            editor = selected.first,
            packageName = selected.second,
            model = selected.third,
            provider = selected.fourth,
            screenshots = screenshots,
            startedAt = now,
            expiresAt = now + SESSION_LIMIT_MS,
            token = opaque()
        )
        synchronized(lock) {
            session = next
            currentContext = next.context
            expiryToken += 1L
            val token = expiryToken
            main.postDelayed({
                synchronized(lock) {
                    if (expiryToken == token && session?.token == next.token) stopInternal("expired")
                }
            }, SESSION_LIMIT_MS)
        }
        if (!bound.beginSession(next.editor, next.packageName, next.screenshots)) {
            stopInternal("service_rejected")
            return failure("Accessibility service rejected the session", "service_rejected", selected)
        }
        return status(context)
    }

    /** Native confirmation is intentionally the only supported public entry point for consent. */
    fun confirmSession(activity: Activity, json: String, callback: (String) -> Unit) {
        val generation = synchronized(lock) {
            confirmationGeneration += 1L
            confirmationGeneration
        }
        val parsed = try { JSONObject(json) } catch (_: Throwable) { null }
        val selected = parsed?.let { selected(it) }
        if (parsed == null || selected == null) {
            callback(failure("Select a supported editor, model, and provider", "invalid_session"))
            return
        }
        if (!parsed.optBoolean("share_screen", false)) {
            callback(failure("Screen sharing consent is required", "consent_required", selected))
            return
        }
        val editorName = if (selected.first == CAPCUT) "CapCut" else "Alight Motion"
        val body = "Editor: $editorName\nModel: ${selected.third}\nProvider: ${selected.fourth}\n\n" +
            "Adarsh will control only this editor using Accessibility and may share its visible screen " +
            "with the selected model. Do not continue on payment, account, publishing, sharing, deletion, " +
            "or other sensitive screens. Unlabeled canvas gestures cannot be guaranteed safe. " +
            "You can stop at any time from the on-screen Stop control."
        val completed = AtomicBoolean(false)
        var dialog: AlertDialog? = null
        lateinit var timeout: Runnable
        lateinit var lifecycle: android.app.Application.ActivityLifecycleCallbacks
        val finish: (String) -> Unit = { result ->
            if (completed.compareAndSet(false, true)) {
                activity.application.unregisterActivityLifecycleCallbacks(lifecycle)
                main.removeCallbacks(timeout)
                try { dialog?.dismiss() } catch (_: Throwable) {}
                callback(result)
            }
        }
        lifecycle = object : android.app.Application.ActivityLifecycleCallbacks {
            override fun onActivityPaused(next: Activity) {
                if (next === activity) finish(failure("Session not started", "activity_paused", selected))
            }
            override fun onActivityDestroyed(next: Activity) {
                if (next === activity) finish(failure("Session not started", "activity_destroyed", selected))
            }
            override fun onActivityCreated(a: Activity, state: android.os.Bundle?) = Unit
            override fun onActivityStarted(a: Activity) = Unit
            override fun onActivityResumed(a: Activity) = Unit
            override fun onActivitySaveInstanceState(a: Activity, state: android.os.Bundle) = Unit
            override fun onActivityStopped(a: Activity) = Unit
        }
        activity.application.registerActivityLifecycleCallbacks(lifecycle)
        timeout = Runnable { finish(failure("Session confirmation timed out", "confirmation_timeout", selected)) }
        main.postDelayed(timeout, CONFIRMATION_TIMEOUT_MS)
        dialog = AlertDialog.Builder(activity)
            .setTitle("Allow editor control?")
            .setMessage(body)
            .setNegativeButton("Cancel") { _, _ -> finish(failure("Session not started", "cancelled", selected)) }
            .setPositiveButton("Allow and start") { _, _ ->
                val valid = synchronized(lock) { confirmationGeneration == generation }
                if (!valid || activity.isFinishing || (Build.VERSION.SDK_INT >= 17 && activity.isDestroyed) || service == null) {
                    finish(failure("Session not started", "confirmation_invalidated", selected))
                } else {
                    finish(startSession(activity, json))
                }
            }
            .setOnCancelListener { finish(failure("Session not started", "cancelled", selected)) }
            .show()
        dialog?.setOnDismissListener { finish(failure("Session not started", "dismissed", selected)) }
    }

    /** Returns an opaque, one-request lease or null when the session/request gate does not match. */
    fun beginRequest(id: String, model: String, editor: String): String? {
        if (id.isBlank()) return null
        expireIfNeeded()
        synchronized(lock) {
            val s = session ?: return null
            if (s.model != model || s.editor != editor || s.requestId != null || service == null) return null
            val lease = opaque()
            s.requestId = id
            s.lease = lease
            return lease
        }
    }

    /**
     * Executes one bounded native transport call. The caller may be on any thread; the only wait is
     * on this worker, never the Android main thread. Late callbacks cannot change session state.
     */
    fun execute(lease: String, json: String): String {
        if (Looper.myLooper() == Looper.getMainLooper()) {
            return error("execute must not block the main thread", "main_thread")
        }
        val first = validateLease(lease) ?: return error("Request lease is invalid or expired", "invalid_lease")
        val request = try { JSONObject(json) } catch (_: Throwable) { return error("Invalid operation JSON", "invalid_json") }
        val op = request.optString("op").trim()
        if (op.isBlank()) return error("Operation is required", "invalid_operation")
        if (op == "wait") {
            val ms = request.optLong("ms", -1L).coerceIn(0L, 1500L)
            if (ms != request.optLong("ms", -1L) || ms < 0L) return error("wait must be between 0 and 1500 ms", "invalid_wait")
            try { Thread.sleep(ms) } catch (_: InterruptedException) { Thread.currentThread().interrupt(); return error("Wait cancelled", "cancelled") }
            return if (validateLease(lease) != null) JSONObject().put("ok", true).put("op", "wait").toString()
            else error("Request lease is invalid or expired", "invalid_lease")
        }
        val target = service ?: return error("Accessibility service is not connected", "not_connected")
        val latch = CountDownLatch(1)
        val abandoned = AtomicBoolean(false)
        var result = error("Operation timed out", "timeout")
        val callback = {
            latch.countDown()
        }
        main.post {
            if (abandoned.get() || validateLease(lease) == null || service !== target || first.token != session?.token) {
                result = error("Request lease is invalid or expired", "invalid_lease")
                callback()
            } else {
                request.put("_lease", lease)
                target.executeOnMain(request, lease, currentContext ?: target, { value ->
                    result = value
                    callback()
                })
            }
        }
        try {
            if (!latch.await(EXECUTE_LIMIT_MS, TimeUnit.MILLISECONDS)) {
                abandoned.set(true)
                stopInternal("operation_timeout", expectedLease = lease)
                return error("Operation timed out", "timeout")
            }
        } catch (_: InterruptedException) {
            abandoned.set(true)
            stopInternal("operation_cancelled", expectedLease = lease)
            Thread.currentThread().interrupt()
            return error("Operation cancelled", "cancelled")
        }
        return result
    }

    fun finishRequest(lease: String): String {
        // Successful cleanup must NOT call Engine.cancel: that would discard the finished reply.
        stopInternal("finished", cancelEngine = false, expectedLease = lease)
        return JSONObject().put("ok", true).put("active", false).put("reason", "finished").toString()
    }

    fun cancelRequest(id: String): String {
        stopInternal("cancelled", cancelEngine = false, expectedRequest = id)
        return JSONObject().put("ok", true).put("active", false).put("reason", "cancelled").toString()
    }

    fun stop(reason: String = "user"): String {
        stopInternal(reason.ifBlank { "user" })
        return JSONObject().put("ok", true).put("active", false).put("reason", reason.ifBlank { "user" }).toString()
    }

    internal fun onServiceConnected(value: EditorAccessibilityService) {
        service = value
        synchronized(lock) {
            session?.let { value.beginSession(it.editor, it.packageName, it.screenshots) }
        }
    }

    internal fun onServiceDisconnected(value: EditorAccessibilityService) {
        if (service === value) {
            service = null
            stopInternal("service_disconnected")
        }
    }

    internal fun sessionForService(): JSONObject? {
        expireIfNeeded()
        val s = session ?: return null
        return JSONObject().put("editor", s.editor).put("package", s.packageName)
            .put("model", s.model).put("provider", s.provider).put("screenshots", s.screenshots)
    }

    internal fun isLeaseActive(lease: String): Boolean = validateLease(lease) != null

    private fun stopInternal(reason: String, cancelEngine: Boolean = true, expectedLease: String? = null, expectedRequest: String? = null) {
        val old: Session?
        synchronized(lock) {
            if (expectedLease != null && session?.lease != expectedLease) return
            if (expectedRequest != null && session?.requestId != expectedRequest) return
            confirmationGeneration += 1L
            old = session
            session = null
            currentContext = null
            expiryToken += 1L
        }
        if (cancelEngine) old?.requestId?.let { Engine.cancel(it) }
        // Do not erase queued operation/confirmation callbacks: they must settle and reject their stale lease.
        service?.endSession(reason)
    }

    private fun validateLease(lease: String): Session? {
        expireIfNeeded()
        synchronized(lock) {
            val s = session ?: return null
            return if (s.lease == lease && service != null) s else null
        }
    }

    private fun selected(json: JSONObject): Quadruple? {
        val editor = json.optString("editor", "").trim()
        val packageName = when (editor) {
            CAPCUT -> CAPCUT_PACKAGE
            ALIGHT_MOTION -> ALIGHT_MOTION_PACKAGE
            else -> return null
        }
        val model = json.optString("model", "")
        val provider = json.optString("provider", "")
        if (model.isBlank() || provider.isBlank() || model.length > 256 || provider.length > 256) return null
        if (model.any { it.code < 32 || it.code == 127 } || provider.any { it.code < 32 || it.code == 127 }) return null
        return Quadruple(editor, packageName, model, provider)
    }

    private fun isAccessibilityEnabled(context: Context): Boolean {
        val resolver = context.contentResolver
        val enabled = Settings.Secure.getInt(resolver, Settings.Secure.ACCESSIBILITY_ENABLED, 0) == 1
        if (!enabled) return false
        val expected = ComponentName(context, EditorAccessibilityService::class.java).flattenToString()
        return Settings.Secure.getString(resolver, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES)
            ?.split(':')?.any { it.equals(expected, ignoreCase = true) } == true
    }

    private fun expireIfNeeded() {
        val expired = synchronized(lock) { session?.let { android.os.SystemClock.elapsedRealtime() >= it.expiresAt } == true }
        if (expired) stopInternal("expired")
    }

    private fun opaque(): String = UUID.randomUUID().toString() + "." + UUID.randomUUID().toString()

    private data class Quadruple(val first: String, val second: String, val third: String, val fourth: String)

    private fun failure(message: String, code: String, selected: Quadruple? = null): String = response(
        false, false, service != null, selected?.first.orEmpty(), selected?.third.orEmpty(), selected?.fourth.orEmpty(), false, message, code
    )

    private fun error(message: String, code: String): String = JSONObject()
        .put("ok", false).put("error", message).put("code", code).toString()

    private fun response(
        ok: Boolean, active: Boolean, connected: Boolean, editor: String, model: String,
        provider: String, screenshots: Boolean, error: String, code: String
    ): String = JSONObject()
        .put("ok", ok).put("active", active).put("connected", connected)
        .put("editor", editor).put("model", model).put("provider", provider)
        .put("screenshots", screenshots).put("error", error).put("code", code).toString()

    private const val CONFIRMATION_TIMEOUT_MS = 15_000L
}
