package party.shulya.freewrite

import android.util.Base64
import org.json.JSONArray
import org.json.JSONObject

/**
 * Сервер общей доски в памяти — те же правила, что у server/index.py (поздняя правка побеждает,
 * у каждой принятой правки свой номер seq, pull по 500 / 2 МБ, картинки частями).
 */
class FakeServer : SyncTransport {
    class Obj(val id: String, val rev: String, val kind: String, val deleted: Boolean, val body: String, val seq: Long, val author: String = "")
    /** Запись журнала (0.28.3): прежняя версия предмета и кто её заменил. */
    class H(val at: Long, val id: String, val rev: String, val kind: String, val body: String, val author: String,
            val byRev: String, val byAuthor: String, val byDeleted: Boolean)
    class B(val id: String, val key: String, var title: String, val invite: String, val owner: String = "") {
        var seq = 0L
        val objs = HashMap<String, Obj>()
        val hist = ArrayList<H>()
    }
    /** Часы сервера для журнала (в проверках можно подвинуть). */
    var clock = System.currentTimeMillis()

    val boards = HashMap<String, B>()
    val invites = HashMap<String, String>()
    val images = HashMap<String, Pair<Int, Long>>()
    val parts = HashMap<String, ByteArray>()
    /** Отпечатки файлов (0.32.6): имя → sha; копий без загрузки — сколько раз. */
    val shas = HashMap<String, String>()
    var sameHits = 0
    /** Частей картинок, загруженных на самом деле. */
    var partsUploaded = 0
    var calls = 0
    var offline = false
    /** Шаблоны таблиц команды (0.32.2): номер → (rev, данные, удалён, автор). */
    class Tpl(val id: String, val rev: String, val body: String, val deleted: Boolean, val author: String)
    val templates = LinkedHashMap<String, Tpl>()

    private fun tplJson(t: Tpl): JSONObject = JSONObject().put("id", t.id).put("rev", t.rev).put("deleted", t.deleted).apply {
        if (!t.deleted) put("body", t.body)
        if (t.author.isNotEmpty()) put("a", t.author)
    }

    private fun err(status: Int, code: String, msg: String): Nothing = throw SyncException(status, code, msg)

    private fun auth(r: JSONObject): B {
        val b = boards[r.optString("board")] ?: err(404, "no_board", "Доски нет на сервере")
        if (b.key != r.optString("key")) err(403, "bad_key", "Нет доступа к доске")
        return b
    }

