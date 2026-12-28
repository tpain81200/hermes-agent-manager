package dev.hermesagentmanager.hermes_agent_manager

import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder

/**
 * Keeps the app running and connected to its server while it is not on the screen, so that it can tell about new
 * messages without a push service. Android wants a lasting notification for that. Off in the app: Settings, This app.
 */
class StayService : Service() {
    companion object {
        var running = false
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val n = MainActivity.notification(this, MainActivity.STAY, "Connected to your agents", "You will be told about new messages.", null)
            .setOngoing(true).build()
        if (Build.VERSION.SDK_INT >= 34) startForeground(4, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE) else startForeground(4, n)
        running = true
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        running = false
        MainActivity.serviceEnded()
        super.onDestroy()
    }
}
