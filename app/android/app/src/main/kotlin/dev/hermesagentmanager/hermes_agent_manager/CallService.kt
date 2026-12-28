package dev.hermesagentmanager.hermes_agent_manager

import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.Uri
import android.os.Build
import android.os.IBinder
import android.telecom.DisconnectCause
import androidx.annotation.RequiresApi
import androidx.core.app.NotificationCompat
import androidx.core.app.Person
import androidx.core.telecom.CallAttributesCompat
import androidx.core.telecom.CallControlScope
import androidx.core.telecom.CallEndpointCompat
import androidx.core.telecom.CallsManager
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch

/**
 * Registers a Live call with Android's phone system. Cars (Android Auto), headsets and watches then show it like any
 * other call: hang up and mute from the steering wheel, sound through the car. The talking itself stays in the app.
 */
@RequiresApi(26)
class CallService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var control: CallControlScope? = null
    private var started = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == HANG_UP) {
            hungUp()
            return START_NOT_STICKY
        }
        val name = intent?.getStringExtra("text") ?: "Agent"
        foreground(name)
        if (!started) {
            started = true
            scope.launch { register(name) }
        }
        return START_NOT_STICKY
    }

    private fun foreground(name: String) {
        val hangUp = PendingIntent.getService(this, 0, Intent(this, CallService::class.java).setAction(HANG_UP), PendingIntent.FLAG_IMMUTABLE)
        val person = Person.Builder().setName(name).setImportant(true).build()
        val n = MainActivity.notification(this, MainActivity.CALL, name, "Live call", null)
            .setStyle(NotificationCompat.CallStyle.forOngoingCall(person, hangUp)).setOngoing(true).build()
        when {
            Build.VERSION.SDK_INT >= 30 -> startForeground(
                2, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_PHONE_CALL or ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
            Build.VERSION.SDK_INT >= 29 -> startForeground(2, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_PHONE_CALL)
            else -> startForeground(2, n)
        }
    }

    private suspend fun register(name: String) {
        try {
            val calls = CallsManager(this)
            calls.registerAppWithTelecom(CallsManager.CAPABILITY_BASELINE)
            calls.addCall(
                CallAttributesCompat(name, Uri.parse("hermes-agent:live"), CallAttributesCompat.DIRECTION_OUTGOING, CallAttributesCompat.CALL_TYPE_AUDIO_CALL),
                onAnswer = { },
                onDisconnect = { hungUp() },
                onSetActive = { tell("mute", false) },
                onSetInactive = { tell("mute", true) }, // another call took over
            ) {
                control = this
                launch {
                    setActive()
                    // Without a car or headset an agent talks through the loudspeaker, not the earpiece.
                    val all = availableEndpoints.first()
                    if (all.none { it.type == CallEndpointCompat.TYPE_BLUETOOTH || it.type == CallEndpointCompat.TYPE_WIRED_HEADSET }) {
                        all.firstOrNull { it.type == CallEndpointCompat.TYPE_SPEAKER }?.let { requestEndpointChange(it) }
                    }
                }
                launch {
                    var was = false
                    isMuted.collect {
                        if (it != was) tell("mute", it)
                        was = it
                    }
                }
            }
        } catch (e: Exception) { // no phone system on this device, or it refused: the call goes on inside the app
            tell("callFailed", e.javaClass.simpleName)
        }
    }

    private fun tell(what: String, value: Any?) = MainActivity.toApp?.invokeMethod(what, value)

    private fun hungUp() {
        tell("hangUp", null)
        stopSelf()
    }

    override fun onDestroy() {
        val c = control
        control = null
        if (c == null) scope.cancel()
        else scope.launch {
            c.disconnect(DisconnectCause(DisconnectCause.LOCAL))
            scope.cancel()
        }
        super.onDestroy()
    }

    private companion object {
        const val HANG_UP = "hang_up"
    }
}