    override fun call(req: JSONObject): JSONObject {
        calls++
        if (offline) throw java.io.IOException("нет сети")
        val r = JSONObject(req.toString()) // как по сети: только JSON
        return when (r.getString("op")) {
            "ping" -> JSONObject().put("ok", true).put("api", 1)
            "tpl_list" -> JSONObject().put("templates", JSONArray().apply { templates.values.forEach { put(tplJson(it)) } })
            "tpl_put" -> {
                val id = r.getString("id")
                if (!id.startsWith("u:")) err(400, "bad_id", "Неверное поле id")
                val rev = r.getString("rev")
                val old = templates[id]
                if (old != null && old.rev >= rev) return JSONObject().put("ok", false).put("current", tplJson(old))
                val deleted = r.optBoolean("deleted")
                val body = if (deleted) "" else r.getString("body")
                if (!deleted && JSONObject(body).optString("id") != id) err(400, "bad_body", "Шаблон повреждён")
                templates[id] = Tpl(id, rev, body, deleted, r.optString("author"))
                JSONObject().put("ok", true)
            }
            "create" -> {
                val id = r.getString("board")
                val dev = r.optString("device")
                boards[id]?.let { old ->
                    if (dev.isNotEmpty() && old.owner == dev)
                        return JSONObject().put("board", id).put("key", old.key).put("invite", old.invite).put("seq", old.seq).put("again", true)
                    err(409, "exists", "Доска уже есть на сервере")
                }
                val invite = "WXYZ" + "%04d".format(boards.size).map { "ABCDEFGHJK"[it - '0'] }.joinToString("")
                val b = B(id, "key-" + id.take(8), r.optString("title"), invite, dev)
                boards[id] = b
                invites[invite] = id
                JSONObject().put("board", id).put("key", b.key).put("invite", invite).put("seq", 0)
            }
            "join" -> {
                val code = r.getString("invite").uppercase().replace("-", "").replace(" ", "")
                val b = invites[code]?.let { boards[it] } ?: err(404, "no_invite", "Код не найден — проверьте, нет ли опечатки")
                JSONObject().put("board", b.id).put("key", b.key).put("title", b.title).put("invite", b.invite).put("seq", b.seq)
            }
            "push" -> {
                val b = auth(r)
                val a = r.getJSONArray("changes")
                require(a.length() <= 1000) { "больше 1000 правок" }
                var applied = 0
                val at = ++clock
                for (i in 0 until a.length()) {
                    val c = a.getJSONObject(i)
                    val id = c.getString("id")
                    val rev = c.getString("rev")
                    val old = b.objs[id]
                    if (old != null && rev <= old.rev) continue
                    b.seq++
                    val del = c.optInt("x") == 1
                    val body = if (del) "" else c.getString("d")
                    if (old != null && !old.deleted && old.body.isNotEmpty())
                        b.hist += H(at, id, old.rev, old.kind, old.body, old.author, rev, r.optString("author"), del)
                    b.objs[id] = Obj(id, rev, c.optString("k"), del, body, b.seq, r.optString("author"))
                    if (id == "~title" && !del) b.title = JSONObject(body).optString("title", b.title)
                    applied++
                }
                JSONObject().put("seq", b.seq).put("applied", applied).put("ignored", a.length() - applied)
            }
            "pull" -> {
                val b = auth(r)
                val since = r.optLong("since")
                val rows = b.objs.values.filter { it.seq > since }.sortedBy { it.seq }.take(500)
                val out = JSONArray()
                var size = 0
                var next = since
                for (o in rows) {
                    size += o.body.length + 96
                    if (out.length() > 0 && size > (2 shl 20)) break
                    val e = JSONObject().put("id", o.id).put("rev", o.rev).put("k", o.kind).put("s", o.seq)
                    if (o.author.isNotEmpty()) e.put("a", o.author)
                    if (o.deleted) e.put("x", 1) else e.put("d", o.body)
                    out.put(e)
                    next = o.seq
                }
                JSONObject().put("seq", b.seq).put("title", b.title).put("next", next).put("more", next < b.seq).put("changes", out)
            }
            "img_has" -> {
                auth(r)
                val f = r.getJSONArray("files")
                JSONObject().put("have", JSONArray((0 until f.length()).map { f.getString(it) }.filter { images.containsKey(it) }))
            }
            "img_put" -> {
                val b = auth(r)
                val name = r.getString("file")
                val part = r.getInt("part")
                val n = r.getInt("parts")
                if (part == 0 && images.containsKey(name)) return JSONObject().put("ok", true).put("exists", true)
                val sha = r.optString("sha")
                if (part == 0 && sha.isNotEmpty()) {
                    val same = shas.entries.firstOrNull { it.value == sha && images[it.key]?.second == r.getLong("size") }?.key
                    if (same != null) {
                        // Как сервер 0.32.6: копия под новым именем, без загрузки.
                        images[name] = images[same]!!
                        for (i in 0 until images[same]!!.first) parts["$name/$i"] = parts["$same/$i"]!!
                        shas[name] = sha
                        sameHits++
                        return JSONObject().put("ok", true).put("exists", true).put("same", true)
                    }
                }
                val raw = Base64.decode(r.getString("data"), Base64.NO_WRAP)
                require(raw.size <= Remote.CHUNK) { "часть больше 1 МБ" }
                parts["$name/$part"] = raw
                partsUploaded++
                if (part == n - 1) { images[name] = n to r.getLong("size"); if (sha.isNotEmpty()) shas[name] = sha }
                JSONObject().put("ok", true).also { b.hashCode() }
            }
            "img_get" -> {
                auth(r)
                val name = r.getString("file")
                val info = images[name] ?: err(404, "no_image", "Картинки нет на сервере")
                val raw = parts["$name/${r.optInt("part")}"]!!
                JSONObject().put("data", Base64.encodeToString(raw, Base64.NO_WRAP)).put("parts", info.first).put("size", info.second)
            }
            "history" -> {
                val b = auth(r)
                val before = r.optLong("before").takeIf { it > 0 } ?: Long.MAX_VALUE
                val limit = r.optInt("limit", 500)
                val skip = r.optJSONArray("skip")?.let { a -> (0 until a.length()).map { a.getString(it) }.toSet() } ?: emptySet()
                val rows = b.hist.filter { it.at < before && it.kind !in skip }
                    .sortedWith(compareByDescending<H> { it.at }.thenBy { it.id }).take(limit)
                val out = JSONArray()
                for (h in rows) out.put(JSONObject().put("id", h.id).put("rev", h.rev).put("k", h.kind).put("d", h.body)
                    .put("at", h.at).put("br", h.byRev).apply {
                        if (h.author.isNotEmpty()) put("a", h.author)
                        if (h.byAuthor.isNotEmpty()) put("by", h.byAuthor)
                        if (h.byDeleted) put("bx", 1)
                    })
                JSONObject().put("entries", out).put("more", rows.size >= limit).put("next", rows.lastOrNull()?.at ?: 0).put("days", 30)
            }
            else -> err(400, "bad_op", "Неизвестный запрос")
        }
    }
}
