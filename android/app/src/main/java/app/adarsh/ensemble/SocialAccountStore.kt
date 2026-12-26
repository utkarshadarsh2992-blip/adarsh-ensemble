package app.adarsh.ensemble

import android.content.Context
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey

/** OAuth access tokens stay native, separate from Controller and Qwen credentials. */
class SocialAccountStore(ctx: Context) {
    private val prefs = EncryptedSharedPreferences.create(
        ctx, "adarsh_social_accounts",
        MasterKey.Builder(ctx).setKeyScheme(MasterKey.KeyScheme.AES256_GCM).build(),
        EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
        EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM
    )

    fun get(platform: String): String? = if (platform in PLATFORMS) {
        prefs.getString(platform, null)?.takeIf { it.isNotBlank() }
    } else null

    fun save(platform: String, raw: String): Boolean {
        if (platform !in PLATFORMS) return false
        val token = raw.trim().removePrefix("Bearer ").removePrefix("bearer ").trim()
        if (token.isBlank() || token.length > 8192 || token.any { it.code < 33 || it.code == 127 }) return false
        return prefs.edit().putString(platform, token).commit()
    }

    fun clear(platform: String): Boolean = platform in PLATFORMS && prefs.edit().remove(platform).commit()

    companion object {
        val PLATFORMS = setOf("youtube", "instagram")
    }
}
