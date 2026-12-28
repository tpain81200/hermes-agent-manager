package dev.hermesagentmanager.hermes_agent_manager

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodChannel

/** The few things only Android itself can do (lib/core/native.dart is the other side). */
class MainActivity : FlutterActivity() {
    companion object {
        const val PAGE = "page"
        const val DONE = "done"
        const val RUNNING = "running"
        const val CALL = "call"

        /** To Dart; null while the app is closed. */
        var toApp: MethodChannel? = null

        fun openApp(context: Context, page: String?): PendingIntent = PendingIntent.getActivity(
            context, (page ?: "").hashCode(),
            Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP).putExtra(PAGE, page),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        fun notification(context: Context, channel: String, title: String, text: String, page: String?): NotificationCompat.Builder {
            if (Build.VERSION.SDK_INT >= 26) {
                val (name, importance) = when (channel) {
                    DONE -> "An agent is done" to NotificationManager.IMPORTANCE_HIGH
                    CALL -> "Live call" to NotificationManager.IMPORTANCE_DEFAULT
                    else -> "An agent is still working" to NotificationManager.IMPORTANCE_LOW
                }
                manager(context).createNotificationChannel(NotificationChannel(channel, name, importance))
            }
            return NotificationCompat.Builder(context, channel)
                .setSmallIcon(R.drawable.ic_notify).setContentTitle(title).setContentText(text)
                .setStyle(NotificationCompat.BigTextStyle().bigText(text))
                // On a locked screen only the title shows.
                .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
                .setContentIntent(openApp(context, page)).setAutoCancel(channel == DONE)
        }

        fun manager(context: Context) = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
    }

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        val channel = MethodChannel(flutterEngine.dartExecutor.binaryMessenger, "hermes_agent_manager/native")
        toApp = channel
        channel.setMethodCallHandler { call, result ->
            when (call.method) {
                "notify" -> {
                    val title = call.argument<String>("title") ?: ""
                    val n: Notification = notification(this, DONE, title, call.argument<String>("text") ?: "", call.argument("page")).build()
                    val may = manager(this).areNotificationsEnabled()
                    if (may) manager(this).notify(title.hashCode(), n)
                    result.success(may)
                }
                "wait" -> {
                    askToNotify()
                    result.success(start(WaitService::class.java, call.argument<String>("text") ?: ""))
                }
                "waitEnd" -> result.success(stopService(Intent(this, WaitService::class.java)))
                "call" -> result.success(Build.VERSION.SDK_INT >= 26 && start(CallService::class.java, call.argument<String>("text") ?: ""))
                "callEnd" -> result.success(stopService(Intent(this, CallService::class.java)))
                // The page of the notification that opened the app.
                "opened" -> result.success(intent?.getStringExtra(PAGE)).also { intent?.removeExtra(PAGE) }
                else -> result.notImplemented()
            }
        }
    }

    override fun cleanUpFlutterEngine(flutterEngine: FlutterEngine) {
        toApp = null
        stopService(Intent(this, WaitService::class.java))
        stopService(Intent(this, CallService::class.java))
        super.cleanUpFlutterEngine(flutterEngine)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        intent.getStringExtra(PAGE)?.let { toApp?.invokeMethod("open", it) }
    }

    private fun askToNotify() {
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        }
    }

    private fun start(service: Class<*>, text: String): Boolean = try {
        val i = Intent(this, service).putExtra("text", text)
        if (Build.VERSION.SDK_INT >= 26) startForegroundService(i) else startService(i)
        true
    } catch (e: IllegalStateException) { // not allowed from the background
        false
    }
}
