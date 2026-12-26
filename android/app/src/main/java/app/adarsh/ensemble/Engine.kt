package app.adarsh.ensemble

import android.app.Application
import android.content.Context
import android.content.Intent
import android.os.Build
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicInteger
import org.json.JSONObject

/** Owns the embedded Python runtime and runs every request off the main thread. */
object Engine {
    private val pool = Executors.newCachedThreadPool()
    private val started = CountDownLatch(1)
    private val inFlight = AtomicInteger(0)
    private val activeRequests = AtomicInteger(0)
    private val controllerGate = Any()
    @Volatile private var controllerApplyPending = false
    private val cancelled = ConcurrentHashMap.newKeySet<String>()
    private lateinit var app: Application
    private lateinit var controller: ControllerLink
    private lateinit var secureKeys: SecureKeys
    private var entry: PyObject? = null

    @Volatile var ready = false
        private set
    @Volatile var startError: String? = null
        private set

    /** Replies that finished while no screen was attached. Delivered when the activity comes back. */
    val undelivered = ConcurrentHashMap<String, Pair<String?, String?>>()

    fun start(application: Application, keys: SecureKeys, controllerLink: ControllerLink) {
        app = application
        controller = controllerLink
        secureKeys = keys
        pool.execute {
            try {
                val engineDir = application.filesDir.resolve("engine").apply { mkdirs() }
                // The reviewer reads this fixed app-private path from android_entry.init. Copy it before
                // init (and never expose it through WebView or external storage).
                copyPackagedReference(engineDir)
                // Stage secret-free config before Python imports config.py or any routing module.
                controller.refreshBeforePython()
                synchronized(controllerGate) { applyControllerBundleLocked() }
                if (!Python.isStarted()) Python.start(AndroidPlatform(application))
                val mod = Python.getInstance().getModule("android_entry")
                val initState = mod.callAttr("init", application.filesDir.resolve("engine").absolutePath,
                    controller.configCache.absolutePath, controller.configPending.absolutePath).toString()
                controller.noteConfigApply(initState)
                for (n in SecureKeys.NAMES) keys.get(n)?.let { mod.callAttr("set_key", n, it) }
                applyQwenKeysLocked(mod)
                // A damaged social store must not reset other credentials or prevent app startup.
                try {
                    val store = SocialAccountStore(application)
                    for (platform in SocialAccountStore.PLATFORMS) {
                        store.get(platform)?.let { mod.callAttr("set_social_token", platform, it) }
                    }
                } catch (_: Throwable) { }
                entry = mod
                applyOpenModelsServerLocalConfigLocked()
                ready = true
                synchronized(controllerGate) {
                    val pending = controllerApplyPending
                    controllerApplyPending = false
                    if (pending) {
                        // Pair/sync can finish while Chaquopy is still starting. Do not lose the staged
                        // config or credential bundle when the runtime becomes ready.
                        reloadControllerConfigLocked()
                        applyControllerBundleLocked()
                    }
                }
                // refreshBeforePython() already completed the authenticated startup sync and staged
                // the config needed before imports. Do not immediately download the same full config
                // and credential bundle a second time; later model calls upload usage snapshots.
            } catch (t: Throwable) {
                startError = t.javaClass.simpleName + ": " + (t.message ?: "")
            } finally {
                started.countDown()
            }
        }
    }

    fun status(): String {
        val e = entry
        if (!ready || e == null) {
            val err = startError?.replace("\"", "'")?.replace("\n", " ") ?: ""
            return """{"ready":false,"error":"$err"}"""
        }
        return e.callAttr("status").toString()
    }

    fun setKey(name: String, value: String) {
        started.await()
        entry?.callAttr("set_key", name, value)
    }

    /** Read/draft account operations only. Publishing has a separate native confirmation path. */
    fun socialCall(json: String, onDone: (String?, String?) -> Unit) {
        pool.execute {
            val result = try {
                started.await()
                entry?.callAttr("social_account", json)?.toString()
                    ?: """{"ok":false,"error":"Engine is not ready."}"""
            } catch (_: Throwable) { """{"ok":false,"error":"Account operation unavailable."}""" }
            onDone(result, null)
        }
    }

