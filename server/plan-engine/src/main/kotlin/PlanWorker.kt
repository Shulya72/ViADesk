package party.shulya.freewrite

fun main() {
    val scope = js("self")
    var page: PdfVector.Page? = null
    var ink = BooleanArray(0)
    var solid: BooleanArray? = null
    var closed = BooleanArray(0)
    var gap = -1
    var width = 0
    var height = 0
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
                    result.elements = exportElements(found.elements)
                    result.seams = found.seams.map { it.toTypedArray() }.toTypedArray()
                    result.message = found.message
                }
                "raster" -> {
                    width = request.width as Int
                    height = request.height as Int
                    val bytes = request.bytes
                    val luminance = js("new Int8Array(bytes)").unsafeCast<ByteArray>()
                    check(width > 0 && height > 0 && width <= 2048 && height <= 2048 && luminance.size == width * height)
                    ink = MagicFill.inkMask(luminance)
                    solid = null
                    gap = -1
                }
                "magic" -> {
                    check(ink.isNotEmpty())
                    val nextGap = (request.gap as Int).coerceIn(0, 32)
                    if (gap != nextGap) {
                        gap = nextGap
                        closed = MagicFill.dilate(ink, width, height, gap)
                    }
                    val found = MagicFill.find(ink, closed, width, height, request.x as Int, request.y as Int, gap, solid)
                    result.points = found.pts.toTypedArray()
                    result.leaked = found.leaked
                    result.reason = found.error
                }
                "brush" -> {
                    check(ink.isNotEmpty())
                    val mask = solid ?: MagicFill.solidMask(ink, width, height).also { solid = it }
                    result.pieces = MagicFill.brush(mask, width, height, floatValues(request.path), request.radius as Float)
                        .map { it.toTypedArray() }.toTypedArray()
                }
                "split", "erase" -> {
                    val path = floatValues(request.path)
                    val ratio = request.aspect as Float
                    result.changes = (request.elements as Array<dynamic>).mapNotNull { element ->
                        val outer = floatValues(element.outer)
                        val holes = (element.holes as Array<dynamic>).map { floatValues(it) }
                        val pieces = if (request.op == "split") PlanElements.split(outer, holes, ratio, path)
                            else PlanElements.erase(outer, holes, ratio, path, request.radius as Float)
                        if (pieces == null) null else {
                            val item = js("({})")
                            item.id = element.id
                            item.pieces = exportElements(pieces)
                            item
                        }
                    }.toTypedArray()
                }
                else -> error("Неизвестная операция")
            }
        } catch (exception: Throwable) {
            result.error = exception.message ?: "Не удалось прочитать линии PDF"
        }
        scope.postMessage(result)
    }
}


private fun floatValues(values: dynamic): FloatArray =
    FloatArray(values.length as Int) { (values[it] as Double).toFloat() }

private fun exportElements(elements: List<PlanElements.Element>): Array<dynamic> = elements.map { element ->
    val item = js("({})")
    item.outer = element.outer.toTypedArray()
    item.holes = element.holes.map { it.toTypedArray() }.toTypedArray()
    item
}.toTypedArray()
