"""
Сервер общей доски FreeWrite — Yandex Cloud Functions, Python 3.12.

Все запросы — POST с JSON {"op": "...", ...}, ответ — JSON. Ошибка — {"error": код, "message": текст}.

Доска на сервере — набор предметов: номер (id) → отметка правки (rev), вид, данные (строка JSON
предмета, как в приложении). Побеждает более поздняя правка: rev сравниваются как строки
(«гибридные часы» приложения, BoardSync). Удаление — тоже правка (deleted). У каждой принятой
правки свой номер seq по порядку — приложение спрашивает «что нового после seq N».

Доступ: доску создаёт приложение (create) и получает ключ доски и код-приглашение. Коллега вводит
код (join) и получает тот же ключ. Все остальные запросы — с номером доски и ключом.

Картинки — частями по 1 МБ в Object Storage (img_put / img_get), список готовых — img_has. Приложение (0.32.6) присылает
SHA-256 файла (sha): такой файл уже есть под другим именем — новое имя записывается копией, без загрузки и без места.

Журнал (0.28.3): каждая версия предмета, которую заменила более поздняя правка или удаление, хранится 30 дней
(history) — «Журнал изменений» в приложении показывает, кто что поменял или удалил, и возвращает прежнюю версию.

Сайт для руководства (FW-003): GET без op — страница просмотра (viewer.html). Код «только смотреть»
(view_link → view) даёт ключ, которым можно только читать доску и картинки (pull, info, img_has, img_get).

Шаблоны таблиц команды (0.32.2, Владимир: «сохранил как шаблон — при создании новой доски он есть в выборе таблиц»):
один общий список для всех, кто работает в приложении (tpl_list / tpl_put). Шаблон — номер «u:…», отметка правки rev
(как у предметов досок, побеждает более поздняя), данные (строка JSON шаблона, как в приложении), удалён ли. Удалённые
остаются отметкой — чтобы удаление дошло до всех устройств.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import unicodedata

from fw_errors import ApiError, forbidden, not_found

API_VERSION = 1
CHUNK = 1 << 20                     # часть картинки до base64
MAX_CHANGES = 1000                  # правок в одном запросе push
MAX_BODY = 512 * 1024               # данные одного предмета
MAX_PULL = 500                      # предметов в одном ответе pull
MAX_PULL_BYTES = 2 << 20            # данных в одном ответе pull
MAX_PARTS = 64                      # частей у одной картинки
MAX_IMAGE_SIZE = MAX_PARTS * CHUNK  # одна картинка — до 64 МБ
MAX_FILES = 500                     # имён в одном запросе img_has
MAX_HISTORY = 500                   # записей журнала в одном ответе
MAX_HISTORY_BYTES = 2 << 20         # данных журнала в одном ответе
MAX_BOARDS = int(os.environ.get("MAX_BOARDS", "300"))
MAX_OBJECTS = int(os.environ.get("MAX_OBJECTS", "200000"))
MAX_IMAGE_BYTES = int(os.environ.get("MAX_IMAGE_BYTES", str(900 << 20)))  # под лимит бакета 1 ГБ

BOARD_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
ID_RE = re.compile(r"^[A-Za-z0-9~_-]{1,64}$")
REV_RE = re.compile(r"^[0-9]{13}\.[0-9]{4}\.[A-Za-z0-9]{1,16}$")
DEVICE_RE = re.compile(r"^[A-Za-z0-9]{1,16}$")
FILE_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]{0,119}$")
# Вид предмета — латиница до 16 букв: новые виды из будущих версий приложения (раздел «frame» с 0.14,
# дальше — другие) проходят без обновления сервера; сервер их не разбирает, только хранит.
KIND_RE = re.compile(r"^[a-z]{0,16}$")
TPL_ID_RE = re.compile(r"^u:[A-Za-z0-9_-]{1,40}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_TEMPLATES = int(os.environ.get("MAX_TEMPLATES", "500"))  # шаблонов вместе с удалёнными
MAX_TPL_BODY = 64 * 1024                                      # данные одного шаблона
INVITE_ABC = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

_store = None
_blob = None


def store():
    """База (YDB). Создаётся один раз на экземпляр функции; в тестах подменяется."""
    global _store
    if _store is None:
        from fw_store import YdbStore
        _store = YdbStore(os.environ["YDB_ENDPOINT"], os.environ["YDB_DATABASE"])
    return _store


def blob():
    global _blob
    if _blob is None:
        from fw_blob import Blob
        _blob = Blob(os.environ["BUCKET"])
    return _blob


def now_ms() -> int:
    return int(time.time() * 1000)


# ---------------------------------------------------------------- разбор запроса

def _parse(event) -> dict:
    if not isinstance(event, dict):
        raise ApiError(400, "bad_request", "Неверный запрос")
    if "httpMethod" not in event:
        return event  # прямой вызов (integration=raw): событие — сам запрос
    if event.get("httpMethod") == "GET":
        q = event.get("queryStringParameters") or {}
        # Открыли адрес в браузере — страница сайта (её запросы — POST на этот же адрес).
        return {"op": q["op"]} if q.get("op") else {"op": "page"}
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode("utf-8")
    try:
        req = json.loads(body) if body else {}
    except ValueError:
        raise ApiError(400, "bad_json", "Запрос — не JSON")
    if not isinstance(req, dict):
        raise ApiError(400, "bad_request", "Неверный запрос")
    return req


def _reply(status: int, obj: dict) -> dict:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"},
        "body": json.dumps(obj, ensure_ascii=False, separators=(",", ":")),
        "isBase64Encoded": False,
    }


def _str(req: dict, name: str, pattern=None, required=True, limit=200) -> str:
    v = req.get(name)
    if v is None and not required:
        return ""
    if not isinstance(v, str) or len(v) > limit or (pattern is not None and not pattern.match(v)):
        raise ApiError(400, "bad_" + name, "Неверное поле " + name)
    return v


def _int(req: dict, name: str, lo: int, hi: int, default=None) -> int:
    v = req.get(name, default)
    if isinstance(v, bool) or not isinstance(v, int) or v < lo or v > hi:
        raise ApiError(400, "bad_" + name, "Неверное поле " + name)
    return v


def _board(req: dict):
    return _str(req, "board", BOARD_RE), _str(req, "key", limit=100)


def _device(req: dict) -> str:
    return _str(req, "device", DEVICE_RE, required=False) or "-"


def _check(board: dict, key: str) -> dict:
    if board is None:
        raise not_found()
    if not hmac.compare_digest(board["secret"].encode(), key.encode()):
        raise forbidden()
    return board


def _check_read(board: dict, key: str) -> dict:
    """Читать — ключом доски или ключом «только смотреть»."""
    if board is None:
        raise not_found()
    if hmac.compare_digest(board["secret"].encode(), key.encode()):
        return board
    vk = board.get("view_key") or ""
    if not vk or not hmac.compare_digest(vk.encode(), key.encode()):
        raise forbidden()
    return board


def _is_editor(board: dict, key: str) -> bool:
    return hmac.compare_digest(board["secret"].encode(), key.encode())


def _token(context) -> str:
    tok = getattr(context, "token", None) or {}
    t = tok.get("access_token") if isinstance(tok, dict) else None
    if not t:
        raise ApiError(500, "no_token", "У сервера нет доступа к хранилищу картинок")
    return t


# ---------------------------------------------------------------- запросы

def op_ping(req, ctx):
    return {"ok": True, "api": API_VERSION, "time": now_ms()}


def _new_invite() -> str:
    return "".join(secrets.choice(INVITE_ABC) for _ in range(8))


def normalize_invite(code: str) -> str:
    c = re.sub(r"[\s-]", "", code.upper()).replace("0", "O").replace("1", "I")
    return c


def op_create(req, ctx):
    """Выложить доску на сервер: ключ доски и код-приглашение для коллег."""
    b = _str(req, "board", BOARD_RE)
    title = _str(req, "title", required=False, limit=200)
    device = _device(req)
    st = store()
    existing = st.get_board(b)
    if existing is not None:
        # Тот же планшет, что выкладывал доску (ответ мог потеряться), — вернуть его же ключ и код.
        if device != "-" and existing.get("owner") == device:
            return {"board": b, "key": existing["secret"], "invite": existing["invite"],
                    "seq": existing["seq"], "again": True}
        raise ApiError(409, "exists", "Доска уже есть на сервере")
    if st.count_boards() >= MAX_BOARDS:
        raise ApiError(507, "full", "На сервере нет места для новых досок")
    key = secrets.token_urlsafe(18)
    for _ in range(5):
        invite = _new_invite()
        if st.find_invite(invite) is None:
            break
    else:
        raise ApiError(500, "invite", "Не удалось придумать код-приглашение")
    if not st.create_board(b, key, title, invite, device, now_ms()):
        raise ApiError(409, "exists", "Доска уже есть на сервере")
    return {"board": b, "key": key, "invite": invite, "seq": 0}


def op_join(req, ctx):
    """Код-приглашение → доска и её ключ."""
    code = normalize_invite(_str(req, "invite", limit=40))
    if len(code) != 8:
        raise ApiError(404, "no_invite", "Код не найден — проверьте, нет ли опечатки")
    st = store()
    b = st.find_invite(code)
    board = st.get_board(b) if b else None
    if board is None:
        if st.find_view(code):
            raise ApiError(403, "view_only", "Это код только для просмотра — откройте доску на сайте")
        raise ApiError(404, "no_invite", "Код не найден — проверьте, нет ли опечатки")
    return {"board": board["board_id"], "key": board["secret"], "title": board["title"],
            "invite": board["invite"], "seq": board["seq"]}


def op_info(req, ctx):
    b, key = _board(req)
    board = _check_read(store().get_board(b), key)
    out = {"board": b, "title": board["title"], "seq": board["seq"], "objects": board["n_objects"]}
    if _is_editor(board, key):
        out["invite"] = board["invite"]  # код для коллег (с правом править) — только тем, у кого ключ доски
    else:
        out["view"] = True
    return out


def _ensure_view(st, board):
    if board.get("view_code") and board.get("view_key"):
        return board["view_code"], board["view_key"]
    for _ in range(5):
        code = _new_invite()
        if st.find_invite(code) is None and st.find_view(code) is None:
            return st.set_view(board["board_id"], board["secret"], code, secrets.token_urlsafe(18))
    raise ApiError(500, "invite", "Не удалось придумать код")


def op_view_link(req, ctx):
    """Код «только смотреть» для сайта (руководству): создаётся один раз, потом — тот же."""
    b, key = _board(req)
    st = store()
    board = _check(st.get_board(b), key)
    code, _ = _ensure_view(st, board)
    return {"board": b, "code": code}


def _view_response(board, key):
    return {"board": board["board_id"], "key": key, "title": board["title"],
            "seq": board["seq"], "view": True}


def op_view(req, ctx):
    """Код «только смотреть» → доска и ключ для чтения."""
    code = normalize_invite(_str(req, "code", limit=40))
    st = store()
    b = st.find_view(code) if len(code) == 8 else None
    board = st.get_board(b) if b else None
    if board is None or not board.get("view_key"):
        raise ApiError(404, "no_view", "Код не найден — проверьте, нет ли опечатки")
    return dict(_view_response(board, board["view_key"]), code=board["view_code"])


def op_web_view(req, ctx):
    """На сайте оба вида ссылки открывают доску с ключом только для чтения."""
    try:
        return op_view(req, ctx)
    except ApiError as err:
        if err.code != "no_view":
            raise
    code = normalize_invite(_str(req, "code", limit=40))
    st = store()
    b = st.find_invite(code) if len(code) == 8 else None
    board = st.get_board(b) if b else None
    if board is None:
        raise ApiError(404, "no_view", "Код не найден — проверьте, нет ли опечатки")
    view_code, key = _ensure_view(st, board)
    return dict(_view_response(board, key), code=view_code)


# Веб-аккаунт: один пароль для имени профиля, доступ к доскам выдаётся из приложения.
def _author_login(name):
    return " ".join(unicodedata.normalize("NFKC", name).split()).casefold()


def _password_digest(password, salt):
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()


def _web_password(req):
    password = _str(req, "password", limit=128)
    if len(password) < 8:
        raise ApiError(400, "password_short", "Пароль должен содержать не менее 8 символов")
    return password


def op_web_enroll(req, ctx):
    b, key = _board(req)
    st = store()
    _check(st.get_board(b), key)
    name = " ".join(_str(req, "name", limit=81).split())
    if not name:
        raise ApiError(400, "bad_name", "Укажите имя в профиле приложения")
    login = _author_login(name)
    password = _web_password(req)
    salt = secrets.token_hex(16)
    account = {"name": name, "salt": salt, "digest": _password_digest(password, salt), "boards": [b]}

    def add_board(existing):
        if existing is None:
            return account
        if not hmac.compare_digest(existing["digest"], _password_digest(password, existing["salt"])):
            raise ApiError(409, "name_in_use", "Для этого имени уже задан пароль. Введите тот же пароль.")
        if b not in existing["boards"]:
            return dict(existing, boards=existing["boards"] + [b])
        return existing

    st.update_web_account(login, add_board)
    return {"ok": True}


def _web_signature(account, payload):
    return hmac.new(bytes.fromhex(account["digest"]), b"viadesk-web-v1." + payload.encode(), hashlib.sha256).hexdigest()


def op_web_login(req, ctx):
    b = _str(req, "board", BOARD_RE)
    login = _author_login(_str(req, "name", limit=81))
    password = _web_password(req)
    st = store()
    account = st.get_web_account(login)
    salt = account["salt"] if account else "0" * 32
    digest = _password_digest(password, salt)
    if not account or not hmac.compare_digest(account["digest"], digest) or b not in account["boards"]:
        raise ApiError(403, "bad_login", "Проверьте имя, пароль и доступ к этой доске")
    board = st.get_board(b)
    if board is None:
        raise not_found()
    payload = base64.urlsafe_b64encode(json.dumps([login, b, now_ms() + 8 * 60 * 60 * 1000]).encode()).decode()
    return {"session": payload + "." + _web_signature(account, payload), "name": account["name"]}


def _web_editor(req):
    b = _str(req, "board", BOARD_RE)
    token = _str(req, "session", required=False, limit=4096)
    try:
        payload, signature = token.split(".", 1)
        login, board_id, expires = json.loads(base64.b64decode(payload, altchars=b"-_", validate=True))
        if not isinstance(login, str) or board_id != b or not isinstance(expires, int) or expires <= now_ms():
            raise ValueError()
    except (TypeError, ValueError):
        raise ApiError(403, "web_session", "Войдите для редактирования") from None
    st = store()
    account = st.get_web_account(login)
    if not account or b not in account["boards"] or not hmac.compare_digest(_web_signature(account, payload).encode(), signature.encode()):
        raise ApiError(403, "web_session", "Войдите для редактирования")
    board = st.get_board(b)
    if board is None:
        raise not_found()
    return board, account["name"]


def op_web_push(req, ctx):
    board, name = _web_editor(req)
    changes = _changes(req, check_base=True)
    for change in changes:
        if change["kind"] == "event" and not change["deleted"]:
            try:
                event = json.loads(change["body"])
                event["who"] = name
                change["body"] = json.dumps(event, ensure_ascii=False)
            except (ValueError, TypeError):
                raise ApiError(400, "bad_event", "Неверные данные истории") from None
    seq, applied = store().push(board["board_id"], board["secret"], changes, _device(req), now_ms(), MAX_OBJECTS, name)
    return {"seq": seq, "applied": applied, "ignored": len(changes) - applied}


def op_web_history(req, ctx):
    board, _ = _web_editor(req)
    return op_history(dict(req, key=board["secret"]), ctx)


def op_web_img_put(req, ctx):
    board, _ = _web_editor(req)
    name = _str(req, "file", FILE_RE, limit=120)
    prefix = "web-" + board["board_id"] + "-"
    if not re.fullmatch(re.escape(prefix) + r"[0-9a-f]{32}\.(?:jpg|png|pdf)", name):
        raise ApiError(400, "bad_file", "Неверное имя файла веб-загрузки")
    if _int(req, "part", 0, MAX_PARTS - 1) and name in store().images([name]):
        return {"ok": True, "exists": True}
    return op_img_put(dict(req, key=board["secret"]), ctx)


def _changes(req, check_base=False) -> list:
    items = req.get("changes")
    if not isinstance(items, list) or len(items) > MAX_CHANGES:
        raise ApiError(400, "bad_changes", "Неверный список правок")
    best = {}
    for c in items:
        if not isinstance(c, dict):
            raise ApiError(400, "bad_changes", "Неверный список правок")
        cid = _str(c, "id", ID_RE)
        rev = _str(c, "rev", REV_RE)
        deleted = bool(c.get("x"))
        kind = _str(c, "k", required=False, limit=16)
        if not KIND_RE.match(kind):
            raise ApiError(400, "bad_k", "Неизвестный вид предмета")
        body = "" if deleted else _str(c, "d", limit=MAX_BODY)
        prev = best.get(cid)
        if prev is None or rev > prev["rev"]:
            change = {"id": cid, "rev": rev, "kind": kind, "deleted": deleted, "body": body}
            if check_base:
                base = _str(c, "base", limit=35)
                if base and not REV_RE.fullmatch(base):
                    raise ApiError(400, "bad_base", "Неверная версия предмета")
                change["base"] = base
            best[cid] = change
    return list(best.values())


def op_push(req, ctx):
    """Отправить правки. Принимаются только более поздние, чем на сервере."""
    b, key = _board(req)
    changes = _changes(req)
    author = _str(req, "author", required=False, limit=80).strip()
    seq, applied = store().push(b, key, changes, _device(req), now_ms(), MAX_OBJECTS, author)
    return {"seq": seq, "applied": applied, "ignored": len(changes) - applied}


def op_pull(req, ctx):
    """Правки после seq since (по порядку). more — есть ещё, спросить с since = next."""
    b, key = _board(req)
    since = _int(req, "since", 0, 1 << 62, 0)
    limit = _int(req, "limit", 1, MAX_PULL, MAX_PULL)
    seq, title, rows = store().pull(b, key, since, limit)
    out = []
    size = 0
    nxt = since
    for r in rows:
        size += len(r["body"]) + 96
        if out and size > MAX_PULL_BYTES:
            break
        e = {"id": r["id"], "rev": r["rev"], "k": r["kind"], "s": r["seq"]}
        if r.get("author"):
            e["a"] = r["author"]
        if r["deleted"]:
            e["x"] = 1
        else:
            e["d"] = r["body"]
        out.append(e)
        nxt = r["seq"]
    # Нет новых правок — курсор остаётся. Если since > seq (доску на сервере пересоздали),
    # приложение увидит это и начнёт с нуля.
    return {"seq": seq, "title": title, "next": nxt, "more": nxt < seq, "changes": out}


def op_history(req, ctx):
    """
    Журнал: прежние версии предметов, от свежих к старым (время замены < before, 0 — сейчас). skip — виды, которые не нужны
    (штрихи). Одна отправка правок — записи с одним at: страница не режет её посередине (кроме огромной, больше страницы).
    Только с ключом доски (не «только смотреть»).
    """
    b, key = _board(req)
    before = _int(req, "before", 0, 1 << 62, 0) or (now_ms() + 1)
    limit = _int(req, "limit", 1, MAX_HISTORY, MAX_HISTORY)
    skip = req.get("skip") or []
    if not isinstance(skip, list) or len(skip) > 20 or not all(isinstance(k, str) and KIND_RE.match(k) for k in skip):
        raise ApiError(400, "bad_skip", "Неверное поле skip")
    rows = store().history(b, key, before, limit, skip)
    full = len(rows) >= limit
    out = []
    size = 0
    for r in rows:
        size += len(r["body"]) + 160
        if out and size > MAX_HISTORY_BYTES:
            full = True
            break
        out.append(r)
    nxt = out[-1]["at"] if out else 0
    if full and out and any(r["at"] != nxt for r in out):
        # Последнюю (неполную) отправку — целиком на следующей странице.
        out = [r for r in out if r["at"] != nxt]
        nxt = out[-1]["at"]
    entries = []
    for r in out:
        e = {"id": r["id"], "rev": r["rev"], "k": r["kind"], "d": r["body"], "at": r["at"], "br": r["by_rev"]}
        if r["author"]:
            e["a"] = r["author"]
        if r["by_author"]:
            e["by"] = r["by_author"]
        if r["by_deleted"]:
            e["bx"] = 1
        entries.append(e)
    return {"entries": entries, "more": full, "next": nxt, "days": 30}


def _files(req) -> list:
    files = req.get("files")
    if not isinstance(files, list) or len(files) > MAX_FILES:
        raise ApiError(400, "bad_files", "Неверный список картинок")
    for f in files:
        if not isinstance(f, str) or not FILE_RE.match(f):
            raise ApiError(400, "bad_files", "Неверное имя картинки")
    return files


def op_img_has(req, ctx):
    """Какие из картинок уже есть на сервере целиком."""
    b, key = _board(req)
    files = _files(req)
    st = store()
    _check_read(st.get_board(b), key)
    have = st.images(files)
    return {"have": sorted(have.keys())}


def op_img_put(req, ctx):
    """Часть картинки (до 1 МБ). Последняя часть — картинка готова."""
    b, key = _board(req)
    name = _str(req, "file", FILE_RE, limit=120)
    parts = _int(req, "parts", 1, MAX_PARTS)
    part = _int(req, "part", 0, parts - 1)
    size = _int(req, "size", 1, MAX_IMAGE_SIZE)
    sha = _str(req, "sha", SHA_RE, required=False, limit=64)
    try:
        raw = base64.b64decode(_str(req, "data", limit=CHUNK * 2), validate=True)
    except ValueError:
        raise ApiError(400, "bad_data", "Часть картинки повреждена")
    if not raw or len(raw) > CHUNK:
        raise ApiError(400, "bad_data", "Часть картинки слишком большая")
    st = store()
    _check(st.get_board(b), key)
    if part == 0:
        if name in st.images([name]):
            return {"ok": True, "exists": True}
        if sha:
            same = st.image_by_sha(sha)
            if same is not None and same["size"] == size:
                # Тот же файл под другим именем — копия без загрузки и без места.
                st.put_image(name, b, same["parts"], size, now_ms(), sha=sha, blob=same["key"])
                return {"ok": True, "exists": True, "same": True}
        if st.images_total() + size > MAX_IMAGE_BYTES:
            raise ApiError(507, "full", "В хранилище картинок нет места")
    blob().put("img/%s/%d" % (name, part), raw, _token(ctx))
    if part == parts - 1:
        st.put_image(name, b, parts, size, now_ms(), sha=sha)
    return {"ok": True}


def op_img_get(req, ctx):
    """Часть картинки (base64)."""
    b, key = _board(req)
    name = _str(req, "file", FILE_RE, limit=120)
    st = store()
    _check_read(st.get_board(b), key)
    info = st.images([name]).get(name)
    if info is None:
        raise ApiError(404, "no_image", "Картинки нет на сервере")
    part = _int(req, "part", 0, info["parts"] - 1, 0)
    raw = blob().get("img/%s/%d" % (info.get("key") or name, part), _token(ctx))
    return {"data": base64.b64encode(raw).decode("ascii"), "parts": info["parts"], "size": info["size"]}


def op_delete(req, ctx):
    """Убрать доску с сервера (вместе с её картинками, кроме нужных другим доскам). У всех на планшетах доска остаётся."""
    b, key = _board(req)
    st = store()
    _check(st.get_board(b), key)
    removed = st.delete_board(b, key)
    if removed:
        token = _token(ctx)
        for name, parts in removed:
            for p in range(parts):
                blob().delete("img/%s/%d" % (name, p), token)
    return {"ok": True, "images": len(removed)}


def _tpl_row(r: dict) -> dict:
    e = {"id": r["id"], "rev": r["rev"], "deleted": bool(r["deleted"]), "updated": r.get("updated") or 0}
    if not r["deleted"]:
        e["body"] = r["body"]
    if r.get("author"):
        e["a"] = r["author"]
    return e


def op_tpl_list(req, ctx):
    """Шаблоны таблиц команды — все, вместе с отметками удалённых."""
    return {"templates": [_tpl_row(r) for r in store().templates()]}


def op_tpl_put(req, ctx):
    """Сохранить или удалить шаблон. Более ранняя правка не принимается — в ответе то, что на сервере."""
    tid = _str(req, "id", TPL_ID_RE, limit=48)
    rev = _str(req, "rev", REV_RE, limit=40)
    device = _device(req)
    author = _str(req, "author", required=False, limit=80).strip()
    deleted = req.get("deleted") is True
    body = ""
    if not deleted:
        body = _str(req, "body", limit=MAX_TPL_BODY)
        try:
            j = json.loads(body)
        except ValueError:
            raise ApiError(400, "bad_body", "Шаблон повреждён")
        if not isinstance(j, dict) or j.get("id") != tid:
            raise ApiError(400, "bad_body", "Шаблон повреждён")
    ok, cur = store().put_template(tid, rev, body, deleted, device, author, now_ms(), MAX_TEMPLATES)
    out = {"ok": ok}
    if cur is not None:
        out["current"] = _tpl_row(cur)
    return out


OPS = {
    "ping": op_ping,
    "create": op_create,
    "join": op_join,
    "info": op_info,
    "push": op_push,
    "pull": op_pull,
    "img_has": op_img_has,
    "img_put": op_img_put,
    "img_get": op_img_get,
    "delete": op_delete,
    "view_link": op_view_link,
    "view": op_view,
    "web_view": op_web_view,
    "web_enroll": op_web_enroll,
    "web_login": op_web_login,
    "web_push": op_web_push,
    "web_history": op_web_history,
    "web_img_put": op_web_img_put,
    "history": op_history,
    "tpl_list": op_tpl_list,
    "tpl_put": op_tpl_put,
}

_PAGE = None


def _page() -> dict:
    """Страница сайта: один файл (разметка, оформление и код просмотра доски)."""
    global _PAGE
    if _PAGE is None:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "viewer.html"), encoding="utf-8") as f:
            _PAGE = f.read()
    return {
        "statusCode": 200,
        "headers": {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-cache",
                    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"},
        "body": _PAGE,
        "isBase64Encoded": False,
    }


def _web_asset(name):
    root = os.path.dirname(os.path.abspath(__file__))
    if name in ("board-editor.js", "plan-worker-bootstrap.js"):
        path, content_type = os.path.join(root, name), "text/javascript"
    elif name == "fflate.js":
        path, content_type = os.path.join(root, "node_modules", "fflate", "umd", "index.js"), "text/javascript"
    elif name in ("plan-worker.js", "kotlin-kotlin-stdlib.js"):
        path = os.path.join(root, "plan-engine", "build", "compileSync", "js", "main", "productionExecutable", "kotlin", name)
        content_type = "text/javascript"
    else:
        pdf = os.path.join(root, "node_modules", "pdfjs-dist")
        if name in ("pdf.min.mjs", "pdf.worker.min.mjs"):
            path, content_type = os.path.join(pdf, "build", name), "text/javascript"
        elif re.fullmatch(r"(?:cmaps|standard_fonts|wasm)/[A-Za-z0-9_.-]+\.(?:bcmap|pfb|ttf|wasm|js)", name):
            path, content_type = os.path.join(pdf, name), "application/octet-stream"
            if name.endswith(".wasm"):
                content_type = "application/wasm"
        else:
            raise ApiError(404, "no_asset", "Файл не найден")
    try:
        with open(path, "rb") as file:
            body = file.read()
    except FileNotFoundError:
        raise ApiError(404, "no_asset", "Файл не найден") from None
    return {"statusCode": 200, "headers": {"Content-Type": content_type, "Cache-Control": "no-cache",
            "X-Content-Type-Options": "nosniff"}, "body": base64.b64encode(body).decode("ascii"), "isBase64Encoded": True}


def handler(event, context):
    op = "?"
    try:
        if isinstance(event, dict) and event.get("httpMethod") == "GET":
            asset = (event.get("queryStringParameters") or {}).get("asset")
            if isinstance(asset, str):
                return _web_asset(asset)
        req = _parse(event)
        op = req.get("op") if isinstance(req.get("op"), str) else "?"
        if op == "page" and isinstance(event, dict) and event.get("httpMethod") == "GET":
            return _page()
        fn = OPS.get(op)
        if fn is None:
            raise ApiError(400, "bad_op", "Неизвестный запрос")
        return _reply(200, fn(req, context))
    except ApiError as e:
        return _reply(e.status, {"error": e.code, "message": e.message})
    except Exception as e:  # noqa: BLE001 — любая другая ошибка: в журнал функции, приложению — коротко
        print("ERROR op=%s %s: %s" % (op, type(e).__name__, e))
        return _reply(500, {"error": "server", "message": "Ошибка сервера (%s)" % type(e).__name__})