    /** Called only by the native password dialog; token never passes through WebView state. */
    fun socialConnect(platform: String, token: String, onDone: (String?, String?) -> Unit) {
        pool.execute {
            var result = """{"ok":false,"error":"Account connection failed."}"""
            var old: String? = null
            var applied = false
            var committed = false
            try {
                started.await()
                if (platform in SocialAccountStore.PLATFORMS) {
                    val store = SocialAccountStore(app)
                    old = store.get(platform).orEmpty()
                    val e = entry
                    if (e != null && e.callAttr("set_social_token", platform, token).toString() == "True") {
                        applied = true
                        val verified = e.callAttr("social_account", JSONObject().put("op", "verify").put("platform", platform).toString()).toString()
                        if (JSONObject(verified).optBoolean("ok") && store.save(platform, token)) { result = verified; committed = true }
                        else {
                            result = if (!JSONObject(verified).optBoolean("ok")) verified
                                else """{"ok":false,"error":"Secure account storage failed."}"""
                        }
                    }
                }
            } catch (_: Throwable) { }
            finally {
                if (applied && !committed) try { entry?.callAttr("set_social_token", platform, old.orEmpty()) } catch (_: Throwable) { }
            }
            onDone(result, null)
        }
    }

    fun socialDisconnect(platform: String, onDone: (String?, String?) -> Unit) {
        pool.execute {
            val result = try {
                started.await()
                val ok = SocialAccountStore(app).clear(platform) &&
                    entry?.callAttr("set_social_token", platform, "")?.toString() == "True"
                JSONObject().put("ok", ok).put("platform", platform).put("connected", false).toString()
            } catch (_: Throwable) { """{"ok":false,"error":"Account disconnect failed."}""" }
            onDone(result, null)
        }
    }

    /** Not a JavascriptInterface: only SocialAccountUi's actual affirmative native dialog calls this. */
    internal fun socialPublish(actionId: String, actionDigest: String, packetDigest: String, onDone: (String?, String?) -> Unit) {
        pool.execute {
            val result = try {
                started.await()
                entry?.callAttr("publish_social_action", actionId, actionDigest, packetDigest)?.toString()
                    ?: """{"ok":false,"error":"Engine is not ready."}"""
            } catch (_: Throwable) { """{"ok":false,"error":"Publication was blocked."}""" }
            onDone(result, null)
        }
    }

    /** JS receives only presence bits; Qwen secrets remain in the separate native encrypted store. */
    fun qwenKeyStatus(): String {
        if (!::secureKeys.isInitialized) return JSONObject().put("ok", true).put("models", JSONObject()).toString()
        val models = JSONObject()
            .put(SecureKeys.QWEN27_ID, secureKeys.qwenKeyStatus(SecureKeys.QWEN27_ID, SecureKeys.QWEN27_MODEL))
            .put(SecureKeys.QWEN35_ID, secureKeys.qwenKeyStatus(SecureKeys.QWEN35_ID, SecureKeys.QWEN35_MODEL))
        return JSONObject().put("ok", true).put("models", models).toString()
    }

    fun qwenKeySave(id: String, model: String, key: String, onDone: (String?, String?) -> Unit) {
        pool.execute {
            val result = try {
                started.await()
                if (!validQwenKeyInput(key)) qwenResult(false, "Qwen API key must be at most 4096 characters and contain no control characters.")
                else withControllerIdle { saveQwenKeyLocked(model, model, key) }
            } catch (_: Throwable) { qwenResult(false, "Qwen API key could not be saved.") }
            onDone(result, null)
        }
    }

    fun qwenKeyClear(id: String, model: String, onDone: (String?, String?) -> Unit) {
        pool.execute {
            val result = try {
                started.await()
                withControllerIdle { clearQwenKeyLocked(model, model) }
            } catch (_: Throwable) { qwenResult(false, "Qwen API key could not be cleared.") }
            onDone(result, null)
        }
    }

    private fun saveQwenKeyLocked(id: String, model: String, value: String): String {
        val e = entry ?: return qwenResult(false, "Engine is not ready.")
        val old = secureKeys.qwenKey(id, model)
        if (!secureKeys.saveQwenKey(id, model, value)) return qwenResult(false, "Invalid Qwen API key.")
        val env = qwenEnv(id, model) ?: return qwenResult(false, "Unsupported Qwen model.")
        val saved = secureKeys.qwenKey(id, model).orEmpty()
        val applied = try { e.callAttr("set_key", env, saved).toString() == "True" } catch (_: Throwable) { false }
        if (!applied) {
            if (old == null) secureKeys.clearQwenKey(id, model) else secureKeys.saveQwenKey(id, model, old)
            try { e.callAttr("set_key", env, old.orEmpty()) } catch (_: Throwable) {}
            return qwenResult(false, "Qwen API key could not be applied.")
        }
        return qwenResult(true, "")
    }

