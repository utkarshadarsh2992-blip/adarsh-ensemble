package app.adarsh.ensemble

import android.app.Activity
import android.app.ActivityManager
import android.content.Context
import android.content.Intent
import android.database.Cursor
import android.net.Uri
import android.os.StatFs
import android.provider.OpenableColumns
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.IOException
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest
import java.util.Locale
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

/** Offline-only Open Models storage and JNI facade. Only user-initiated fixed model-weight downloads use the network; inference remains offline. */
class OpenModels(
    private val context: Context,
    private val progress: (String, String) -> Unit,
    private val deliver: (String, String?, String?) -> Unit,
    private val launchPicker: (Intent) -> Unit
) {
    interface DeltaSink { fun onDelta(text: String) }

    private val root = File(context.filesDir, "open-models").apply { mkdirs() }
    private val worker: ExecutorService = Executors.newSingleThreadExecutor { r -> Thread(r, "adarsh-open-models") }
    private val cancelled = ConcurrentHashMap.newKeySet<String>()
    private val activeRequests = ConcurrentHashMap.newKeySet<String>()
    private val activeModels = ConcurrentHashMap<String, String>()
    private val activeDownloads = ConcurrentHashMap<String, HttpURLConnection>()
    private val stopped = AtomicBoolean(false)
    @Volatile private var importingId: String? = null
    @Volatile private var pickerRequestId: String? = null
    @Volatile private var downloadModelId: String? = null
    @Volatile private var downloadedModelId: String? = null
    @Volatile private var busy = false
    @Volatile private var loadedId = ""
    @Volatile private var loadContext = 0
    @Volatile private var shutdownQueued = false

    init {
        OpenModelsNative.acquire()
        cleanupParts()
        // Native backend initialization can touch the loader and must never run on the Activity/UI thread.
        worker.execute { OpenModelsNative.init() }
    }

    fun request(id: String, json: String): String {
        if (stopped.get()) { deliver(id, null, "Open Models runtime band hai"); return "" }
        val req = try { JSONObject(json) } catch (_: Exception) { deliver(id, null, "Invalid Open Models request"); return "" }
        val op = req.optString("op", "status")
        if (op !in setOf("status", "models", "import", "load", "unload", "delete", DOWNLOAD_OP)) {
            deliver(id, null, "Unsupported Open Models operation"); return ""
        }
        if (op == "import") {
            if (busy || importingId != null) { deliver(id, state(error = "Another Open Models operation is busy"), null); return "" }
            pickerRequestId = id
            importingId = id
            busy = true
            try {
                launchPicker(Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("*/*"))
            } catch (_: Exception) {
                importingId = null; pickerRequestId = null; busy = false
                deliver(id, state(error = "GGUF document picker unavailable"), null)
            }
            return ""
        }
        if (op == DOWNLOAD_OP) {
            if (busy || importingId != null) { deliver(id, state(error = "Another Open Models operation is busy"), null); return "" }
            busy = true
            worker.execute {
                if (stopped.get() || cancelled.remove(id)) { busy = false; return@execute }
                activeRequests.add(id)
                try {
                    val out = downloadQwen3(id)
                    if (!cancelled.contains(id) && !stopped.get()) deliver(id, out, null)
                } catch (e: Exception) {
                    if (!cancelled.contains(id) && !stopped.get()) deliver(id, state(error = (e.message ?: "Qwen3 download failed").take(200), settled = true), null)
                } finally {
                    activeRequests.remove(id)
                    activeModels.remove(id)
                    cancelled.remove(id)
                    busy = false
                }
            }
            return ""
        }
        worker.execute {
            if (stopped.get() || cancelled.remove(id)) return@execute
            activeRequests.add(id)
            val model = req.optString("model")
            if (model.isNotEmpty()) activeModels[id] = model
            val changing = op in setOf("load", "unload", "delete")
            if (changing) busy = true
            try {
                val out = when (op) {
                    "status", "models" -> state()
                    "load" -> load(id, req)
                    "unload" -> unload()
                    "delete" -> delete(req.optString("model"))
                    else -> state()
                }
                if (!cancelled.contains(id) && !stopped.get()) deliver(id, out, null)
            } catch (e: Exception) {
                if (!cancelled.contains(id) && !stopped.get()) deliver(id, state(error = (e.message ?: "Native operation failed").take(200), settled = changing), null)
            } finally {
                activeRequests.remove(id)
                activeModels.remove(id)
                cancelled.remove(id)
                if (changing) busy = false
            }
        }
        return ""
    }

    fun onPickerResult(resultCode: Int, data: Intent?) {
        val requestId = pickerRequestId ?: return
        pickerRequestId = null
        val uri = if (resultCode == Activity.RESULT_OK) data?.data else null
        worker.execute {
            activeRequests.add(requestId)
            try {
                if (uri == null) {
                    importingId = null
                    busy = false
                    if (!cancelled.contains(requestId) && !stopped.get()) deliver(requestId, state(), null)
                } else if (!cancelled.contains(requestId) && !stopped.get()) {
                    importUri(requestId, uri)
                }
            } catch (e: Exception) {
                importingId = null
                busy = false
                if (!cancelled.contains(requestId) && !stopped.get()) deliver(requestId, state(error = (e.message ?: "GGUF import failed").take(200)), null)
            } finally {
                activeRequests.remove(requestId)
                activeModels.remove(requestId)
                cancelled.remove(requestId)
                importingId = null
                busy = false
            }
        }
    }

    fun chat(id: String, requestJson: String) {
        if (stopped.get()) { deliver(id, null, "Open Models runtime band hai"); return }
        val req = try { JSONObject(requestJson) } catch (_: Exception) { deliver(id, null, "Invalid offline model request"); return }
        val cfg = req.optJSONObject("open_models")
        if (req.optString("mode") != "open_models" || cfg?.optString("backend") != "offline") {
            deliver(id, null, "Offline Open Models request required"); return
        }
        val model = cfg.optString("model")
        if (!model.matches(MODEL_ID)) { deliver(id, null, "Offline model ID invalid"); return }
        if (!File(root, "$model.gguf").isFile) { deliver(id, null, "Offline model nahi mila"); return }
        if (req.optJSONArray("attachments")?.length() ?: 0 > 0 || req.optString("source", "auto") != "auto" || (req.optJSONArray("answers")?.length() ?: 0) > 0) {
            deliver(id, null, "Offline Open Models text-only hai; attachments/manual source allowed nahi"); return
        }
        val text = if (req.has("text") && req.opt("text") is String) req.optString("text") else ""
        if (text.isBlank()) { deliver(id, null, "Offline model ke liye user text zaroori hai"); return }
        if (text.length > MAX_TEXT_CHARS) { deliver(id, null, "Current question bahut lamba hai; ise chhota karke dobara bhejein."); return }
        val contextValue = req.intBound("context", cfg.intBound("context", 2048, MIN_CONTEXT, MAX_CONTEXT), MIN_CONTEXT, MAX_CONTEXT)
        val maxValue = req.intBound("max_tokens", cfg.intBound("max_tokens", 512, 1, MAX_OUTPUT), 1, MAX_OUTPUT)
        val temperatureValue = req.doubleBound("temperature", cfg.doubleBound("temperature", 0.7, 0.0, 2.0), 0.0, 2.0)
        if (contextValue == null || maxValue == null || temperatureValue == null) {
            deliver(id, null, "Offline model settings invalid (context 512..4096, max_tokens 1..2048, temperature 0..2)"); return
        }
        val contextSize = contextValue
        val maxTokens = maxValue
        val temperature = temperatureValue
        if (maxTokens > contextSize) {
            deliver(id, null, "Offline model settings invalid (max_tokens cannot exceed context)"); return
        }
        if (loadedId != model) { deliver(id, null, "Load this offline model before chatting"); return }
        if (loadContext != contextSize) { deliver(id, null, "Context changed; reload the loaded offline model first"); return }

        val normalized = JSONObject(requestJson).apply {
            put("context", contextSize)
            put("max_tokens", maxTokens)
            put("temperature", temperature)
            put("text", text)
            // Only the current chat's text history is meaningful to the local model.
            if (!accessCurrentChat(req)) put("history", JSONArray())
        }.toString()
        worker.execute {
            if (stopped.get() || cancelled.remove(id)) return@execute
            activeRequests.add(id); activeModels[id] = model; busy = true
            try {
                if (loadedId != model || loadContext != contextSize) {
                    if (!cancelled.contains(id) && !stopped.get()) deliver(id, null, "Loaded offline model or context changed"); return@execute
                }
                if (cancelled.contains(id) || stopped.get()) return@execute
                val sink = object : DeltaSink {
                    override fun onDelta(text: String) {
                        if (!cancelled.contains(id) && !stopped.get()) {
                            progress(id, "\u0001open_delta " + JSONObject().put("text", text).toString())
                        }
                    }
                }
                val raw = OpenModelsNative.generate(id, model, normalized, sink)
                val out = try { JSONObject(raw) } catch (_: Exception) { JSONObject().put("ok", false).put("error", "Native inference returned invalid result") }
                if (cancelled.contains(id) || out.optBoolean("cancelled")) return@execute
                if (!out.optBoolean("ok")) { deliver(id, null, out.optString("error", "Offline inference failed")); return@execute }
                val meta = metadata(model)
                val result = JSONObject().put("type", "text").put("text", out.optString("text"))
                    .put("incomplete", out.optBoolean("incomplete", false))
                    .put("localOnly", true)
                    .put("openModel", JSONObject().put("backend", "offline").put("model", model).put("name", meta.optString("name", model)).put("bytes", meta.optLong("bytes", 0)))
                deliver(id, result.toString(), null)
            } finally {
                busy = false
                activeRequests.remove(id); activeModels.remove(id); cancelled.remove(id)
            }
        }
    }

    /** Cancellation is intentionally non-blocking: nativeCancel only flips an atomic flag. */
    fun cancel(id: String) {
        if (id.isBlank()) return
        cancelled.add(id)
        activeDownloads.remove(id)?.disconnect()
        OpenModelsNative.cancel(id, activeModels[id].orEmpty())
    }

    /** Mark stopped/cancelled synchronously, then perform potentially blocking native cleanup on the worker. */
    fun shutdown() {
        if (!stopped.compareAndSet(false, true)) return
        cancelled.addAll(activeRequests)
        cancelled.addAll(listOfNotNull(importingId, pickerRequestId))
        activeDownloads.values.forEach { try { it.disconnect() } catch (_: Exception) {} }
        activeRequests.forEach { OpenModelsNative.cancel(it, activeModels[it].orEmpty()) }
        if (shutdownQueued) return
        shutdownQueued = true
        try {
            worker.execute {
                try { OpenModelsNative.release() }
                finally { worker.shutdown() }
            }
        } catch (_: Exception) {
            // The worker is already stopping; native cancellation above remains synchronous and non-blocking.
            OpenModelsNative.releaseAsyncFallback()
        }
    }

    private fun importUri(requestId: String, uri: Uri) {
        val name = displayName(uri) ?: "model.gguf"
        val lower = name.lowercase()
        if (isMultiPartGgufName(lower)) throw IllegalArgumentException("Split GGUF part mila; ek complete single-file model choose karein.")
        val claimed = try { context.contentResolver.openFileDescriptor(uri, "r")?.use { it.statSize } ?: -1L } catch (_: Exception) { -1L }
        val initialFree = freeStorage()
        val allowed = maxModelBytes(initialFree)
        if (claimed in 0..4 || (claimed > 0 && claimed > allowed)) throw IllegalArgumentException("GGUF size device storage/RAM limit se bahar hai")
        val id = "m_" + UUID.randomUUID().toString().replace("-", "")
        val partial = File(root, "$id.gguf.part")
        val target = File(root, "$id.gguf")
        val metaPart = metadataFile(id).resolveSibling("$id.json.part")
        try {
            context.contentResolver.openInputStream(uri)?.use { input ->
                FileOutputStream(partial).use { output ->
                    val header = ByteArray(24); var got = 0
                    while (got < header.size) { val n = input.read(header, got, header.size - got); if (n < 0) break; got += n }
                    validateGgufHeader(header, got)
                    output.write(header, 0, got)
                    val buf = ByteArray(1024 * 1024); var copied = got.toLong()
                    while (true) {
                        if (cancelled.contains(requestId) || stopped.get()) throw InterruptedException("cancelled")
                        val n = input.read(buf); if (n < 0) break
                        val next = copied + n
                        if (next > allowed || freeStorage() < (allowed - next).coerceAtLeast(0L) + STORAGE_RESERVE) throw IllegalArgumentException("GGUF size/storage limit exceeded")
                        copied = next; output.write(buf, 0, n)
                    }
                    if (claimed > 0 && copied != claimed) throw IllegalArgumentException("Selected file changed while it was being imported")
                    if (copied <= 24L || copied > allowed) throw IllegalArgumentException("GGUF size limit exceeded")
                    output.fd.sync()
                }
            } ?: throw IllegalArgumentException("Selected file read nahi hua")
            if (partial.length() <= 24L || (claimed > 0 && partial.length() != claimed) || !partial.renameTo(target)) throw IllegalStateException("Atomic GGUF import rename failed")
            FileOutputStream(metaPart).use { it.write(JSONObject().put("name", name.take(180)).put("bytes", target.length()).toString().toByteArray(Charsets.UTF_8)); it.fd.sync() }
            if (!metaPart.renameTo(metadataFile(id))) throw IllegalStateException("GGUF metadata commit failed")
            importingId = null
            busy = false
            if (!cancelled.contains(requestId) && !stopped.get()) deliver(requestId, state(), null)
        } catch (e: Exception) {
            partial.delete(); target.delete(); metaPart.delete(); metadataFile(id).delete(); throw e
        }
    }

    private fun load(requestId: String, req: JSONObject): String {
        val id = req.optString("model")
        if (!id.matches(MODEL_ID)) return state(error = "Offline model ID invalid", settled = true)
        val f = File(root, "$id.gguf")
        if (!f.isFile) return state(error = "Offline model nahi mila", settled = true)
        val contextSize = req.intBound("context", 2048, MIN_CONTEXT, MAX_CONTEXT) ?: return state(error = "Context must be 512..4096", settled = true)
        if (cancelled.contains(requestId) || stopped.get()) return state(error = "Cancelled", settled = true)
        // A previous Activity may have released its facade while the shared backend remained alive.
        // Drop any old native weights before measuring capacity for a replacement/reload.
        OpenModelsNative.unload(); loadedId = ""; loadContext = 0
        val memory = ActivityManager.MemoryInfo().also { (context.getSystemService(Context.ACTIVITY_SERVICE) as? ActivityManager)?.getMemoryInfo(it) }
        val runtimeReserve = (128L * 1024 * 1024) + contextSize.toLong() * 4096L * 8L
        val required = f.length() + maxOf(runtimeReserve, f.length() / 5L)
        if (memory.availMem < required) return state(error = "Is model ke liye abhi enough free RAM nahi hai", settled = true)
        if (cancelled.contains(requestId) || stopped.get()) return state(error = "Cancelled", settled = true)
        val raw = OpenModelsNative.load(requestId, id, f.absolutePath, contextSize, 4)
        val out = try { JSONObject(raw) } catch (_: Exception) { JSONObject() }
        if (!out.optBoolean("ok")) { loadedId = ""; loadContext = 0; return state(error = out.optString("error", "Model load failed"), settled = true) }
        loadedId = id; loadContext = contextSize; return state(settled = true)
    }
    private fun unload(): String { OpenModelsNative.unload(); loadedId = ""; loadContext = 0; return state(settled = true) }
    private fun delete(id: String): String {
        if (!id.matches(MODEL_ID)) return state(error = "Offline model ID invalid", settled = true)
        if (loadedId == id) { OpenModelsNative.unload(); loadedId = ""; loadContext = 0 }
        File(root, "$id.gguf").delete(); metadataFile(id).delete(); return state(settled = true)
    }

    private fun state(error: String? = null, settled: Boolean = false): String {
        val runtimeError = error ?: OpenModelsNative.unavailable()
        val models = JSONArray(); root.listFiles()?.filter { it.extension.lowercase() == "gguf" && it.isFile }?.sortedBy { it.name }?.forEach {
            val id = it.name.removeSuffix(".gguf"); val m = metadata(id)
            models.put(JSONObject().put("id", id).put("name", m.optString("name", id)).put("bytes", it.length()))
        }
        val mem = ActivityManager.MemoryInfo().also { (context.getSystemService(Context.ACTIVITY_SERVICE) as? ActivityManager)?.getMemoryInfo(it) }
        val device = JSONObject().put("total_ram", mem.totalMem).put("available_ram", mem.availMem).put("free_storage", freeStorage())
        val preset = JSONObject().put("id", QWEN3_PRESET_ID).put("name", "Qwen3 0.6B Q8_0")
            .put("bytes", QWEN3_BYTES).put("sha256", QWEN3_SHA256).put("license", "Apache-2.0")
            .put("repository", QWEN3_REPOSITORY).put("revision", QWEN3_REVISION).put("filename", QWEN3_FILENAME)
        return JSONObject().put("ok", runtimeError == null).put("models", models).put("loaded", loadedId).put("busy", if (settled) false else busy)
            .put("importing", if (settled) false else importingId != null).put("downloading", activeDownloads.isNotEmpty()).put("download_preset", preset)
            .put("device", device).apply {
                downloadModelId?.let { put("download_model_id", it) }
                downloadedModelId?.let { put("downloaded_model", it) }
                if (runtimeError != null) put("error", runtimeError)
            }.toString()
    }

    private fun downloadQwen3(requestId: String): String {
        findExistingQwen3()?.let {
            downloadModelId = it
            downloadedModelId = it
            return state(settled = true)
        }
        val initialFree = freeStorage()
        val allowed = maxModelBytes(initialFree)
        if (QWEN3_BYTES > allowed || initialFree < QWEN3_BYTES + STORAGE_RESERVE) {
            throw IllegalArgumentException("Qwen3 GGUF size/storage limit exceeded")
        }
        val id = "m_" + UUID.randomUUID().toString().replace("-", "")
        downloadModelId = id
        val partial = File(root, "$id.gguf.part")
        val target = File(root, "$id.gguf")
        val metaPart = metadataFile(id).resolveSibling("$id.json.part")
        val deadline = System.nanoTime() + DOWNLOAD_MAX_NANOS
        try {
            val digest = MessageDigest.getInstance("SHA-256")
            var connection: HttpURLConnection? = null
            try {
                var nextUrl = QWEN3_URL
                var redirects = 0
                while (true) {
                    ensureDownloadActive(requestId, deadline)
                    val candidate = URL(nextUrl)
                    requireTrustedDownloadUrl(candidate)
                    connection = (candidate.openConnection() as? HttpURLConnection)
                        ?: throw IOException("Qwen3 HTTPS connection unavailable")
                    connection!!.instanceFollowRedirects = false
                    connection!!.connectTimeout = DOWNLOAD_CONNECT_TIMEOUT_MS
                    connection!!.readTimeout = DOWNLOAD_READ_TIMEOUT_MS
                    connection!!.useCaches = false
                    connection!!.allowUserInteraction = false
                    // Deliberately blank: no application cookies or server credentials cross this boundary.
                    connection!!.setRequestProperty("Cookie", "")
                    connection!!.setRequestProperty("Authorization", "")
                    activeDownloads[requestId] = connection!!
                    connection!!.connect()
                    val code = connection!!.responseCode
                    if (code in 300..399) {
                        val location = connection!!.getHeaderField("Location")
                        connection!!.disconnect()
                        activeDownloads.remove(requestId, connection!!)
                        connection = null
                        if (location.isNullOrBlank() || redirects >= MAX_DOWNLOAD_REDIRECTS) throw IOException("Qwen3 download redirect rejected")
                        nextUrl = URL(candidate, location).toExternalForm()
                        redirects++
                        continue
                    }
                    if (code != HttpURLConnection.HTTP_OK) throw IOException("Qwen3 download HTTP $code")
                    val contentLength = connection!!.contentLengthLong
                    if (contentLength != QWEN3_BYTES) throw IOException("Qwen3 download length mismatch")
                    BufferedInputStream(connection!!.inputStream).use { input ->
                        FileOutputStream(partial).use { output ->
                            val header = ByteArray(24)
                            var got = 0
                            while (got < header.size) {
                                ensureDownloadActive(requestId, deadline)
                                val n = input.read(header, got, header.size - got)
                                if (n < 0) break
                                if (n == 0) continue
                                got += n
                            }
                            validateGgufHeader(header, got)
                            digest.update(header, 0, got)
                            output.write(header, 0, got)
                            var copied = got.toLong()
                            val buffer = ByteArray(1024 * 1024)
                            while (true) {
                                ensureDownloadActive(requestId, deadline)
                                val n = input.read(buffer)
                                if (n < 0) break
                                if (n == 0) continue
                                val next = copied + n
                                if (next > QWEN3_BYTES || next > allowed || freeStorage() < (QWEN3_BYTES - next).coerceAtLeast(0L) + STORAGE_RESERVE) {
                                    throw IllegalArgumentException("Qwen3 GGUF size/storage limit exceeded")
                                }
                                digest.update(buffer, 0, n)
                                output.write(buffer, 0, n)
                                copied = next
                            }
                            if (copied != QWEN3_BYTES) throw IOException("Qwen3 download length mismatch")
                            val actualHash = hex(digest.digest())
                            if (!actualHash.equals(QWEN3_SHA256, ignoreCase = true)) throw IOException("Qwen3 download checksum mismatch")
                            output.fd.sync()
                        }
                    }
                    break
                }
            } finally {
                connection?.let {
                    try { it.disconnect() } catch (_: Exception) {}
                    activeDownloads.remove(requestId, it)
                }
            }
            if (partial.length() != QWEN3_BYTES || !partial.renameTo(target)) throw IllegalStateException("Atomic Qwen3 GGUF rename failed")
            val meta = JSONObject().put("name", "Qwen3 0.6B Q8_0").put("bytes", QWEN3_BYTES)
                .put("sha256", QWEN3_SHA256).put("preset", QWEN3_PRESET_ID).put("repository", QWEN3_REPOSITORY)
                .put("revision", QWEN3_REVISION).put("filename", QWEN3_FILENAME).put("license", "Apache-2.0")
            FileOutputStream(metaPart).use { output -> output.write(meta.toString().toByteArray(Charsets.UTF_8)); output.fd.sync() }
            if (!metaPart.renameTo(metadataFile(id))) throw IllegalStateException("Qwen3 metadata commit failed")
            downloadedModelId = id
            return state(settled = true)
        } catch (e: Exception) {
            partial.delete(); target.delete(); metaPart.delete(); metadataFile(id).delete()
            throw e
        }
    }

    private fun findExistingQwen3(): String? = root.listFiles()?.filter { it.extension.lowercase() == "gguf" && it.isFile }
        ?.sortedBy { it.name }?.firstOrNull { file ->
            val id = file.name.removeSuffix(".gguf")
            val meta = metadata(id)
            file.length() == QWEN3_BYTES && meta.optString("preset") == QWEN3_PRESET_ID &&
                meta.optString("sha256").equals(QWEN3_SHA256, ignoreCase = true) &&
                sha256File(file).equals(QWEN3_SHA256, ignoreCase = true)
        }?.name?.removeSuffix(".gguf")

    /** Metadata is not an integrity proof: the file can be damaged after the verified download. */
    private fun sha256File(file: File): String = try {
        val digest = MessageDigest.getInstance("SHA-256")
        FileInputStream(file).use { input ->
            val buffer = ByteArray(1024 * 1024)
            while (true) {
                val n = input.read(buffer)
                if (n < 0) break
                if (n > 0) digest.update(buffer, 0, n)
            }
        }
        hex(digest.digest())
    } catch (_: Exception) { "" }

    private fun ensureDownloadActive(requestId: String, deadline: Long) {
        if (cancelled.contains(requestId) || stopped.get()) throw InterruptedException("Qwen3 download cancelled")
        if (System.nanoTime() >= deadline) throw IOException("Qwen3 download timed out")
    }

    private fun requireTrustedDownloadUrl(url: URL) {
        val host = url.host.lowercase(Locale.US)
        if (url.protocol.lowercase(Locale.US) != "https" || url.userInfo != null || (url.port != -1 && url.port != 443) ||
            !(host == "huggingface.co" || host.endsWith(".hf.co"))) {
            throw IOException("Qwen3 download host rejected")
        }
    }

    private fun hex(bytes: ByteArray): String = bytes.joinToString("") { "%02x".format(Locale.US, it.toInt() and 0xff) }
    private fun maxModelBytes(initialFree: Long): Long {
        val mem = ActivityManager.MemoryInfo().also { (context.getSystemService(Context.ACTIVITY_SERVICE) as? ActivityManager)?.getMemoryInfo(it) }
        return minOf((initialFree - STORAGE_RESERVE).coerceAtLeast(0), (mem.totalMem * 55 / 100).coerceAtLeast(512L * 1024 * 1024))
    }
    private fun freeStorage(): Long = try { StatFs(root.absolutePath).availableBytes } catch (_: Exception) { 0L }
    private fun displayName(uri: Uri): String? = try {
        if (uri.scheme == "content") context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c: Cursor -> if (c.moveToFirst()) c.getString(0) else null } else uri.lastPathSegment
    } catch (_: Exception) { uri.lastPathSegment }
    private fun isMultiPartGgufName(name: String): Boolean {
        if (SPLIT_PART_NAME.matches(name)) return true
        val total = SPLIT_SHARD_NAME.matchEntire(name)?.groupValues?.getOrNull(1)?.toIntOrNull() ?: return false
        return total > 1
    }
    private fun metadataFile(id: String) = File(root, "$id.json")
    private fun metadata(id: String): JSONObject = try { JSONObject(metadataFile(id).readText()) } catch (_: Exception) { JSONObject().put("name", id) }
    private fun cleanupParts() { root.listFiles()?.filter { it.name.endsWith(".part") }?.forEach { it.delete() } }

    private fun validateGgufHeader(header: ByteArray, length: Int) {
        if (length < 24 || String(header, 0, 4, Charsets.US_ASCII) != "GGUF") throw IllegalArgumentException("GGUF magic missing")
        fun u32(at: Int): Long = (0..3).fold(0L) { acc, i -> acc or ((header[at + i].toLong() and 0xffL) shl (8 * i)) }
        fun u64(at: Int): Long = (0..7).fold(0L) { acc, i -> acc or ((header[at + i].toLong() and 0xffL) shl (8 * i)) }
        val version = u32(4); val tensors = u64(8); val metadata = u64(16)
        if (version !in 1L..3L || tensors <= 0L || metadata > 1_000_000L) throw IllegalArgumentException("Unsupported or corrupt GGUF header")
    }

    private fun accessCurrentChat(req: JSONObject): Boolean {
        val access = req.optJSONObject("access") ?: return true
        return if (access.has("currentChat")) access.opt("currentChat") as? Boolean ?: false else true
    }

    private fun JSONObject.intBound(key: String, default: Int?, min: Int, max: Int): Int? {
        if (!has(key)) return default
        val v = opt(key)
        if (v !is Number || v.toDouble().isNaN() || v.toDouble().isInfinite() || v.toDouble() != v.toLong().toDouble()) return null
        val n = v.toLong(); return if (n in min.toLong()..max.toLong()) n.toInt() else null
    }
    private fun JSONObject.doubleBound(key: String, default: Double?, min: Double, max: Double): Double? {
        if (!has(key)) return default
        val v = opt(key); if (v !is Number) return null
        val n = v.toDouble(); return if (n.isFinite() && n in min..max) n else null
    }

    companion object {
        private const val DOWNLOAD_OP = "download_qwen3_06b"
        private const val QWEN3_PRESET_ID = "qwen3-0.6b-q8_0"
        private const val QWEN3_REPOSITORY = "Qwen/Qwen3-0.6B-GGUF"
        private const val QWEN3_REVISION = "23749fefcc72300e3a2ad315e1317431b06b590a"
        private const val QWEN3_FILENAME = "Qwen3-0.6B-Q8_0.gguf"
        private const val QWEN3_URL = "https://huggingface.co/Qwen/Qwen3-0.6B-GGUF/resolve/23749fefcc72300e3a2ad315e1317431b06b590a/Qwen3-0.6B-Q8_0.gguf"
        private const val QWEN3_BYTES = 639446688L
        private const val QWEN3_SHA256 = "9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031"
        private const val MAX_DOWNLOAD_REDIRECTS = 5
        private const val DOWNLOAD_CONNECT_TIMEOUT_MS = 15_000
        private const val DOWNLOAD_READ_TIMEOUT_MS = 30_000
        private const val DOWNLOAD_MAX_NANOS = 30L * 60L * 1_000_000_000L
        private val MODEL_ID = Regex("m_[a-f0-9]{32}")
        private val SPLIT_PART_NAME = Regex(".*(?:\\.part\\d+|\\.gguf\\.part)\\.gguf$")
        private val SPLIT_SHARD_NAME = Regex(".*-\\d{5}-of-(\\d{5})\\.gguf$")
        private const val MIN_CONTEXT = 512
        private const val MAX_CONTEXT = 4096
        private const val MAX_OUTPUT = 2048
        private const val MAX_TEXT_CHARS = 16000
        private const val STORAGE_RESERVE = 128L * 1024 * 1024
    }
}

