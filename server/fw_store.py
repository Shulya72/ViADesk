"""
База доски — YDB (бессерверный режим). Таблицы создаются сами при первом запуске функции.

boards   — доска: ключ, название, код-приглашение, последний номер правки seq, число предметов;
invites  — код-приглашение → доска;
objects  — предметы досок (доска, id) → rev, вид, данные, удалён ли, seq; индекс по (доска, seq)
           для «что нового после seq»;
images   — готовые картинки: имя → доска, число частей, размер, SHA-256 содержимого (sha), где лежат части (blob).
           Одинаковый файл под другим именем (0.32.6: один PDF-альбом под многими таблицами) хранится один раз:
           у копии blob = имя картинки, чьи части в хранилище; пустой blob — части лежат под своим именем.
templates — шаблоны таблиц команды (0.32.2): номер → rev, данные, удалён ли; общий список для всех (отдельно от досок).
history  — журнал (0.28.3, Владимир: «журнал на сервере делай»): каждая версия предмета, которую заменила более поздняя
           правка или удаление, — с тем, кто и когда её заменил. Хранится 30 дней (TTL YDB), потом удаляется сама.
           Ключ (доска, время замены, id, rev) — свежие записи читаются подряд от конца.

Ответ YDB на один запрос — не больше 1000 строк, поэтому id в запросах идут пачками по 500,
а pull отдаёт не больше 500 предметов за раз.
"""
import hmac
import json

import ydb
import ydb.iam
import ydb.retries

from fw_errors import ApiError, busy, forbidden, not_found
from fw_journal import history_rows

TABLES = [
    ("boards", """
        CREATE TABLE boards (
            board_id Utf8, secret Utf8, title Utf8, invite Utf8,
            seq Uint64, n_objects Uint64, created Uint64, updated Uint64, owner Utf8,
            view_code Utf8, view_key Utf8,
            PRIMARY KEY (board_id)
        )"""),
    ("views", """
        CREATE TABLE views (
            code Utf8, board_id Utf8,
            PRIMARY KEY (code)
        )"""),
    ("invites", """
        CREATE TABLE invites (
            code Utf8, board_id Utf8,
            PRIMARY KEY (code)
        )"""),
    ("objects", """
        CREATE TABLE objects (
            board_id Utf8, id Utf8, rev Utf8, kind Utf8, deleted Bool, body Utf8, seq Uint64, device Utf8,
            author Utf8,
            PRIMARY KEY (board_id, id),
            INDEX idx_seq GLOBAL SYNC ON (board_id, seq)
        )"""),
    ("images", """
        CREATE TABLE images (
            name Utf8, board_id Utf8, parts Uint32, bytes Uint64, created Uint64,
            PRIMARY KEY (name)
        )"""),
    ("web_accounts", """
        CREATE TABLE web_accounts (
            login Utf8, data Utf8,
            PRIMARY KEY (login)
        )"""),
    ("templates", """
        CREATE TABLE templates (
            id Utf8, rev Utf8, body Utf8, deleted Bool, device Utf8, author Utf8, updated Uint64,
            PRIMARY KEY (id)
        )"""),
]

# Журнал — отдельно от TABLES: если YDB не создаст его, сервер работает дальше, просто без журнала.
HISTORY_DAYS = 30
HISTORY_DDL = """
    CREATE TABLE history (
        board_id Utf8, at Uint64, id Utf8, rev Utf8,
        kind Utf8, body Utf8, device Utf8, author Utf8,
        by_rev Utf8, by_device Utf8, by_author Utf8, by_deleted Bool,
        PRIMARY KEY (board_id, at, id, rev)
    )
    WITH (TTL = Interval("P%dD") ON at AS MILLISECONDS)""" % HISTORY_DAYS

