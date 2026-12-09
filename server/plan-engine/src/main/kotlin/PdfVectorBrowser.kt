package party.shulya.freewrite

internal class PdfByteOutput(initial: Int = 32) {
    private var bytes = ByteArray(initial.coerceAtLeast(1))
    private var size = 0

    fun write(value: Int) {
        if (size == bytes.size) bytes = bytes.copyOf(bytes.size * 2)
        bytes[size++] = value.toByte()
    }

    fun write(source: ByteArray) {
        val needed = size + source.size
        if (needed > bytes.size) bytes = bytes.copyOf(maxOf(needed, bytes.size * 2))
        source.copyInto(bytes, size)
        size = needed
    }

    fun toByteArray(): ByteArray = bytes.copyOf(size)
}

internal fun pdfLatin1(bytes: ByteArray, start: Int = 0, length: Int = bytes.size - start): String =
    CharArray(length) { (bytes[start + it].toInt() and 255).toChar() }.concatToString()

internal fun pdfUtf16Be(bytes: ByteArray, start: Int): String =
    CharArray((bytes.size - start) / 2) { index ->
        val offset = start + index * 2
        (((bytes[offset].toInt() and 255) shl 8) or (bytes[offset + 1].toInt() and 255)).toChar()
    }.concatToString()

internal fun inflatePdf(src: ByteArray): ByteArray {
    val api = js("self.fflate")
    val input = js("new Uint8Array(src.buffer, src.byteOffset, src.byteLength)")
    val out = runCatching { api.unzlibSync(input) }.getOrNull()
        ?: runCatching { api.inflateSync(input) }.getOrNull()
        ?: return ByteArray(0)
    return js("new Int8Array(out.buffer, out.byteOffset, out.byteLength)").unsafeCast<ByteArray>()
}
