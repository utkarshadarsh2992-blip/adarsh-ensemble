"""Website Builder preview/export: source-level contract of the Kotlin side.

These tests read the Kotlin/Manifest source. They prove the security settings are PRESENT and the dangerous ones ABSENT;
they cannot prove runtime behaviour (that needs an Android build + a device, which this environment does not have)."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KT = ROOT / "android/app/src/main/java/app/adarsh/ensemble"


def kt(name, comments=False):
    text = (KT / name).read_text(encoding="utf-8")
    if comments:
        return text
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)                       # block / KDoc comments
    return "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("//"))  # whole-line comments only


def test_preview_is_a_separate_activity_with_its_own_webview_and_no_bridge():
    a = kt("SitePreviewActivity.kt")
    assert "class SitePreviewActivity : AppCompatActivity()" in a
    assert "addJavascriptInterface" not in a and "AdarshNative" not in a
    assert "web = WebView(this)" in a


def test_preview_webview_settings_are_locked_down():
    a = kt("SitePreviewActivity.kt")
    for needle in ("domStorageEnabled = false", "allowFileAccess = false", "allowContentAccess = false",
                   "MIXED_CONTENT_NEVER_ALLOW", "blockNetworkLoads = true", "setGeolocationEnabled(false)",
                   "javaScriptCanOpenWindowsAutomatically = false", "setSupportMultipleWindows(false)",
                   "allowFileAccessFromFileURLs = false", "allowUniversalAccessFromFileURLs = false", "LOAD_NO_CACHE",
                   "setAcceptThirdPartyCookies(web, false)"):
        assert needle in a, needle
    assert "setDownloadListener" not in a and "onShowFileChooser" not in a and "loadUrl(\"file:" not in a


def test_preview_viewports_change_only_the_isolated_document_not_exported_source():
    a = kt("SitePreviewActivity.kt")
    assert 'listOf(0 to "Mobile", 768 to "Tablet", 1280 to "Desktop")' in a
    assert "useWideViewPort = true" in a and "loadWithOverviewMode = true" in a
    assert "uri.scheme == \"https\" && uri.host == SitePreviewPolicy.HOST" in a
    assert '"width=device-width, initial-scale=1"' in a
    assert "document.querySelectorAll('meta[name=\"viewport\"]')" in a
    assert "web.evaluateJavascript" in a
    assert "writeText" not in a and "writeBytes" not in a
    assert "addJavascriptInterface" not in a and "allowFileAccess = true" not in a


def test_preview_serves_only_through_the_policy_and_blocks_everything_else():
    a = kt("SitePreviewActivity.kt")
    assert "shouldInterceptRequest" in a and "SitePreviewPolicy.resolve(root" in a
    assert 'reply(403, "text/plain"' in a                       # any foreign host / method
    assert "request.method != \"GET\"" in a and "url.host != SitePreviewPolicy.HOST" in a
    assert "SitePreviewPolicy.CSP" in a and "X-Content-Type-Options" in a
    # external links: only after a user gesture AND a confirmation dialog; every other scheme is blocked
    assert "request.hasGesture()" in a and "askExternal" in a and "Open link in your browser?" in a
    assert "Nav.BLOCK -> {}" in a and "return true" in a


def test_policy_csp_has_no_network_and_no_frames():
    p = kt("SitePreviewPolicy.kt")
    csp = re.search(r'const val CSP = (.+?)\n\n', p, re.S).group(1)
    csp = "".join(re.findall(r'"([^"]*)"', csp))
    for d in ("default-src 'none'", "connect-src 'none'", "frame-src 'none'", "object-src 'none'", "form-action 'none'", "base-uri 'self'"):
        assert d in csp, d
    assert "http:" not in csp and "https:" not in csp and "*" not in csp
    assert 'HOST = "site-preview.invalid"' in p


def test_policy_rejects_traversal_symlinks_and_unlisted_types():
    p = kt("SitePreviewPolicy.kt")
    for needle in ('p.contains("..")', "p.contains('\\\\')", 'p.contains("%")', "isSymbolicLink", "real.path.startsWith(rootReal.path + File.separator)",
                   "MAX_FILE_BYTES", "mimeFor(p) ?: return null"):
        assert needle in p, needle
    # same allow-list as the Python engine
    import site_builder
    kotlin_types = set(re.findall(r'"(\w+)" to "', p))
    assert kotlin_types == {e.lstrip(".") for e in site_builder.ALLOWED_EXTENSIONS}
    assert f"MAX_FILE_BYTES = {site_builder.MAX_FILE_BYTES:_}L" in p
    assert "^[a-z0-9][a-z0-9-]{2,39}$" in p and site_builder._ID_RE.pattern == "^[a-z0-9][a-z0-9-]{2,39}$"


def test_activity_is_registered_not_exported():
    m = (ROOT / "android/app/src/main/AndroidManifest.xml").read_text(encoding="utf-8")
    block = re.search(r'<activity\s+android:name="\.SitePreviewActivity".*?/>', m, re.S).group(0)
    assert 'android:exported="false"' in block and "intent-filter" not in block


def test_bridge_methods_are_guarded_by_page_trust():
    b = kt("AdarshBridge.kt")
    assert "fun sitePreview(projectId: String, version: Int): String = if (ok()) MainActivity.sitePreview(projectId, version) else denied" in b
    assert "fun saveZip(name: String, base64: String): String = if (ok()) MainActivity.saveZip(name, base64) else denied" in b


def test_main_activity_validates_before_opening_and_saveZip_checks_zip_magic():
    a = kt("MainActivity.kt")
    assert "SitePreviewPolicy.versionDir(File(a.filesDir, \"engine\"), projectId, version)" in a
    assert 'File(dir, "index.html").isFile' in a
    z = a[a.index("fun saveZip"):a.index("fun sitePreview")]
    assert "'P'.code.toByte()" in z and "'K'.code.toByte()" in z and "application/zip" in z and "Download/Adarsh" in z
    assert "2_000_000" in z   # size cap before decoding
    # the PDF path is untouched
    assert "fun savePdf(name: String, base64: String)" in a


def test_main_webview_still_blocks_frames_and_has_no_builder_iframe():
    html = (ROOT / "ui/src/index.html").read_text(encoding="utf-8")
    assert "frame-src 'none'" in html
    assert "<iframe" not in (ROOT / "ui/src/js/04-site.js").read_text(encoding="utf-8").lower()


def test_preview_documentation_matches_javascript_and_cookie_behavior():
    docs = (ROOT / "docs/WEBSITE_BUILDER.md").read_text(encoding="utf-8").lower()
    activity = kt("SitePreviewActivity.kt", comments=True).lower()
    assert "client-side javascript runs" in docs
    assert "third-party cookies are disabled" in docs
    assert "first-party cookie policy is unchanged" in docs
    assert "no cookies" not in activity


def test_built_page_contains_the_builder():
    dist = (ROOT / "ui/dist/adarsh.html").read_text(encoding="utf-8")
    assert "const Site = (() =>" in dist and 'id="v-site"' in dist
