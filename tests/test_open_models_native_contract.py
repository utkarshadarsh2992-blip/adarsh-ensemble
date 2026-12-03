from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
CPP = ROOT / "android/app/src/main/cpp/open_models_jni.cpp"
CMAKE = ROOT / "android/app/src/main/cpp/CMakeLists.txt"
KOTLIN = ROOT / "android/app/src/main/java/app/adarsh/ensemble/OpenModels.kt"
BRIDGE = ROOT / "android/app/src/main/java/app/adarsh/ensemble/AdarshBridge.kt"
GRADLE = ROOT / "android/app/build.gradle.kts"


def test_pinned_portable_llama_build_and_no_runtime_network_features():
    cmake = CMAKE.read_text()
    assert "v1.1.0.tar.gz" in cmake
    assert "171527522610996f5f0acf12334e185156ca8f44" in cmake
    assert "URL_HASH SHA256=370603b8d973f4c02cd68ff2b815859c0f71878a57075cf2758015ceb7fc7990" in cmake
    for flag in ("GGML_NATIVE OFF", "GGML_OPENMP OFF", "GGML_LLAMAFILE OFF", "LLAMA_OPENSSL OFF", "LLAMA_CURL OFF"):
        assert flag in cmake
    assert "GGML_CPU_ALL_VARIANTS OFF" in cmake
    assert "GGML_CPU_ALL_VARIANTS ON" not in cmake
    assert "${llama_cpp_SOURCE_DIR}/vendor" in cmake
    cpp = CPP.read_text()
    assert "llama_model_load_from_file" in cpp and "llama_decode" in cpp
    assert "llama_chat_apply_template" in cpp and "llama_sampler_init_dist" in cpp
    assert "http" not in cpp.lower() and "curl" not in cpp.lower()


def test_offline_route_happens_before_engine_and_native_cancel_is_wired():
    bridge = BRIDGE.read_text()
    assert "MainActivity.openModelsChat(id, requestJson); return" in bridge
    assert "MainActivity.openModelsCancel(id); Engine.cancel(id)" in bridge
    assert "fun openModels(id: String, json: String)" in bridge
    cpp = CPP.read_text()
    assert "llama_set_abort_callback" in cpp
    assert "Java_app_adarsh_ensemble_OpenModelsNative_nativeCancel" in cpp
    assert "register_request" in cpp and "request_id" in cpp and "model_id" in cpp
    assert "cancelled" in cpp


def test_generation_contract_resets_kv_and_prefills_in_bounded_batches():
    cpp = CPP.read_text()
    assert "llama_memory_clear(llama_get_memory(g_ctx), true)" in cpp
    assert "batch.value.n_tokens = n" in cpp
    assert "std::min<size_t>(batch_capacity, prompt.size() - offset)" in cpp
    assert "llama_batch_init(capacity, 0, 1)" in cpp
    assert "struct AbortGuard" in cpp and "struct SamplerGuard" in cpp and "struct BatchGuard" in cpp
    assert "cp.n_ubatch = std::min<uint32_t>(cp.n_batch, 128)" in cpp
    assert "Token decode failed" in cpp and '"incomplete", hit_limit' in cpp
    kotlin = KOTLIN.read_text()
    assert "loadContext != contextSize" in kotlin
    assert "busy = true" in kotlin and "activeRequests" in kotlin
    load_code = kotlin.split("private fun load(requestId:", 1)[1].split("private fun unload()", 1)[0]
    assert load_code.index("OpenModelsNative.unload()") < load_code.index("val memory = ActivityManager.MemoryInfo()")
    assert "if (maxTokens > contextSize)" in kotlin


def test_jni_unicode_and_history_are_not_modified_utf8_or_content_only():
    cpp = CPP.read_text()
    assert "GetStringChars" in cpp and "NewString(" in cpp
    assert "GetStringUTFChars" not in cpp and "NewStringUTF" not in cpp
    assert 'get_string(item, "text", text)' in cpp
    assert 'get_string(item, "content", text)' in cpp
    assert 'request["access"]["currentChat"]' in cpp
    assert "SYSTEM_PROMPT" in cpp and "created by Utkarsh" in cpp


