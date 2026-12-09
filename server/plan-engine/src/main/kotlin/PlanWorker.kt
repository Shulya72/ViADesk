package party.shulya.freewrite

fun main() {
    val scope = js("self")
    var page: PdfVector.Page? = null
    scope.onmessage = { event: dynamic ->
        val request = event.data
        val result = js("({})")
        try {
            when (request.op as String) {
                "load" -> {
                    val bytes = request.bytes
                    val loaded = PdfVector.read(js("new Int8Array(bytes)").unsafeCast<ByteArray>(), request.page as Int)
                    page = loaded
                    result.layers = PlanElements.layers(loaded).map { layer ->
                        val item = js("({})")
                        item.name = layer.name
                        item.count = layer.count
                        item.auto = layer.auto
                        item.role = layer.role.name
                        item
                    }.toTypedArray()
                    result.pathCount = loaded.paths.size
                }
                "find" -> {
                    val loaded = checkNotNull(page)
                    val crop = FloatArray(4) { (request.crop[it] as Double).toFloat() }
                    val enabled = (request.layers as Array<String>).toSet()
                    val use = loaded.layers.keys.associateWith { it in enabled }
                    val found = PlanElements.find(loaded, request.mode as Int, crop, use)
                    result.elements = found.elements.map { element ->
                        val item = js("({})")
                        item.outer = element.outer.toTypedArray()
                        item.holes = element.holes.map { it.toTypedArray() }.toTypedArray()
                        item
                    }.toTypedArray()
                    result.seams = found.seams.map { it.toTypedArray() }.toTypedArray()
                    result.message = found.message
                }
                else -> error("Неизвестная операция")
            }
        } catch (exception: Throwable) {
            result.error = exception.message ?: "Не удалось прочитать линии PDF"
        }
        scope.postMessage(result)
    }
}