    private fun clearQwenKeyLocked(id: String, model: String): String {
        val e = entry ?: return qwenResult(false, "Engine is not ready.")
        val env = qwenEnv(id, model) ?: return qwenResult(false, "Unsupported Qwen model.")
        val old = secureKeys.qwenKey(id, model)
        if (!secureKeys.clearQwenKey(id, model)) return qwenResult(false, "Qwen API key could not be cleared.")
        val applied = try { e.callAttr("set_key", env, "").toString() == "True" } catch (_: Throwable) { false }
        if (!applied) {
            if (old != null) secureKeys.saveQwenKey(id, model, old)
            try { e.callAttr("set_key", env, old.orEmpty()) } catch (_: Throwable) {}
            return qwenResult(false, "Qwen API key could not be cleared.")
        }
        return qwenResult(true, "")
    }

    private fun qwenResult(ok: Boolean, error: String): String = JSONObject()
        .put("ok", ok)
        .apply { if (!ok) put("error", error) }
        .put("models", JSONObject()
            .put(SecureKeys.QWEN27_ID, ::secureKeys.isInitialized && secureKeys.qwenKeyStatus(SecureKeys.QWEN27_ID, SecureKeys.QWEN27_MODEL))
            .put(SecureKeys.QWEN35_ID, ::secureKeys.isInitialized && secureKeys.qwenKeyStatus(SecureKeys.QWEN35_ID, SecureKeys.QWEN35_MODEL)))
        .toString()

    /** JS sees app-local request settings and a key-presence bit; the key itself never leaves native storage. */
    fun openModelsServerStatus(): String {
        if (!::secureKeys.isInitialized) return """{"ok":true,"base_url":"","has_key":false,"protocol":"openai","send_model":false}"""
        return JSONObject()
            .put("ok", true)
            .put("base_url", secureKeys.openModelsServerUrl())
            .put("has_key", secureKeys.openModelsServerKey() != null)
            .put("protocol", secureKeys.openModelsServerProtocol())
            .put("send_model", secureKeys.openModelsServerSendModel())
            .toString()
    }

    /** Validate the URL in Python before atomically saving local preferences or applying the key env. */
    fun openModelsServerSave(id: String, endpoint: String, key: String, protocol: String, sendModel: Boolean, onDone: (String?, String?) -> Unit) {
        pool.execute {
            val result = try {
                started.await()
                if (!validLocalServerKeyInput(key)) {
                    serverResult(false, "API key must be at most 8192 characters and contain no control characters.")
                } else {
                    withControllerIdle {
                        saveOpenModelsServerLocked(endpoint, key, protocol, sendModel)
                    }
                }
            } catch (_: Throwable) {
                serverResult(false, "Self-hosted server settings could not be saved.")
            }
            onDone(result, null)
        }
    }

    /** Remove only the app-local key, leaving both Controller-managed credentials and the URL untouched. */
    fun openModelsServerClearKey(id: String, onDone: (String?, String?) -> Unit) {
        pool.execute {
            val result = try {
                started.await()
                withControllerIdle {
                    val oldUrl = secureKeys.openModelsServerUrl()
                    val oldKey = secureKeys.openModelsServerKey()
                    if (!secureKeys.clearOpenModelsServerKey()) {
                        secureKeys.restoreOpenModelsServer(oldUrl, oldKey, secureKeys.openModelsServerProtocol(), secureKeys.openModelsServerSendModel())
                        serverResult(false, "The local API key could not be cleared.")
                    } else {
                        val applied = try {
                            entry?.callAttr("set_key", LOCAL_OPEN_MODELS_SERVER_KEY, "")?.toString() == "True"
                        } catch (_: Throwable) { false }
                        if (applied) serverResult(true, "")
                        else {
                            secureKeys.restoreOpenModelsServer(oldUrl, oldKey, secureKeys.openModelsServerProtocol(), secureKeys.openModelsServerSendModel())
                            try { entry?.callAttr("set_key", LOCAL_OPEN_MODELS_SERVER_KEY, oldKey.orEmpty()) } catch (_: Throwable) {}
                            serverResult(false, "The local API key could not be cleared.")
                        }
                    }
                }
            } catch (_: Throwable) {
                serverResult(false, "The local API key could not be cleared.")
            }
            onDone(result, null)
        }
    }

