package app.adarsh.ensemble

import java.io.File

/**
 * Pure rules for the Website Builder preview (no Android classes, so they are unit-testable on the JVM).
 * Generated sites are untrusted: only files of ONE project version are served, only allow-listed text types,
 * never symlinks, never anything outside the version folder, and every response carries a no-network CSP.
 */
object SitePreviewPolicy {
    const val HOST = "site-preview.invalid"     // never resolves: the preview cannot reach a real server by name
    const val MAX_FILE_BYTES = 200_000L
    private val ID = Regex("^[a-z0-9][a-z0-9-]{2,39}$")
    private val TYPES = mapOf(
        "html" to "text/html", "htm" to "text/html", "css" to "text/css", "js" to "text/javascript",
        "json" to "application/json", "svg" to "image/svg+xml", "txt" to "text/plain", "md" to "text/plain",
        "webmanifest" to "application/manifest+json"
    )
    /** No network of any kind (connect-src/frame-src none), no forms, no plugins; inline script/style are allowed so
     *  ordinary generated pages work, but only from this origin. */
    const val CSP = "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; " +
        "img-src 'self' data:; font-src 'self' data:; media-src 'self' data:; connect-src 'none'; frame-src 'none'; " +
        "object-src 'none'; form-action 'none'; base-uri 'self'"

    fun validId(id: String?): Boolean = id != null && ID.matches(id)
    fun validVersion(v: Int): Boolean = v in 1..9999

    /** <engine>/sites/<id>/versions/v0001 */
    fun versionDir(engineDir: File, id: String, version: Int): File? =
        if (validId(id) && validVersion(version)) File(engineDir, "sites/$id/versions/v%04d".format(version)) else null

    fun mimeFor(name: String): String? = TYPES[name.substringAfterLast('.', "").lowercase()]

    /** Map a request path to a servable file inside [root], or null (=> 404). */
    fun resolve(root: File, urlPath: String): File? {
        var p = urlPath.substringBefore('?').substringBefore('#')
        if (p.startsWith("/")) p = p.substring(1)
        if (p.isEmpty()) p = "index.html"
        if (p.contains("..") || p.contains('\\') || p.contains('\u0000') || p.contains("%")) return null
        val mime = mimeFor(p) ?: return null
        val rootReal = try { root.canonicalFile } catch (_: Exception) { return null }
        val f = File(rootReal, p)
        return try {
            val real = f.canonicalFile
            val inside = real.path.startsWith(rootReal.path + File.separator)
            val symlink = java.nio.file.Files.isSymbolicLink(f.toPath()) || real != f.absoluteFile.normalize()
            if (inside && !symlink && real.isFile && real.length() <= MAX_FILE_BYTES && mime.isNotEmpty()) real else null
        } catch (_: Exception) { null }
    }

    /** Only same-host navigation stays in the preview; http(s) elsewhere may be OFFERED to the user; all else is blocked. */
    fun navigation(scheme: String?, host: String?): Nav = when {
        host == HOST && scheme == "https" -> Nav.STAY
        (scheme == "https" || scheme == "http") && !host.isNullOrBlank() -> Nav.ASK_EXTERNAL
        else -> Nav.BLOCK
    }
    enum class Nav { STAY, ASK_EXTERNAL, BLOCK }
}
