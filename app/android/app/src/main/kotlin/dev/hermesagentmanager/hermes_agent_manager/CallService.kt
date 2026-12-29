package dev.hermesagentmanager.hermes_agent_manager

import android.annotation.SuppressLint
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

    /** Where it can sound and does. The loudspeaker is wanted; [forced] also with a car or headset. */
    private var all = emptyList<CallEndpointCompat>()
    private var here: CallEndpointCompat? = null
    private var loud = true
    private var forced = false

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
            running = this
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
                    availableEndpoints.collect { now ->
                        if (now.any { near(it) && it !in all }) forced = false // what was just connected is meant to be used
                        all = now
                        route()
                    }
                }
                launch {
                    currentCallEndpoint.collect {
                        here = it
                        tell("route", when (it.type) {
                            CallEndpointCompat.TYPE_SPEAKER -> "speaker"
                            CallEndpointCompat.TYPE_EARPIECE -> "earpiece"
                            CallEndpointCompat.TYPE_BLUETOOTH -> "bluetooth"
                            else -> "headphones"
                        })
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

    private fun near(e: CallEndpointCompat) = e.type == CallEndpointCompat.TYPE_BLUETOOTH || e.type == CallEndpointCompat.TYPE_WIRED_HEADSET

    /** Without a car or headset an agent talks through the loudspeaker, not the earpiece. */
    private suspend fun CallControlScope.route() {
        fun of(type: Int) = all.firstOrNull { it.type == type }
        val headset = here?.takeIf { near(it) && it in all } ?: of(CallEndpointCompat.TYPE_BLUETOOTH) ?: of(CallEndpointCompat.TYPE_WIRED_HEADSET)
        val to = if (forced || (loud && headset == null)) of(CallEndpointCompat.TYPE_SPEAKER)
        else headset ?: of(CallEndpointCompat.TYPE_EARPIECE) ?: of(CallEndpointCompat.TYPE_SPEAKER)
        if (to != null && to != here) requestEndpointChange(to)
    }

    private fun tell(what: String, value: Any?) = MainActivity.toApp?.invokeMethod(what, value)

    private fun hungUp() {
        tell("hangUp", null)
        stopSelf()
    }

    override fun onDestroy() {
        if (running === this) running = null
        val c = control
        control = null
        if (c == null) scope.cancel()
        else scope.launch {
            c.disconnect(DisconnectCause(DisconnectCause.LOCAL))
            scope.cancel()
        }
        super.onDestroy()
    }

    companion object {
        private const val HANG_UP = "hang_up"

        @SuppressLint("StaticFieldLeak") // cleared when the service ends
        private var running: CallService? = null

        /** The button in the call. False when the phone's call system has no part in this call. */
        fun speaker(on: Boolean): Boolean {
            val s = if (Build.VERSION.SDK_INT >= 26) running else null
            val c = s?.control ?: return false
            s.loud = on
            s.forced = on
            s.scope.launch { with(s) { c.route() } }
            return true
        }
    }
}
