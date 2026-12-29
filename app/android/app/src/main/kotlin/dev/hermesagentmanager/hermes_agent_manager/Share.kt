package dev.hermesagentmanager.hermes_agent_manager

import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.ImageDecoder
import android.graphics.Paint
import android.graphics.Rect
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.OpenableColumns
import android.webkit.MimeTypeMap
import androidx.core.app.Person
import androidx.core.content.pm.ShortcutInfoCompat
import androidx.core.content.pm.ShortcutManagerCompat
import androidx.core.graphics.drawable.IconCompat
import java.io.File
import java.util.UUID
import java.util.concurrent.Executors
import kotlin.math.min

/** What other apps share with this one, and the agents as direct targets in the share sheet (res/xml/shortcuts.xml). */
object Share {
    private const val CATEGORY = "dev.hermesagentmanager.hermes_agent_manager.category.AGENT"
    private const val PREFIX = "agent:"
    private const val MOST_FILES = 10
    private const val MOST_BYTES = 25L * 1024 * 1024
    private val io = Executors.newSingleThreadExecutor()
    private val main = Handler(Looper.getMainLooper())
    private val ready = ArrayDeque<Map<String, Any?>>()

    @Suppress("DEPRECATION")
    fun files(intent: Intent): List<Uri> {
        val all = if (intent.action == Intent.ACTION_SEND_MULTIPLE) intent.getParcelableArrayListExtra<Uri>(Intent.EXTRA_STREAM).orEmpty()
        else listOfNotNull(intent.getParcelableExtra<Uri>(Intent.EXTRA_STREAM))
        return all.take(MOST_FILES)
    }

    /** Copies what [intent] brings, then tells the app. Each intent counts once. */
    fun take(context: Context, intent: Intent?) {
        if (intent?.action != Intent.ACTION_SEND && intent?.action != Intent.ACTION_SEND_MULTIPLE) return
        val again = intent.flags and Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY != 0
        val uris = @Suppress("DEPRECATION") intent.getParcelableArrayListExtra<Uri>(Intent.EXTRA_STREAM).orEmpty()
        val text = intent.getStringExtra(Intent.EXTRA_TEXT).orEmpty().trim()
        val subject = intent.getStringExtra(Intent.EXTRA_SUBJECT).orEmpty().trim()
        val agent = intent.getStringExtra(Intent.EXTRA_SHORTCUT_ID)?.removePrefix(PREFIX)
        intent.action = null
        listOf(Intent.EXTRA_STREAM, Intent.EXTRA_TEXT, Intent.EXTRA_SUBJECT, Intent.EXTRA_SHORTCUT_ID).forEach { intent.removeExtra(it) }
        if (again) return
        val app = context.applicationContext
        io.execute {
            val dir = File(File(app.cacheDir, "shared"), UUID.randomUUID().toString())
            val files = uris.mapIndexedNotNull { i, uri -> copy(app, uri, File(dir, "$i")) }
            val whole = listOf(subject.takeIf { it.isNotEmpty() && it !in text }, text.ifEmpty { null }).filterNotNull().joinToString("\n")
            main.post {
                ready.add(mapOf("agent" to agent, "text" to whole, "files" to files, "lost" to uris.size - files.size))
                MainActivity.toApp?.invokeMethod("shared", null)
            }
        }
    }

    /** The oldest thing that was shared and not picked up yet. */
    fun next(): Map<String, Any?>? = ready.removeFirstOrNull()

