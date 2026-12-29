package dev.hermesagentmanager.hermes_agent_manager

import android.annotation.SuppressLint
import android.content.Context
import android.media.AudioDeviceCallback
import android.media.AudioDeviceInfo
import android.media.AudioManager
import android.os.Build
import android.os.Handler
import android.os.Looper

/**
 * Where a Live call sounds. Headphones, a headset or a car that is connected comes first, else the loudspeaker; the
 * button in the call switches the loudspeaker on and off. With CallService the phone's call system decides instead.
 */
@SuppressLint("StaticFieldLeak") // the application's audio service
@Suppress("DEPRECATION") // the ways before Android 12
object AudioRoute {
    private val main = Handler(Looper.getMainLooper())
    private var audio: AudioManager? = null

    /** The loudspeaker is wanted; [forced] also when headphones are connected. */
    private var speaker = true
    private var forced = false
    private var byPhone = false
    private var sco = false
    private var listener: AudioManager.OnCommunicationDeviceChangedListener? = null

    private val near = listOf(
        AudioDeviceInfo.TYPE_BLE_HEADSET, AudioDeviceInfo.TYPE_BLUETOOTH_SCO, AudioDeviceInfo.TYPE_HEARING_AID,
        AudioDeviceInfo.TYPE_WIRED_HEADSET, AudioDeviceInfo.TYPE_WIRED_HEADPHONES, AudioDeviceInfo.TYPE_USB_HEADSET,
        AudioDeviceInfo.TYPE_USB_DEVICE,
    )

    private val devices = object : AudioDeviceCallback() {
        override fun onAudioDevicesAdded(added: Array<AudioDeviceInfo>) {
            if (added.none { it.isSink && it.type in near }) return
            forced = false // what was just connected is meant to be used
            apply()
        }

        override fun onAudioDevicesRemoved(removed: Array<AudioDeviceInfo>) {
            if (removed.any { it.isSink && it.type in near }) apply()
        }
    }

    fun begin(app: Context, phone: Boolean) {
        byPhone = phone
        if (audio == null) {
            val a = app.getSystemService(Context.AUDIO_SERVICE) as AudioManager
            audio = a
            speaker = true
            forced = false
            a.mode = AudioManager.MODE_IN_COMMUNICATION
            a.registerAudioDeviceCallback(devices, main)
            if (Build.VERSION.SDK_INT >= 31) {
                listener = AudioManager.OnCommunicationDeviceChangedListener { d -> if (!byPhone) tell(d?.type) }
                    .also { a.addOnCommunicationDeviceChangedListener({ r -> main.post(r) }, it) }
            }
        }
        apply()
    }

    fun end() {
        val a = audio ?: return
        audio = null
        a.unregisterAudioDeviceCallback(devices)
        if (Build.VERSION.SDK_INT >= 31) {
            listener?.let { a.removeOnCommunicationDeviceChangedListener(it) }
            listener = null
            a.clearCommunicationDevice()
        } else {
            bluetooth(a, false)
            a.isSpeakerphoneOn = false
        }
        a.mode = AudioManager.MODE_NORMAL
    }

    /** The button in the call. */
    fun speaker(on: Boolean) {
        if (CallService.speaker(on)) return
        speaker = on
        forced = on
        apply()
    }

    private fun apply() {
        val a = audio ?: return
        if (byPhone) return
        val all = if (Build.VERSION.SDK_INT >= 31) a.availableCommunicationDevices
        else a.getDevices(AudioManager.GET_DEVICES_OUTPUTS).toList()
        fun of(type: Int) = all.firstOrNull { it.type == type }
        val headset = near.firstNotNullOfOrNull { of(it) }
        val loud = of(AudioDeviceInfo.TYPE_BUILTIN_SPEAKER)
        val to = when {
            forced || (speaker && headset == null) -> loud
            headset != null -> headset
            else -> of(AudioDeviceInfo.TYPE_BUILTIN_EARPIECE) ?: loud // a tablet has no earpiece
        } ?: return
        if (Build.VERSION.SDK_INT >= 31) {
            a.setCommunicationDevice(to)
        } else {
            bluetooth(a, to.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO)
            a.isSpeakerphoneOn = to.type == AudioDeviceInfo.TYPE_BUILTIN_SPEAKER
        }
        tell(to.type)
    }

    private fun bluetooth(a: AudioManager, on: Boolean) {
        if (sco == on) return
        sco = on
        if (on) a.startBluetoothSco() else a.stopBluetoothSco()
        a.isBluetoothScoOn = on
    }

    private fun tell(type: Int?) {
        val name = when (type) {
            null -> return
            AudioDeviceInfo.TYPE_BUILTIN_SPEAKER -> "speaker"
            AudioDeviceInfo.TYPE_BUILTIN_EARPIECE -> "earpiece"
            AudioDeviceInfo.TYPE_BLE_HEADSET, AudioDeviceInfo.TYPE_BLUETOOTH_SCO, AudioDeviceInfo.TYPE_HEARING_AID -> "bluetooth"
            else -> "headphones"
        }
        MainActivity.toApp?.invokeMethod("route", name)
    }
}
