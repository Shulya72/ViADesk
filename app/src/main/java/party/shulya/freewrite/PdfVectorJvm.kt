package party.shulya.freewrite

import java.io.ByteArrayOutputStream
import java.io.File
import java.util.zip.Inflater

internal typealias PdfByteOutput = ByteArrayOutputStream

fun PdfVector.read(file: File, index: Int): PdfVector.Page = read(file.readBytes(), index)

internal fun pdfLatin1(bytes: ByteArray, start: Int = 0, length: Int = bytes.size - start): String =
    String(bytes, start, length, Charsets.ISO_8859_1)

internal fun pdfUtf16Be(bytes: ByteArray, start: Int): String =
    String(bytes, start, bytes.size - start, Charsets.UTF_16BE)

internal fun inflatePdf(src: ByteArray): ByteArray {
    fun run(nowrap: Boolean): ByteArray {
        val inf = Inflater(nowrap)
        inf.setInput(src)
        val out = ByteArrayOutputStream(src.size * 4)
        val buf = ByteArray(64 * 1024)
        try {
            while (!inf.finished()) {
                val n = inf.inflate(buf)
                if (n > 0) out.write(buf, 0, n)
                else if (inf.needsInput() || inf.needsDictionary()) break
            }
        } finally { inf.end() }
        return out.toByteArray()
    }
    val a = runCatching { run(false) }.getOrNull()
    if (a != null && a.isNotEmpty()) return a
    return runCatching { run(true) }.getOrDefault(ByteArray(0))
}
