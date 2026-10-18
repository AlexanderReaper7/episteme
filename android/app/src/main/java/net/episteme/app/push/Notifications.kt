package net.episteme.app.push

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.pm.PackageManager
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import net.episteme.app.R
import net.episteme.app.data.PushNotice
import net.episteme.app.ui.appIntent

/** One Android notification channel per event the server pushes (0064). */
data class Channel(val id: String, val name: String, val description: String, val notificationId: Int)

object Notifications {
    /** Keyed by `kind`, which is `notify.Kind` on the server; tests/test_notify.py
     * reads these ids out of this file. A channel is what lets lunch be muted in
     * Android's settings without muting the digest, the job the two ntfy topics did. */
    val CHANNELS = listOf(
        Channel("digest", "Morning digest", "What last night's run added to the feed", 1),
        Channel("lunch", "Lunch", "Today's menu, on weekdays", 2),
    ).associateBy { it.id }

    // ntfy's scale, as the server sends it: 2 and below is shown without sound
    // or vibration, the way the ntfy app showed it.
    private const val LOW = 2

    fun createChannels(context: Context) {
        val manager = context.getSystemService(NotificationManager::class.java)
        for (channel in CHANNELS.values) {
            manager.createNotificationChannel(
                NotificationChannel(channel.id, channel.name, NotificationManager.IMPORTANCE_DEFAULT)
                    .apply { description = channel.description },
            )
        }
    }

    fun show(context: Context, notice: PushNotice) {
        val channel = CHANNELS[notice.kind]
            ?: run { Log.w(TAG, "A push for no channel: ${notice.kind}"); return }
        if (ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS)
            != PackageManager.PERMISSION_GRANTED
        ) {
            Log.w(TAG, "Notifications are not allowed; dropped ${notice.kind}")
            return
        }
        // One id per channel, so this morning's digest replaces yesterday's.
        val tap = PendingIntent.getActivity(
            context,
            channel.notificationId,
            appIntent(context, notice.path, notice.title),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val notification = NotificationCompat.Builder(context, channel.id)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle(notice.title)
            .setContentText(notice.message)
            .setStyle(NotificationCompat.BigTextStyle().bigText(notice.message))
            .setContentIntent(tap)
            .setAutoCancel(true)
            .setSilent(notice.priority <= LOW)
            .build()
        NotificationManagerCompat.from(context).notify(channel.notificationId, notification)
    }
}
