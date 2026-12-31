package app.cerys

import android.app.Activity
import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.HandlerThread
import android.os.PowerManager
import android.os.SystemClock
import android.widget.RemoteViews

/** The voice chat panel of her chat page, on the home screen. */
class VoiceWidget : AppWidgetProvider() {
    override fun onUpdate(context: Context, manager: AppWidgetManager, ids: IntArray) = Widgets.refresh(context)
    override fun onAppWidgetOptionsChanged(context: Context, manager: AppWidgetManager, id: Int, options: Bundle) = Widgets.refresh(context)
}

/** Her core form, small, on nothing. As wide as the panel, so the two line up; either works without the other. */
class CoreWidget : AppWidgetProvider() {
    override fun onUpdate(context: Context, manager: AppWidgetManager, ids: IntArray) = Widgets.refresh(context)
    override fun onAppWidgetOptionsChanged(context: Context, manager: AppWidgetManager, id: Int, options: Bundle) = Widgets.refresh(context)
}

/**
 * A tap on "Talk": nothing to see. It is there because Android only opens the microphone for an app that is in front, and this is, for a
 * moment. If her page is still open behind the home screen she starts there; if not, her window opens, starts, and steps back again.
 */
class TapActivity : Activity() {
    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        // Non-exported: only our own widgets/notifications reach this trampoline. Signal MainActivity through
        // the static handoff (not an intent extra), so another app's explicit intent cannot forge an action.
        val action = intent.action ?: MainActivity.TALK
        if (action == MainActivity.TALK && MainActivity.current?.talkFromHome() == true) {
            finish(); return
        }
        val live = MainActivity.current
        if (live != null) {
            live.handleWidgetAction(action)
        } else {
            MainActivity.pendingWidgetAction = action
            startActivity(Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }
        finish()
    }
}

/** Draws both widgets: once when something changes, and about twelve times a second while voice chat is on and they can be seen. */
object Widgets {
    private const val EVERY_MS = 80L
    private val hand by lazy { Handler(HandlerThread("widgets").apply { start() }.looper) }
    private val thread = Thread26()
    private val core = Core()
    private var last = 0L
    private var ticking = false                                       // only touched on the widgets' own thread

    fun refresh(context: Context) {
        val app = context.applicationContext
        hand.post { all(app) }
    }

    private fun ids(context: Context, kind: Class<*>) = AppWidgetManager.getInstance(context).getAppWidgetIds(ComponentName(context, kind))

    private fun all(context: Context) {
        val manager = AppWidgetManager.getInstance(context)
        val panels = ids(context, VoiceWidget::class.java)
        val cores = ids(context, CoreWidget::class.java)
        for (id in panels) manager.updateAppWidget(id, panel(context, size(manager, id)))
        for (id in cores) manager.updateAppWidget(id, form(context, size(manager, id)))
        val wanted = Her.on && !Her.inFront && (panels.isNotEmpty() || cores.isNotEmpty())
        if (wanted && !ticking) { ticking = true; last = SystemClock.uptimeMillis(); MainActivity.current?.watchLevel(true); hand.postDelayed({ tick(context) }, EVERY_MS) }
    }

    private fun tick(context: Context) {
        val manager = AppWidgetManager.getInstance(context)
        val panels = ids(context, VoiceWidget::class.java)
        val cores = ids(context, CoreWidget::class.java)
        if (!Her.on || Her.inFront || (panels.isEmpty() && cores.isEmpty())) {
            ticking = false
            MainActivity.current?.watchLevel(false)
            return
        }
        val dark = !context.getSystemService(PowerManager::class.java).isInteractive
        val now = SystemClock.uptimeMillis()
        val dt = ((now - last) / 1000f).coerceIn(.01f, .2f)
        last = now
        if (!dark) {
            for (id in panels) {
                val size = size(manager, id)
                manager.partiallyUpdateAppWidget(id, RemoteViews(context.packageName, R.layout.widget_voice).apply { setImageViewBitmap(R.id.thread, thread.draw(context, size.first - 24, room(size.second), dt)) })
            }
            for (id in cores) {
                manager.partiallyUpdateAppWidget(id, RemoteViews(context.packageName, R.layout.widget_core).apply { setImageViewBitmap(R.id.core, core.draw(context, side(size(manager, id)), dt)) })
            }
        }
        hand.postDelayed({ tick(context) }, if (dark) 1000L else EVERY_MS)
    }

