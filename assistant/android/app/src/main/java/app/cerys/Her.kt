package app.cerys

import android.content.Context
import android.graphics.Color
import org.json.JSONObject

/**
 * What voice chat is doing right now and the colours of her theme, as her page last said, for the widgets. Kept in memory; only the
 * colours are written down. Never what is said: the words here are the page's own labels ("Listening", "Thinking…").
 */
object Her {
    /** "" while voice chat is off, else her page's own names: listening, hearing, thinking, speaking, muted... */
    @Volatile var state = ""
        private set
    @Volatile var label = ""
        private set
    @Volatile var muted = false
        private set
    @Volatile var level = 0f                        // how loud the microphone is, 0 to 1; only told while a widget can show it
    @Volatile var inFront = false                   // her own window is on the screen, so the widgets aren't
    val on get() = state.isNotEmpty()

    fun now(state: String, label: String = "", muted: Boolean = false) {
        this.state = state
        this.label = label.take(60)
        this.muted = muted
        if (state.isEmpty()) level = 0f
    }

    // Widow, until her page says which theme it wears (web/styles.css has the same names).
    private val widow = mapOf(
        "raised" to 0xFF111111.toInt(), "overlay" to 0xFF1A1A1A.toInt(), "line" to 0xFF2A2A2A.toInt(), "void" to 0xFF000000.toInt(),
        "ink" to 0xFFD4D4D4.toInt(), "ink-faint" to 0xFF6A6A6A.toInt(), "accent" to 0xFFFF1E3C.toInt(), "accent-ink" to 0xFF000000.toInt(),
        "danger" to 0xFFFF5C70.toInt(), "brain-node" to 0xFFCFCFD4.toInt(), "brain-hear" to 0xFFA9C9A9.toInt(),
        "brain-think" to 0xFFFF3350.toInt(), "brain-speak" to 0xFFFF7088.toInt(),
    )
    @Volatile private var look: Map<String, Int>? = null

    fun colour(context: Context, name: String): Int {
        val now = look ?: read(JSONObject(store(context).getString("look", null) ?: "{}")).also { look = it }
        return now[name] ?: Color.GRAY
    }

    /** True if the colours changed. */
    fun wear(context: Context, said: JSONObject): Boolean {
        val new = read(said)
        if (new == look) return false
        look = new
        store(context).edit().putString("look", JSONObject(new.mapValues { "#%08X".format(it.value) }).toString()).apply()
        return true
    }

    private fun read(said: JSONObject) = widow.mapValues { (name, usual) ->
        try { said.optString(name).trim().takeIf { it.isNotEmpty() }?.let(Color::parseColor) ?: usual } catch (e: IllegalArgumentException) { usual }
    }

    private fun store(context: Context) = context.getSharedPreferences("widgets", Context.MODE_PRIVATE)
}

/** Like CSS color-mix: `share` of a, the rest b. */
fun mix(a: Int, b: Int, share: Float): Int {
    fun part(x: Int, y: Int) = Math.round(x * share + y * (1 - share))
    return Color.rgb(part(Color.red(a), Color.red(b)), part(Color.green(a), Color.green(b)), part(Color.blue(a), Color.blue(b)))
}
