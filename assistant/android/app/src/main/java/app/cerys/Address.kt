package app.cerys

import android.net.Uri

/** Her address: https only (the test build may also use this computer's own localhost), and nothing but scheme, host and port. */
object Address {
    fun clean(typed: String): String? {
        val text = typed.trim().let { if (it.contains("://")) it else "https://$it" }
        val uri = Uri.parse(text)
        val scheme = uri.scheme?.lowercase() ?: return null
        val host = uri.host?.lowercase()?.takeIf { h -> h.isNotEmpty() && h.all { it.isLetterOrDigit() || it in ".-" } } ?: return null
        val safe = scheme == "https" || (BuildConfig.DEBUG && scheme == "http" && host == "localhost")
        if (!safe || uri.userInfo != null) return null
        return "$scheme://$host" + if (uri.port in 1..65535) ":${uri.port}" else ""
    }

    /** Whether a page or a request belongs to her: the same scheme, host and port, never just a name that starts alike. */
    fun same(origin: String, uri: Uri?): Boolean {
        val home = Uri.parse(origin)
        return uri != null && uri.scheme.equals(home.scheme, true) && uri.host.equals(home.host, true) && port(uri) == port(home)
    }

    private fun port(uri: Uri) = if (uri.port > 0) uri.port else if (uri.scheme.equals("https", true)) 443 else 80
}