Q_BOARD = """
DECLARE $b AS Utf8;
SELECT board_id, secret, title, invite, seq, n_objects, owner, view_code, view_key FROM boards WHERE board_id = $b;
"""
Q_COUNT_BOARDS = "SELECT COUNT(*) AS n FROM boards;"
Q_INVITE = """
DECLARE $c AS Utf8;
SELECT board_id FROM invites WHERE code = $c;
"""
Q_CREATE = """
DECLARE $b AS Utf8; DECLARE $secret AS Utf8; DECLARE $title AS Utf8; DECLARE $invite AS Utf8;
DECLARE $owner AS Utf8; DECLARE $now AS Uint64;
INSERT INTO boards (board_id, secret, title, invite, seq, n_objects, created, updated, owner)
VALUES ($b, $secret, $title, $invite, 0ul, 0ul, $now, $now, $owner);
INSERT INTO invites (code, board_id) VALUES ($invite, $b);
"""
Q_VIEW = """
DECLARE $c AS Utf8;
SELECT board_id FROM views WHERE code = $c;
"""
Q_VIEW_SET = """
DECLARE $b AS Utf8; DECLARE $c AS Utf8; DECLARE $k AS Utf8;
UPDATE boards SET view_code = $c, view_key = $k WHERE board_id = $b;
INSERT INTO views (code, board_id) VALUES ($c, $b);
"""
Q_REVS = """
DECLARE $b AS Utf8; DECLARE $ids AS List<Utf8>;
SELECT id, rev FROM objects WHERE board_id = $b AND id IN $ids;
"""
Q_OLD = """
DECLARE $b AS Utf8; DECLARE $ids AS List<Utf8>;
SELECT id, rev, kind, deleted, body, device, author FROM objects WHERE board_id = $b AND id IN $ids;
"""
Q_HISTORY_PUT = """
DECLARE $rows AS List<Struct<board_id: Utf8, at: Uint64, id: Utf8, rev: Utf8, kind: Utf8, body: Utf8, device: Utf8,
                             author: Utf8, by_rev: Utf8, by_device: Utf8, by_author: Utf8, by_deleted: Bool>>;
UPSERT INTO history SELECT * FROM AS_TABLE($rows);
"""
Q_HISTORY = """
DECLARE $b AS Utf8; DECLARE $before AS Uint64; DECLARE $skip AS List<Utf8>; DECLARE $n AS Uint64;
SELECT at, id, rev, kind, body, device, author, by_rev, by_device, by_author, by_deleted FROM history
WHERE board_id = $b AND at < $before AND kind NOT IN $skip
ORDER BY at DESC, id
LIMIT $n;
"""
Q_HISTORY_DELETE = """
DECLARE $b AS Utf8;
DELETE FROM history WHERE board_id = $b;
"""
Q_UPSERT = """
DECLARE $rows AS List<Struct<board_id: Utf8, id: Utf8, rev: Utf8, kind: Utf8, deleted: Bool,
                             body: Utf8, seq: Uint64, device: Utf8, author: Utf8>>;
UPSERT INTO objects SELECT * FROM AS_TABLE($rows);
"""
Q_BOARD_UPDATE = """
DECLARE $b AS Utf8; DECLARE $seq AS Uint64; DECLARE $n AS Uint64; DECLARE $now AS Uint64;
DECLARE $title AS Optional<Utf8>;
UPDATE boards SET seq = $seq, n_objects = $n, updated = $now, title = COALESCE($title, title)
WHERE board_id = $b;
"""
Q_PULL = """
DECLARE $b AS Utf8; DECLARE $s AS Uint64; DECLARE $n AS Uint64;
SELECT id, rev, kind, deleted, body, seq, author FROM objects VIEW idx_seq
WHERE board_id = $b AND seq > $s
ORDER BY seq
LIMIT $n;
"""
Q_IMAGES = """
DECLARE $names AS List<Utf8>;
SELECT name, parts, bytes, blob FROM images WHERE name IN $names;
"""
# Место считается по файлам в хранилище: копия (blob не пуст) места не занимает.
Q_IMAGES_TOTAL = 'SELECT SUM(bytes) AS total FROM images WHERE blob IS NULL OR blob = "";'
Q_IMAGE_SHA = """
DECLARE $sha AS Utf8;
SELECT name, parts, bytes, blob FROM images WHERE sha = $sha LIMIT 1;
"""
Q_WEB_ACCOUNT = """
DECLARE $login AS Utf8;
SELECT data FROM web_accounts WHERE login = $login;
"""
Q_WEB_ACCOUNT_PUT = """
DECLARE $login AS Utf8; DECLARE $data AS Utf8;
UPSERT INTO web_accounts (login, data) VALUES ($login, $data);
"""
Q_TEMPLATES = "SELECT id, rev, body, deleted, author, updated FROM templates;"
Q_TEMPLATE = """
DECLARE $id AS Utf8;
SELECT id, rev, body, deleted, author, updated FROM templates WHERE id = $id;
"""
Q_TEMPLATES_COUNT = "SELECT COUNT(*) AS n FROM templates;"
Q_TEMPLATE_PUT = """
DECLARE $id AS Utf8; DECLARE $rev AS Utf8; DECLARE $body AS Utf8; DECLARE $deleted AS Bool;
DECLARE $device AS Utf8; DECLARE $author AS Utf8; DECLARE $now AS Uint64;
UPSERT INTO templates (id, rev, body, deleted, device, author, updated)
VALUES ($id, $rev, $body, $deleted, $device, $author, $now);
"""
Q_IMAGE_PUT = """
DECLARE $name AS Utf8; DECLARE $b AS Utf8; DECLARE $parts AS Uint32; DECLARE $bytes AS Uint64;
DECLARE $now AS Uint64; DECLARE $sha AS Utf8; DECLARE $blob AS Utf8;
UPSERT INTO images (name, board_id, parts, bytes, created, sha, blob) VALUES ($name, $b, $parts, $bytes, $now, $sha, $blob);
"""
Q_BOARD_IMAGES = """
DECLARE $b AS Utf8;
SELECT name, parts, blob FROM images WHERE board_id = $b;
"""
# Копии чужих досок, которые ссылаются на файлы удаляемой доски (тогда файл остаётся — за их доской).
Q_IMAGE_COPIES = """
DECLARE $b AS Utf8; DECLARE $names AS List<Utf8>;
SELECT name, board_id, blob FROM images WHERE blob IN $names AND board_id != $b;
"""
Q_IMAGE_REOWN = """
DECLARE $rows AS List<Struct<name: Utf8, board_id: Utf8>>;
UPDATE images ON SELECT * FROM AS_TABLE($rows);
"""
Q_DELETE = """
DECLARE $b AS Utf8; DECLARE $invite AS Utf8;
DELETE FROM images WHERE board_id = $b;
DELETE FROM objects WHERE board_id = $b;
DELETE FROM invites WHERE code = $invite;
DELETE FROM views WHERE board_id = $b;
DELETE FROM boards WHERE board_id = $b;
"""

