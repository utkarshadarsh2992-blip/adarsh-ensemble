package app.adarsh.ensemble

import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.net.Uri
import android.os.Bundle
import android.view.Gravity
import android.view.ViewGroup
import android.webkit.CookieManager
import android.webkit.RenderProcessGoneDetail
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.FrameLayout
import android.widget.HorizontalScrollView
import android.widget.LinearLayout
import android.widget.TextView
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import java.io.ByteArrayInputStream
import java.io.File

/**
 * Website Builder preview. Deliberately a SEPARATE screen with its OWN WebView:
 *  - no addJavascriptInterface, so generated JavaScript can never reach AdarshNative (the main WebView's bridge is
 *    visible to every frame of THAT WebView, which is why the preview is not an iframe inside it);
 *  - serves one project version from app-private storage through shouldInterceptRequest on a non-resolving host;
 *  - network blocked three ways (blockNetworkLoads, every foreign request answered 403, CSP connect-src 'none');
 *  - no file/content access or DOM storage; third-party cookies are disabled (first-party policy is unchanged);
 *    no popups, downloads, or permissions.
 * Not exported: only the app itself can start it (AdarshBridge.sitePreview, which checks pageTrusted()).
 */
class SitePreviewActivity : AppCompatActivity() {
    private lateinit var web: WebView
    private lateinit var root: File
    private var viewportWidth = 0
    private val viewportButtons = mutableMapOf<Int, Button>()

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val id = intent.getStringExtra(EXTRA_ID)
        val version = intent.getIntExtra(EXTRA_VERSION, 0)
        val dir = SitePreviewPolicy.versionDir(File(filesDir, "engine"), id ?: "", version)
        if (dir == null || !dir.isDirectory) { finish(); return }
        root = dir