    // In dp, as the home screen last said, held upright.
    private fun size(manager: AppWidgetManager, id: Int): Pair<Int, Int> {
        val o = manager.getAppWidgetOptions(id)
        val wide = o.getInt(AppWidgetManager.OPTION_APPWIDGET_MIN_WIDTH, 0).takeIf { it > 0 } ?: 320
        val high = o.getInt(AppWidgetManager.OPTION_APPWIDGET_MAX_HEIGHT, 0).takeIf { it > 0 } ?: 190
        return wide.coerceIn(100, 600) to high.coerceIn(40, 600)
    }
    private fun room(high: Int) = (high - 110).coerceIn(30, 400)     // what the words and the buttons leave for the thread
    private fun side(size: Pair<Int, Int>) = min3(size.first, size.second, 220)
    private fun min3(a: Int, b: Int, c: Int) = minOf(a, b, c)

    private fun panel(context: Context, size: Pair<Int, Int>) = RemoteViews(context.packageName, R.layout.widget_voice).apply {
        fun c(name: String) = Her.colour(context, name)
        fun pill(back: Int, text: Int, words: String, fill: Int, ink: Int) {
            setInt(back, "setColorFilter", fill)
            setTextViewText(text, words)
            setTextColor(text, ink)
        }
        val on = Her.on
        setInt(R.id.edge, "setColorFilter", c("line"))
        setInt(R.id.fill, "setColorFilter", c("raised"))
        setTextViewText(R.id.label, if (on) Her.label else "Talk to Cerys")
        setTextColor(R.id.label, c("ink"))
        setImageViewBitmap(R.id.thread, thread.draw(context, size.first - 24, room(size.second), 0f))
        setContentDescription(R.id.thread, if (on) "Voice chat. Tap to answer now, or to interrupt Cerys" else "Talk to Cerys")
        pill(R.id.first_back, R.id.first, "Photo", c("overlay"), c("ink"))
        if (!on) pill(R.id.second_back, R.id.second, "Chat", c("overlay"), c("ink"))
        else if (Her.muted) pill(R.id.second_back, R.id.second, "Unmute", c("ink"), c("void"))
        else pill(R.id.second_back, R.id.second, "Mute", c("overlay"), c("ink"))
        if (on) pill(R.id.third_back, R.id.third, "End", mix(c("danger"), c("raised"), .16f), mix(c("danger"), c("ink"), .72f))
        else pill(R.id.third_back, R.id.third, "Talk", c("accent"), c("accent-ink"))

        val talk = if (on) say(context, VoiceService.TAP) else talk(context)
        setOnClickPendingIntent(R.id.label, talk)
        setOnClickPendingIntent(R.id.thread, talk)
        setOnClickPendingIntent(R.id.first, open(context, MainActivity.PHOTO_NOW))
        setOnClickPendingIntent(R.id.second, if (on) say(context, VoiceService.MUTE) else open(context, MainActivity.CHAT))
        setOnClickPendingIntent(R.id.third, if (on) say(context, VoiceService.END) else talk)
    }

    private fun form(context: Context, size: Pair<Int, Int>) = RemoteViews(context.packageName, R.layout.widget_core).apply {
        setImageViewBitmap(R.id.core, core.draw(context, side(size), 0f))
        setContentDescription(R.id.core, if (Her.on) "Cerys. ${Her.label}" else "Talk to Cerys")
        setOnClickPendingIntent(R.id.core, if (Her.on) say(context, VoiceService.TAP) else talk(context))
    }

    private const val FLAGS = PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
    private fun talk(context: Context) = PendingIntent.getActivity(context, 0, Intent(context, TapActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_NO_ANIMATION), FLAGS)
    private fun open(context: Context, action: String) = PendingIntent.getActivity(context, action.hashCode(), Intent(context, TapActivity::class.java).setAction(action).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_NO_ANIMATION), FLAGS)
    private fun say(context: Context, action: String) = PendingIntent.getService(context, 0, Intent(context, VoiceService::class.java).setAction(action), FLAGS)
}