# Не больше 4 повторов и коротких пауз: функция должна ответить за 20 с; «занят» — пусть приложение
# повторит позже само.
RETRY = ydb.RetrySettings(
    max_retries=4,
    slow_backoff_settings=ydb.retries.BackoffSettings(ceiling=3, slot_duration=0.5),
)


def can_read(b: dict, key: str) -> bool:
    """Читать доску можно ключом доски или ключом «только смотреть» (сайт для руководства)."""
    if hmac.compare_digest(b["secret"].encode(), key.encode()):
        return True
    vk = b.get("view_key") or ""
    return bool(vk) and hmac.compare_digest(vk.encode(), key.encode())


def _title_of(changes):
    """Новое название доски, если среди правок есть «~title»."""
    for c in changes:
        if c["id"] == "~title" and not c["deleted"]:
            try:
                t = json.loads(c["body"]).get("title")
                if isinstance(t, str):
                    return t[:200]
            except (ValueError, AttributeError):
                pass
    return None


class YdbStore:
    def __init__(self, endpoint: str, database: str):
        self.database = database
        self.driver = ydb.Driver(endpoint=endpoint, database=database,
                                 credentials=ydb.iam.MetadataUrlCredentials())
        self.driver.wait(fail_fast=True, timeout=10)
        self.pool = ydb.SessionPool(self.driver, size=4)
        self.history_ok = False
        self._ensure_schema()

    # ------------------------------------------------------------ служебное

    def _run(self, fn):
        try:
            return self.pool.retry_operation_sync(fn, RETRY)
        except (ydb.Overloaded, ydb.Unavailable) as e:
            print("YDB busy: %s" % e)
            raise busy()

    def _ensure_schema(self):
        def fn(session):
            for name, ddl in TABLES:
                try:
                    session.describe_table("%s/%s" % (self.database, name))
                except (ydb.SchemeError, ydb.NotFound):
                    print("create table %s" % name)
                    session.execute_scheme(ddl)
            # 0.11: автор правки — в таблицах, созданных раньше, добавить колонку.
            d = session.describe_table("%s/objects" % self.database)
            if "author" not in [c.name for c in d.columns]:
                print("add column objects.author")
                session.execute_scheme("ALTER TABLE objects ADD COLUMN author Utf8;")
            # Сайт (FW-003): код и ключ «только смотреть».
            d = session.describe_table("%s/boards" % self.database)
            names = [c.name for c in d.columns]
            for col in ("view_code", "view_key"):
                if col not in names:
                    print("add column boards.%s" % col)
                    session.execute_scheme("ALTER TABLE boards ADD COLUMN %s Utf8;" % col)
            # 0.32.6: одинаковые файлы — один раз (sha содержимого, blob — где лежат части).
            d = session.describe_table("%s/images" % self.database)
            names = [c.name for c in d.columns]
            for col in ("sha", "blob"):
                if col not in names:
                    print("add column images.%s" % col)
                    session.execute_scheme("ALTER TABLE images ADD COLUMN %s Utf8;" % col)
        self._run(fn)

        def hist(session):
            try:
                session.describe_table("%s/history" % self.database)
            except (ydb.SchemeError, ydb.NotFound):
                print("create table history")
                session.execute_scheme(HISTORY_DDL)
        try:
            self._run(hist)
            self.history_ok = True
        except Exception as e:  # noqa: BLE001 — без журнала доска работает как раньше
            print("history table unavailable: %s: %s" % (type(e).__name__, e))

    def _read(self, query: str, params: dict):
        def fn(session):
            q = session.prepare(query)
            return session.transaction(ydb.OnlineReadOnly()).execute(q, params, commit_tx=True)
        return self._run(fn)

    @staticmethod
    def _board_row(r):
        return {"board_id": r.board_id, "secret": r.secret, "title": r.title or "", "invite": r.invite,
                "seq": r.seq or 0, "n_objects": r.n_objects or 0, "owner": r.owner or "",
                "view_code": r.view_code or "", "view_key": r.view_key or ""}

    # ------------------------------------------------------------ доски

    def get_board(self, board_id: str):
        rows = self._read(Q_BOARD, {"$b": board_id})[0].rows
        return self._board_row(rows[0]) if rows else None

    def count_boards(self) -> int:
        rows = self._read(Q_COUNT_BOARDS, {})[0].rows
        return rows[0].n if rows else 0

    def find_invite(self, code: str):
        rows = self._read(Q_INVITE, {"$c": code})[0].rows
        return rows[0].board_id if rows else None

    def find_view(self, code: str):
        rows = self._read(Q_VIEW, {"$c": code})[0].rows
        return rows[0].board_id if rows else None

    def set_view(self, board_id: str, key: str, code: str, vkey: str):
        """Код и ключ «только смотреть» (если уже есть — прежние). Вернуть (код, ключ)."""
        def fn(session):
            tx = session.transaction(ydb.SerializableReadWrite())
            rows = tx.execute(session.prepare(Q_BOARD), {"$b": board_id})[0].rows
            if not rows:
                tx.rollback()
                raise not_found()
            b = self._board_row(rows[0])
            if not hmac.compare_digest(b["secret"].encode(), key.encode()):
                tx.rollback()
                raise forbidden()
            if b["view_code"] and b["view_key"]:
                tx.commit()
                return b["view_code"], b["view_key"]
            tx.execute(session.prepare(Q_VIEW_SET), {"$b": board_id, "$c": code, "$k": vkey}, commit_tx=True)
            return code, vkey
        return self._run(fn)

    def create_board(self, board_id, secret, title, invite, owner, now) -> bool:
        def fn(session):
            q = session.prepare(Q_CREATE)
            session.transaction(ydb.SerializableReadWrite()).execute(q, {
                "$b": board_id, "$secret": secret, "$title": title, "$invite": invite,
                "$owner": owner, "$now": now}, commit_tx=True)
        try:
            self._run(fn)
            return True
        except ydb.PreconditionFailed:
            return False

    def delete_board(self, board_id: str, key: str):
        """Удалить доску; вернуть файлы хранилища [(имя, частей)], которые больше никому не нужны, — их части
        удалит вызывающий. Файл, на который ссылаются копии с других досок, остаётся (переходит к их доске)."""
        def fn(session):
            tx = session.transaction(ydb.SerializableReadWrite())
            rows = tx.execute(session.prepare(Q_BOARD), {"$b": board_id})[0].rows
            if not rows:
                tx.rollback()
                raise not_found()
            b = self._board_row(rows[0])
            if not hmac.compare_digest(b["secret"].encode(), key.encode()):
                tx.rollback()
                raise forbidden()
            imgs = tx.execute(session.prepare(Q_BOARD_IMAGES), {"$b": board_id})[0].rows
            own = [r for r in imgs if not r.blob]
            keep = {}
            names = [r.name for r in own]
            for i in range(0, len(names), 500):
                for c in tx.execute(session.prepare(Q_IMAGE_COPIES), {"$b": board_id, "$names": names[i:i + 500]})[0].rows:
                    keep.setdefault(c.blob, c.board_id)
            if keep:
                tx.execute(session.prepare(Q_IMAGE_REOWN),
                           {"$rows": [{"name": n, "board_id": bid} for n, bid in keep.items()]})
            if self.history_ok:
                tx.execute(session.prepare(Q_HISTORY_DELETE), {"$b": board_id})
            tx.execute(session.prepare(Q_DELETE), {"$b": board_id, "$invite": b["invite"]}, commit_tx=True)
            return [(r.name, r.parts) for r in own if r.name not in keep]
        return self._run(fn)

    # ------------------------------------------------------------ правки

    def push(self, board_id, key, changes, device, now, max_objects, author=""):
        """Принять правки, которые позже серверных. Вернуть (seq доски, сколько принято)."""
        def fn(session):
            tx = session.transaction(ydb.SerializableReadWrite())
            rows = tx.execute(session.prepare(Q_BOARD), {"$b": board_id})[0].rows
            if not rows:
                tx.rollback()
                raise not_found()
            b = self._board_row(rows[0])
            if not hmac.compare_digest(b["secret"].encode(), key.encode()):
                tx.rollback()
                raise forbidden()
            cur = {}
            old_rows = {}
            q_revs = session.prepare(Q_OLD if self.history_ok else Q_REVS)
            ids = [c["id"] for c in changes]
            for i in range(0, len(ids), 500):
                for r in tx.execute(q_revs, {"$b": board_id, "$ids": ids[i:i + 500]})[0].rows:
                    cur[r.id] = r.rev
                    if self.history_ok:
                        old_rows[r.id] = r
            seq = b["seq"]
            count = b["n_objects"]
            out = []
            for c in changes:
                old = cur.get(c["id"])
                if old == c["rev"]:
                    continue
                if "base" in c and c["base"] != (old or ""):
                    tx.rollback()
                    raise ApiError(409, "edit_conflict", "Предмет уже изменён. Откройте его заново.")
                if old is not None and c["rev"] < old:
                    continue
                if old is None:
                    count += 1
                seq += 1
                out.append({"board_id": board_id, "id": c["id"], "rev": c["rev"], "kind": c["kind"],
                            "deleted": c["deleted"], "body": c["body"], "seq": seq, "device": device,
                            "author": author})
            if count > max_objects:
                tx.rollback()
                raise ApiError(507, "full", "На доске слишком много предметов для сервера")
            if not out:
                tx.commit()
                return b["seq"], 0
            q_up = session.prepare(Q_UPSERT)
            for i in range(0, len(out), 500):
                tx.execute(q_up, {"$rows": out[i:i + 500]})
            hist = history_rows(board_id, now, out, old_rows)
            if hist:
                q_h = session.prepare(Q_HISTORY_PUT)
                for i in range(0, len(hist), 500):
                    tx.execute(q_h, {"$rows": hist[i:i + 500]})
            title = _title_of([c for c in changes if c["id"] in {o["id"] for o in out}])
            tx.execute(session.prepare(Q_BOARD_UPDATE), {"$b": board_id, "$seq": seq, "$n": count,
                                                         "$now": now, "$title": title}, commit_tx=True)
            return seq, len(out)
        return self._run(fn)

    def pull(self, board_id, key, since, limit):
        """(seq доски, название, правки после since по порядку seq — не больше limit)."""
        def fn(session):
            tx = session.transaction(ydb.SnapshotReadOnly())
            rows = tx.execute(session.prepare(Q_BOARD), {"$b": board_id})[0].rows
            if not rows:
                tx.commit()
                raise not_found()
            b = self._board_row(rows[0])
            if not can_read(b, key):
                tx.commit()
                raise forbidden()
            if since >= b["seq"]:
                tx.commit()
                return b["seq"], b["title"], []
            rs = tx.execute(session.prepare(Q_PULL), {"$b": board_id, "$s": since, "$n": limit},
                            commit_tx=True)
            out = [{"id": r.id, "rev": r.rev, "kind": r.kind or "", "deleted": bool(r.deleted),
                    "body": r.body or "", "seq": r.seq, "author": r.author or ""} for r in rs[0].rows]
            return b["seq"], b["title"], out
        return self._run(fn)

    def history(self, board_id, key, before, limit, skip):
        """Журнал: заменённые версии предметов, от свежих к старым, время замены < before (мс)."""
        if not self.history_ok:
            raise ApiError(503, "no_history", "Журнал на сервере ещё не готов")

        def fn(session):
            tx = session.transaction(ydb.SnapshotReadOnly())
            rows = tx.execute(session.prepare(Q_BOARD), {"$b": board_id})[0].rows
            if not rows:
                tx.commit()
                raise not_found()
            b = self._board_row(rows[0])
            if not hmac.compare_digest(b["secret"].encode(), key.encode()):
                tx.commit()
                raise forbidden()
            rs = tx.execute(session.prepare(Q_HISTORY), {"$b": board_id, "$before": before, "$skip": list(skip),
                                                         "$n": limit}, commit_tx=True)
            return [{"at": r.at, "id": r.id, "rev": r.rev, "kind": r.kind or "", "body": r.body or "",
                     "device": r.device or "", "author": r.author or "", "by_rev": r.by_rev or "",
                     "by_device": r.by_device or "", "by_author": r.by_author or "",
                     "by_deleted": bool(r.by_deleted)} for r in rs[0].rows]
        return self._run(fn)

    def get_web_account(self, login):
        rows = self._read(Q_WEB_ACCOUNT, {"$login": login})[0].rows
        return json.loads(rows[0].data) if rows else None

    def update_web_account(self, login, update):
        def fn(session):
            tx = session.transaction(ydb.SerializableReadWrite())
            params = {"$login": login}
            rows = tx.execute(session.prepare(Q_WEB_ACCOUNT), params)[0].rows
            old = json.loads(rows[0].data) if rows else None
            try:
                account = update(old)
            except ApiError:
                tx.rollback()
                raise
            if account is old:
                tx.commit()
            else:
                tx.execute(session.prepare(Q_WEB_ACCOUNT_PUT), {**params, "$data": json.dumps(account)}, commit_tx=True)
        self._run(fn)

    # ------------------------------------------------------------ шаблоны таблиц команды

    @staticmethod
    def _tpl(r):
        return {"id": r.id, "rev": r.rev or "", "body": r.body or "", "deleted": bool(r.deleted),
                "author": r.author or "", "updated": r.updated or 0}

    def templates(self):
        """Все шаблоны (их немного — сотни; ответ YDB до 1000 строк)."""
        return [self._tpl(r) for r in self._read(Q_TEMPLATES, {})[0].rows]

    def put_template(self, tid, rev, body, deleted, device, author, now, max_templates):
        """Записать, если rev новее того, что на сервере. Вернуть (принято, что на сервере, если не принято)."""
        def fn(session):
            tx = session.transaction(ydb.SerializableReadWrite())
            rows = tx.execute(session.prepare(Q_TEMPLATE), {"$id": tid})[0].rows
            if rows and (rows[0].rev or "") >= rev:
                tx.commit()
                return False, self._tpl(rows[0])
            if not rows:
                n = tx.execute(session.prepare(Q_TEMPLATES_COUNT), {})[0].rows[0].n
                if n >= max_templates:
                    tx.rollback()
                    raise ApiError(507, "full", "Шаблонов слишком много")
            tx.execute(session.prepare(Q_TEMPLATE_PUT), {
                "$id": tid, "$rev": rev, "$body": body, "$deleted": deleted, "$device": device,
                "$author": author, "$now": now}, commit_tx=True)
            return True, None
        return self._run(fn)

    # ------------------------------------------------------------ картинки

    def images(self, names):
        """Готовые картинки из списка: имя → {parts, size, key — имя, под которым лежат части}."""
        out = {}
        for i in range(0, len(names), 500):
            for r in self._read(Q_IMAGES, {"$names": list(names[i:i + 500])})[0].rows:
                out[r.name] = {"parts": r.parts, "size": r.bytes, "key": r.blob or r.name}
        return out

    def image_by_sha(self, sha):
        """Готовый файл с таким содержимым: {parts, size, key} или None."""
        rows = self._read(Q_IMAGE_SHA, {"$sha": sha})[0].rows
        if not rows:
            return None
        r = rows[0]
        return {"parts": r.parts, "size": r.bytes, "key": r.blob or r.name}

    def images_total(self) -> int:
        rows = self._read(Q_IMAGES_TOTAL, {})[0].rows
        return (rows[0].total or 0) if rows else 0

    def put_image(self, name, board_id, parts, size, now, sha="", blob=""):
        def fn(session):
            q = session.prepare(Q_IMAGE_PUT)
            session.transaction(ydb.SerializableReadWrite()).execute(q, {
                "$name": name, "$b": board_id, "$parts": parts, "$bytes": size, "$now": now,
                "$sha": sha, "$blob": blob}, commit_tx=True)
        self._run(fn)
