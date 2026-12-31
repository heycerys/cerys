package app.cerys

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.app.AlertDialog
import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.MediaStore
import android.provider.Settings
import android.util.Base64
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.WindowManager
import android.webkit.GeolocationPermissions
import android.webkit.JsResult
import android.webkit.PermissionRequest
import android.webkit.RenderProcessGoneDetail
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.Toast
import android.window.OnBackInvokedDispatcher
import androidx.core.content.FileProvider
import androidx.core.graphics.Insets
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.webkit.JavaScriptReplyProxy
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import org.json.JSONObject
import java.io.File
import java.io.IOException

/**
 * Cerys on Android: her own page, the one the iPhone opens, in a window of its own. Everything the page can't do in a WebView is here, and
 * assets/native.js is the other half. It opens her address and nothing else; other links go to the browser.
 */
class MainActivity : Activity() {
    private lateinit var root: FrameLayout
    private lateinit var door: DoorView
    private var web: HerWebView? = null
    private var origin = ""
    private var insets: Insets = Insets.NONE

    private var asking = mutableMapOf<Int, (Boolean) -> Unit>()       // permissions being asked for
    private var asked = 100
    private var picking: ValueCallback<Array<Uri>>? = null            // the page waits for a photo
    private var camera: Uri? = null
    private var fromWidget = false                                    // that photo was asked for on the home screen, not by the page
    private var saving: Saving? = null                                // the page waits for a file to be saved
    private var voice = false
    private var ready = false                                         // her page runs and can be told things
    private var todo: String? = null                                  // what a widget asked for, until it does
    private var stepBack = false                                      // opened by "Talk" on the home screen: back to it once she listens

    private class Saving(val id: Int, val bytes: ByteArray, val reply: JavaScriptReplyProxy)

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        current = this
        photos().deleteRecursively()                                  // nothing of an earlier photo stays
        WindowCompat.setDecorFitsSystemWindows(window, false)
        if (Build.VERSION.SDK_INT >= 29) window.isNavigationBarContrastEnforced = false
        if (Build.VERSION.SDK_INT >= 28) {
            window.attributes = window.attributes.apply { layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES }
        }
        if (Build.VERSION.SDK_INT >= 33) setRecentsScreenshotEnabled(false)       // no picture of a conversation among the recent apps
        else window.addFlags(WindowManager.LayoutParams.FLAG_SECURE)             // older Android: block the recents thumbnail too

        root = FrameLayout(this).apply { setBackgroundColor(Color.BLACK) }
        door = DoorView(this, ::openHer, ::openTailscale).apply { visibility = View.GONE }
        root.addView(door, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
        setContentView(root)
        ViewCompat.setOnApplyWindowInsetsListener(root) { _, all ->
            val bars = all.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
            val keyboard = all.getInsets(WindowInsetsCompat.Type.ime()).bottom
            root.setPadding(0, 0, 0, keyboard)
            insets = Insets.of(bars.left, bars.top, bars.right, if (keyboard > 0) 0 else bars.bottom)
            sendInsets()
            WindowInsetsCompat.CONSUMED
        }
        if (Build.VERSION.SDK_INT >= 33) onBackInvokedDispatcher.registerOnBackInvokedCallback(OnBackInvokedDispatcher.PRIORITY_DEFAULT) { goBack() }

        val saved = getPreferences(MODE_PRIVATE).getString("address", null) ?: BuildConfig.ADDRESS
        val address = if (saved.isEmpty()) null else Address.clean(saved)
        if (address == null) door.ask("") else openHer(address)
        // Only our non-exported TapActivity may set a widget action (never an arbitrary app's intent).
        pendingWidgetAction?.let { action -> pendingWidgetAction = null; handleWidgetAction(action) }
        Widgets.refresh(this)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        pendingWidgetAction?.let { action -> pendingWidgetAction = null; handleWidgetAction(action) }
    }

    override fun onResume() {
        super.onResume()
        Her.inFront = true
    }

    override fun onPause() {
        super.onPause()
        Her.inFront = false
        if (Her.on) Widgets.refresh(this)
    }

    // ---------------- asked by a widget (through the non-exported TapActivity only) ----------------

    fun handleWidgetAction(action: String?) {
        todo = when (action) {
            TALK -> { stepBack = true; "talk()" }
            CHAT -> "chat()"
            PHOTO_NOW -> { fromWidget = true; pickPhoto(); "chat()" }
            else -> return
        }
        if (action != TALK) stepBack = false
        if (ready) doIt()
    }

    private fun doIt() {
        todo?.let { tell(it) }
        todo = null
    }

    /** For the widgets, the notification and this window: one of the few things native.js can be asked to do. */
    fun tell(what: String) = runOnUiThread { web?.evaluateJavascript("window.CerysAndroid && CerysAndroid.$what", null) }

