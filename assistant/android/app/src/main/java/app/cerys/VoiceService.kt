package app.cerys

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.os.PowerManager

/**
 * Keeps voice chat going with the screen locked or another app in front. It records nothing itself: the page does, as always. Android asks
 * for this service, and its notification, before the microphone may stay open in the background. It lives exactly as long as voice chat.
 */
class VoiceService : Service() {
    private var lock: PowerManager.WakeLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val asked = intent?.action
        if (asked == END || asked == MUTE || asked == TAP) {
            val her = MainActivity.current?.takeIf { Her.on }
            when (asked) { END -> her?.endVoice(); MUTE -> her?.tell("mute()"); else -> her?.tell("tap()") }
            if (her == null) { Her.now(""); Widgets.refresh(this) }          // a widget still showed a voice chat that is gone
            if (her == null || asked == END) stopSelf()
            return START_NOT_STICKY
        }
        try {
            val note = notification()
            if (Build.VERSION.SDK_INT >= 30) startForeground(NOTE, note, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE) else startForeground(NOTE, note)
        } catch (e: RuntimeException) {                 // Android said no (no microphone permission, or not in front): she just stops at the lock screen
            stopSelf()
            return START_NOT_STICKY
        }
        if (lock == null) {
            lock = getSystemService(PowerManager::class.java).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "cerys:voice").apply { acquire(LONGEST_MS) }
        }
        return START_NOT_STICKY
    }

    // Swiped away from the recent apps: the page is gone, so the microphone notification goes too.
    override fun onTaskRemoved(rootIntent: Intent?) = stopSelf()

    override fun onDestroy() {
        lock?.let { if (it.isHeld) it.release() }
        lock = null
        super.onDestroy()
    }

    private fun notification(): Notification {
        getSystemService(NotificationManager::class.java).createNotificationChannel(
            NotificationChannel(CHANNEL, "Voice chat", NotificationManager.IMPORTANCE_LOW).apply {
                description = "Shown while Cerys is listening"
                setShowBadge(false)
            },
        )
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        val end = PendingIntent.getService(this, 1, Intent(this, VoiceService::class.java).setAction(END), PendingIntent.FLAG_IMMUTABLE)
        return Notification.Builder(this, CHANNEL)
            .setSmallIcon(R.drawable.ic_note)
            .setColor(0xFFC9B6F0.toInt())
            .setContentTitle("Voice chat is on")                 // never what is said
            .setContentText("Cerys is listening. Tap to open.")
            .setContentIntent(open)
            .setOngoing(true)
            .setVisibility(Notification.VISIBILITY_PUBLIC)
            .setCategory(Notification.CATEGORY_SERVICE)
            .addAction(Notification.Action.Builder(null, "End", end).build())
            .apply { if (Build.VERSION.SDK_INT >= 31) setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE) }
            .build()
    }

    companion object {
        private const val CHANNEL = "voice"
        private const val NOTE = 1
        const val END = "app.cerys.END"
        const val MUTE = "app.cerys.MUTE"
        const val TAP = "app.cerys.TAP"
        private const val LONGEST_MS = 3 * 60 * 60 * 1000L

        fun start(context: Context): Boolean = try {
            context.startForegroundService(Intent(context, VoiceService::class.java))
            true
        } catch (e: RuntimeException) {
            false
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, VoiceService::class.java))
        }
    }
}
