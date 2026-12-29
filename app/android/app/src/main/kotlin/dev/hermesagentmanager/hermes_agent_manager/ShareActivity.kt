package dev.hermesagentmanager.hermes_agent_manager

import android.app.Activity
import android.content.ClipData
import android.content.Intent
import android.net.Uri
import android.os.Bundle

/** The entry in the share sheet. It hands everything to the one window of the app instead of opening a second one. */
class ShareActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val files = Share.files(intent)
        val to = Intent(this, MainActivity::class.java).setAction(intent.action).setType(intent.type)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
        for (k in listOf(Intent.EXTRA_TEXT, Intent.EXTRA_SUBJECT)) intent.getCharSequenceExtra(k)?.let { to.putExtra(k, it.toString()) }
        to.putExtra(Intent.EXTRA_SHORTCUT_ID, intent.getStringExtra(Intent.EXTRA_SHORTCUT_ID))
        if (files.isNotEmpty()) {
            to.putParcelableArrayListExtra(Intent.EXTRA_STREAM, ArrayList<Uri>(files))
            // The permission to read the files goes along with the clip data.
            to.clipData = ClipData.newRawUri(null, files.first()).apply { files.drop(1).forEach { addItem(ClipData.Item(it)) } }
            to.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        try {
            startActivity(to)
        } catch (e: SecurityException) { // it was not allowed to share these files itself
            startActivity(Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }
        finish()
    }
}
