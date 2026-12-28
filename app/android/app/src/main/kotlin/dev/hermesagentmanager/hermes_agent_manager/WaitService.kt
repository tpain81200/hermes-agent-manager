package dev.hermesagentmanager.hermes_agent_manager

import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder

/** After a Live call: keeps the connection to the server until the agent is done, so that the app can say so. */
class WaitService : Service() {
    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val n = MainActivity.notification(this, MainActivity.RUNNING, intent?.getStringExtra("text") ?: "", "You will be told when it is done.", null)
            .setOngoing(true).build()
        if (Build.VERSION.SDK_INT >= 29) startForeground(1, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC) else startForeground(1, n)
        return START_NOT_STICKY
    }

    /** Android allows this for six hours a day. After that the app says it the next time it is opened. */
    override fun onTimeout(startId: Int, fgsType: Int) = stopSelf()
}
