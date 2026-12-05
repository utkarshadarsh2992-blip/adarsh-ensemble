package app.adarsh.ensemble

import android.content.Context
import android.content.SharedPreferences
import android.util.Log
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey
import java.security.GeneralSecurityException

/** Controller-delivered provider API keys, encrypted with Android Keystore and never exposed to JavaScript. */
class SecureKeys(private val ctx: Context) {
    private val prefs: SharedPreferences = open()
    // Deliberately separate from Controller-managed provider slots. The local self-hosted key and
    // endpoint are app-owned settings, encrypted with the same Android Keystore master key.
    private val openModelsServerPrefs: SharedPreferences = openOpenModelsServerStore()
    // Qwen keys are app-local optional credentials and deliberately have their own encrypted
    // preference file, separate from Controller-managed credentials and local Open Models setup.
    private val qwenPrefs: SharedPreferences = openQwenStore()

    private fun create(): SharedPreferences {
        return create(FILE)
    }

    private fun create(file: String): SharedPreferences {
        val master = MasterKey.Builder(ctx).setKeyScheme(MasterKey.KeyScheme.AES256_GCM).build()
        return EncryptedSharedPreferences.create(
            ctx, file, master,
            EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
            EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM
        )
    }

    /** A damaged local store must not reset or overwrite Controller-managed provider credentials. */
    private fun openOpenModelsServerStore(): SharedPreferences {
        var last: Exception? = null
        for (attempt in 0 until OPEN_ATTEMPTS) {
            try {
                return create(OPEN_MODELS_SERVER_FILE)
            } catch (e: Exception) {
                last = e
                Log.w(TAG, "local Open Models store open failed (attempt ${attempt + 1}): ${e.javaClass.simpleName}")
                if (attempt + 1 < OPEN_ATTEMPTS) {
                    try { Thread.sleep(250L * (attempt + 1)) } catch (_: InterruptedException) { break }
                }
            }
        }
        Log.w(TAG, "local Open Models encrypted store unreadable (${last?.javaClass?.simpleName}): starting clean")
        ctx.deleteSharedPreferences(OPEN_MODELS_SERVER_FILE)
        return create(OPEN_MODELS_SERVER_FILE)
    }

    private fun openQwenStore(): SharedPreferences {
        var last: Exception? = null
        for (attempt in 0 until OPEN_ATTEMPTS) {
            try {
                return create(QWEN_FILE)
            } catch (e: Exception) {
                last = e
                Log.w(TAG, "local Qwen store open failed (attempt ${attempt + 1}): ${e.javaClass.simpleName}")
                if (attempt + 1 < OPEN_ATTEMPTS) {
                    try { Thread.sleep(250L * (attempt + 1)) } catch (_: InterruptedException) { break }
                }
            }
        }
        Log.w(TAG, "local Qwen encrypted store unreadable (${last?.javaClass?.simpleName}): starting clean")
        ctx.deleteSharedPreferences(QWEN_FILE)
        return create(QWEN_FILE)
    }

    /** Retry a transient Keystore failure first; if encrypted storage is unrecoverable, reset it and let the next
     *  authenticated Controller sync restore the values without sending them through the WebView. */
    private fun open(): SharedPreferences {
        var last: Exception? = null
        for (attempt in 0 until OPEN_ATTEMPTS) {
            try {
                return create()
            } catch (e: Exception) {
                last = e
                Log.w(TAG, "key store open failed (attempt ${attempt + 1}): ${e.javaClass.simpleName}")
                if (attempt + 1 < OPEN_ATTEMPTS) {
                    try { Thread.sleep(250L * (attempt + 1)) } catch (_: InterruptedException) { break }
                }
            }
        }
        val permanent = last?.let { unreadable(it) } ?: false
        Log.w(TAG, "key store unreadable (${last?.javaClass?.simpleName}, permanent=$permanent): starting clean")
        ctx.deleteSharedPreferences(FILE)
        return create()
    }

    private fun unreadable(e: Throwable): Boolean {
        var c: Throwable? = e
        var depth = 0
        while (c != null && depth < 8) {
            if (c is GeneralSecurityException || c.javaClass.name.contains("InvalidProtocolBuffer")) return true
            c = c.cause
            depth++
        }
        return false
    }