    private fun copy(app: Context, uri: Uri, dir: File): Map<String, String>? = try {
        // Only what another app hands out: never a path, never a file of this app itself.
        if (uri.scheme != "content" || uri.authority.orEmpty().startsWith(app.packageName)) null
        else {
            dir.mkdirs()
            val type = app.contentResolver.getType(uri).orEmpty()
            var name = app.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)
                ?.use { if (it.moveToFirst()) it.getString(0) else null }.orEmpty()
                .replace(Regex("[\\\\/:\\p{Cntrl}]"), "_").trim('.', ' ').takeLast(120).ifEmpty { "shared" }
            val known = MimeTypeMap.getSingleton().getExtensionFromMimeType(type)
            if ('.' !in name && known != null) name += ".$known"
            var file = File(dir, name)
            val photo = type.startsWith("image/") && type !in setOf("image/png", "image/jpeg", "image/gif", "image/webp")
            if (photo && Build.VERSION.SDK_INT >= 28) { // HEIC and the like: as JPEG
                file = File(dir, name.substringBeforeLast('.') + ".jpg")
                val bitmap = ImageDecoder.decodeBitmap(ImageDecoder.createSource(app.contentResolver, uri)) { d, info, _ ->
                    d.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
                    val big = maxOf(info.size.width, info.size.height)
                    if (big > 4096) d.setTargetSize(maxOf(1, info.size.width * 4096 / big), maxOf(1, info.size.height * 4096 / big))
                }
                file.outputStream().use { bitmap.compress(Bitmap.CompressFormat.JPEG, 90, it) }
            } else {
                app.contentResolver.openInputStream(uri)!!.use { from ->
                    file.outputStream().use { to ->
                        val part = ByteArray(65536)
                        var size = 0L
                        while (size <= MOST_BYTES) { // one part too many: the app says that it is too large
                            val n = from.read(part)
                            if (n < 0) break
                            to.write(part, 0, n)
                            size += n
                        }
                    }
                }
            }
            mapOf("path" to file.path, "name" to file.name)
        }
    } catch (e: Exception) { // whatever the other app does wrong: the rest still arrives
        null
    }

    /** Offers the agents in the share sheet, and on a long press on the app's icon. */
    fun agents(app: Context, list: List<Map<String, Any?>>) = io.execute {
        try {
            val now = list.take(min(8, ShortcutManagerCompat.getMaxShortcutCountPerActivity(app))).mapIndexed { i, a -> shortcut(app, a, i) }
            val old = ShortcutManagerCompat.getShortcuts(app, ShortcutManagerCompat.FLAG_MATCH_DYNAMIC or ShortcutManagerCompat.FLAG_MATCH_CACHED)
                .map { it.id }.filter { id -> now.none { it.id == id } }
            if (old.isNotEmpty()) ShortcutManagerCompat.removeLongLivedShortcuts(app, old)
            ShortcutManagerCompat.setDynamicShortcuts(app, now)
        } catch (e: RuntimeException) {
            // Refused for now (too many changes, or the phone is locked). The next change tries again.
        }
    }

    /** Something was sent to this agent: the system puts those that are used most first. */
    fun used(app: Context, id: String) = io.execute {
        try {
            ShortcutManagerCompat.reportShortcutUsed(app, PREFIX + id)
        } catch (e: RuntimeException) {
            // As above.
        }
    }

    private fun shortcut(app: Context, a: Map<String, Any?>, rank: Int): ShortcutInfoCompat {
        val id = PREFIX + a["id"]
        val label = (a["label"] as? String)?.takeIf { it.isNotBlank() } ?: "${a["id"]}"
        val icon = IconCompat.createWithAdaptiveBitmap(face(label, a["picture"] as? ByteArray, (a["color"] as? Number)?.toInt() ?: Color.DKGRAY))
        val open = Intent(Intent.ACTION_VIEW, null, app, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP).putExtra(MainActivity.PAGE, a["page"] as? String)
        return ShortcutInfoCompat.Builder(app, id).setShortLabel(label).setLongLived(true).setCategories(setOf(CATEGORY)).setRank(rank)
            .setIcon(icon).setPerson(Person.Builder().setKey(id).setName(label).setIcon(icon).build()).setIntent(open).build()
    }

    /** The agent's picture, or its first letter. The system cuts a shape out of the middle two thirds. */
    private fun face(label: String, picture: ByteArray?, color: Int): Bitmap {
        val size = 432
        val out = Bitmap.createBitmap(size, size, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(out)
        canvas.drawColor(color or (0xFF shl 24))
        val photo = picture?.let { BitmapFactory.decodeByteArray(it, 0, it.size) }
        if (photo != null) {
            canvas.drawBitmap(photo, null, Rect(size / 6, size / 6, size * 5 / 6, size * 5 / 6), Paint(Paint.FILTER_BITMAP_FLAG))
        } else {
            val p = Paint(Paint.ANTI_ALIAS_FLAG).apply { this.color = Color.WHITE; textSize = size * .3f; textAlign = Paint.Align.CENTER; isFakeBoldText = true }
            canvas.drawText(label.take(1).uppercase(), size / 2f, size / 2f - (p.ascent() + p.descent()) / 2, p)
        }
        return out
    }

    /** Copies of an earlier run that nobody picked up. */
    fun tidy(app: Context) = io.execute { File(app.cacheDir, "shared").deleteRecursively() }
}