    private fun saveOpenModelsServerLocked(endpoint: String, key: String, protocol: String, sendModel: Boolean): String {
        val e = entry ?: return serverResult(false, "Engine is not ready.")
        val oldUrl = secureKeys.openModelsServerUrl()
        val oldKey = secureKeys.openModelsServerKey()
        val oldProtocol = secureKeys.openModelsServerProtocol()
        val oldSendModel = secureKeys.openModelsServerSendModel()
        if (protocol !in setOf("openai", "ollama_chat")) return serverResult(false, "Unsupported self-hosted server protocol.")
        var pythonUrlApplied = false
        try {
            val validation = JSONObject(e.callAttr("set_open_models_server_url", endpoint).toString())
            if (!validation.optBoolean("ok")) {
                restoreLocalPythonSettings(e, oldUrl, oldKey, oldProtocol, oldSendModel)
                return serverResult(false, "Invalid self-hosted server URL.")
            }
            pythonUrlApplied = true
            val normalizedUrl = validation.optString("base_url", "")
            if (!applyLocalServerProtocol(e, protocol, sendModel)) {
                restoreLocalPythonSettings(e, oldUrl, oldKey, oldProtocol, oldSendModel)
                return serverResult(false, "Invalid self-hosted server protocol settings.")
            }
            val replacementKey = key.takeUnless { it.isBlank() }?.trim()
            val clearOldKey = normalizedUrl != oldUrl && replacementKey == null
            if (!secureKeys.saveOpenModelsServer(normalizedUrl, replacementKey, protocol, sendModel, clearKeyOnNull = clearOldKey)) {
                secureKeys.restoreOpenModelsServer(oldUrl, oldKey, oldProtocol, oldSendModel)
                restoreLocalPythonSettings(e, oldUrl, oldKey, oldProtocol, oldSendModel)
                return serverResult(false, "Self-hosted server settings could not be saved.")
            }
            val savedKey = secureKeys.openModelsServerKey().orEmpty()
            val applied = e.callAttr("set_key", LOCAL_OPEN_MODELS_SERVER_KEY, savedKey).toString() == "True"
            if (!applied) {
                secureKeys.restoreOpenModelsServer(oldUrl, oldKey, oldProtocol, oldSendModel)
                restoreLocalPythonSettings(e, oldUrl, oldKey, oldProtocol, oldSendModel)
                return serverResult(false, "Self-hosted server settings could not be applied.")
            }
            return serverResult(true, "")
        } catch (_: Throwable) {
            secureKeys.restoreOpenModelsServer(oldUrl, oldKey, oldProtocol, oldSendModel)
            if (pythonUrlApplied) restoreLocalPythonSettings(e, oldUrl, oldKey, oldProtocol, oldSendModel)
            return serverResult(false, "Self-hosted server settings could not be saved.")
        }
    }

    private fun restoreLocalPythonSettings(e: PyObject, url: String, key: String?, protocol: String, sendModel: Boolean) {
        try { e.callAttr("set_open_models_server_url", url) } catch (_: Throwable) {}
        applyLocalServerProtocol(e, protocol, sendModel)
        try { e.callAttr("set_key", LOCAL_OPEN_MODELS_SERVER_KEY, key.orEmpty()) } catch (_: Throwable) {}
    }

    /** Accept the JSON result contract and the current embedded setter's boolean until both sides converge. */
    private fun applyLocalServerProtocol(e: PyObject, protocol: String, sendModel: Boolean): Boolean = try {
        val result = e.callAttr("set_open_models_server_protocol", protocol, sendModel).toString()
        if (result.startsWith("{")) JSONObject(result).optBoolean("ok")
        else result.equals("True", ignoreCase = true)
    } catch (_: Throwable) { false }

    private fun validLocalServerKeyInput(value: String): Boolean =
        value.length <= MAX_LOCAL_SERVER_KEY_LENGTH && value.none { it.code < 32 || it.code == 127 }