    fun watchLevel(on: Boolean) = tell("watch($on)")

    /** Starts voice chat with the home screen still in front. False if that can't work: she has to be opened (a first question, no connection). */
    fun talkFromHome(): Boolean {
        if (!ready || door.visibility == View.VISIBLE || !has(Manifest.permission.RECORD_AUDIO)) return false
        if (Her.on) return true
        voice = true
        web?.stayAwake = true
        if (!VoiceService.start(this)) { voiceOff(); return false }
        Her.now("connecting", "Connecting…")
        Widgets.refresh(this)
        tell("talk()")
        return true
    }

    override fun onDestroy() {
        if (current === this) current = null
        VoiceService.stop(this)
        closeWeb()
        photos().deleteRecursively()
        Widgets.refresh(this)
        super.onDestroy()
    }

    @Deprecated("Only called before Android 13")
    override fun onBackPressed() = goBack()

    private fun goBack() {
        val page = web
        if (page == null || door.visibility == View.VISIBLE) { moveTaskToBack(true); return }
        page.evaluateJavascript("!!(window.CerysAndroid && CerysAndroid.back())") { if (it != "true") moveTaskToBack(true) }
    }

    // ---------------- her page ----------------

    private fun openHer(address: String) {
        getPreferences(MODE_PRIVATE).edit().putString("address", address).apply()
        if (!WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER) || !WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)) {
            door.unreachable(address, "This phone's Android System WebView is too old for her. Update it in the Play Store, then try again.")
            return
        }
        if (web == null || address != origin) {
            closeWeb()
            origin = address
            web = newWeb().also { root.addView(it, 0, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT)) }
        }
        web?.loadUrl("$origin/")
    }

    private fun closeWeb() {
        voiceOff()
        ready = false
        web?.let { root.removeView(it); it.destroy() }
        web = null
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun newWeb(): HerWebView {
        WebView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG)
        return HerWebView(this).apply {
            setBackgroundColor(Color.BLACK)
            overScrollMode = View.OVER_SCROLL_NEVER
            isVerticalScrollBarEnabled = false
            isHorizontalScrollBarEnabled = false
            settings.apply {
                javaScriptEnabled = true
                domStorageEnabled = true
                mediaPlaybackRequiresUserGesture = false
                allowFileAccess = false
                allowContentAccess = false
                mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
                setGeolocationEnabled(true)
                setSupportZoom(false)
                textZoom = 100                                        // her pages set their own sizes, as on the iPhone
            }
            webViewClient = Client()
            webChromeClient = Chrome()
            WebViewCompat.addWebMessageListener(this, "cerysNative", setOf(origin)) { _, message, from, mainFrame, reply ->
                if (mainFrame && Address.same(origin, from)) message.data?.let { heard(JSONObject(it), reply) }
            }
            WebViewCompat.addDocumentStartJavaScript(this, assets.open("native.js").bufferedReader().readText(), setOf(origin))
        }
    }

    private fun heard(m: JSONObject, reply: JavaScriptReplyProxy) {
        when (m.optString("type")) {
            "ready" -> { door.visibility = View.GONE; ready = true; sendInsets(); doIt() }
            "bars" -> WindowCompat.getInsetsController(window, root).run {
                isAppearanceLightStatusBars = m.optBoolean("light")
                isAppearanceLightNavigationBars = m.optBoolean("light")
            }
            "awake" -> if (m.optBoolean("on")) window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON) else window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            "voice" -> if (m.optBoolean("on")) { voice = true; voiceOn() } else voiceOff()
            "state" -> if (voice) {
                Her.now(m.optString("state"), m.optString("label"), m.optBoolean("muted"))
                Widgets.refresh(this)
                if (stepBack && Her.state == "listening") { stepBack = false; moveTaskToBack(true) }
            }
            "level" -> Her.level = m.optDouble("v", 0.0).toFloat().coerceIn(0f, 1f)
            "look" -> if (Her.wear(this, m)) Widgets.refresh(this)
            "save" -> save(m, reply)
        }
    }

    private fun sendInsets() {
        val d = resources.displayMetrics.density
        fun css(px: Int) = Math.round(px / d)
        web?.evaluateJavascript("window.CerysAndroid && CerysAndroid.insets(${css(insets.top)}, ${css(insets.right)}, ${css(insets.bottom)}, ${css(insets.left)})", null)
        val pad = (28 * d).toInt()
        door.setPadding(pad + insets.left, pad + insets.top, pad + insets.right, pad + insets.bottom)
    }

    private inner class Client : WebViewClient() {
        override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
            if (Address.same(origin, request.url)) return false
            // Only an ordinary link, and only from a tap: a page can't open other apps by itself.
            if (request.hasGesture() && request.url.scheme?.lowercase() in setOf("https", "http", "mailto", "tel")) {
                startOr(Intent(Intent.ACTION_VIEW, request.url).addCategory(Intent.CATEGORY_BROWSABLE), "No app here opens that link.")
            }
            return true
        }

        override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
            if (request.isForMainFrame) cantReach("Is Tailscale on, on this phone and on your computer? (${error.description})")
        }

        override fun onReceivedHttpError(view: WebView, request: WebResourceRequest, response: WebResourceResponse) {
            if (!request.isForMainFrame) return
            cantReach(if (response.statusCode == 403) "She is there, but this phone's Tailscale login isn't one she lets in." else "Your computer answered, but she didn't (${response.statusCode}).")
        }

        // The page's own process died (Android needed the memory): a new page, not a dead window.
        override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
            closeWeb()
            openHer(origin)
            return true
        }
    }

    private fun cantReach(why: String) {
        voiceOff()
        ready = false
        door.unreachable(origin, why)
    }

    private inner class Chrome : WebChromeClient() {
        override fun onPermissionRequest(request: PermissionRequest) {
            val mic = PermissionRequest.RESOURCE_AUDIO_CAPTURE
            if (!Address.same(origin, request.origin) || mic !in request.resources) { request.deny(); return }
            withPermission(Manifest.permission.RECORD_AUDIO) { yes ->
                if (yes) { request.grant(arrayOf(mic)); voiceOn() } else { request.deny(); explain("Cerys can't hear you without the microphone.") }
            }
        }

        override fun onGeolocationPermissionsShowPrompt(from: String, callback: GeolocationPermissions.Callback) {
            if (!Address.same(origin, Uri.parse(from))) { callback.invoke(from, false, false); return }
            withPermission(Manifest.permission.ACCESS_COARSE_LOCATION) { callback.invoke(from, it, false) }
        }

        override fun onShowFileChooser(view: WebView, done: ValueCallback<Array<Uri>>, params: FileChooserParams): Boolean {
            picking?.onReceiveValue(null)
            picking = done
            pickPhoto()
            return true
        }

        override fun onJsAlert(view: WebView, url: String, message: String, result: JsResult) = dialog(message, result, false)
        override fun onJsConfirm(view: WebView, url: String, message: String, result: JsResult) = dialog(message, result, true)
    }

    private fun dialog(message: String, result: JsResult, choice: Boolean): Boolean {
        AlertDialog.Builder(this).setMessage(message)
            .setPositiveButton(android.R.string.ok) { _, _ -> result.confirm() }
            .apply { if (choice) setNegativeButton(android.R.string.cancel) { _, _ -> result.cancel() } }
            .setOnCancelListener { result.cancel() }
            .show()
        return true
    }

    // ---------------- voice chat in the background ----------------

    private fun voiceOn() {
        if (!voice || !has(Manifest.permission.RECORD_AUDIO)) return       // the first time, the page asks for the microphone after this
        web?.stayAwake = true
        VoiceService.start(this)
        // So the "voice chat is on" notification can be seen. Voice chat works either way, and it is asked once, never over the home screen.
        val before = getPreferences(MODE_PRIVATE)
        if (Build.VERSION.SDK_INT >= 33 && Her.inFront && !has(Manifest.permission.POST_NOTIFICATIONS) && !before.getBoolean("askedNotes", false)) {
            before.edit().putBoolean("askedNotes", true).apply()
            withPermission(Manifest.permission.POST_NOTIFICATIONS) { if (it && voice) VoiceService.start(this) }
        }
    }

    private fun voiceOff() {
        voice = false
        web?.stayAwake = false
        VoiceService.stop(this)
        if (Her.on) { Her.now(""); Widgets.refresh(this) }
        window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    }

    /** "End", in the notification and on the home screen. */
    fun endVoice() = tell("endVoice()")

    // ---------------- photos and files ----------------

    private fun photos() = File(cacheDir, "photos")

    /** The phone's photos or its camera. The camera's picture is a temporary file, deleted the next time and when the app closes. */
    private fun pickPhoto() {
        val pick = Intent(Intent.ACTION_GET_CONTENT).setType("image/*").addCategory(Intent.CATEGORY_OPENABLE)
        val folder = photos().apply { deleteRecursively(); mkdirs() }
        camera = FileProvider.getUriForFile(this, "$packageName.photos", File(folder, "photo.jpg"))
        val take = Intent(MediaStore.ACTION_IMAGE_CAPTURE).putExtra(MediaStore.EXTRA_OUTPUT, camera)
            .addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION or Intent.FLAG_GRANT_READ_URI_PERMISSION)
        try {
            startActivityForResult(Intent.createChooser(pick, "Show Cerys a photo").putExtra(Intent.EXTRA_INITIAL_INTENTS, arrayOf(take)), PHOTO)
        } catch (e: ActivityNotFoundException) {
            picking?.onReceiveValue(null)
            picking = null
            fromWidget = false
        }
    }

    /** A photo picked from the home screen, put in the chat as if it was picked there. Nothing is sent until the owner sends it. */
    private fun give(photo: Uri) = Thread {
        val bytes = try {
            contentResolver.openInputStream(photo)?.use { it.readBytes() }?.takeIf { it.size < MOST }
        } catch (e: IOException) { null } catch (e: SecurityException) { null }
        val kind = contentResolver.getType(photo)?.takeIf { it.startsWith("image/") } ?: "image/jpeg"
        photos().deleteRecursively()                                 // the temporary camera file is gone as soon as it was read
        runOnUiThread {
            if (bytes == null) Toast.makeText(this, "Could not open that photo.", Toast.LENGTH_SHORT).show()
            else { todo = "photo(${JSONObject.quote(kind)}, '${Base64.encodeToString(bytes, Base64.NO_WRAP)}')"; if (ready) doIt() }
        }
    }.start()

    private fun save(m: JSONObject, reply: JavaScriptReplyProxy) {
        saving?.let { answer(it.reply, it.id, "closed") }
        saving = Saving(m.optInt("id"), Base64.decode(m.optString("data"), Base64.DEFAULT), reply)
        val ask = Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
            .setType(m.optString("mime").ifEmpty { "application/octet-stream" }).putExtra(Intent.EXTRA_TITLE, m.optString("name"))
        try {
            startActivityForResult(ask, SAVE)
        } catch (e: ActivityNotFoundException) {
            saved("failed")
        }
    }

    private fun saved(how: String) {
        saving?.let { answer(it.reply, it.id, how) }
        saving = null
    }

    private fun answer(reply: JavaScriptReplyProxy, id: Int, result: String) = reply.postMessage(JSONObject().put("id", id).put("result", result).toString())

    @Deprecated("The plain way, without another library")
    override fun onActivityResult(code: Int, result: Int, data: Intent?) {
        super.onActivityResult(code, result, data)
        when (code) {
            PHOTO -> {
                val taken = File(photos(), "photo.jpg").length() > 0
                val chosen = data?.data ?: camera?.takeIf { taken }
                if (fromWidget) {
                    fromWidget = false
                    if (result == RESULT_OK && chosen != null) give(chosen)
                    return
                }
                picking?.onReceiveValue(if (result == RESULT_OK && chosen != null) arrayOf(chosen) else null)
                picking = null
            }
            SAVE -> {
                val to = data?.data
                val bytes = saving?.bytes
                if (result != RESULT_OK || to == null || bytes == null) { saved("closed"); return }
                try {
                    contentResolver.openOutputStream(to, "wt").use { (it ?: throw IOException()).write(bytes) }
                    saved("saved")
                } catch (e: Exception) {
                    saved("failed")
                }
            }
        }
    }

    // ---------------- small things ----------------

    private fun has(permission: String) = checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED

    private fun withPermission(permission: String, then: (Boolean) -> Unit) {
        if (has(permission)) { then(true); return }
        asked += 1
        asking[asked] = then
        requestPermissions(arrayOf(permission), asked)
    }

    override fun onRequestPermissionsResult(code: Int, permissions: Array<out String>, results: IntArray) {
        super.onRequestPermissionsResult(code, permissions, results)
        asking.remove(code)?.invoke(results.firstOrNull() == PackageManager.PERMISSION_GRANTED)
    }

    private fun explain(why: String) {
        AlertDialog.Builder(this).setMessage("$why You can allow it in the app's settings.")
            .setPositiveButton("Settings") { _, _ -> startOr(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", packageName, null)), "") }
            .setNegativeButton("Not now", null).show()
    }

    private fun openTailscale() {
        val app = packageManager.getLaunchIntentForPackage("com.tailscale.ipn")
        if (app == null) Toast.makeText(this, "Tailscale isn't installed on this phone.", Toast.LENGTH_LONG).show() else startOr(app, "")
    }

    private fun startOr(intent: Intent, otherwise: String) {
        try {
            startActivity(intent)
        } catch (e: ActivityNotFoundException) {
            if (otherwise.isNotEmpty()) Toast.makeText(this, otherwise, Toast.LENGTH_SHORT).show()
        }
    }

    companion object {
        const val TALK = "app.cerys.TALK"
        const val CHAT = "app.cerys.CHAT"
        const val PHOTO_NOW = "app.cerys.PHOTO"
        private const val PHOTO = 1
        private const val SAVE = 2
        private const val MOST = 40 * 1024 * 1024

        /** The window that is open, for the notification's End button. Cleared when it closes. */
        @SuppressLint("StaticFieldLeak")
        var current: MainActivity? = null
            private set

        /** Internal handoff from the non-exported TapActivity: never settable by another app. */
        @Volatile
        var pendingWidgetAction: String? = null
    }
}
