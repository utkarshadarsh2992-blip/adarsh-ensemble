from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(path: str) -> str:
    return (ROOT / path).read_text()


def test_live_initial_connection_covers_every_declared_variant():
    source = read("android/app/src/main/java/app/adarsh/ensemble/AdarshLive.kt")
    assert "private fun allVariants(model: String)" in source
    assert "plans = allVariants(model)" in source
    assert "VARIANTS.flatMap { selectedOnly(it, model) }" in source


def test_natural_tts_stop_propagates_abort_to_native_and_http_adapters():
    voice = read("ui/src/js/05-voice.js")
    bridge = read("ui/src/js/00-android-bridge.js")
    backend = read("ui/src/js/07-backend.js")
    assert "abort: new AbortController()" in voice
    assert "j.abort.abort()" in voice
    assert "Backend.tts({ text, voice: S.settings.voiceName || 'Orus', lang: S.settings.lang }, ms, signal)" in voice
    assert "const quiet = (req, ms, signal)" in bridge
    assert "quiet({ tts: req }, ms, signal)" in bridge
    assert "if (signal && signal.aborted) { abort(); return; }" in bridge
    assert "async tts(req, ms, signal)" in backend
    assert "tts(req, ms, signal)" in backend
