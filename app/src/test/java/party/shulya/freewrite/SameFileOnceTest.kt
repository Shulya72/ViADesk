package party.shulya.freewrite

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import java.io.File
import java.util.UUID

/**
 * 0.32.6 — одинаковый файл хранится один раз (Владимир, 08.12.2026: «В хранилище картинок нет места»). На сервере было
 * 899 МБ, из них разных файлов — 247 МБ: один PDF-альбом чертежей под многими таблицами лежал копией под каждой.
 * Приложение присылает отпечаток файла (sha) — сервер не загружает копию; PDF листа называется по содержимому —
 * тот же альбом под другой таблицей не копируется и на планшете; удаление доски не трогает PDF, нужный другой доске.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class SameFileOnceTest {

    private val ctx get() = RuntimeEnvironment.getApplication()
    private val dir get() = File(ctx.filesDir, "note_images").apply { mkdirs() }

    @Test
    fun sameContentUnderOtherNameIsNotUploadedAgain() {
        val t = FakeServer()
        val board = UUID.randomUUID().toString()
        val c = t.call(org.json.JSONObject().put("op", "create").put("board", board).put("title", "Доска").put("device", "vlad01"))
        val key = c.getString("key")
        val bytes = ByteArray(Remote.CHUNK * 2 + 300) { (it * 7 % 253).toByte() }
        val a = File(dir, "a-" + UUID.randomUUID() + ".pdf").apply { writeBytes(bytes) }
        val b = File(dir, "b-" + UUID.randomUUID() + ".pdf").apply { writeBytes(bytes) }
        Remote.uploadImage(t, board, key, a)
        assertEquals(3, t.partsUploaded)
        Remote.uploadImage(t, board, key, b)
        assertEquals("копия не загружалась", 3, t.partsUploaded)
        assertEquals(1, t.sameHits)
        val back = File(dir, "back-" + UUID.randomUUID())
        Remote.downloadImage(t, board, key, b.name, back)
        assertArrayEquals(bytes, back.readBytes())
        // Другой файл — загружается как обычно.
        val other = File(dir, "c-" + UUID.randomUUID() + ".jpg").apply { writeBytes(byteArrayOf(1, 2, 3)) }
        Remote.uploadImage(t, board, key, other)
        assertEquals(4, t.partsUploaded)
    }

    @Test
    fun samePdfUnderTwoTablesIsOneFile() {
        val pdf = File(ctx.cacheDir, "album.pdf").apply { writeBytes(PlanElementsTest.pdf(PlanElementsTest.WALLS, PlanElementsTest.WALL_LAYERS)) }
        val (n1, fresh1) = BoardPdf.keepCopy(pdf, dir)
        val (n2, fresh2) = BoardPdf.keepCopy(File(ctx.cacheDir, "album-again.pdf").apply { writeBytes(pdf.readBytes()) }, dir)
        assertEquals(n1, n2)
        assertTrue(fresh1)
        assertFalse("второй раз файл уже есть — не новый", fresh2)
        assertTrue(n1.startsWith("pdf-") && n1.endsWith(".pdf") && BoardShare.isSafeImageName(n1))
        assertArrayEquals(pdf.readBytes(), File(dir, n1).readBytes())
        val (n3, _) = BoardPdf.keepCopy(File(ctx.cacheDir, "other.pdf").apply { writeBytes(pdf.readBytes() + byteArrayOf(10)) }, dir)
        assertTrue("другой PDF — другое имя", n3 != n1)
        assertFalse(File(dir, "$n1.tmp").exists())
    }

    @Test
    fun deletingBoardKeepsPdfOtherBoardUses() {
        val store = BoardStore(ctx)
        val pdf = File(ctx.cacheDir, "album.pdf").apply { writeBytes(PlanElementsTest.pdf(PlanElementsTest.WALLS, PlanElementsTest.WALL_LAYERS)) }
        val (shared, _) = BoardPdf.keepCopy(pdf, dir)
        val own = "own-" + UUID.randomUUID() + ".jpg"
        File(dir, own).writeBytes(byteArrayOf(1, 2, 3))
        fun boardWith(vararg files: String): Board = Board.create("Доска").also { b ->
            val t = BoardTable(x = 0f, y = 0f, scale = 1f, title = "КЖ 7.1.3")
            for (f in files) t.sheets += PlanSheet(f, 100, 100).also { if (f.endsWith(".pdf")) it.pdf = f }
            b.tables += t
            store.save(b)
        }
        val one = boardWith(own, shared)
        val two = boardWith(shared)
        store.delete(one.id)
        assertFalse("своя картинка удалена", File(dir, own).exists())
        assertTrue("PDF нужен второй доске — остался", File(dir, shared).exists())
        store.delete(two.id)
        assertFalse("теперь PDF никому не нужен", File(dir, shared).exists())
    }
}