        val bar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(24, 8, 24, 8)
            setBackgroundColor(Color.parseColor("#17161A"))
        }
        val title = TextView(this).apply {
            text = "Website preview"
            setTextColor(Color.WHITE)
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
        }
        val close = Button(this).apply {
            text = "Close"
            contentDescription = "Close preview and return to the website builder"
            setOnClickListener { finish() }
        }
        bar.addView(title); bar.addView(close)

        val viewportBar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(16, 0, 16, 4)
            setBackgroundColor(Color.parseColor("#17161A"))
        }
        for ((width, label) in listOf(0 to "Mobile", 768 to "Tablet", 1280 to "Desktop")) {
            val button = Button(this).apply {
                text = label
                contentDescription = "$label website viewport"
                setOnClickListener { viewportWidth = width; applyViewport() }
            }
            viewportButtons[width] = button
            viewportBar.addView(button)
        }

        web = WebView(this)
        with(web.settings) {
            javaScriptEnabled = true             // sites need it; it runs with no bridge and no network
            domStorageEnabled = false
            databaseEnabled = false
            allowFileAccess = false
            allowContentAccess = false
            @Suppress("DEPRECATION") allowFileAccessFromFileURLs = false
            @Suppress("DEPRECATION") allowUniversalAccessFromFileURLs = false
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
            blockNetworkLoads = true
            setGeolocationEnabled(false)
            javaScriptCanOpenWindowsAutomatically = false
            setSupportMultipleWindows(false)
            cacheMode = WebSettings.LOAD_NO_CACHE
            safeBrowsingEnabled = true
            builtInZoomControls = false
            useWideViewPort = true
            loadWithOverviewMode = true
        }
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, false)
        web.webChromeClient = WebChromeClient()   // default: denies permission prompts, geolocation, new windows
        web.contentDescription = "Website preview"
        web.webViewClient = object : WebViewClient() {
            override fun onPageFinished(view: WebView, url: String) {
                val uri = Uri.parse(url)
                if (uri.scheme == "https" && uri.host == SitePreviewPolicy.HOST) applyViewport()
            }

            override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse? {
                val url = request.url
                if (request.method != "GET" || url.host != SitePreviewPolicy.HOST || url.scheme != "https") {
                    return reply(403, "text/plain", "Blocked: the preview has no network access.")
                }
                val file = SitePreviewPolicy.resolve(root, url.encodedPath ?: "/")
                    ?: return reply(404, "text/plain", "Not found")
                val mime = SitePreviewPolicy.mimeFor(file.name) ?: return reply(404, "text/plain", "Not found")
                return try { reply(200, mime, file.readBytes()) } catch (_: Exception) { reply(404, "text/plain", "Not found") }
            }

            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                when (SitePreviewPolicy.navigation(request.url.scheme, request.url.host)) {
                    SitePreviewPolicy.Nav.STAY -> return false
                    SitePreviewPolicy.Nav.ASK_EXTERNAL -> if (request.hasGesture()) askExternal(request.url)
                    SitePreviewPolicy.Nav.BLOCK -> {}
                }
                return true     // nothing else ever loads in the preview
            }

            override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean { finish(); return true }
        }

        setContentView(LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            addView(bar, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
            addView(HorizontalScrollView(this@SitePreviewActivity).apply {
                isHorizontalScrollBarEnabled = false
                addView(viewportBar)
            }, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
            addView(FrameLayout(this@SitePreviewActivity).apply { addView(web) },
                LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))
        })
        web.loadUrl("https://${SitePreviewPolicy.HOST}/index.html")
    }

    /** Preview-only viewport emulation: never modifies exported files or introduces a native bridge. */
    private fun applyViewport() {
        if (!::web.isInitialized) return
        viewportButtons.forEach { (width, button) ->
            button.isSelected = width == viewportWidth
            button.setTextColor(if (button.isSelected) Color.parseColor("#66CFFF") else Color.WHITE)
        }
        val content = if (viewportWidth == 0) "width=device-width, initial-scale=1" else "width=$viewportWidth"
        web.setInitialScale(0)
        web.evaluateJavascript("""
            (() => {
              if (!document.head) return;
              const nodes = Array.from(document.querySelectorAll('meta[name="viewport"]'));
              const meta = nodes.shift() || document.createElement('meta');
              nodes.forEach(node => node.remove());
              meta.name = 'viewport';
              meta.content = '$content';
              if (!meta.parentNode) document.head.appendChild(meta);
            })();
        """.trimIndent(), null)
    }

    /** External links open outside the preview only after the user confirms. */
    private fun askExternal(uri: Uri) {
        AlertDialog.Builder(this)
            .setTitle("Open link in your browser?")
            .setMessage(uri.toString().take(200))
            .setPositiveButton("Open") { _, _ -> try { startActivity(Intent(Intent.ACTION_VIEW, uri)) } catch (_: Exception) {} }
            .setNegativeButton("Stay in preview", null)
            .show()
    }

    private fun reply(status: Int, mime: String, text: String) = reply(status, mime, text.toByteArray())
    private fun reply(status: Int, mime: String, body: ByteArray): WebResourceResponse {
        val r = WebResourceResponse(mime.substringBefore(';'), "utf-8", status, if (status == 200) "OK" else "Blocked", mapOf(
            "Content-Security-Policy" to SitePreviewPolicy.CSP,
            "X-Content-Type-Options" to "nosniff",
            "Referrer-Policy" to "no-referrer",
            "Cache-Control" to "no-store"
        ), ByteArrayInputStream(body))
        return r
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (::web.isInitialized && web.canGoBack()) web.goBack() else super.onBackPressed()
    }

    override fun onDestroy() {
        if (::web.isInitialized) { (web.parent as? ViewGroup)?.removeView(web); web.destroy() }
        super.onDestroy()
    }

    companion object {
        const val EXTRA_ID = "site_id"
        const val EXTRA_VERSION = "site_version"
        fun intent(context: Context, id: String, version: Int) =
            Intent(context, SitePreviewActivity::class.java).putExtra(EXTRA_ID, id).putExtra(EXTRA_VERSION, version)
    }
}
