package app.adarsh.ensemble

import android.app.AlertDialog
import android.net.Uri
import android.text.InputType
import android.view.WindowManager
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.VideoView
import org.json.JSONObject
import java.io.File

/** Only native user gestures can grant a fresh exact-packet publishing decision. */
object SocialAccountUi {
    private fun result(id: String, value: String) = MainActivity.deliver(id, value, null)
    private fun failure(id: String, message: String) = result(id, JSONObject().put("ok", false).put("error", message).toString())

    fun connect(id: String, platform: String) {
        if (platform !in SocialAccountStore.PLATFORMS) { failure(id, "Unsupported account."); return }
        val activity = MainActivity.current ?: run { failure(id, "Open the Android app first."); return }
        activity.runOnUiThread {
            if (!MainActivity.pageTrusted()) { failure(id, "Untrusted page."); return@runOnUiThread }
            val field = EditText(activity).apply {
                inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
                hint = "Authorized OAuth access token"
                setSingleLine(true)
                importantForAutofill = android.view.View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS
            }
            val intro = TextView(activity).apply {
                text = if (platform == "instagram") "Use an Instagram professional account token from your registered Meta app. Required: instagram_business_basic; content publishing also needs instagram_business_content_publish. This is token connection, not an automatic OAuth login."
                    else "Use a token from your registered Google OAuth app with YouTube Data API enabled. Account reads need youtube.readonly; uploads need youtube.upload. This is token connection, not an automatic Google login. Expired tokens must be reconnected."
            }
            val body = LinearLayout(activity).apply { orientation = LinearLayout.VERTICAL; setPadding(32, 16, 32, 16); addView(intro); addView(field) }
            val dialog = AlertDialog.Builder(activity).setTitle("Connect ${platform.replaceFirstChar { it.uppercase() }}")
                .setView(body).setNegativeButton("Cancel") { _, _ -> failure(id, "Connection cancelled.") }
                .setPositiveButton("Verify & connect") { _, _ ->
                    val token = field.text.toString()
                    field.setText("")
                    Engine.socialConnect(platform, token) { value, _ -> result(id, value ?: "{\"ok\":false}") }
                }.setOnCancelListener { failure(id, "Connection cancelled.") }.create()
            dialog.show()
            dialog.window?.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        }
    }

    fun review(id: String, actionId: String) {
        if (!Regex("action_[0-9a-f]{32}").matches(actionId)) { failure(id, "Invalid draft."); return }
        Engine.socialCall(JSONObject().put("op", "review").put("action_id", actionId).toString()) { raw, _ ->
            val record = try { JSONObject(raw ?: "{}") } catch (_: Throwable) { JSONObject() }
            val activity = MainActivity.current ?: run { failure(id, "Open the app to review this packet."); return@socialCall }
            activity.runOnUiThread {
                if (!MainActivity.pageTrusted()) { failure(id, "Untrusted page."); return@runOnUiThread }
                if (!record.optBoolean("ok") || record.optString("status") != "AWAITING_USER_APPROVAL") {
                    AlertDialog.Builder(activity).setTitle("Publishing blocked").setMessage(record.optString("packet", record.optString("error", "Complete current KQE checks and account verification first.")))
                        .setPositiveButton("Close") { _, _ -> result(id, record.toString()) }.setOnCancelListener { result(id, record.toString()) }.show()
                    return@runOnUiThread
                }
                val summary = record.optJSONObject("summary") ?: run { failure(id, "Exact draft summary missing."); return@runOnUiThread }
                val packetHash = record.optString("packet_sha256")
                val digest = summary.optString("digest")
                if (!Regex("[0-9a-f]{64}").matches(packetHash) || !Regex("[0-9a-f]{64}").matches(digest)) {
                    failure(id, "Exact packet identity missing."); return@runOnUiThread
                }
                val root = activity.filesDir.resolve("engine/content_agents").canonicalFile
                val video = File(record.optString("final_video")).canonicalFile
                if (!video.isFile || !video.toPath().startsWith(root.toPath())) { failure(id, "Checked video preview is unavailable."); return@runOnUiThread }
                val body = LinearLayout(activity).apply { orientation = LinearLayout.VERTICAL; setPadding(24, 12, 24, 12) }
                val player = VideoView(activity).apply {
                    setVideoURI(Uri.fromFile(video))
                    setOnPreparedListener { start() }
                }
                body.addView(player, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 420))
                val detail = TextView(activity).apply {
                    text = "Exact action:\n${summary.toString(2)}\n\nCurrent KQE packet:\n${record.optString("packet")}\n\nApprove & publish sends this exact video and metadata to this account."
                    setTextIsSelectable(true)
                }
                body.addView(detail)
                val scroll = ScrollView(activity).apply { addView(body) }
                val dialog = AlertDialog.Builder(activity).setTitle("Review exact packet")
                    .setView(scroll).setNegativeButton("Cancel") { _, _ -> failure(id, "Publication cancelled; draft preserved.") }
                    .setPositiveButton("I approve this packet — publish") { _, _ ->
                        player.stopPlayback()
                        // Values came from the current host packet, never from model args or a JS approval boolean.
                        Engine.socialPublish(actionId, digest, packetHash) { value, _ -> result(id, value ?: "{\"ok\":false}") }
                    }.setOnCancelListener { player.stopPlayback(); failure(id, "Publication cancelled; draft preserved.") }.create()
                dialog.setOnDismissListener { player.stopPlayback() }
                dialog.show()
            }
        }
    }
}