    /** Run a short config transaction only when no model call is using the mutable provider configuration. */
    private fun withControllerIdle(action: () -> String): String {
        while (true) {
            var result: String? = null
            synchronized(controllerGate) {
                if (activeRequests.get() == 0) {
                    if (controllerApplyPending) {
                        reloadControllerConfigLocked()
                        applyControllerBundleLocked()
                    }
                    result = action()
                }
            }
            if (result != null) return result!!
            Thread.sleep(25L)
        }
    }

    private fun serverResult(ok: Boolean, error: String): String = JSONObject()
        .put("ok", ok)
        .apply {
            if (!ok) put("error", error)
            else {
                put("base_url", if (::secureKeys.isInitialized) secureKeys.openModelsServerUrl() else "")
                put("has_key", ::secureKeys.isInitialized && secureKeys.openModelsServerKey() != null)
                put("protocol", if (::secureKeys.isInitialized) secureKeys.openModelsServerProtocol() else "openai")
                put("send_model", ::secureKeys.isInitialized && secureKeys.openModelsServerSendModel())
            }
        }
        .toString()

    private fun applyOpenModelsServerLocalConfigLocked() {
        val e = entry ?: return
        try {
            val urlResult = JSONObject(e.callAttr("set_open_models_server_url", secureKeys.openModelsServerUrl()).toString())
            if (!urlResult.optBoolean("ok")) return
            if (!applyLocalServerProtocol(e, secureKeys.openModelsServerProtocol(), secureKeys.openModelsServerSendModel())) return
            val key = secureKeys.openModelsServerKey().orEmpty()
            e.callAttr("set_key", LOCAL_OPEN_MODELS_SERVER_KEY, key)
        } catch (_: Throwable) {
            // Keep the active Controller/bundled endpoint and avoid exposing local secrets in diagnostics.
        }
    }

    private fun applyQwenKeysLocked(e: PyObject? = entry) {
        try {
            val python = e ?: return
            python.callAttr("set_key", SecureKeys.QWEN27_ENV,
                secureKeys.qwenKey(SecureKeys.QWEN27_ID, SecureKeys.QWEN27_MODEL).orEmpty())
            python.callAttr("set_key", SecureKeys.QWEN35_ENV,
                secureKeys.qwenKey(SecureKeys.QWEN35_ID, SecureKeys.QWEN35_MODEL).orEmpty())
        } catch (_: Throwable) {
            // Keep native encrypted values intact; a later config apply or request can retry the env update.
        }
    }

    private fun qwenEnv(id: String, model: String): String? = when {
        id == SecureKeys.QWEN27_ID && model == SecureKeys.QWEN27_MODEL -> SecureKeys.QWEN27_ENV
        id == SecureKeys.QWEN35_ID && model == SecureKeys.QWEN35_MODEL -> SecureKeys.QWEN35_ENV
        else -> null
    }

    private fun validQwenKeyInput(value: String): Boolean {
        val trimmed = value.trim()
        val raw = if (trimmed.startsWith("Bearer ", ignoreCase = true)) trimmed.substring(7).trim() else trimmed
        return raw.isNotBlank() && raw.length <= MAX_QWEN_KEY_LENGTH && raw.none { it.code < 32 || it.code == 127 }
    }

    private fun copyPackagedReference(engineDir: java.io.File) {
        val target = engineDir.resolve(REFERENCE_FILENAME)
        val temp = engineDir.resolve("$REFERENCE_FILENAME.tmp")
        try {
            app.assets.open(REFERENCE_ASSET).use { input ->
                java.io.FileOutputStream(temp).use { output ->
                    val buffer = ByteArray(32 * 1024)
                    var total = 0L
                    while (true) {
                        val count = input.read(buffer)
                        if (count < 0) break
                        total += count
                        if (total > MAX_REFERENCE_BYTES) {
                            temp.delete()
                            return
                        }
                        output.write(buffer, 0, count)
                    }
                    output.fd.sync()
                }
            }
            if (!temp.renameTo(target)) {
                temp.delete()
                // A failed refresh must not remove a previously valid app-private snapshot.
            }
        } catch (_: Throwable) {
            temp.delete()
            // Older/dev APKs may not package the generated reference; Python can still start normally.
        }
    }