    fun get(name: String): String? = if (name in NAMES) prefs.getString(name, null)?.takeIf { it.isNotBlank() } else null

    /** The first saved key of a provider: base name, then _2, then _3 (Controller manages three slots). */
    fun first(base: String): String? = slots(base).firstNotNullOfOrNull { get(it) }

    /** All non-empty configured slots in priority order; values stay native and encrypted at rest. */
    fun all(base: String): List<String> = slots(base).mapNotNull { get(it) }.distinct()

    fun put(name: String, value: String): Boolean {
        if (name !in NAMES || value.isBlank()) return false
        return prefs.edit().putString(name, value.trim()).commit()
    }

    fun remove(name: String): Boolean = name in NAMES && prefs.edit().remove(name).commit()

    /** Return only whether a supported Qwen slot has a saved key; the secret never crosses native boundaries. */
    fun qwenKeyStatus(id: String, model: String): Boolean = qwenName(id, model)?.let {
        qwenPrefs.getString(it, null)?.isNotBlank() == true
    } ?: false

    fun qwenKey(id: String, model: String): String? = qwenName(id, model)?.let {
        qwenPrefs.getString(it, null)?.takeIf { value -> value.isNotBlank() }
    }

    /** Store a raw key or a single Bearer-wrapped key after normalizing the wrapper away. */
    fun saveQwenKey(id: String, model: String, value: String): Boolean {
        val name = qwenName(id, model) ?: return false
        val normalized = normalizeQwenKey(value) ?: return false
        return qwenPrefs.edit().putString(name, normalized).commit()
    }

    fun clearQwenKey(id: String, model: String): Boolean {
        val name = qwenName(id, model) ?: return false
        return qwenPrefs.edit().remove(name).commit()
    }

    private fun qwenName(id: String, model: String): String? = when {
        id == QWEN27_ID && model == QWEN27_MODEL -> QWEN27_ENV
        id == QWEN35_ID && model == QWEN35_MODEL -> QWEN35_ENV
        else -> null
    }

    private fun normalizeQwenKey(value: String): String? {
        val trimmed = value.trim()
        if (trimmed.startsWith("Bearer ", ignoreCase = true)) {
            val raw = trimmed.substring(7).trim()
            if (raw.isBlank()) return null
            return raw.takeIf { it.length <= MAX_QWEN_KEY && it.none { ch -> ch.code < 32 || ch.code == 127 } }
        }
        return trimmed.takeIf { it.isNotBlank() && it.length <= MAX_QWEN_KEY && it.none { ch -> ch.code < 32 || ch.code == 127 } }
    }

    /** Saved app-local endpoint; an empty value means use the currently active Controller/bundled endpoint. */
    fun openModelsServerUrl(): String = openModelsServerPrefs.getString(OPEN_MODELS_SERVER_URL, "").orEmpty()

    /** The key is returned only to native code so it can be applied to the embedded Python process. */
    fun openModelsServerKey(): String? = openModelsServerPrefs.getString(OPEN_MODELS_SERVER_KEY, null)
        ?.takeIf { it.isNotBlank() }

    /** Protocol and request-shape options are app-owned; no value is written to Controller configuration. */
    fun openModelsServerProtocol(): String = openModelsServerPrefs.getString(OPEN_MODELS_SERVER_PROTOCOL, "openai")
        ?.takeIf { it == "openai" || it == "ollama_chat" } ?: "openai"

    fun openModelsServerSendModel(): Boolean = openModelsServerPrefs.getBoolean(OPEN_MODELS_SERVER_SEND_MODEL, false)

    /** Atomically store local endpoint, key and protocol. Null retains the key unless clearKeyOnNull is requested. */
    fun saveOpenModelsServer(url: String, key: String?, protocol: String, sendModel: Boolean, clearKeyOnNull: Boolean = false): Boolean {
        if (url.length > 500 || protocol !in setOf("openai", "ollama_chat") || (key != null && !validOpenModelsServerKey(key))) return false
        val edit = openModelsServerPrefs.edit()
            .putString(OPEN_MODELS_SERVER_URL, url)
            .putString(OPEN_MODELS_SERVER_PROTOCOL, protocol)
            .putBoolean(OPEN_MODELS_SERVER_SEND_MODEL, sendModel)
        if (key != null) edit.putString(OPEN_MODELS_SERVER_KEY, key.trim())
        else if (clearKeyOnNull) edit.remove(OPEN_MODELS_SERVER_KEY)
        return edit.commit()
    }