object OpenModelsNative {
    @Volatile private var error: String? = null
    private val users = AtomicInteger(0)
    private val lifecycle = Any()
    private var libraryLoaded = false
    private var initialized = false
    fun acquire() { users.incrementAndGet() }
    fun unavailable(): String? = error
    fun init(): String = synchronized(lifecycle) {
        if (!libraryLoaded && error == null) try { System.loadLibrary("adarsh_open_models"); libraryLoaded = true } catch (e: Throwable) { error = "Offline runtime unavailable: ${e.javaClass.simpleName}" }
        if (error != null) return@synchronized JSONObject().put("ok", false).put("error", error).toString()
        try {
            if (!initialized) {
                val result = JSONObject(nativeInit(""))
                if (!result.optBoolean("ok")) {
                    error = "Offline runtime initialization failed"
                    return@synchronized JSONObject().put("ok", false).put("error", error).toString()
                }
                initialized = true
            }
            JSONObject().put("ok", true).toString()
        }
        catch (_: Throwable) { error = "Offline runtime unavailable"; JSONObject().put("ok", false).put("error", error).toString() }
    }
    fun load(requestId: String, modelId: String, path: String, context: Int, threads: Int): String = if (error != null || !libraryLoaded) JSONObject().put("ok", false).put("error", error ?: "Offline runtime initializing").toString() else try { nativeLoad(requestId, modelId, path, context, threads) } catch (_: Throwable) { JSONObject().put("ok", false).put("error", "Offline runtime unavailable").toString() }
    fun generate(requestId: String, modelId: String, request: String, sink: OpenModels.DeltaSink): String = if (error != null || !libraryLoaded) JSONObject().put("ok", false).put("error", error ?: "Offline runtime initializing").toString() else try { nativeGenerate(requestId, modelId, request, sink) } catch (_: Throwable) { JSONObject().put("ok", false).put("error", "Offline runtime unavailable").toString() }
    fun cancel(requestId: String, modelId: String) { if (error == null && libraryLoaded) try { nativeCancel(requestId, modelId) } catch (_: Throwable) {} }
    fun unload() { if (error == null && libraryLoaded) try { nativeUnload() } catch (_: Throwable) {} }
    fun release() = synchronized(lifecycle) {
        if (users.decrementAndGet() <= 0) { users.set(0); if (initialized && error == null && libraryLoaded) try { nativeShutdown() } catch (_: Throwable) {}; initialized = false }
    }
    fun releaseAsyncFallback() { Thread { release() }.start() }
    @JvmStatic private external fun nativeInit(root: String): String
    @JvmStatic private external fun nativeLoad(requestId: String, modelId: String, path: String, context: Int, threads: Int): String
    @JvmStatic private external fun nativeGenerate(requestId: String, modelId: String, request: String, sink: OpenModels.DeltaSink): String
    @JvmStatic private external fun nativeCancel(requestId: String, modelId: String): Boolean
    @JvmStatic private external fun nativeUnload(): String?
    @JvmStatic private external fun nativeShutdown()
}
