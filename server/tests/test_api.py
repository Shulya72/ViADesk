"""
Проверка логики сервера без облака: база и хранилище — в памяти (те же правила, что у YDB).
Запросы YDB проверяет отдельный прогон в облаке (deploy/smoke.py) после выкладки.

Запуск: python3 -m unittest discover -s server/tests
"""
import base64
import hmac
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import fw_journal  # noqa: E402
import index as main  # noqa: E402
from fw_errors import ApiError, forbidden, not_found  # noqa: E402


class MemoryStore:
    def __init__(self):
        self.boards = {}
        self.invites = {}
        self.objects = {}  # (board, id) -> row
        self.imgs = {}
        self.views = {}
        self.web_accounts = {}
        self.hist = []  # строки журнала, как в YDB (history)
        self.tpls = {}  # шаблоны таблиц команды: id -> строка

    def get_web_account(self, login):
        return self.web_accounts.get(login)

    def update_web_account(self, login, update):
        self.web_accounts[login] = update(self.web_accounts.get(login))

    def _auth(self, board_id, key):
        b = self.boards.get(board_id)
        if b is None:
            raise not_found()
        if not hmac.compare_digest(b["secret"].encode(), key.encode()):
            raise forbidden()
        return b

    def _auth_read(self, board_id, key):
        b = self.boards.get(board_id)
        if b is None:
            raise not_found()
        vk = b.get("view_key") or ""
        if not (hmac.compare_digest(b["secret"].encode(), key.encode()) or (vk and hmac.compare_digest(vk.encode(), key.encode()))):
            raise forbidden()
        return b

    def find_view(self, code):
        return self.views.get(code)

    def set_view(self, board_id, key, code, vkey):
        b = self._auth(board_id, key)
        if b.get("view_code"):
            return b["view_code"], b["view_key"]
        b["view_code"], b["view_key"] = code, vkey
        self.views[code] = board_id
        return code, vkey

    def get_board(self, board_id):
        b = self.boards.get(board_id)
        return dict(b) if b else None

    def count_boards(self):
        return len(self.boards)

    def find_invite(self, code):
        return self.invites.get(code)

    def create_board(self, board_id, secret, title, invite, owner, now):
        if board_id in self.boards:
            return False
        self.boards[board_id] = {"board_id": board_id, "secret": secret, "title": title, "invite": invite,
                                 "seq": 0, "n_objects": 0, "owner": owner}
        self.invites[invite] = board_id
        return True

    def push(self, board_id, key, changes, device, now, max_objects, author=""):
        b = self._auth(board_id, key)
        seq, count, out = b["seq"], b["n_objects"], []
        for c in changes:
            old = self.objects.get((board_id, c["id"]))
            old_rev = old["rev"] if old else ""
            if old_rev == c["rev"]:
                continue
            if "base" in c and c["base"] != old_rev:
                raise ApiError(409, "edit_conflict", "Предмет уже изменён")
            if old and c["rev"] < old_rev:
                continue
            if old is None:
                count += 1
            seq += 1
            out.append(dict(c, seq=seq, author=author))
        if count > max_objects:
            raise ApiError(507, "full", "full")
        from types import SimpleNamespace
        olds = {r["id"]: SimpleNamespace(**dict({"device": "", "author": ""}, **self.objects[(board_id, r["id"])]))
                for r in out if (board_id, r["id"]) in self.objects}
        self.hist += fw_journal.history_rows(board_id, now, [dict(r, device=device) for r in out], olds)
        for r in out:
            self.objects[(board_id, r["id"])] = dict(r, device=device)
            if r["id"] == "~title" and not r["deleted"]:
                b["title"] = json.loads(r["body"])["title"]
        b["seq"], b["n_objects"] = seq, count
        return seq, len(out)

    def pull(self, board_id, key, since, limit):
        b = self._auth_read(board_id, key)
        rows = sorted((r for (bid, _), r in self.objects.items() if bid == board_id and r["seq"] > since),
                      key=lambda r: r["seq"])[:limit]
        return b["seq"], b["title"], rows

    def history(self, board_id, key, before, limit, skip):
        self._auth(board_id, key)
        rows = [h for h in self.hist if h["board_id"] == board_id and h["at"] < before and h["kind"] not in skip]
        rows.sort(key=lambda h: (-h["at"], h["id"]))
        return [dict(h) for h in rows[:limit]]

    def images(self, names):
        return {n: dict(self.imgs[n], key=self.imgs[n]["blob"] or n) for n in names if n in self.imgs}

    def image_by_sha(self, sha):
        for n, i in self.imgs.items():
            if sha and i["sha"] == sha:
                return {"parts": i["parts"], "size": i["size"], "key": i["blob"] or n}
        return None

    def images_total(self):
        return sum(i["size"] for i in self.imgs.values() if not i["blob"])

    def put_image(self, name, board_id, parts, size, now, sha="", blob=""):
        self.imgs[name] = {"parts": parts, "size": size, "board": board_id, "sha": sha, "blob": blob}

    def delete_board(self, board_id, key):
        b = self._auth(board_id, key)
        own = [n for n, i in self.imgs.items() if i["board"] == board_id and not i["blob"]]
        keep = {}
        for n, i in self.imgs.items():
            if i["blob"] in own and i["board"] != board_id:
                keep.setdefault(i["blob"], i["board"])
        gone = [(n, self.imgs[n]["parts"]) for n in own if n not in keep]
        for n, bid in keep.items():
            self.imgs[n]["board"] = bid
        for n in [n for n, i in self.imgs.items() if i["board"] == board_id]:
            del self.imgs[n]
        for k in [k for k in self.objects if k[0] == board_id]:
            del self.objects[k]
        self.hist = [h for h in self.hist if h["board_id"] != board_id]
        del self.invites[b["invite"]]
        if b.get("view_code"):
            del self.views[b["view_code"]]
        del self.boards[board_id]
        return gone


    def templates(self):
        return [dict(r) for r in self.tpls.values()]

    def put_template(self, tid, rev, body, deleted, device, author, now, max_templates):
        old = self.tpls.get(tid)
        if old is not None and old["rev"] >= rev:
            return False, dict(old)
        if old is None and len(self.tpls) >= max_templates:
            raise ApiError(507, "full", "Шаблонов слишком много")
        self.tpls[tid] = {"id": tid, "rev": rev, "body": body, "deleted": deleted, "device": device,
                          "author": author, "updated": now}
        return True, None