    /** Roll back an unsuccessful native/Python apply without touching any Controller credential. */
    fun restoreOpenModelsServer(url: String, key: String?, protocol: String, sendModel: Boolean): Boolean {
        val edit = openModelsServerPrefs.edit()
            .putString(OPEN_MODELS_SERVER_URL, url)
            .putString(OPEN_MODELS_SERVER_PROTOCOL, if (protocol == "ollama_chat") protocol else "openai")
            .putBoolean(OPEN_MODELS_SERVER_SEND_MODEL, sendModel)
        if (key == null) edit.remove(OPEN_MODELS_SERVER_KEY) else edit.putString(OPEN_MODELS_SERVER_KEY, key)
        return edit.commit()
    }

    /** Clear only the app-local API key; preserve the saved endpoint URL. */
    fun clearOpenModelsServerKey(): Boolean = openModelsServerPrefs.edit().remove(OPEN_MODELS_SERVER_KEY).commit()

    private fun validOpenModelsServerKey(value: String): Boolean =
        value.length <= MAX_OPEN_MODELS_SERVER_KEY && value.none { it.code < 32 || it.code == 127 }

    /** Optional remote-backend bearer token; kept in the same Keystore-backed store as provider keys. */
    fun getBackendToken(): String? = prefs.getString(BACKEND_TOKEN, null)?.takeIf { it.isNotBlank() }

    fun putBackendToken(value: String): Boolean = value.isNotBlank() &&
        prefs.edit().putString(BACKEND_TOKEN, value.trim()).commit()

    fun removeBackendToken(): Boolean = prefs.edit().remove(BACKEND_TOKEN).commit()

        companion object {
        const val FILE = "adarsh_keys"
        private const val OPEN_MODELS_SERVER_FILE = "adarsh_open_models_server"
        private const val QWEN_FILE = "adarsh_qwen_keys"
        private const val TAG = "SecureKeys"
        private const val OPEN_ATTEMPTS = 3
        const val KEY_SLOTS = 3
        private const val BACKEND_TOKEN = "BACKEND_BEARER_TOKEN"
        private const val OPEN_MODELS_SERVER_URL = "LOCAL_OPEN_MODELS_SERVER_URL"
        private const val OPEN_MODELS_SERVER_KEY = "LOCAL_OPEN_MODELS_SERVER_API_KEY"
        private const val OPEN_MODELS_SERVER_PROTOCOL = "LOCAL_OPEN_MODELS_SERVER_PROTOCOL"
        private const val OPEN_MODELS_SERVER_SEND_MODEL = "LOCAL_OPEN_MODELS_SERVER_SEND_MODEL"
        private const val MAX_OPEN_MODELS_SERVER_KEY = 8192
        private const val MAX_QWEN_KEY = 4096
        const val QWEN27_ID = "own-qwen27"
        const val QWEN27_MODEL = "own-qwen27"
        const val QWEN27_ENV = "ADARSH_QWEN27_API_KEY"
        const val QWEN35_ID = "own-qwen35"
        const val QWEN35_MODEL = "own-qwen35"
        const val QWEN35_ENV = "ADARSH_QWEN35_API_KEY"

        /** Provider env names that have 3 slots: X, X_2, X_3 (Cloudflare: token + account id per slot). */
        private val SLOTTED = listOf(
            "GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY",
            "CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID", "NVIDIA_API_KEY",
            "OPEN_MODELS_SERVER_API_KEY"
        )

        fun slots(base: String): List<String> = (1..KEY_SLOTS).map { if (it == 1) base else "${base}_$it" }

        /** Controller-managed provider slots and Tavily; the ADARSH local Open Models key is separate. */
        val NAMES: List<String> = (1..KEY_SLOTS).flatMap { s -> SLOTTED.map { if (s == 1) it else "${it}_$s" } } +
            listOf("TAVILY_API_KEY")
    }
}