def test_import_is_document_picker_atomic_single_file_and_opaque_id():
    kotlin = KOTLIN.read_text()
    assert "Intent.ACTION_OPEN_DOCUMENT" in kotlin
    assert 'setType("*/*")' in kotlin
    assert "GGUF" in kotlin and "GGUF magic missing" in kotlin
    assert "SPLIT_SHARD_NAME" in kotlin and "-\\\\d{5}-of-(\\\\d{5})" in kotlin
    assert "private fun isMultiPartGgufName(name: String)" in kotlin
    assert "return total > 1" in kotlin
    assert "if (isMultiPartGgufName(lower))" in kotlin
    assert "if (!lower.endsWith(\".gguf\")" not in kotlin
    assert ".gguf.part" in kotlin and "renameTo(target)" in kotlin
    assert '"m_" + UUID.randomUUID().toString().replace("-", "")' in kotlin
    assert 'put("loaded", loadedId)' in kotlin
    assert 'put("importing", if (settled) false else importingId != null)' in kotlin
    assert "val allowed = maxModelBytes(initialFree)" in kotlin
    assert "claimed > 0 && copied != claimed" in kotlin
    assert "metaPart" in kotlin and "target.delete()" in kotlin


def test_single_shard_gguf_name_is_not_mistaken_for_a_split_model():
    kotlin = KOTLIN.read_text()
    shard_expr = re.search(r'private val SPLIT_SHARD_NAME = Regex\("([^"]+)"\)', kotlin).group(1)
    part_expr = re.search(r'private val SPLIT_PART_NAME = Regex\("([^"]+)"\)', kotlin).group(1)
    shard_name = re.compile(shard_expr.replace("\\\\", "\\"))
    part_name = re.compile(part_expr.replace("\\\\", "\\"))

    def multipart(name):
        if part_name.fullmatch(name):
            return True
        match = shard_name.fullmatch(name)
        return bool(match and int(match.group(1)) > 1)

    assert not multipart("qwen-finetune-00001-of-00001.gguf")
    assert multipart("qwen-finetune-00001-of-00002.gguf")
    assert multipart("qwen-finetune.part1.gguf")


def test_strict_bounds_and_async_lifecycle_cleanup():
    kotlin = KOTLIN.read_text()
    assert "MIN_CONTEXT = 512" in kotlin and "MAX_CONTEXT = 4096" in kotlin
    assert "MAX_OUTPUT = 2048" in kotlin and "0.0, 2.0" in kotlin
    assert "worker.execute { OpenModelsNative.init() }" in kotlin
    assert "worker.execute {" in kotlin and "OpenModelsNative.release()" in kotlin
    assert "OpenModelsNative.cancel(it, activeModels[it].orEmpty())" in kotlin
    assert "loadContext = 0" in kotlin


def test_android_build_keeps_requested_abis_and_pinned_toolchain():
    gradle = GRADLE.read_text()
    assert 'ndkVersion = "27.2.12479018"' in gradle
    assert 'version = "3.22.1"' in gradle
    assert 'listOf("arm64-v8a", "x86_64")' in gradle


def test_qwen3_uses_non_thinking_prefill_and_does_not_reject_partial_unicode_tokens():
    cpp = CPP.read_text()
    assert '"general.architecture"' in cpp and '== "qwen3"' in cpp
    assert 'formatted += "<think>\\n\\n</think>\\n\\n"' in cpp
    assert 'llama_sampler_init_top_k(qwen3 ? 20 : 40)' in cpp
    assert 'on_delta && valid_utf8(answer)' in cpp
    assert 'if (hit_limit && !valid_utf8(answer))' in cpp
    assert 'llama_sampler_accept(sampler.value, token)' not in cpp  # sample() accepts in the pinned API


def test_qwen_download_is_fixed_opt_in_verified_and_management_completion_is_settled():
    kotlin = KOTLIN.read_text()
    assert 'DOWNLOAD_OP = "download_qwen3_06b"' in kotlin
    assert 'QWEN3_REVISION = "23749fefcc72300e3a2ad315e1317431b06b590a"' in kotlin
    assert 'QWEN3_BYTES = 639446688L' in kotlin
    assert '9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031' in kotlin
    assert 'MessageDigest.getInstance("SHA-256")' in kotlin
    assert 'copied != QWEN3_BYTES' in kotlin and 'Qwen3 download checksum mismatch' in kotlin
    assert 'instanceFollowRedirects = false' in kotlin and 'requireTrustedDownloadUrl(candidate)' in kotlin
    assert 'host == "huggingface.co" || host.endsWith(".hf.co")' in kotlin
    assert 'url.protocol.lowercase(Locale.US) != "https"' in kotlin
    assert 'MAX_DOWNLOAD_REDIRECTS = 5' in kotlin
    assert 'DOWNLOAD_MAX_NANOS = 30L * 60L * 1_000_000_000L' in kotlin
    assert 'put("busy", if (settled) false else busy)' in kotlin
    assert 'put("downloaded_model", it)' in kotlin
    existing = kotlin.split("private fun findExistingQwen3(): String?", 1)[1].split("private fun ensureDownloadActive", 1)[0]
    assert "sha256File(file)" in existing