    /** Pair-code exchange remains native; the raw token is never passed to Python or JavaScript. */
    fun controllerPair(id: String, code: String, onDone: (String?, String?) -> Unit) {
        pool.execute {
            val parsed = try { org.json.JSONObject(controller.pair(code)) }
                catch (_: Exception) { org.json.JSONObject().put("ok", false) }
            if (parsed.optBoolean("ok")) {
                applyControllerConfigWhenIdle()
                parsed.put("config_status", try { org.json.JSONObject(controller.status()).optString("last_status") } catch (_: Exception) { "" })
            }
            onDone(parsed.toString(), null)
        }
    }

    /** Manual sync uploads prompt-free absolute usage summaries and stages the newest config. */
    fun controllerSync(id: String, onDone: (String?, String?) -> Unit) {
        pool.execute {
            val reports = controllerReportsJson()
            val result = try { org.json.JSONObject(controller.sync(reports, force = true)) }
                catch (_: Exception) { org.json.JSONObject().put("ok", false).put("error", "Controller offline hai.") }
            if (result.optBoolean("ok")) {
                applyControllerConfigWhenIdle()
                result.put("config_status", try { org.json.JSONObject(controller.status()).optString("last_status") } catch (_: Exception) { "" })
            }
            onDone(result.toString(), null)
        }
    }

    /** Assistant Controller reads stay asynchronous and return only ControllerLink's native-safe projection. */
    fun controllerAssistantRead(id: String, onDone: (String?, String?) -> Unit) {
        pool.execute {
            val result = try { org.json.JSONObject(controller.assistantState()) }
                catch (_: Throwable) { org.json.JSONObject().put("ok", false).put("error", "Controller offline hai.") }
            if (result.optBoolean("ok")) {
                applyControllerConfigWhenIdle()
                applyAssistantBriefingSettings(result)
            }
            onDone(result.toString(), null)
        }
    }

    /** Direct assistant edits are strictly validated and posted by the native ControllerLink client. */
    fun controllerAssistantUpdate(id: String, payloadJson: String, onDone: (String?, String?) -> Unit) {
        pool.execute {
            val result = try { org.json.JSONObject(controller.assistantUpdate(payloadJson)) }
                catch (_: Throwable) { org.json.JSONObject().put("ok", false).put("error", "Controller update nahi ho paya.") }
            if (result.optBoolean("ok")) {
                val state = try { org.json.JSONObject(controller.assistantState()) }
                    catch (_: Throwable) { org.json.JSONObject().put("ok", false) }
                if (state.optBoolean("ok")) {
                    applyControllerConfigWhenIdle()
                    applyAssistantBriefingSettings(state)
                    result.put("revision", state.optLong("revision", result.optLong("revision", 0L)))
                    result.put("applied", true)
                } else result.put("applied", false)
            }
            onDone(result.toString(), null)
        }
    }

    fun controllerStatus(): String = try { controller.status() }
        catch (_: Exception) { """{"linked":false,"revision":0}""" }

    private fun controllerReportsJson(): String? = try {
        started.await()
        entry?.callAttr("controller_reports")?.toString()
    } catch (_: Exception) { null }

    private fun syncControllerReports(force: Boolean) {
        val reports = controllerReportsJson() ?: return
        val result = try { org.json.JSONObject(controller.sync(reports, force = force)) }
            catch (_: Exception) { org.json.JSONObject() }
        if (result.optBoolean("ok")) applyControllerConfigWhenIdle()
    }

    private fun reloadControllerConfigLocked() {
        if (!ready) { controllerApplyPending = true; return }
        try {
            val result = entry?.callAttr("reload_controller_config", controller.configCache.absolutePath,
                controller.configPending.absolutePath)?.toString()
            if (result != null) {
                controller.noteConfigApply(result)
                applyOpenModelsServerLocalConfigLocked()
                applyQwenKeysLocked()
            }
            controllerApplyPending = false
        } catch (_: Exception) {
            // Keep the prior active config and last-known-good file if the adapter cannot reload.
        }
    }