class MemoryBlob:
    def __init__(self):
        self.data = {}

    def put(self, key, data, token):
        assert token == "iam-token"
        self.data[key] = data

    def get(self, key, token):
        if key not in self.data:
            raise ApiError(404, "no_part", "нет")
        return self.data[key]

    def delete(self, key, token):
        self.data.pop(key, None)


class Ctx:
    token = {"access_token": "iam-token", "token_type": "Bearer"}


BOARD = "6f1c2a9e-0b7d-4c55-9a35-2f0d1e7b8c41"


def rev(ms, n=0, dev="vlad01"):
    return "%013d.%04d.%s" % (ms, n, dev)


class ApiTest(unittest.TestCase):
    def setUp(self):
        main._store = MemoryStore()
        main._blob = MemoryBlob()
        self._now = main.now_ms
        self.addCleanup(lambda: setattr(main, "now_ms", self._now))

    def call(self, op, http=True, **kw):
        req = dict(kw, op=op)
        if http:
            event = {"httpMethod": "POST", "body": json.dumps(req), "isBase64Encoded": False}
        else:
            event = req
        res = main.handler(event, Ctx())
        return res["statusCode"], json.loads(res["body"])

    def ok(self, op, **kw):
        status, body = self.call(op, **kw)
        self.assertEqual(200, status, body)
        return body

    def create(self, title="Захватки"):
        return self.ok("create", board=BOARD, title=title, device="vlad01")

    def tpl(self, tid="u:ab12cd34", name="Наружные сети К1"):
        return json.dumps({"id": tid, "kd": {"n": name, "s": "Сети", "p": [], "w": ["Монтаж трубопровода"]}, "cols": []},
                          ensure_ascii=False)

    def test_templates_shared_by_team(self):
        # Шаблонов пока нет.
        self.assertEqual([], self.ok("tpl_list")["templates"])
        # Владимир сохранил «Сети» — список общий, его видит любое устройство (ключ доски не нужен).
        r = self.ok("tpl_put", id="u:ab12cd34", rev=rev(1000), body=self.tpl(), device="vlad01", author="Владимир Шульмин")
        self.assertTrue(r["ok"])
        lst = self.ok("tpl_list")["templates"]
        self.assertEqual(1, len(lst))
        self.assertEqual("u:ab12cd34", lst[0]["id"])
        self.assertFalse(lst[0]["deleted"])
        self.assertEqual("Владимир Шульмин", lst[0]["a"])
        self.assertIn("Наружные сети", lst[0]["body"])
        # Коллега поправил позже — принято; старая правка (раньше по времени) — нет, в ответе то, что на сервере.
        self.assertTrue(self.ok("tpl_put", id="u:ab12cd34", rev=rev(2000, dev="kolya1"), body=self.tpl(name="Сети К2"),
                                device="kolya1")["ok"])
        late = self.ok("tpl_put", id="u:ab12cd34", rev=rev(1500), body=self.tpl(name="Старое"), device="vlad01")
        self.assertFalse(late["ok"])
        self.assertIn("Сети К2", late["current"]["body"])
        # Удаление — отметка без данных, остаётся в списке (до всех устройств дойдёт).
        self.assertTrue(self.ok("tpl_put", id="u:ab12cd34", rev=rev(3000), deleted=True, device="vlad01")["ok"])
        lst = self.ok("tpl_list")["templates"]
        self.assertTrue(lst[0]["deleted"])
        self.assertNotIn("body", lst[0])

    def test_template_checks(self):
        st, e = self.call("tpl_put", id="ab12", rev=rev(1), body=self.tpl(), device="vlad01")
        self.assertEqual((400, "bad_id"), (st, e["error"]))
        st, e = self.call("tpl_put", id="u:ab12cd34", rev="1", body=self.tpl(), device="vlad01")
        self.assertEqual((400, "bad_rev"), (st, e["error"]))
        st, e = self.call("tpl_put", id="u:ab12cd34", rev=rev(1), body="{не json", device="vlad01")
        self.assertEqual((400, "bad_body"), (st, e["error"]))
        st, e = self.call("tpl_put", id="u:ab12cd34", rev=rev(1), body=self.tpl("u:other"), device="vlad01")
        self.assertEqual((400, "bad_body"), (st, e["error"]))
        st, e = self.call("tpl_put", id="u:ab12cd34", rev=rev(1), body="x" * (main.MAX_TPL_BODY + 1), device="vlad01")
        self.assertEqual((400, "bad_body"), (st, e["error"]))
        old = main.MAX_TEMPLATES
        main.MAX_TEMPLATES = 1
        try:
            self.ok("tpl_put", id="u:one", rev=rev(1), body=self.tpl("u:one"), device="vlad01")
            st, e = self.call("tpl_put", id="u:two", rev=rev(1), body=self.tpl("u:two"), device="vlad01")
            self.assertEqual((507, "full"), (st, e["error"]))
            # Уже существующий — править можно.
            self.ok("tpl_put", id="u:one", rev=rev(2), body=self.tpl("u:one"), device="vlad01")
        finally:
            main.MAX_TEMPLATES = old

    def test_ping_get_and_raw(self):
        res = main.handler({"httpMethod": "GET", "queryStringParameters": {"op": "ping"}}, Ctx())
        self.assertEqual(200, res["statusCode"])
        self.assertTrue(json.loads(res["body"])["ok"])
        self.assertTrue(self.ok("ping", http=False)["ok"])
        # тело в base64 (так бывает у HTTP-функций)
        body = base64.b64encode(json.dumps({"op": "ping"}).encode()).decode()
        res = main.handler({"httpMethod": "POST", "body": body, "isBase64Encoded": True}, Ctx())
        self.assertEqual(200, res["statusCode"])

    def test_create_join_info(self):
        c = self.create()
        self.assertEqual(8, len(c["invite"]))
        # Тот же планшет выкладывает ещё раз (ответ потерялся) — тот же ключ и код.
        again = self.ok("create", board=BOARD, title="ещё раз", device="vlad01")
        self.assertEqual((c["key"], c["invite"]), (again["key"], again["invite"]))
        # Другой планшет — «уже есть», ключ не выдаётся.
        status, body = self.call("create", board=BOARD, title="чужой", device="kolya2")
        self.assertEqual(409, status)
        self.assertEqual("exists", body["error"])
        self.assertNotIn("key", body)
        status, body = self.call("create", board=BOARD, title="без устройства")
        self.assertEqual(409, status)
        # Код можно ввести маленькими буквами и с дефисом посередине.
        code = c["invite"].lower()[:4] + "-" + c["invite"].lower()[4:]
        j = self.ok("join", invite=code)
        self.assertEqual(BOARD, j["board"])
        self.assertEqual(c["key"], j["key"])
        self.assertEqual("Захватки", j["title"])
        status, body = self.call("join", invite="ZZZZZZZZ")
        self.assertEqual(404, status)
        self.assertIn("Код не найден", body["message"])
        info = self.ok("info", board=BOARD, key=c["key"])
        self.assertEqual(0, info["seq"])

    def test_wrong_key_and_unknown_board(self):
        self.create()
        status, body = self.call("pull", board=BOARD, key="чужой", since=0)
        self.assertEqual(403, status)
        status, body = self.call("pull", board="00000000-0000-0000-0000-000000000000", key="x", since=0)
        self.assertEqual(404, status)
        status, body = self.call("nothing")
        self.assertEqual(400, status)
        res = main.handler({"httpMethod": "POST", "body": "{не json"}, Ctx())
        self.assertEqual(400, res["statusCode"])

    def test_push_pull_last_write_wins(self):
        key = self.create()["key"]
        text = {"id": "t1", "rev": rev(1000), "k": "text", "d": '{"id":"t1","text":"Захватка 1"}'}
        stroke = {"id": "s1", "rev": rev(1000, 1), "k": "stroke", "d": '{"id":"s1","pts":[1,2,3]}'}
        title = {"id": "~title", "rev": rev(1000, 2), "k": "meta", "d": '{"title":"Секция 3"}'}
        r = self.ok("push", board=BOARD, key=key, device="vlad01", author="Владимир Шульмин", changes=[text, stroke, title])
        self.assertEqual((3, 3, 0), (r["seq"], r["applied"], r["ignored"]))
        # Повтор того же — ничего не меняет.
        r = self.ok("push", board=BOARD, key=key, changes=[text, stroke])
        self.assertEqual((3, 0, 2), (r["seq"], r["applied"], r["ignored"]))
        # Коллега прислал более старую правку — не принимается; более новую — принимается.
        old = dict(text, rev=rev(900, 0, "kolya2"), d='{"id":"t1","text":"старое"}')
        new = dict(text, rev=rev(2000, 0, "kolya2"), d='{"id":"t1","text":"Захватка 1 — сдано"}')
        r = self.ok("push", board=BOARD, key=key, changes=[old])
        self.assertEqual(0, r["applied"])
        r = self.ok("push", board=BOARD, key=key, changes=[new])
        self.assertEqual((4, 1), (r["seq"], r["applied"]))
        # Удаление штриха.
        r = self.ok("push", board=BOARD, key=key, changes=[{"id": "s1", "rev": rev(2100), "k": "stroke", "x": 1}])
        self.assertEqual(5, r["seq"])

        p = self.ok("pull", board=BOARD, key=key, since=0)
        self.assertEqual(5, p["seq"])
        self.assertEqual("Секция 3", p["title"])
        self.assertFalse(p["more"])
        self.assertEqual(5, p["next"])
        by = {c["id"]: c for c in p["changes"]}
        self.assertEqual(3, len(by))
        self.assertIn("сдано", by["t1"]["d"])
        self.assertEqual("Владимир Шульмин", by["~title"]["a"])   # автор правки
        self.assertNotIn("a", by["t1"])                          # правка без имени — без автора
        self.assertEqual(1, by["s1"]["x"])
        self.assertNotIn("d", by["s1"])
        self.assertEqual([3, 4, 5], [c["s"] for c in p["changes"]])
        # С курсора — только новое; на последнем — пусто.
        self.assertEqual(["s1"], [c["id"] for c in self.ok("pull", board=BOARD, key=key, since=4)["changes"]])
        self.assertEqual([], self.ok("pull", board=BOARD, key=key, since=5)["changes"])

    def test_same_id_twice_in_one_push_keeps_latest(self):
        key = self.create()["key"]
        a = {"id": "t1", "rev": rev(2000), "k": "text", "d": '{"v":2}'}
        b = {"id": "t1", "rev": rev(1000), "k": "text", "d": '{"v":1}'}
        r = self.ok("push", board=BOARD, key=key, changes=[a, b])
        self.assertEqual(1, r["applied"])
        p = self.ok("pull", board=BOARD, key=key, since=0)
        self.assertEqual('{"v":2}', p["changes"][0]["d"])

    def test_pull_pages(self):
        key = self.create()["key"]
        changes = [{"id": "o%04d" % i, "rev": rev(1000, i), "k": "stroke", "d": "x" * 10} for i in range(1200)]
        for i in range(0, 1200, 1000):
            self.ok("push", board=BOARD, key=key, changes=changes[i:i + 1000])
        got, since, rounds = [], 0, 0
        while True:
            p = self.ok("pull", board=BOARD, key=key, since=since)
            got += p["changes"]
            since = p["next"]
            rounds += 1
            if not p["more"]:
                break
        self.assertEqual(1200, len(got))
        self.assertEqual(3, rounds)  # по 500
        self.assertEqual(1200, len({c["id"] for c in got}))

    def test_pull_page_by_size(self):
        key = self.create()["key"]
        big = "y" * (400 * 1024)
        changes = [{"id": "b%d" % i, "rev": rev(1000, i), "k": "stroke", "d": big} for i in range(8)]
        self.ok("push", board=BOARD, key=key, changes=changes)
        p = self.ok("pull", board=BOARD, key=key, since=0)
        self.assertTrue(p["more"])
        self.assertLess(len(p["changes"]), 8)
        self.assertLessEqual(sum(len(c["d"]) for c in p["changes"]), main.MAX_PULL_BYTES)

    def test_bad_changes_rejected(self):
        key = self.create()["key"]
        bad = [
            [{"id": "t1", "rev": "вчера", "k": "text", "d": "{}"}],
            [{"id": "../x", "rev": rev(1), "k": "text", "d": "{}"}],
            [{"id": "t1", "rev": rev(1), "k": "<script>", "d": "{}"}],
            [{"id": "t1", "rev": rev(1), "k": "averyveryverylongkind", "d": "{}"}],
            [{"id": "t1", "rev": rev(1), "k": "text", "d": "z" * (main.MAX_BODY + 1)}],
            [{"id": "t%d" % i, "rev": rev(1), "k": "text", "d": "{}"} for i in range(main.MAX_CHANGES + 1)],
            "не список",
        ]
        for changes in bad:
            status, _ = self.call("push", board=BOARD, key=key, changes=changes)
            self.assertEqual(400, status)

    def test_new_kinds_from_newer_app_are_kept(self):
        # Раздел (0.14) и другие будущие виды: сервер не разбирает, только хранит и отдаёт.
        key = self.create()["key"]
        body = json.dumps({"id": "f1", "x": 0, "y": 0, "w": 800, "h": 600, "title": "Секция 3"}, ensure_ascii=False)
        self.ok("push", board=BOARD, key=key, device="vlad01", changes=[{"id": "f1", "rev": rev(5), "k": "frame", "d": body}])
        rows = self.ok("pull", board=BOARD, key=key, since=0)["changes"]
        self.assertEqual(["frame"], [r["k"] for r in rows])
        self.assertEqual("Секция 3", json.loads(rows[0]["d"])["title"])

    def test_images_in_parts(self):
        key = self.create()["key"]
        data = os.urandom(main.CHUNK + 1000)
        parts = [data[:main.CHUNK], data[main.CHUNK:]]
        self.assertEqual([], self.ok("img_has", board=BOARD, key=key, files=["plan-1.jpg"])["have"])
        for i, p in enumerate(parts):
            self.ok("img_put", board=BOARD, key=key, file="plan-1.jpg", part=i, parts=2, size=len(data),
                    data=base64.b64encode(p).decode())
        self.assertEqual(["plan-1.jpg"], self.ok("img_has", board=BOARD, key=key, files=["plan-1.jpg", "x.jpg"])["have"])
        # Повторная выгрузка — сразу «уже есть».
        r = self.ok("img_put", board=BOARD, key=key, file="plan-1.jpg", part=0, parts=2, size=len(data),
                    data=base64.b64encode(parts[0]).decode())
        self.assertTrue(r.get("exists"))
        got = b""
        for i in range(2):
            g = self.ok("img_get", board=BOARD, key=key, file="plan-1.jpg", part=i)
            self.assertEqual(2, g["parts"])
            got += base64.b64decode(g["data"])
        self.assertEqual(data, got)
        status, _ = self.call("img_get", board=BOARD, key=key, file="nope.jpg", part=0)
        self.assertEqual(404, status)
        status, _ = self.call("img_put", board=BOARD, key=key, file="../../etc", part=0, parts=1, size=1, data="AA==")
        self.assertEqual(400, status)
        status, _ = self.call("img_put", board=BOARD, key=key, file="big.jpg", part=0, parts=1, size=10,
                              data=base64.b64encode(os.urandom(main.CHUNK + 1)).decode())
        self.assertEqual(400, status)

    def test_images_quota(self):
        key = self.create()["key"]
        old = main.MAX_IMAGE_BYTES
        main.MAX_IMAGE_BYTES = 1000
        try:
            status, body = self.call("img_put", board=BOARD, key=key, file="a.jpg", part=0, parts=1, size=2000,
                                     data=base64.b64encode(b"abc").decode())
            self.assertEqual(507, status)
            self.assertIn("нет места", body["message"])
        finally:
            main.MAX_IMAGE_BYTES = old

    def _put_file(self, board, key, name, data, sha=None):
        n = max(1, -(-len(data) // main.CHUNK))
        last = None
        for i in range(n):
            kw = dict(board=board, key=key, file=name, part=i, parts=n, size=len(data),
                      data=base64.b64encode(data[i * main.CHUNK:(i + 1) * main.CHUNK]).decode())
            if sha:
                kw["sha"] = sha
            last = self.ok("img_put", **kw)
            if last.get("exists"):
                break
        return last

    def _get_file(self, board, key, name):
        got, i, parts = b"", 0, 1
        while i < parts:
            g = self.ok("img_get", board=board, key=key, file=name, part=i)
            parts = g["parts"]
            got += base64.b64decode(g["data"])
            i += 1
        return got

    def test_same_file_under_other_name_is_stored_once(self):
        """0.32.6: один PDF-альбом под многими таблицами — на сервере один раз (Владимир: «в хранилище нет места»)."""
        import hashlib
        key = self.create()["key"]
        data = os.urandom(main.CHUNK * 2 + 500)
        sha = hashlib.sha256(data).hexdigest()
        self._put_file(BOARD, key, "pdf-a.pdf", data, sha)
        stored = dict(main._blob.data)
        total = main._store.images_total()
        r = self._put_file(BOARD, key, "pdf-b.pdf", data, sha)
        self.assertTrue(r.get("exists") and r.get("same"), r)
        self.assertEqual(stored, main._blob.data)               # ничего не загружено
        self.assertEqual(total, main._store.images_total())     # и места не прибавилось
        self.assertEqual(["pdf-a.pdf", "pdf-b.pdf"],
                         self.ok("img_has", board=BOARD, key=key, files=["pdf-a.pdf", "pdf-b.pdf"])["have"])
        self.assertEqual(data, self._get_file(BOARD, key, "pdf-b.pdf"))
        # Квота не мешает копии: место не нужно.
        old = main.MAX_IMAGE_BYTES
        main.MAX_IMAGE_BYTES = total
        try:
            self.assertTrue(self._put_file(BOARD, key, "pdf-c.pdf", data, sha).get("same"))
            status, _ = self.call("img_put", board=BOARD, key=key, file="other.pdf", part=0, parts=1, size=10,
                                  sha="0" * 64, data=base64.b64encode(b"0123456789").decode())
            self.assertEqual(507, status)
        finally:
            main.MAX_IMAGE_BYTES = old
        # Тот же sha, но другой размер — не копия (загружается как обычно).
        r = self._put_file(BOARD, key, "odd.pdf", b"abc", sha)
        self.assertFalse(r.get("same"))
        # Без sha (старые версии приложения) — как раньше.
        r = self._put_file(BOARD, key, "old.pdf", data)
        self.assertFalse(r.get("same"))
        status, _ = self.call("img_put", board=BOARD, key=key, file="x.pdf", part=0, parts=1, size=3, sha="НЕ-ХЕШ",
                              data=base64.b64encode(b"abc").decode())
        self.assertEqual(400, status)

    def test_deleting_board_keeps_files_other_boards_use(self):
        import hashlib
        key1 = self.create()["key"]
        other = "0a1b2c3d-1111-2222-3333-444455556666"
        key2 = self.ok("create", board=other, title="Вторая", device="vlad01")["key"]
        data = os.urandom(3000)
        sha = hashlib.sha256(data).hexdigest()
        self._put_file(BOARD, key1, "a.pdf", data, sha)
        self._put_file(BOARD, key1, "solo.jpg", b"only mine")
        self.assertTrue(self._put_file(other, key2, "b.pdf", data, sha).get("same"))
        total = main._store.images_total()
        # Удалили первую доску — её файл нужен второй: остаётся, «solo» уходит.
        r = self.ok("delete", board=BOARD, key=key1)
        self.assertEqual(1, r["images"])
        self.assertIn("img/a.pdf/0", main._blob.data)
        self.assertNotIn("img/solo.jpg/0", main._blob.data)
        self.assertEqual(data, self._get_file(other, key2, "b.pdf"))
        self.assertEqual(total - len(b"only mine"), main._store.images_total())
        # Удалили и вторую — теперь файл никому не нужен.
        self.ok("delete", board=other, key=key2)
        self.assertEqual({}, main._blob.data)
        self.assertEqual(0, main._store.images_total())

    def test_delete_board_removes_images(self):
        key = self.create()["key"]
        self.ok("img_put", board=BOARD, key=key, file="p.jpg", part=0, parts=1, size=3,
                data=base64.b64encode(b"abc").decode())
        self.ok("push", board=BOARD, key=key, changes=[{"id": "t1", "rev": rev(1), "k": "text", "d": "{}"}])
        r = self.ok("delete", board=BOARD, key=key)
        self.assertEqual(1, r["images"])
        self.assertEqual({}, main._blob.data)
        status, _ = self.call("pull", board=BOARD, key=key, since=0)
        self.assertEqual(404, status)

    def test_site_page_in_browser(self):
        """Открыли адрес в браузере (GET без op) — страница сайта; с op — как раньше JSON."""
        res = main.handler({"httpMethod": "GET", "queryStringParameters": {"v": "ABCD-EFGH"}}, Ctx())
        self.assertEqual(200, res["statusCode"])
        self.assertTrue(res["headers"]["Content-Type"].startswith("text/html"))
        self.assertIn("<title>FreeWrite", res["body"])
        self.assertIn("web_view", res["body"])
        res = main.handler({"httpMethod": "GET", "queryStringParameters": None}, Ctx())
        self.assertIn("<!doctype html>", res["body"].lower())

    def test_web_account_checks_membership_and_records_verified_author(self):
        board = self.create()
        guest = self.ok("web_view", code=board["invite"])
        name = "Иван Петров"
        password = "test-password"
        credentials = dict(board=BOARD, name=name, password=password)
        self.assertEqual(403, self.call("web_enroll", key=guest["key"], **credentials)[0])
        self.assertEqual(403, self.call("web_login", **credentials)[0])
        self.ok("web_enroll", key=board["key"], **credentials)
        bad = dict(credentials, password="wrong-password")
        self.assertEqual(409, self.call("web_enroll", key=board["key"], **bad)[0])
        self.assertEqual(403, self.call("web_login", **bad)[0])
        auth = self.ok("web_login", **dict(credentials, name="  иван   петров "))
        self.assertEqual(name, auth["name"])
        self.assertNotIn("key", auth)
        verify = dict(board=BOARD, session=auth["session"], author="Подставное имя")
        change = {"id": "t1", "k": "text", "rev": rev(1000), "base": "", "d": '{"text":"прежде"}'}
        self.assertEqual(403, self.call("web_push", **dict(verify, session="bogus"), changes=[change])[0])
        self.assertEqual(403, self.call("web_push", **dict(verify, board="other-board"), changes=[change])[0])
        self.ok("web_push", **verify, changes=[change])
        self.assertEqual(409, self.call("web_push", **verify, changes=[dict(change, rev=rev(2000))])[0])
        self.ok("web_push", **verify, changes=[dict(change, base=rev(1000), rev=rev(2000), d='{"text":"после"}')])
        changes = self.ok("pull", board=BOARD, key=guest["key"], since=0)["changes"]
        self.assertEqual(name, changes[0]["a"])
        history = self.ok("web_history", **verify)["entries"]
        self.assertEqual(name, history[0]["by"])
        self.assertEqual("прежде", json.loads(history[0]["d"])["text"])

    def test_web_upload_requires_a_board_editor_session(self):
        board = self.create()
        guest = self.ok("web_view", code=board["invite"])
        credentials = {"board": BOARD, "name": "Автор PDF", "password": "password-test"}
        self.ok("web_enroll", **credentials, key=board["key"])
        session = self.ok("web_login", **credentials)["session"]
        content = b"%PDF-1.4"
        name = f"web-{BOARD}-{'a' * 32}.pdf"
        part = dict(board=BOARD, file=name, part=0, parts=1, size=len(content),
                    data=base64.b64encode(content).decode("ascii"))
        self.assertEqual(403, self.call("web_img_put", **part, session=guest["key"])[0])
        wrong_board_name = "web-another-board-" + "a" * 32 + ".pdf"
        self.assertEqual(400, self.call("web_img_put", **dict(part, file=wrong_board_name), session=session)[0])
        self.ok("web_img_put", **part, session=session)
        downloaded = self.ok("img_get", board=BOARD, key=guest["key"], file=name, part=0)
        self.assertEqual(content, base64.b64decode(downloaded["data"]))

    def test_editor_assets_only_serve_expected_paths(self):
        response = main.handler({"httpMethod": "GET", "queryStringParameters": {"asset": "board-editor.js"}}, Ctx())
        self.assertEqual(200, response["statusCode"])
        self.assertIn(b"assemblyEditor", base64.b64decode(response["body"]))
        response = main.handler({"httpMethod": "GET", "queryStringParameters": {"asset": "cmaps/../index.py"}}, Ctx())
        self.assertEqual(404, response["statusCode"])

    def test_web_view_never_receives_write_key(self):
        c = self.create()
        guest = self.ok("web_view", code=c["invite"])
        self.assertTrue(guest["view"])
        self.assertNotEqual(c["key"], guest["key"])
        self.ok("pull", board=BOARD, key=guest["key"], since=0)
        for op, params in (("push", {"changes": []}), ("history", {})):
            status, _ = self.call(op, board=BOARD, key=guest["key"], **params)
            self.assertEqual(403, status, op)
        code = self.ok("view_link", board=BOARD, key=c["key"])["code"]
        self.assertEqual(guest, self.ok("web_view", code=code))
        self.assertEqual(c["key"], self.ok("join", invite=c["invite"])["key"])

    def test_view_only_code(self):
        """Код «только смотреть»: читать доску и картинки можно, править и удалять — нельзя."""
        c = self.create()
        key = c["key"]
        self.ok("push", board=BOARD, key=key, device="vlad01",
                changes=[{"id": "t1", "rev": rev(1000), "k": "text", "d": '{"id":"t1","text":"Захватка 1"}'}])
        data = b"\xff\xd8 jpeg"
        self.ok("img_put", board=BOARD, key=key, file="a.jpg", part=0, parts=1, size=len(data),
                data=base64.b64encode(data).decode())
        status, body = self.call("view_link", board=BOARD, key="чужой")
        self.assertEqual(403, status)
        link = self.ok("view_link", board=BOARD, key=key)
        code = link["code"]
        self.assertEqual(8, len(code))
        self.assertNotEqual(c["invite"], code)
        self.assertEqual(code, self.ok("view_link", board=BOARD, key=key)["code"], "второй раз — тот же код")
        v = self.ok("view", code=code.lower()[:4] + "-" + code.lower()[4:])
        self.assertEqual(BOARD, v["board"])
        vkey = v["key"]
        self.assertNotEqual(key, vkey)
        self.assertEqual("Захватки", v["title"])
        # Читать можно.
        p = self.ok("pull", board=BOARD, key=vkey, since=0)
        self.assertEqual(["t1"], [x["id"] for x in p["changes"]])
        info = self.ok("info", board=BOARD, key=vkey)
        self.assertTrue(info["view"])
        self.assertNotIn("invite", info, "код для правки по ключу просмотра не выдаётся")
        self.assertIn("invite", self.ok("info", board=BOARD, key=key))
        self.assertEqual(["a.jpg"], self.ok("img_has", board=BOARD, key=vkey, files=["a.jpg"])["have"])
        self.assertEqual(data, base64.b64decode(self.ok("img_get", board=BOARD, key=vkey, file="a.jpg", part=0)["data"]))
        # Править, добавлять картинки, удалять и делать новые коды — нельзя.
        for op, kw in [("push", dict(device="x", changes=[{"id": "t2", "rev": rev(2000), "k": "text", "d": "{}"}])),
                       ("img_put", dict(file="b.jpg", part=0, parts=1, size=1, data=base64.b64encode(b"x").decode())),
                       ("delete", {}), ("view_link", {})]:
            status, body = self.call(op, board=BOARD, key=vkey, **kw)
            self.assertEqual(403, status, op)
        # Кодом просмотра нельзя войти в приложение (join) — понятное сообщение.
        status, body = self.call("join", invite=code)
        self.assertEqual(403, status)
        self.assertEqual("view_only", body["error"])
        status, body = self.call("view", code="ZZZZZZZZ")
        self.assertEqual(404, status)
        # Код для коллег в «view» не подходит.
        status, body = self.call("view", code=c["invite"])
        self.assertEqual(404, status)
        # Доску убрали — код просмотра тоже.
        self.ok("delete", board=BOARD, key=key)
        status, body = self.call("view", code=code)
        self.assertEqual(404, status)

    def test_history_keeps_replaced_and_deleted_versions(self):
        """Журнал (0.28.3): прежние версии предметов — кто и когда их заменил или удалил; старая правка журнал не трогает."""
        c = self.create(); b, key = c["board"], c["key"]
        t1 = lambda ms, text, dev="vlad01": {"id": "v1", "rev": rev(ms, 0, dev), "k": "vedom", "d": json.dumps({"num": text})}
        main.now_ms = lambda: 1_000
        self.ok("push", board=b, key=key, device="vlad01", author="Владимир", changes=[t1(100, "З-14 сборка")])
        main.now_ms = lambda: 2_000
        self.ok("push", board=b, key=key, device="vlad01", author="Владимир", changes=[t1(200, "З-14 на подписи")])
        main.now_ms = lambda: 2_500
        self.ok("push", board=b, key=key, device="kolya2", author="Коля", changes=[t1(150, "старое", "kolya2")])  # старее — не принята
        main.now_ms = lambda: 3_000
        self.ok("push", board=b, key=key, device="phone1", author="Телефон", changes=[
            {"id": "v1", "rev": rev(300, 0, "phone1"), "k": "vedom", "x": 1},
            {"id": "s1", "rev": rev(300, 1, "phone1"), "k": "stroke", "d": "{}"}])
        main.now_ms = lambda: 4_000
        self.ok("push", board=b, key=key, device="phone1", changes=[{"id": "s1", "rev": rev(400, 0, "phone1"), "k": "stroke", "x": 1}])
        h = self.ok("history", board=b, key=key)
        self.assertFalse(h["more"])
        self.assertEqual([(e["id"], e["at"]) for e in h["entries"]], [("s1", 4000), ("v1", 3000), ("v1", 2000)])
        gone = h["entries"][1]
        self.assertEqual(json.loads(gone["d"])["num"], "З-14 на подписи")
        self.assertEqual((gone["bx"], gone["by"], gone["a"]), (1, "Телефон", "Владимир"))
        changed = h["entries"][2]
        self.assertEqual(json.loads(changed["d"])["num"], "З-14 сборка")
        self.assertNotIn("bx", changed)
        self.assertEqual(changed["br"], rev(200))
        # Штрихи не нужны — не присылать.
        h = self.ok("history", board=b, key=key, skip=["stroke"])
        self.assertEqual([e["id"] for e in h["entries"]], ["v1", "v1"])
        # Страницы: before.
        h = self.ok("history", board=b, key=key, before=3000)
        self.assertEqual([e["at"] for e in h["entries"]], [2000])
        # Только с ключом доски.
        code = self.ok("view_link", board=b, key=key)["code"]
        vkey = self.ok("view", code=code)["key"]
        status, body = self.call("history", board=b, key=vkey)
        self.assertEqual(status, 403)
        status, body = self.call("history", board=b, key=key, skip=["Не вид"])
        self.assertEqual(status, 400)
        # Доску убрали — журнал тоже.
        self.ok("delete", board=b, key=key)
        self.assertEqual(main._store.hist, [])

    def test_history_pages_keep_one_push_together(self):
        c = self.create(); b, key = c["board"], c["key"]
        for k in range(3):  # три отправки по 4 правки
            main.now_ms = lambda k=k: 10_000 + k * 1000
            self.ok("push", board=b, key=key, changes=[
                {"id": "r%d" % i, "rev": rev(100 + k * 10, i), "k": "rec", "d": json.dumps({"k": k})} for i in range(4)])
        got = []
        before = 0
        while True:
            h = self.ok("history", board=b, key=key, limit=6, before=before)
            got.append([e["at"] for e in h["entries"]])
            if not h["more"]:
                break
            before = h["next"]
        self.assertEqual(got, [[12000] * 4, [11000] * 4])

    def test_server_error_is_short(self):
        class Broken(MemoryStore):
            def get_board(self, board_id):
                raise RuntimeError("секретная подробность")
        main._store = Broken()
        status, body = self.call("info", board=BOARD, key="k")
        self.assertEqual(500, status)
        self.assertNotIn("секретная", body["message"])


if __name__ == "__main__":
    unittest.main()
