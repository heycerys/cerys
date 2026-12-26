package app.cerys

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.text.InputType
import android.view.Gravity
import android.view.inputmethod.EditorInfo
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView

/** The one page that isn't hers: asks for her address the first time, and says so when home can't be reached. In Moonsilk's colours. */
@SuppressLint("ViewConstructor", "SetTextI18n")
class DoorView(context: Context, private val onOpen: (String) -> Unit, private val onTailscale: () -> Unit) : LinearLayout(context) {
    private val density = resources.displayMetrics.density
    private fun dp(v: Int) = (v * density).toInt()
    private val title = label(26f, INK).apply { typeface = Typeface.create(Typeface.SERIF, Typeface.NORMAL) }
    private val words = label(15f, MUTED)
    private val field = EditText(context).apply {
        inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
        imeOptions = EditorInfo.IME_ACTION_GO or EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING
        hint = "computer.tailnet.ts.net:8443"
        setTextColor(INK)
        setHintTextColor(FAINT)
        textSize = 16f
        setSingleLine()
        background = pill(RAISED, LINE)
        setPadding(dp(18), dp(14), dp(18), dp(14))
        setOnEditorActionListener { _, _, _ -> open(); true }
    }
    private val go = button("Open", ACCENT, BASE) { open() }
    private val tailscale = button("Open Tailscale", RAISED, INK) { onTailscale() }

    init {
        orientation = VERTICAL
        gravity = Gravity.CENTER_VERTICAL
        setBackgroundColor(VOID)
        setPadding(dp(28), dp(28), dp(28), dp(28))
        addView(title)
        addView(words, space(10))
        addView(field, space(24))
        addView(go, space(12))
        addView(tailscale, space(10))
    }

    fun ask(address: String) = show("Where is Cerys?", "Her address on your Tailscale network. It stays on this phone.", address, "Open", false)

    fun unreachable(address: String, why: String) = show("Can't reach home", why, address, "Try again", true)

    private fun show(head: String, body: String, address: String, action: String, withTailscale: Boolean) {
        title.text = head
        words.text = body
        if (field.text.isEmpty() || address.isNotEmpty()) field.setText(address)
        go.text = action
        tailscale.visibility = if (withTailscale) VISIBLE else GONE
        visibility = VISIBLE
    }

    private fun open() {
        val address = Address.clean(field.text.toString())
        if (address == null) words.text = "That isn't an address she can be opened at. It starts with https:// and has no path." else onOpen(address)
    }

    private fun label(size: Float, colour: Int) = TextView(context).apply { textSize = size; setTextColor(colour); setLineSpacing(0f, 1.2f) }

    private fun button(words: String, back: Int, ink: Int, tap: () -> Unit) = Button(context).apply {
        text = words
        isAllCaps = false
        textSize = 16f
        setTextColor(ink)
        background = pill(back, back)
        stateListAnimator = null
        setOnClickListener { tap() }
    }

    private fun pill(fill: Int, line: Int) = GradientDrawable().apply { setColor(fill); cornerRadius = 16 * density; setStroke(dp(1), line) }

    private fun space(top: Int) = LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT).apply { topMargin = dp(top) }

    private companion object {
        val VOID = Color.parseColor("#0E0C16")
        val BASE = Color.parseColor("#14121F")
        val RAISED = Color.parseColor("#1A1728")
        val LINE = Color.parseColor("#413A5C")
        val INK = Color.parseColor("#ECE9F6")
        val MUTED = Color.parseColor("#B6B0C9")
        val FAINT = Color.parseColor("#8780A0")
        val ACCENT = Color.parseColor("#C9B6F0")
    }
}
