package app.cerys

import android.app.Activity
import android.appwidget.AppWidgetManager
import android.content.ComponentName
import android.os.Bundle

/** Test build only: asks the emulator's home screen to take a widget. `am start -n .../.PinActivity --es kind Voice` */
class PinActivity : Activity() {
    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        val kind = if (intent.getStringExtra("kind") == "Core") CoreWidget::class.java else VoiceWidget::class.java
        AppWidgetManager.getInstance(this).requestPinAppWidget(ComponentName(this, kind), null, null)
        finish()
    }
}