    /** Apply a paired response directly into encrypted native stores; credential values never cross into JavaScript. */
    private fun applyControllerBundleLocked() {
        val bundle = controller.takeCredentialBundle() ?: return
        try {
            val credentials = bundle.optJSONObject("credentials") ?: return
            val revision = credentials.optLong("revision", 0L)
            val values = credentials.optJSONObject("values") ?: return
            val managed = credentials.optJSONArray("managed") ?: return
            for (index in 0 until managed.length()) {
                val name = managed.optString(index, "")
                if (name !in SecureKeys.NAMES) continue
                val next = values.optString(name, "").trim()
                val old = secureKeys.get(name).orEmpty()
                if (next.isBlank()) {
                    if (old.isNotEmpty()) {
                        if (!secureKeys.remove(name)) return
                        entry?.callAttr("set_key", name, "")
                    }
                } else if (next != old) {
                    if (!secureKeys.put(name, next)) return
                    entry?.callAttr("set_key", name, next)
                }
            }

            val setup = bundle.optJSONObject("setup") ?: JSONObject()
            val setupManaged = bundle.optJSONArray("setup_managed") ?: org.json.JSONArray()
            val managedSetup = (0 until setupManaged.length()).map { setupManaged.optString(it, "") }.toSet()
            // Untouched legacy setup stays native. Explicit Controller deletions clear its local copy.
            if (managedSetup.contains("news")) {
                val newsConfig = setup.optJSONObject("news") ?: JSONObject().put("url", "").put("secret", "")
                if (!JSONObject(NewsFcm.configureNews(app, newsConfig.toString())).optBoolean("ok")) return
            }
            if (managedSetup.contains("firebase")) {
                val firebaseConfig = setup.optJSONObject("firebase") ?: JSONObject()
                if (!JSONObject(NewsFcm.configureFcm(app, firebaseConfig.toString())).optBoolean("ok")) return
            }

            // Privacy consent is deliberately not remotely controlled. Only schedule fields are applied here.
            val settings = bundle.optJSONObject("device_settings") ?: JSONObject()
            if (settings.has("briefingOn") || settings.has("briefingTime")) {
                val old = BriefingScheduler.status(app)
                val on = if (settings.has("briefingOn")) settings.optBoolean("briefingOn") else old.optBoolean("on", false)
                val time = settings.optString("briefingTime", old.optString("time", "21:30"))
                val schedule = JSONObject().put("on", on).put("time", time)
                if (!BriefingScheduler.configure(app, schedule.toString()).let { JSONObject(it).optBoolean("ok") }) return
            }
            if (revision > 0L) controller.noteCredentialsApplied(revision)
        } catch (_: Throwable) {
            // Keep the prior revision so the next authenticated sync can retry without exposing details.
        }
    }

    private fun applyControllerConfigWhenIdle() {
        synchronized(controllerGate) {
            if (activeRequests.get() == 0) {
                reloadControllerConfigLocked()
                applyControllerBundleLocked()
            }
            else controllerApplyPending = true
        }
    }

    /** Controller assistant state carries only the approved briefing schedule fields, never credentials or consent. */
    private fun applyAssistantBriefingSettings(state: org.json.JSONObject) {
        try {
            val settings = state.optJSONObject("device_settings") ?: return
            if (!settings.has("briefingOn") && !settings.has("briefingTime")) return
            val old = BriefingScheduler.status(app)
            val on = if (settings.has("briefingOn")) settings.optBoolean("briefingOn") else old.optBoolean("on", false)
            val time = settings.optString("briefingTime", old.optString("time", "21:30"))
            BriefingScheduler.configure(app, org.json.JSONObject().put("on", on).put("time", time).toString())
        } catch (_: Throwable) {
            // Keep the previous local schedule if Android cannot apply the remote preference.
        }
    }

    /** Lessons list/add/edit/delete: a quick file operation in Python. No model call, so no foreground service. */
    fun lessons(opJson: String): String {
        return try {
            started.await()
            val e = entry ?: return """{"ok":false,"error":"Engine start nahi hua."}"""
            e.callAttr("lessons", opJson).toString()
        } catch (t: Throwable) {
            """{"ok":false,"error":"Lessons error."}"""
        }
    }

