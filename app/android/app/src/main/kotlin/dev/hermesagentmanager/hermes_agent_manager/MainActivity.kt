package dev.hermesagentmanager.hermes_agent_manager

import android.Manifest
import android.annotation.SuppressLint
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.BitmapFactory
import android.os.Build
import androidx.core.app.NotificationCompat
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel

/** The few things only Android itself can do (lib/core/native.dart is the other side). */
class MainActivity : FlutterActivity() {
    companion object {
        const val PAGE = "page"
        const val DONE = "done"
        const val RUNNING = "running"
        const val CALL = "call"
        const val STAY = "stay"

        /** To Dart; null while the app is closed. */
        var toApp: MethodChannel? = null

        /** The running app. With StayService it outlives the window. */
        @SuppressLint("StaticFieldLeak") // it holds the application context only
        private var engine: FlutterEngine? = null

        /** The window, while there is one. */
        @SuppressLint("StaticFieldLeak") // cleared when the window goes
        private var current: MainActivity? = null

        /** Nothing keeps the app running any more: end it, unless its window is open. */
        fun serviceEnded() {
            if (current != null) return
            toApp = null
            engine?.destroy()
            engine = null
        }

        fun openApp(context: Context, page: String?): PendingIntent = PendingIntent.getActivity(
            context, (page ?: "").hashCode(),
            Intent(context, MainActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP).putExtra(PAGE, page),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        fun notification(context: Context, channel: String, title: String, text: String, page: String?): NotificationCompat.Builder {
            if (Build.VERSION.SDK_INT >= 26) {
                val (name, importance) = when (channel) {
                    DONE -> "Messages, questions and finished work" to NotificationManager.IMPORTANCE_HIGH
                    CALL -> "Live call" to NotificationManager.IMPORTANCE_DEFAULT
                    STAY -> "Connected in the background" to NotificationManager.IMPORTANCE_LOW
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

        private fun start(context: Context, service: Class<*>, text: String): Boolean = try {
            val i = Intent(context, service).putExtra("text", text)
            if (Build.VERSION.SDK_INT >= 26) context.startForegroundService(i) else context.startService(i)
            true
        } catch (e: IllegalStateException) { // not allowed from the background
            false
        }

        /** Works with and without a window; [app] is the application context. */
        private fun handle(app: Context, call: MethodCall, result: MethodChannel.Result) {
            val text = call.argument<String>("text") ?: ""
            fun stop(service: Class<*>) = app.stopService(Intent(app, service))
            when (call.method) {
                "notify" -> {
                    val title = call.argument<String>("title") ?: ""
                    val n = notification(app, DONE, title, text, call.argument<String>("page"))
                    call.argument<ByteArray>("picture")?.let { n.setLargeIcon(BitmapFactory.decodeByteArray(it, 0, it.size)) }
                    val may = manager(app).areNotificationsEnabled()
                    if (may) manager(app).notify(call.argument<String>("tag") ?: title, 3, n.build())
                    result.success(may)
                }
                "allow" -> {
                    current?.askToNotify()
                    result.success(null)
                }
                "stay" -> result.success(start(app, StayService::class.java, ""))
                "stayEnd" -> result.success(stop(StayService::class.java))
                "wait" -> {
                    current?.askToNotify()
                    result.success(start(app, WaitService::class.java, text))
                }
                "waitEnd" -> result.success(stop(WaitService::class.java))
                "call" -> result.success(Build.VERSION.SDK_INT >= 26 && start(app, CallService::class.java, text))
                "callEnd" -> result.success(stop(CallService::class.java))
                "audio" -> {
                    when (call.argument<String>("use")) {
                        "call" -> AudioRoute.begin(app, call.argument<Boolean>("phone") == true)
                        "end" -> AudioRoute.end()
                    }
                    result.success(null)
                }
                "speaker" -> {
                    AudioRoute.speaker(call.argument<Boolean>("on") == true)
                    result.success(null)
                }
                "shared" -> result.success(Share.next())
                "agents" -> {
                    Share.agents(app, call.argument<List<Map<String, Any?>>>("list").orEmpty())
                    result.success(null)
                }
                "used" -> {
                    Share.used(app, call.argument<String>("id") ?: "")
                    result.success(null)
                }
                // The page of the notification that opened the app.
                "opened" -> result.success(current?.takePage())
                else -> result.notImplemented()
            }
        }
    }

    override fun provideFlutterEngine(context: Context): FlutterEngine =
        engine ?: FlutterEngine(context.applicationContext).also { engine = it }

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        if (current == null && !flutterEngine.dartExecutor.isExecutingDart) Share.tidy(applicationContext)
        current = this
        val app = applicationContext
        val channel = MethodChannel(flutterEngine.dartExecutor.binaryMessenger, "hermes_agent_manager/native")
        toApp = channel
        channel.setMethodCallHandler { call, result -> handle(app, call, result) }
        // The app ran on without a window: it does not ask for the page again.
        if (flutterEngine.dartExecutor.isExecutingDart) takePage()?.let { channel.invokeMethod("open", it) }
        Share.take(this, intent)
    }

    override fun cleanUpFlutterEngine(flutterEngine: FlutterEngine) {
        if (current === this) {
            toApp?.invokeMethod("hangUp", null) // a call needs its window
            AudioRoute.end()
        }
        stopService(Intent(this, CallService::class.java))
        super.cleanUpFlutterEngine(flutterEngine)
    }

    override fun onDestroy() {
        super.onDestroy()
        if (current !== this) return // a newer window has taken over
        current = null
        if (StayService.running || isChangingConfigurations) return
        stopService(Intent(this, WaitService::class.java))
        serviceEnded()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        Share.take(this, intent)
        takePage()?.let { toApp?.invokeMethod("open", it) }
    }

    private fun takePage(): String? = intent?.getStringExtra(PAGE).also { intent?.removeExtra(PAGE) }

    private fun askToNotify() {
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        }
    }
}
