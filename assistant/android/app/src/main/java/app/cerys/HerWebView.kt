package app.cerys

import android.annotation.SuppressLint
import android.content.Context
import android.view.View
import android.webkit.WebView

/** Her page. While voice chat is on it doesn't hear that the screen went dark or another app came up, so she keeps listening. */
@SuppressLint("ViewConstructor")
class HerWebView(context: Context) : WebView(context) {
    var stayAwake = false
        set(on) {
            field = on
            // Off: the truth again, if the app is in the background. On: awake from there too, when "Talk" on the home screen starts her.
            super.onWindowVisibilityChanged(if (on) View.VISIBLE else windowVisibility)
        }

    override fun onWindowVisibilityChanged(visibility: Int) {
        super.onWindowVisibilityChanged(if (stayAwake) View.VISIBLE else visibility)
    }
}