    fun submit(
        id: String, requestJson: String, onProgress: (String) -> Unit, foreground: Boolean = true,
        onDone: (String?, String?) -> Unit
    ) {
        if (foreground && inFlight.getAndIncrement() == 0) setForeground(true)
        synchronized(controllerGate) { activeRequests.incrementAndGet() }
        pool.execute {
            var result: String? = null
            var error: String? = null
            var usageBefore: Long? = null
            var shouldUpload = false
            var phoneLease: String? = null
            try {
                started.await()
                if (!cancelled.contains(id)) {
                    val e = entry ?: throw IllegalStateException(startError ?: "Engine did not start")
                    usageBefore = try { e.callAttr("usage_request_count").toLong() } catch (_: Exception) { null }
                    val progress = java.util.function.Consumer<String> { msg -> onProgress(msg) }
                    // Python also handles Stop arriving between this check and request registration.
                    val request = try { JSONObject(requestJson) } catch (_: Exception) { null }
                    val phone = request?.optJSONObject("phone_control")
                    if (phone != null) {
                        phoneLease = PhoneControl.beginRequest(id, request?.optString("main_model").orEmpty(), phone.optString("editor"))
                        val lease = phoneLease
                        if (lease == null) {
                            result = JSONObject().put("ok", false).put("type", "text")
                                .put("status", "consent_required")
                                .put("text", "Start a matching Phone control session in Settings first.").toString()
                        } else {
                            val nativeTool = java.util.function.Function<String, String> { action ->
                                if (cancelled.contains(id)) """{"ok":false,"code":"cancelled","error":"Stopped"}"""
                                else PhoneControl.execute(lease, action)
                            }
                            result = e.callAttr("handle", requestJson, progress, id, nativeTool).toString()
                        }
                    } else result = e.callAttr("handle", requestJson, progress, id).toString()
                    val usageAfter = try { e.callAttr("usage_request_count").toLong() } catch (_: Exception) { null }
                    shouldUpload = usageBefore != null && usageAfter != null && usageAfter > usageBefore!!
                }
            } catch (t: Throwable) {
                // Never include the request body here: it can contain the user's text.
                error = "Engine error: " + (t.message ?: t.javaClass.simpleName)
            } finally {
                phoneLease?.let { PhoneControl.finishRequest(it) }
                if (foreground && inFlight.decrementAndGet() == 0) setForeground(false)
                synchronized(controllerGate) {
                    activeRequests.decrementAndGet()
                    if (activeRequests.get() == 0 && controllerApplyPending) {
                        reloadControllerConfigLocked()
                        applyControllerBundleLocked()
                    }
                }
            }
            val wasCancelled = cancelled.remove(id)
            if (!wasCancelled) onDone(result, error)
            else if (phoneLease != null) {
                // Overlay/system Stop has no JS AbortSignal. Settle the native UI promise as well.
                onDone("""{"ok":false,"type":"text","status":"cancelled","text":"Phone control stopped."}""", null)
            }
            if (shouldUpload) pool.execute { syncControllerReports(force = false) }
        }
    }

    /** Stop: the late answer is dropped here, and Python cancels the running request so no further model calls
     *  (and tokens) are spent. Runs on the pool so the UI or main thread never waits for Python. */
    fun cancel(id: String) {
        cancelled.add(id)
        // Invalidate native authority synchronously: a late API response cannot touch the editor.
        PhoneControl.cancelRequest(id)
        pool.execute {
            try {
                started.await()
                entry?.callAttr("cancel", id)
            } catch (t: Throwable) {
                // Best effort: the answer is still dropped even if Python could not be told to stop.
            }
        }
    }

    private const val LOCAL_OPEN_MODELS_SERVER_KEY = "ADARSH_OPEN_MODELS_SERVER_API_KEY"
    private const val MAX_LOCAL_SERVER_KEY_LENGTH = 8192
    private const val MAX_QWEN_KEY_LENGTH = 4096
    // Match build_offline_reference.MAX_REVIEW_OUTPUT_BYTES; legacy Offline's bound is unchanged.
    private const val MAX_REFERENCE_BYTES = 9L * 1024L * 1024L
    private const val REFERENCE_ASSET = "app-source-review-reference.json"
    private const val REFERENCE_FILENAME = "app-source-reference.json"

    // A foreground service keeps the process alive while a long multi-model request runs in the background.
    private fun setForeground(on: Boolean) {
        try {
            val i = Intent(app, EngineService::class.java)
            if (on) {
                if (Build.VERSION.SDK_INT >= 26) app.startForegroundService(i) else app.startService(i)
            } else app.stopService(i)
        } catch (e: Exception) {
            // Starting a foreground service from the background can be refused on Android 12+. The request still runs.
        }
    }
}
